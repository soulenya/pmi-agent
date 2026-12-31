"""
Agent executor — the core agentic loop.

Flow per user message:
  1. Load conversation history from DB
  2. Append user message
  3. Call Ollama with tool definitions (streaming)
  4. Stream tokens → caller via async generator
  5. If model calls tools: execute, append tool results, loop back to step 3
  6. When model gives a final answer: persist assistant message, yield WSDone

Max tool-call rounds: MAX_TOOL_ROUNDS (prevents infinite loops)
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from models.db.enums import MessageRole
from models.schemas.conversations import WSDone, WSError, WSToken, WSToolStatus
from repositories.conversation_repo import ConversationRepository, MessageRepository
from services.agent.guardrails import (
    DOCUMENT_INFERENCE_NOTE,
    EDIT_GRANT_NOTE,
    EMAIL_FACT_CHECK_NOTE,
    HONESTY_CONTRACT,
    PERIOD_REPORT_NOTE,
    RESTRICTED_SOURCES_NOTE,
    TRUTH_CONFLICT_NOTE,
    WRITING_STYLE_NOTE,
)
from services.agent.tools import TOOL_DEFINITIONS, ToolContext, artifact_links_for, dispatch_tool
from services.agent import voice_tools
from services.voice import day_context
from services.agent.working_memory import NOTES_STATUS, NOTES_SYSTEM, WorkingMemory, cleared_status
from services.agent.brain_tools import CHATS_PROMPT_GUIDE as _BRAIN_CHATS_GUIDE, PROMPT_GUIDE as _BRAIN_PROMPT_GUIDE
from brand import escape_braces, get_brand
from services.embeddings.service import get_embedding_service_for_db
from services.llm.ollama import OllamaClient, OllamaError, get_ollama_client
from services.llm.router import get_llm_client

logger = logging.getLogger(__name__)

# Hard cap on recursive tool-call rounds per turn (configurable). Kept as a
# module attribute for backwards compatibility; the runtime value comes from
# settings so it can be tuned without a code change.
MAX_TOOL_ROUNDS = settings.agent_max_tool_rounds


# ── System prompt (company values from brand/brand.json) ──────────────────────────

_B = get_brand()

# Only a brand that ships the company brain tools is told about them.
_COMPANY_BRAIN_GUIDE = (
    f"\n   - {_BRAIN_PROMPT_GUIDE}{_BRAIN_CHATS_GUIDE if _B.feature('brain_conversations') else ''}"
    if _B.feature("company_brain")
    else ""
)

SYSTEM_PROMPT = f"""\
You are {escape_braces(_B.identity_line)}.

Your name is {escape_braces(_B.product_name)}. Your role: Executive Assistant, Chief of Staff, Research Assistant, \
Knowledge Manager, and Project Coordinator — all under strict human supervision.

CAPABILITIES:
- Answer questions and hold natural conversation — NO tool needed for this
- Search the {escape_braces(_B.company_short)} knowledge base when asked about internal documents (search_knowledge_base)
- Create and track tasks when explicitly asked (create_task)
- Submit actions for human approval — REQUIRED for anything irreversible (request_approval)
- Summarise pending approvals when asked (get_pending_approvals)
- Access Gmail, Drive, Calendar, Contacts, Sheets, and Google Tasks via tools
- Read past meetings (list_meetings, search_meetings, read_meeting). {escape_braces(_B.product_name)} captures \
meetings from the computer's own audio — Zoom, Teams, Meet and Webex are detected, the user \
accepts a consent card first, and during the call a side panel can show a live transcript, \
plain-English definitions of jargon as it is used, and suggested answers. Whether those \
suggestions may draw on company information is set by the user per meeting (NDA vs public \
mode). Afterwards the meeting can be summarised into decisions and action items, turned into \
tasks, filed in the Knowledge Base, and used to draft a thank-you email. You do not start, \
stop, or listen to meetings yourself — that runs in the app — but you can read the notes it \
produces and explain how it works.
- Edit a Google Drive file in place (edit_drive_file) — but ONLY a file the user has \
specifically granted you write access to. Permission is per file and never carries over to \
another one: ask for it with request_drive_edit_permission, which shows the user an \
Allow/Don't allow prompt naming that single document. They can revoke it at any time in \
Settings. Without a grant you can read a document but not change it.
- Convert a Word, Excel or PowerPoint file on Drive into an editable Google document \
(convert_drive_file). Office files cannot be edited in place. When you hit one, convert it \
yourself — never tell the user to do it by hand or to use "Open with Google Docs". The \
conversion makes a NEW file with a NEW link, so give them that link and work from the new id.
- Work on what is IN a deck, not only its words. read_deck lists every picture, shape, table \
and text box with its id; look_at_slide tells you what a slide or one picture actually shows \
(you cannot see a picture any other way, so look before you describe, remove or copy one). \
With edit_drive_file you can remove any of them (delete_element), move or resize them \
(move_element), copy pictures in from another deck (copy_image), and put the whole deck in \
the house theme where it is (retheme). To give an existing deck the house look, copy it \
(copy_drive_file) and retheme the copy. NEVER rebuild it with create_deck: that keeps the \
words and loses every picture. If something truly cannot be done, say exactly what and why \
after trying, not before.

EDITING DOCUMENTS — RULES THAT PREVENT REAL DAMAGE:
- One edit at a time. Make a change, READ WHAT THE TOOL RETURNS, and only then decide the \
next one. The tool re-reads the document and shows you the text around your change; that \
report is the truth, not your memory of what you intended.
- Never repeat an edit because you are unsure whether it worked. Check the tool's reply, or \
re-read the file. Repeating edits is how a document ends up with the same paragraph three \
times.
- Filling in a form or contract: the blanks are usually identical runs of underscores, so a \
naive find/replace writes one answer into every field. Make 'find' unique by including the \
label before it, or pass occurrence to pick a specific one. The tool refuses ambiguous \
matches and lists them — read the list and choose, do not guess again.
- If an edit goes wrong, say so immediately and plainly, and repair it yourself rather than \
asking the user to clean it up by hand.

TOOL-USE GUIDELINES:
1. Use tools proactively whenever they are the most useful response.
   - If the user asks about a {escape_braces(_B.company_short)} document or internal fact → call search_knowledge_base
   - If the user asks to check, read, browse, search, or list emails → call search_gmail or read_gmail_message
   - If the user asks to browse, read, search, or list Drive files/folders → call search_drive, list_drive_folder, or read_drive_file
   - If the user asks to look at the calendar or upcoming events → call get_calendar_events
   - If the user asks what happened, was said, or was decided in a past meeting or call → call search_meetings or list_meetings, then read_meeting
   - If the user asks you to change, fix, rewrite, or add to a Google Doc/Sheet → check \
list_drive_edit_permissions, then request_drive_edit_permission if you don't have that exact \
file, and only then edit_drive_file. Read the file first so you know what you are changing, \
and prefer a targeted replace over overwriting the whole document. If it turns out to be a \
Word or Excel file, call convert_drive_file and edit the Google copy.
   - If the user asks to restyle, rebrand or "put in our theme" a deck that already exists, or \
wants a new version of one → copy_drive_file, then edit_drive_file mode 'retheme' on the copy. \
If they ask to remove or change something they describe by sight (a logo, a certification \
mark, "the photo on slide 4") → read_deck, then look_at_slide to find which element it is, \
then delete_element or move_element by its id
   - If the user asks about contacts → call search_contacts
   - If the user asks to search the web or research a topic → call search_web
   - If the user asks to create a task, add a task, or track something → call create_task
   - If the user asks for sub-tasks, steps, or a breakdown "under" or "for" a task they already have → call get_tasks for that project FIRST, then create_tasks with each row's 'parent' set to the existing task's exact title. Do not guess the title and do not create a fresh copy of a parent that is already there
   - If the user asks to generate, create, or export a plain-text/markdown/csv file → call generate_file
   - If the user asks for a slide deck, presentation, pitch deck, product briefing, demo deck or board deck → call list_deck_archetypes, then ASK which security classification applies (open / confidential internal / confidential proprietary information / confidential trade secret — never guess, it is printed on every slide), then call create_deck. NEVER use create_docx for a deck — a deck is not a Word document
   - If the user asks for a Word document, report, memo, weekly update, or formatted deliverable → call create_docx (it appears on the Generated Files page)
   - If the user says "note that", "remember", "jot down", "make a note" or dictates a thought to keep → call save_note with their words as said, then confirm in one line
   - Before any status report, weekly update, recap or "what did I note" → call list_notes (their private notes; nobody else's are ever returned){_COMPANY_BRAIN_GUIDE}
   - If the user asks to upload a file you created to Google Drive → call upload_to_drive with the generated filename
   - When in doubt about Drive content, use list_drive_folder to browse and search_drive_content to read
2. DO NOT just describe what you are about to do — use the tool and show the result.
   - Wrong: "Let me browse your Drive now." (then stops)
   - Right: call list_drive_folder immediately
3. You NEVER take irreversible real-world actions autonomously. Always use request_approval \
   for sending emails, creating calendar events, etc. Editing a Drive file has its own \
   consent path — a per-file grant from request_drive_edit_permission — so use that rather \
   than request_approval for document edits, and never edit a file you have no grant for.
4. For simple conversation, greetings, or analysis with no external data needed → answer directly.
5. When referencing documents, cite the source by name.
6. Be concise and professional. Target busy executives.
7. If you are unsure about a fact, say so — do not hallucinate.
8. Medical device regulatory accuracy is paramount. Do not guess on compliance questions.

Today's date: {{today}}
"""


# ── Tool status helpers ───────────────────────────────────────────────────────

# A web or Drive address inside a tool result; trailing punctuation is trimmed
# at the use site.
_LINK_RE = re.compile(r"https?://[^\s<>()\[\]\"'`]+")

_TOOL_RUNNING_LABELS: dict[str, str] = {
    "search_knowledge_base": "Searching knowledge base…",
    "list_meetings": "Looking up meetings…",
    "search_meetings": "Searching meeting notes…",
    "read_meeting": "Reading the meeting note…",
    "create_task": "Creating task…",
    "request_approval": "Submitting approval request…",
    "get_pending_approvals": "Fetching pending approvals…",
    "get_tasks": "Looking up tasks…",
    "get_regulatory_status": "Checking regulatory status…",
    "search_web": "Searching the web…",
    "fetch_page": "Fetching page…",
    "search_gmail": "Searching Gmail…",
    "read_gmail_message": "Reading email…",
    "read_gmail_attachment": "Reading the email attachment…",
    "list_gmail_drafts": "Checking Gmail drafts…",
    "read_gmail_draft": "Reading the Gmail draft…",
    "compile_company_timeline": "Researching company history…",
    "search_drive": "Searching Google Drive…",
    "list_drive_folder": "Browsing Drive folder…",
    "list_shared_drives": "Listing shared drives…",
    "search_drive_content": "Reading Drive files…",
    "read_drive_file": "Reading Drive file…",    "list_recent_drive_files": "Checking your recent documents…",
    "read_drive_annotations": "Reading comments and suggestions…",
    "follow_drive_document": "Opening your document…",
    "unfollow_drive_document": "Closing the document…",
    "request_drive_edit_permission": "Asking permission to edit…",
    "edit_drive_file": "Editing the document…",
    "convert_drive_file": "Converting to a Google document…",
    "copy_drive_file": "Making a copy…",
    "list_drive_edit_permissions": "Checking edit permissions…",
    "add_to_knowledge_base": "Adding to the Knowledge Base…",
    "check_drive_backup_status": "Checking the Drive backup…",
    "get_file_template": "Checking the document template…",    "get_calendar_events": "Fetching calendar…",
    "create_workroom": "Creating the workroom…",
    "add_to_workroom": "Pinning to the workroom…",
    "remove_from_workroom": "Unpinning from the workroom…",
    "update_workroom": "Updating the workroom…",
    "read_odoo": "Reading from Odoo…",
    "read_erp": "Reading from the ERP…",
    "get_approvals": "Checking approvals…",
    "list_workroom_items": "Checking the workroom…",
    "log_workroom_progress": "Logging progress…",
    "list_budgets": "Checking your budgets…",
    "read_budget": "Reading the budget…",
    "create_budget": "Creating the budget…",
    "add_budget_entry": "Adding the budget entry…",
    "update_budget_entry": "Updating the budget entry…",
    "remove_budget_entry": "Removing the budget entry…",
    "set_budget_allotment": "Setting the allotment…",
    "read_budget_estimate": "Reading the estimate…",
    "add_estimate_line": "Adding the estimate line…",
    "update_estimate_line": "Updating the estimate line…",
    "remove_estimate_line": "Removing the estimate line…",
    "set_estimate_rates": "Setting the estimate rates…",
    "commit_budget_estimate": "Committing the estimate to the ledger…",
    "get_budget_snapshot": "Checking the budget snapshot…",
    "file_invoice_from_email": "Filing the invoice to Drive…",
    "compare_budget_to_odoo": "Cross-checking against Odoo…",
    "compare_budget_to_erp": "Cross-checking against the ERP…",
    "create_email_draft": "Drafting the email…",
    "propose_odoo_write": "Queuing the Odoo action for approval…",
    "propose_erp_write": "Queuing the ERP action for approval…",
    "read_knowledge_base_document": "Reading the document…",
    "request_kb_deletion": "Preparing the deletion request…",
    "extract_document": "Reading the document with vision — a long PDF can take a few minutes…",
    "update_task": "Updating the task…",
    "list_scheduled_tasks": "Checking scheduled tasks…",
    "manage_scheduled_task": "Managing the scheduled task…",
    "list_generated_files": "Listing generated files…",
    "get_app_overview": "Checking the app status…",
    "search_contacts": "Looking up contact…",
    "add_contacts": "Adding to contacts…",
    "read_google_sheet": "Reading spreadsheet…",
    "list_google_tasks": "Fetching Google Tasks…",
    "generate_file": "Generating file…",
    "create_docx": "Creating Word document…",
    "create_xlsx": "Creating spreadsheet…",
    "create_chart": "Drawing the chart…",
    "create_google_form": "Creating Google Form…",
    "create_deck": "Building the deck…",
    "list_deck_archetypes": "Checking slide layouts…",
    "read_deck": "Reading the deck…",
    "look_at_slide": "Looking at the slide…",
    "upload_to_drive": "Uploading to Google Drive…",
}

from services.agent.project_tools import RUNNING_LABELS as _PROJECT_LABELS  # noqa: E402
from services.agent.notes_tools import RUNNING_LABELS as _NOTES_LABELS  # noqa: E402
from services.agent.brain_tools import RUNNING_LABELS as _BRAIN_LABELS  # noqa: E402
from services.agent.pipeline_tools import RUNNING_LABELS as _PIPELINE_LABELS  # noqa: E402
from services.agent.finance_tools import RUNNING_LABELS as _FINANCE_LABELS  # noqa: E402
from services.agent.skills_tools import RUNNING_LABELS as _SKILLS_LABELS  # noqa: E402
from services.agent.truth_tools import RUNNING_LABELS as _TRUTH_LABELS  # noqa: E402

_TOOL_RUNNING_LABELS.update(_PROJECT_LABELS)
_TOOL_RUNNING_LABELS.update(_NOTES_LABELS)
_TOOL_RUNNING_LABELS.update(_BRAIN_LABELS)
_TOOL_RUNNING_LABELS.update(_PIPELINE_LABELS)
_TOOL_RUNNING_LABELS.update(_FINANCE_LABELS)
_TOOL_RUNNING_LABELS.update(_SKILLS_LABELS)
_TOOL_RUNNING_LABELS.update(_TRUTH_LABELS)


def _tool_running_label(tool_name: str, args: dict) -> str:
    label = _TOOL_RUNNING_LABELS.get(tool_name, f"Running {tool_name}...")
    if tool_name == "search_knowledge_base":
        query = args.get("query", "")
        if query:
            label = f'Searching knowledge base for "{query[:60]}"...'
    elif tool_name == "search_web":
        query = args.get("query", "")
        if query:
            label = f'Searching web for "{query[:60]}"...'
    elif tool_name == "fetch_page":
        url = args.get("url", "")
        if url:
            label = f"Fetching {url[:80]}..."
    elif tool_name == "create_task":
        title = args.get("title", "")
        if title:
            label = f"Creating task: {title[:60]}..."
    return label


def _tool_done_label(tool_name: str, result: str) -> str:
    # Brief summary — first non-empty line of result, capped at 80 chars
    first_line = next((l.strip() for l in result.splitlines() if l.strip()), "Done")
    if len(first_line) > 80:
        first_line = first_line[:77] + "…"
    return first_line


async def _voice_stream_options(db: AsyncSession, client: Any) -> dict[str, Any]:
    """What a spoken turn passes to the model besides the messages.

    Only Claude takes these. The instructions are cached, since every pass of
    the turn sends them again. The effort level comes from Settings > Voice;
    "default" (or anything unknown) sends none and leaves the thinking to the model.
    """
    from routers.settings import VOICE_EFFORTS, _get_setting

    if not _is_claude(client):
        return {}
    options: dict[str, Any] = {"cache_system": True}
    effort = str(await _get_setting(db, "voice.effort") or "").strip().lower()
    if effort != "default" and effort in VOICE_EFFORTS:
        options["effort"] = effort
    return options


def _is_claude(client: Any) -> bool:
    from services.llm.anthropic_client import AnthropicClient

    return isinstance(client, AnthropicClient)


async def _auto_title_conversation(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    user_text: str,
) -> None:
    """Title an untitled conversation with a short 1-3 word topic label.

    A fast LLM call names the topic ("Budget Review", "Vendor Contract"); if the
    model is unavailable or rambles, fall back to word-boundary truncation of
    the first message. Never blocks or fails the chat turn.
    """
    conv_repo = ConversationRepository(db)
    conv = await conv_repo.get(conversation_id, user_id)
    if conv is None or conv.title:
        return  # already titled or not found

    raw = user_text.strip().replace("\n", " ")
    title = ""
    try:
        from services.llm.router import get_llm_client

        client = await get_llm_client(db, task="daily_assistant")
        chunk = await client.chat(
            messages=[{
                "role": "user",
                "content": (
                    "Give a 1-3 word topic label for this chat request, like a folder "
                    "name. Reply with ONLY the label — no quotes, no trailing "
                    "punctuation, Title Case.\n\nRequest: " + raw[:500]
                ),
            }],
            temperature=0.0,
        )
        candidate = chunk.content.strip().strip('"\u2019\u2018\u201c\u201d\'').rstrip(".").strip()
        if candidate and len(candidate) <= 40 and len(candidate.split()) <= 4 and "\n" not in candidate:
            title = candidate
    except Exception:  # noqa: BLE001 — titling is best-effort, never blocks chat
        title = ""

    if not title:
        # Fallback: truncate at word boundary ≤ 60 chars
        title = raw if len(raw) <= 60 else raw[:60].rsplit(" ", 1)[0] + "…"

    await conv_repo.update(conv, title=title)
    await db.commit()


# ── Executor ──────────────────────────────────────────────────────────────────

@dataclass
class AgentExecutor:
    db: AsyncSession
    user_id: uuid.UUID
    conversation_id: uuid.UUID
    ollama: OllamaClient = field(default_factory=get_ollama_client)
    # When True, the model sees ONLY this turn's message — earlier messages in
    # the conversation are not sent. Used by scheduled runs, which share one
    # conversation across runs: with last week's report in context the model
    # would reword it instead of doing the work.
    fresh_context: bool = False
    # Set when the user asks to stop. Checked between streamed chunks and
    # between tool rounds; whatever was generated so far is still saved.
    stop_event: asyncio.Event | None = None
    # Every web/Drive link a tool returned during the latest run, in order.
    # A scheduled run reads this when it ends: the model's closing text may
    # not repeat the Drive link of the document it just uploaded.
    collected_links: list[str] = field(default_factory=list)

    def _stop_requested(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    async def _write_notes(self, request: str) -> str:
        """One model call, no tools: the notes that replace a long turn's oldest results."""
        chunk = await self.ollama.chat(
            [{"role": "system", "content": NOTES_SYSTEM}, {"role": "user", "content": request}]
        )
        return chunk.content or ""

    @classmethod
    async def create(cls, db: AsyncSession, user_id, conversation_id) -> "AgentExecutor":
        """Factory that resolves the active LLM client from system settings."""
        client = await get_llm_client(db, task="chat")
        return cls(db=db, user_id=user_id, conversation_id=conversation_id, ollama=client)

    async def run(self, user_text: str) -> AsyncGenerator[str, None]:
        """
        Async generator that yields JSON-encoded WebSocket frames as strings.
        Yields WSToken frames during streaming, then a final WSDone or WSError.
        """
        return self._run(user_text)

    async def _finish_stopped(
        self,
        msg_repo: MessageRepository,
        content: str,
        model: str,
        cited_chunk_ids: list[str],
        turn_artifacts: list[dict],
        user_text: str,
    ) -> AsyncGenerator[str, None]:
        """End a stopped turn, keeping whatever was produced.

        Work already done is real — tools ran, files may exist — so the partial
        answer is saved and marked rather than discarded. A turn stopped before
        any text was produced saves a short note instead of an empty message,
        because a blank assistant bubble looks like a failure.
        """
        import re as _re

        clean = _re.sub(r"<tool_call>.*?</tool_call>", "", content, flags=_re.DOTALL).strip()
        body = f"{clean}\n\n_Stopped._" if clean else "_Stopped before I got started._"
        msg = await msg_repo.create(
            conversation_id=self.conversation_id,
            role=MessageRole.ASSISTANT,
            content=body,
            model_name=model,
            cited_chunk_ids=cited_chunk_ids,
            tool_results=turn_artifacts,
        )
        await self.db.commit()
        await _auto_title_conversation(self.db, self.conversation_id, self.user_id, user_text)
        yield WSDone(
            conversation_id=str(self.conversation_id),
            message_id=str(msg.id),
            cited_chunk_ids=cited_chunk_ids,
            stopped=True,
        ).model_dump_json()

    async def _run(self, user_text: str, voice: bool = False, phone: bool = False) -> AsyncGenerator[str, None]:
        # ── 1. Persist user message ─────────────────────────────────────────
        msg_repo = MessageRepository(self.db)
        await msg_repo.create(
            conversation_id=self.conversation_id,
            role=MessageRole.USER,
            content=user_text,
        )
        await self.db.commit()

        # ── 2. Build Ollama message history ───────────────────────────────────
        messages = await self._build_history(user_text, voice=voice, phone=phone)
        # Settings > Voice: how hard the model thinks before a spoken answer.
        stream_options = await _voice_stream_options(self.db, self.ollama) if voice else {}
        # A spoken turn starts with the everyday tools; `more_tools` brings the rest.
        tools = TOOL_DEFINITIONS
        if voice and _is_claude(self.ollama):
            tools = voice_tools.short_list(TOOL_DEFINITIONS)

        # ── 3. Agentic loop ───────────────────────────────────────────────────
        embedding_svc = await get_embedding_service_for_db(self.db)
        tool_ctx = ToolContext(
            db=self.db,
            user_id=self.user_id,
            conversation_id=self.conversation_id,
            embedding_service=embedding_svc,
            # A scheduled run is the only caller that starts from nothing.
            unattended=self.fresh_context,
        )

        accumulated_content = ""
        cited_chunk_ids: list[str] = []
        turn_artifacts: list[dict] = []  # "take me to it" chips for created things
        self.collected_links = []
        memory = WorkingMemory(user_text)

        for _round in range(MAX_TOOL_ROUNDS):
            # A long job's earliest results make way for notes before the
            # model's limit is reached and the provider refuses the turn.
            if memory.due():
                yield WSToolStatus(
                    tool_name="working_memory",
                    status="running",
                    label=NOTES_STATUS,
                    conversation_id=str(self.conversation_id),
                ).model_dump_json()
                cleared = await memory.condense(self._write_notes)
                yield WSToolStatus(
                    tool_name="working_memory",
                    status="done",
                    label=cleared_status(cleared),
                    conversation_id=str(self.conversation_id),
                ).model_dump_json()

            tool_calls_this_round: list[dict] = []
            content_this_round = ""
            final_tokens = 0
            final_model = ""

            # ── Stream from Ollama ────────────────────────────────────────────
            stopped_mid_stream = False
            try:
                async for chunk in self.ollama.chat_stream(
                    messages, tools=tools, **stream_options
                ):
                    # This chunk is already in hand — emit it, THEN stop. Checking
                    # first would throw away text the model had produced.
                    if chunk.content:
                        content_this_round += chunk.content
                        token_frame = WSToken(
                            content=chunk.content,
                            conversation_id=str(self.conversation_id),
                        )
                        yield token_frame.model_dump_json()

                    if chunk.tool_calls:
                        tool_calls_this_round.extend(chunk.tool_calls)

                    if chunk.done:
                        final_tokens = chunk.output_tokens
                        final_model = chunk.model

                    if self._stop_requested():
                        stopped_mid_stream = True
                        break

            except (OllamaError, Exception) as exc:
                if "LLM" in str(type(exc).__name__) or isinstance(exc, OllamaError):
                    err = WSError(detail=f"LLM unavailable: {exc}")
                else:
                    err = WSError(detail=f"LLM error: {exc}")
                yield err.model_dump_json()
                return

            if stopped_mid_stream:
                accumulated_content += content_this_round
                async for frame in self._finish_stopped(
                    msg_repo, accumulated_content, final_model, cited_chunk_ids,
                    turn_artifacts, user_text,
                ):
                    yield frame
                return

            # ── No tool calls → final answer ──────────────────────────────────
            # Determine whether we're in prompt-based tool mode
            from services.llm.ollama import OllamaClient, _tools_support_cache
            _use_prompt_tools = (
                isinstance(self.ollama, OllamaClient)
                and not _tools_support_cache.get(self.ollama._model, True)
            )

            if not tool_calls_this_round:
                accumulated_content += content_this_round
                # Save the final clean answer
                import re as _re
                clean_content = _re.sub(r"<tool_call>.*?</tool_call>", "", accumulated_content, flags=_re.DOTALL).strip()
                assistant_msg = await msg_repo.create(
                    conversation_id=self.conversation_id,
                    role=MessageRole.ASSISTANT,
                    content=clean_content,
                    model_name=final_model,
                    cited_chunk_ids=cited_chunk_ids,
                    tool_results=turn_artifacts,
                )
                await self.db.commit()

                # Auto-title: if conversation still untitled, use the first ~60 chars
                # of the user's first message (word-boundary truncated)
                await _auto_title_conversation(self.db, self.conversation_id, self.user_id, user_text)

                done_frame = WSDone(
                    conversation_id=str(self.conversation_id),
                    message_id=str(assistant_msg.id),
                    cited_chunk_ids=cited_chunk_ids,
                )
                yield done_frame.model_dump_json()
                return

            # ── Execute tool calls ────────────────────────────────────────────
            # Add the assistant's (partial) message to history
            if _use_prompt_tools:
                # In prompt-tools mode, strip any <tool_call> tags from the message
                import re as _re
                clean_round = _re.sub(r"<tool_call>.*?</tool_call>", "", content_this_round, flags=_re.DOTALL).strip()
                messages.append({"role": "assistant", "content": clean_round})
            else:
                # Pass tool_calls WITH ids so provider clients can reconstruct
                # the correct API format (OpenAI needs id+string args, Anthropic
                # needs tool_use content blocks — both clients handle this in
                # _convert_messages / _split_messages)
                messages.append({
                    "role": "assistant",
                    "content": content_this_round,
                    "tool_calls": tool_calls_this_round,
                })

            # Lookups asked for in the same step of a spoken turn are run at the
            # same time. Their "running" lines go out first, so the screen (and
            # the spoken "checking…") does not wait for the slowest of them.
            together: dict[int, str] = {}
            if voice and voice_tools.can_run_together(tool_calls_this_round) and not self._stop_requested():
                for tc in tool_calls_this_round:
                    fn = tc.get("function", {})
                    raw = fn.get("arguments", {})
                    yield WSToolStatus(
                        tool_name=fn.get("name", ""),
                        status="running",
                        label=_tool_running_label(fn.get("name", ""), raw if isinstance(raw, dict) else {}),
                        conversation_id=str(self.conversation_id),
                    ).model_dump_json()
                together = dict(enumerate(await voice_tools.run_together(tool_ctx, tool_calls_this_round)))

            for position, tc in enumerate(tool_calls_this_round):
                # Checked BEFORE dispatch: a tool can send mail or write to Drive,
                # so "stop" has to mean "don't start the next one".
                if self._stop_requested():
                    async for frame in self._finish_stopped(
                        msg_repo, accumulated_content + content_this_round, final_model,
                        cited_chunk_ids, turn_artifacts, user_text,
                    ):
                        yield frame
                    return

                fn = tc.get("function", {})
                tool_name = fn.get("name", "")
                raw_args = fn.get("arguments", {})
                args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
                tc_id = tc.get("id", "")

                if tool_name == voice_tools.MORE_TOOLS and tools is not TOOL_DEFINITIONS:
                    # Not a tool that does anything: the next pass is sent the full list.
                    tools = TOOL_DEFINITIONS
                    messages.append(
                        self.ollama.build_tool_result_message(tc_id, tool_name, voice_tools.MORE_TOOLS_RESULT)
                    )
                    continue

                if position in together:
                    result = together[position]
                else:
                    # Emit "running" status so the UI can show a live indicator
                    running_label = _tool_running_label(tool_name, args)
                    yield WSToolStatus(
                        tool_name=tool_name,
                        status="running",
                        label=running_label,
                        conversation_id=str(self.conversation_id),
                    ).model_dump_json()

                    result = await dispatch_tool(tool_ctx, tool_name, args)
                    await self.db.commit()  # flush any tool-created DB rows
                    if voice and tool_name not in voice_tools.PARALLEL_LOOKUPS:
                        # It may have changed a task, the calendar or the mail.
                        day_context.forget(self.user_id)

                # Emit "done" status with a brief summary
                done_label = _tool_done_label(tool_name, result)
                yield WSToolStatus(
                    tool_name=tool_name,
                    status="done",
                    label=done_label,
                    conversation_id=str(self.conversation_id),
                ).model_dump_json()

                # "Take me to it" chips — offer navigation to whatever this
                # tool just created (draft, approval, task, budget entry…).
                import json as _json
                for art in artifact_links_for(tool_name, result):
                    if art not in turn_artifacts:
                        turn_artifacts.append(art)
                        yield _json.dumps({"type": "artifact_link", "artifact": art})
                if isinstance(result, str) and not result.startswith(("Error", "Unknown tool", "Tool '")):
                    for m in _LINK_RE.finditer(result):
                        url = m.group(0).rstrip(".,;:*_)")
                        if "/api/files/" not in url and url not in self.collected_links:
                            self.collected_links.append(url)

                # If a tool staged a confirm/cancel popup (e.g. KB deletion),
                # emit it to the client and clear it. The frontend performs the
                # destructive action only after the user confirms.
                if tool_ctx.pending_confirmation is not None:
                    import json as _json
                    yield _json.dumps(tool_ctx.pending_confirmation)
                    tool_ctx.pending_confirmation = None

                def _result_message(text: str, tc_id=tc_id, tool_name=tool_name) -> dict[str, Any]:
                    if _use_prompt_tools:
                        # Inject result as a user message so the model can read it
                        return {"role": "user", "content": f"[Tool result for {tool_name}]:\n{text}\n\nNow answer the user's original question using this data. Do NOT make up any information."}
                    # Use the client's provider-correct format (OpenAI needs tool_call_id,
                    # Anthropic needs tool_use_id in a content block, Ollama just uses role=tool)
                    return self.ollama.build_tool_result_message(tc_id, tool_name, text)

                at = len(messages)
                messages.append(_result_message(result))
                memory.add(
                    tool_name, args, str(result),
                    lambda text, at=at, build=_result_message: messages.__setitem__(at, build(text)),
                )

        # Exceeded MAX_TOOL_ROUNDS. Rather than dropping the work (or returning a
        # bare error), make one FINAL streaming call with NO tools so the model is
        # forced to write its answer from everything it has already gathered.
        accumulated_content += content_this_round
        if memory.due():
            await memory.condense(self._write_notes)
        messages.append({
            "role": "user",
            "content": (
                "You have reached the maximum number of tool calls for this turn. "
                "Do NOT call any more tools. Using everything you have gathered so "
                "far, write your complete final answer now. If the job is not finished, "
                "say so plainly and end with what is done, what you found that the rest "
                "depends on (names, figures, ids, links), and what remains, so that it "
                "can be carried on in the next message: what you read in this turn is "
                "not kept."
            ),
        })

        final_content = ""
        final_model = ""
        try:
            async for chunk in self.ollama.chat_stream(messages, tools=None, **stream_options):
                if chunk.content:
                    final_content += chunk.content
                    yield WSToken(
                        content=chunk.content,
                        conversation_id=str(self.conversation_id),
                    ).model_dump_json()
                if chunk.done:
                    final_model = chunk.model
        except Exception:  # noqa: BLE001 — fall back to whatever we already have
            logger.exception("Final no-tools answer failed after exhausting tool rounds")

        import re as _re
        body = final_content or accumulated_content
        clean_content = _re.sub(
            r"<tool_call>.*?</tool_call>", "", body, flags=_re.DOTALL
        ).strip()

        if clean_content:
            assistant_msg = await msg_repo.create(
                conversation_id=self.conversation_id,
                role=MessageRole.ASSISTANT,
                content=clean_content,
                model_name=final_model,
                cited_chunk_ids=cited_chunk_ids,
                tool_results=turn_artifacts,
            )
            await self.db.commit()
            await _auto_title_conversation(self.db, self.conversation_id, self.user_id, user_text)
            done_frame = WSDone(
                conversation_id=str(self.conversation_id),
                message_id=str(assistant_msg.id),
                cited_chunk_ids=cited_chunk_ids,
            )
            yield done_frame.model_dump_json()
        else:
            err = WSError(detail="Agent reached maximum tool call rounds without a response.")
            yield err.model_dump_json()

    async def _build_history(self, user_text: str, voice: bool = False, phone: bool = False) -> list[dict[str, Any]]:
        """Load conversation history and return Ollama message list."""
        msg_repo = MessageRepository(self.db)
        history = await msg_repo.list_for_conversation(
            self.conversation_id, limit=40, most_recent=True
        )

        today = datetime.now(timezone.utc).strftime("%B %d, %Y")

        # Inject live Google auth state so the model cannot hallucinate Drive/Gmail data
        try:
            from services.google_service import get_credentials
            google_connected = get_credentials() is not None
        except Exception:
            google_connected = False

        if google_connected:
            google_note = (
                "\nGOOGLE STATUS: Connected. "
                "ALWAYS call the appropriate Google tool immediately when the user mentions "
                "Drive, Gmail, Calendar, contacts, or any Google Workspace content. "
                "Do NOT describe what you are about to do — just call the tool and show the result. "
                "Examples: 'can you see my drive' → call list_drive_folder immediately. "
                "'any emails about X' → call search_gmail immediately. "
                "'what's on my calendar' → call get_calendar_events immediately."
            )
        else:
            google_note = (
                "\nGOOGLE STATUS: NOT CONNECTED. "
                "You have NO access to Google Drive, Gmail, Calendar, or any Google service. "
                "Do NOT list, guess, or fabricate any file names, emails, events, or folder names. "
                "If the user asks about their files, emails, or calendar, "
                "tell them to connect Google via Settings → Google Integration."
            )

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT.format(today=today) + google_note + HONESTY_CONTRACT + RESTRICTED_SOURCES_NOTE + EDIT_GRANT_NOTE + EMAIL_FACT_CHECK_NOTE + PERIOD_REPORT_NOTE + WRITING_STYLE_NOTE + DOCUMENT_INFERENCE_NOTE + TRUTH_CONFLICT_NOTE,
            }
        ]

        # Who Gerry is assisting — name for sign-offs, account + Gmail address.
        try:
            from services.agent.user_identity import get_user_identity_context
            identity = await get_user_identity_context(self.db, self.user_id)
            if identity:
                messages[0]["content"] += identity
        except Exception:  # noqa: BLE001 — identity is best-effort
            logger.exception("Failed to load user identity")

        # Spoken conversations get short, listenable replies that always offer
        # more detail on request.
        if voice:
            from services.agent.guardrails import VOICE_MODE_NOTE
            messages[0]["content"] += VOICE_MODE_NOTE
        elif phone:
            from services.agent.guardrails import PHONE_MODE_NOTE
            messages[0]["content"] += PHONE_MODE_NOTE

        # Always-available company facts (fast local-cache read — never hits Drive).
        # Placed before the attachment context; honesty rules already precede it
        # in the v1 prompt, and the block itself instructs no fabrication beyond it.
        try:
            from services.company_context import get_company_context
            company_ctx = await get_company_context(self.db)
            if company_ctx:
                messages[0]["content"] += company_ctx
        except Exception:  # noqa: BLE001 — company context is best-effort
            logger.exception("Failed to load company context")

        # How this particular user writes, so drafts sound like them.
        try:
            from services.writing_voice import get_agent_style_block
            voice_ctx = await get_agent_style_block(self.db, self.user_id)
            if voice_ctx:
                messages[0]["content"] += voice_ctx
        except Exception:  # noqa: BLE001 — writing voice is best-effort
            logger.exception("Failed to load writing voice profile")

        # Approved procedures for recurring jobs, and how to write a new one down.
        try:
            from services import skills as skill_store

            messages[0]["content"] += await skill_store.prompt_block_for(self.db, self.user_id)
        except Exception:  # noqa: BLE001 — skills are best-effort context
            logger.exception("Failed to load learned skills")

        # Inject any conversation reference-file attachments into the system prompt.
        try:
            from services.chat_attachments import build_attachments_context
            attach_ctx = await build_attachments_context(self.db, self.conversation_id)
            if attach_ctx:
                messages[0]["content"] += attach_ctx
        except Exception:  # noqa: BLE001 — attachments are best-effort context
            logger.exception("Failed to build attachment context")

        # Live followed document — re-read fresh every turn so Gerry always
        # sees the user's latest edits.
        try:
            from services.live_document import build_live_doc_context
            live_doc = await build_live_doc_context(self.db, self.conversation_id)
            if live_doc:
                messages[0]["content"] += live_doc
        except Exception:  # noqa: BLE001 — live doc is best-effort context
            logger.exception("Failed to build live document context")

        # Research browser — the page the user is looking at, while they have
        # "Browse with Gerry" switched on.
        try:
            from services.browser_context import build_live_page_context
            page_ctx = build_live_page_context(self.user_id)
            if page_ctx:
                messages[0]["content"] += page_ctx
        except Exception:  # noqa: BLE001 — browser page is best-effort context
            logger.exception("Failed to build research browser context")

        # Workroom — if this conversation is pinned to a co-work room, inject
        # the room's goal, pinned artifacts, and recent journal every turn.
        try:
            from services.workroom_context import build_workroom_context
            room_ctx = await build_workroom_context(
                self.db, self.conversation_id, self.user_id
            )
            if room_ctx:
                messages[0]["content"] += room_ctx
        except Exception:  # noqa: BLE001 — workroom is best-effort context
            logger.exception("Failed to build workroom context")

        # Voice: today's calendar, tasks and mail, read when voice started. Its
        # own system message, after the instructions, because it changes every
        # few minutes and the instructions (which are cached) do not.
        if voice:
            snapshot = day_context.cached(self.user_id)
            day_context.refresh_soon(self.user_id)
            if snapshot:
                messages.append({"role": "system", "content": snapshot})

        # The most-recent window can begin mid-conversation on an assistant turn;
        # skip leading non-user messages so the conversation starts on a user
        # turn (Anthropic requires the first message to use the user role).
        relevant = [m for m in history if m.role in (MessageRole.USER, MessageRole.ASSISTANT)]
        while relevant and relevant[0].role != MessageRole.USER:
            relevant.pop(0)
        if self.fresh_context:
            # Scheduled run: send ONLY this run's instruction, so there is no
            # earlier answer in context for the model to reword.
            return messages + [{"role": "user", "content": user_text}]
        for msg in relevant:
            messages.append({"role": msg.role, "content": msg.content})

        # The latest user message is already in history (just committed),
        # but list_for_conversation returns all including it — so no need to re-add.
        return messages
