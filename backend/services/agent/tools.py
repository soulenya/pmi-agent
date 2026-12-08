"""
Agent tool definitions and implementations.

Tools available to the PMI Executive Assistant:
  - search_knowledge_base  : semantic search over ingested documents
  - create_task            : create a task in the task tracker (auto-approved)
  - request_approval       : create an ApprovalIntent for human review (high-risk actions)
  - get_pending_approvals  : list open approval items for the current user

Each tool has:
  - DEFINITION: the Ollama tool schema (passed in the system message)
  - An async execute_*(ctx, args) function that runs the tool

Tools receive a ToolContext rather than direct DB sessions so the caller
(the agent executor) can inject deps cleanly.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from models.db.enums import MessageRole, TaskPriority, TaskStatus
from models.db.task import Task
from repositories.conversation_repo import ApprovalRepository
from repositories.document_repo import DocumentChunkRepository, DocumentRepository
from services.embeddings.service import EmbeddingService
from brand import get_brand

logger = logging.getLogger(__name__)
_brand = get_brand()


# ── Tool context ──────────────────────────────────────────────────────────────

@dataclass
class ToolContext:
    db: AsyncSession
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    embedding_service: EmbeddingService
    # When a tool wants the client to show a final confirm/cancel popup before a
    # destructive action, it sets this to a frame dict (e.g. a "confirm_delete"
    # payload). The agent loop emits it to the WebSocket and clears it. The
    # actual deletion happens client-side only after the user confirms.
    pending_confirmation: dict[str, Any] | None = None
    # Which specialist is running this turn ("" for the single-agent engine).
    agent_name: str = ""
    # Set by view_skill: the learned skill(s) being followed this turn and the
    # tools they were approved with. dispatch_tool holds the turn to them.
    active_skill: dict[str, Any] | None = None
    tool_calls: int = 0
    skill_touched: bool = False
    # Set by audit_company_truth: for the rest of the turn the web is not consulted.
    truth_audit: bool = False
    # A scheduled run, with nobody in the conversation: skills are followed
    # but not written, and nothing prompts for one.
    unattended: bool = False


# ── Tool schema definitions (sent to Ollama) ──────────────────────────────────

TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": (
                "Search the local Knowledge Base of *imported* documents. "
                "ONLY call this for PMI documents, VACTOR specifications, regulatory submissions, "
                "protocols, or internal knowledge that has been explicitly uploaded to the KB. "
                "For documents still on Google Drive that have NOT been imported, use search_drive_content instead. "
                "Use this to find specific facts or passages. When the user asks you to summarize, "
                "review, or analyze an ENTIRE document, call read_knowledge_base_document instead so "
                "you see every section — search only returns the few most-similar chunks. "
                "Do NOT call for general questions or things you already know."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query — a natural language question or topic.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results to return (1–10). Default 5.",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_knowledge_base_document",
            "description": (
                "Read the COMPLETE text of a single imported Knowledge Base document, from start "
                "to finish, including every section. Use this whenever the user asks you to "
                "summarize, review, analyze, proofread, or extract information from a whole KB "
                "document — search_knowledge_base only returns the few most-similar chunks and will "
                "miss sections. Identify the document by document_id (preferred — get it from "
                "manage_knowledge_base or search_knowledge_base) or by a title/query."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "The UUID of the KB document to read (preferred).",
                    },
                    "query": {
                        "type": "string",
                        "description": "A title or search term to identify the document, if the id is unknown.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_kb_deletion",
            "description": (
                "Request permanent deletion of a Knowledge Base document — the ONLY "
                "way to delete KB documents. Use ONLY when the user explicitly asks "
                "to delete or remove one. This does NOT delete anything itself — it "
                "shows the user a confirmation popup where they give final approval; "
                "the document is only removed if they confirm there. Identify the "
                "document by document_id (from search_knowledge_base results) or by "
                "a title/query — ambiguous matches are listed back to you. After "
                "calling this, stop and wait for the user's decision; do not call it "
                "again for the same document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "The UUID of the KB document to delete (preferred).",
                    },
                    "query": {
                        "type": "string",
                        "description": "A title or search term to identify the document, if the id is unknown.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": (
                "Create a task in the PMI task tracker. "
                "Use this when the user explicitly asks to create, add, or track a task or action item. "
                "Pass 'project' to file the task under a project. If the user named a "
                "project and you do not know its id, call list_projects first — a "
                "shared project exists only on the hub and will otherwise look missing. "
                "With no project, the task is kept on the hub when this computer is "
                "signed in to it, otherwise here. "
                "Pass 'parent' to make this a sub-task of another task. Creating "
                "several sub-tasks at once is a job for create_tasks instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short task title (max 200 chars)."},
                    "description": {"type": "string", "description": "Optional longer description."},
                    "project": {
                        "type": "string",
                        "description": (
                            "Optional project name or id to file this task under. "
                            "Works for shared projects on the hub as well as local ones."
                        ),
                    },
                    "parent": {
                        "type": "string",
                        "description": (
                            "Optional title or id of the task this one sits under, "
                            "making it a sub-task. Call get_tasks first and use the "
                            "existing title exactly; a near-miss creates a second "
                            "parent instead of nesting under the real one. If no task "
                            "matches, it is created as a new parent."
                        ),
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "Task priority.",
                        "default": "medium",
                    },
                    "due_date": {
                        "type": "string",
                        "description": "Optional ISO 8601 due date, e.g. '2026-06-30'.",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_approval",
            "description": (
                "Submit an action for human approval before execution. "
                "MUST be used for any action with real-world consequences: "
                "sending emails, external communications, document modifications, "
                "regulatory submissions, purchases, or anything irreversible. "
                "For send_email the payload supports 'to', 'subject', 'body', 'cc', "
                "'bcc', 'attachments', and REPLY THREADING: pass 'thread_id' and "
                "'reply_to_message_id' (from search_gmail/read_gmail_message) to send "
                "the email as a threaded reply instead of a new conversation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "intent_type": {
                        "type": "string",
                        "enum": [
                            "send_email",
                            "create_calendar_event",
                            "modify_document",
                            "create_regulatory_submission",
                            "send_message",
                            "delete_record",
                            "external_api_call",
                            "create_task",
                            "update_task",
                        ],
                        "description": "Type of action being requested.",
                    },
                    "title": {"type": "string", "description": "One-line summary of the action."},
                    "description": {
                        "type": "string",
                        "description": "Full description of what will happen if approved.",
                    },
                    "risk_level": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "Assessed risk level of the action.",
                        "default": "medium",
                    },
                    "payload": {
                        "type": "object",
                        "description": "Structured data for the action (e.g. email body, recipient).",
                    },
                    "expires_hours": {
                        "type": "integer",
                        "description": "Hours until this approval request expires (default 72).",
                        "default": 72,
                    },
                },
                "required": ["intent_type", "title", "description", "payload"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_email_draft",
            "description": (
                "Draft an email and save it to Communications → Email Drafts for the user to "
                "review, edit, and send. Use this whenever the user asks you to DRAFT, WRITE, or "
                "COMPOSE an email — this is the normal case. You write the full email body yourself "
                "and pass it as 'body' (use real line breaks between paragraphs). This does NOT send "
                "anything; it just files a draft the user can open on the Email Drafts page. "
                "RECIPIENT ADDRESS: always try to provide recipient_email. If you only know the "
                "name, the tool automatically looks the address up in the user's contacts — when "
                "exactly one match exists it is used; when none or several match, the tool tells "
                "you and you MUST ask the user which address to use before drafting again. "
                "ATTACHMENTS: pass generated filenames in 'attachments' to attach files from the "
                "Generated Files store. To attach a document that doesn't exist yet, create it "
                "FIRST with create_docx/generate_file, then pass the returned filename here. "
                "To attach a file from Google Drive AS-IS (formatting preserved, no changes), pass "
                "its Drive id or URL in 'drive_attachments' — a snapshot of the file's CURRENT "
                "state is taken immediately, so later Drive edits never alter the attachment. "
                "Native Google Docs/Sheets/Slides are exported to .docx/.xlsx/.pptx; everything "
                "else (PDF, Word, images) is attached byte-for-byte. "
                "SCHEDULING: if the email proposes, confirms or declines a meeting time, call "
                "get_calendar_events for the relevant days FIRST and offer only free slots — never "
                "a placeholder time with a note that you could not check the calendar. "
                "REPLYING TO AN EMAIL: pass reply_to_message_id (the Message ID from "
                "read_gmail_message) so the reply lands in the same thread. read_gmail_message "
                "shows a REPLY-ALL line listing everyone else on that message; when it is not "
                "empty and the user has not said which, ASK 'reply to the sender only, or reply "
                "all?' before drafting. For reply-all pass reply_all=true (the tool fills To "
                "and Cc from the message) — do not type the addresses yourself. "
                "Only use request_approval(intent_type='send_email') instead when the user explicitly "
                "asks you to SEND an email right now."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "The email subject line."},
                    "body": {
                        "type": "string",
                        "description": (
                            "The full email body you have written, salutation through sign-off, "
                            "with real line breaks (\\n) between paragraphs. End with a simple "
                            "sign-off line (e.g. the user's first name) — do NOT add a signature "
                            "block; the user's configured signature is appended automatically."
                        ),
                    },
                    "recipient_name": {"type": "string", "description": "Recipient's name, if known."},
                    "recipient_email": {"type": "string", "description": "Recipient's email address, if known."},
                    "cc": {"type": "string", "description": "CC recipients — comma-separated email addresses."},
                    "bcc": {"type": "string", "description": "BCC recipients — comma-separated email addresses."},
                    "reply_to_message_id": {
                        "type": "string",
                        "description": "When this is a reply: the Gmail Message ID being answered (from read_gmail_message / search_gmail). The reply is threaded under it.",
                    },
                    "reply_all": {
                        "type": "boolean",
                        "description": "With reply_to_message_id: address the sender and copy everyone else on that message (the user's own addresses excluded). Ask the user before choosing when the message had other recipients.",
                        "default": False,
                    },
                    "purpose": {"type": "string", "description": "One line on what the email accomplishes (optional)."},
                    "tone": {
                        "type": "string",
                        "enum": ["professional", "friendly", "formal", "concise", "empathetic", "persuasive"],
                        "description": "Tone of the email.",
                        "default": "professional",
                    },
                    "attachments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Filenames from the Generated Files store to attach (as returned by "
                            "create_docx/generate_file, e.g. 'ab12cd34_Report.docx'; the plain "
                            "display name also works). They are attached to the real email when "
                            "the user approves the send."
                        ),
                    },
                    "drive_attachments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Google Drive file ids or URLs to attach AS-IS. A snapshot of each "
                            "file's current state is taken now — the original on Drive is never "
                            "modified and later Drive edits don't change the attachment."
                        ),
                    },
                    "verified_sources": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Sources you ACTUALLY checked the email's factual claims against "
                            "(e.g. 'Company Context', 'KB: 2026-06-04 meeting notes'). REQUIRED "
                            "for status/snapshot-style emails — recorded on the draft as its "
                            "fact-check audit trail."
                        ),
                    },
                    "unverified_claims": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Every claim in the body you could NOT confirm against a source. "
                            "Shown to the user as warnings on the draft — never silently "
                            "include an unverified claim without listing it here."
                        ),
                    },
                },
                "required": ["subject", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_odoo",
            "description": (
                "READ data from the connected Odoo ERP — bank balances, customers, "
                "sales orders, invoices & bills, products/inventory, CRM leads, "
                "purchase orders, manufacturing orders, employees. Read-only and "
                "instant (no approval needed). Use for questions like 'what's our "
                "bank balance', 'open invoices for Acme', 'stock of part X'. For "
                "WRITES use propose_odoo_write instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dataset": {
                        "type": "string",
                        "enum": [
                            "bank_balances", "customers", "sales", "invoices",
                            "products", "leads", "purchases", "manufacturing", "employees",
                        ],
                        "description": "Which dataset to read.",
                    },
                    "search": {
                        "type": "string",
                        "description": "Optional name filter (e.g. a customer, order number, or product name).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max rows (default 20, max 100).",
                    },
                },
                "required": ["dataset"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_odoo_write",
            "description": (
                "Propose a WRITE to the connected Odoo ERP. This NEVER writes directly — "
                "it queues a pending approval the user must approve. Use for: confirming a "
                "quotation, registering an invoice payment, creating a CRM lead, logging an "
                "internal note on a record, updating fields on a record, or creating a contact."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "confirm_quotation",
                            "register_payment",
                            "create_lead",
                            "log_note",
                            "update_field",
                            "create_contact",
                        ],
                        "description": "Which Odoo write to perform.",
                    },
                    "params": {
                        "type": "object",
                        "description": (
                            "Action parameters. confirm_quotation: {order_id}. "
                            "register_payment: {move_id, amount?}. "
                            "create_lead: {name, contact_name?, email_from?, phone?, expected_revenue?, description?}. "
                            "log_note: {model, record_id, body}. "
                            "update_field: {model, record_id, values:{field:value}}. "
                            "create_contact: {name, email?, phone?, city?}."
                        ),
                    },
                },
                "required": ["action", "params"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_approvals",
            "description": (
                "View approval requests — pending items awaiting the user's "
                "decision, or resolved history. READ ONLY: only the user can "
                "approve or reject, on the Approvals page or in chat cards. "
                "Use status='pending' for open items."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["pending", "approved", "rejected", "expired", "cancelled"],
                        "description": "Filter by status. Omit for recent history of all statuses.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max rows (default 25, max 100).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_tasks",
            "description": (
                "Query the PMI task tracker. Without 'project' it lists the current "
                "user's own tasks, both on this computer and on the hub (where work "
                "is kept once the computer is signed in to it). With 'project' it "
                "lists EVERY task in that project, whoever owns it, sub-tasks indented "
                "under their parents — including shared projects that live on the hub. "
                "Use this to see inside a project. Hub rows carry an id usable with "
                "update_task."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": (
                            "Optional project name or id. Shared hub projects included. "
                            "Call list_projects first if you only have a name."
                        ),
                    },
                    "status": {
                        "type": "string",
                        "enum": ["backlog", "todo", "in_progress", "in_review", "done", "cancelled", "all"],
                        "description": "Filter by task status. 'all' returns every status.",
                        "default": "all",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical", "any"],
                        "description": "Filter by priority. 'any' skips priority filtering.",
                        "default": "any",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_regulatory_status",
            "description": (
                "Retrieve the current regulatory compliance status for VACTOR: "
                "regulatory document counts by status, open/in-progress CAPAs, "
                "and any documents past their review date. "
                "Use for questions about compliance posture, audit readiness, or CAPA status."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_web",
            "description": (
                "Search the internet using DuckDuckGo for current information, news, "
                "ONLY call this when the user explicitly asks to search the internet or look up "
                "current information online. Do NOT call for questions you can answer directly. "
                "Always cite the URLs you reference."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The web search query.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Number of results to return (1–10). Default 5.",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_page",
            "description": (
                "Fetch and read the text content of a specific web page URL. "
                "Use this to read the full content of a search result or any public URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The full URL to fetch.",
                    },
                },
                "required": ["url"],
            },
        },
    },
    # ── Google Workspace tools (read-only — only call when user explicitly asks) ─
    {
        "type": "function",
        "function": {
            "name": "search_gmail",
            "description": (
                "ONLY call this when the user explicitly asks to search, check, or find emails "
                "in their Gmail inbox. Do NOT call for general conversation or greetings. "
                "Uses Gmail search syntax (e.g. 'from:alice subject:VACTOR is:unread')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Gmail search query string.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Max emails to return (1–20). Default 10.",
                        "default": 10,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_gmail_message",
            "description": (
                "Read the full body of a Gmail message by its ID, plus the list of files attached "
                "to it (name, type, size). Inline signature images are listed separately and are "
                "not documents. Only call after search_gmail has returned results. To read what is "
                "INSIDE an attachment, call read_gmail_attachment."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "The Gmail message ID (from search_gmail results).",
                    },
                },
                "required": ["message_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_gmail_attachment",
            "description": (
                "Read the CONTENTS of a file attached to a Gmail message: Word (.docx), PDF, text, "
                "Markdown, CSV, and images/scanned PDFs (read with vision). Use this to pull figures, "
                "totals or terms out of an emailed document — an invoice total, a contract clause. "
                "Long files are paged: when the result says CONTINUES, call again with the given offset "
                "before drawing conclusions. Omit attachment_name when the email has exactly one file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "The Gmail message ID (from search_gmail or read_gmail_message).",
                    },
                    "attachment_name": {
                        "type": "string",
                        "description": "File name (or unique part of it) as listed by read_gmail_message.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Character offset to continue a long document from (default 0).",
                    },
                },
                "required": ["message_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_gmail_drafts",
            "description": (
                "List UNSENT drafts in the user's Gmail Drafts folder (id, to, subject, "
                "date, snippet). search_gmail does NOT see drafts — use this to find a "
                "draft the user mentions, or to audit a draft's claims before it is sent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "max_results": {
                        "type": "integer",
                        "description": "Max drafts to return (1–20). Default 10.",
                        "default": 10,
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_gmail_draft",
            "description": (
                "Read the full content of one UNSENT Gmail draft by its draft_id (from "
                "list_gmail_drafts). Use to review or fact-check a draft's claims "
                "against Company Context and the Knowledge Base BEFORE it is sent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "draft_id": {
                        "type": "string",
                        "description": "The Gmail draft ID (from list_gmail_drafts).",
                    },
                },
                "required": ["draft_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compile_company_timeline",
            "description": (
                "REQUIRED FIRST STEP for any time-bounded report (monthly/quarterly "
                "update, period review, 'what happened in June'). Compiles a dated, "
                "chronological evidence digest for the period from company records: "
                "meeting notes, tasks started/completed, workroom journal entries, "
                "documents added to the Knowledge Base, and email drafts. Use it to "
                "recognize starting events, finishing events, updates, improvements, "
                "patterns, and personnel changes — then cross-check against Company "
                "Context/KB, and ASK THE USER about anything unclear BEFORE drafting."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_date": {
                        "type": "string",
                        "description": "Period start, YYYY-MM-DD (inclusive).",
                    },
                    "end_date": {
                        "type": "string",
                        "description": "Period end, YYYY-MM-DD (inclusive).",
                    },
                },
                "required": ["start_date", "end_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_drive",
            "description": (
                "FIND files in Google Drive by keyword (full-text match) — returns "
                "names, links, and dates but does NOT read file contents. Use to "
                "locate a file or link it to the user. To answer questions ABOUT "
                "what's inside matching files, use search_drive_content instead; to "
                "browse folders use list_drive_folder. If this finds nothing, try "
                "search_drive_content — and vice versa."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Text to search for across file names and content.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Max files to return (1–20). Default 10.",
                        "default": 10,
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Include QMS/draft results — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_drive_folder",
            "description": (
                "List the contents (files and sub-folders) of a Google Drive folder. "
                "Use this when the user asks to list, browse, or see what is in a Drive folder. "
                "Call with no folder_id (or folder_id='root') to list the top-level My Drive. "
                "Use a folder ID from a previous list_drive_folder result to browse deeper. "
                "NOTE: top-level folders may live in a SHARED drive — call list_shared_drives first, "
                "then pass both folder_id and drive_id (= the shared drive's ID) to list its root."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "folder_id": {
                        "type": "string",
                        "description": "Drive folder ID to list. Use 'root' for the top level. Default is 'root'.",
                        "default": "root",
                    },
                    "drive_id": {
                        "type": "string",
                        "description": "Shared drive ID — required when listing the root of a shared drive (use the ID from list_shared_drives for both folder_id and drive_id).",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Max items to return (1–50). Default 50.",
                        "default": 50,
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Access the restricted QMS area / include draft files — ONLY after the user explicitly asked and you named the folder and got their confirmation.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_shared_drives",
            "description": (
                "List all Google shared (team) drives the account can access — these are the "
                "top-level drive trees that sit BESIDE My Drive and are invisible to "
                "list_drive_folder('root'). Use this FIRST when the user asks about top-level "
                "folders (e.g. Communications, Knowledge, Compliance) that don't appear in My Drive, "
                "then use list_drive_folder with the returned drive ID to browse inside."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_drive_annotations",
            "description": (
                "Read the REVIEW LAYER of a Google Drive file that read_drive_file "
                "cannot see: comment threads (author, anchored text, replies, "
                "resolved state — works on any Drive file) and, for native Google "
                "Docs, SUGGESTED EDITS from Suggesting mode rendered inline as "
                "{++insertion++} / {--deletion--}. Use when the user asks about "
                "comments, feedback, suggestions, tracked changes, or 'what did X "
                "say about this doc'. Note: the Docs API does not reveal who made "
                "a suggestion — only comments carry authors."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file id or a pasted document URL.",
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Read a QMS/draft file — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_document",
            "description": (
                "Read a scanned PDF or image (certificate, invoice, form, photo of a "
                "document) with VISION — the model looks at the pages directly, so it "
                "works where normal text extraction returns nothing. It also reads "
                "FIGURES: use it for a Gantt chart, timeline, plotted chart or diagram "
                "whose content is drawn rather than written, and pass 'instruction' "
                "saying what you need from it (e.g. 'the start and end date of every "
                "bar in the three Gantt charts') — that steers the pass that looks at "
                "the pages. Returns the "
                "transcribed text and, when a schema is given, structured JSON with "
                "null for fields not present (never invented). Source is exactly ONE "
                "of: drive_file_id, generated_filename, or attachment_name. A long "
                "document comes back one page at a time: when the reply says the "
                "document CONTINUES, call this again with the extraction_id and offset "
                "it gives you and keep going until you reach the end — that re-reads "
                "stored text and costs nothing. Never answer from a partial read."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "drive_file_id": {
                        "type": "string",
                        "description": "Drive file id or a pasted URL of the PDF/image.",
                    },
                    "generated_filename": {
                        "type": "string",
                        "description": "A file name from Generated Files (e.g. a workroom-pinned upload).",
                    },
                    "attachment_name": {
                        "type": "string",
                        "description": "Name of a file attached to this conversation.",
                    },
                    "schema": {
                        "type": "object",
                        "description": "Optional desired JSON shape, e.g. {\"vendor\": \"string\", \"total\": \"number\"}.",
                    },
                    "schema_name": {
                        "type": "string",
                        "description": "Name of a SAVED extraction schema (e.g. 'invoice', 'certificate', 'purchase_order', 'dd214') — preferred over writing a schema by hand when one fits.",
                    },
                    "instruction": {
                        "type": "string",
                        "description": "What you need from the document — a question to answer, or the detail to concentrate on. Always set it when the answer lives in a chart or figure; it is passed to the pass that looks at the pages.",
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Read a QMS/draft Drive file — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                    "extraction_id": {
                        "type": "string",
                        "description": "Continue an extraction you already ran: the id from a previous reply. Reads the stored transcription — no new vision run, no cost. Use with offset.",
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Character position to start reading from. Use the offset the previous reply told you to use.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_drive_content",
            "description": (
                "Search Google Drive by keyword AND READ the full text of the top "
                "matching files — use to answer questions about documents on Drive "
                "that have NOT been imported into the Knowledge Base. Heavier than "
                "search_drive (which only lists matches without reading them) — "
                "prefer search_drive when the user just wants to find/locate a file. "
                "Use search_knowledge_base for already-imported documents."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords or phrase to search for across Drive file names and content.",
                    },
                    "max_files": {
                        "type": "integer",
                        "description": "How many matching files to read (1–5). Default 3.",
                        "default": 3,
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Include QMS/draft files — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_drive_file",
            "description": (
                "Read the text content of a Google Drive file — including live Google "
                "Docs the user is currently writing. Call this whenever the user shares "
                "a Drive/Docs/Sheets link or asks for feedback, input, or recommendations "
                "on a document they're working on: read it, then give concrete suggestions. "
                "Works for Docs, Sheets (as CSV), Slides, PDFs, and plain text files. "
                "Long documents are returned in 30,000-character pages — when the result "
                "ends with a CONTINUE note, call again with the suggested offset to read "
                "the next page. NEVER review only the first page of a long document and "
                "present conclusions as complete — page through to the end first. "
                "NOTE: this returns the committed body text only — for comment threads "
                "and Suggesting-mode edits, call read_drive_annotations."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": (
                            "The Drive file ID (from search_drive results) OR a full pasted "
                            "URL like https://docs.google.com/document/d/<id>/edit — the ID "
                            "is extracted automatically."
                        ),
                    },
                    "offset": {
                        "type": "number",
                        "description": (
                            "Character position to start reading from (default 0). Use the "
                            "offset suggested in the CONTINUE note to read the next page of "
                            "a long document."
                        ),
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Read a QMS/draft file — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_recent_drive_files",
            "description": (
                "List the user's most recently modified Google Drive files (newest "
                "first). Call this when the user says 'help me with this document' or "
                "similar WITHOUT a link — the doc they mean is almost always at the top. "
                "Present the top few and confirm which one, then follow_drive_document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "max_results": {
                        "type": "integer",
                        "description": "How many files to list (default 8).",
                        "default": 8,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "follow_drive_document",
            "description": (
                "Follow a Google Doc/Drive file in THIS conversation for live "
                "collaboration: from then on its CURRENT contents are re-read "
                "automatically on every message, so you always see the user's latest "
                "edits. Use when the user wants ongoing help writing or revising a "
                "document. Accepts a file ID or a pasted URL. Use unfollow_drive_document "
                "to stop."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted Docs/Drive URL.",
                    },
                    "confirm_restricted": {
                        "type": "boolean",
                        "description": "Follow a QMS/draft file — ONLY after the user explicitly asked and you named the folder/file and got their confirmation.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "unfollow_drive_document",
            "description": "Stop following the live document in this conversation.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_drive_edit_permission",
            "description": (
                "Ask the user for permission to edit ONE specific Google Drive file "
                "directly. Call this BEFORE edit_drive_file whenever you don't already "
                "have permission for that exact file — permission is per file, so a "
                "document you were allowed to edit yesterday says nothing about the one "
                "in front of you now. This shows the user an Allow/Don't allow prompt "
                "naming the file; nothing is granted unless they click Allow. After "
                "calling this, STOP and wait for their decision — do not call it twice "
                "for the same file, and do not assume it was granted."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted Docs/Sheets/Drive URL.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "One short line telling the user what you intend to change and why.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_drive_file",
            "description": (
                "Edit a Google Drive file IN PLACE — the change appears in the user's "
                "real document immediately. Only works on files the user has already "
                "granted you permission for (request_drive_edit_permission); without a "
                "grant this refuses and nothing is changed. Google Docs support "
                "'append', 'replace' and 'overwrite'; Google Sheets support 'set_cells', "
                "'append', 'add_tab' (a new worksheet, optionally filled in the same "
                "call), 'set_dropdown' (a pick-list on a cell range) and 'move_tab' "
                "(reorder worksheets); Google Slides support 'replace', 'set_shape', "
                "'add_text_box', 'add_slide', 'retheme' (put the whole deck in the house "
                "theme where it is), 'copy_image' (pictures from another deck), 'add_image', "
                "'move_element', 'delete_element' (ANYTHING on a slide: a picture, shape, "
                "table or text box) and 'delete_slide'; "
                "plain-text/markdown files support all three text modes. "
                "TO GIVE AN EXISTING DECK THE HOUSE LOOK, NEVER REBUILD IT with create_deck: "
                "that keeps the words and loses every picture. Copy it with "
                "copy_drive_file, then 'retheme' the copy: every picture stays where it is. "
                "Word/Excel/PowerPoint files CANNOT be edited — call convert_drive_file "
                "first to make an editable Google copy. "
                "Prefer 'replace' over 'overwrite' — targeted changes are far safer, and "
                "'overwrite' throws the entire existing document away. Read the file "
                "first with read_drive_file (or read_deck for a presentation) so you know "
                "exactly what you are changing, and tell the user what you changed "
                "afterwards. Each 'replace' changes ONE occurrence and returns the "
                "surrounding text so you can confirm it landed — read that confirmation "
                "before deciding what to do next, and never repeat an edit you have not "
                "verified failed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted URL.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": [
                            "append", "replace", "overwrite", "set_cells", "add_tab",
                            "set_dropdown", "move_tab",
                            "set_shape", "add_text_box", "add_slide",
                            "retheme", "copy_image", "add_image", "move_element",
                            "delete_element", "delete_slide",
                        ],
                        "description": (
                            "append = add text at the end (or a row to a sheet); "
                            "replace = swap every occurrence of 'find' with 'replace'; "
                            "overwrite = discard the body and write 'text' instead; "
                            "set_cells = write 'values' into a spreadsheet 'cell_range'; "
                            "add_tab = add a new worksheet to a spreadsheet named 'text', "
                            "and when 'values' is given write those rows into it starting "
                            "at A1 (first row becomes the bold frozen header); "
                            "set_dropdown = put a pick-list on every cell of 'cell_range' "
                            "(tab name included, e.g. 'Tasks'!D2:D500) with the choices in "
                            "'values' as one row, e.g. [[\"Open\",\"Blocked\",\"Done\"]]; "
                            "set all_occurrences=true to allow typed values outside the list; "
                            "move_tab = move the worksheet named 'text' to the 1-based "
                            "'position' among the tabs; "
                            "set_shape = replace one deck text box, its object id in "
                            "'cell_range' and the new text in 'text'; "
                            "add_text_box = put a NEW text box on a slide — the SLIDE's "
                            "object id in 'cell_range', the text in 'text', a 'role' "
                            "for its styling and a 'box' for where it goes; "
                            "add_slide = add a WHOLE NEW slide built from one of the "
                            "fourteen deck layouts — pass 'slide' and optionally "
                            "'position'; "
                            "retheme = restyle the WHOLE deck in the house theme without "
                            "moving or removing anything: backgrounds, fonts and text "
                            "colours change, pictures and positions do not. Takes no other "
                            "argument. Do it on a copy (copy_drive_file) unless the user "
                            "asked for the original to change; "
                            "copy_image = copy pictures from another deck (or this one) "
                            "onto a slide — the target SLIDE's id in 'cell_range', the "
                            "deck they are in as 'source_file_id', and the pictures as "
                            "'source_ids'; each keeps its size and place unless 'box' "
                            "says where the one picture goes; "
                            "add_image = put a picture from a public web address on a "
                            "slide — the SLIDE's id in 'cell_range', the https address in "
                            "'text', and a 'box'; "
                            "move_element = move anything on a slide, its id in "
                            "'cell_range' and the new left and top in 'box' (add width "
                            "and height to resize it too); "
                            "delete_element = remove ONE thing from a slide, whatever it "
                            "is — a picture, shape, table, line, group or text box — its "
                            "id in 'cell_range'; "
                            "delete_slide = remove one slide, its object id in 'cell_range'."
                        ),
                    },
                    "source_file_id": {
                        "type": "string",
                        "description": (
                            "The deck the pictures are copied FROM (copy_image only): its "
                            "Drive file ID or pasted URL. It is only read, so it needs no "
                            "edit permission. Omit to copy within the same deck."
                        ),
                    },
                    "source_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "What to copy (copy_image only): the ids of pictures in the "
                            "source deck, as read_deck lists them. A SLIDE id copies every "
                            "picture on that slide; a group id every picture in the group."
                        ),
                    },
                    "slide": {
                        "type": "object",
                        "description": (
                            "The new slide (add_slide only): an 'archetype' naming one of "
                            "the fourteen layouts plus that layout's fields — exactly the "
                            "shape create_deck takes for one slide. Call "
                            "list_deck_archetypes first for the fields each accepts. The "
                            "deck's colours, fonts and classification mark are applied "
                            "automatically, so do not describe styling here."
                        ),
                        "properties": {
                            "archetype": {"type": "string"},
                            "headline": {"type": "string"},
                            "eyebrow": {"type": "string"},
                        },
                    },
                    "position": {
                        "type": "integer",
                        "description": (
                            "Where the new slide goes (add_slide) or where the tab goes (move_tab), counting from 1. "
                            "Omit to append it at the end."
                        ),
                    },
                    "role": {
                        "type": "string",
                        "enum": [
                            "footnote", "caption", "body", "detail", "callout",
                            "label", "figure", "heading",
                        ],
                        "description": (
                            "What the new text box IS (add_text_box only). Its font, size "
                            "and colour come from the deck's own theme — never specify "
                            "them yourself, and never try to match a look by eye."
                        ),
                    },
                    "box": {
                        "type": "object",
                        "description": (
                            "A place on the slide, in inches from its top-left: "
                            "{\"left\":0.56,\"top\":6.2,\"width\":11.7,\"height\":0.22}. "
                            "For add_text_box it is where the new box goes: read the deck "
                            "first — read_deck reports each element's position and size, "
                            "so pick an area that is actually empty; a box that overlaps "
                            "existing content is refused, and it may be omitted for role "
                            "'footnote', which has an obvious home. For add_image it is "
                            "the frame the picture is fitted inside. For copy_image it is "
                            "optional, and places the one picture being copied. For "
                            "move_element give the new left and top, plus width and "
                            "height only to resize."
                        ),
                        "properties": {
                            "left": {"type": "number"},
                            "top": {"type": "number"},
                            "width": {"type": "number"},
                            "height": {"type": "number"},
                        },
                    },
                    "text": {
                        "type": "string",
                        "description": (
                            "The text to append, or the full new body for overwrite. "
                            "For add_image, the picture's https address."
                        ),
                    },
                    "find": {
                        "type": "string",
                        "description": (
                            "Exact text to look for (replace mode). Case-sensitive, and "
                            "matched literally including spacing. If it occurs more than "
                            "once the edit is REFUSED and the matches are listed — make "
                            "'find' long enough to be unique (include the label or "
                            "sentence around it) rather than passing a bare run of "
                            "underscores, which every blank in a form shares."
                        ),
                    },
                    "replace": {
                        "type": "string",
                        "description": "Text to put in its place (replace mode). Empty string deletes it.",
                    },
                    "occurrence": {
                        "type": "integer",
                        "description": (
                            "Which match to change when 'find' appears several times, "
                            "counting from 1 in the order the refusal listed them. "
                            "Omit when 'find' is unique."
                        ),
                    },
                    "all_occurrences": {
                        "type": "boolean",
                        "description": (
                            "Change EVERY match at once. Only for a genuine global "
                            "rename, e.g. a company name that changed throughout. Never "
                            "use it to fill in a blank."
                        ),
                    },
                    "cell_range": {
                        "type": "string",
                        "description": (
                            "A1 range for Sheets, e.g. 'Ledger!A2:D5' (set_cells/append). "
                            "For Slides this carries an object id instead: the element's "
                            "for set_shape, move_element and delete_element; the SLIDE's "
                            "for add_text_box, add_image, copy_image and delete_slide."
                        ),
                    },
                    "values": {
                        "type": "array",
                        "description": "Rows of cell values for Sheets, e.g. [[\"2026-07-31\", 42]].",
                        "items": {"type": "array", "items": {"type": "string"}},
                    },
                    "confirm_cross_room": {
                        "type": "boolean",
                        "description": (
                            "Set true only after the user has confirmed they really want "
                            "you to edit a file that belongs to a different workroom. "
                            "Never set it pre-emptively."
                        ),
                    },
                },
                "required": ["file_id", "mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "convert_drive_file",
            "description": (
                "Turn a Word, Excel, PowerPoint, RTF or OpenDocument file on Drive into "
                "a native Google Doc/Sheet/Slides copy that can actually be edited. Use "
                "this the moment edit_drive_file reports a file is not native — do not "
                "ask the user to convert it by hand, and do not tell them to use "
                "'Open with Google Docs'. "
                "IMPORTANT: conversion creates a NEW file with a NEW id and link; the "
                "original is left exactly as it was. Use the new file_id for every "
                "subsequent read and edit, and give the user the new link so they are "
                "not looking at the untouched original while you edit the copy. "
                "The user's edit permission carries over automatically."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted URL of the file to convert.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_drive_edit_permissions",
            "description": (
                "List the Drive files the user has given you permission to edit. Use it "
                "to check whether you already have access before asking again, or when "
                "the user asks what you can change."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_deck",
            "description": (
                "Build a slide deck in the company's house style and save it, optionally "
                "uploading it to Google Drive where it opens as native Google Slides. Use "
                "this for any presentation, pitch deck, product briefing, demo deck, "
                "board update or investor material. "
                "Each slide picks an 'archetype' — a layout named for its structure, not "
                "its business purpose, so the same layouts serve a fundraise, a product "
                "briefing or a demo. Call list_deck_archetypes FIRST to see the available "
                "layouts and exactly which fields each one takes; passing fields an "
                "archetype does not use silently drops them. "
                "ALWAYS ASK THE USER which security classification the deck carries — "
                "open, confidential internal, confidential proprietary information, or "
                "confidential trade secret — and never guess it. The choice is stamped on "
                "every slide, so getting it wrong either leaks a marking onto an external "
                "deck or leaves a sensitive one unmarked. 'open' prints no mark at all. "
                "Write real content, never placeholder text. Headlines read best split in "
                "two: 'headline' renders white and 'headline_accent' renders in the "
                "accent colour immediately after it. Keep body text tight — long strings "
                "are shrunk to fit and will look cramped."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Deck filename, e.g. 'Series A Deck.pptx'. The extension is added if missing.",
                    },
                    "classification": {
                        "type": "string",
                        "enum": [
                            "open",
                            "confidential_internal",
                            "confidential_proprietary",
                            "confidential_trade_secret",
                        ],
                        "description": (
                            "Security marking stamped on every slide. ASK THE USER, do not "
                            "assume. open = no mark (safe for an outside audience); "
                            "confidential_internal = 'CONFIDENTIAL — INTERNAL'; "
                            "confidential_proprietary = 'CONFIDENTIAL — PROPRIETARY "
                            "INFORMATION'; confidential_trade_secret = 'CONFIDENTIAL — "
                            "TRADE SECRET', printed in red."
                        ),
                    },
                    "slides": {
                        "type": "array",
                        "description": (
                            "The slides in order. Every entry needs an 'archetype' plus that "
                            "archetype's own fields, as listed by list_deck_archetypes."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "archetype": {
                                    "type": "string",
                                    "description": "Layout name from list_deck_archetypes, e.g. 'cover'.",
                                },
                            },
                            "required": ["archetype"],
                        },
                    },
                    "upload": {
                        "type": "boolean",
                        "description": (
                            "Upload to Google Drive as a native Google Slides deck the user "
                            "can open and edit. Defaults to true when Google is connected."
                        ),
                    },
                },
                "required": ["filename", "classification", "slides"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_deck_archetypes",
            "description": (
                "List the slide layouts create_deck understands, with the fields each one "
                "accepts. Call this before building a deck, or before adding a slide to an "
                "existing one with edit_drive_file mode 'add_slide', so every slide uses "
                "fields that actually render."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_deck",
            "description": (
                "Read a Google Slides deck: its title, canvas size, slide count, and "
                "EVERYTHING on every slide — text, pictures, shapes, tables, lines and "
                "groups — each with the object id needed to change it AND its position "
                "and size in inches. Use this before editing a deck — the positions are "
                "how you find a clear area for a new text box — and to answer questions "
                "about a presentation's contents. A picture is listed, not shown: to "
                "know what it is a picture OF, call look_at_slide. Edit the deck "
                "afterwards with edit_drive_file using mode 'set_shape', 'add_text_box', "
                "'add_slide', 'retheme', 'copy_image', 'add_image', 'move_element', "
                "'delete_element' or 'delete_slide'. When the user asks for something to "
                "be ADDED to a slide, add a text box; do not fold it into an existing box "
                "and call it new. For a whole new slide use 'add_slide', which builds it "
                "from a deck layout."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted URL of the presentation.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "look_at_slide",
            "description": (
                "Look at a slide of a Google Slides deck, or at one picture on it, and be "
                "told what it shows. read_deck tells you a picture is there and where; "
                "this tells you what it is a picture of — a CAD render, an exploded view, "
                "a certification mark, a logo, a chart — and reads any words in it. Use "
                "it before removing, copying or describing pictures, and whenever the "
                "user refers to something by what it looks like. Pass 'slide' to see the "
                "whole slide as a person would; add 'element_id' to look at one picture "
                "alone, which is how you tell two pictures on the same slide apart. Ask a "
                "'question' when you are looking for something in particular. Each look "
                "costs a vision read, so look at the slides that matter, not all of them "
                "by habit."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted URL of the presentation.",
                    },
                    "slide": {
                        "type": "string",
                        "description": "Which slide: its number counting from 1, or its slide id from read_deck.",
                    },
                    "element_id": {
                        "type": "string",
                        "description": (
                            "Look at this one picture alone, by its id from read_deck. "
                            "'slide' is not needed with it."
                        ),
                    },
                    "question": {
                        "type": "string",
                        "description": (
                            "What you want to know, e.g. 'Is there a certification or "
                            "compliance mark here, and where on the slide?'. Omit for a "
                            "plain description."
                        ),
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "copy_drive_file",
            "description": (
                "Make a copy of a Google Drive file — a Doc, Sheet or Slides deck — beside "
                "the original, to work on without touching the original. Everything comes "
                "across as it is, pictures included. Use it whenever the user wants a new "
                "version of something that exists: a deck restyled in the house theme "
                "(copy it, then edit_drive_file mode 'retheme'), a variant for another "
                "audience, last quarter's report as the start of this one. "
                "The copy is a NEW file with a NEW id and link: use the new file_id for "
                "everything after, and give the user the new link. The user's edit "
                "permission on the original carries over to the copy; if they had not "
                "given one, ask for it on the new id before editing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id": {
                        "type": "string",
                        "description": "Drive file ID or full pasted URL of the file to copy.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Name for the copy. Omit for 'Copy of <original name>'.",
                    },
                },
                "required": ["file_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_to_knowledge_base",
            "description": (
                "Add a file to the Knowledge Base so it becomes searchable and citable. "
                "Use when the user asks to save/import/add a file to the KB. Two sources: "
                "a Google Drive file (pass drive_file_id — an ID or pasted URL; use "
                "search_drive or list_recent_drive_files to find it) or a generated file "
                "(pass generated_filename from Generated Files). Duplicates are detected "
                "and reported. Never imports as a regulated document — the user does that "
                "manually on the Knowledge Base page."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "drive_file_id": {
                        "type": "string",
                        "description": "Google Drive file ID or full pasted URL (for Drive files).",
                    },
                    "generated_filename": {
                        "type": "string",
                        "description": "Exact filename of a generated file (for files Gerry created).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional Knowledge Base title (defaults to the file name).",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional category name (created if missing).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_drive_backup_status",
            "description": (
                "Verify the company Google Drive backup is current. Reads the GCS "
                "backup bucket (read-only) for the last backup write, object count and "
                "size, compares against the live Shared Drive, and reports a "
                "CURRENT/STALE verdict plus which files changed since the last backup. "
                "Use when the user asks whether the Drive is backed up or how fresh "
                "the backup is."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_calendar_events",
            "description": (
                "Read the user's Google Calendar for a date range. Call this whenever "
                "availability matters: the user asks what is scheduled, or an email or "
                "message you are drafting proposes, confirms or declines a meeting time, "
                "or asks whether they are free. Check it BEFORE suggesting any day or time "
                "in a draft, and propose only slots with nothing booked. You DO have "
                "calendar access through this tool — never tell the user you cannot see "
                "their calendar; if the tool reports Google is disconnected, say that. "
                "Do not call it for greetings or unrelated questions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "days_behind": {
                        "type": "integer",
                        "description": "Days before today to include (default 0).",
                        "default": 0,
                    },
                    "days_ahead": {
                        "type": "integer",
                        "description": "Days ahead to include (default 7).",
                        "default": 7,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_contacts",
            "description": (
                "Look up a person's contact details (email, phone, company). Use when "
                "the user asks about a contact or 'who is our contact at <company>'. "
                "Searches both PMI's own contacts (derived from email + manual entries) "
                "and Google Contacts."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Name, email address, or company to search for.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_contacts",
            "description": (
                "Add one or more contacts to PMI's own Contacts page (Communications → "
                "Contacts — Gerry's local contact store, NOT Odoo and NOT Google "
                "Contacts). Use when the user asks to save, import, or add people to "
                "their contacts. Existing entries with the same email are updated. "
                "For Odoo CRM contacts use propose_odoo_write instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "contacts": {
                        "type": "array",
                        "description": "The contacts to add.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "email": {"type": "string", "description": "Email address (required)."},
                                "name": {"type": "string", "description": "Full name."},
                                "company": {"type": "string", "description": "Company or organization."},
                                "notes": {"type": "string", "description": "Free-text notes (role, phone, context)."},
                            },
                            "required": ["email"],
                        },
                    },
                },
                "required": ["contacts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_google_sheet",
            "description": (
                "ONLY call this when the user explicitly provides a spreadsheet ID or asks "
                "to read data from a specific Google Sheet. "
                "Requires a spreadsheet ID (found in the URL between /d/ and /edit)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "spreadsheet_id": {
                        "type": "string",
                        "description": "The Google Sheets spreadsheet ID (from the URL between /d/ and /edit).",
                    },
                    "range": {
                        "type": "string",
                        "description": "Cell range to read, e.g. 'Sheet1' or 'Sheet1!A1:Z100'. Default 'Sheet1'.",
                        "default": "Sheet1",
                    },
                },
                "required": ["spreadsheet_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_google_tasks",
            "description": (
                "ONLY call this when the user explicitly asks to see their Google Tasks "
                "or tasks from Google Workspace. Do NOT call for PMI internal tasks — "
                "use get_tasks for those."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "max_results": {
                        "type": "integer",
                        "description": "Max tasks to return per list (default 25).",
                        "default": 25,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_meetings",
            "description": (
                "List the user's recent meeting notes — the transcripts Little Gerry "
                "captured live from meeting audio, plus any recordings or notes the "
                "user imported. Call this when the user asks about a past meeting or "
                "call ('what did we cover last week', 'my last meeting with them'). "
                "Returns titles, dates and whether each has been summarised; use "
                "read_meeting for the contents."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "How many recent meetings to list (1–25). Default 10.",
                        "default": 10,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_meetings",
            "description": (
                "Search the user's meeting notes and transcripts by keyword. Use when "
                "the user asks what was said or decided about a topic, or who said "
                "something, in a meeting. Searches titles, summaries and the full "
                "transcript text."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Words to look for — a topic, company, person, or phrase.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max meetings to return (1–15). Default 5.",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_meeting",
            "description": (
                "Read one meeting note in full — summary, decisions, action items, next "
                "steps, attendees, and the transcript. Use after list_meetings or "
                "search_meetings, or whenever the user asks what happened in a specific "
                "meeting. Identify it by meeting_id (preferred) or by a title/query."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "meeting_id": {
                        "type": "string",
                        "description": "The UUID of the meeting note (preferred).",
                    },
                    "query": {
                        "type": "string",
                        "description": "A title or keyword identifying the meeting, if the id is unknown.",
                    },
                    "include_transcript": {
                        "type": "boolean",
                        "description": "Include the raw transcript as well as the summary. Default true.",
                        "default": True,
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_file_template",
            "description": (
                "Fetch the company's required structure/format for a document type "
                "from the shared templates folder on Drive. ALWAYS call this before "
                "creating a document with generate_file or create_docx (types like "
                "memo, SOP, letter, report, meeting-minutes). If a template exists, "
                "follow it exactly. Even when no template matches, the company STYLE "
                "GUIDE is returned — apply it so every document looks uniform."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_type": {
                        "type": "string",
                        "description": "Document type, e.g. 'memo', 'SOP', 'letter', 'report'.",
                    },
                },
                "required": ["file_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_workroom",
            "description": (
                "Create a new Workroom — a persistent co-work space with a goal, "
                "pinned artifacts, a dedicated conversation, and a progress "
                "journal. Use when the user asks to set up a room / workspace "
                "for an ongoing effort (a submission, an audit, a fundraise). "
                "After creating, you can pin items with add_to_workroom."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Room title, e.g. '510(k) Submission'.",
                    },
                    "goal": {
                        "type": "string",
                        "description": "What the room is working toward (one or two sentences).",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_to_workroom",
            "description": (
                "Pin an artifact to a Workroom (persistent co-work space) so it is "
                "carried into every future conversation turn in that room. Use when "
                "the user says to pin/add/keep something in the room, or when an "
                "artifact is clearly central to the room's goal. In a room "
                "conversation the current room is used automatically; otherwise (or "
                "to target another room) pass workroom_title."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "drive_doc", "kb_doc", "generated_file", "note",
                            "email_thread", "task", "odoo_record", "regulatory_doc",
                            "budget", "website",
                        ],
                        "description": (
                            "Artifact kind. Use 'note' for DURABLE facts or decisions that "
                            "should stay visible every turn (e.g. 'Predicate device: K123456') "
                            "— for dated progress events use log_workroom_progress instead. "
                            "Use 'website' for a source worth returning to: put the URL in "
                            "ref_id and what it is in label. When research findings matter, "
                            "pin the SOURCE as a website plus a short note, rather than one "
                            "long note holding everything. "
                            "For 'budget' pass the budget title as label (ref_id optional) — "
                            "Gerry's writes to a pinned budget auto-journal in the room."
                        ),
                    },
                    "label": {
                        "type": "string",
                        "description": (
                            "Short human-readable label, e.g. 'QMS Manual draft' or 'IQT "
                            "mission page'. For notes, the note text itself — keep a note to "
                            "one or two sentences; split anything longer into several pins."
                        ),
                    },
                    "ref_id": {
                        "type": "string",
                        "description": "Reference: full URL for a website, Drive file ID, KB document id, generated filename, Gmail thread id, task id, etc. Omit for notes.",
                    },
                    "workroom_title": {
                        "type": "string",
                        "description": "Target room title (fuzzy matched). Omit inside a room conversation.",
                    },
                },
                "required": ["kind", "label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_workroom_items",
            "description": (
                "List a Workroom's goal, pinned artifacts, and recent journal "
                "entries. In a room conversation the current room is used "
                "automatically; otherwise pass workroom_title (or omit to see "
                "which rooms exist)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "workroom_title": {
                        "type": "string",
                        "description": "Room title (fuzzy matched). Omit inside a room conversation.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_from_workroom",
            "description": (
                "Unpin an item from a Workroom. Identify the item by its label "
                "(case-insensitive) or ref_id. In a room conversation the current "
                "room is used automatically; otherwise pass workroom_title. "
                "Ambiguous matches are listed so you can be precise."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "label": {
                        "type": "string",
                        "description": "Label (or ref_id) of the pinned item to remove.",
                    },
                    "workroom_title": {
                        "type": "string",
                        "description": "Target room title (fuzzy matched). Omit inside a room conversation.",
                    },
                },
                "required": ["label"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_workroom",
            "description": (
                "Update a Workroom's goal or title, or archive/reactivate it "
                "(status). Archived rooms stop injecting context but keep their "
                "history. In a room conversation the current room is used "
                "automatically; otherwise pass workroom_title. Archive only when "
                "the user asks."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "New goal text."},
                    "new_title": {"type": "string", "description": "New room title."},
                    "status": {
                        "type": "string",
                        "enum": ["active", "archived"],
                        "description": "Set 'archived' to close the room, 'active' to restore it.",
                    },
                    "workroom_title": {
                        "type": "string",
                        "description": "Target room title (fuzzy matched). Omit inside a room conversation.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_workroom_progress",
            "description": (
                "Append a DATED progress entry to a Workroom's journal — a shared "
                "timeline of what you and the user have accomplished (events, not "
                "facts: for durable facts/decisions pin a 'note' with "
                "add_to_workroom). Log when a milestone is reached, a decision is "
                "made, or the user asks you to note progress. Keep entries to one "
                "crisp sentence. In a room conversation the current room is used "
                "automatically."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entry": {
                        "type": "string",
                        "description": "One-sentence progress note, e.g. 'Finished section 4 of the risk analysis'.",
                    },
                    "workroom_title": {
                        "type": "string",
                        "description": "Target room title (fuzzy matched). Omit inside a room conversation.",
                    },
                },
                "required": ["entry"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_budgets",
            "description": (
                "List the user's personal budgets (Manage Budgets page): title, "
                "total spent, allotment, remaining, and whether you have "
                "permission to write entries. Personal financial-management "
                "aids — NOT the company's official books. No arguments."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_budget",
            "description": (
                "Read one budget in full: summary (total / allotment / "
                "remaining), per-category spend, and the ledger entries. "
                "Always allowed (read-only). The budget lives as a Google "
                "Sheet on the user's Drive — the sheet is re-checked so you "
                "see edits made directly in Sheets."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_budget",
            "description": (
                "Create a new personal budget for the user: a standardized "
                "Google Sheet in the company's shared budgets folder on Drive "
                "plus a card on the Manage Budgets page. Self-serve — no "
                "approval needed. Note: your permission to write ENTRIES "
                "into it stays OFF until the user enables it on the budget's "
                "page."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Budget title, e.g. 'Lab consumables H2'.",
                    },
                    "allotment": {
                        "type": "number",
                        "description": "Optional spending allotment (total budget amount).",
                    },
                    "categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional starting category names.",
                    },
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_budget_entry",
            "description": (
                "Append an entry to a budget's ledger (written "
                "straight into the Google Sheet, Source='gerry'). Use the "
                "status to say whether the money has actually moved: "
                "'Spent' for money already gone, 'Allocated' to set money "
                "aside for a cost that is committed but not yet paid, "
                "'Collected' for money received, 'Expected' for money "
                "invoiced or forecast but not yet in. Allocated and Expected "
                "do not count as spend; Allocated does reduce what is left "
                "to promise. REQUIRES "
                "the per-budget 'Let Gerry manage entries' permission — if "
                "it's off, tell the user to flip the toggle on the Manage "
                "Budgets page. Linked external sheets are always read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "What the money is for, e.g. 'Stainless fittings — McMaster'.",
                    },
                    "amount": {
                        "type": "number",
                        "description": "Amount as a positive number. The status says which way it flows.",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["Spent", "Allocated", "Collected", "Expected"],
                        "description": (
                            "Spent = money out, already gone (the default). "
                            "Allocated = money out, committed but not yet paid. "
                            "Collected = money in, received. "
                            "Expected = money in, not yet collected."
                        ),
                    },
                    "date": {
                        "type": "string",
                        "description": "Entry date YYYY-MM-DD. Defaults to today.",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional category (use one of the budget's categories when it fits).",
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional short note.",
                    },
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                },
                "required": ["description", "amount"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_budget_entry",
            "description": (
                "Change an existing ledger entry (identified by its "
                "description; date/amount disambiguate). Requires the "
                "per-budget 'Let Gerry manage entries' permission PLUS "
                "confirm=true — only after the user has explicitly confirmed "
                "the exact change. The sheet row is re-read first, so an "
                "entry edited in Sheets meanwhile is never clobbered."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "Current description of the entry to change (matched against the ledger).",
                    },
                    "match_amount": {
                        "type": "number",
                        "description": "Current amount — REQUIRED when several entries share a description.",
                    },
                    "match_date": {
                        "type": "string",
                        "description": "Current date YYYY-MM-DD — further disambiguation if needed.",
                    },
                    "new_description": {"type": "string"},
                    "new_amount": {"type": "number"},
                    "new_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "new_category": {"type": "string"},
                    "new_note": {"type": "string"},
                    "new_status": {
                        "type": "string",
                        "enum": ["Spent", "Allocated", "Collected", "Expected"],
                        "description": (
                            "Move the entry between planned and actual — e.g. "
                            "'Allocated' to 'Spent' when a committed cost is "
                            "finally paid, or 'Expected' to 'Collected' when "
                            "an invoice is settled."
                        ),
                    },
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                    "confirm": {
                        "type": "boolean",
                        "description": "Must be true, and only after the user explicitly confirmed the change.",
                    },
                },
                "required": ["description", "confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_budget_entry",
            "description": (
                "Delete ONE ledger entry (identified by description; "
                "date/amount disambiguate — ambiguous matches are listed, "
                "nothing deleted). Requires the per-budget 'Let Gerry manage "
                "entries' permission PLUS confirm=true — only after the user "
                "explicitly confirmed THIS deletion."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "Description of the entry to delete.",
                    },
                    "match_amount": {
                        "type": "number",
                        "description": "Amount — REQUIRED when several entries share a description.",
                    },
                    "match_date": {
                        "type": "string",
                        "description": "Date YYYY-MM-DD — further disambiguation if needed.",
                    },
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                    "confirm": {
                        "type": "boolean",
                        "description": "Must be true, and only after the user explicitly confirmed this deletion.",
                    },
                },
                "required": ["description", "confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_budget_snapshot",
            "description": (
                "Instant answer to 'how much is left on X?' — one-line "
                "spent/allotment/remaining per budget, straight from the "
                "cached mirror (no sheet calls, no waiting). For the full "
                "ledger or a guaranteed-fresh read use read_budget instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit for a snapshot of every budget.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_budget_allotment",
            "description": (
                "Set or clear a budget's ALLOTMENT — the funds actually issued, "
                "which Remaining is measured against. Pass amount as a number to "
                "set it, or clear=true to blank it (no allotment; Remaining then "
                "shows nothing). Touches only the Settings tab; the ledger and the "
                "estimate are untouched. Requires the per-budget 'Let Gerry manage "
                "entries' permission PLUS confirm=true after the user explicitly "
                "agreed to the exact figure."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number", "description": "The new allotment. Omit when clear=true."},
                    "clear": {"type": "boolean", "description": "Blank the allotment instead of setting one."},
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                    "confirm": {"type": "boolean", "description": "Must be true, and only after the user explicitly confirmed the figure."},
                },
                "required": ["confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_budget_estimate",
            "description": (
                "Read a budget's cost ESTIMATE — the plan for a contract or "
                "R&D effort before the money exists (kept apart from the "
                "ledger). Lines by phase and kind (Labor/Materials/Travel/"
                "Subcontract/Other), the mode (Simple sum or government Cost "
                "build-up with Fringe/Overhead/G&A/Fee rates), and the totals."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_estimate_line",
            "description": (
                "Add one line to a budget's cost estimate (NOT the ledger — no "
                "money moves). Give qty and unit_cost (hours × rate, units × "
                "price) or a flat amount. Requires the per-budget 'Let Gerry "
                "manage entries' permission."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {"type": "string", "description": "What the line is for, e.g. 'Mechanical engineer'."},
                    "kind": {
                        "type": "string",
                        "enum": ["Labor", "Materials", "Travel", "Subcontract", "Other"],
                        "description": "Cost bucket. Labor is the base for fringe/overhead in Cost build-up mode.",
                    },
                    "qty": {"type": "number", "description": "Hours or units."},
                    "unit_cost": {"type": "number", "description": "Rate per hour or price per unit."},
                    "amount": {"type": "number", "description": "Flat amount — use when qty × unit_cost does not apply."},
                    "phase": {"type": "string", "description": "Optional grouping: Base, Option 1, Year 2, CLIN 0001…"},
                    "category": {"type": "string", "description": "One of the budget's categories (see read_budget). Blank falls back to the kind when committed."},
                    "note": {"type": "string"},
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                },
                "required": ["description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_estimate_line",
            "description": (
                "Change ONE estimate line (matched by description; phase "
                "disambiguates). Requires the per-budget permission PLUS "
                "confirm=true after the user agreed to the exact change."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {"type": "string", "description": "Description of the line to change."},
                    "match_phase": {"type": "string", "description": "Phase — when the same description sits in several phases."},
                    "new_description": {"type": "string"},
                    "new_kind": {"type": "string", "enum": ["Labor", "Materials", "Travel", "Subcontract", "Other"]},
                    "new_qty": {"type": "number"},
                    "new_unit_cost": {"type": "number"},
                    "new_amount": {"type": "number", "description": "Flat amount; clears qty/unit_cost unless those are also given."},
                    "new_phase": {"type": "string"},
                    "new_category": {"type": "string"},
                    "new_note": {"type": "string"},
                    "budget_title": {"type": "string"},
                    "confirm": {"type": "boolean", "description": "Must be true, and only after the user explicitly confirmed this change."},
                },
                "required": ["description", "confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_estimate_line",
            "description": (
                "Delete ONE estimate line (matched by description; phase "
                "disambiguates; ambiguous matches are listed, nothing "
                "deleted). Requires the per-budget permission PLUS "
                "confirm=true after the user explicitly confirmed THIS deletion."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "match_phase": {"type": "string"},
                    "budget_title": {"type": "string"},
                    "confirm": {"type": "boolean"},
                },
                "required": ["description", "confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_estimate_rates",
            "description": (
                "Set how a budget's estimate is totalled: mode 'Simple' (sum "
                "of lines) or 'Cost build-up' (labor → Fringe % → Overhead % → "
                "other direct costs → G&A % → Contingency % → Fee %), and the "
                "percentages. Contingency is taken on the cost; fee on cost plus "
                "contingency. Only the fields given are changed. Requires the "
                "per-budget permission."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["Simple", "Cost build-up"]},
                    "fringe_pct": {"type": "number", "description": "Percent, e.g. 30 for 30%."},
                    "overhead_pct": {"type": "number"},
                    "ga_pct": {"type": "number"},
                    "fee_pct": {"type": "number"},
                    "contingency_pct": {"type": "number", "description": "Reserve on the cost, e.g. 10 for 10%."},
                    "budget_title": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "commit_budget_estimate",
            "description": (
                "The contract was AWARDED: write every estimate line (and, in "
                "Cost build-up mode, the Fringe/Overhead/G&A/Fee pools) to the "
                "ledger as Allocated rows, and by default set the allotment to "
                "the estimate total. The estimate stays as the baseline. "
                "Refuses if already committed unless force=true. Requires the "
                "per-budget permission PLUS confirm=true after the user "
                "explicitly agreed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "budget_title": {"type": "string"},
                    "set_allotment": {"type": "boolean", "description": "Default true — make the estimate total the allotment."},
                    "force": {"type": "boolean", "description": "Add a second set of Allocated rows even though one exists."},
                    "confirm": {"type": "boolean"},
                },
                "required": ["confirm"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_invoice_from_email",
            "description": (
                "File an invoice attachment from a Gmail message into the "
                "company's '<Company> Invoices' folder on Drive, where the "
                "invoice sheet's daily 9am pipeline ingests it (OCR, sheet "
                "row, budget totals). Bytes are preserved exactly. Find the "
                "message with search_gmail first. The company folder is "
                "matched from the sender or the company arg — never created: "
                "new companies must be set up from the invoice sheet's PMI "
                "Control Panel. Never writes to the invoice workbook itself."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message_id": {
                        "type": "string",
                        "description": "Gmail message id (from search_gmail / read_gmail_message).",
                    },
                    "company": {
                        "type": "string",
                        "description": "Company folder hint, e.g. 'Northwind'. Omit to match from the sender.",
                    },
                    "attachment_filename": {
                        "type": "string",
                        "description": "Which attachment to file when the email has several.",
                    },
                },
                "required": ["message_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_budget_to_odoo",
            "description": (
                "ADVISORY side-by-side of a personal budget's tracked "
                "spending vs Odoo ERP actuals (vendor bills, customer "
                "invoices, or sales) matching a search term. Read-only, no "
                "approval. The two track different things and may "
                "legitimately differ — present it as a cross-check, never a "
                "reconciliation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "budget_title": {
                        "type": "string",
                        "description": "Budget title (fuzzy matched). Omit if the user has exactly one budget.",
                    },
                    "dataset": {
                        "type": "string",
                        "enum": ["invoices", "purchases", "sales"],
                        "description": "Odoo side to compare: invoices = accounting moves incl. vendor bills (default), purchases = POs (needs the Purchase module), sales = sales orders.",
                    },
                    "search": {
                        "type": "string",
                        "description": "Odoo name/partner filter, e.g. the vendor. Defaults to the budget title.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_file",
            "description": (
                "Generate a downloadable file and save it to the server. "
                "Use this when the user asks you to create a report, export data, "
                "write a document, or produce any output they can download. "
                "Before writing a business document, call get_file_template with the "
                "document type and follow the returned structure. "
                "Returns a download URL the user can click."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Filename with extension, e.g. 'report.md' or 'tasks.csv'. Allowed: .txt .md .csv .json. For a spreadsheet use create_xlsx; for a Word document use create_docx.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Full text content to write into the file.",
                    },
                },
                "required": ["filename", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_docx",
            "description": (
                "Create a Microsoft Word (.docx) document and save it to the server's "
                "Generated Files area so the user can download it. Use this whenever the "
                "user asks for a Word document, a formatted report, a memo, a weekly update, "
                "meeting notes, or any deliverable that should be a .docx. "
                "Before writing, call get_file_template with the document type and follow "
                "the returned STRUCTURE. STYLING: by default the document is set in the "
                "Precisian Medical design system (Archivo + JetBrains Mono, embedded; "
                "black/white with one red accent; hairline-ruled tables and numbered rows) "
                "— this applies to weekly updates, briefings, tech specs, memos, reports, "
                "meeting notes and every other ordinary deliverable, and in that mode the "
                "'font' and 'accent_color' fields are ignored. Anything FDA, QMS, "
                "risk-management or regulatory (SOPs, CAPAs, 510(k)/PMA material, DHF/DMR, "
                "risk files, design controls, quality manuals, technical files, validation "
                "protocols) keeps the plain controlled-document styling instead: pass "
                "style='controlled' (it is also detected from the filename/title/banner), "
                "and there the template's fonts, header/footer and accent colours are "
                "honoured via the layout fields. Headers/footers and the cover banner work "
                "in both modes. The "
                "'content' field accepts lightweight Markdown: '# '/'## '/'### ' headings; "
                "'- ' or '* ' bullets; '1. ' numbered items; '**bold**'; blank lines "
                "separate paragraphs; and pipe tables ('| A | B |' rows). Put a "
                "'| --- | --- |' separator after the first row to style it as a column-"
                "header row; OMIT the separator for label/value grids (metadata blocks) "
                "— their label columns (1st, 3rd) render as labels. "
                "CHARTS: a fenced block starting with ```chart and containing a JSON spec "
                "renders a real axis chart (PNG, design-system styling) inline where the "
                "block sits: {\"type\": \"column\"|\"bar\"|\"line\"|\"stacked_bar\"|\"pie\"|"
                "\"scatter\", \"title\", \"subtitle\"?, \"categories\": [x labels], "
                "\"series\": [{\"name\", \"values\": [numbers]}], \"unit\"?: \"$\"|\"%\"|"
                "\"kPa\"…, \"x_label\"?, \"y_label\"?, \"y_min\"?, \"y_max\"?, "
                "\"show_values\"?: bool, \"source\"?}. Scatter uses series[].points: "
                "[[x,y],…]. Use a chart whenever numbers are compared across categories "
                "or over time — never draw one from block characters or ASCII. "
                "Returns a download URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Filename, e.g. 'Weekly Update.docx'. The .docx extension is added if missing.",
                    },
                    "style": {
                        "type": "string",
                        "enum": ["brand", "controlled"],
                        "description": "'brand' (default) = Precisian Medical design system, for all ordinary deliverables. 'controlled' = plain controlled-document styling for FDA / QMS / risk-management / regulatory documents (the design system is NOT applied to those).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional document title rendered as a heading at the top.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Document body as lightweight Markdown (see tool description for supported syntax).",
                    },
                    "font": {
                        "type": "string",
                        "description": "Base font name for body text, e.g. 'Calibri' or 'Arial'. Honoured only when style='controlled'.",
                    },
                    "font_size": {
                        "type": "number",
                        "description": "Optional base font size in points, e.g. 11.",
                    },
                    "header_left": {
                        "type": "string",
                        "description": "Optional page-header left text, e.g. the document title.",
                    },
                    "header_right": {
                        "type": "string",
                        "description": "Optional page-header right text, e.g. 'SOP-011 | v0.1'.",
                    },
                    "footer_left": {
                        "type": "string",
                        "description": "Optional page-footer left text, e.g. 'CONFIDENTIAL – INTERNAL USE ONLY'. 'Page X of Y' is added on the right automatically.",
                    },
                    "accent_color": {
                        "type": "string",
                        "description": "Hex color (no #) for banners, table header rows and label cells, e.g. '0A2F41' (PMI navy) or '064E44' (PMI teal). Honoured only when style='controlled'.",
                    },
                    "banner_label": {
                        "type": "string",
                        "description": "Optional title-block banner: small top line, e.g. 'QMS DOCUMENTATION'. Renders a full-width colored block at the top of page 1.",
                    },
                    "banner_title": {
                        "type": "string",
                        "description": "Banner main title (large bold white), e.g. 'SOP-011 — Supplier Control'. When using the banner, do NOT repeat the title in content.",
                    },
                    "banner_subtitle": {
                        "type": "string",
                        "description": "Banner subtitle line, e.g. 'Standard Operating Procedure'.",
                    },
                    "cover_logo": {
                        "type": "boolean",
                        "description": "Embed the PMI 'Spaceman Black' company logo centred at the top of page 1 (required by the investor-update templates).",
                    },
                    "to_drive": {
                        "type": "string",
                        "enum": ["google_doc", "file"],
                        "description": (
                            "Also put the document on the user's Google Drive. 'google_doc' "
                            "converts it into a native Google Doc that opens in the Docs editor — "
                            "use this whenever the user asks for a Google Doc, something 'in Drive', "
                            "or something to share/edit with others. 'file' uploads the .docx as-is. "
                            "Omit for a download-only Word file (the default)."
                        ),
                    },
                    "folder_id": {
                        "type": "string",
                        "description": "With to_drive: the Drive folder id to place it in. Omit for My Drive.",
                    },
                },
                "required": ["filename", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_chart",
            "description": (
                "Render a real axis chart (bar, column, line, stacked bar, pie or scatter) "
                "as a PNG image in the company design system and save it to Generated "
                "Files; optionally upload it to Drive. Use this when the user wants a chart "
                "on its own (to paste into something, attach, or look at). For a chart "
                "INSIDE a Word document or Google Doc use a ```chart block in create_docx "
                "instead — same spec. Never imitate a chart with block characters or ASCII."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "e.g. 'burn-vs-plan.png'. The extension is added if missing."},
                    "chart": {
                        "type": "object",
                        "description": (
                            "{type, title, subtitle?, categories: [x labels], series: [{name, values: [numbers]}], "
                            "unit? ('$', '%', 'kPa'…), x_label?, y_label?, y_min?, y_max?, show_values?, source?}. "
                            "scatter: series[].points = [[x, y], …] and no categories. pie: exactly one series."
                        ),
                    },
                    "width_in": {"type": "number", "description": "Width in inches (default 6.5)."},
                    "height_in": {"type": "number", "description": "Height in inches (default 3.6)."},
                    "to_drive": {"type": "boolean", "description": "Also upload the PNG to the user's Google Drive."},
                    "folder_id": {"type": "string", "description": "With to_drive: Drive folder id."},
                },
                "required": ["filename", "chart"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_xlsx",
            "description": (
                "Create a spreadsheet — a real Excel (.xlsx) workbook with one or more "
                "sheets, each with a header row and data rows — and save it to the "
                "Generated Files area. Use this for any tabular deliverable: a tracker, "
                "a schedule, a comparison, a budget table, an export of tasks or "
                "contacts. Numbers are written as numbers so formulas and sorting work; "
                "the header row is bold and frozen; columns are sized to their content. "
                "Cell values starting with '=' are written as formulas. "
                "With to_drive='google_sheet' it is converted into a native Google Sheet "
                "the user can open and edit — use that whenever they ask for a Google "
                "Sheet or something 'in Drive'. Returns a download URL (and the Drive link)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Workbook filename, e.g. 'Vendor Tracker.xlsx'. The extension is added if missing.",
                    },
                    "sheets": {
                        "type": "array",
                        "description": "The worksheets in order. At least one.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "Tab name (max 31 chars)."},
                                "columns": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Header row labels, left to right.",
                                },
                                "rows": {
                                    "type": "array",
                                    "description": "Data rows; each row is a list of cell values (string, number, boolean or null) in column order.",
                                    "items": {"type": "array", "items": {}},
                                },
                            },
                            "required": ["title", "columns", "rows"],
                        },
                    },
                    "to_drive": {
                        "type": "string",
                        "enum": ["google_sheet", "file"],
                        "description": (
                            "Also put it on Google Drive: 'google_sheet' converts to a native "
                            "Google Sheet; 'file' uploads the .xlsx as-is. Omit for download only."
                        ),
                    },
                    "folder_id": {
                        "type": "string",
                        "description": "With to_drive: the Drive folder id to place it in. Omit for My Drive.",
                    },
                },
                "required": ["filename", "sheets"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_google_form",
            "description": (
                "Create a Google Form — a survey, questionnaire, feedback form, RSVP or "
                "sign-up sheet — on the user's Google Drive. Returns the editor link (for "
                "the user) and the responder link (to send to people). Write real "
                "questions; for choice questions supply the options. Question types: "
                "short_text, paragraph, multiple_choice (pick one), checkboxes (pick "
                "many), dropdown, linear_scale (low/high 0-1 to 2-10 with optional end "
                "labels), date, time, and section (a page break with a heading). "
                "Responses are collected by Google and viewed in the form's Responses tab; "
                "this tool does not read them."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Form title, shown to respondents."},
                    "description": {"type": "string", "description": "Intro text under the title."},
                    "questions": {
                        "type": "array",
                        "description": "Questions in order.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "The question text."},
                                "type": {
                                    "type": "string",
                                    "enum": [
                                        "short_text", "paragraph", "multiple_choice", "checkboxes",
                                        "dropdown", "linear_scale", "date", "time", "section",
                                    ],
                                },
                                "description": {"type": "string", "description": "Help text under the question."},
                                "required": {"type": "boolean"},
                                "options": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "For multiple_choice / checkboxes / dropdown.",
                                },
                                "other_option": {"type": "boolean", "description": "Add an 'Other…' free-text choice (not for dropdown)."},
                                "low": {"type": "integer", "description": "linear_scale start: 0 or 1 (default 1)."},
                                "high": {"type": "integer", "description": "linear_scale end: 2-10 (default 5)."},
                                "low_label": {"type": "string"},
                                "high_label": {"type": "string"},
                            },
                            "required": ["title", "type"],
                        },
                    },
                    "collect_email": {
                        "type": "boolean",
                        "description": "Record each respondent's verified Google account email. Default false (anonymous).",
                    },
                    "folder_id": {
                        "type": "string",
                        "description": "Drive folder id to place the form in. Omit for My Drive.",
                    },
                },
                "required": ["title", "questions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "upload_to_drive",
            "description": (
                "Upload a previously generated file (from the Generated Files area) to the "
                "user's Google Drive. Provide the server filename returned by create_docx, "
                "create_xlsx or generate_file (e.g. the value after '/api/files/'). Optionally "
                "place it inside a Drive folder by id. With as_google=true a .docx/.xlsx/.csv/"
                ".pptx/.txt/.md is converted into a native Google Doc/Sheet/Slides the user "
                "can edit in the browser — use that whenever they want it 'as a Google Doc', "
                "'in Drive' or shared for editing. Returns the Google Drive link. Requires "
                "the user to have connected Google with write access."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "The server filename in the Generated Files area, e.g. 'a1b2c3d4_Weekly Update.docx'.",
                    },
                    "drive_name": {
                        "type": "string",
                        "description": "Optional name to give the file in Google Drive. Defaults to the original filename without the internal id prefix.",
                    },
                    "folder_id": {
                        "type": "string",
                        "description": "Optional Google Drive folder id to upload into. Omit to upload to the Drive root.",
                    },
                    "as_google": {
                        "type": "boolean",
                        "description": "Convert to the native Google format (Doc / Sheet / Slides) instead of storing the file as-is. Default false.",
                    },
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": (
                "Update an existing Little Gerry task — change its status (e.g. mark "
                "it done), priority, title, or description, or move it under another "
                "task with `parent` (making it a sub-task) — here or on the hub. Use "
                "get_tasks first to find the task_id. To DELETE a task, pass "
                "action='delete' with confirm=true, but only after the user has "
                "explicitly confirmed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "The task's id (from get_tasks)."},
                    "title": {"type": "string", "description": "New title."},
                    "description": {"type": "string", "description": "New description."},
                    "parent": {
                        "type": "string",
                        "description": (
                            "Title or id of an EXISTING task in the same project to move "
                            "this one under, making it a sub-task. Pass 'none' to make "
                            "it a top-level task again. Ids and history are kept."
                        ),
                    },
                    "status": {
                        "type": "string",
                        "enum": ["backlog", "todo", "in_progress", "in_review", "done", "cancelled"],
                        "description": "New status — 'done' completes the task.",
                    },
                    "priority": {
                        "type": "string",
                        "enum": ["low", "medium", "high", "critical"],
                        "description": "New priority.",
                    },
                    "action": {
                        "type": "string",
                        "enum": ["delete"],
                        "description": "Pass 'delete' to remove the task (requires confirm=true).",
                    },
                    "confirm": {
                        "type": "boolean",
                        "description": "Must be true for delete, only after the user explicitly confirmed.",
                    },
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_scheduled_tasks",
            "description": (
                "List the user's recurring scheduled tasks (standing instructions "
                "Little Gerry runs on a schedule), with ids, recurrence, next run, "
                "last outcome, what the last run produced (Drive links, files) and "
                "the start of its output. When the user mentions a weekly update, "
                "monthly report or a file that appeared on Drive on a schedule, call "
                "this FIRST — it is almost always one of these runs. Pass `task` to "
                "read one task's full last output. Use before manage_scheduled_task."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Title or id of one task to read in full (standing instruction, links, complete last output).",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_scheduled_task",
            "description": (
                "Create, update, enable, disable, or delete a recurring scheduled "
                "task — a standing instruction Little Gerry runs daily/weekly/monthly "
                "at a local time (e.g. 'check for new FDA guidance every morning'). "
                "A task may carry STEPS: an ordered procedure where each step is "
                "something to do, or an IF with a condition and what to do THEN and "
                "OTHERWISE — 'if any invoice is over 30 days unpaid, draft a reminder "
                "and make a task; otherwise note that all is current'. Use steps "
                "whenever the user describes branching or a sequence rather than one "
                "report. Created inside a workroom conversation, the task auto-binds "
                "to that room: runs post into the room chat and journal. "
                "delete/disable require confirm=true after the user explicitly confirms."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "update", "enable", "disable", "delete"],
                        "description": "What to do.",
                    },
                    "task_id": {"type": "string", "description": "Required for update/enable/disable/delete (from list_scheduled_tasks)."},
                    "title": {"type": "string", "description": "Task title (create/update)."},
                    "prompt": {"type": "string", "description": "The natural-language instruction to run each time (create/update). With steps, this is the overall goal; the steps are the procedure."},
                    "steps": {
                        "type": "array",
                        "description": (
                            "The procedure, in order (create/update; an empty list clears it). "
                            "Each item is {\"kind\": \"do\", \"text\": str} or "
                            "{\"kind\": \"if\", \"condition\": str, \"then\": [str, ...], \"otherwise\": [str, ...]}. "
                            "Conditions and actions are plain English; Gerry checks the condition with tools at run time."
                        ),
                        "items": {"type": "object"},
                    },
                    "frequency": {"type": "string", "enum": ["daily", "weekly", "monthly"], "description": "Recurrence (default weekly)."},
                    "day_of_week": {"type": "integer", "description": "0=Monday .. 6=Sunday (weekly)."},
                    "day_of_month": {"type": "integer", "description": "1..31 (monthly; clamped to month length)."},
                    "hour": {"type": "integer", "description": "Local hour 0-23 (default 8)."},
                    "minute": {"type": "integer", "description": "Minute 0-59 (default 0)."},
                    "confirm": {"type": "boolean", "description": "Must be true for delete/disable, only after the user explicitly confirmed."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_generated_files",
            "description": (
                "List the files in the Generated Files store (name, size, modified), "
                "newest first — files created by create_docx/generate_file. Use to "
                "find exact filenames for upload_to_drive, add_to_knowledge_base, or "
                "email attachments."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_app_overview",
            "description": (
                "One-shot snapshot of the app: version/build and counts of "
                "conversations, tasks, KB documents, scheduled tasks, generated "
                "files, and pending approvals. Use for 'what version am I running' "
                "or a quick status check."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]

# Project timeline and canvas tools live in their own module because they need
# the project access rules; their schemas belong in the same list as the rest.
from services.agent import project_tools as _project_tools  # noqa: E402
from services.agent import notes_tools as _notes_tools  # noqa: E402
from services.agent import brain_tools as _brain_tools  # noqa: E402
from services.agent import pipeline_tools as _pipeline_tools  # noqa: E402
from services.agent import finance_tools as _finance_tools  # noqa: E402
from services.agent import skills_tools as _skills_tools  # noqa: E402
from services.agent import truth_tools as _truth_tools  # noqa: E402

TOOL_DEFINITIONS.extend(_project_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_notes_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_brain_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_pipeline_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_finance_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_skills_tools.TOOL_DEFINITIONS)
TOOL_DEFINITIONS.extend(_truth_tools.TOOL_DEFINITIONS)


# ── Tool implementations ───────────────────────────────────────────────────────

async def execute_search_knowledge_base(ctx: ToolContext, args: dict[str, Any]) -> str:
    query = str(args.get("query", "")).strip()
    top_k = min(int(args.get("top_k", 5)), 10)

    if not query:
        return "Error: query must not be empty."

    try:
        embedding = await ctx.embedding_service.embed(query)
    except Exception as exc:
        return f"Knowledge base search unavailable: {exc}"

    chunk_repo = DocumentChunkRepository(ctx.db)
    results = await chunk_repo.vector_search(embedding, top_k=top_k)

    if not results:
        return "No relevant documents found for that query."

    # Fetch document titles for the returned chunks
    from sqlalchemy import select
    from models.db.document import Document

    doc_ids = list({chunk.document_id for chunk, _ in results})
    doc_rows = await ctx.db.execute(
        select(Document.id, Document.title).where(Document.id.in_(doc_ids))
    )
    doc_title_map = {row.id: row.title for row in doc_rows}

    lines = [f"Found {len(results)} relevant document chunk(s):\n"]
    for i, (chunk, similarity) in enumerate(results, 1):
        title = doc_title_map.get(chunk.document_id, "Unknown document")
        score_pct = round(similarity * 100, 1)
        lines.append(
            f"[{i}] \"{title}\" "
            f"(chunk {chunk.chunk_index}, page {chunk.page_number}, score {score_pct}%)\n"
            f"{chunk.content}"
        )
    lines.append(
        "\n(To read one of these documents in full — every section — call "
        "read_knowledge_base_document with its document_id.)"
    )
    return "\n\n".join(lines)


async def execute_read_knowledge_base_document(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Return the FULL text of a single Knowledge Base document, start to finish.

    Unlike search_knowledge_base (which returns only the few most-similar chunks),
    this reads the entire document so the model can summarize, review, or analyze
    it without missing any sections. Resolve by document_id (preferred) or a
    title/query.
    """
    from pathlib import Path
    from sqlalchemy import select, func
    from models.db.document import Document

    MAX_CHARS = 120_000

    doc_repo = DocumentRepository(ctx.db)
    chunk_repo = DocumentChunkRepository(ctx.db)

    doc = None
    raw_id = args.get("document_id")
    if raw_id:
        try:
            doc = await doc_repo.get_active(uuid.UUID(str(raw_id)))
        except (ValueError, AttributeError):
            doc = None

    query = str(args.get("query", "")).strip()
    if doc is None and query:
        # Try a case-insensitive partial title match first.
        rows = await ctx.db.execute(
            select(Document)
            .where(Document.deleted_at.is_(None))
            .where(func.lower(Document.title).like(f"%{query.lower()}%"))
            .limit(1)
        )
        doc = rows.scalars().first()
        # Fall back to semantic search to locate the best-matching document.
        if doc is None:
            try:
                embedding = await ctx.embedding_service.embed(query)
                hits = await chunk_repo.vector_search(embedding, top_k=1)
                if hits:
                    doc = await doc_repo.get_active(hits[0][0].document_id)
            except Exception:
                doc = None

    if doc is None:
        return (
            "No matching Knowledge Base document found. Provide a valid document_id "
            "(from manage_knowledge_base) or a clearer title."
        )

    # Prefer the exact stored file (preserves headings/structure); fall back to chunks.
    full_text = ""
    try:
        from services.documents.ingestion import _decrypt_file, _extract_text

        extension = Path(doc.file_name or "").suffix.lower() or ".bin"
        raw = _decrypt_file(doc.id, extension)
        full_text = _extract_text(raw, doc.mime_type)
    except Exception:
        full_text = ""

    if not full_text.strip():
        # Reconstruct from stored chunks, removing the token overlap between them.
        from services.documents.ingestion import CHUNK_OVERLAP, WORDS_PER_TOKEN

        overlap_words = int(CHUNK_OVERLAP / WORDS_PER_TOKEN)
        chunks = await chunk_repo.get_by_document(doc.id)
        words: list[str] = []
        for i, ch in enumerate(chunks):
            cw = ch.content.split()
            words.extend(cw if i == 0 else cw[overlap_words:])
        full_text = " ".join(words)

    if not full_text.strip():
        return f'Document "{doc.title}" has no readable text content.'

    truncated = len(full_text) > MAX_CHARS
    body = full_text[:MAX_CHARS]
    header = f'Full text of Knowledge Base document "{doc.title}" (id {doc.id}):\n\n'
    footer = (
        "\n\n[Note: this document is very long and was truncated here. Use "
        "search_knowledge_base for specific details beyond this point.]"
        if truncated
        else ""
    )
    return header + body + footer


async def execute_request_kb_deletion(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Stage a confirm/cancel popup for deleting a KB document.

    This NEVER deletes anything server-side. It resolves the target document and
    sets ``ctx.pending_confirmation`` to a ``confirm_delete`` frame, which the
    agent loop emits to the client. The deletion is performed by the frontend
    only after the user clicks Confirm in the popup.
    """
    from sqlalchemy import select
    from models.db.document import Document

    repo = DocumentRepository(ctx.db)

    doc = None
    raw_id = args.get("document_id")
    if raw_id:
        try:
            doc_id = uuid.UUID(str(raw_id))
        except (ValueError, TypeError):
            return "Error: document_id is not a valid id. Use manage_knowledge_base list to find the correct id."
        doc = await repo.get_active(doc_id)
        if doc is None:
            return "No active knowledge base document found with that id. It may have already been deleted."
    else:
        query = str(args.get("query") or args.get("title") or "").strip()
        if not query:
            return "Error: provide a document_id (preferred) or a title/query to identify the document to delete."
        rows = (
            await ctx.db.execute(
                select(Document)
                .where(Document.deleted_at.is_(None), Document.title.ilike(f"%{query}%"))
                .order_by(Document.created_at.desc())
                .limit(10)
            )
        ).scalars().all()
        if not rows:
            return f'No knowledge base document matches "{query}". Nothing was deleted.'
        if len(rows) > 1:
            options = "\n".join(f"- {d.id} | {d.title}" for d in rows)
            return (
                "Several documents match. Ask the user which one they mean, then call "
                "request_kb_deletion again with the exact document_id:\n" + options
            )
        doc = rows[0]

    ctx.pending_confirmation = {
        "type": "confirm_delete",
        "target": "kb_document",
        "document_id": str(doc.id),
        "title": doc.title,
    }
    return (
        f'A confirmation popup is now shown to the user asking them to permanently delete '
        f'"{doc.title}" from the knowledge base. The document is only removed if they confirm '
        f"there. Stop and wait for their decision — do not call this tool again for this document."
    )


async def execute_create_task(ctx: ToolContext, args: dict[str, Any]) -> str:
    title = str(args.get("title", "")).strip()[:500]
    if not title:
        return "Error: task title must not be empty."

    description = args.get("description")
    priority_raw = str(args.get("priority", "medium")).lower()
    priority = priority_raw if priority_raw in ("low", "medium", "high", "critical") else "medium"

    due_date: datetime | None = None
    if raw_due := args.get("due_date"):
        try:
            due_date = datetime.fromisoformat(str(raw_due)).replace(tzinfo=timezone.utc)
        except ValueError:
            pass

    project = None
    wanted_project = str(args.get("project") or "").strip()
    wanted_parent = str(args.get("parent") or "").strip()
    if wanted_project:
        project, problem = await _project_tools._resolve_project(
            ctx.db, ctx.user_id, wanted_project, "editor"
        )
        if project is None:
            # Not here. A shared project lives only on the hub, so the task has
            # to be made there too — a local row would be invisible to everyone
            # else on it, which is the opposite of what was asked for.
            shared = await _project_tools.find_hub_project(
                ctx.db, ctx.user_id, wanted_project
            )
            if shared is not None:
                return await _create_task_on_hub(
                    ctx, shared, title, description, priority, due_date, wanted_parent
                )
            return problem
    elif await _hub_is_record(ctx):
        # No project named. Once this computer is signed in to the hub that is
        # where the person's own work is kept; a row made here would only be
        # seen here.
        return await _create_task_on_hub(
            ctx, None, title, description, priority, due_date, wanted_parent
        )

    parent_task: Task | None = None
    if wanted_parent:
        from sqlalchemy import or_, select

        if project is not None:
            pool = list(
                (
                    await ctx.db.execute(
                        select(Task).where(Task.project_id == project.id)
                    )
                )
                .scalars()
                .all()
            )
        else:
            pool = list(
                (
                    await ctx.db.execute(
                        select(Task).where(
                            or_(
                                Task.created_by == ctx.user_id,
                                Task.assignee_id == ctx.user_id,
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
        parent_task, choices = _project_tools._match_parent(
            pool, wanted_parent, lambda t: t.title, lambda t: t.id
        )
        if choices:
            listed = ", ".join(f'"{t.title}"' for t in choices[:5])
            return (
                f'Error: more than one task is called "{wanted_parent}": {listed}. '
                "Ask which one this belongs under, then use that task's exact "
                "title or its id. Nothing was created."
            )
        if parent_task is None:
            parent_task = Task(
                title=wanted_parent[:500],
                status=TaskStatus.TODO,
                priority=TaskPriority.MEDIUM,
                project_id=project.id if project is not None else None,
                source_conversation_id=ctx.conversation_id,
                created_by=ctx.user_id,
                assignee_id=ctx.user_id,
            )
            ctx.db.add(parent_task)
            await ctx.db.flush()

    task = Task(
        title=title,
        description=description,
        status=TaskStatus.TODO,
        priority=TaskPriority(priority),
        due_date=due_date,
        parent_task_id=parent_task.id if parent_task is not None else None,
        project_id=(
            project.id
            if project is not None
            else (parent_task.project_id if parent_task is not None else None)
        ),
        source_conversation_id=ctx.conversation_id,
        source_ref=(
            {
                "kind": "conversation",
                "id": str(ctx.conversation_id),
                "label": "The chat this came from",
                "url": None,
            }
            if ctx.conversation_id
            else None
        ),
        created_by=ctx.user_id,
        assignee_id=ctx.user_id,
    )
    ctx.db.add(task)
    await ctx.db.flush()
    await ctx.db.refresh(task)

    due_str = f", due {due_date.date()}" if due_date else ""
    where = f' in "{project.name}"' if project is not None else ""
    under = f' under "{parent_task.title}"' if parent_task is not None else ""
    return (
        f"Task created{where}{under}: \"{task.title}\" "
        f"[priority={priority}{due_str}, id={task.id}]"
    )


async def _hub_is_record(ctx: ToolContext) -> bool:
    """True on a desktop that is signed in to the hub. Never true on the hub itself."""
    from config import settings as _settings
    from services.hub import client as hub

    if _settings.hub_mode or not hub.configured():
        return False
    return await hub.get_link(ctx.db, ctx.user_id) is not None


async def _create_task_on_hub(
    ctx: ToolContext,
    project: dict[str, Any] | None,
    title: str,
    description: str | None,
    priority: str,
    due_date: datetime | None,
    wanted_parent: str = "",
) -> str:
    """Make the task on the hub: in the shared project, or as the person's own."""
    project_id = str(project.get("id")) if project is not None else None
    parent_id: str | None = None
    parent_title = ""
    if wanted_parent:
        path = f"/tasks?project_id={project_id}" if project_id else "/tasks"
        payload, problem = await _project_tools._hub_get(ctx.db, ctx.user_id, path)
        if payload is None:
            return problem
        rows = payload if isinstance(payload, list) else payload.get("items") or []
        found, choices = _project_tools._match_parent(
            rows, wanted_parent, lambda t: t.get("title"), lambda t: t.get("id")
        )
        if choices:
            listed = ", ".join(f'"{c.get("title")}"' for c in choices[:5])
            where = f' in "{project.get("name")}"' if project is not None else ""
            return (
                f'Error: more than one task{where} is called '
                f'"{wanted_parent}": {listed}. Ask which one this belongs under, '
                "then use that task's exact title or its id. Nothing was created."
            )
        if found is None:
            made = await _hub_post_task(
                ctx, {"title": wanted_parent[:500], "project_id": project_id}
            )
            if isinstance(made, str):
                return made
            found = made
        parent_id = str(found.get("id"))
        parent_title = str(found.get("title"))
        if project_id is None and found.get("project_id"):
            project_id = str(found["project_id"])

    body = {
        "title": title,
        "description": description,
        "project_id": project_id,
        "parent_task_id": parent_id,
        "priority": priority,
        "due_date": due_date.isoformat() if due_date else None,
    }
    created = await _hub_post_task(ctx, body)
    if isinstance(created, str):
        return created
    due_str = f", due {due_date.date()}" if due_date else ""
    under = f' under "{parent_title}"' if parent_id else ""
    where = (
        f'in the shared project "{project.get("name")}"' if project is not None else "on the hub"
    )
    return (
        f'Task created {where}{under}: "{title}" '
        f"[priority={priority}{due_str}, id={created.get('id')}]"
    )


async def _hub_post_task(ctx: ToolContext, body: dict[str, Any]) -> dict[str, Any] | str:
    """The new task as the hub stored it, or a message saying why there isn't one."""
    from services.hub import client as hub

    try:
        resp = await hub.request(ctx.db, ctx.user_id, "POST", "/tasks", json_body=body)
    except hub.HubError as exc:
        return f"Error: could not reach the hub to add the task: {exc}"
    if resp.status_code not in (200, 201):
        return (
            f'Error: the hub refused "{body.get("title")}" '
            f"({resp.status_code}). {resp.text[:200]}"
        )
    return resp.json()


async def _resolve_recipient_email(ctx: ToolContext, name: str) -> tuple[str | None, list[str]]:
    """Look up a recipient's email by name in Gerry's contacts + Google Contacts.

    Returns ``(email, candidates)``: a single confident match, or the list of
    ambiguous candidates (as "Name <email>" strings) when 0 or >1 match.
    """
    import asyncio
    from services.email_contacts import get_contacts, search_contacts_store
    from services.google_service import contacts_search, get_credentials

    found: dict[str, str] = {}  # email -> display name
    try:
        store = await get_contacts(ctx.db)
        for c in search_contacts_store(store, name, 5):
            email = (c.get("email") or "").lower()
            if email:
                found.setdefault(email, c.get("name") or "")
    except Exception:
        pass
    if get_credentials():
        try:
            google = await asyncio.get_event_loop().run_in_executor(
                None, lambda: contacts_search(name, 5)
            )
            for c in google or []:
                email = (c.get("email") or "").lower()
                if email:
                    found.setdefault(email, c.get("name") or "")
        except Exception:
            pass

    candidates = [f"{n} <{e}>" if n else e for e, n in found.items()]
    if len(found) == 1:
        return next(iter(found)), candidates
    return None, candidates


async def execute_create_email_draft(ctx: ToolContext, args: dict[str, Any]) -> str:
    from models.db.email_draft import EmailDraft

    _TONES = {"professional", "friendly", "formal", "concise", "empathetic", "persuasive"}

    subject = str(args.get("subject", "")).strip()[:500]
    body = str(args.get("body", "")).strip()
    if not subject:
        return "Error: email subject must not be empty."
    if not body:
        return "Error: email body must not be empty — write the full email and pass it as 'body'."

    recipient_name = str(args.get("recipient_name", "")).strip() or None
    recipient_email = str(args.get("recipient_email", "")).strip() or None
    cc = str(args.get("cc", "")).strip()[:500] or None
    bcc = str(args.get("bcc", "")).strip()[:500] or None
    resolved_note = ""

    # A reply: thread it, and under reply-all take To/Cc from the message itself.
    reply_to_message_id = str(args.get("reply_to_message_id") or "").strip() or None
    reply_all = bool(args.get("reply_all"))
    thread_id: str | None = None
    if reply_to_message_id:
        import asyncio

        from services.google_service import get_credentials, gmail_get_message, reply_recipients

        if not get_credentials():
            return _google_not_connected()
        try:
            msg = await asyncio.get_event_loop().run_in_executor(
                None, lambda: gmail_get_message(reply_to_message_id)
            )
        except Exception as exc:  # noqa: BLE001
            return f"Could not read message {reply_to_message_id} to reply to it: {exc}. No draft was filed."
        thread_id = msg.get("thread_id") or None
        who = await asyncio.get_event_loop().run_in_executor(None, lambda: reply_recipients(msg))
        if reply_all:
            recipient_email = who["reply_all_to"] or recipient_email
            cc = who["reply_all_cc"] or None
            resolved_note = " (reply-all: recipients taken from the message)"
        elif not recipient_email:
            recipient_email = who["to"] or who["reply_all_to"] or None
        if recipient_email and not recipient_name:
            sender = str(msg.get("from", ""))
            if recipient_email.lower() in sender.lower():
                recipient_name = sender.split("<")[0].strip().strip('"') or None
        if not subject.lower().startswith("re:") and msg.get("subject"):
            subject = f"Re: {str(msg['subject']).strip()}"[:500]

    # The user's configured signature (Settings → Inbox → Signature: gmail /
    # custom / none) is appended to every Gerry draft.
    try:
        from services.email_signature import apply_signature, resolve_signature
        body = apply_signature(body, await resolve_signature(ctx.db))
    except Exception:
        pass  # signature is best-effort — never block the draft

    # No address given — resolve it from contacts when it's obvious; otherwise
    # the model must ask the user rather than filing an unsendable draft.
    if not recipient_email and recipient_name:
        match, candidates = await _resolve_recipient_email(ctx, recipient_name)
        if match:
            recipient_email = match
            resolved_note = f" (address {match} found in contacts)"
        elif candidates:
            return (
                f"Cannot draft yet: several contacts match \"{recipient_name}\": "
                + "; ".join(candidates[:5])
                + ". Ask the user which address to use, then call create_email_draft "
                "again with that recipient_email."
            )
        else:
            return (
                f"Cannot draft yet: no email address found for \"{recipient_name}\" in "
                "the user's contacts. Ask the user for the recipient's email address, "
                "then call create_email_draft again with recipient_email filled in."
            )

    purpose = (str(args.get("purpose", "")).strip() or subject)[:2000]
    tone_raw = str(args.get("tone", "professional")).strip().lower()
    tone = tone_raw if tone_raw in _TONES else "professional"

    # Attachments — resolve names against the Generated Files store. Accept the
    # exact safe name or a plain display name (matched by suffix, unique only).
    att_arg = args.get("attachments") or []
    if isinstance(att_arg, str):
        att_arg = [att_arg]
    attachments: list[dict] = []
    for raw_name in att_arg[:10]:
        want = str(raw_name).strip().lstrip("/")
        if want.startswith("api/files/"):
            want = want[len("api/files/"):]
        if not want:
            continue
        path = (_GENERATED_FILES_DIR / want).resolve()
        if str(path).startswith(str(_GENERATED_FILES_DIR.resolve())) and path.is_file():
            safe_name = path.name
        else:
            candidates = [
                p.name
                for p in _GENERATED_FILES_DIR.glob("*")
                if p.is_file() and p.name.lower().endswith("_" + want.lower())
            ] if _GENERATED_FILES_DIR.is_dir() else []
            if len(candidates) == 1:
                safe_name = candidates[0]
            elif len(candidates) > 1:
                return (
                    f"Cannot attach '{want}': several generated files match "
                    f"({', '.join(candidates[:5])}). Pass the exact filename."
                )
            else:
                return (
                    f"Cannot attach '{want}': no such file in Generated Files. "
                    "Create it first with create_docx/generate_file, then pass the "
                    "filename it returns."
                )
        display = re.sub(r"^[0-9a-f]{8}_", "", safe_name)
        attachments.append({"filename": safe_name, "display_name": display})

    # Drive attachments — snapshot each file's CURRENT state into the Generated
    # Files store so the attachment is frozen even if Drive edits continue. The
    # original file on Drive is never touched. Native Google formats export to
    # Office equivalents; everything else downloads byte-for-byte.
    drive_refs = args.get("drive_attachments") or []
    if isinstance(drive_refs, str):
        drive_refs = [drive_refs]
    if drive_refs:
        import asyncio

        from services.google_service import drive_download_bytes, get_credentials
        from services.live_document import extract_drive_file_id

        if not get_credentials():
            return _google_not_connected()
        _GENERATED_FILES_DIR.mkdir(exist_ok=True)
        for ref in drive_refs[:10]:
            fid = extract_drive_file_id(str(ref).strip())
            if not fid:
                return f"Error: '{ref}' is not a Google Drive file id or URL."
            try:
                blob = await asyncio.get_event_loop().run_in_executor(
                    None, lambda f=fid: drive_download_bytes(f)
                )
            except Exception as exc:  # noqa: BLE001 — report honestly, file the draft only when complete
                return f"Could not download Drive file '{ref}': {exc}. No draft was filed."
            content = blob.get("content") or b""
            name = (blob.get("name") or "attachment").replace("/", "_").replace("\\", "_").strip()
            if not content:
                return f"Drive file '{name}' downloaded empty — cannot attach it. No draft was filed."
            if len(content) > 20 * 1024 * 1024:
                return (
                    f"Drive file '{name}' is {len(content) / (1024 * 1024):.1f} MB — too large to "
                    "email (20 MB cap). Consider sharing the Drive link in the body instead."
                )
            snap_name = f"{uuid.uuid4().hex[:8]}_{name}"[:200]
            (_GENERATED_FILES_DIR / snap_name).write_bytes(content)
            attachments.append({"filename": snap_name, "display_name": name})

    draft = EmailDraft(
        id=uuid.uuid4(),
        subject=subject,
        recipient_name=recipient_name,
        recipient_email=recipient_email,
        cc=cc,
        bcc=bcc,
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        purpose=purpose,
        tone=tone,
        key_points=None,
        draft_body=body,
        status="draft",
        tags=["assistant"],
        attachments=attachments,
        created_by=ctx.user_id,
    )
    # Fact-check audit trail (standing rule 2026-07-27): record which sources
    # the claims were verified against and which claims could NOT be verified.
    v_sources = [str(s).strip()[:300] for s in (args.get("verified_sources") or []) if str(s).strip()][:20]
    v_flags = [str(s).strip()[:500] for s in (args.get("unverified_claims") or []) if str(s).strip()][:20]
    if v_sources or v_flags:
        from datetime import datetime, timezone
        draft.verification = {
            "sources": v_sources,
            "flags": v_flags,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
    ctx.db.add(draft)
    await ctx.db.flush()
    await ctx.db.refresh(draft)

    # Every draft rings the bell (field request): a notification with a
    # take-me-there link so drafts are never silently parked in Communications.
    try:
        from models.db.enums import NotificationType
        from repositories.conversation_repo import NotificationRepository

        await NotificationRepository(ctx.db).create(
            user_id=ctx.user_id,
            type=NotificationType.APPROVAL_REQUIRED.value,
            title="Email draft ready for review",
            message=f'To {recipient_email or recipient_name or "(no recipient)"}: "{subject}"',
            entity_type="email_draft",
            entity_id=draft.id,
        )
    except Exception:  # noqa: BLE001 — the draft itself already exists
        logger.exception("Draft notification failed")

    from services.workroom_context import log_room_event
    await log_room_event(
        ctx.db, ctx.conversation_id,
        f"Gerry drafted email: \"{subject}\""
        + (f" to {recipient_name or recipient_email}" if (recipient_name or recipient_email) else ""),
    )

    to_str = ""
    if recipient_name or recipient_email:
        to_str = f" to {recipient_name or recipient_email}"
        if recipient_email and recipient_name:
            to_str += f" <{recipient_email}>"
    if cc:
        to_str += f" (cc: {cc})"
    att_str = (
        " with attachment(s): " + ", ".join(a["display_name"] for a in attachments)
        if attachments
        else ""
    )
    return (
        f"Email draft saved to Communications → Email Drafts: \"{subject}\"{to_str}{resolved_note}{att_str} "
        f"[id={draft.id}, status=draft]"
        + (f" — {len(v_flags)} unverified claim(s) flagged for the user" if v_flags else "")
        + ". The user can review, edit, and send it from the "
        "Email Drafts page."
    )


async def execute_request_approval(ctx: ToolContext, args: dict[str, Any]) -> str:
    intent_type = str(args.get("intent_type", "external_api_call"))
    title = str(args.get("title", "")).strip()[:500]
    description = str(args.get("description", "")).strip()
    risk_level = str(args.get("risk_level", "medium")).lower()
    payload = args.get("payload", {})
    expires_hours = min(int(args.get("expires_hours", 72)), 720)

    if not title:
        return "Error: approval title must not be empty."
    # Raised only by the edit itself, with the text it read from Drive: a review
    # written by hand here could put any text into any file when it was rejected.
    from services import company_context
    from services import skills as skill_store

    if intent_type == company_context.TRUTH_REVIEW_INTENT:
        return (
            "Error: a company-truth review cannot be requested. It is raised by itself when "
            "edit_drive_file changes a company-truth file."
        )
    if intent_type == skill_store.SKILL_INTENT:
        return "Error: a skill is put up for approval by save_skill, not by request_approval."
    if intent_type in ("truth_proposal", "truth_audit"):
        return (
            "Error: suggest a change to company truth with propose_truth_change, or send an "
            "audit's list with submit_truth_audit."
        )

    expires_at = datetime.now(timezone.utc) + timedelta(hours=expires_hours)

    repo = ApprovalRepository(ctx.db)
    intent = await repo.create(
        user_id=ctx.user_id,
        intent_type=intent_type,
        intent_title=title,
        intent_description=description,
        intent_payload={
            **(payload if isinstance(payload, dict) else {"data": payload}),
            "conversation_id": str(ctx.conversation_id),
        },
        risk_level=risk_level,
        expires_at=expires_at,
    )

    return (
        f"Approval request submitted: \"{title}\" "
        f"[risk={risk_level}, id={intent.id}, expires in {expires_hours}h]. "
        "Waiting for human review before this action can proceed."
    )


async def execute_read_odoo(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Read-only ERP queries — curated datasets + bank balances."""
    from services import erp

    conn = await erp.load_connection(ctx.db, ctx.user_id)
    provider = erp.provider_for(conn)
    label = provider.label
    dataset = str(args.get("dataset", "")).strip().lower()
    valid = ("bank_balances",) + tuple(provider.dataset_keys())
    if provider.key != "none" and dataset not in valid:
        return f"Error: dataset must be one of: {', '.join(valid)}."
    if conn is None:
        return f"Error: {erp.not_connected_message()}"
    try:
        if dataset == "bank_balances":
            data = await provider.bank_balances(conn)
            accounts = data.get("accounts", [])
            if not accounts:
                return f"No bank or cash journals found in {label}."
            cur = data.get("currency", "")
            lines = [f"Bank & cash balances ({cur}):"]
            for a in accounts:
                lines.append(f"- {a['journal']} ({a['type']}): {a['balance']:,.2f}")
            lines.append(f"TOTAL: {data.get('total', 0):,.2f} {cur}")
            return "\n".join(lines)
        search = str(args.get("search", "")).strip() or None
        try:
            limit = max(1, min(int(args.get("limit", 20)), 100))
        except (TypeError, ValueError):
            limit = 20
        result = await provider.search_read(conn, dataset, search, limit)
        rows = result.get("rows", [])
        if not rows:
            return (
                f"No {result['label']} rows found"
                + (f" matching '{search}'" if search else "")
                + "."
            )
        lines = [f"{result['label']} — {len(rows)} row(s) ({' | '.join(result['fields'])}):"]
        for row in rows:
            rendered = " | ".join(
                provider.field_text(row.get(f)) or "—" for f in result["fields"]
            )
            lines.append(f"- {rendered}")
        return "\n".join(lines)
    except erp.ErpError as exc:
        return f"{label} error: {exc}"
    except Exception as exc:  # noqa: BLE001 — surface honestly, never crash the turn
        return f"{label} read failed: {exc}"


async def execute_propose_odoo_write(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import erp

    action = str(args.get("action", "")).strip()
    params = args.get("params") or {}
    if not isinstance(params, dict):
        return "Error: 'params' must be an object."

    conn = await erp.load_connection(ctx.db, ctx.user_id)
    if conn is None:
        return f"Error: {erp.not_connected_message()}"
    provider = erp.provider_for(conn)

    try:
        provider.validate_write(action, params)
    except erp.ErpError as exc:
        return f"Error: {exc}"

    title, description = provider.describe_write(action, params)
    intent = await ApprovalRepository(ctx.db).create(
        user_id=ctx.user_id,
        intent_type=f"{provider.key}_write",
        intent_title=title[:500],
        intent_description=description,
        intent_payload={
            "action": action,
            "params": params,
            "provider": provider.key,
            "conversation_id": str(ctx.conversation_id),
        },
        risk_level=provider.default_risk(action),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=72),
    )
    return (
        f"{provider.label} action queued for approval: \"{title}\" "
        f"[risk={intent.risk_level}, id={intent.id}]. "
        "It will run only after the user approves it on the Approvals page."
    )


async def execute_get_pending_approvals(ctx: ToolContext, _args: dict[str, Any]) -> str:
    repo = ApprovalRepository(ctx.db)
    items = await repo.list_pending(ctx.user_id, limit=10)
    if not items:
        return "No pending approvals."
    lines = [f"Pending approvals ({len(items)}):"]
    for item in items:
        lines.append(
            f"- [{item.risk_level.upper()}] \"{item.intent_title}\" "
            f"(type={item.intent_type}, id={item.id})"
        )
    return "\n".join(lines)


async def execute_get_tasks(ctx: ToolContext, args: dict[str, Any]) -> str:
    from sqlalchemy import select
    from models.db.task import Project, Task
    from models.db.enums import TaskStatus

    status_filter = str(args.get("status", "all"))
    priority_filter = str(args.get("priority", "any"))
    wanted_project = str(args.get("project") or "").strip()

    hub_section = ""
    if wanted_project:
        project, shared, problem = await _project_tools.resolve_project_anywhere(
            ctx.db, ctx.user_id, wanted_project, "viewer"
        )
        if shared is not None:
            return await _hub_project_tasks(ctx, shared, status_filter, priority_filter)
        if project is None:
            return problem
        # Everyone on a project sees all of its tasks, not only their own.
        stmt = select(Task).where(Task.project_id == project.id)
    else:
        # Work moved to the hub lives there now. The copy left here sits in an
        # archived project and must not be read back as if it were current.
        archived = select(Project.id).where(Project.is_archived == True)  # noqa: E712
        stmt = select(Task).where(
            (Task.created_by == ctx.user_id) | (Task.assignee_id == ctx.user_id),
            (Task.project_id.is_(None)) | (Task.project_id.not_in(archived)),
        )
        hub_section = await _hub_my_tasks(ctx, status_filter, priority_filter)
    if status_filter != "all":
        stmt = stmt.where(Task.status == status_filter)
    if priority_filter != "any":
        stmt = stmt.where(Task.priority == priority_filter)
    stmt = stmt.order_by(Task.due_date.asc().nullslast(), Task.created_at.desc()).limit(200)

    result = await ctx.db.execute(stmt)
    tasks = list(result.scalars())

    if not tasks:
        if wanted_project:
            return f'"{project.name}" has no tasks matching that filter.'
        if hub_section:
            return hub_section
        return "No tasks found matching that filter."

    now = datetime.now(timezone.utc)
    under = {}
    for t in tasks:
        under.setdefault(t.parent_task_id, []).append(t)
    known = {t.id for t in tasks}

    def render(task: Task, depth: int) -> list[str]:
        due_str = ""
        if task.due_date:
            overdue = task.due_date < now and task.status not in (
                TaskStatus.DONE,
                TaskStatus.CANCELLED,
            )
            due_str = f", due {task.due_date.date()}" + (" [OVERDUE]" if overdue else "")
        stone = " [milestone]" if task.is_milestone else ""
        out = [
            f"{'  ' * depth}- [{task.status.upper()}][{task.priority}] "
            f"{task.title}{due_str}{stone}"
        ]
        for child in under.get(task.id, []):
            out.extend(render(child, depth + 1))
        return out

    where = f' in "{project.name}"' if wanted_project else ""
    lines = [f"Tasks{where} ({len(tasks)} found):"]
    for task in tasks:
        # A sub-task whose parent is in this list is printed under it instead.
        if task.parent_task_id is None or task.parent_task_id not in known:
            lines.extend(render(task, 0))
    if hub_section:
        lines.append("")
        lines.append(hub_section)
    return "\n".join(lines)


def _hub_rows_filtered(
    payload: Any, status_filter: str, priority_filter: str
) -> list[dict[str, Any]]:
    rows = [t for t in (payload or []) if isinstance(t, dict)]
    if status_filter != "all":
        rows = [t for t in rows if t.get("status") == status_filter]
    if priority_filter != "any":
        rows = [t for t in rows if t.get("priority") == priority_filter]
    return rows


def _render_hub_rows(rows: list[dict[str, Any]], heading: str) -> str:
    under: dict[str | None, list[dict[str, Any]]] = {}
    for t in rows:
        under.setdefault(t.get("parent_task_id"), []).append(t)
    known = {str(t.get("id")) for t in rows}

    def render(task: dict[str, Any], depth: int) -> list[str]:
        due = task.get("due_date")
        due_str = f", due {str(due)[:10]}" if due else ""
        stone = " [milestone]" if task.get("is_milestone") else ""
        out = [
            f"{'  ' * depth}- [{str(task.get('status', '')).upper()}]"
            f"[{task.get('priority')}] {task.get('title')}{due_str}{stone} "
            f"(id={task.get('id')})"
        ]
        for child in under.get(str(task.get("id")), []):
            out.extend(render(child, depth + 1))
        return out

    lines = [heading]
    for task in rows:
        parent = task.get("parent_task_id")
        if parent is None or str(parent) not in known:
            lines.extend(render(task, 0))
    return "\n".join(lines)


async def _hub_my_tasks(ctx: ToolContext, status_filter: str, priority_filter: str) -> str:
    """This person's tasks on the hub, or "" when there is no hub to ask.

    Since work can be moved to the hub, a desktop asked "what are my tasks"
    has to look there too, or it answers from what was left behind.
    """
    from config import settings as _settings
    from services.hub import client as hub

    if _settings.hub_mode or not hub.configured():
        return ""
    if await hub.get_link(ctx.db, ctx.user_id) is None:
        return ""
    payload, problem = await _project_tools._hub_get(ctx.db, ctx.user_id, "/tasks")
    if payload is None:
        return f"On the hub: {problem} Tasks kept there could not be listed."
    rows = _hub_rows_filtered(payload, status_filter, priority_filter)
    if not rows:
        return "On the hub: no tasks matching that filter."
    return _render_hub_rows(rows, f"Tasks on the hub ({len(rows)} found):")


async def _hub_project_tasks(
    ctx: ToolContext, shared: dict[str, Any], status_filter: str, priority_filter: str
) -> str:
    """The tasks of a project that lives on the hub, read from the hub."""
    name = shared.get("name")
    payload, problem = await _project_tools._hub_get(
        ctx.db, ctx.user_id, f"/tasks?project_id={shared.get('id')}"
    )
    if payload is None:
        return problem
    rows = _hub_rows_filtered(payload, status_filter, priority_filter)
    if not rows:
        return f'The shared project "{name}" has no tasks matching that filter.'
    return _render_hub_rows(rows, f'Tasks in the shared project "{name}" ({len(rows)} found):')


async def execute_get_regulatory_status(ctx: ToolContext, _args: dict[str, Any]) -> str:
    from sqlalchemy import func, select
    from models.db.regulatory import RegulatoryDocument
    from models.db.enums import RegDocStatus
    from repositories.regulatory_repo import CAPARepository, RegulatoryDocRepository

    reg_repo = RegulatoryDocRepository(ctx.db)
    capa_repo = CAPARepository(ctx.db)

    all_docs = await reg_repo.list()
    all_capas = await capa_repo.list()

    # Doc counts by status
    status_counts: dict[str, int] = {}
    for doc in all_docs:
        status_counts[doc.status] = status_counts.get(doc.status, 0) + 1

    # Overdue reviews
    from datetime import date
    today = date.today()
    overdue_reviews = [
        d for d in all_docs
        if d.next_review_date and d.next_review_date < today
        and d.status not in ("superseded",)
    ]

    # Open CAPAs
    open_capas = [c for c in all_capas if c.status in ("open", "in_progress")]

    lines = [f"{_brand.product_name_short} Regulatory Compliance Status\n"]
    lines.append(f"Total documents: {len(all_docs)}")
    for s, n in sorted(status_counts.items()):
        lines.append(f"  {s}: {n}")

    if overdue_reviews:
        lines.append(f"\nDocuments past review date ({len(overdue_reviews)}):")
        for d in overdue_reviews[:5]:
            lines.append(f"  - {d.title} (rev {d.revision}, review was due {d.next_review_date})")

    lines.append(f"\nCAPAs: {len(all_capas)} total, {len(open_capas)} open/in-progress")
    for c in open_capas[:5]:
        due = f", due {c.due_date}" if getattr(c, "due_date", None) else ""
        lines.append(f"  - [{c.status.upper()}] {c.capa_number}: {c.title}{due}")

    return "\n".join(lines)


async def execute_search_web(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services.research.searcher import web_search

    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."
    max_results = min(int(args.get("max_results", 5)), 10)

    results = await web_search(query, max_results=max_results)
    if not results:
        return f"No web search results found for: {query}"

    lines = [f"Web search results for \"{query}\" ({len(results)} found):\n"]
    for i, r in enumerate(results, 1):
        lines.append(
            f"[{i}] {r['title']}\n"
            f"    URL: {r['url']}\n"
            f"    {r['snippet']}"
        )
    return "\n\n".join(lines)


async def execute_fetch_page(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services.research.searcher import fetch_page_text

    url = str(args.get("url", "")).strip()
    if not url or not url.startswith("http"):
        return "Error: a valid http/https URL is required."

    text = await fetch_page_text(url, max_chars=4000)
    if not text:
        return f"Could not fetch content from {url} (network error or empty page)."
    return f"Content from {url}:\n\n{text}"


# ── Google Workspace tool executors ───────────────────────────────────────────

def _google_not_connected() -> str:
    from config import settings as _settings

    if _settings.hub_mode:
        # Grants on the hub are per person; the one on their PC does not carry over.
        return (
            "Your Google account is not connected on the hub (the grant on your own "
            "computer does not apply here). Ask the user to connect it via Settings → "
            "Google Workspace on the hub."
        )
    return (
        "Google account is not connected. "
        "Ask the user to connect Google via Settings → Google Integration."
    )


async def _cross_room_note(ctx: ToolContext, file_id: str) -> str:
    """Flag a file pinned to a workroom other than the one we are sitting in —
    the usual cause of opening the previous project's deck by mistake."""
    if not file_id:
        return ""
    from services.workroom_context import find_pinned_rooms, get_workroom_for_conversation

    try:
        owners = (await find_pinned_rooms(ctx.db, ctx.user_id, [file_id])).get(file_id, [])
        if not owners:
            return ""
        here = await get_workroom_for_conversation(ctx.db, ctx.conversation_id)
        current = here.title if here is not None else ""
        others = [t for t in owners if t != current]
        if not others:
            return ""
        listing = ", ".join(f'"{t}"' for t in others)
        where = f' You are in workroom "{current}".' if current else ""
        return (
            f"WRONG-ROOM WARNING: this file is pinned to workroom {listing}, not "
            f"to the room you are working in.{where} Say which file you have "
            "opened and confirm with the user before using or editing it.\n\n"
        )
    except Exception:  # noqa: BLE001 — a hint must never break the tool
        logger.exception("Cross-room check failed for %s", file_id)
        return ""


def _freshness_note(modified_iso: str, modified_by: str = "") -> str:
    """One line on when the file last moved and who moved it, so 'check on
    progress' reads the live file instead of trusting a stale earlier copy."""
    if not modified_iso:
        return ""
    who = f" by {modified_by}" if modified_by else ""
    try:
        when = datetime.fromisoformat(modified_iso.replace("Z", "+00:00"))
    except ValueError:
        return f"Last edited {modified_iso}{who}."
    mins = (datetime.now(timezone.utc) - when).total_seconds() / 60
    if mins < 0:
        mins = 0
    if mins < 30:
        ago = "just now" if mins < 1 else f"{int(mins)} minute(s) ago"
        return (
            f"Last edited {ago}{who}. The user may have this open and be editing "
            "it alongside you — this content is the live version, so trust it over "
            "anything you wrote or read earlier, do not re-apply edits you already "
            "made, and do not overwrite their wording."
        )
    if mins < 60 * 24:
        return f"Last edited {int(mins // 60)} hour(s) ago{who}."
    return f"Last edited {when.strftime('%Y-%m-%d %H:%M UTC')}{who}."


async def execute_search_gmail(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import gmail_search, get_credentials
    if not get_credentials():
        return _google_not_connected()
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."
    max_results = min(int(args.get("max_results", 10)), 20)
    try:
        msgs = await asyncio.get_event_loop().run_in_executor(
            None, lambda: gmail_search(query, max_results)
        )
    except Exception as exc:
        return f"Gmail search failed: {exc}"
    if not msgs:
        return f"No emails found matching: {query}"
    lines = [f"Gmail results for '{query}' ({len(msgs)} found):\n"]
    for m in msgs:
        lines.append(
            f"ID: {m['id']}\n"
            f"From: {m['from']}\nTo: {m['to']}\n"
            f"Subject: {m['subject']}\nDate: {m['date']}\n"
            f"Snippet: {m['snippet']}"
        )
    return "\n\n".join(lines)


async def execute_read_gmail_message(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import gmail_get_message, get_credentials
    if not get_credentials():
        return _google_not_connected()
    message_id = str(args.get("message_id", "")).strip()
    if not message_id:
        return "Error: message_id is required."
    try:
        msg = await asyncio.get_event_loop().run_in_executor(
            None, lambda: gmail_get_message(message_id)
        )
    except Exception as exc:
        return f"Failed to read email: {exc}"
    atts = msg.get("attachments") or []
    files = [a for a in atts if not a.get("inline")]
    inline = [a for a in atts if a.get("inline")]
    att_lines: list[str] = []
    if files:
        att_lines.append(f"ATTACHMENTS ({len(files)}) — read one with read_gmail_attachment(message_id, attachment_name):")
        for a in files:
            size = a.get("size") or 0
            att_lines.append(f"  - {a['filename']} ({a.get('mime_type') or 'unknown type'}, {size:,} bytes)")
    if inline:
        att_lines.append(
            "Inline images (signature logos, pasted pictures — not documents): "
            + ", ".join(a["filename"] for a in inline)
        )
    if not atts:
        att_lines.append("ATTACHMENTS: none.")
    try:
        from services.google_service import reply_recipients

        who = await asyncio.get_event_loop().run_in_executor(None, lambda: reply_recipients(msg))
        others = who.get("others") or []
        reply_line = (
            "REPLY-ALL would also copy: " + ", ".join(others)
            + " — ask the user 'reply to the sender only, or reply all?' before drafting a reply."
            if others else "REPLY-ALL: nobody else is on this message; a plain reply reaches everyone."
        )
    except Exception:  # noqa: BLE001
        reply_line = ""
    return (
        f"From: {msg['from']}\nTo: {msg['to']}\n"
        + (f"Cc: {msg['cc']}\n" if msg.get("cc") else "")
        + f"Subject: {msg['subject']}\nDate: {msg['date']}\n"
        f"Message ID: {message_id}\n"
        + "\n".join(att_lines)
        + (f"\n{reply_line}" if reply_line else "")
        + f"\n\n{msg['body'][:6000]}"
    )


async def execute_read_gmail_attachment(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Read the CONTENTS of one file attached to a Gmail message.

    Word, PDF, text, Markdown and CSV are read directly; scanned PDFs and
    images go through vision. Long documents are paged the same way as
    extract_document (``offset``). Inline signature images are refused with
    the list of real attachments, so a logo is never mistaken for an invoice.
    """
    from services import chat_attachments as ca
    from services.google_service import gmail_get_attachments, get_credentials

    if not get_credentials():
        return _google_not_connected()
    message_id = str(args.get("message_id", "")).strip()
    want = str(args.get("attachment_name", "")).strip()
    if not message_id:
        return "Error: message_id is required (from search_gmail or read_gmail_message)."
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        atts = await asyncio.get_event_loop().run_in_executor(
            None, lambda: gmail_get_attachments(message_id)
        )
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Could not fetch that email's attachments: {exc}"
    files = [a for a in atts if not a.get("inline")]
    if not files:
        return "That email has no file attachments (only inline signature images, if any)."
    if not want:
        if len(files) == 1:
            att = files[0]
        else:
            names = "; ".join(f"{a['filename']} ({a.get('size') or 0:,} bytes)" for a in files)
            return f"That email has {len(files)} attachments — call again with attachment_name set to one of: {names}."
    else:
        low = want.lower()
        picked = [a for a in files if a["filename"].lower() == low] or [
            a for a in files if low in a["filename"].lower()
        ]
        if not picked:
            names = ", ".join(a["filename"] for a in files)
            return f'No attachment matches "{want}". Attached: {names}.'
        att = picked[0]
    raw = att.get("data") or b""
    if not raw:
        return f"{att['filename']} is empty."
    if len(raw) > ca.MAX_ATTACHMENT_BYTES:
        return f"{att['filename']} is {len(raw):,} bytes — over the 25 MB reading limit."
    try:
        mime = ca.resolve_mime_type(att["filename"], att.get("mime_type"))
    except ca.UnsupportedAttachmentError as exc:
        return f"Cannot read {att['filename']}: {exc}"
    try:
        text = await ca.extract_text_smart(ctx.db, raw, mime, att["filename"])
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Could not read {att['filename']}: {exc}"
    text = (text or "").strip()
    if not text:
        return f"{att['filename']} yielded no readable text."
    head = [
        f"Attachment {att['filename']} ({mime}, {len(raw):,} bytes) from message {message_id}."
    ]
    total = len(text)
    page = text[offset : offset + _EXTRACT_PAGE_CHARS]
    end = offset + len(page)
    if offset >= total:
        return f"Offset {offset:,} is past the end of {att['filename']} ({total:,} characters). Fully read."
    note = (
        f"\n\n[PAGE ENDS at character {end:,} of {total:,} — CONTINUES. Call read_gmail_attachment "
        f"again with the same message_id and attachment_name and offset={end}.]"
        if end < total
        else f"\n\n[END OF DOCUMENT — characters {offset:,}–{end:,} of {total:,}.]"
    )
    return "\n\n".join(head + [f"TEXT, characters {offset:,}–{end:,} of {total:,}:\n{page}{note}"])


async def execute_list_gmail_drafts(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import gmail_list_drafts, get_credentials
    if not get_credentials():
        return _google_not_connected()
    max_results = min(int(args.get("max_results", 10) or 10), 20)
    try:
        drafts = await asyncio.get_event_loop().run_in_executor(
            None, lambda: gmail_list_drafts(max_results)
        )
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Could not list Gmail drafts: {exc}"
    if not drafts:
        return "The Gmail Drafts folder is empty."
    lines = [f"Gmail drafts ({len(drafts)} unsent):\n"]
    for d in drafts:
        lines.append(
            f"Draft ID: {d['draft_id']}\n"
            f"To: {d['to'] or '(no recipient yet)'}\n"
            f"Subject: {d['subject'] or '(no subject)'}\nDate: {d['date']}\n"
            f"Snippet: {d['snippet']}"
        )
    return "\n\n".join(lines)


async def execute_read_gmail_draft(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import gmail_get_draft, get_credentials
    if not get_credentials():
        return _google_not_connected()
    draft_id = str(args.get("draft_id", "")).strip()
    if not draft_id:
        return "Error: draft_id is required (from list_gmail_drafts)."
    try:
        d = await asyncio.get_event_loop().run_in_executor(
            None, lambda: gmail_get_draft(draft_id)
        )
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Failed to read the Gmail draft: {exc}"
    cc = f"\nCc: {d['cc']}" if d.get("cc") else ""
    return (
        f"UNSENT GMAIL DRAFT (draft_id={d['draft_id']}):\n"
        f"To: {d['to'] or '(no recipient yet)'}{cc}\n"
        f"Subject: {d['subject'] or '(no subject)'}\nDate: {d['date']}\n\n"
        f"{d['body'][:6000]}"
    )


async def execute_search_drive(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.drive_policy import EXCLUDED_NOTE, filter_drive_results
    from services.google_service import drive_search, get_credentials
    if not get_credentials():
        return _google_not_connected()
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."
    max_results = min(int(args.get("max_results", 10)), 20)
    try:
        files = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_search(query, max_results)
        )
    except Exception as exc:
        return f"Drive search failed: {exc}"
    files, excluded = await filter_drive_results(
        ctx.db, files, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if not files:
        return f"No Drive files found for: {query}" + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")
    from services.workroom_context import find_pinned_rooms, get_workroom_for_conversation
    owners = await find_pinned_rooms(ctx.db, ctx.user_id, [f["id"] for f in files])
    here = await get_workroom_for_conversation(ctx.db, ctx.conversation_id)
    current = here.title if here is not None else ""
    lines = [f"Drive files for '{query}' ({len(files)} found):\n"]
    for f in files:
        rooms = owners.get(f["id"], [])
        if current and current in rooms:
            room_line = "\nWorkroom: pinned to THIS room"
        elif rooms:
            room_line = "\nWorkroom: belongs to " + ", ".join(f'"{t}"' for t in rooms)
        else:
            room_line = ""
        lines.append(
            f"ID: {f['id']}\nName: {f['name']}\nType: {f['type']}\n"
            f"Modified: {f['modified']}\nURL: {f['url']}{room_line}"
        )
    if current:
        lines.append(
            f'Prefer files pinned to "{current}". Never open one belonging to '
            "another room without saying so and asking first."
        )
    return "\n\n".join(lines) + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")


async def execute_list_drive_folder(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.drive_policy import EXCLUDED_NOTE, check_drive_target, filter_drive_results
    from services.google_service import drive_list_folder, get_credentials
    if not get_credentials():
        return _google_not_connected()
    folder_id = str(args.get("folder_id", "root")).strip() or "root"
    drive_id = str(args.get("drive_id", "")).strip() or None
    confirm = bool(args.get("confirm_restricted"))
    if folder_id != "root":
        blocked = await check_drive_target(ctx.db, folder_id, confirm, user_id=ctx.user_id)
        if blocked:
            return blocked
    max_results = min(int(args.get("max_results", 50)), 50)
    try:
        items = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_list_folder(folder_id, drive_id=drive_id, max_results=max_results)
        )
    except Exception as exc:
        return f"Drive folder listing failed: {exc}"
    items, excluded = await filter_drive_results(ctx.db, items, confirm, user_id=ctx.user_id)
    if not items:
        return f"Folder '{folder_id}' is empty or does not exist." + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")
    lines = [f"Contents of Drive folder '{folder_id}' ({len(items)} items):\n"]
    for item in items:
        kind = "[FOLDER]" if item["type"] == "folder" else "[FILE]"
        lines.append(f"{kind} {item['name']}\n  ID: {item['id']}\n  URL: {item['url']}")
    return "\n\n".join(lines) + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")


async def execute_list_shared_drives(ctx: ToolContext, args: dict[str, Any]) -> str:
    """List all shared (team) drives — the top-level folder trees beside My Drive."""
    import asyncio
    from services.google_service import drive_list_shared_drives, get_credentials
    if not get_credentials():
        return _google_not_connected()
    try:
        drives = await asyncio.get_event_loop().run_in_executor(
            None, drive_list_shared_drives
        )
    except Exception as exc:
        return f"Shared drive listing failed: {exc}"
    if not drives:
        return "No shared drives found. (Top-level folders may live in My Drive — use list_drive_folder with folder_id='root'.)"
    lines = [f"Shared drives ({len(drives)} found):\n"]
    for d in drives:
        lines.append(
            f"[SHARED DRIVE] {d['name']}\n  ID: {d['id']}\n"
            f"  To list its root folders: list_drive_folder with folder_id='{d['id']}' and drive_id='{d['id']}'"
        )
    return "\n\n".join(lines)


async def execute_search_drive_content(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Search Drive and read the content of top matching files."""
    import asyncio
    from services.google_service import drive_search, drive_get_content, get_credentials
    if not get_credentials():
        return _google_not_connected()
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."
    max_files = min(int(args.get("max_files", 3)), 5)

    # Step 1: search for matching files
    try:
        files = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_search(query, max_files * 2)  # fetch extra, filter folders
        )
    except Exception as exc:
        return f"Drive search failed: {exc}"

    # Filter out folders and non-text types
    FOLDER_MIME = "application/vnd.google-apps.folder"
    READABLE = {
        "application/vnd.google-apps.document",
        "application/vnd.google-apps.spreadsheet",
        "application/vnd.google-apps.presentation",
        "text/plain", "text/csv", "text/markdown",
        "application/pdf",
    }
    readable_files = [
        f for f in files
        if f["type"] != FOLDER_MIME and (
            f["type"] in READABLE or f["type"].startswith("text/")
        )
    ]
    from services.drive_policy import EXCLUDED_NOTE, filter_drive_results
    readable_files, excluded = await filter_drive_results(
        ctx.db, readable_files, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    readable_files = readable_files[:max_files]

    if not readable_files:
        return f"No readable Drive files found for: {query}" + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")

    # Step 2: read each file's content
    lines = [f"Drive content search for '{query}' ({len(readable_files)} file(s) read):\n"]
    for f in readable_files:
        try:
            result = await asyncio.get_event_loop().run_in_executor(
                None, lambda fid=f["id"]: drive_get_content(fid)
            )
            content = result.get("content", "").strip()
            if not content:
                lines.append(f"--- {f['name']} (no readable text) ---")
            else:
                # Cap each file at 4000 chars to avoid context overflow
                truncated = content[:4000]
                suffix = "..." if len(content) > 4000 else ""
                lines.append(
                    f"--- {result['name']} ({result['type']}) ---\n"
                    f"URL: {result['url']}\n\n"
                    f"{truncated}{suffix}"
                )
        except Exception as exc:
            lines.append(f"--- {f['name']} (read failed: {exc}) ---")

    return "\n\n".join(lines) + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")


async def execute_read_drive_annotations(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Comments + suggested edits — the review layer read_drive_file can't see."""
    import asyncio

    from services.google_service import (
        docs_get_suggestions,
        drive_list_comments,
        get_credentials,
    )
    from services.live_document import extract_drive_file_id

    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."
    from services.drive_policy import check_drive_target
    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked

    loop = asyncio.get_event_loop()
    sections: list[str] = []

    # 1. Comment threads (any Drive file type)
    try:
        comments = await loop.run_in_executor(None, lambda: drive_list_comments(file_id))
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Could not read comments on that file: {exc}"
    if comments:
        lines = [f"COMMENTS ({len(comments)} thread(s)):"]
        for c in comments:
            status = " [RESOLVED]" if c["resolved"] else ""
            anchor = f' on "{c["anchor"][:120]}"' if c["anchor"] else ""
            lines.append(f'- {c["author"]} ({c["created"]}){status}{anchor}: {c["content"]}')
            for r in c["replies"]:
                lines.append(f'    \u21b3 {r["author"]} ({r["created"]}): {r["content"]}')
        sections.append("\n".join(lines))
    else:
        sections.append("COMMENTS: none.")

    # 2. Suggested edits (native Google Docs only)
    try:
        sugg = await loop.run_in_executor(None, lambda: docs_get_suggestions(file_id))
        if sugg["paragraphs"]:
            lines = [
                f"SUGGESTED EDITS ({len(sugg['paragraphs'])} paragraph(s) affected) — "
                "{++text++} = suggested insertion, {--text--} = suggested deletion "
                "(the Docs API does not reveal the suggester):"
            ]
            lines.extend(f"- {p}" for p in sugg["paragraphs"])
            sections.append("\n".join(lines))
        else:
            sections.append("SUGGESTED EDITS: none pending.")
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "SERVICE_DISABLED" in msg or "has not been used" in msg:
            sections.append(
                "SUGGESTED EDITS: unavailable — the Google Docs API is not enabled "
                "for this Google Cloud project. Ask the user to enable it in the "
                "GCP console (APIs & Services → Google Docs API)."
            )
        elif "403" in msg or "insufficient" in msg.lower():
            sections.append(
                "SUGGESTED EDITS: unavailable — the Google connection is missing the "
                "Docs permission. Ask the user to reconnect Google Workspace in "
                "Settings and tick ALL permission boxes."
            )
        else:
            sections.append(
                "SUGGESTED EDITS: not available for this file (suggestion inspection "
                "only works on native Google Docs, not Word/PDF files)."
            )

    return "\n\n".join(sections)


async def execute_read_drive_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    import re as _re
    from services.google_service import drive_get_content, get_credentials
    if not get_credentials():
        return _google_not_connected()
    file_id = str(args.get("file_id", "")).strip()
    # Accept full Docs/Drive/Sheets URLs — extract the file ID.
    m = _re.search(r"/d/([\w-]{20,})", file_id) or _re.search(r"[?&]id=([\w-]{20,})", file_id)
    if m:
        file_id = m.group(1)
    if not file_id:
        return "Error: file_id is required."
    from services.drive_policy import check_drive_target
    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked
    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        # Fetch the FULL text and slice a page locally — pagination lets the
        # model walk arbitrarily long contracts/specs instead of only ever
        # seeing the first page (field report: an Article-IV IP review was cut
        # mid-sentence with no way to page further).
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_get_content(file_id, max_chars=None)
        )
    except Exception as exc:
        return f"Failed to read Drive file: {exc}"
    content = result.get("content", "")
    if not content:
        return f"File '{result.get('name', file_id)}' has no readable text content."
    warning = await _cross_room_note(ctx, file_id)
    freshness = _freshness_note(result.get("modified", ""), result.get("modified_by", ""))
    total = len(content)
    if offset >= total:
        return (
            f"Offset {offset:,} is past the end of '{result.get('name', file_id)}' "
            f"({total:,} characters total). The document has been fully read."
        )
    page = content[offset : offset + 30_000]
    end = offset + len(page)
    if end < total:
        note = (
            f"\n\n[PAGE ENDS at character {end:,} of {total:,} — the document CONTINUES. "
            f"Call read_drive_file again with offset={end} to read the next page. Do not "
            "draw final conclusions until you have read to the end.]"
        )
    else:
        note = (
            f"\n\n[END OF DOCUMENT — characters {offset:,}–{end:,} of {total:,}.]"
            if offset > 0
            else ""
        )
    return (
        f"{warning}File: {result['name']}\nType: {result['type']}\nURL: {result['url']}\n"
        + (f"{freshness}\n" if freshness else "")
        + f"Characters {offset:,}–{end:,} of {total:,}:\n\n"
        f"{page}{note}"
    )


async def execute_list_recent_drive_files(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import drive_recent_files, get_credentials
    if not get_credentials():
        return _google_not_connected()
    max_results = min(int(args.get("max_results", 8) or 8), 20)
    try:
        files = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_recent_files(max_results)
        )
    except Exception as exc:
        return f"Failed to list recent Drive files: {exc}"
    from services.drive_policy import EXCLUDED_NOTE, filter_drive_results
    files, excluded = await filter_drive_results(
        ctx.db, files, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if not files:
        return "No recent Drive files found." + (EXCLUDED_NOTE.format(n=excluded) if excluded else "")
    lines = ["Most recently modified Drive files (newest first):"]
    for f in files:
        lines.append(
            f"- {f['name']} (modified {f['modified']}, owner {f['owner'] or 'unknown'}, "
            f"id={f['id']})"
        )
    lines.append(
        "Ask the user to confirm which one they mean, then call follow_drive_document."
    )
    if excluded:
        lines.append(EXCLUDED_NOTE.format(n=excluded).strip())
    return "\n".join(lines)


async def execute_follow_drive_document(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import drive_get_content, get_credentials
    from services.live_document import extract_drive_file_id, set_followed_doc
    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."
    from services.drive_policy import check_drive_target
    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked
    try:
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_get_content(file_id)
        )
    except Exception as exc:
        return f"Could not read that document: {exc}"
    name = result.get("name") or "document"
    url = result.get("url") or ""
    await set_followed_doc(ctx.db, ctx.conversation_id, file_id, name, url)
    from services.workroom_context import auto_pin_if_room
    await auto_pin_if_room(ctx.db, ctx.conversation_id, "drive_doc", name, file_id)
    content = (result.get("content") or "").strip()
    preview = content[:2000] + ("…" if len(content) > 2000 else "")
    return (
        f"Now following \"{name}\" in this conversation — its current contents will be "
        "re-read automatically on every message, so you always see the user's latest "
        f"edits. Current text begins:\n---\n{preview}\n---"
    )


async def execute_unfollow_drive_document(ctx: ToolContext, _args: dict[str, Any]) -> str:
    from services.live_document import clear_followed_doc
    removed = await clear_followed_doc(ctx.db, ctx.conversation_id)
    return (
        "Stopped following the live document in this conversation."
        if removed
        else "No document was being followed in this conversation."
    )


async def execute_request_drive_edit_permission(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Stage the Allow/Don't-allow prompt for editing one Drive file.

    This NEVER grants anything. It resolves the file and sets
    ``ctx.pending_confirmation``; the grant row is only written when the user
    clicks Allow, which the frontend does against the permissions endpoint.
    """
    from services import drive_edit
    from services.google_service import get_credentials
    from services.live_document import extract_drive_file_id

    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."

    missing = drive_edit.write_access_missing()
    if missing:
        return f"Don't ask for permission yet — {missing}"

    existing = await drive_edit.get_active_grant(ctx.db, ctx.user_id, file_id)
    if existing is not None:
        return (
            f'You already have permission to edit "{existing.file_name or file_id}". '
            "Go ahead and call edit_drive_file — don't ask again."
        )

    try:
        meta = await drive_edit.describe_file(file_id)
    except drive_edit.DriveEditError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 — report, don't crash the turn
        return f"Could not look up that Drive file: {exc}"

    name = meta.get("name") or file_id
    from services import company_context
    from services.drive_policy import check_drive_target

    # Company truth: only its owner is asked. Anyone else is told who to tell.
    is_truth = await company_context.is_company_truth(ctx.db, file_id, meta.get("parents") or ())
    if is_truth:
        from models.db.user import User

        asker = await ctx.db.get(User, ctx.user_id)
        if asker is None or not company_context.may_change_company_truth(asker):
            return company_context.truth_blocked_message()

    warning = await check_drive_target(ctx.db, file_id, False, name_hint=name)
    reason = str(args.get("reason", "")).strip()[:300]

    ctx.pending_confirmation = {
        "type": "confirm_drive_edit",
        "file_id": file_id,
        "file_name": name,
        "mime_type": meta.get("mimeType", ""),
        "file_url": meta.get("url", ""),
        "reason": reason,
        "restricted": bool(warning),
        "company_truth": is_truth,
    }
    if is_truth:
        return (
            f'The user is now being asked whether to let you edit "{name}", which is company '
            "truth. Nothing is granted unless they click Allow. It covers ONE edit to this one "
            "file and ends when that edit is made, so make the whole change in a single "
            "edit_drive_file call; the result then goes back to them for review. Stop here and "
            "wait for their answer."
        )
    return (
        f'The user is now being asked whether to let you edit "{name}". Nothing is '
        "granted unless they click Allow, and it covers only this one file. Stop here "
        "and wait for their answer — do not call this again for this file."
    )


async def execute_edit_drive_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import drive_edit
    from services.google_service import get_credentials
    from services.live_document import extract_drive_file_id

    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."
    mode = str(args.get("mode", "")).strip().lower()
    if not mode:
        return "Error: mode is required — see the tool's list of modes for this kind of file."
    # Editing another room's file is the expensive mistake, so stop rather than warn.
    if not bool(args.get("confirm_cross_room")):
        warning = await _cross_room_note(ctx, file_id)
        if warning:
            return (
                warning.strip()
                + " Nothing was edited. Name the file to the user, and only call "
                "edit_drive_file again with confirm_cross_room=true once they agree."
            )

    raw_values = args.get("values")
    values: list[list] | None = None
    if isinstance(raw_values, list) and raw_values:
        values = [row if isinstance(row, list) else [row] for row in raw_values]

    raw_box = args.get("box")
    box = raw_box if isinstance(raw_box, dict) and raw_box else None
    raw_slide = args.get("slide")
    slide = raw_slide if isinstance(raw_slide, dict) and raw_slide else None
    raw_pos = args.get("position")
    try:
        position = int(raw_pos) if raw_pos not in (None, "") else None
    except (TypeError, ValueError):
        return "Error: position must be a whole number, counting slides from 1."

    raw_occurrence = args.get("occurrence")
    try:
        occurrence = int(raw_occurrence) if raw_occurrence not in (None, "") else None
    except (TypeError, ValueError):
        return "Error: occurrence must be a whole number, counting matches from 1."

    # Pictures copied from another deck: that deck is only read, so it needs no
    # edit permission, but it is held to the same reading rules as anything else.
    source_file_id = extract_drive_file_id(str(args.get("source_file_id", "") or ""))
    raw_ids = args.get("source_ids")
    if isinstance(raw_ids, str):
        raw_ids = [s for s in re.split(r"[\s,]+", raw_ids) if s]
    source_ids = [str(s) for s in raw_ids] if isinstance(raw_ids, list) else []
    if mode == "copy_image" and source_file_id and source_file_id != file_id:
        from services.drive_policy import check_drive_target

        blocked = await check_drive_target(
            ctx.db, source_file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
        )
        if blocked:
            return blocked

    try:
        result = await drive_edit.apply_edit(
            ctx.db,
            ctx.user_id,
            file_id,
            mode,
            text=str(args.get("text", "") or ""),
            find=str(args.get("find", "") or ""),
            replace=str(args.get("replace", "") or ""),
            cell_range=str(args.get("cell_range", "") or ""),
            values=values,
            role=str(args.get("role", "") or ""),
            box=box,
            slide=slide,
            position=position,
            occurrence=occurrence,
            all_occurrences=bool(args.get("all_occurrences")),
            source_file_id=source_file_id,
            source_ids=source_ids,
            conversation_id=ctx.conversation_id,
        )
    except drive_edit.DriveEditError as exc:
        return str(exc)
    return result


async def execute_convert_drive_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import drive_edit
    from services.google_service import get_credentials
    from services.live_document import extract_drive_file_id

    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."
    try:
        return await drive_edit.convert_to_google(ctx.db, ctx.user_id, file_id)
    except drive_edit.DriveEditError as exc:
        return str(exc)


async def execute_list_drive_edit_permissions(ctx: ToolContext, _args: dict[str, Any]) -> str:
    from services import drive_edit

    grants = await drive_edit.list_grants(ctx.db, ctx.user_id)
    if not grants:
        return (
            "You have no Drive edit permissions. Ask for one with "
            "request_drive_edit_permission, naming the specific file."
        )
    lines = [f"Drive files you may edit ({len(grants)}):"]
    for g in grants:
        used = f", edited {g.edit_count}x" if g.edit_count else ", not edited yet"
        lines.append(f"- {g.file_name or g.file_id} (id={g.file_id}{used})")
    return "\n".join(lines)


async def _audit_agent_action(
    ctx: ToolContext,
    event_type: str,
    payload: dict[str, Any],
    *,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
) -> str:
    """Append something the assistant did to the tamper-evident audit log.

    In a savepoint, so a record that cannot be written costs only itself: the
    action it describes has already happened. Returns "" when the record is
    written, otherwise a sentence for the tool result so the user is told.
    """
    from services.audit.logger import AuditLogger

    try:
        async with ctx.db.begin_nested():
            await AuditLogger(ctx.db).log(
                event_type,
                actor_id=ctx.user_id,
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "via": "assistant", "conversation_id": str(ctx.conversation_id)},
            )
    except Exception:  # noqa: BLE001 — reported in the tool result instead
        logger.exception("Audit record %s could not be written", event_type)
        return " The audit record for this could not be written: tell the user."
    return ""


async def execute_add_to_knowledge_base(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Import a Drive file or a generated file into the Knowledge Base."""
    from repositories.document_repo import DocumentCategoryRepository
    from services.documents.ingestion import DocumentIngestionService, DuplicateDocumentError

    drive_ref = str(args.get("drive_file_id", "")).strip()
    gen_name = str(args.get("generated_filename", "")).strip()
    title = str(args.get("title", "")).strip() or None
    category = str(args.get("category", "")).strip()

    if not drive_ref and not gen_name:
        return (
            "Error: provide drive_file_id (a Drive ID or pasted URL) or "
            "generated_filename. Use search_drive / list_recent_drive_files to find "
            "Drive files, or list the Generated Files."
        )

    category_id = None
    if category:
        cat = await DocumentCategoryRepository(ctx.db).get_or_create(category)
        category_id = cat.id

    try:
        if drive_ref:
            from services.google_service import get_credentials
            from services.live_document import extract_drive_file_id
            from services.documents.drive_import import import_drive_file

            if not get_credentials():
                return _google_not_connected()
            doc = await import_drive_file(
                db=ctx.db,
                embedding_svc=ctx.embedding_service,
                file_id=extract_drive_file_id(drive_ref),
                title=title,
                category_id=category_id,
                is_regulated=False,
                created_by_id=ctx.user_id,
            )
        else:
            path = (_GENERATED_FILES_DIR / gen_name).resolve()
            if not str(path).startswith(str(_GENERATED_FILES_DIR.resolve())) or not path.is_file():
                return f"Error: generated file '{gen_name}' not found."
            svc = DocumentIngestionService(db=ctx.db, embedding_svc=ctx.embedding_service)
            doc = await svc.ingest(
                filename=path.name,
                raw_bytes=path.read_bytes(),
                title=title or path.stem,
                category_id=category_id,
                is_regulated=False,
                created_by_id=ctx.user_id,
            )
    except DuplicateDocumentError as exc:
        return (
            f"Already in the Knowledge Base: an identical document exists as "
            f"\"{exc.existing.title}\" — nothing was imported."
        )
    except ValueError as exc:
        return f"Could not import that file into the Knowledge Base: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Knowledge Base import failed: {exc}"

    from services.workroom_context import auto_pin_if_room, log_room_event
    await auto_pin_if_room(ctx.db, ctx.conversation_id, "kb_doc", doc.title, str(doc.id))
    await log_room_event(
        ctx.db, ctx.conversation_id, f'Imported "{doc.title}" into the Knowledge Base'
    )
    unlogged = await _audit_agent_action(
        ctx,
        "knowledge_base.document_added",
        {
            "title": doc.title,
            "source": "google_drive" if drive_ref else "generated_file",
            "source_ref": drive_ref or gen_name,
            "category": category,
        },
        entity_type="document",
        entity_id=doc.id,
    )

    return (
        f"Added to the Knowledge Base: \"{doc.title}\" [id={doc.id}"
        + (f", category={category}" if category else "")
        + "]. It is now searchable and citable."
        + unlogged
    )


async def execute_get_file_template(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Fetch the required structure for a document type from the templates doc."""
    from services.file_templates import get_file_template

    file_type = str(args.get("file_type", "")).strip()
    if not file_type:
        return "Error: file_type is required (e.g. 'memo', 'SOP', 'letter')."
    return await get_file_template(ctx.db, file_type)


async def execute_check_drive_backup_status(ctx: ToolContext, _args: dict[str, Any]) -> str:
    """Report whether the nightly Drive → GCS backup is current."""
    from services.backup_monitor import get_backup_status

    return await get_backup_status(ctx.db)


# ── Workroom tools ────────────────────────────────────────────────────────────

_WORKROOM_KINDS = (
    "drive_doc", "kb_doc", "generated_file", "note",
    "email_thread", "task", "odoo_record", "regulatory_doc", "budget",
    "website",
)

# The column is text now, so this is a readability limit, not a storage one:
# pinned items are re-injected every turn and a wall of prose crowds the room.
MAX_PIN_LABEL_CHARS = 600


async def _resolve_room_or_error(ctx: ToolContext, args: dict[str, Any]):
    """Shared resolution: (room, None) on success, (None, error_message) otherwise.

    The room may be local (a Workroom row) or a ``HubRoom`` — the built-in room
    of a shared project that lives on the hub. A conversation opened inside a
    hub project is bound to that project, so its room is the project's room
    even though no local Workroom row points at this conversation.
    """
    from services.workroom_context import resolve_workroom

    title_hint = str(args.get("workroom_title", "")).strip()
    room, titles = await resolve_workroom(
        ctx.db, ctx.user_id, ctx.conversation_id, title_hint
    )
    if room is not None:
        return room, None
    hub_room, hub_titles = await _resolve_hub_room(ctx, title_hint)
    if hub_room is not None:
        return hub_room, None
    titles = [*titles, *hub_titles]
    if not titles:
        return None, (
            "No workrooms exist yet. The user can create one from the Workrooms "
            "page (satellite next to the sun)."
        )
    listing = "; ".join(f'"{t}"' for t in titles)
    if title_hint:
        return None, (
            f'No workroom matches "{title_hint}". Active rooms: {listing}. '
            "Call again with one of these titles."
        )
    return None, (
        "This conversation is not inside a workroom. Pass workroom_title to "
        f"target one of the active rooms: {listing}."
    )


class HubRoom:
    """A project's room on the hub, addressed by id; reads and writes go over HTTP."""

    def __init__(self, room_id: str, title: str, goal: str = "") -> None:
        self.id = room_id
        self.title = title
        self.goal = goal


async def _hub_project_room(ctx: ToolContext, project_id: str, title: str) -> HubRoom | None:
    """The built-in room of a hub project, created on first use like the app does."""
    from services.hub import client as hub

    if not hub.configured():
        return None
    try:
        resp = await hub.request(ctx.db, ctx.user_id, "POST", f"/projects/{project_id}/workroom")
    except hub.HubError:
        return None
    if resp.status_code >= 300:
        return None
    data = resp.json()
    return HubRoom(str(data.get("id")), str(data.get("title") or title))


async def _resolve_hub_room(ctx: ToolContext, title_hint: str) -> tuple[HubRoom | None, list[str]]:
    """(room, hub_room_titles). With no hint, the room is the one belonging to the
    hub project this conversation was opened in; with a hint, a hub project by name."""
    from sqlalchemy import select as _select

    from models.db.conversation import Conversation
    from models.db.task import Project
    from services.agent.project_tools import hub_projects

    projects = await hub_projects(ctx.db, ctx.user_id)
    titles = [str(p.get("name", "")) for p in projects if p.get("name")]
    if title_hint:
        low = title_hint.lower()
        exact = [p for p in projects if str(p.get("name", "")).lower() == low]
        near = exact or [p for p in projects if low in str(p.get("name", "")).lower() or str(p.get("name", "")).lower() in low]
        if len(near) == 1:
            return await _hub_project_room(ctx, str(near[0]["id"]), str(near[0].get("name", ""))), titles
        return None, titles
    try:
        conv_id = uuid.UUID(str(ctx.conversation_id))
    except (TypeError, ValueError):
        return None, titles
    conv = (await ctx.db.execute(_select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    if conv is None or conv.project_id is None:
        return None, titles
    # A project id with no local row is a hub project (the conversation was opened there).
    local = (await ctx.db.execute(_select(Project.id).where(Project.id == conv.project_id))).scalar_one_or_none()
    if local is not None:
        return None, titles
    match = next((p for p in projects if str(p.get("id")) == str(conv.project_id)), None)
    if match is None:
        return None, titles
    return await _hub_project_room(ctx, str(match["id"]), str(match.get("name", ""))), titles


async def _hub_room_call(ctx: ToolContext, method: str, path: str, body: dict | None = None):
    """(payload, "") or (None, error) for a hub workroom call."""
    from services.hub import client as hub

    try:
        resp = await hub.request(ctx.db, ctx.user_id, method, path, json_body=body)
    except hub.HubError as exc:
        return None, f"Error: could not reach the hub: {exc}"
    if resp.status_code >= 300:
        return None, f"Error: the hub refused that request ({resp.status_code})."
    try:
        return resp.json(), ""
    except ValueError:
        return {}, ""


async def execute_create_workroom(ctx: ToolContext, args: dict[str, Any]) -> str:
    from models.db.workroom import Workroom
    from repositories.conversation_repo import ConversationRepository
    from services.workroom_context import add_journal_entry, list_active_workrooms

    title = str(args.get("title", "")).strip()[:200]
    goal = str(args.get("goal", "")).strip()[:4000]
    if not title:
        return "Error: title is required."
    # Guard against accidental duplicates of an existing active room.
    for r in await list_active_workrooms(ctx.db, ctx.user_id):
        if r.title.lower() == title.lower():
            return (
                f'A workroom named "{r.title}" already exists. Use it directly '
                "(add_to_workroom / list_workroom_items) or pick another title."
            )
    conv = await ConversationRepository(ctx.db).create(
        user_id=ctx.user_id, title=f"Workroom: {title}"
    )
    room = Workroom(
        user_id=ctx.user_id,
        title=title,
        goal=goal,
        conversation_id=conv.id,
    )
    ctx.db.add(room)
    await ctx.db.flush()
    await add_journal_entry(ctx.db, room, "Room created by Gerry in chat")
    return (
        f'Workroom "{title}" created'
        + (f" with goal: {goal}" if goal else "")
        + ". It has its own room conversation (open it from the Workrooms page "
        "or the chat sidebar). You can now pin items with add_to_workroom "
        f'(workroom_title="{title}") and log progress with log_workroom_progress.'
    )


async def execute_add_to_workroom(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services.workroom_context import pin_workroom_item

    kind = str(args.get("kind", "")).strip().lower()
    label = str(args.get("label", "")).strip()
    ref_id = str(args.get("ref_id", "")).strip()
    if kind not in _WORKROOM_KINDS:
        return f"Error: kind must be one of: {', '.join(_WORKROOM_KINDS)}."
    if not label:
        return "Error: label is required."
    if kind == "website":
        # A URL the user can't click is not a pinned source.
        if not ref_id and label.lower().startswith(("http://", "https://", "www.")):
            ref_id, label = label, label
        if not ref_id:
            return (
                "Error: a website pin needs the page's URL in ref_id, with what it "
                "is in label."
            )
        if ref_id.lower().startswith("www."):
            ref_id = f"https://{ref_id}"
        if not ref_id.lower().startswith(("http://", "https://")):
            return f'Error: "{ref_id}" is not a URL — a website pin needs http:// or https://.'
    if len(label) > MAX_PIN_LABEL_CHARS:
        return (
            f"Error: that label is {len(label)} characters — too long to stay "
            f"readable in the room ({MAX_PIN_LABEL_CHARS} max). Split it into "
            "separate pins, one fact each, or pin the source as a website and "
            "keep the note short."
        )
    room, err = await _resolve_room_or_error(ctx, args)
    if err:
        return err
    if isinstance(room, HubRoom):
        existing, e = await _hub_room_call(ctx, "GET", f"/workrooms/{room.id}")
        if e:
            return e
        for it in existing.get("items", []):
            same = (it.get("ref_id") == ref_id) if ref_id else (it.get("label") == label)
            if it.get("kind") == kind and same:
                return f'Already pinned in "{room.title}": [{kind}] {it.get("label")}.'
        _, e = await _hub_room_call(
            ctx, "POST", f"/workrooms/{room.id}/items", {"kind": kind, "ref_id": ref_id, "label": label[:300]}
        )
        if e:
            return e
        return (
            f'Pinned to the project room "{room.title}" on the hub: [{kind}] {label}'
            + (f" (ref: {ref_id})" if ref_id else "")
            + ". Everyone on the project sees it in the room."
        )
    item, created = await pin_workroom_item(ctx.db, room, kind, label, ref_id)
    if not created:
        return f'Already pinned in "{room.title}": [{kind}] {item.label}.'
    return (
        f'Pinned to workroom "{room.title}": [{kind}] {label}'
        + (f" (ref: {ref_id})" if ref_id else "")
        + ". It will appear in the room's context every turn."
    )


async def execute_list_workroom_items(ctx: ToolContext, args: dict[str, Any]) -> str:
    from sqlalchemy import desc as _desc, select as _select

    from models.db.workroom import WorkroomItem, WorkroomJournalEntry

    room, err = await _resolve_room_or_error(ctx, args)
    if err:
        return err
    if isinstance(room, HubRoom):
        data, e = await _hub_room_call(ctx, "GET", f"/workrooms/{room.id}")
        if e:
            return e
        lines = [f'Project room "{data.get("title", room.title)}" (on the hub)']
        if str(data.get("goal", "")).strip():
            lines.append(f"Goal: {str(data['goal']).strip()}")
        items_ = data.get("items", [])
        if items_:
            lines.append(f"Pinned items ({len(items_)}):")
            for it in items_:
                ref = f" (ref: {it['ref_id']})" if it.get("ref_id") else ""
                lines.append(f"- [{it.get('kind')}] {it.get('label')}{ref}")
        else:
            lines.append("No items pinned yet.")
        journal_ = data.get("journal", [])[:10]
        if journal_:
            lines.append("Recent journal (newest first):")
            for j in journal_:
                lines.append(f"- {str(j.get('created_at', ''))[:10]}: {j.get('entry')}")
        return "\n".join(lines)
    items = list(
        (
            await ctx.db.execute(
                _select(WorkroomItem)
                .where(WorkroomItem.workroom_id == room.id)
                .order_by(WorkroomItem.created_at)
            )
        ).scalars()
    )
    journal = list(
        (
            await ctx.db.execute(
                _select(WorkroomJournalEntry)
                .where(WorkroomJournalEntry.workroom_id == room.id)
                .order_by(_desc(WorkroomJournalEntry.created_at))
                .limit(10)
            )
        ).scalars()
    )
    lines = [f'Workroom "{room.title}"']
    if room.goal.strip():
        lines.append(f"Goal: {room.goal.strip()}")
    if items:
        lines.append(f"Pinned items ({len(items)}):")
        for it in items:
            ref = f" (ref: {it.ref_id})" if it.ref_id else ""
            lines.append(f"- [{it.kind}] {it.label}{ref}")
    else:
        lines.append("No items pinned yet.")
    if journal:
        lines.append("Recent journal (newest first):")
        for j in journal:
            stamp = j.created_at.strftime("%Y-%m-%d") if j.created_at else ""
            lines.append(f"- {stamp}: {j.entry}")
    return "\n".join(lines)


async def execute_remove_from_workroom(ctx: ToolContext, args: dict[str, Any]) -> str:
    from sqlalchemy import select as _select

    from models.db.workroom import WorkroomItem

    wanted = str(args.get("label", "")).strip()
    if not wanted:
        return "Error: label is required — the pinned item's label or ref_id."
    room, err = await _resolve_room_or_error(ctx, args)
    if err:
        return err
    if isinstance(room, HubRoom):
        data, e = await _hub_room_call(ctx, "GET", f"/workrooms/{room.id}")
        if e:
            return e
        items_ = data.get("items", [])
        if not items_:
            return f'Project room "{room.title}" has no pinned items.'
        low = wanted.lower()
        matches = [
            i for i in items_
            if str(i.get("label", "")).lower() == low or (i.get("ref_id") and i.get("ref_id") == wanted)
        ] or [i for i in items_ if low in str(i.get("label", "")).lower()]
        if not matches:
            listing = "; ".join(f"[{i.get('kind')}] {i.get('label')}" for i in items_[:15])
            return f'No pinned item matches "{wanted}". Currently pinned: {listing}.'
        if len(matches) > 1:
            listing = "; ".join(f"[{i.get('kind')}] {i.get('label')}" for i in matches[:10])
            return f'Several items match "{wanted}": {listing}. Call again with the exact label.'
        it = matches[0]
        _, e = await _hub_room_call(ctx, "DELETE", f"/workrooms/{room.id}/items/{it['id']}")
        if e:
            return e
        return f'Unpinned from "{room.title}" on the hub: [{it.get("kind")}] {it.get("label")}.'
    items = list(
        (
            await ctx.db.execute(
                _select(WorkroomItem).where(WorkroomItem.workroom_id == room.id)
            )
        ).scalars()
    )
    if not items:
        return f'Workroom "{room.title}" has no pinned items.'
    low = wanted.lower()
    matches = [
        i for i in items
        if i.label.lower() == low or (i.ref_id and i.ref_id == wanted)
    ] or [i for i in items if low in i.label.lower()]
    if not matches:
        listing = "; ".join(f"[{i.kind}] {i.label}" for i in items[:15])
        return f'No pinned item matches "{wanted}". Currently pinned: {listing}.'
    if len(matches) > 1:
        listing = "; ".join(f"[{i.kind}] {i.label}" for i in matches[:10])
        return f'Several items match "{wanted}": {listing}. Call again with the exact label.'
    item = matches[0]
    await ctx.db.delete(item)
    return f'Unpinned from "{room.title}": [{item.kind}] {item.label}.'


async def execute_update_workroom(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services.workroom_context import add_journal_entry, record_goal_change

    room, err = await _resolve_room_or_error(ctx, args)
    if err:
        return err
    if isinstance(room, HubRoom):
        body: dict[str, Any] = {}
        new_title = str(args.get("new_title", "")).strip()
        if new_title:
            body["title"] = new_title[:200]
        if args.get("goal") is not None and "goal" in args:
            body["goal"] = str(args["goal"]).strip()[:4000]
        status = str(args.get("status", "")).strip().lower()
        if status:
            if status not in ("active", "archived"):
                return "Error: status must be 'active' or 'archived'."
            body["status"] = status
        if not body:
            return "Nothing to update — provide goal, new_title, or status."
        _, e = await _hub_room_call(ctx, "PATCH", f"/workrooms/{room.id}", body)
        if e:
            return e
        return f'Project room "{body.get("title", room.title)}" on the hub updated ({", ".join(body)}).'
    changed = []
    new_title = str(args.get("new_title", "")).strip()
    if new_title:
        room.title = new_title[:200]
        changed.append(f'title → "{room.title}"')
    if args.get("goal") is not None and "goal" in args:
        new_goal = str(args["goal"]).strip()[:4000]
        await record_goal_change(ctx.db, room, room.goal, new_goal, "Gerry, at the user's request")
        room.goal = new_goal
        changed.append("goal updated")
    status = str(args.get("status", "")).strip().lower()
    if status:
        if status not in ("active", "archived"):
            return "Error: status must be 'active' or 'archived'."
        room.status = status
        changed.append(f"status → {status}")
    if not changed:
        return "Nothing to update — provide goal, new_title, or status."
    await add_journal_entry(ctx.db, room, "Room updated: " + ", ".join(changed))
    return f'Workroom "{room.title}" updated ({", ".join(changed)}).'


async def execute_log_workroom_progress(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services.workroom_context import add_journal_entry

    entry = str(args.get("entry", "")).strip()
    if not entry:
        return "Error: entry is required — one sentence describing the progress."
    room, err = await _resolve_room_or_error(ctx, args)
    if err:
        return err
    if isinstance(room, HubRoom):
        _, e = await _hub_room_call(ctx, "POST", f"/workrooms/{room.id}/journal", {"entry": entry[:4000]})
        if e:
            return e
        return f'Logged to the project room "{room.title}" journal on the hub: {entry}'
    await add_journal_entry(ctx.db, room, entry)
    return f'Logged to "{room.title}" journal: {entry}'


# ── Budget tools (Manage Budgets — Drive-backed personal budgets) ───────────


def _fmt_money(value, currency: str = "USD") -> str:
    if value is None:
        return "—"
    sym = "$" if currency.upper() == "USD" else f"{currency} "
    return f"{sym}{float(value):,.2f}"


async def _resolve_budget(ctx: ToolContext, args: dict[str, Any], key: str = "budget_title"):
    """(budget, None) on success, (None, error_message) otherwise."""
    from sqlalchemy import desc as _desc, select as _select

    from models.db.budget import Budget

    budgets = list(
        (
            await ctx.db.execute(
                _select(Budget)
                .where(Budget.user_id == ctx.user_id)
                .order_by(_desc(Budget.updated_at))
            )
        ).scalars()
    )
    if not budgets:
        return None, (
            "No budgets exist yet. Create one with create_budget, or the user "
            "can use the Manage Budgets page (moon on the Enterprise planet)."
        )
    hint = str(args.get(key, "") or args.get("title", "")).strip().lower()
    if not hint:
        if len(budgets) == 1:
            return budgets[0], None
        listing = "; ".join(f'"{b.title}"' for b in budgets)
        return None, f"The user has several budgets: {listing}. Call again with the title."
    for b in budgets:
        if b.title.lower() == hint:
            return b, None
    matches = [b for b in budgets if hint in b.title.lower() or b.title.lower() in hint]
    if len(matches) == 1:
        return matches[0], None
    listing = "; ".join(f'"{b.title}"' for b in (matches or budgets))
    return None, f'No single budget matches "{hint}". Budgets: {listing}.'


def _budget_write_blocked(budget) -> str | None:
    if budget.external_readonly:
        return (
            f'"{budget.title}" is a linked external sheet — read-only for Little '
            "Gerry. The user can edit it directly in Google Sheets."
        )
    if not budget.gerry_write_enabled:
        return (
            f'You don\'t have write permission on "{budget.title}". The user can '
            "enable it with the 'Let Gerry manage entries' toggle on that "
            "budget's page (Manage Budgets, on the Enterprise planet) — it's "
            "per-budget and revocable anytime."
        )
    return None


async def _journal_budget_write(ctx: ToolContext, budget, entry: str) -> None:
    """Auto-journal a budget write to the current room AND any rooms where
    this budget is pinned (kind='budget'). Never raises."""
    try:
        from sqlalchemy import select as _select

        from models.db.workroom import Workroom, WorkroomItem
        from services.workroom_context import add_journal_entry, get_workroom_for_conversation

        rooms: dict = {}
        current = await get_workroom_for_conversation(ctx.db, ctx.conversation_id)
        if current is not None:
            rooms[current.id] = current
        pinned = list(
            (
                await ctx.db.execute(
                    _select(Workroom)
                    .join(WorkroomItem, WorkroomItem.workroom_id == Workroom.id)
                    .where(
                        Workroom.user_id == ctx.user_id,
                        Workroom.status == "active",
                        WorkroomItem.kind == "budget",
                        WorkroomItem.ref_id.in_([str(budget.id), budget.drive_file_id]),
                    )
                )
            ).scalars()
        )
        for room in pinned:
            rooms.setdefault(room.id, room)
        for room in rooms.values():
            await add_journal_entry(ctx.db, room, entry)
    except Exception:  # noqa: BLE001 — journaling must never break a write
        logger.exception("Failed to journal budget write for %s", budget.id)


def _budget_summary_line(budget) -> str:
    s = budget.cached_summary or {}
    cur = budget.currency or "USD"
    parts = [f"spent {_fmt_money(s.get('total_spent', 0), cur)}"]
    if s.get("total_allocated"):
        parts.append(f"allocated {_fmt_money(s['total_allocated'], cur)}")
    if s.get("allotment") is not None:
        parts.append(f"of {_fmt_money(s['allotment'], cur)}")
        parts.append(f"remaining {_fmt_money(s.get('remaining'), cur)}")
    if s.get("total_collected"):
        parts.append(f"collected {_fmt_money(s['total_collected'], cur)}")
    if s.get("total_expected"):
        parts.append(f"expected in {_fmt_money(s['total_expected'], cur)}")
    parts.append(f"{s.get('entry_count', 0)} entries")
    return ", ".join(parts)


async def execute_list_budgets(ctx: ToolContext, _args: dict[str, Any]) -> str:
    from sqlalchemy import desc as _desc, select as _select

    from models.db.budget import Budget

    budgets = list(
        (
            await ctx.db.execute(
                _select(Budget)
                .where(Budget.user_id == ctx.user_id)
                .order_by(_desc(Budget.updated_at))
            )
        ).scalars()
    )
    if not budgets:
        return (
            "No budgets yet. Create one with create_budget, or the user can use "
            "the Manage Budgets page (moon on the Enterprise planet)."
        )
    lines = [f"Budgets ({len(budgets)}) — personal financial aids, not the company books:"]
    for b in budgets:
        flags = []
        if b.external_readonly:
            flags.append("linked sheet — read-only")
        elif b.gerry_write_enabled:
            flags.append("Gerry may write entries")
        else:
            flags.append("Gerry write permission OFF")
        lines.append(f'- "{b.title}": {_budget_summary_line(b)} ({"; ".join(flags)})')
    return "\n".join(lines)


async def execute_read_budget(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args, key="title")
    if err:
        return err
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Warning — couldn't refresh from the sheet ({exc}); showing the cached copy.\n" + _read_budget_body(budget)
    return _read_budget_body(budget)


def _read_budget_body(budget) -> str:
    s = budget.cached_summary or {}
    cur = budget.currency or "USD"
    lines = [f'Budget "{budget.title}" — {_budget_summary_line(budget)}']
    if budget.external_readonly:
        lines.append("(Linked external sheet — read-only for Little Gerry.)")
    elif not budget.gerry_write_enabled:
        lines.append("(Your write permission is OFF — the user can enable it on the budget's page.)")
    by_cat = s.get("by_category") or {}
    caps = {c["name"]: c.get("cap") for c in (budget.cached_categories or [])}
    if by_cat or caps:
        lines.append("By category:")
        for name in sorted(set(by_cat) | set(caps)):
            cap = caps.get(name)
            cap_str = f" of {_fmt_money(cap, cur)} cap" if cap is not None else ""
            lines.append(f"- {name}: {_fmt_money(by_cat.get(name, 0), cur)}{cap_str}")
    entries = budget.cached_ledger or []
    if entries:
        shown = entries[-40:]
        lines.append(f"Ledger ({len(entries)} entries{', last 40 shown' if len(entries) > 40 else ''}):")
        for e in shown:
            cat = f" [{e['category']}]" if e.get("category") else ""
            note = f" — {e['note']}" if e.get("note") else ""
            status = str(e.get("status") or "Spent")
            lines.append(
                f"- {e.get('date', '?')}: {e.get('description', '')}{cat} "
                f"{_fmt_money(e.get('amount'), cur)} ({status}; source: {e.get('source', '?')}){note}"
            )
    else:
        lines.append("Ledger is empty.")
    est_s = s.get("estimate") or {}
    if est_s.get("line_count"):
        lines.append(
            f"Estimate (plan, not spend): {_fmt_money(est_s.get('total'), cur)} across "
            f"{est_s['line_count']} lines, {est_s.get('mode')} mode — read_budget_estimate for detail."
        )
    lines.append(f"Sheet: {budget.drive_url}")
    return "\n".join(lines)


async def execute_create_budget(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    title = str(args.get("title", "")).strip()
    if not title:
        return "Error: title is required."
    allotment = args.get("allotment")
    try:
        allotment = float(allotment) if allotment is not None else None
    except (TypeError, ValueError):
        return "Error: allotment must be a number."
    raw_cats = args.get("categories") or []
    if isinstance(raw_cats, str):
        raw_cats = [c for c in raw_cats.split(",")]
    categories = [str(c).strip() for c in raw_cats if str(c).strip()][:30]
    try:
        budget = await bs.create_budget(ctx.db, ctx.user_id, title, allotment, "USD", categories)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(ctx, budget, f'Budget "{budget.title}" created by Gerry in chat')
    return (
        f'Budget "{budget.title}" created'
        + (f" with allotment {_fmt_money(allotment)}" if allotment is not None else "")
        + (f" and categories: {', '.join(categories)}" if categories else "")
        + f". It's a Google Sheet on the user's Drive: {budget.drive_url} — also on "
        "the Manage Budgets page. Note: your permission to write entries is OFF "
        "until the user enables it there."
    )


def _match_budget_entries(budget, args: dict[str, Any]) -> list[dict]:
    wanted = str(args.get("description", "")).strip().lower()
    entries = budget.cached_ledger or []
    matches = [e for e in entries if str(e.get("description", "")).strip().lower() == wanted] or [
        e for e in entries if wanted in str(e.get("description", "")).lower()
    ]
    m_amount = args.get("match_amount")
    if m_amount is not None and len(matches) > 1:
        matches = [
            e for e in matches
            if e.get("amount") is not None and abs(float(e["amount"]) - float(m_amount)) <= 0.005
        ] or matches
    m_date = str(args.get("match_date", "")).strip()
    if m_date and len(matches) > 1:
        matches = [e for e in matches if str(e.get("date", "")).strip() == m_date] or matches
    return matches


def _entry_desc(e: dict, currency: str) -> str:
    status = str(e.get("status") or "Spent")
    marker = "" if status == "Spent" else f" [{status}]"
    return (
        f"{e.get('date', '?')}: {e.get('description', '')} "
        f"{_fmt_money(e.get('amount'), currency)}{marker}"
    )


async def execute_add_budget_entry(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    description = str(args.get("description", "")).strip()
    if not description:
        return "Error: description is required."
    try:
        amount = float(args.get("amount"))
    except (TypeError, ValueError):
        return "Error: amount must be a number."
    date = str(args.get("date", "")).strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    status = bs.normalize_status(args.get("status"))
    try:
        await bs.add_entry(
            ctx.db, budget,
            date=date, description=description, amount=amount,
            category=str(args.get("category", "")).strip(),
            note=str(args.get("note", "")).strip(), source="gerry",
            status=status,
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(
        ctx, budget,
        f'Budget "{budget.title}": Gerry added {description} '
        f"({_fmt_money(amount, budget.currency)}, {status})",
    )
    return (
        f'Added to "{budget.title}": {date} — {description} '
        f"{_fmt_money(amount, budget.currency)} as {status}. "
        f"Now {_budget_summary_line(budget)}. Sheet: {budget.drive_url}"
    )


async def execute_update_budget_entry(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    if not args.get("confirm"):
        return (
            "Confirmation required: describe the exact change to the user and "
            "call again with confirm=true only after they explicitly agree."
        )
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    matches = _match_budget_entries(budget, args)
    if not matches:
        return f'No ledger entry matches "{args.get("description", "")}" in "{budget.title}".'
    if len(matches) > 1:
        listing = "; ".join(_entry_desc(e, budget.currency) for e in matches[:10])
        return (
            f"Several entries match: {listing}. Call again with match_amount "
            "and/or match_date to pin down one."
        )
    entry = matches[0]
    fields: dict[str, Any] = {}
    if str(args.get("new_description", "")).strip():
        fields["description"] = str(args["new_description"]).strip()
    if args.get("new_amount") is not None:
        try:
            fields["amount"] = float(args["new_amount"])
        except (TypeError, ValueError):
            return "Error: new_amount must be a number."
    if str(args.get("new_date", "")).strip():
        fields["date"] = str(args["new_date"]).strip()
    if str(args.get("new_category", "")).strip():
        fields["category"] = str(args["new_category"]).strip()
    if args.get("new_note") is not None:
        fields["note"] = str(args["new_note"]).strip()
    if str(args.get("new_status", "")).strip():
        fields["status"] = bs.normalize_status(args["new_status"])
    if not fields:
        return (
            "Nothing to change — provide new_description, new_amount, new_date, "
            "new_category, new_note, or new_status."
        )
    before = _entry_desc(entry, budget.currency)
    try:
        await bs.update_entry(
            ctx.db, budget, int(entry["row"]),
            {"description": entry.get("description"), "amount": entry.get("amount")},
            fields,
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(
        ctx, budget, f'Budget "{budget.title}": Gerry updated entry — {before}'
    )
    return (
        f'Updated in "{budget.title}": {before} → '
        + ", ".join(f"{k}={v}" for k, v in fields.items())
        + f". Now {_budget_summary_line(budget)}."
    )


async def execute_remove_budget_entry(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    if not args.get("confirm"):
        return (
            "Confirmation required: tell the user exactly which entry would be "
            "deleted and call again with confirm=true only after they explicitly agree."
        )
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    matches = _match_budget_entries(budget, args)
    if not matches:
        return f'No ledger entry matches "{args.get("description", "")}" in "{budget.title}". Nothing deleted.'
    if len(matches) > 1:
        listing = "; ".join(_entry_desc(e, budget.currency) for e in matches[:10])
        return (
            f"Several entries match — nothing deleted: {listing}. Call again "
            "with match_amount and/or match_date to pin down exactly one."
        )
    entry = matches[0]
    label = _entry_desc(entry, budget.currency)
    try:
        await bs.delete_entry(
            ctx.db, budget, int(entry["row"]),
            {"description": entry.get("description"), "amount": entry.get("amount")},
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(
        ctx, budget, f'Budget "{budget.title}": Gerry deleted entry — {label}'
    )
    return f'Deleted from "{budget.title}": {label}. Now {_budget_summary_line(budget)}.'


async def execute_get_budget_snapshot(ctx: ToolContext, args: dict[str, Any]) -> str:
    from sqlalchemy import desc as _desc, select as _select

    from models.db.budget import Budget

    hint = str(args.get("title", "")).strip()
    if hint:
        budget, err = await _resolve_budget(ctx, args, key="title")
        if err:
            return err
        budgets = [budget]
    else:
        budgets = list(
            (
                await ctx.db.execute(
                    _select(Budget)
                    .where(Budget.user_id == ctx.user_id)
                    .order_by(_desc(Budget.updated_at))
                )
            ).scalars()
        )
        if not budgets:
            return (
                "No budgets yet. Create one with create_budget, or the user can "
                "use the Manage Budgets page (moon on the Enterprise planet)."
            )
    lines = [f'"{b.title}": {_budget_summary_line(b)}' for b in budgets]
    lines.append("(Cached snapshot — for the full ledger or a fresh read use read_budget.)")
    return "\n".join(lines)


async def execute_set_budget_allotment(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    clear = bool(args.get("clear"))
    amount = None
    if not clear:
        try:
            amount = float(args.get("amount"))
        except (TypeError, ValueError):
            return "Error: give amount as a number, or clear=true to blank the allotment."
        if amount < 0:
            return "Error: the allotment cannot be negative."
    before = _fmt_money(float(budget.allotment), budget.currency) if budget.allotment is not None else "blank"
    after = "blank" if clear else _fmt_money(amount, budget.currency)
    if not args.get("confirm"):
        return (
            f'Confirmation required: this changes the allotment of "{budget.title}" from {before} to '
            f"{after}. Remaining is measured against it. Tell the user, and call again with "
            "confirm=true only after they explicitly agree."
        )
    try:
        await bs.update_settings(ctx.db, budget, allotment=None if clear else amount)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(
        ctx, budget, f'Budget "{budget.title}": Gerry set the allotment {before} → {after}'
    )
    return f'Allotment of "{budget.title}" is now {after} (was {before}). Now {_budget_summary_line(budget)}.'


# ── budget estimates (the plan before the money) ─────────────────────────


def _estimate_body(budget) -> str:
    from services import budget_estimate_service as est

    cur = budget.currency or "USD"
    s = (budget.cached_summary or {}).get("estimate") or {}
    lines_ = budget.cached_estimate or []
    out = [f'Estimate for "{budget.title}" — mode: {s.get("mode", est.MODE_SIMPLE)}']
    if not lines_:
        out.append("No estimate lines yet. Add them with add_estimate_line.")
        out.append(f"Sheet (Estimate tab): {budget.drive_url}")
        return "\n".join(out)
    if s.get("mode") == est.MODE_COST:
        out.append(
            f"Rates: fringe {s.get('fringe_pct', 0):g}%, overhead {s.get('overhead_pct', 0):g}%, "
            f"G&A {s.get('ga_pct', 0):g}%, contingency {s.get('contingency_pct', 0):g}%, fee {s.get('fee_pct', 0):g}%"
        )
    out.append(f"Lines ({len(lines_)}):")
    for l in lines_:
        phase = f"[{l['phase']}] " if l.get("phase") else ""
        cat = f" ({l['category']})" if l.get("category") else ""
        calc = (
            f" ({l['qty']:g} × {_fmt_money(l['unit_cost'], cur)})"
            if l.get("qty") is not None and l.get("unit_cost") is not None else ""
        )
        note = f" — {l['note']}" if l.get("note") else ""
        out.append(f"- {phase}{l.get('kind', 'Other')}{cat}: {l.get('description', '')} {_fmt_money(l.get('amount'), cur)}{calc}{note}")
    if s.get("by_phase") and len(s["by_phase"]) > 1:
        out.append("By phase: " + "; ".join(f"{p} {_fmt_money(v, cur)}" for p, v in s["by_phase"].items()))
    if s.get("mode") == est.MODE_COST:
        out.append(
            f"Labor {_fmt_money(s.get('labor'), cur)} + fringe {_fmt_money(s.get('fringe'), cur)} "
            f"+ overhead {_fmt_money(s.get('overhead'), cur)} + other direct {_fmt_money(s.get('odc'), cur)} "
            f"+ G&A {_fmt_money(s.get('ga'), cur)} = cost {_fmt_money(s.get('cost'), cur)}; "
            f"contingency {_fmt_money(s.get('contingency'), cur)}; fee {_fmt_money(s.get('fee'), cur)}"
        )
    out.append(f"ESTIMATE TOTAL: {_fmt_money(s.get('total'), cur)}")
    when = est.committed_on(budget)
    if when:
        out.append(f"Committed to the ledger as Allocated rows on {when}.")
    out.append(f"Sheet (Estimate tab): {budget.drive_url}")
    return "\n".join(out)


async def execute_read_budget_estimate(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs

    budget, err = await _resolve_budget(ctx, args, key="title")
    if err:
        return err
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Warning — couldn't refresh from the sheet ({exc}); showing the cached copy.\n" + _estimate_body(budget)
    return _estimate_body(budget)


def _estimate_total_line(budget) -> str:
    s = (budget.cached_summary or {}).get("estimate") or {}
    return f"Estimate total now {_fmt_money(s.get('total'), budget.currency or 'USD')} ({s.get('line_count', 0)} lines)."


def _match_estimate_lines(budget, args: dict[str, Any]) -> list[dict]:
    wanted = str(args.get("description", "")).strip().lower()
    lines_ = budget.cached_estimate or []
    matches = [l for l in lines_ if str(l.get("description", "")).strip().lower() == wanted] or [
        l for l in lines_ if wanted in str(l.get("description", "")).lower()
    ]
    phase = str(args.get("match_phase", "")).strip().lower()
    if phase and len(matches) > 1:
        matches = [l for l in matches if str(l.get("phase", "")).strip().lower() == phase] or matches
    return matches


def _estimate_line_desc(l: dict, currency: str) -> str:
    phase = f"[{l['phase']}] " if l.get("phase") else ""
    return f"{phase}{l.get('description', '')} {_fmt_money(l.get('amount'), currency)}"


def _num(args: dict[str, Any], key: str) -> tuple[float | None, str | None]:
    if args.get(key) is None:
        return None, None
    try:
        return float(args[key]), None
    except (TypeError, ValueError):
        return None, f"Error: {key} must be a number."


async def execute_add_estimate_line(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_estimate_service as est, budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    description = str(args.get("description", "")).strip()
    if not description:
        return "Error: description is required."
    nums = {}
    for key in ("qty", "unit_cost", "amount"):
        nums[key], e = _num(args, key)
        if e:
            return e
    try:
        await est.add_line(
            ctx.db, budget,
            phase=str(args.get("phase", "")).strip(), kind=str(args.get("kind", "Other")),
            description=description, note=str(args.get("note", "")).strip(),
            category=str(args.get("category", "")).strip(), **nums,
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    added = (budget.cached_estimate or [])[-1] if budget.cached_estimate else {}
    await _journal_budget_write(
        ctx, budget, f'Budget "{budget.title}": Gerry added estimate line — {_estimate_line_desc(added, budget.currency)}'
    )
    return f'Added to the estimate of "{budget.title}": {_estimate_line_desc(added, budget.currency)}. {_estimate_total_line(budget)}'


async def execute_update_estimate_line(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_estimate_service as est, budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    if not args.get("confirm"):
        return (
            "Confirmation required: describe the exact change to the user and "
            "call again with confirm=true only after they explicitly agree."
        )
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    matches = _match_estimate_lines(budget, args)
    if not matches:
        return f'No estimate line matches "{args.get("description", "")}" in "{budget.title}".'
    if len(matches) > 1:
        listing = "; ".join(_estimate_line_desc(l, budget.currency) for l in matches[:10])
        return f"Several lines match: {listing}. Call again with match_phase to pin down one."
    line_ = matches[0]
    fields: dict[str, Any] = {}
    for src, dst in (("new_description", "description"), ("new_phase", "phase"), ("new_note", "note"), ("new_category", "category")):
        if args.get(src) is not None and (dst in ("note", "category") or str(args[src]).strip()):
            fields[dst] = str(args[src]).strip()
    if str(args.get("new_kind", "")).strip():
        fields["kind"] = est.normalize_kind(args["new_kind"])
    for src, dst in (("new_qty", "qty"), ("new_unit_cost", "unit_cost"), ("new_amount", "amount")):
        val, e = _num(args, src)
        if e:
            return e
        if val is not None:
            fields[dst] = val
    if not fields:
        return "Nothing to change — provide new_description, new_kind, new_qty, new_unit_cost, new_amount, new_phase, new_category, or new_note."
    before = _estimate_line_desc(line_, budget.currency)
    try:
        await est.update_line(
            ctx.db, budget, int(line_["row"]), {"description": line_.get("description")}, fields
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(ctx, budget, f'Budget "{budget.title}": Gerry updated estimate line — {before}')
    return (
        f'Updated estimate line in "{budget.title}": {before} → '
        + ", ".join(f"{k}={v}" for k, v in fields.items())
        + f". {_estimate_total_line(budget)}"
    )


async def execute_remove_estimate_line(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_estimate_service as est, budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    if not args.get("confirm"):
        return (
            "Confirmation required: tell the user exactly which estimate line would be "
            "deleted and call again with confirm=true only after they explicitly agree."
        )
    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    matches = _match_estimate_lines(budget, args)
    if not matches:
        return f'No estimate line matches "{args.get("description", "")}" in "{budget.title}". Nothing deleted.'
    if len(matches) > 1:
        listing = "; ".join(_estimate_line_desc(l, budget.currency) for l in matches[:10])
        return f"Several lines match — nothing deleted: {listing}. Call again with match_phase to pin down exactly one."
    line_ = matches[0]
    label = _estimate_line_desc(line_, budget.currency)
    try:
        await est.delete_line(ctx.db, budget, int(line_["row"]), {"description": line_.get("description")})
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(ctx, budget, f'Budget "{budget.title}": Gerry deleted estimate line — {label}')
    return f'Deleted estimate line from "{budget.title}": {label}. {_estimate_total_line(budget)}'


async def execute_set_estimate_rates(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_estimate_service as est, budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    rates: dict[str, Any] = {}
    for key in ("fringe_pct", "overhead_pct", "ga_pct", "fee_pct", "contingency_pct"):
        val, e = _num(args, key)
        if e:
            return e
        if val is not None:
            rates[key] = val
    mode = str(args.get("mode", "")).strip() or None
    if not rates and not mode:
        return "Nothing to change — give a mode and/or one or more percentages."
    try:
        await est.update_rates(ctx.db, budget, mode=mode, **rates)
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    s = (budget.cached_summary or {}).get("estimate") or {}
    await _journal_budget_write(ctx, budget, f'Budget "{budget.title}": Gerry changed estimate rates/mode')
    return (
        f'Estimate for "{budget.title}" now totals in {s.get("mode")} mode '
        f"(fringe {s.get('fringe_pct', 0):g}%, overhead {s.get('overhead_pct', 0):g}%, "
        f"G&A {s.get('ga_pct', 0):g}%, contingency {s.get('contingency_pct', 0):g}%, fee {s.get('fee_pct', 0):g}%). {_estimate_total_line(budget)}"
    )


async def execute_commit_budget_estimate(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_estimate_service as est, budget_service as bs

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    blocked = _budget_write_blocked(budget)
    if blocked:
        return blocked
    if not args.get("confirm"):
        s = (budget.cached_summary or {}).get("estimate") or {}
        return (
            f"Confirmation required: this writes {s.get('line_count', 0)} estimate lines to the "
            f"ledger as Allocated rows totalling {_fmt_money(s.get('total'), budget.currency)}"
            + (" and sets the allotment to that total" if args.get("set_allotment", True) else "")
            + ". Tell the user, and call again with confirm=true only after they explicitly agree."
        )
    try:
        result = await est.commit(
            ctx.db, budget,
            set_allotment=bool(args.get("set_allotment", True)), force=bool(args.get("force")),
        )
    except bs.BudgetError as exc:
        return f"Error: {exc}"
    await _journal_budget_write(
        ctx, budget,
        f'Budget "{budget.title}": Gerry committed the estimate — {result["rows_added"]} Allocated rows, '
        f"{_fmt_money(result['allocated'], budget.currency)}",
    )
    return (
        f'Committed the estimate of "{budget.title}": {result["rows_added"]} Allocated ledger rows, '
        f"{_fmt_money(result['allocated'], budget.currency)}"
        + (", allotment set to match" if result["allotment_set"] else "")
        + f". Now {_budget_summary_line(budget)}."
    )


async def _suggest_budget_entry_for_invoice(
    ctx: ToolContext, result: dict, message_id: str
) -> str:
    """Offer a ledger entry for a just-filed invoice as an accept/dismiss
    suggestion — never a silent write. Returns a sentence for the reply,
    or '' when no sensible target budget exists."""
    from sqlalchemy import select as _select

    from models.db.assistant import AssistantSuggestion
    from models.db.budget import Budget
    from models.db.enums import NotificationType
    from repositories.conversation_repo import NotificationRepository

    amount = result.get("amount")
    if amount is None:
        return ""
    budgets = list(
        (
            await ctx.db.execute(
                _select(Budget).where(
                    Budget.user_id == ctx.user_id,
                    Budget.external_readonly.is_(False),
                )
            )
        ).scalars()
    )
    if not budgets:
        return ""
    company = str(result.get("company", "")).strip()
    cl = company.lower()
    matches = [
        b for b in budgets
        if cl and (cl in b.title.lower() or b.title.lower() in cl)
    ]
    target = matches[0] if len(matches) == 1 else (budgets[0] if len(budgets) == 1 else None)
    if target is None:
        return ""

    source_id = f"invoice:{message_id}:{result.get('filename', '')}"[:255]
    prior = (
        await ctx.db.execute(
            _select(AssistantSuggestion).where(
                AssistantSuggestion.user_id == ctx.user_id,
                AssistantSuggestion.kind == "budget_entry",
                AssistantSuggestion.source_id == source_id,
            )
        )
    ).scalar_one_or_none()
    if prior is not None:
        return ""

    entry = {
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "description": f"{company} invoice — {result.get('filename', '')}"[:300],
        "amount": float(amount),
        "category": "",
        "note": f"Filed from email: {result.get('subject', '')[:120]}",
    }
    s = AssistantSuggestion(
        user_id=ctx.user_id,
        kind="budget_entry",
        status="pending",
        title=f'Log {_fmt_money(amount, target.currency)} to budget "{target.title}"?'[:500],
        summary=f"From the {company} invoice just filed ({result.get('filename', '')}).",
        source_type="invoice_filing",
        source_id=source_id,
        source_url=result.get("url") or None,
        payload={"budget_id": str(target.id), "budget_title": target.title, "entry": entry},
    )
    ctx.db.add(s)
    await ctx.db.flush()
    try:
        await NotificationRepository(ctx.db).create(
            user_id=ctx.user_id,
            type=NotificationType.APPROVAL_REQUIRED.value,
            title=s.title,
            message=s.summary,
            entity_type="assistant_suggestion",
            entity_id=s.id,
        )
    except Exception:  # noqa: BLE001 — the suggestion still shows on the page
        logger.exception("Failed to notify for budget_entry suggestion")
    return (
        f' I also suggested logging {_fmt_money(amount, target.currency)} to the '
        f'"{target.title}" budget — accept or dismiss it on the Assistant page.'
    )


async def execute_file_invoice_from_email(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import invoice_service as inv
    from services.workroom_context import log_room_event

    try:
        result = await inv.file_invoice_from_email(
            ctx.db,
            str(args.get("message_id", "")),
            company=str(args.get("company", "")),
            attachment_filename=str(args.get("attachment_filename", "")),
        )
    except inv.InvoiceError as exc:
        return str(exc)
    if result["status"] == "duplicate":
        return (
            f'"{result["filename"]}" is already in the {result["folder_name"]} folder '
            f"({result['existing_url']}) — not re-uploaded. The sheet pipeline "
            "has it (or will on its next 9am scan)."
        )
    await log_room_event(
        ctx.db, ctx.conversation_id,
        f'Filed invoice {result["filename"]} to {result["folder_name"]}',
    )
    suggestion_note = await _suggest_budget_entry_for_invoice(
        ctx, result, str(args.get("message_id", ""))
    )
    return (
        f'Filed "{result["filename"]}" to the {result["folder_name"]} folder: '
        f"{result['url']}. The invoice sheet's daily 9am pipeline will ingest it "
        "(or the user can run 'Scan folders now' from the sheet's PMI Control "
        "Panel for immediate ingestion)." + suggestion_note
    )


async def execute_compare_budget_to_odoo(ctx: ToolContext, args: dict[str, Any]) -> str:
    from services import budget_service as bs
    from services import erp

    budget, err = await _resolve_budget(ctx, args)
    if err:
        return err
    dataset = str(args.get("dataset", "")).strip().lower() or "invoices"
    if dataset not in ("purchases", "invoices", "sales"):
        return "Error: dataset must be purchases, invoices, or sales."
    conn = await erp.load_connection(ctx.db, ctx.user_id)
    if conn is None:
        return f"Error: {erp.not_connected_message()}"
    provider = erp.provider_for(conn)
    label = provider.label

    try:
        await bs.refresh_budget(ctx.db, budget)
    except bs.BudgetError:
        pass  # cached copy still makes an honest comparison — noted below

    search = str(args.get("search", "")).strip() or budget.title
    try:
        result = await provider.search_read(conn, dataset, search, 100)
    except erp.ErpError as exc:
        if "doesn't exist" in str(exc):
            return (
                f"{label} doesn't have the {dataset} module installed on this "
                "instance. Try dataset='invoices' (accounting moves, which "
                "include vendor bills) or 'sales'."
            )
        return f"{label} error: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"{label} read failed: {exc}"
    rows = result.get("rows", [])
    odoo_total = 0.0
    for row in rows:
        try:
            odoo_total += float(row.get("amount_total") or 0)
        except (TypeError, ValueError):
            continue

    s = budget.cached_summary or {}
    cur = budget.currency or "USD"
    tracked = float(s.get("total_spent") or 0)
    lines = [
        f'Advisory cross-check — budget "{budget.title}" vs {label} {result.get("label", dataset)} matching "{search}":',
        f"- Personal budget tracking: {_fmt_money(tracked, cur)} ({s.get('entry_count', 0)} entries)",
        f"- {label} {result.get('label', dataset)}: {_fmt_money(odoo_total, cur)} ({len(rows)} record(s))",
        f"- Difference: {_fmt_money(abs(tracked - odoo_total), cur)} "
        + ("(budget tracks more)" if tracked > odoo_total else f"({label} shows more)" if odoo_total > tracked else "(they agree)"),
        "Advisory only: a personal ledger and ERP actuals track different things "
        "and may legitimately differ (timing, scope, untracked items).",
    ]
    if not rows:
        lines.insert(3, f"  (No {label} records matched \"{search}\" — try a different search term.)")
    return "\n".join(lines)


async def execute_get_calendar_events(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import calendar_events, get_credentials
    if not get_credentials():
        return _google_not_connected()
    days_behind = int(args.get("days_behind", 0))
    days_ahead = int(args.get("days_ahead", 7))
    try:
        events = await asyncio.get_event_loop().run_in_executor(
            None, lambda: calendar_events(days_behind, days_ahead)
        )
    except Exception as exc:
        return f"Calendar fetch failed: {exc}"
    if not events:
        return f"No calendar events in the next {days_ahead} day(s)."
    lines = [f"Calendar events ({len(events)} found):\n"]
    for e in events:
        attendee_str = ", ".join(e["attendees"]) if e["attendees"] else ""
        lines.append(
            f"• {e['title']}\n"
            f"  Start: {e['start']}  End: {e['end']}\n"
            + (f"  Location: {e['location']}\n" if e["location"] else "")
            + (f"  Attendees: {attendee_str}\n" if attendee_str else "")
            + (f"  {e['description']}\n" if e["description"] else "")
            + f"  URL: {e['url']}"
        )
    return "\n\n".join(lines)


async def execute_add_contacts(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Upsert manual contacts into Gerry's own contact store (the app's
    Communications → Contacts page). Mirrors the POST /api/google/contacts
    endpoint's shape so the page shows them identically."""
    from services import email_contacts as ec

    raw = args.get("contacts")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return "Error: 'contacts' must be a non-empty array of {email, name?, company?, notes?}."

    contacts = await ec.get_contacts(ctx.db)
    added: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            skipped.append(str(item)[:60])
            continue
        email = ec.extract_email(str(item.get("email", "")))
        if not email or "@" not in email:
            skipped.append(str(item.get("email", "(no email)"))[:60])
            continue
        domain = ec.domain_of(email)
        existing = contacts.get(email, {})
        name = str(item.get("name") or "").strip() or (existing.get("name") or "")
        company = (
            str(item.get("company") or "").strip()
            or existing.get("company")
            or ec.company_from_domain(domain)
        )
        notes = str(item.get("notes") or "").strip() or (existing.get("notes") or "")
        contacts[email] = {
            "email": email,
            "name": name,
            "company": company,
            "domain": domain,
            "notes": notes,
            "source": "manual",
            "count": int(existing.get("count", 0) or 0),
            "last_seen": existing.get("last_seen", ""),
        }
        (updated if existing else added).append(f"{name or email} <{email}>")

    if added or updated:
        await ec.save_contacts(ctx.db, contacts, ctx.user_id)

    parts: list[str] = []
    if added:
        parts.append(f"Added {len(added)} contact(s): " + "; ".join(added))
    if updated:
        parts.append(f"Updated {len(updated)} existing contact(s): " + "; ".join(updated))
    if skipped:
        parts.append(f"Skipped {len(skipped)} entry(ies) without a valid email: " + "; ".join(skipped))
    if not parts:
        return "No contacts were added — every entry was missing a valid email address."
    parts.append("They now appear on the Contacts page (Communications → Contacts).")
    return "\n".join(parts)


async def _find_meetings(ctx: ToolContext, query: str, limit: int) -> list:
    from sqlalchemy import or_, select

    from models.db.meeting import MeetingNote

    stmt = select(MeetingNote).where(MeetingNote.created_by == ctx.user_id)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                MeetingNote.title.ilike(like),
                MeetingNote.summary.ilike(like),
                MeetingNote.raw_transcript.ilike(like),
            )
        )
    stmt = stmt.order_by(MeetingNote.created_at.desc()).limit(limit)
    return list((await ctx.db.execute(stmt)).scalars())


def _meeting_line(m) -> str:
    when = (m.meeting_date or m.created_at).date()
    state = "summarised" if m.summary else "transcript only"
    who = f", with {', '.join(m.attendees[:4])}" if m.attendees else ""
    return f"- {when} · \"{m.title}\" [{state}]{who} (id={m.id})"


async def execute_list_meetings(ctx: ToolContext, args: dict[str, Any]) -> str:
    limit = max(1, min(int(args.get("limit", 10) or 10), 25))
    meetings = await _find_meetings(ctx, "", limit)
    if not meetings:
        return (
            "No meeting notes yet. Little Gerry records meetings from the computer's "
            "audio when the user accepts the consent card, and the user can also import "
            "a recording or paste notes on the Meetings page."
        )
    return "\n".join([f"Recent meetings ({len(meetings)}):", *(_meeting_line(m) for m in meetings)])


async def execute_search_meetings(ctx: ToolContext, args: dict[str, Any]) -> str:
    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."
    limit = max(1, min(int(args.get("limit", 5) or 5), 15))
    meetings = await _find_meetings(ctx, query, limit)
    if not meetings:
        return f"No meeting notes mention \"{query}\"."

    out = [f"Meetings mentioning \"{query}\" ({len(meetings)}):"]
    for m in meetings:
        out.append(_meeting_line(m))
        # A line of transcript around the hit is usually enough to decide whether
        # the meeting is worth reading in full.
        pos = m.raw_transcript.lower().find(query.lower())
        if pos >= 0:
            snippet = " ".join(m.raw_transcript[max(0, pos - 120) : pos + 240].split())
            out.append(f"    …{snippet}…")
    out.append("Use read_meeting with an id above for the full note.")
    return "\n".join(out)


async def _attendees_from_gmail_invite(meeting) -> list[str]:
    """Who was invited, read from the invitation email nearest the meeting's day.

    Returns "Name <email>" strings, or [] when Google is not connected or no
    invitation within two days of the meeting matches. Never raises.
    """
    import asyncio
    from datetime import datetime, timedelta, timezone

    from services import google_service as gs

    try:
        if not gs.get_credentials():
            return []
        when = meeting.meeting_date or meeting.created_at
        if when is None:
            return []
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age_days = max(1, (datetime.now(timezone.utc) - when).days + 3)
        invites = await asyncio.to_thread(
            lambda: gs.gmail_recent_invitations(days=min(age_days, 60), max_results=40)
        )
    except Exception:  # noqa: BLE001 — a lookup failure is just "nothing found"
        return []

    title_words = {w.lower() for w in (meeting.title or "").split() if len(w) >= 4}
    best, best_score = None, 0.0
    for inv in invites:
        score = 0.0
        start = str(inv.get("start") or "")
        try:
            if start:
                s = datetime.fromisoformat(start.replace("Z", "+00:00"))
                if s.tzinfo is None:
                    s = s.replace(tzinfo=timezone.utc)
                gap = abs((s - when).total_seconds())
                if gap > 2 * 86400:
                    continue
                score += max(0.0, 2.0 - gap / 86400)  # closer in time scores higher
        except ValueError:
            pass
        words = {w.lower() for w in str(inv.get("title") or "").split() if len(w) >= 4}
        score += len(title_words & words)
        if inv.get("attendees") and score > best_score:
            best, best_score = inv, score
    if best is None or best_score <= 0:
        return []
    out: list[str] = []
    for a in best.get("attendees", []):
        email = a.get("email", "")
        if not email:
            continue
        name = (a.get("name") or "").strip()
        out.append(f"{name} <{email}>" if name else email)
    return out


async def execute_read_meeting(ctx: ToolContext, args: dict[str, Any]) -> str:
    from sqlalchemy import select

    from models.db.meeting import MeetingNote

    meeting = None
    raw_id = str(args.get("meeting_id", "")).strip()
    if raw_id:
        try:
            meeting = (
                await ctx.db.execute(
                    select(MeetingNote).where(
                        MeetingNote.id == uuid.UUID(raw_id),
                        MeetingNote.created_by == ctx.user_id,
                    )
                )
            ).scalar_one_or_none()
        except ValueError:
            return f"\"{raw_id}\" is not a valid meeting id."
    if meeting is None:
        matches = await _find_meetings(ctx, str(args.get("query", "")).strip(), 5)
        if not matches:
            return "No matching meeting note found. Call list_meetings to see what exists."
        if len(matches) > 1 and args.get("query"):
            return "\n".join(
                ["Several meetings match — call read_meeting again with one of these ids:",
                 *(_meeting_line(m) for m in matches)]
            )
        meeting = matches[0]

    when = (meeting.meeting_date or meeting.created_at).date()
    out = [f"Meeting: {meeting.title}", f"Date: {when}"]
    if meeting.attendees:
        out.append(f"Attendees: {', '.join(meeting.attendees)}")
    else:
        # The precheck saw no calendar event. Most invites arrive by mail and
        # are never accepted into the calendar, so look for the invitation in
        # Gmail around the meeting's date before saying nobody is known.
        found = await _attendees_from_gmail_invite(meeting)
        if found:
            out.append(
                "Attendees (from the invitation in Gmail — the meeting was not on the calendar): "
                + ", ".join(found)
            )
        else:
            out.append(
                "Attendees: none recorded — no calendar event or Gmail invitation was found. "
                "Ask the user who was there before drafting to anyone, or search_gmail for the "
                "thread the meeting was arranged in."
            )
    for label, value in (
        ("Summary", meeting.summary),
        ("Decisions", meeting.decisions),
        ("Action items", meeting.action_items),
        ("Next steps", meeting.next_steps),
    ):
        if value:
            out.append(f"\n{label}:\n{value}")
    if not meeting.summary:
        out.append("\n(Not summarised yet — only the raw transcript is available.)")
    if args.get("include_transcript", True):
        out.append(f"\nTranscript:\n{meeting.raw_transcript[:20000]}")
        if len(meeting.raw_transcript) > 20000:
            out.append("… (transcript truncated)")
    return "\n".join(out)


async def execute_search_contacts(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.email_contacts import get_contacts, search_contacts_store
    from services.google_service import contacts_search, get_credentials

    query = str(args.get("query", "")).strip()
    if not query:
        return "Error: query must not be empty."

    # Gerry's own contacts, derived from email senders + manual entries.
    local: list[dict] = []
    try:
        store = await get_contacts(ctx.db)
        local = search_contacts_store(store, query, 10)
    except Exception:
        local = []

    # Google Contacts (only if the account is connected).
    google: list[dict] = []
    if get_credentials():
        try:
            google = await asyncio.get_event_loop().run_in_executor(
                None, lambda: contacts_search(query, 10)
            )
        except Exception:
            google = []

    if not local and not google:
        return f"No contacts found for: {query}"

    lines: list[str] = []
    if local:
        lines.append(f"{_brand.company_short} contacts (from email) matching '{query}':")
        for c in local:
            company = f" — {c['company']}" if c.get("company") else ""
            seen = f" (seen {c.get('count', 0)}x)" if c.get("count") else ""
            lines.append(
                f"Name: {c.get('name') or '(unknown)'}{company}\nEmail: {c['email']}{seen}"
            )
    if google:
        lines.append(f"Google Contacts matching '{query}':")
        for c in google:
            lines.append(
                f"Name: {c['name']}\nEmail: {c['email']}\n"
                f"Phone: {c['phone']}\nCompany: {c['company']}"
            )
    return "\n\n".join(lines)


async def execute_read_google_sheet(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import sheets_read, get_credentials
    if not get_credentials():
        return _google_not_connected()
    spreadsheet_id = str(args.get("spreadsheet_id", "")).strip()
    if not spreadsheet_id:
        return "Error: spreadsheet_id is required."
    range_ = str(args.get("range", "Sheet1")).strip() or "Sheet1"
    try:
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: sheets_read(spreadsheet_id, range_)
        )
    except Exception as exc:
        return f"Failed to read spreadsheet: {exc}"
    rows = result.get("rows", [])
    if not rows:
        return f"Spreadsheet range '{range_}' is empty."
    # Format as a simple table
    lines = [f"Sheet data ({result['row_count']} rows, range: {result['range']}):\n"]
    for row in rows[:100]:  # cap at 100 rows
        lines.append("\t".join(str(cell) for cell in row))
    if result["row_count"] > 100:
        lines.append(f"... ({result['row_count'] - 100} more rows)")
    return "\n".join(lines)


async def execute_list_google_tasks(ctx: ToolContext, args: dict[str, Any]) -> str:
    import asyncio
    from services.google_service import tasks_list, get_credentials
    if not get_credentials():
        return _google_not_connected()
    max_results = min(int(args.get("max_results", 25)), 50)
    try:
        tasks = await asyncio.get_event_loop().run_in_executor(
            None, lambda: tasks_list(max_results)
        )
    except Exception as exc:
        return f"Failed to fetch Google Tasks: {exc}"
    if not tasks:
        return "No incomplete Google Tasks found."
    lines = [f"Google Tasks ({len(tasks)} incomplete):\n"]
    for t in tasks:
        due_str = f", due {t['due'][:10]}" if t.get("due") else ""
        notes_str = f"\n  Notes: {t['notes']}" if t.get("notes") else ""
        lines.append(f"• [{t['list']}] {t['title']}{due_str}{notes_str}")
    return "\n".join(lines)


_GENERATED_FILES_DIR = Path(__file__).resolve().parent.parent.parent / "generated_files"


async def execute_generate_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    filename = str(args.get("filename", "output.txt")).strip()
    content  = str(args.get("content", ""))

    # Sanitize filename
    filename = re.sub(r"[^\w.\-]", "_", filename)
    allowed = {".txt", ".md", ".csv", ".json"}
    suffix = Path(filename).suffix.lower()
    if suffix not in allowed:
        filename = Path(filename).stem + ".txt"

    _GENERATED_FILES_DIR.mkdir(exist_ok=True)
    uid_prefix = uuid.uuid4().hex[:8]
    safe_name = f"{uid_prefix}_{filename}"
    out_path = _GENERATED_FILES_DIR / safe_name
    out_path.write_text(content, encoding="utf-8")

    # Read-back verification: confirm the file actually landed on disk before
    # reporting success, so a silent write failure can never be reported as done.
    if not out_path.is_file():
        return "Error: file was not created — nothing was written to disk. Treat as failed."
    written = out_path.stat().st_size
    if content and written == 0:
        return "Error: file was created empty despite having content. Treat as failed."
    from services.workroom_context import auto_pin_if_room, log_room_event
    await auto_pin_if_room(ctx.db, ctx.conversation_id, "generated_file", filename, safe_name)
    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry generated file: {filename}")
    return f"File created and verified ({written} bytes): /api/files/{safe_name}"


def _add_markdown_runs(paragraph, text: str) -> None:
    """Add text to a python-docx paragraph, rendering **bold** spans as bold runs."""
    for i, segment in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if not segment:
            continue
        run = paragraph.add_run(segment)
        run.bold = bool(i % 2)  # odd indices are the captured bold groups


async def execute_create_docx(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Build a real Word (.docx) document from lightweight Markdown content.

    Two looks (see ``services.design_system``): ``brand`` — the Precisian
    Medical design system (Archivo + JetBrains Mono embedded, black/white with
    one red accent, hairline-ruled tables and numbered rows) for every ordinary
    deliverable; ``controlled`` — the plain controlled-document styling (base
    font, accent-coloured heading/table/banner fills) kept for FDA / QMS /
    risk-management / regulatory documents. Both render real page
    headers/footers with automatic 'Page X of Y' fields and pipe tables as
    Word tables.
    """
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor

    from services import design_system as ds

    filename = str(args.get("filename", "document.docx")).strip()
    title = str(args.get("title", "")).strip()
    content = str(args.get("content", ""))
    font_name = str(args.get("font", "")).strip()
    try:
        font_size = float(args.get("font_size") or 0)
    except (TypeError, ValueError):
        font_size = 0
    header_left = str(args.get("header_left", "")).strip()
    header_right = str(args.get("header_right", "")).strip()
    footer_left = str(args.get("footer_left", "")).strip()
    accent = re.sub(r"[^0-9A-Fa-f]", "", str(args.get("accent_color", "")))[:6] or "1F3864"
    banner_label = str(args.get("banner_label", "")).strip()
    banner_title = str(args.get("banner_title", "")).strip()
    banner_subtitle = str(args.get("banner_subtitle", "")).strip()
    cover_logo = bool(args.get("cover_logo"))

    style = ds.resolve_doc_style(
        str(args.get("style", "")),
        filename, title, banner_label, banner_title, banner_subtitle, header_left, header_right,
    )
    brand = style == ds.BRAND
    T = ds.tokens()
    R = ds.rules()
    if brand:
        # The design system is the one source of truth: font and accent
        # requests are not honoured here (size is — it is not a brand matter).
        font_name = T.font_display
        accent = T.black
    # Light tint of the accent for banner secondary lines (label/subtitle).
    _a = [int(accent[i : i + 2], 16) for i in (0, 2, 4)]
    tint = "".join(f"{c + int((255 - c) * 0.62):02X}" for c in _a)

    # Sanitize filename and force a .docx extension
    filename = re.sub(r"[^\w.\- ]", "_", filename).strip() or "document.docx"
    if Path(filename).suffix.lower() not in (".docx", ".doc"):
        filename = Path(filename).stem + ".docx"
    if Path(filename).suffix.lower() == ".doc":
        # python-docx only writes the modern format
        filename = Path(filename).stem + ".docx"

    document = docx.Document()

    _PPR_AFTER_PBDR = (
        "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
        "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi",
        "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
        "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment",
        "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr",
        "w:pPrChange",
    )
    _RPR_AFTER_SPACING = (
        "w:w", "w:kern", "w:position", "w:sz", "w:szCs", "w:highlight", "w:u", "w:effect",
        "w:bdr", "w:shd", "w:fitText", "w:vertAlign", "w:rtl", "w:cs", "w:em", "w:lang",
        "w:eastAsianLayout", "w:specVanish", "w:oMath",
    )

    def _set_font(font, name: str) -> None:
        """Name a font on every script slot and drop theme-font references,
        which otherwise win over the explicit name in Word."""
        font.name = name
        rfonts = font._element.get_or_add_rPr().find(qn("w:rFonts"))
        if rfonts is not None:
            for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
                rfonts.attrib.pop(qn(f"w:{attr}"), None)
            rfonts.set(qn("w:eastAsia"), name)
            rfonts.set(qn("w:cs"), name)

    def _run_spacing(run_or_style, twips: int) -> None:
        rpr = run_or_style._element.get_or_add_rPr()
        sp = rpr.find(qn("w:spacing"))
        if sp is None:
            sp = OxmlElement("w:spacing")
            rpr.insert_element_before(sp, *_RPR_AFTER_SPACING)
        sp.set(qn("w:val"), str(twips))

    def _para_border(paragraph_or_style, edge: str, color: str | None, sz: int, space: int = 4) -> None:
        """Paragraph border on one edge (replaces any existing border there);
        ``color=None`` writes an explicit 'nil' border, which overrides a style."""
        ppr = paragraph_or_style._element.get_or_add_pPr()
        pbdr = ppr.find(qn("w:pBdr"))
        if pbdr is None:
            pbdr = OxmlElement("w:pBdr")
            ppr.insert_element_before(pbdr, *_PPR_AFTER_PBDR)
        for old in pbdr.findall(qn(f"w:{edge}")):
            pbdr.remove(old)
        el = OxmlElement(f"w:{edge}")
        if color is None:
            el.set(qn("w:val"), "nil")
        else:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(sz))
            el.set(qn("w:space"), str(space))
            el.set(qn("w:color"), color)
        pbdr.append(el)

    def _mono(run, size: float, color: str, upper: bool = True, bold: bool = False) -> None:
        """A mono label — the system's texture: small, tracked, uppercase.
        Field runs (PAGE / NUMPAGES) carry no text and are left untouched."""
        if upper and run.text and R.eyebrow_caps:
            run.text = run.text.upper()
        _set_font(run.font, T.font_mono)
        run.font.size = Pt(size)
        run.font.color.rgb = RGBColor.from_string(color)
        run.bold = bold
        _run_spacing(run, T.mono_tracking_twips)

    # Base typography (applies to Normal; headings keep their theme fonts).
    normal = document.styles["Normal"]
    if font_name:
        _set_font(normal.font, font_name)
    if font_size > 0:
        normal.font.size = Pt(font_size)
    elif brand:
        normal.font.size = Pt(T.body_pt)
    if brand:
        normal.font.color.rgb = RGBColor.from_string(T.ink_500)
        normal.paragraph_format.line_spacing = 1.3
        normal.paragraph_format.space_after = Pt(6)
        # Title: display bold, tight tracking, the headline's red accent line.
        try:
            ts = document.styles["Title"]
            _set_font(ts.font, T.font_display)
            ts.font.size = Pt(T.title_pt)
            ts.font.bold = True
            ts.font.color.rgb = RGBColor.from_string(T.black)
            _run_spacing(ts, T.display_tracking_twips)
            if R.title_rule:
                _para_border(ts, "bottom", T.red, 16, space=8)
            ts.paragraph_format.space_after = Pt(18)
        except Exception:  # noqa: BLE001 — style may be absent in exotic bases
            pass
        for h, size, top_rule in (("Heading 1", T.h1_pt, True), ("Heading 2", T.h2_pt, False), ("Heading 3", T.h3_pt, False)):
            try:
                hs = document.styles[h]
                _set_font(hs.font, T.font_display)
                hs.font.size = Pt(size)
                hs.font.bold = True
                hs.font.italic = False
                hs.font.color.rgb = RGBColor.from_string(T.black)
                _run_spacing(hs, T.display_tracking_twips // 2)
                hs.paragraph_format.space_before = Pt(18 if top_rule else 12)
                hs.paragraph_format.space_after = Pt(6)
                if top_rule and R.section_hairlines:
                    # Sections are separated by a hairline, never a box.
                    _para_border(hs, "top", T.hairline, 4, space=10)
            except Exception:  # noqa: BLE001
                pass
    else:
        # Brand the heading styles with the accent color (reference docs use the
        # company navy/teal for headings rather than Word's default blue).
        for h in ("Heading 1", "Heading 2", "Heading 3"):
            try:
                document.styles[h].font.color.rgb = RGBColor.from_string(accent)
                if font_name:
                    document.styles[h].font.name = font_name
            except Exception:  # noqa: BLE001 — style may be absent in exotic bases
                pass

    def _page_field(paragraph, code: str) -> None:
        """Append a Word field (PAGE / NUMPAGES) to a paragraph."""
        run = paragraph.add_run()
        begin = OxmlElement("w:fldChar")
        begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" {code} "
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        run._r.append(begin)
        run._r.append(instr)
        run._r.append(end)

    # Page header/footer — the built-in Header/Footer styles carry centre +
    # right tab stops, so "left\t\tright" lands text on both edges. Controlled
    # documents render these in small gray type: 9pt, #666666; brand documents
    # as mono uppercase chrome.
    def _hf_style(paragraph) -> None:
        for r in paragraph.runs:
            if brand:
                _mono(r, T.chrome_pt, T.ink_300)
            else:
                r.font.size = Pt(9)
                r.font.color.rgb = RGBColor.from_string("666666")
                if font_name:
                    r.font.name = font_name

    section = document.sections[0]
    if header_left or header_right:
        hp = section.header.paragraphs[0]
        hp.text = ""
        hp.add_run(f"{header_left}\t\t{header_right}")
        _hf_style(hp)
    if footer_left or content:
        fp = section.footer.paragraphs[0]
        fp.text = ""
        if brand and not footer_left:
            footer_left = R.footer_wording or _brand.company_name
        if footer_left:
            fp.add_run(f"{footer_left}\t\tPage ")
        else:
            fp.add_run("\t\tPage ")
        _page_field(fp, "PAGE")
        fp.add_run(" of ")
        _page_field(fp, "NUMPAGES")
        _hf_style(fp)

    def _shade(cell, fill: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), fill)
        tc_pr.append(shd)

    def _borders(parent_pr, tag: str, spec: dict[str, tuple[str, int, str] | None], *successors: str) -> None:
        """Set tblBorders/tcBorders: edge -> (val, sz, color) or None for none."""
        borders = parent_pr.find(qn(f"w:{tag}"))
        if borders is None:
            borders = OxmlElement(f"w:{tag}")
            parent_pr.insert_element_before(borders, *successors)
        for edge, value in spec.items():
            for old in borders.findall(qn(f"w:{edge}")):
                borders.remove(old)
            el = OxmlElement(f"w:{edge}")
            if value is None:
                el.set(qn("w:val"), "nil")
            else:
                val, sz, color = value
                el.set(qn("w:val"), val)
                el.set(qn("w:sz"), str(sz))
                el.set(qn("w:space"), "0")
                el.set(qn("w:color"), color)
            borders.append(el)

    def _thin_borders(table) -> None:
        """Thin single borders on every edge — the label/value grid look."""
        tbl_pr = table._tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), "4")
            el.set(qn("w:color"), "404040")
            borders.append(el)
        tbl_pr.append(borders)

    def _hairline_table(table) -> None:
        """Brand tables: rows divided by hairlines, no verticals, no box."""
        tbl_pr = table._tbl.tblPr
        hair = ("single", 4, T.hairline)
        _borders(tbl_pr, "tblBorders", {
            "top": None, "left": None, "right": None, "insideV": None,
            "insideH": hair, "bottom": hair,
        }, "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
        mar = OxmlElement("w:tblCellMar")
        for edge, val in (("top", "70"), ("left", "40"), ("bottom", "70"), ("right", "80")):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:w"), val)
            el.set(qn("w:type"), "dxa")
            mar.append(el)
        tbl_pr.insert_element_before(mar, "w:tblLook")

    def _cell_margins(cell, twips: int) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        mar = OxmlElement("w:tcMar")
        for edge in ("top", "left", "bottom", "right"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:w"), str(twips))
            el.set(qn("w:type"), "dxa")
            mar.append(el)
        tc_pr.append(mar)

    logo_note = ""
    if cover_logo:
        # Company mark centred at the top of the cover sheet (PMI: "Spaceman Black").
        from services import design_tokens as _dt

        logo_path = _dt.logo_path("light")
        if logo_path is not None and logo_path.is_file():
            lp = document.add_paragraph()
            lp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            lp.add_run().add_picture(str(logo_path), width=Inches(2.2))
            document.add_paragraph()
        else:
            logo_note = " NOTE: no company logo is set (Settings → Design) — logo NOT embedded."

    if banner_label or banner_title or banner_subtitle:
        # Title block. Controlled: one accent-filled cell, centred label /
        # title / subtitle. Brand: the brand's dark ground — accent mono eyebrow,
        # light display title, muted subtitle, set left. The design tokens can
        # swap the ground for the accent colour, or drop the fill altogether.
        bt = document.add_table(rows=1, cols=1)
        bcell = bt.rows[0].cells[0]
        banner_style = R.banner_style if brand else "dark"
        ground = accent
        if brand and banner_style == "accent":
            ground = T.red
        if banner_style != "none":
            _shade(bcell, ground)
        if brand:
            _cell_margins(bcell, 280)
        first = True
        if brand and banner_style == "accent":
            rows = (
                (banner_label, T.mono_pt, True, T.white, True),
                (banner_title, 22, True, T.white, False),
                (banner_subtitle, 10, False, T.white, False),
            )
        elif brand and banner_style == "none":
            rows = (
                (banner_label, T.mono_pt, True, T.red, True),
                (banner_title, 22, True, T.black, False),
                (banner_subtitle, 10, False, T.ink_300, False),
            )
        elif brand:
            rows = (
                (banner_label, T.mono_pt, True, T.red, True),
                (banner_title, 22, True, T.white, False),
                (banner_subtitle, 10, False, T.ink_200, False),
            )
        else:
            rows = (
                (banner_label, 9, True, tint, False),
                (banner_title, 22, True, "FFFFFF", False),
                (banner_subtitle, 10, False, tint, False),
            )
        for text, size, bold, color, mono in rows:
            if not text:
                continue
            bp = bcell.paragraphs[0] if first else bcell.add_paragraph()
            first = False
            bp.alignment = WD_ALIGN_PARAGRAPH.LEFT if brand else WD_ALIGN_PARAGRAPH.CENTER
            br = bp.add_run(text)
            br.bold = bold
            br.font.size = Pt(size)
            br.font.color.rgb = RGBColor.from_string(color)
            if mono:
                _mono(br, size, color, bold=bold)
                bp.paragraph_format.space_after = Pt(10)
            elif brand and size == 22:
                _run_spacing(br, T.display_tracking_twips)
        document.add_paragraph()

    body_started = False  # anything emitted after the title yet?

    def _flush_table(rows: list[list[str]], has_header: bool) -> None:
        nonlocal body_started
        if not rows:
            return
        body_started = True
        cols = max(len(r) for r in rows)
        table = document.add_table(rows=len(rows), cols=cols)
        if brand:
            _hairline_table(table)
        elif not has_header:
            _thin_borders(table)
        for ri, row in enumerate(rows):
            for ci in range(cols):
                cell = table.rows[ri].cells[ci]
                text = row[ci] if ci < len(row) else ""
                para = cell.paragraphs[0]
                para.paragraph_format.space_after = Pt(0)
                _add_markdown_runs(para, text)
                if brand:
                    if has_header and ri == 0:
                        # Column labels in mono over a red rule — the active
                        # state's "2px red rule" in place of the hairline.
                        for r in para.runs:
                            _mono(r, T.mono_pt, T.ink_300)
                        _borders(cell._tc.get_or_add_tcPr(), "tcBorders",
                                 {"bottom": ("single", 12, T.red)},
                                 "w:shd", "w:noWrap", "w:tcMar", "w:textDirection",
                                 "w:tcFitText", "w:vAlign", "w:hideMark")
                    elif not has_header and ci % 2 == 0:
                        # Label/value grid: label columns are mono labels.
                        for r in para.runs:
                            _mono(r, T.mono_pt, T.ink_300)
                elif has_header and ri == 0:
                    _shade(cell, accent)
                    for r in para.runs:
                        r.bold = True
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                elif has_header and ri % 2 == 0:
                    _shade(cell, "F2F2F2")
                elif not has_header and ci % 2 == 0:
                    # Label/value grid: label COLUMNS (1st, 3rd, ...) carry the
                    # accent fill with bold white text; value columns stay plain.
                    _shade(cell, accent)
                    for r in para.runs:
                        r.bold = True
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        if brand:
            document.add_paragraph().paragraph_format.space_after = Pt(2)

    def _numbered_row(index: int, text: str) -> None:
        """Brand numbered item: zero-padded red mono index, hairline-ruled row."""
        p = document.add_paragraph()
        pf = p.paragraph_format
        pf.left_indent = Inches(0.45)
        pf.first_line_indent = Inches(-0.45)
        pf.space_before = Pt(4)
        pf.space_after = Pt(4)
        pf.tab_stops.add_tab_stop(Inches(0.45))
        _para_border(p, "bottom", T.hairline, 4, space=4)
        idx = p.add_run(f"{index:02d}\t")
        _mono(idx, T.mono_pt, T.red)
        _add_markdown_runs(p, text)

    if title:
        document.add_heading(title, level=0)

    table_rows: list[list[str]] = []
    table_has_header = False
    num_index = 0
    chart_lines: list[str] | None = None  # inside a ```chart fence
    charts_embedded = 0
    chart_problems: list[str] = []

    def _embed_chart(raw_json: str) -> None:
        nonlocal charts_embedded
        import json as _json

        from services import charts as _charts

        try:
            spec = _charts.validate_spec(_json.loads(raw_json))
            png = _charts.render_png(spec)
        except (ValueError, _json.JSONDecodeError) as exc:
            chart_problems.append(str(exc))
            p = document.add_paragraph()
            r = p.add_run(f"[chart not rendered: {exc}]")
            r.italic = True
            return
        pic = document.add_paragraph()
        pic.add_run().add_picture(io.BytesIO(png), width=Inches(6.3))
        pic.paragraph_format.space_before = Pt(6)
        pic.paragraph_format.space_after = Pt(10)
        charts_embedded += 1

    for raw_line in content.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        # ```chart … ``` fences carry a JSON chart spec (services.charts); the
        # chart is rendered to PNG and placed inline where the fence sits.
        if chart_lines is not None:
            if stripped.startswith("```"):
                _embed_chart("\n".join(chart_lines))
                chart_lines = None
            else:
                chart_lines.append(line)
            continue
        if stripped.lower().startswith("```chart"):
            _flush_table(table_rows, table_has_header)
            table_rows = []
            table_has_header = False
            chart_lines = []
            body_started = True
            continue
        # Pipe-table rows are collected and flushed as one Word table. A
        # markdown separator row ('| --- | --- |') after the first row marks it
        # as a HEADER table (colored first row); tables without a separator
        # render as plain label/value grids with light alternating shading.
        if stripped.startswith("|") and stripped.endswith("|") and len(stripped) > 1:
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c or "---") for c in cells):
                if len(table_rows) == 1:
                    table_has_header = True
                continue  # markdown separator row
            table_rows.append(cells)
            continue
        _flush_table(table_rows, table_has_header)
        table_rows = []
        table_has_header = False
        if not stripped:
            continue
        is_numbered = bool(re.match(r"^\d+\.\s+", stripped))
        if not is_numbered:
            num_index = 0
        if stripped.startswith("### "):
            document.add_heading(stripped[4:].strip(), level=3)
        elif stripped.startswith("## "):
            document.add_heading(stripped[3:].strip(), level=2)
        elif stripped.startswith("# "):
            h1 = document.add_heading(stripped[2:].strip(), level=1)
            if brand and title and not body_started:
                # The title's red rule already divides here; no second line.
                _para_border(h1, "top", None, 0)
                h1.paragraph_format.space_before = Pt(6)
        elif stripped.startswith(("- ", "* ")):
            p = document.add_paragraph(style="List Bullet")
            _add_markdown_runs(p, stripped[2:].strip())
        elif is_numbered:
            num_index += 1
            body = re.sub(r"^\d+\.\s+", "", stripped)
            if brand:
                _numbered_row(num_index, body)
            else:
                p = document.add_paragraph(style="List Number")
                _add_markdown_runs(p, body)
        else:
            p = document.add_paragraph()
            _add_markdown_runs(p, stripped)
        body_started = True
    _flush_table(table_rows, table_has_header)
    if chart_lines is not None:  # unterminated fence — render what we have
        _embed_chart("\n".join(chart_lines))

    embedded: list[str] = []
    if brand:
        embedded = ds.embed_fonts(document)

    _GENERATED_FILES_DIR.mkdir(exist_ok=True)
    uid_prefix = uuid.uuid4().hex[:8]
    safe_name = f"{uid_prefix}_{filename}"
    out_path = _GENERATED_FILES_DIR / safe_name
    document.save(str(out_path))

    # Read-back verification: confirm the .docx exists and is a valid, openable
    # document before reporting success — never claim a document that isn't real.
    if not out_path.is_file() or out_path.stat().st_size == 0:
        return "Error: Word document was not created on disk. Treat as failed."
    try:
        docx.Document(str(out_path))  # re-open to prove it's a valid .docx
    except Exception as exc:  # noqa: BLE001 — report a corrupt write honestly
        return f"Error: Word document was written but is not a valid file ({exc}). Treat as failed."
    from services.workroom_context import auto_pin_if_room, log_room_event
    await auto_pin_if_room(ctx.db, ctx.conversation_id, "generated_file", filename, safe_name)
    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry created Word document: {filename}")
    if brand:
        style_note = f" Styled: {_brand.company_short} design system" + (
            f" (fonts embedded: {', '.join(embedded)})." if embedded
            else " (font files missing on this install — Archivo/JetBrains Mono named but NOT embedded)."
        )
    else:
        style_note = " Styled: controlled document (design system not applied)."
    if charts_embedded:
        style_note += f" Charts embedded: {charts_embedded}."
    if chart_problems:
        style_note += (
            f" {len(chart_problems)} chart block(s) could NOT be rendered and appear as a "
            f"bracketed note in the document — fix and regenerate: {'; '.join(chart_problems[:3])}"
        )
    return (
        f"Word document created and verified ({out_path.stat().st_size} bytes): "
        f"/api/files/{safe_name}" + logo_note + style_note
        + await _maybe_drive(ctx, "create_docx", args, out_path, Path(filename).stem, native_word="Google Doc")
    )


async def execute_create_chart(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Render a chart spec to a PNG in Generated Files."""
    from services import charts

    filename = re.sub(r"[^\w.\- ]", "_", str(args.get("filename", "chart.png")).strip()).strip() or "chart.png"
    filename = Path(filename).stem + ".png"
    try:
        spec = charts.validate_spec(args.get("chart"))
    except ValueError as exc:
        return f"Chart not created — {exc}."
    try:
        w = float(args.get("width_in") or 6.5)
        h = float(args.get("height_in") or 3.6)
    except (TypeError, ValueError):
        w, h = 6.5, 3.6
    w, h = min(max(w, 2.0), 14.0), min(max(h, 1.5), 10.0)

    _GENERATED_FILES_DIR.mkdir(exist_ok=True)
    safe_name = f"{uuid.uuid4().hex[:8]}_{filename}"
    out_path = _GENERATED_FILES_DIR / safe_name
    try:
        size = await asyncio.get_event_loop().run_in_executor(
            None, lambda: charts.render_to_file(spec, out_path, width_in=w, height_in=h)
        )
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        return f"Chart render failed: {exc}"
    if not out_path.is_file() or size == 0 or out_path.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
        return "Error: the chart image was not written as a valid PNG. Treat as failed."

    from services.workroom_context import auto_pin_if_room, log_room_event

    await auto_pin_if_room(ctx.db, ctx.conversation_id, "generated_file", filename, safe_name)
    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry created chart: {filename}")
    n = len(spec["series"])
    line = (
        f"Chart created and verified ({spec['type']}, {n} series, {size:,} bytes): /api/files/{safe_name}"
    )
    if args.get("to_drive"):
        ok, msg = await _drive_upload_verified(
            ctx, "create_chart",
            out_path, Path(filename).stem, str(args.get("folder_id") or "").strip() or None, convert=False
        )
        line += f"\n{msg}" if ok else f"\nNot on Drive: {msg} The image is still downloadable above."
    return line


_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def build_xlsx(sheets: list[dict], out_path: Path) -> dict:
    """Write an .xlsx workbook from ``[{title, columns, rows}]``.

    Header row bold and frozen, columns auto-sized, numbers kept numeric, cells
    starting with '=' written as formulas. Returns ``{sheets, rows}`` counts.
    Raises ``ValueError`` on an empty or malformed sheet list.
    """
    import openpyxl
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    if not isinstance(sheets, list) or not sheets:
        raise ValueError("at least one sheet is required")

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    seen: set[str] = set()
    total_rows = 0
    for i, sh in enumerate(sheets):
        if not isinstance(sh, dict):
            raise ValueError(f"sheet {i + 1} must be an object")
        columns = [str(c) for c in (sh.get("columns") or [])]
        rows = sh.get("rows") or []
        if not columns:
            raise ValueError(f"sheet {i + 1} has no columns")
        title = re.sub(r"[\[\]:*?/\\]", " ", str(sh.get("title") or f"Sheet{i + 1}")).strip()[:31] or f"Sheet{i + 1}"
        base, n = title, 2
        while title.lower() in seen:
            title, n = f"{base[:28]} {n}", n + 1
        seen.add(title.lower())

        ws = wb.create_sheet(title)
        ws.append(columns)
        for c in range(1, len(columns) + 1):
            ws.cell(row=1, column=c).font = Font(bold=True)
        ws.freeze_panes = "A2"
        for r in rows:
            if not isinstance(r, list):
                raise ValueError(f"sheet '{title}': every row must be a list of cells")
            ws.append([_xlsx_cell(v) for v in r])
        total_rows += len(rows)

        for c in range(1, len(columns) + 1):
            width = max(
                (len(str(ws.cell(row=rr, column=c).value or "")) for rr in range(1, min(ws.max_row, 500) + 1)),
                default=8,
            )
            ws.column_dimensions[get_column_letter(c)].width = min(max(width + 2, 8), 60)

    wb.save(str(out_path))
    return {"sheets": len(sheets), "rows": total_rows}


def _xlsx_cell(v: Any) -> Any:
    """Keep numbers/bools as typed; turn numeric-looking strings into numbers."""
    if v is None or isinstance(v, (int, float, bool)):
        return v
    s = str(v)
    if s.startswith("="):
        return s  # formula
    t = s.strip().replace(",", "")
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if re.fullmatch(r"-?\d*\.\d+", t):
        return float(t)
    return s


async def execute_create_xlsx(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Build a real .xlsx workbook; optionally hand it to Drive as a Google Sheet."""
    import asyncio

    import openpyxl

    filename = re.sub(r"[^\w.\- ]", "_", str(args.get("filename", "spreadsheet.xlsx")).strip()).strip() or "spreadsheet.xlsx"
    if Path(filename).suffix.lower() not in (".xlsx", ".xls", ".csv"):
        filename = Path(filename).stem + ".xlsx"
    else:
        filename = Path(filename).stem + ".xlsx"  # openpyxl writes only the modern format

    _GENERATED_FILES_DIR.mkdir(exist_ok=True)
    safe_name = f"{uuid.uuid4().hex[:8]}_{filename}"
    out_path = _GENERATED_FILES_DIR / safe_name
    try:
        counts = await asyncio.get_event_loop().run_in_executor(
            None, lambda: build_xlsx(args.get("sheets") or [], out_path)
        )
    except ValueError as exc:
        return f"Spreadsheet not created — {exc}"
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        return f"Spreadsheet build failed: {exc}"

    if not out_path.is_file() or out_path.stat().st_size == 0:
        return "Error: workbook was not created on disk. Treat as failed."
    try:
        openpyxl.load_workbook(str(out_path), read_only=True).close()
    except Exception as exc:  # noqa: BLE001 — report a corrupt write honestly
        return f"Error: workbook was written but is not a valid file ({exc}). Treat as failed."

    from services.workroom_context import auto_pin_if_room, log_room_event

    await auto_pin_if_room(ctx.db, ctx.conversation_id, "generated_file", filename, safe_name)
    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry created spreadsheet: {filename}")
    return (
        f"Spreadsheet created and verified ({counts['sheets']} sheet{'s' if counts['sheets'] != 1 else ''}, "
        f"{counts['rows']} data row{'s' if counts['rows'] != 1 else ''}, {out_path.stat().st_size} bytes): "
        f"/api/files/{safe_name}"
        + await _maybe_drive(ctx, "create_xlsx", args, out_path, Path(filename).stem, native_word="Google Sheet")
    )


async def _maybe_drive(
    ctx: ToolContext, tool: str, args: dict[str, Any], path: Path, drive_name: str, native_word: str
) -> str:
    """Honour a create_* tool's ``to_drive`` argument. Returns text to append
    to the tool result ('' when no upload was asked for)."""
    mode = str(args.get("to_drive") or "").strip().lower()
    if not mode:
        return ""
    convert = mode.startswith("google")
    folder_id = str(args.get("folder_id") or "").strip() or None
    ok, msg = await _drive_upload_verified(ctx, tool, path, drive_name, folder_id, convert)
    if not ok:
        return f"\nNot on Drive: {msg} The file is still downloadable above."
    return f"\n{msg}" if not convert else f"\nOpened as {native_word}: {msg}"


async def _audit_drive_upload(
    ctx: ToolContext, tool: str, path: Path, file_id: str, name: str, folder_id: str | None, convert: bool
) -> str:
    """Record a file the assistant put on Drive. Returns "" or a note for the tool result."""
    return await _audit_agent_action(
        ctx,
        "drive.file_uploaded",
        {
            "tool": tool,
            "drive_file_id": file_id,
            "name": name,
            "folder_id": folder_id or "",
            "converted_to_google": convert,
            "local_file": path.name,
        },
    )


async def _drive_upload_verified(
    ctx: ToolContext, tool: str, path: Path, drive_name: str, folder_id: str | None, convert: bool
) -> tuple[bool, str]:
    """Upload a local file to Drive and read it back before claiming success.

    ``convert`` turns Office/text files into the native Google type. Returns
    ``(ok, message)``; on success the message carries the link and id — never
    reported without the read-back, which is what keeps fabricated Drive links
    out of Gerry's answers. A verified upload is written to the audit log, and
    nothing is uploaded into the company truth folder.
    """
    import asyncio
    import mimetypes

    from services import company_context
    from services.google_service import (
        drive_get_metadata,
        drive_import_attachment,
        drive_upload_file,
        get_credentials,
    )

    if not get_credentials():
        return False, "Google Workspace is not connected."
    if folder_id and await company_context.is_company_truth(ctx.db, folder_id):
        return False, company_context.TRUTH_FOLDER_MESSAGE
    loop = asyncio.get_event_loop()
    try:
        if convert:
            data = path.read_bytes()
            mime = mimetypes.guess_type(path.name)[0]
            result = await loop.run_in_executor(
                None, lambda: drive_import_attachment(data, drive_name, mime, folder_id=folder_id)
            )
        else:
            result = await loop.run_in_executor(
                None, lambda: drive_upload_file(str(path), name=drive_name, folder_id=folder_id)
            )
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        return False, f"Drive upload failed: {exc}."

    file_id = str(result.get("id", "")).strip()
    if not file_id:
        return False, "Drive upload failed: no file id was returned. Treat as failed."
    try:
        meta = await loop.run_in_executor(None, lambda: drive_get_metadata(file_id))
    except Exception as exc:  # noqa: BLE001 — report verification failure honestly
        return False, f"Drive upload could not be verified ({exc}). Treat as unconfirmed."
    if meta is None or meta.get("trashed"):
        return False, (
            "Drive upload could not be verified — the file is not retrievable on Drive "
            "after upload. Treat as failed; do not report it as uploaded."
        )
    url = meta.get("url") or result.get("url") or "(no link returned)"
    unlogged = await _audit_drive_upload(
        ctx, tool, path, file_id, meta.get("name", drive_name), folder_id, convert
    )
    return True, f"'{meta.get('name', drive_name)}' is on Google Drive (id={file_id}). Link: {url}{unlogged}"


async def execute_create_google_form(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Create a Google Form from a question list."""
    import asyncio

    from services.google_service import (
        FORMS_SCOPE,
        forms_build_requests,
        forms_create,
        get_credentials,
        granted_scopes,
    )

    title = str(args.get("title") or "").strip()
    if not title:
        return "Error: title is required."
    questions = args.get("questions") or []
    if not isinstance(questions, list) or not questions:
        return "Error: at least one question is required."
    if not get_credentials():
        return "Google Workspace is not connected — connect it in Settings first."
    if FORMS_SCOPE not in granted_scopes():
        return (
            "Google was connected before Little Gerry could create forms. Ask the user to "
            "reconnect Google Workspace in Settings (Disconnect, then Connect, ticking every "
            "permission); then create the form. Do not pretend the form exists."
        )
    try:
        forms_build_requests(questions)  # validate before any API call
    except ValueError as exc:
        return f"Form not created — {exc}."

    try:
        result = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: forms_create(
                title,
                str(args.get("description") or "").strip(),
                questions,
                bool(args.get("collect_email")),
                str(args.get("folder_id") or "").strip() or None,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        msg = str(exc)
        if "accessNotConfigured" in msg or "Forms API has not been used" in msg or "forms.googleapis.com" in msg:
            return (
                "Form not created — the Google Forms API is not enabled for this company's "
                "Google Cloud project. The administrator enables it once at "
                "https://console.cloud.google.com/apis/library/forms.googleapis.com ."
            )
        return f"Form creation failed: {msg}"

    from services.workroom_context import log_room_event

    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry created Google Form: {result['title']}")
    n = int(result.get("question_count") or 0)
    return (
        f"Google Form created and verified ('{result['title']}', {n} question{'s' if n != 1 else ''}, "
        f"id={result['id']}).\nEdit (for the user): {result['edit_url']}\n"
        f"Share with respondents: {result['responder_url']}"
    )


async def execute_upload_to_drive(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Upload a generated file to the user's Google Drive, optionally converted
    to the native Google type (as_google)."""
    filename = str(args.get("filename", "")).strip()
    if not filename:
        return "Error: filename is required."
    # Guard against path traversal — only allow a bare filename.
    if "/" in filename or "\\" in filename or filename.startswith(".."):
        return "Error: invalid filename."

    path = (_GENERATED_FILES_DIR / filename).resolve()
    if not str(path).startswith(str(_GENERATED_FILES_DIR.resolve())) or not path.is_file():
        return f"Error: file '{filename}' not found in Generated Files. Create it first, then upload."

    # Strip the internal 8-hex id prefix (e.g. 'a1b2c3d4_Name.docx') for a clean Drive name.
    default_name = re.sub(r"^[0-9a-f]{8}_", "", filename)
    drive_name = str(args.get("drive_name") or default_name).strip() or default_name
    folder_id = str(args.get("folder_id") or "").strip() or None
    convert = bool(args.get("as_google"))
    if convert:
        drive_name = Path(drive_name).stem  # a native Google Doc has no extension

    ok, msg = await _drive_upload_verified(ctx, "upload_to_drive", path, drive_name, folder_id, convert)
    if not ok:
        return msg
    return ("Uploaded and verified as a native Google file: " if convert else "Uploaded and verified: ") + msg


_PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


async def execute_list_deck_archetypes(ctx: ToolContext, args: dict[str, Any]) -> str:
    """List the slide layouts create_deck understands and the fields each takes."""
    from services.decks.archetypes import catalog

    return catalog()


async def execute_create_deck(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Build a themed deck, then upload it as native Google Slides when connected."""
    import asyncio

    from services.decks.pptx_builder import DeckBuildError, build_pptx

    slides = args.get("slides")
    if not isinstance(slides, list) or not slides:
        return (
            "Error: slides must be a non-empty list of objects, each with an "
            "'archetype'. Call list_deck_archetypes to see the layouts and fields."
        )

    classification = str(args.get("classification", "")).strip()
    if not classification:
        return (
            "Error: classification is required and must come from the user, not from "
            "you. Ask which applies — open, confidential internal, confidential "
            "proprietary information, or confidential trade secret — then call this "
            "again with their answer."
        )

    filename = str(args.get("filename", "deck.pptx")).strip()
    filename = re.sub(r"[^\w.\- ]", "_", filename).strip() or "deck.pptx"
    if Path(filename).suffix.lower() != ".pptx":
        filename = Path(filename).stem + ".pptx"

    _GENERATED_FILES_DIR.mkdir(exist_ok=True)
    safe_name = f"{uuid.uuid4().hex[:8]}_{filename}"
    out_path = _GENERATED_FILES_DIR / safe_name

    from services.decks.drive_theme import get_deck_theme

    theme, theme_problems = await get_deck_theme(ctx.db)

    try:
        await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: build_pptx(
                {"slides": slides, "classification": classification}, out_path, theme
            ),
        )
    except DeckBuildError as exc:
        return f"Deck not created — {exc}"
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        return f"Deck build failed: {exc}"

    if not out_path.is_file() or out_path.stat().st_size == 0:
        return "Error: the deck file was not written to disk. Treat as failed."

    from services.workroom_context import auto_pin_if_room, log_room_event

    await auto_pin_if_room(ctx.db, ctx.conversation_id, "generated_file", filename, safe_name)
    await log_room_event(ctx.db, ctx.conversation_id, f"Gerry generated deck: {filename}")

    n = len(slides)
    line = (
        f"Deck created and verified ({n} slide{'s' if n != 1 else ''}, "
        f"{out_path.stat().st_size:,} bytes): /api/files/{safe_name}"
    )
    if theme_problems:
        # Worth telling the user: their theme doc has lines that did nothing.
        line += (
            "\nNote — the Deck Theme doc in the templates folder has "
            f"{len(theme_problems)} line(s) that were ignored: "
            + "; ".join(theme_problems[:3])
        )

    from services.google_service import get_credentials

    connected = bool(get_credentials())
    want_upload = args.get("upload")
    if want_upload is None:
        want_upload = connected
    if not want_upload:
        return line
    if not connected:
        return line + "\nNot uploaded to Drive: Google Workspace is not connected."

    from services.google_service import drive_get_metadata, drive_import_attachment

    drive_name = Path(filename).stem
    data = out_path.read_bytes()
    try:
        result = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_import_attachment(data, drive_name, _PPTX_MIME)
        )
    except Exception as exc:  # noqa: BLE001 — the local file still succeeded
        return line + f"\nDrive upload failed: {exc}. The file is still downloadable above."

    file_id = str(result.get("id", "")).strip()
    if not file_id:
        return line + "\nDrive upload failed: no file id returned. Treat as not uploaded."
    try:
        meta = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_get_metadata(file_id)
        )
    except Exception as exc:  # noqa: BLE001 — report verification failure honestly
        return line + f"\nDrive upload could not be verified ({exc}). Treat as unconfirmed."
    if meta is None or meta.get("trashed"):
        return line + (
            "\nDrive upload could not be verified — the deck is not retrievable after "
            "upload. Treat as failed; do not report it as uploaded."
        )

    unlogged = await _audit_drive_upload(
        ctx, "create_deck", out_path, file_id, meta.get("name", drive_name), None, True
    )
    return line + (
        f"\nOpened as Google Slides: {meta.get('url') or result.get('url') or '(no link)'} "
        f"(id={file_id}){unlogged}"
    )


async def execute_read_deck(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Read a Google Slides deck, including the object ids needed to edit it."""
    import asyncio

    from services.google_service import drive_get_metadata, get_credentials, slides_read

    if not get_credentials():
        return _google_not_connected()

    file_id = str(args.get("file_id", "")).strip()
    m = re.search(r"/d/([\w-]{20,})", file_id) or re.search(r"[?&]id=([\w-]{20,})", file_id)
    if m:
        file_id = m.group(1)
    if not file_id:
        return "Error: file_id is required."

    from services.drive_policy import check_drive_target

    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked

    try:
        deck = await asyncio.get_event_loop().run_in_executor(
            None, lambda: slides_read(file_id)
        )
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        msg = str(exc)
        if "403" in msg or "insufficient" in msg.lower():
            return (
                "Cannot read that deck — the Google connection is missing the Slides "
                "permission. Ask the user to reconnect Google Workspace in Settings and "
                "tick every permission box."
            )
        if "404" in msg:
            return "That presentation does not exist, or the account cannot see it."
        return f"Could not read the deck: {exc}"

    lines = [
        f"Deck: {deck['title']} — {deck['slide_count']} slide(s), id {file_id}",
        f"Canvas: {deck['width_in']}in x {deck['height_in']}in.",
        "Everything on each slide is listed with its id in [brackets]: text, pictures, "
        "shapes, tables, lines and groups (a group's members are indented under it).",
        "Element ids go in cell_range for set_shape, move_element and delete_element; "
        "SLIDE ids go there for add_text_box, add_image, copy_image and delete_slide.",
        "Positions are left,top width x height in inches — use them to find empty "
        "space before adding a box.",
    ]
    if deck.get("pictures"):
        lines.append(
            f"This deck has {deck['pictures']} picture(s). You cannot see them from here: "
            "call look_at_slide to be told what a slide or one picture shows."
        )
    lines.append("")
    try:
        meta = await asyncio.get_event_loop().run_in_executor(
            None, lambda: drive_get_metadata(file_id)
        )
    except Exception:  # noqa: BLE001 — freshness is a hint, not the payload
        meta = None
    stale = (
        _freshness_note(meta.get("modified", ""), meta.get("modified_by", ""))
        if meta
        else ""
    )
    if stale:
        lines.insert(0, stale)
    warning = await _cross_room_note(ctx, file_id)
    if warning:
        lines.insert(0, warning.strip())
    for slide in deck["slides"]:
        lines.append(f"Slide {slide['index']} (slide id {slide['object_id']}):")
        if not slide["elements"]:
            lines.append("  (empty)")
        for item in slide["elements"]:
            lines.extend(_deck_element_lines(item))
        lines.append("")
    return "\n".join(lines).rstrip()


def _deck_element_lines(item: dict, depth: int = 1) -> list[str]:
    """One element of a slide as read_deck shows it, a group's members under it."""
    from services.decks.deck_elements import label

    where = ""
    if "left" in item:
        where = f" @ {item['left']:g},{item['top']:g} {item['width']:g}x{item['height']:g}"
    notes = [n for n, on in (("cropped", item.get("cropped")), ("rotated", item.get("rotated"))) if on]
    if item.get("alt"):
        notes.append(f'described as "{item["alt"][:120]}"')
    body = item.get("text", "").replace("\n", " / ")
    if len(body) > 600:
        body = body[:600] + "…"
    line = "  " * depth + f"[{item['object_id']}] {label(item)}{where}"
    if notes:
        line += " (" + ", ".join(notes) + ")"
    if body:
        line += f": {body}"
    out = [line]
    for child in item.get("children") or []:
        out.extend(_deck_element_lines(child, depth + 1))
    return out


_LOOK_MAX_BYTES = 3_500_000
_LOOK_MAX_PIXELS = 1600


def _fit_for_vision(raw: bytes, mime_type: str) -> tuple[bytes, str]:
    """A picture small enough for the vision model: at most 1600 pixels a side.

    A CAD render pasted into a deck is often thousands of pixels across and
    tens of megabytes; the model refuses anything over five, and looks at
    nothing finer than this anyway.
    """
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(raw))
    if (
        mime_type in ("image/png", "image/jpeg", "image/gif", "image/webp")
        and len(raw) <= _LOOK_MAX_BYTES
        and max(image.size) <= _LOOK_MAX_PIXELS
    ):
        return raw, mime_type
    image.thumbnail((_LOOK_MAX_PIXELS, _LOOK_MAX_PIXELS))
    out = io.BytesIO()
    if image.mode in ("RGBA", "LA", "P"):
        image.convert("RGBA").save(out, format="PNG", optimize=True)
        return out.getvalue(), "image/png"
    image.convert("RGB").save(out, format="JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


async def execute_look_at_slide(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Say what a slide, or one picture on it, shows: the vision model looks at it."""
    import asyncio

    from services import google_service as gs
    from services.decks import deck_elements as de
    from services.document_extraction import extract_document as run_extraction
    from services.document_extraction import find_stored_transcription
    from services.live_document import extract_drive_file_id

    if not gs.get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted Slides URL) is required."

    from services.drive_policy import check_drive_target

    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked

    loop = asyncio.get_event_loop()
    try:
        deck = await loop.run_in_executor(
            None, lambda: gs.slides_get(file_id, "title,pageSize,slides(objectId,pageElements)")
        )
    except Exception as exc:  # noqa: BLE001 — surface a readable message to the model
        return (
            f"Could not open that deck: {exc}. It has to be a Google Slides deck; a "
            "PowerPoint file is converted first with convert_drive_file."
        )
    pages = deck.get("slides") or []
    if not pages:
        return "That deck has no slides."

    element_id = str(args.get("element_id", "") or "").strip()
    wanted = str(args.get("slide", "") or "").strip()
    page = None
    element = None
    if element_id:
        hit = de.find(deck, element_id)
        if hit is None:
            return f'Error: nothing with the id "{element_id}" in this deck. read_deck lists every id.'
        page, element = hit[0], hit[1]
        if "image" not in element:
            return (
                f"{element_id} is a {de.kind_of(element)}, not a picture. Leave element_id "
                "out to look at the whole slide."
            )
    elif wanted:
        page = next((p for p in pages if p.get("objectId") == wanted), None)
        if page is None and wanted.isdigit() and 1 <= int(wanted) <= len(pages):
            page = pages[int(wanted) - 1]
        if page is None:
            return (
                f'Error: no slide "{wanted}". Give its number (1 to {len(pages)}) or its '
                "slide id from read_deck."
            )
    else:
        return f"Error: say which slide to look at: its number (1 to {len(pages)}) or its slide id."
    number = pages.index(page) + 1

    try:
        if element is not None:
            raw, mime = await loop.run_in_executor(
                None, lambda: gs.fetch_bytes(element["image"].get("contentUrl", ""))
            )
        else:
            raw = await loop.run_in_executor(
                None, lambda: gs.slides_thumbnail(file_id, page["objectId"])
            )
            mime = "image/png"
        raw, mime = await loop.run_in_executor(None, lambda: _fit_for_vision(raw, mime))
    except Exception as exc:  # noqa: BLE001 — surface honestly
        return f"Could not get the picture of that slide from Google: {exc}"

    question = str(args.get("question", "") or "").strip() or None
    name = f"slide-{number}" + (f"-{element_id}" if element_id else "") + (".png" if mime == "image/png" else ".jpg")
    stored = None
    if question is None:
        try:
            stored = await find_stored_transcription(ctx.db, raw, ctx.user_id)
        except Exception:  # noqa: BLE001 — reuse is an optimisation, never a blocker
            logger.exception("look_at_slide: stored-description lookup failed")
    if stored is not None:
        seen, answer, model, note = stored.raw_text, None, stored.model, stored.error
    else:
        result = await run_extraction(
            ctx.db, raw=raw, file_name=name, mime_type=mime, instruction=question,
            user_id=ctx.user_id, source_kind="drive",
            source_ref=f"{file_id}#{element_id or page['objectId']}",
        )
        if result.status == "error":
            return f"Could not look at it: {result.error}"
        seen, model, note = result.raw_text, result.model, result.error
        answer = (result.structured or {}).get("answer") if question else None

    canvas = deck.get("pageSize") or {}
    width = ((canvas.get("width") or {}).get("magnitude") or 0) / de.EMU_PER_INCH
    height = ((canvas.get("height") or {}).get("magnitude") or 0) / de.EMU_PER_INCH
    what = f"picture {element_id} on slide {number}" if element_id else f"slide {number}"
    lines = [f'Looked at {what} of "{deck.get("title", "")}" (model {model}).']
    if element is None:
        shown = []
        for el, tf in de.pictures(page):
            box = de.box_of(el, tf)
            if box:
                shown.append(
                    f"  [{el['objectId']}] {de.where_on_slide(box, width, height)} — "
                    f"{box['left']:g},{box['top']:g} {box['width']:g}x{box['height']:g}in"
                )
        if shown:
            lines.append(
                "Pictures on this slide, to match what is described below to an id "
                "(look at one alone with element_id when it is not clear which is which):"
            )
            lines.extend(shown)
        else:
            lines.append("There is no separate picture on this slide: what is described below is drawn from shapes and text.")
    if answer:
        lines.append(f"\nAnswer: {answer}")
    lines.append("\nWhat it shows:\n" + (seen or "(nothing could be read)")[:12_000])
    if note:
        lines.append(f"\nNote: {note}")
    return "\n".join(lines)


async def execute_copy_drive_file(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Make a copy of a Drive file to work on, leaving the original untouched."""
    from services import drive_edit
    from services.google_service import get_credentials
    from services.live_document import extract_drive_file_id

    if not get_credentials():
        return _google_not_connected()
    file_id = extract_drive_file_id(str(args.get("file_id", "")))
    if not file_id:
        return "Error: file_id (or a pasted document URL) is required."

    from services.drive_policy import check_drive_target

    blocked = await check_drive_target(
        ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
    )
    if blocked:
        return blocked
    try:
        return await drive_edit.copy_file(
            ctx.db, ctx.user_id, file_id, str(args.get("name", "") or "")
        )
    except drive_edit.DriveEditError as exc:
        return str(exc)



# ── Dispatcher ────────────────────────────────────────────────────────────────

_EXTRACT_PAGE_CHARS = 30_000


def _extraction_page(
    raw_text: str, offset: int, extraction_id: Any, prefix: list[str]
) -> str:
    """Format one page of a transcription with instructions for reading the rest."""
    total = len(raw_text)
    if offset >= total:
        return (
            f"Offset {offset:,} is past the end of this transcription "
            f"({total:,} characters total). The document has been fully read."
        )
    page = raw_text[offset : offset + _EXTRACT_PAGE_CHARS]
    end = offset + len(page)
    if end < total:
        note = (
            f"\n\n[PAGE ENDS at character {end:,} of {total:,} — the document "
            f"CONTINUES. Call extract_document again with extraction_id="
            f"'{extraction_id}' and offset={end} to read the next page. That "
            "re-reads the stored transcription and costs nothing. Do not summarize "
            "or draw conclusions until you have read to the end.]"
        )
    else:
        note = f"\n\n[END OF DOCUMENT — characters {offset:,}–{end:,} of {total:,}.]"
    return "\n\n".join(
        prefix + [f"TRANSCRIBED TEXT, characters {offset:,}–{end:,} of {total:,}:\n{page}{note}"]
    )


async def execute_extract_document(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Vision extraction — read a scanned PDF/image via the document_extraction task."""
    from services.document_extraction import extract_document as run_extraction

    try:
        offset = max(0, int(args.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0

    # Continuation: page through a transcription that has already been made,
    # instead of paying for the whole vision run again.
    prior_id = str(args.get("extraction_id", "")).strip()
    if prior_id:
        from sqlalchemy import select as _select
        from models.db.document_extraction import DocumentExtraction

        try:
            row = (
                await ctx.db.execute(
                    _select(DocumentExtraction).where(DocumentExtraction.id == uuid.UUID(prior_id))
                )
            ).scalar_one_or_none()
        except (ValueError, AttributeError):
            row = None
        if row is None:
            return f"Error: no stored extraction with id '{prior_id}'."
        if row.status != "ok" or not row.raw_text:
            return f"That extraction has no stored text (status {row.status})."
        head = [f"Stored transcription — {row.file_name} ({row.pages or 1} page(s))."]
        if row.error:
            head.append(f"Note: {row.error}")
        return _extraction_page(row.raw_text, offset, row.id, head)

    schema = args.get("schema") if isinstance(args.get("schema"), dict) else None
    instruction = str(args.get("instruction", "")).strip() or None

    schema_name = str(args.get("schema_name", "")).strip()
    if schema is None and schema_name:
        from services.extraction_schemas import find_schema, list_schemas

        entry = await find_schema(ctx.db, schema_name)
        if entry is None:
            available = ", ".join(s["name"] for s in await list_schemas(ctx.db))
            return (
                f"Error: no saved extraction schema named '{schema_name}'. "
                f"Available: {available}."
            )
        schema = entry["schema"]

    gen_name = str(args.get("generated_filename", "")).strip()
    att_name = str(args.get("attachment_name", "")).strip()
    drive_arg = str(args.get("drive_file_id", "")).strip()

    raw: bytes | None = None
    file_name = ""
    mime_type: str | None = None
    source_kind = "upload"
    source_ref = ""

    if gen_name:
        base = _GENERATED_FILES_DIR.resolve()
        path = (base / gen_name).resolve()
        if not (str(path).startswith(str(base)) and path.is_file()):
            candidates = (
                [p.name for p in _GENERATED_FILES_DIR.glob(f"*{gen_name}")]
                if _GENERATED_FILES_DIR.is_dir() else []
            )
            if len(candidates) != 1:
                return f"Error: generated file not found: {gen_name}"
            path = _GENERATED_FILES_DIR / candidates[0]
        raw = path.read_bytes()
        file_name = path.name
        source_kind, source_ref = "generated_file", path.name

    elif att_name:
        from sqlalchemy import select as _select
        from models.db.conversation import ConversationAttachment
        from services import chat_attachments as ca

        att = (
            await ctx.db.execute(
                _select(ConversationAttachment)
                .where(
                    ConversationAttachment.conversation_id == ctx.conversation_id,
                    ConversationAttachment.file_name.ilike(f"%{att_name}%"),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if att is None or not att.stored_path:
            return f"Error: no attachment matching '{att_name}' on this conversation."
        raw = ca.decrypt_attachment(att.stored_path)
        file_name = att.file_name
        mime_type = att.mime_type
        source_kind, source_ref = "chat_attachment", str(att.id)

    elif drive_arg:
        from services.google_service import drive_download_bytes, get_credentials
        from services.live_document import extract_drive_file_id

        if not get_credentials():
            return _google_not_connected()
        file_id = extract_drive_file_id(drive_arg)
        if not file_id:
            return "Error: drive_file_id (or a pasted URL) could not be parsed."
        from services.drive_policy import check_drive_target
        blocked = await check_drive_target(
            ctx.db, file_id, bool(args.get("confirm_restricted")), user_id=ctx.user_id
        )
        if blocked:
            return blocked
        loop = asyncio.get_event_loop()
        try:
            dl = await loop.run_in_executor(None, lambda: drive_download_bytes(file_id))
        except Exception as exc:  # noqa: BLE001 — surface honestly
            return f"Could not download that Drive file: {exc}"
        raw = dl["content"]
        file_name = dl["name"]
        mime_type = dl["mime_type"]
        source_kind, source_ref = "drive", file_id

    else:
        return (
            "Error: provide exactly one source — drive_file_id, generated_filename, "
            "or attachment_name."
        )

    # These exact bytes may already have been transcribed (a stopped turn, an
    # earlier question about the same file). Reading vision again costs minutes
    # and money for the same text.
    from services.document_extraction import find_stored_transcription

    stored = None
    try:
        stored = await find_stored_transcription(ctx.db, raw, ctx.user_id)
    except Exception:  # noqa: BLE001 — reuse is an optimisation, never a blocker
        logger.exception("extract_document: stored-transcription lookup failed")
    if stored is not None and schema is None and instruction is None:
        head = [
            f"Extraction complete — {stored.file_name} ({stored.pages or 1} page(s), "
            f"model {stored.model}; transcription stored "
            f"{stored.created_at.strftime('%Y-%m-%d %H:%M UTC')}, reused — no new read)."
        ]
        if stored.error:
            head.append(f"Note: {stored.error}")
        return _extraction_page(stored.raw_text, offset, stored.id, head)

    result = await run_extraction(
        ctx.db,
        raw=raw,
        file_name=file_name,
        mime_type=mime_type,
        schema=schema,
        instruction=instruction,
        user_id=ctx.user_id,
        source_kind=source_kind,
        source_ref=source_ref,
        reuse_text=stored.raw_text if stored is not None else None,
    )
    if result.status == "error":
        return f"Extraction failed: {result.error}"

    parts = [
        f"Extraction complete — {result.file_name}"
        f" ({result.pages or 1} page(s), model {result.model}"
        + ("; transcription reused from an earlier read)." if stored is not None else ").")
    ]
    if result.structured is not None:
        parts.append("STRUCTURED DATA:\n" + json.dumps(result.structured, indent=2)[:20_000])
    if result.error:
        parts.append(f"Note: {result.error}")
    return _extraction_page(result.raw_text, offset, result.id, parts)


async def execute_compile_company_timeline(ctx: ToolContext, args: dict[str, Any]) -> str:
    """Dated evidence digest for a period — the research backbone of any
    time-bounded report. Local records only; honest about gaps."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import select as _select

    from models.db.document import Document
    from models.db.email_draft import EmailDraft
    from models.db.meeting import MeetingNote
    from models.db.task import Task
    from models.db.workroom import Workroom, WorkroomJournalEntry

    def _parse(key: str):
        raw = str(args.get(key, "")).strip()
        try:
            return datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None

    start = _parse("start_date")
    end = _parse("end_date")
    if start is None or end is None:
        return "Error: start_date and end_date are required as YYYY-MM-DD."
    if end < start:
        return "Error: end_date is before start_date."
    end_excl = end + timedelta(days=1)

    events: list[tuple[datetime, str]] = []

    meetings = (await ctx.db.execute(
        _select(MeetingNote).where(
            MeetingNote.created_at >= start, MeetingNote.created_at < end_excl
        ).order_by(MeetingNote.created_at).limit(200)
    )).scalars().all()
    for m in meetings:
        when = m.meeting_date or m.created_at
        snippet = (m.summary or "").strip().replace("\n", " ")[:220]
        events.append((when, f"[meeting] {m.title}" + (f" — {snippet}" if snippet else "")))

    started = (await ctx.db.execute(
        _select(Task).where(Task.created_at >= start, Task.created_at < end_excl)
        .order_by(Task.created_at).limit(300)
    )).scalars().all()
    for t in started:
        events.append((t.created_at, f"[task started] {t.title}"))
    finished = (await ctx.db.execute(
        _select(Task).where(Task.completed_at >= start, Task.completed_at < end_excl)
        .order_by(Task.completed_at).limit(300)
    )).scalars().all()
    for t in finished:
        events.append((t.completed_at, f"[task completed] {t.title}"))

    journals = (await ctx.db.execute(
        _select(WorkroomJournalEntry, Workroom.title)
        .join(Workroom, Workroom.id == WorkroomJournalEntry.workroom_id)
        .where(WorkroomJournalEntry.created_at >= start, WorkroomJournalEntry.created_at < end_excl)
        .order_by(WorkroomJournalEntry.created_at).limit(400)
    )).all()
    for j, room_title in journals:
        events.append((j.created_at, f"[{room_title}] {j.entry.strip()[:220]}"))

    docs = (await ctx.db.execute(
        _select(Document).where(
            Document.created_at >= start, Document.created_at < end_excl
        ).order_by(Document.created_at).limit(200)
    )).scalars().all()
    for d in docs:
        events.append((d.created_at, f"[KB document added] {d.title}"))

    drafts = (await ctx.db.execute(
        _select(EmailDraft).where(
            EmailDraft.created_at >= start, EmailDraft.created_at < end_excl
        ).order_by(EmailDraft.created_at).limit(200)
    )).scalars().all()
    for dr in drafts:
        events.append((dr.created_at, f"[email draft — {dr.status}] {dr.subject}"))

    if not events:
        return (
            f"No local records found between {start.date()} and {end.date()}. "
            "The period may predate app usage — search the Knowledge Base and Gmail "
            "(search_knowledge_base / search_gmail) for this period, and ASK THE USER "
            "what sources cover it before drafting anything."
        )

    events.sort(key=lambda e: e[0])
    by_month: dict[str, list[str]] = {}
    for when, line in events:
        by_month.setdefault(when.strftime("%B %Y"), []).append(f"  {when.date()}: {line}")

    # Month coverage gaps — honest signal that evidence is thin.
    thin = [month for month, lines in by_month.items() if len(lines) < 3]
    cursor = start.replace(day=1)
    while cursor < end_excl:
        label = cursor.strftime("%B %Y")
        if label not in by_month:
            thin.append(label + " (no records at all)")
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    out = [f"COMPANY TIMELINE {start.date()} → {end.date()} ({len(events)} dated records):"]
    for month, lines in by_month.items():
        out.append(f"\n{month}:")
        out.extend(lines)
    if thin:
        out.append("\nEVIDENCE GAPS (thin or missing months): " + "; ".join(thin))
    out.append(
        "\nRESEARCH PROTOCOL: this digest is LOCAL records only. Cross-check against "
        "Company Context and search_knowledge_base (meeting notes often carry the "
        "real story); use search_gmail for external communications in the period. "
        "Identify starting events, finishing events, improvements, patterns, and "
        "personnel changes and their impact. If anything is unclear, contradictory, "
        "or missing, ASK THE USER before producing the report — never fill gaps "
        "with plausible guesses."
    )
    return "\n".join(out)[:24000]


TOOL_EXECUTORS = {
    "search_knowledge_base": execute_search_knowledge_base,
    "read_knowledge_base_document": execute_read_knowledge_base_document,
    "request_kb_deletion": execute_request_kb_deletion,
    "create_task": execute_create_task,
    "create_email_draft": execute_create_email_draft,
    "request_approval": execute_request_approval,
    "propose_odoo_write": execute_propose_odoo_write,
    # ALIAS (v3.3.0): superseded by get_approvals — kept dispatchable for old
    # conversation histories; no longer advertised. Remove next minor release.
    "get_pending_approvals": execute_get_pending_approvals,
    "get_tasks": execute_get_tasks,
    "get_regulatory_status": execute_get_regulatory_status,
    "search_web": execute_search_web,
    "fetch_page": execute_fetch_page,
    "generate_file": execute_generate_file,
    "create_docx": execute_create_docx,
    "create_xlsx": execute_create_xlsx,
    "create_chart": execute_create_chart,
    "create_google_form": execute_create_google_form,
    "create_deck": execute_create_deck,
    "list_deck_archetypes": execute_list_deck_archetypes,
    "read_deck": execute_read_deck,
    "look_at_slide": execute_look_at_slide,
    "upload_to_drive": execute_upload_to_drive,
    # Google Workspace (read-only)
    "search_gmail": execute_search_gmail,
    "read_gmail_message": execute_read_gmail_message,
    "read_gmail_attachment": execute_read_gmail_attachment,
    "list_gmail_drafts": execute_list_gmail_drafts,
    "read_gmail_draft": execute_read_gmail_draft,
    "compile_company_timeline": execute_compile_company_timeline,
    "search_drive": execute_search_drive,
    "search_drive_content": execute_search_drive_content,
    "list_drive_folder": execute_list_drive_folder,
    "list_shared_drives": execute_list_shared_drives,
    "read_drive_file": execute_read_drive_file,
    "read_drive_annotations": execute_read_drive_annotations,
    "extract_document": execute_extract_document,
    "list_recent_drive_files": execute_list_recent_drive_files,
    "follow_drive_document": execute_follow_drive_document,
    "unfollow_drive_document": execute_unfollow_drive_document,
    "request_drive_edit_permission": execute_request_drive_edit_permission,
    "edit_drive_file": execute_edit_drive_file,
    "convert_drive_file": execute_convert_drive_file,
    "copy_drive_file": execute_copy_drive_file,
    "list_drive_edit_permissions": execute_list_drive_edit_permissions,
    "add_to_knowledge_base": execute_add_to_knowledge_base,
    "check_drive_backup_status": execute_check_drive_backup_status,
    "get_file_template": execute_get_file_template,
    "create_workroom": execute_create_workroom,
    "add_to_workroom": execute_add_to_workroom,
    "remove_from_workroom": execute_remove_from_workroom,
    "update_workroom": execute_update_workroom,
    "list_workroom_items": execute_list_workroom_items,
    "log_workroom_progress": execute_log_workroom_progress,
    "list_budgets": execute_list_budgets,
    "read_budget": execute_read_budget,
    "create_budget": execute_create_budget,
    "add_budget_entry": execute_add_budget_entry,
    "update_budget_entry": execute_update_budget_entry,
    "remove_budget_entry": execute_remove_budget_entry,
    "set_budget_allotment": execute_set_budget_allotment,
    "read_budget_estimate": execute_read_budget_estimate,
    "add_estimate_line": execute_add_estimate_line,
    "update_estimate_line": execute_update_estimate_line,
    "remove_estimate_line": execute_remove_estimate_line,
    "set_estimate_rates": execute_set_estimate_rates,
    "commit_budget_estimate": execute_commit_budget_estimate,
    "get_budget_snapshot": execute_get_budget_snapshot,
    "file_invoice_from_email": execute_file_invoice_from_email,
    "compare_budget_to_odoo": execute_compare_budget_to_odoo,
    "read_odoo": execute_read_odoo,
    "get_calendar_events": execute_get_calendar_events,
    "list_meetings": execute_list_meetings,
    "search_meetings": execute_search_meetings,
    "read_meeting": execute_read_meeting,
    "search_contacts": execute_search_contacts,
    "add_contacts": execute_add_contacts,
    "read_google_sheet": execute_read_google_sheet,
    "list_google_tasks": execute_list_google_tasks,
}

# House Manager custodian tools (registered here so dispatch_tool can run them;
# only agents whose TOOLS whitelist includes them can actually call them).
from services.agent.custodian_tools import CUSTODIAN_EXECUTORS  # noqa: E402

TOOL_EXECUTORS.update(CUSTODIAN_EXECUTORS)
TOOL_EXECUTORS.update(_project_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_notes_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_brain_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_pipeline_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_finance_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_skills_tools.TOOL_EXECUTORS)
TOOL_EXECUTORS.update(_truth_tools.TOOL_EXECUTORS)


# When a model passes its single string argument as plain text instead of a
# JSON object, the v2 normalizer delivers it as {"input": "<text>"}. Map that
# onto each tool's primary parameter so e.g. search_knowledge_base("vendor contract")
# works instead of failing with "Error: query must not be empty."
_PRIMARY_ARG = {
    "search_knowledge_base": "query",
    "read_knowledge_base_document": "query",
    "request_kb_deletion": "query",
    "search_web": "query",
    "search_gmail": "query",
    "search_drive": "query",
    "search_drive_content": "query",
    "search_meetings": "query",
    "read_meeting": "query",
    "list_meetings": "limit",
    "search_contacts": "query",
    "add_contacts": "contacts",
    "fetch_page": "url",
    "read_gmail_message": "message_id",
    "read_gmail_attachment": "message_id",
    "read_gmail_draft": "draft_id",
    "list_gmail_drafts": "max_results",
    "compile_company_timeline": "start_date",
    "read_drive_file": "file_id",
    "read_drive_annotations": "file_id",
    "extract_document": "drive_file_id",
    "list_recent_drive_files": "max_results",
    "follow_drive_document": "file_id",
    "request_drive_edit_permission": "file_id",
    "edit_drive_file": "file_id",
    "convert_drive_file": "file_id",
    "copy_drive_file": "file_id",
    "read_deck": "file_id",
    "look_at_slide": "file_id",
    "add_to_knowledge_base": "drive_file_id",
    "get_file_template": "file_type",
    "create_workroom": "title",
    "add_to_workroom": "label",
    "remove_from_workroom": "label",
    "update_workroom": "goal",
    "read_odoo": "dataset",
    "get_approvals": "status",
    "list_workroom_items": "workroom_title",
    "log_workroom_progress": "entry",
    "read_budget": "title",
    "create_budget": "title",
    "add_budget_entry": "description",
    "update_budget_entry": "description",
    "remove_budget_entry": "description",
    "set_budget_allotment": "amount",
    "read_budget_estimate": "title",
    "add_estimate_line": "description",
    "update_estimate_line": "description",
    "remove_estimate_line": "description",
    "set_estimate_rates": "budget_title",
    "commit_budget_estimate": "budget_title",
    "get_budget_snapshot": "title",
    "file_invoice_from_email": "message_id",
    "compare_budget_to_odoo": "budget_title",
    "list_drive_folder": "folder_id",
    "read_google_sheet": "spreadsheet_id",
    "update_task": "task_id",
    "manage_scheduled_task": "action",
    "list_scheduled_tasks": "task",
}

_PRIMARY_ARG.update(_project_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_notes_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_brain_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_pipeline_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_finance_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_skills_tools.PRIMARY_ARGS)
_PRIMARY_ARG.update(_truth_tools.PRIMARY_ARGS)


# ── Brand + feature pass over the tool schemas ────────────────────────────────────
# The descriptions above are written in PMI's words. For PMI every substitution
# below is the identity and every feature is on, so nothing changes; a
# white-label brand gets its own names and loses the tools it does not ship.

_IS_PMI = _brand.company_name == "Precisian Medical Instruments"
_BRAND_WORDS: tuple[tuple[str, str], ...] = (
    ("Precisian Medical design system", "Precisian Medical design system" if _IS_PMI else f"{_brand.company_name} design system"),
    ("Precisian Medical Instruments", _brand.company_name),
    ("VACTOR", _brand.product_name_short),
    ("PMI", _brand.company_short),
    ("Little Gerry", _brand.product_name),
)
# Sentences that only make sense while the restricted-sources policy exists.
_RESTRICTION_SENTENCE = re.compile(
    r"\s*[^.]*\b(QMS[- ]folder|QMS folder|confirm_restricted|standing policy|restricted-sources|withheld)\b[^.]*\.",
    re.IGNORECASE,
)
_FEATURE_TOOLS = {
    "regulatory": {"get_regulatory_status"},
    "erp": {"read_odoo", "propose_odoo_write", "compare_budget_to_odoo"},
    "company_brain": set(_brain_tools.TOOL_EXECUTORS),
    # Needs both: the brain, and conversations being kept in it.
    "brain_conversations": set(_brain_tools.CONVERSATION_TOOLS),
    "pipeline": set(_pipeline_tools.TOOL_EXECUTORS),
    "finance": set(_finance_tools.TOOL_EXECUTORS),
    # Learned skills, and suggesting changes to company truth: one switch.
    "skills": set(_skills_tools.TOOL_EXECUTORS) | set(_truth_tools.TOOL_EXECUTORS),
}
# A brand whose ERP is not Odoo advertises the generic names; the Odoo names
# stay dispatchable for old conversation histories. PMI keeps the Odoo names.
_ERP_IS_ODOO = str((_brand.raw.get("erp") or {}).get("default") or "none") == "odoo"
ERP_TOOL_NAMES: dict[str, str] = {} if _ERP_IS_ODOO else {
    "read_odoo": "read_erp",
    "propose_odoo_write": "propose_erp_write",
    "compare_budget_to_odoo": "compare_budget_to_erp",
}
_ERP_WORDS: tuple[tuple[str, str], ...] = () if _ERP_IS_ODOO else (
    ("propose_odoo_write", "propose_erp_write"),
    ("compare_budget_to_odoo", "compare_budget_to_erp"),
    ("read_odoo", "read_erp"),
    ("the connected Odoo ERP", "the connected ERP"),
    ("Odoo ERP", "ERP"),
    ("Odoo CRM", "ERP CRM"),
    ("in Odoo", "in the ERP"),
    ("from Odoo", "from the ERP"),
    ("to Odoo", "to the ERP"),
    ("Odoo", "ERP"),
)


def erp_tool_name(name: str) -> str:
    """The advertised name of a tool for this brand (identity for PMI)."""
    return ERP_TOOL_NAMES.get(name, name)


def brand_tool_text(text: str) -> str:
    """PMI wording → this brand's wording; restriction sentences dropped when off."""
    for old, new in _BRAND_WORDS:
        if old != new:
            text = text.replace(old, new)
    for old, new in _ERP_WORDS:
        text = text.replace(old, new)
    if not _brand.feature("drive_restrictions"):
        text = _RESTRICTION_SENTENCE.sub("", text)
    return text


def _apply_brand(defs: list[dict]) -> list[dict]:
    disabled = {t for feat, names in _FEATURE_TOOLS.items() if not _brand.feature(feat) for t in names}
    out: list[dict] = []
    for d in defs:
        fn = d.get("function", {})
        if fn.get("name") in disabled:
            continue
        if fn.get("name") in ERP_TOOL_NAMES:
            fn["name"] = ERP_TOOL_NAMES[fn["name"]]
        if isinstance(fn.get("description"), str):
            fn["description"] = brand_tool_text(fn["description"])
        props = (fn.get("parameters") or {}).get("properties") or {}
        if not _brand.feature("drive_restrictions"):
            props.pop("confirm_restricted", None)
        for p in props.values():
            if isinstance(p, dict) and isinstance(p.get("description"), str):
                p["description"] = brand_tool_text(p["description"])
        out.append(d)
    return out


TOOL_DEFINITIONS[:] = _apply_brand(TOOL_DEFINITIONS)
for _feat, _names in _FEATURE_TOOLS.items():
    if not _brand.feature(_feat):
        for _n in _names:
            TOOL_EXECUTORS.pop(_n, None)
            _PRIMARY_ARG.pop(_n, None)
for _old, _new in ERP_TOOL_NAMES.items():
    if _old in TOOL_EXECUTORS:
        TOOL_EXECUTORS[_new] = TOOL_EXECUTORS[_old]
    if _old in _PRIMARY_ARG:
        _PRIMARY_ARG[_new] = _PRIMARY_ARG[_old]


def _db_error_hint(exc: BaseException) -> str:
    """A one-line, model-actionable reason for a database write failure."""
    text = str(getattr(exc, "orig", exc) or exc)
    if "StringDataRightTruncation" in text or "value too long" in text:
        return "one of the values was too long for the field it goes in."
    if "UniqueViolation" in text or "duplicate key" in text:
        return "a record with those details already exists."
    if "ForeignKeyViolation" in text or "violates foreign key" in text:
        return "it referenced something that does not exist."
    if "NotNullViolation" in text or "null value in column" in text:
        return "a required field was missing."
    return "the database rejected the write."


def _outside_loaded_skill(ctx: ToolContext, name: str) -> str | None:
    """Refusal for a tool the skill being followed was not approved to use, or None.

    A skill's scope is worked out from the tools it lists. Holding the turn to
    that list is what stops a skill's wording from reaching further than the
    scope it was approved at.
    """
    loaded = getattr(ctx, "active_skill", None)
    if not loaded:
        return None
    from services import skill_scope

    # A regulatory skill suggests; it never writes a document, listed or not.
    if loaded.get("regulatory") and name in skill_scope.DOCUMENT_TOOLS:
        return (
            f'Refused: you are following the regulatory skill "{loaded.get("slug")}". On FDA, '
            "federal or ISO work a skill may suggest references or solutions, but may not "
            f"create, edit or change a document, so {name} was not run. Give the user your "
            "suggestion in your answer and let them decide what to change. If they then ask "
            "you directly to draft or change a document, that is your ordinary document work: "
            "do it in that later turn under your usual rules, without opening this skill again."
        )
    if name in (loaded.get("tools") or ()):
        return None
    if skill_scope.tool_class(name) != skill_scope.CONSEQUENTIAL:
        return None
    return (
        f'Refused: you are following the skill "{loaded.get("slug")}", which is not approved '
        f"to use {name}. Nothing was done. Finish the skill's steps, then tell the user this "
        "step is outside the skill and they can ask for it on its own. If the skill ought to "
        "include it, propose that with save_skill; it will wait for approval."
    )


def _learning_nudge(ctx: ToolContext, name: str) -> str:
    """A one-off reminder to write a long job down, when no skill was involved."""
    try:
        ctx.tool_calls = int(getattr(ctx, "tool_calls", 0) or 0) + 1
    except AttributeError:
        return ""
    if (
        ctx.tool_calls != _skills_tools.NUDGE_AFTER_TOOL_CALLS
        or getattr(ctx, "skill_touched", False)
        or getattr(ctx, "unattended", False)
        or "save_skill" not in TOOL_EXECUTORS
    ):
        return ""
    return _skills_tools.LEARNING_NUDGE


async def dispatch_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> str:
    """Execute a tool by name and return a string result for the model."""
    executor = TOOL_EXECUTORS.get(name)
    if executor is None:
        return f"Unknown tool: {name}"
    refusal = _outside_loaded_skill(ctx, name)
    if refusal:
        return refusal
    if getattr(ctx, "truth_audit", False) and name in _truth_tools.WEB_TOOLS:
        return _truth_tools.WEB_REFUSAL
    primary = _PRIMARY_ARG.get(name)
    if primary and primary not in args and isinstance(args.get("input"), str):
        args = {**args, primary: args["input"]}
    try:
        result = await executor(ctx, args)
    except Exception as exc:
        logger.exception("Tool %s raised", name)
        # A failed flush poisons the session: every later statement, including
        # the executor's end-of-turn commit, raises PendingRollbackError and the
        # whole answer is lost over one bad row. Roll back so the turn survives.
        if isinstance(exc, SQLAlchemyError):
            try:
                await ctx.db.rollback()
            except Exception:  # noqa: BLE001 — nothing useful left to do
                logger.exception("Rollback after %s failed", name)
            return (
                f"Tool '{name}' failed to save: {_db_error_hint(exc)} Nothing was "
                "written. Tell the user plainly; do not retry the same values."
            )
        return f"Tool '{name}' failed: {exc}"
    if isinstance(result, str) and result.startswith("Error:"):
        # WARNING so it reaches app.log (the file handler drops INFO)
        logger.warning("Tool %s returned error (args keys=%s): %s", name, sorted(args), result[:200])
    if isinstance(result, str):
        result += _learning_nudge(ctx, name)
    return result


# ── Artifact links — "take me to it" chips for things created in chat ────────
#
# When a tool creates something that lives on another page (an email draft,
# an approval, a task, a budget entry…), the chat offers a one-click chip to
# jump straight there instead of making the user hunt it down. Success is
# detected from each executor's known result phrasing; anything ambiguous
# simply produces no chip.

_ARTIFACT_SPECS: dict[str, tuple[str, str, str]] = {
    # tool: (success marker in result, in-app route, chip label)
    "create_email_draft": ("Email draft saved", "/emails", "Open the email draft"),
    "create_task": ("Task created", "/tasks", "View the task"),
    "request_approval": ("Approval request submitted", "/approvals", "Review the approval"),
    "edit_drive_file": ("waiting for the user's review", "/approvals", "Review the change"),
    "submit_truth_audit": ("Audit list sent", "/approvals", "Review the audit list"),
    "propose_odoo_write": ("queued for approval", "/approvals", "Review the approval"),
    "propose_erp_write": ("queued for approval", "/approvals", "Review the approval"),
    "create_workroom": ("created", "/workrooms", "Open the workroom"),
    "add_to_workroom": ("Pinned to workroom", "/workrooms", "Open the workroom"),
    "log_workroom_progress": ("Logged to", "/workrooms", "Open the workroom"),
    "create_budget": ("created", "/budgets", "Open Manage Budgets"),
    "add_budget_entry": ("Added to", "/budgets", "Open the budget"),
    "update_budget_entry": ("Updated in", "/budgets", "Open the budget"),
    "remove_budget_entry": ("Deleted from", "/budgets", "Open the budget"),
    "set_budget_allotment": ("Allotment of", "/budgets", "Open the budget"),
    "add_estimate_line": ("Added to the estimate", "/budgets", "Open the budget"),
    "update_estimate_line": ("Updated estimate line", "/budgets", "Open the budget"),
    "remove_estimate_line": ("Deleted estimate line", "/budgets", "Open the budget"),
    "set_estimate_rates": ("Estimate for", "/budgets", "Open the budget"),
    "commit_budget_estimate": ("Committed the estimate", "/budgets", "Open the budget"),
    "add_to_knowledge_base": ("Knowledge Base", "/documents", "Open the Knowledge Base"),
    "add_contacts": ("contact", "/contacts", "Open Contacts"),
    "manage_scheduled_task": ("Scheduled task", "/scheduled-tasks", "View scheduled tasks"),
}

_URL_RE = re.compile(r"https://[^\s)\"'\]]+")


def artifact_links_for(tool_name: str, result: Any) -> list[dict]:
    """Navigation chips for what a successful tool call created, or []."""
    if not isinstance(result, str) or result.startswith(("Error", "Unknown tool", "Tool '")):
        return []
    chips: list[dict] = []
    spec = _ARTIFACT_SPECS.get(tool_name)
    if spec and spec[0].lower() in result.lower():
        chips.append({"type": "artifact_link", "tool": tool_name, "route": spec[1], "label": spec[2]})
    if tool_name == "upload_to_drive" and "Uploaded and verified" in result:
        m = _URL_RE.search(result)
        if m:
            chips.append({"type": "artifact_link", "tool": tool_name, "url": m.group(0), "label": "Open in Drive"})
    if tool_name in ("create_docx", "create_xlsx") and "is on Google Drive" in result:
        m = _URL_RE.search(result.split("is on Google Drive", 1)[1])
        if m:
            label = "Open in Google Docs" if "Opened as Google Doc" in result else (
                "Open in Google Sheets" if "Opened as Google Sheet" in result else "Open in Drive"
            )
            chips.append({"type": "artifact_link", "tool": tool_name, "url": m.group(0), "label": label})
    if tool_name == "create_google_form" and result.startswith("Google Form created"):
        edit = re.search(r"Edit \(for the user\): (https://\S+)", result)
        share = re.search(r"Share with respondents: (https://\S+)", result)
        if edit:
            chips.append({"type": "artifact_link", "tool": tool_name, "url": edit.group(1), "label": "Open the form"})
        if share:
            chips.append({"type": "artifact_link", "tool": tool_name, "url": share.group(1), "label": "Respondent link"})
    if tool_name == "file_invoice_from_email" and result.startswith('Filed "'):
        m = _URL_RE.search(result)
        if m:
            chips.append({"type": "artifact_link", "tool": tool_name, "url": m.group(0), "label": "Open the filed invoice"})
        if "suggested logging" in result:
            chips.append({"type": "artifact_link", "tool": tool_name, "route": "/assistant", "label": "Review the budget suggestion"})
    return chips
