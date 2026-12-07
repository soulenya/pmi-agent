"""
Tool definitions in LangChain format for the v2 LangGraph agent system.

These wrap the existing tool execution functions from services.agent.tools
so they can be used both by the legacy executor and the new LangGraph agents.
"""
from __future__ import annotations

from langchain_core.tools import tool as lc_tool

# ── Tool context is injected at runtime via a closure ────────────────────────
# Each agent creates bound_tools(ctx) which returns callable tool objects.

_TOOL_DOCS = {
    "search_knowledge_base": "Semantic search over uploaded PMI internal documents. Use for regulatory docs, SOPs, device specs, meeting notes. Returns only the few most-similar chunks.",
    "read_knowledge_base_document": "Read the COMPLETE text of one imported KB document (every section, start to finish). Use when asked to summarize, review, or analyze a WHOLE document — search only returns scattered chunks. JSON fields: {\"document_id\": str (preferred) or \"query\": str (title).}",
    "create_task": (
        "Create a new task in the PMI task tracker (Kanban board). Auto-approved. "
        "Pass \"project\" (name or id) to file it under a project, shared ones on "
        "the hub included; call list_projects first if you only have a name. With "
        "no project the task is kept on the hub when this computer is signed in to "
        "it, otherwise here. "
        "Pass \"parent\" (title or id of an existing task) to make this a sub-task "
        "of it; call get_tasks first and copy the title exactly, since a near-miss "
        "creates a second parent instead of nesting under the real one."
    ),
    "request_approval": "Submit an irreversible action for human approval before execution. Required for emails, calendar events, and any external write. For send_email the payload supports to/subject/body/cc/bcc/attachments and reply threading via 'thread_id' + 'reply_to_message_id' (from search_gmail/read_gmail_message).",
    "propose_odoo_write": (
        'Propose a WRITE to the connected Odoo ERP (queues an approval; never writes directly). '
        'JSON fields: {"action": "confirm_quotation"|"register_payment"|"create_lead"|"log_note"|"update_field"|"create_contact", '
        '"params": object}. params by action: confirm_quotation {order_id}; register_payment {move_id, amount?}; '
        'create_lead {name, contact_name?, email_from?, phone?, expected_revenue?, description?}; '
        'log_note {model, record_id, body}; update_field {model, record_id, values}; create_contact {name, email?, phone?, city?}.'
    ),
    "get_approvals": 'View approval requests — pending or resolved. READ ONLY: only the user can approve or reject. JSON fields: {"status": "pending"|"approved"|"rejected"|"expired"|"cancelled" (optional; omit for recent history), "limit": int (optional)}.',
    "get_tasks": (
        "List tasks from the PMI task tracker. JSON: {\"project\": str optional, "
        "\"status\": ..., \"priority\": ...}. With \"project\" it returns EVERY task in "
        "that project, sub-tasks indented under their parents, shared hub projects "
        "included — this is how you see inside a project. Without it, the user's own, "
        "on this computer and on the hub; hub rows carry an id usable with update_task."
    ),
    "get_regulatory_status": "Get the current regulatory filing status and compliance overview for the VACTOR program.",
    "search_web": "Search the public web (DuckDuckGo) for research, news, or regulatory guidance.",
    "fetch_page": "Download and extract readable text from a public URL.",
    "search_gmail": "Search the connected Gmail inbox using a query string.",
    "read_gmail_message": "Read the full body of a specific Gmail message by ID, plus the list of files attached to it. To read inside an attachment use read_gmail_attachment.",
    "read_gmail_attachment": "Read the contents of a file attached to a Gmail message (Word, PDF, text, CSV, images via vision). Args: message_id, attachment_name (optional when one file), offset (paging).",
    "search_drive": "FIND Google Drive files by keyword (full-text match) — returns names/links/dates, does NOT read contents. For questions about what's INSIDE files use search_drive_content; if one finds nothing, try the other. QMS-folder and draft files are withheld by standing policy unless the user explicitly asks (then confirm folder+file with them and retry with confirm_restricted=true).",
    "list_drive_folder": "List files and folders inside a Google Drive folder (default: root of My Drive). For a shared drive's root, pass folder_id AND drive_id = the shared drive ID from list_shared_drives. The QMS folder and draft files are blocked by standing policy unless the user explicitly asks (confirm folder+file, then confirm_restricted=true).",
    "list_shared_drives": "List all Google shared (team) drives — the top-level folder trees beside My Drive. Use FIRST when top-level folders (Communications, Knowledge, Compliance, etc.) are not in My Drive.",
    "search_drive_content": "Search Google Drive by keyword AND READ the full text of top matches — for answering questions about non-imported Drive documents. Heavier than search_drive (which only lists matches).",
    "read_drive_annotations": 'Read the REVIEW LAYER of a Drive file: comment threads (author, anchored text, replies, resolved state — any file type) and, for native Google Docs, suggested edits from Suggesting mode rendered as {++insertion++}/{--deletion--}. Use for questions about comments, feedback, or tracked suggestions. JSON: {"file_id": str (id or pasted URL)}.',
    "list_gmail_drafts": 'List UNSENT drafts in the Gmail Drafts folder (draft_id, to, subject, snippet) — search_gmail does NOT see drafts. Use to find or audit a draft before it is sent. JSON: {"max_results"?: int (1-20, default 10)}.',
    "read_gmail_draft": 'Read one UNSENT Gmail draft\'s full content by draft_id (from list_gmail_drafts) — use to fact-check a draft\'s claims against Company Context and the KB BEFORE it is sent. JSON: {"draft_id": str}.',
    "compile_company_timeline": 'REQUIRED FIRST STEP for any time-bounded report (monthly/quarterly update, period review). Chronological evidence digest for the period from company records: meetings, tasks started/completed, workroom journals, KB additions, email drafts — grouped by month with honest EVIDENCE GAPS. Cross-check findings vs Company Context/KB/Gmail, identify start/finish events, patterns, personnel changes, and ASK THE USER about anything unclear BEFORE drafting. JSON: {"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD"}.',
    "extract_document": 'Read a scanned PDF or image (certificate, invoice, form, photo of a document) with VISION — works where normal text extraction returns nothing. Also reads FIGURES (Gantt charts, timelines, diagrams) — pass "instruction" saying what you need from them. Returns transcribed text and, with a schema, structured JSON (null for missing fields, never invented). Source is exactly ONE of: {"drive_file_id": str (id or pasted URL)} | {"generated_filename": str} | {"attachment_name": str (file attached to this conversation)}; optional "schema_name" (str — a SAVED schema: invoice, certificate, purchase_order, dd214… preferred), "schema" (object, custom JSON shape), "instruction" (str), "confirm_restricted" (bool — QMS/draft Drive files only after explicit user confirmation). Long documents return in 30k-character pages: when the reply says the document CONTINUES, call again with {"extraction_id": str, "offset": int} from that reply — it re-reads stored text at no cost — and keep going to the end before answering.',
    "read_drive_file": "Read the full text of a Google Drive file — including a live Google Doc the user is writing. Accepts a file ID or a full pasted Docs/Drive URL. Long documents return in 30k-character pages: when a CONTINUE note appears, call again with the suggested offset and read to the end before concluding. Returns committed body text only — for comments and Suggesting-mode edits use read_drive_annotations. QMS-folder and draft files are blocked by standing policy unless the user explicitly asked — confirm folder+file with them first, then retry with confirm_restricted=true. JSON: {\"file_id\": str, \"offset\": int (optional, default 0), \"confirm_restricted\": bool (optional)}.",
    "list_recent_drive_files": 'List the user\'s most recently modified Drive files (newest first). Use when they say "help me with this document" without a link — confirm which one, then follow it. JSON: {"max_results": int (optional)}.',
    "follow_drive_document": 'Follow a Google Doc in THIS conversation: its current contents are re-read automatically on every message so you always see the latest edits. JSON: {"file_id": str (ID or pasted URL)}.',
    "unfollow_drive_document": "Stop following the live document in this conversation. No arguments.",
    "request_drive_edit_permission": 'Ask the user to let you edit ONE specific Drive file. Shows them an Allow/Don\'t allow prompt naming that file; nothing is granted unless they click Allow. Permission is PER FILE and never carries over to another document, so call this whenever you don\'t already hold a grant for the exact file in front of you. After calling, STOP and wait for their decision. JSON: {"file_id": str (ID or pasted URL), "reason"?: str (one line on what you intend to change)}.',
    "edit_drive_file": 'Edit a granted Drive file IN PLACE — the change is immediately live in the user\'s real document. Refuses unless request_drive_edit_permission was granted for that exact file. Word/Excel/PowerPoint files cannot be edited: call convert_drive_file first. Read the file first, then prefer a targeted "replace" over "overwrite", which discards the entire existing body. A "replace" changes ONE occurrence and returns the surrounding text as proof it landed — read that before acting again, and never repeat an edit you have not confirmed failed. If "find" matches more than once the edit is REFUSED and every match is listed: either extend "find" until it is unique or pass "occurrence" (1-based) to pick one. "all_occurrences": true changes every match and is only for a genuine global rename, never for filling in a blank. Docs: append|replace|overwrite. Sheets: set_cells|append|add_tab (new worksheet named in "text"; pass "values" rows to fill it from A1 — first row becomes the bold frozen header; a tab that already exists is refused)|set_dropdown (pick-list on every cell of "cell_range" — tab name included, e.g. \'Tasks\'!D2:D500 — with the choices as one row in "values"; "all_occurrences": true allows typed values outside the list)|move_tab (worksheet named in "text" to the 1-based "position"). Text/markdown files: append|replace|overwrite. Slides: replace|set_shape|add_text_box|add_slide|retheme|copy_image|add_image|move_element|delete_element|delete_slide — for add_text_box put the SLIDE id in cell_range and pass a "role" (footnote|caption|body|detail|callout|label|figure|heading) plus a "box" {left,top,width,height} in inches; styling comes from the deck theme, so never specify fonts or colours, and read the deck first so the box lands in empty space (an overlapping box is refused). For add_slide pass "slide" (an archetype plus its fields, exactly as create_deck takes — call list_deck_archetypes first) and optionally "position" (1-based, omit to append); the deck\'s theme and classification mark are applied automatically and page numbers are renumbered. retheme (no other argument) puts the WHOLE deck in the house theme where it is — backgrounds, fonts and text colours change, pictures and positions do not; to restyle an existing deck, copy it with copy_drive_file and retheme the copy, never rebuild it with create_deck, which loses every picture. copy_image copies pictures from another deck: target SLIDE id in cell_range, "source_file_id" (omit for the same deck) and "source_ids" (picture ids, or a slide id for all of its pictures); each keeps its size and place unless "box" places the one picture. add_image: SLIDE id in cell_range, a public https address in "text", and a "box". move_element: the element id in cell_range and "box" with the new left and top (width and height too, to resize). delete_element removes ANYTHING on a slide by its id in cell_range — a picture, shape, table, line, group or text box. Drive version history is the undo path. JSON: {"file_id": str, "mode": str, "text"?: str, "find"?: str, "replace"?: str, "occurrence"?: int, "all_occurrences"?: bool, "cell_range"?: str (A1 for Sheets, object id for Slides), "values"?: [[str]], "role"?: str, "box"?: {"left":float,"top":float,"width":float,"height":float}, "slide"?: object, "position"?: int, "source_file_id"?: str, "source_ids"?: [str]}.',
    "list_drive_edit_permissions": "List the Drive files the user has given you permission to edit. Check here before asking for permission again. No arguments.",
    "copy_drive_file": 'Make a copy of a Drive file (Doc, Sheet or Slides deck) beside the original, to work on without touching the original; everything comes across as it is, pictures included. Use it for a new version of something that exists, e.g. a deck to restyle: copy it, then edit_drive_file mode "retheme". The copy is a NEW file with a NEW id and link; use the new file_id afterwards and give the user the link. Edit permission on the original carries over; otherwise ask for it on the new id. JSON: {"file_id": str (ID or pasted URL), "name"?: str}.',
    "convert_drive_file": 'Convert a Word/Excel/PowerPoint/RTF/OpenDocument file on Drive into an editable native Google Doc/Sheet/Slides copy. Call this as soon as edit_drive_file reports a file is not native — never ask the user to convert it themselves or to use "Open with Google Docs". Creates a NEW file with a NEW id and link and leaves the original untouched, so use the returned file_id for every later read and edit, and give the user the new link. Edit permission carries over. JSON: {"file_id": str (ID or pasted URL)}.',
    "add_to_knowledge_base": 'Add a file to the Knowledge Base (searchable + citable). JSON: {"drive_file_id": str (Drive ID or pasted URL)} OR {"generated_filename": str}; optional "title", "category". Duplicates reported; never regulated.',
    "check_drive_backup_status": "Verify the company Drive → GCS nightly backup is current: last backup write, CURRENT/STALE verdict, files changed since. No arguments.",
    "get_file_template": 'Get the company\'s required structure for a document type from the shared Drive templates folder. ALWAYS call before generate_file/create_docx. Returns the template plus the company style guide; with no matching template the style guide alone is returned — apply it. JSON: {"file_type": "memo"|"SOP"|"letter"|...}.',
    "create_workroom": 'Create a new Workroom (persistent co-work space: goal + pinned artifacts + dedicated conversation + journal). Use when the user asks to set up a room/workspace for an ongoing effort. JSON: {"title": str, "goal"?: str}. Then pin items with add_to_workroom.',
    "add_to_workroom": 'Pin an artifact to a Workroom (persistent co-work space) so it is carried into every future turn there. JSON: {"kind": "drive_doc"|"kb_doc"|"generated_file"|"note"|"email_thread"|"task"|"odoo_record"|"regulatory_doc"|"budget"|"website", "label": str, "ref_id"?: str, "workroom_title"?: str (omit inside a room conversation)}. Use "website" for a source worth returning to — URL in ref_id, what it is in label. Keep a "note" to one or two sentences (600 chars max); pin research as source websites plus short notes, never one long note. For "budget" pass the budget title as label — Gerry\'s writes to a pinned budget auto-journal in the room.',
    "remove_from_workroom": 'Unpin an item from a Workroom by label or ref_id (ambiguous matches are listed). JSON: {"label": str, "workroom_title"?: str (omit inside a room conversation)}.',
    "update_workroom": 'Update a Workroom\'s goal or title, or archive/reactivate it. Archive only when the user asks. JSON: {"goal"?: str, "new_title"?: str, "status"?: "active"|"archived", "workroom_title"?: str (omit inside a room conversation)}.',
    "read_odoo": 'READ the connected Odoo ERP (read-only, no approval): bank_balances, customers, sales, invoices, products, leads, purchases, manufacturing, employees. JSON: {"dataset": str, "search"?: str (name filter), "limit"?: int (default 20)}. For writes use propose_odoo_write.',
    "list_budgets": "List the user's personal budgets (Manage Budgets page): title, spent, allotment, remaining, and whether Gerry may write entries. Personal aids — NOT the company books. No arguments.",
    "read_budget": 'Read one budget in full: summary, per-category spend, ledger entries (the Google Sheet on the user\'s Drive is re-checked first). Always allowed (read-only). JSON: {"title"?: str (fuzzy; omit if the user has exactly one budget)}.',
    "create_budget": 'Create a personal budget: a standardized Google Sheet in the company\'s shared budgets folder on Drive + a Manage Budgets card. Self-serve, no approval. Gerry\'s entry-write permission stays OFF until the user enables it on the budget\'s page. JSON: {"title": str, "allotment"?: number, "categories"?: [str]}.',
    "add_budget_entry": 'Append an entry to a budget ledger (written into the Google Sheet, Source=gerry). The status says whether the money has actually moved: "Spent" = out and gone (default), "Allocated" = out, committed but not yet paid, "Collected" = in and received, "Expected" = in, invoiced or forecast but not yet collected. Allocated and Expected are not spend; Allocated still reduces what is left to promise. Amount is always positive. REQUIRES the per-budget \'Let Gerry manage entries\' permission — if off, point the user to the toggle on the Manage Budgets page. JSON: {"description": str, "amount": number, "status"?: "Spent"|"Allocated"|"Collected"|"Expected", "date"?: "YYYY-MM-DD" (default today), "category"?: str, "note"?: str, "budget_title"?: str}.',
    "update_budget_entry": 'Change one existing ledger entry, identified by description (match_amount/match_date disambiguate). Use new_status to move an entry between planned and actual — Allocated to Spent when a committed cost is paid, Expected to Collected when an invoice settles. Requires the per-budget permission PLUS confirm=true after the user explicitly confirmed the exact change. The sheet row is re-read first — never clobbers Sheets-side edits. JSON: {"description": str, "match_amount"?: number, "match_date"?: str, "new_description"?: str, "new_amount"?: number, "new_date"?: str, "new_category"?: str, "new_note"?: str, "new_status"?: "Spent"|"Allocated"|"Collected"|"Expected", "budget_title"?: str, "confirm": true}.',
    "remove_budget_entry": 'Delete ONE ledger entry by description (match_amount/match_date disambiguate; ambiguous matches are listed, nothing deleted). Requires the per-budget permission PLUS confirm=true after the user explicitly confirmed THIS deletion. JSON: {"description": str, "match_amount"?: number, "match_date"?: str, "budget_title"?: str, "confirm": true}.',
    "get_budget_snapshot": 'Instant "how much is left on X?" — one-line spent/allotment/remaining per budget from the cached mirror (no sheet calls). For the full ledger or a guaranteed-fresh read use read_budget. JSON: {"title"?: str (fuzzy; omit for all budgets)}.',
    "set_budget_allotment": 'Set or CLEAR a budget\'s allotment (funds actually issued; Remaining is measured against it). Only the Settings tab changes — ledger and estimate untouched. Requires the per-budget permission PLUS confirm=true after the user agreed to the exact figure. JSON: {"amount"?: number, "clear"?: bool, "budget_title"?: str, "confirm": true}.',
    "read_budget_estimate": 'Read a budget\'s cost ESTIMATE — the plan for a government contract or R&D effort before the money exists; kept on its own Estimate tab, apart from the ledger. Lines by phase and kind (Labor/Materials/Travel/Subcontract/Other), the mode (Simple sum or Cost build-up: labor → Fringe % → Overhead % → other direct → G&A % → Fee %), per-phase totals and the estimate total. JSON: {"title"?: str}.',
    "add_estimate_line": 'Add one line to a budget\'s cost estimate (NOT the ledger — no money moves). qty × unit_cost (hours × rate) or a flat amount. category = one of the budget\'s categories (blank falls back to kind on commit). Requires the per-budget \'Let Gerry manage entries\' permission. JSON: {"description": str, "kind"?: "Labor"|"Materials"|"Travel"|"Subcontract"|"Other", "qty"?: number, "unit_cost"?: number, "amount"?: number, "phase"?: str, "category"?: str, "note"?: str, "budget_title"?: str}.',
    "update_estimate_line": 'Change ONE estimate line matched by description (match_phase disambiguates). Requires the per-budget permission PLUS confirm=true after the user agreed to the exact change. JSON: {"description": str, "match_phase"?: str, "new_description"?: str, "new_kind"?: str, "new_qty"?: number, "new_unit_cost"?: number, "new_amount"?: number, "new_phase"?: str, "new_category"?: str, "new_note"?: str, "budget_title"?: str, "confirm": true}.',
    "remove_estimate_line": 'Delete ONE estimate line by description (match_phase disambiguates; ambiguous matches are listed, nothing deleted). Requires the per-budget permission PLUS confirm=true. JSON: {"description": str, "match_phase"?: str, "budget_title"?: str, "confirm": true}.',
    "set_estimate_rates": 'Set how the estimate is totalled: mode "Simple" or "Cost build-up", and Fringe/Overhead/G&A/Contingency/Fee percentages (30 means 30%). Order: labor → fringe → overhead → other direct → G&A = cost; contingency on cost; fee on cost + contingency. Only given fields change. Requires the per-budget permission. JSON: {"mode"?: "Simple"|"Cost build-up", "fringe_pct"?: number, "overhead_pct"?: number, "ga_pct"?: number, "contingency_pct"?: number, "fee_pct"?: number, "budget_title"?: str}.',
    "commit_budget_estimate": 'The contract was AWARDED: write every estimate line (plus the Fringe/Overhead/G&A/Fee pools in Cost build-up mode) to the ledger as Allocated rows and, by default, set the allotment to the estimate total. The estimate stays as the baseline. Refuses if already committed unless force=true. Requires the per-budget permission PLUS confirm=true after the user explicitly agreed. JSON: {"budget_title"?: str, "set_allotment"?: bool (default true), "force"?: bool, "confirm": true}.',
    "file_invoice_from_email": 'File an invoice attachment from a Gmail message into the company\'s "<Company> Invoices" Drive folder (the invoice sheet\'s daily 9am pipeline ingests it — OCR, sheet row, budget totals). Bytes preserved exactly; company folder matched from sender/company arg, NEVER created (new companies need the sheet\'s PMI Control Panel). Never writes to the invoice workbook. May follow up with an accept/dismiss budget-entry suggestion. JSON: {"message_id": str (from search_gmail), "company"?: str, "attachment_filename"?: str (when several)}.',
    "compare_budget_to_odoo": 'ADVISORY side-by-side of a personal budget\'s tracked spending vs Odoo ERP actuals matching a search term. Read-only, no approval; present as a cross-check, never a reconciliation. JSON: {"budget_title"?: str (fuzzy), "dataset"?: "invoices"(default: accounting moves incl. vendor bills)|"purchases"|"sales", "search"?: str (defaults to the budget title)}.',
    "create_email_draft": 'Draft an email into Communications → Email Drafts for the user to review and send — never sends anything. You write the full body yourself. JSON: {"subject": str, "body": str (full email, real line breaks, simple sign-off — no signature block), "recipient_email"?: str, "recipient_name"?: str, "cc"?: str (comma-separated addresses), "bcc"?: str, "reply_to_message_id"?: str (Gmail Message ID being answered — threads the reply), "reply_all"?: bool (with reply_to_message_id: To/Cc filled from the message, user\'s own addresses excluded; when read_gmail_message shows a REPLY-ALL line with other people, ASK "reply to the sender only, or reply all?" before drafting), "purpose"?: str, "tone"?: "professional"|"friendly"|"formal"|"concise"|"empathetic"|"persuasive", "attachments"?: [str] (Generated Files filenames — create the file FIRST with create_docx/generate_file), "drive_attachments"?: [str] (Drive file ids/URLs attached AS-IS — current state snapshotted immediately, original never modified; native Google docs export to .docx/.xlsx/.pptx)}.',
    "list_workroom_items": 'List a Workroom\'s goal, pinned artifacts, and recent journal entries. JSON: {"workroom_title"?: str} — omit inside a room conversation; with no match the active room titles are listed.',
    "log_workroom_progress": 'Append a one-sentence DATED progress entry to a Workroom\'s journal (events, not facts — for durable facts/decisions pin a "note" with add_to_workroom). JSON: {"entry": str, "workroom_title"?: str (omit inside a room conversation)}.',
    "get_calendar_events": "Read the user's Google Calendar for a date range (days_behind, days_ahead). Call it whenever availability matters — what is scheduled, or BEFORE an email or message you draft proposes, confirms or declines a meeting time; offer only free slots. You have calendar access through this tool; never say you cannot see the calendar.",
    "list_meetings": 'List the user\'s recent meeting notes — transcripts Little Gerry captured live from the computer\'s meeting audio, plus imported recordings and pasted notes. Returns titles, dates, attendees and whether each is summarised. JSON: {"limit"?: int (1-25, default 10)}.',
    "search_meetings": 'Search meeting notes and transcripts by keyword — what was said or decided about a topic, or who said it. Searches titles, summaries and full transcript text. JSON: {"query": str, "limit"?: int (1-15, default 5)}.',
    "read_meeting": 'Read one meeting note in full: summary, decisions, action items, next steps, attendees and transcript. JSON: {"meeting_id"?: str (UUID, preferred), "query"?: str (title/keyword), "include_transcript"?: bool (default true)}.',
    "search_contacts": "Look up a person's contact details by name, email, or company — searches PMI's own contacts (derived from email + manual entries) and Google Contacts. Good for 'who is our contact at <company>'.",
    "add_contacts": 'Add or update one or more contacts on PMI\'s own Contacts page (not Odoo, not Google). JSON: {"contacts": [{"email": str (required), "name": str, "company": str, "notes": str}, ...]}.',
    "read_google_sheet": "Read values from a Google Sheets spreadsheet.",
    "list_google_tasks": "List tasks from Google Tasks.",
    "generate_file": "Generate and export a document (PDF/DOCX/TXT) from provided content.",
    "create_docx": 'Create a Word (.docx) document from lightweight Markdown. Pipe tables: with a "| --- |" separator after row 1 the first row is a column-header row; without it the table is a label/value grid. JSON: {"filename", "title", "content"}; "style": "brand" (default — Precisian Medical design system: Archivo + JetBrains Mono embedded, black/white + one red accent, hairline tables; for weekly updates, briefings, tech specs, memos, reports) or "controlled" (plain controlled-document styling for FDA / QMS / risk-management / regulatory documents — SOP, CAPA, 510(k), DHF, risk file, quality manual; also auto-detected from the filename/title). Optional layout: "header_left", "header_right", "footer_left" (Page X of Y auto), "cover_logo" (bool — PMI Spaceman Black logo centred on page 1), cover banner via "banner_label"/"banner_title"/"banner_subtitle" (do not repeat the title in content); "font", "font_size", "accent_color" (hex) — font/accent honoured only for style=controlled. CHARTS: a ```chart fenced block holding a JSON spec {"type": "column"|"bar"|"line"|"stacked_bar"|"pie"|"scatter", "title", "categories": [x labels], "series": [{"name", "values": [numbers]}], "unit"?, "x_label"?, "y_label"?, "source"?} renders a real axis chart inline (design-system PNG); use one whenever numbers are compared across categories or time — never block characters. "to_drive": "google_doc" also puts it on the user\'s Drive as a native Google Doc (use whenever they ask for a Google Doc, something in Drive, or something to share/edit); "file" uploads the .docx as-is; omit for download-only (default). "folder_id"?: Drive folder.',
    "create_xlsx": 'Create a spreadsheet: a real .xlsx workbook with one or more sheets (bold frozen header row, numbers kept numeric, auto-sized columns, "=..." cells are formulas). Use for any table deliverable — tracker, schedule, comparison, export of tasks/contacts. JSON: {"filename", "sheets": [{"title", "columns": [str], "rows": [[cell, ...]]}], "to_drive"?: "google_sheet" (native Google Sheet on Drive — use whenever they ask for a Google Sheet or something in Drive) | "file" (.xlsx as-is), "folder_id"?: str}. Omit to_drive for download-only (default).',
    "create_chart": 'Render a REAL axis chart as a PNG in the company design system (bar|column|line|stacked_bar|pie|scatter) and save it to Generated Files, optionally to Drive. For a chart inside a Word document / Google Doc put the same spec in a ```chart fenced block in create_docx content instead. Never imitate a chart with block characters. JSON: {"filename", "chart": {"type", "title", "subtitle"?, "categories": [x labels], "series": [{"name", "values": [numbers]}], "unit"? ("$"|"%"|"kPa"…), "x_label"?, "y_label"?, "y_min"?, "y_max"?, "show_values"?, "source"?} (scatter: series[].points=[[x,y],…], no categories; pie: one series), "width_in"?, "height_in"?, "to_drive"?: bool, "folder_id"?}.',
    "create_google_form": 'Create a Google Form (survey, questionnaire, feedback form, RSVP, sign-up sheet) on the user\'s Drive; returns the editor link and the respondent link. Write real questions with options for choice types. JSON: {"title", "description"?, "questions": [{"title", "type": "short_text"|"paragraph"|"multiple_choice"|"checkboxes"|"dropdown"|"linear_scale"|"date"|"time"|"section", "description"?, "required"?: bool, "options"?: [str] (choice types), "other_option"?: bool, "low"?: 0|1, "high"?: 2-10, "low_label"?, "high_label"?}], "collect_email"?: bool, "folder_id"?: str}. Does not read responses (Google collects them in the form\'s Responses tab).',
    "create_deck": 'Build a slide deck in the company house style (pitch deck, product briefing, demo deck, board update) and upload it to Drive as native Google Slides. Call list_deck_archetypes FIRST — each slide picks an "archetype" (a layout named for its structure, not its business purpose) and only that archetype\'s fields render. ALWAYS ASK THE USER for the security classification, never guess it: "open" (no mark), "confidential_internal", "confidential_proprietary" or "confidential_trade_secret" — it is stamped on every slide. Split headlines in two: "headline" is white, "headline_accent" follows in the accent colour. JSON: {"filename", "classification", "slides": [{"archetype", ...fields}], "upload"?: bool}.',
    "list_deck_archetypes": "List the slide layouts create_deck understands and the exact fields each one accepts. Call before building a deck.",
    "read_deck": 'Read a Google Slides deck: title, canvas size, slide count, and EVERYTHING on every slide — text, pictures, shapes, tables, lines, groups — each with its object id AND its position/size in inches. Read before editing — the positions are how you find empty space for a new text box. A picture is listed, not shown: call look_at_slide to know what it is a picture of. Then edit with edit_drive_file mode "set_shape", "add_text_box", "add_slide", "retheme", "copy_image", "add_image", "move_element", "delete_element" or "delete_slide". JSON: {"file_id"}.',
    "look_at_slide": 'Look at a slide of a Google Slides deck, or at one picture on it, and be told what it shows (a CAD render, an exploded view, a certification mark, a logo) and what words are in it. read_deck only says a picture is there. Use it before removing, copying or describing pictures, and when the user refers to something by what it looks like. JSON: {"file_id": str, "slide"?: str (number from 1, or slide id), "element_id"?: str (one picture alone, by its id), "question"?: str}.',
    "upload_to_drive": (
        'Upload a previously generated file to Google Drive. REQUIRES explicit user confirmation first. '
        'JSON fields: {"filename": str (exact generated-file name), "drive_name": str (optional), "folder_id": str (optional), '
        '"as_google": bool (optional — convert .docx/.xlsx/.csv/.pptx/.txt/.md into a native Google Doc/Sheet/Slides the user can edit in the browser; use when they want it "as a Google Doc", "in Drive" or shared for editing)}.'
    ),
    # ── House Manager custodian tools ─────────────────────────────────────────
    "list_conversations": 'List all chat conversations with IDs, titles, and message counts. JSON fields: {"include_archived": bool (optional), "limit": int (optional)}.',
    "read_conversation": 'Read the messages of a conversation. JSON fields: {"conversation_id": str (UUID), "limit": int (optional)}.',
    "update_conversation": (
        'Rename, pin, archive, or delete a conversation. JSON fields: {"conversation_id": str (UUID), '
        '"title": str (optional), "pinned": bool (optional), "archived": bool (optional), '
        '"action": "delete" (optional, destructive), "confirm": bool (required true for delete, only after the user explicitly confirms)}.'
    ),
    "list_generated_files": "List all files in Generated Files with sizes and dates. No arguments needed.",
    "manage_generated_file": (
        'Rename or delete a generated file. JSON fields: {"action": "rename"|"delete", "filename": str (exact name), '
        '"new_name": str (for rename), "confirm": bool (required true for delete, only after the user explicitly confirms)}.'
    ),
    "update_task": (
        'Edit, complete, re-parent, or delete a task on the task board, here or on the hub (the id from get_tasks decides). JSON fields: {"task_id": str (UUID), "title": str (optional), '
        '"description": str (optional), "status": "backlog"|"todo"|"in_progress"|"done"|"cancelled" (optional), '
        '"priority": "low"|"medium"|"high"|"critical" (optional), "parent": str (optional: title or id of an existing task in the same project to move this one under; "none" to make it top-level; ids and history are kept), '
        '"action": "delete" (optional, destructive), '
        '"confirm": bool (required true for delete, only after the user explicitly confirms)}.'
    ),
    "list_scheduled_tasks": 'List the user\'s recurring scheduled tasks (standing routines) with schedule, run history, what the last run produced (Drive links, files) and the start of its output. A "weekly update" or "monthly report" on Drive almost always comes from one of these — call this first. JSON: {"task"?: str (title or id — read that task\'s full last output)}.',
    "manage_scheduled_task": (
        'Create, update, enable, disable, or delete a recurring scheduled task. JSON fields: '
        '{"action": "create"|"update"|"enable"|"disable"|"delete", "task_id": str (UUID, for non-create), '
        '"title": str, "prompt": str (the instruction the agent runs; with steps, the overall goal), '
        '"steps": [{"kind": "do", "text": str} | {"kind": "if", "condition": str, "then": [str], "otherwise": [str]}] '
        '(an ordered procedure with plain-English branches — use when the user describes if/then logic or a sequence; [] clears), '
        '"frequency": "daily"|"weekly"|"monthly", '
        '"day_of_week": int 0-6 Mon-Sun (weekly), "day_of_month": int 1-31 (monthly), "hour": int, "minute": int, '
        '"confirm": bool (required true for disable/delete, only after the user explicitly confirms)}.'
    ),
    "manage_knowledge_base": (
        'List knowledge base documents. JSON fields: {"action": "list"}. '
        "Deletions go through request_kb_deletion (single confirm-gated path)."
    ),
    "request_kb_deletion": (
        "Request permanent deletion of a Knowledge Base document. Use ONLY when the user explicitly asks "
        "to delete/remove a KB document. This does NOT delete anything — it shows the user a final confirm/cancel "
        "popup and the document is removed only if they confirm there. After calling it, stop and wait for their decision. "
        'JSON fields: {"document_id": str (UUID, preferred), "query": str (a title/search term if the id is unknown)}.'
    ),
    "get_app_overview": "Get a one-shot snapshot of the whole app: counts of conversations, tasks, KB documents, scheduled tasks, generated files, pending approvals, and the app version. No arguments needed.",
    "get_app_settings": "READ ONLY: list app settings (secrets are masked). Settings can only be changed by the user in the Settings page.",
    "list_users": "READ ONLY: list user accounts with roles and status. User management is done by the user in Settings.",
    "get_audit_trail": 'READ ONLY: view the append-only audit log. JSON fields: {"limit": int (optional), "event_type": str (optional filter)}.',
    "delegate_to_agent": (
        "Delegate a task to a specialist agent and get their full answer back. "
        'JSON fields: {"agent": "research"|"engineering"|"regulatory"|"qms"|"operations"|"ir"|"executive_assistant", '
        '"instruction": str (a clear, self-contained task brief — include all needed context)}. '
        "Use for deep work in a specialist's domain: web research, regulatory analysis, QMS questions, "
        "investor material, engineering review, operations data."
    ),
}

from services.agent.project_tools import TOOL_DOCS as _PROJECT_TOOL_DOCS  # noqa: E402
from services.agent.notes_tools import TOOL_DOCS as _NOTES_TOOL_DOCS  # noqa: E402
from services.agent.brain_tools import TOOL_DOCS as _BRAIN_TOOL_DOCS  # noqa: E402
from services.agent.pipeline_tools import TOOL_DOCS as _PIPELINE_TOOL_DOCS  # noqa: E402
from services.agent.finance_tools import TOOL_DOCS as _FINANCE_TOOL_DOCS  # noqa: E402
from services.agent.skills_tools import TOOL_DOCS as _SKILLS_TOOL_DOCS  # noqa: E402
from services.agent.truth_tools import TOOL_DOCS as _TRUTH_TOOL_DOCS  # noqa: E402

_TOOL_DOCS.update(_PROJECT_TOOL_DOCS)
_TOOL_DOCS.update(_NOTES_TOOL_DOCS)
_TOOL_DOCS.update(_BRAIN_TOOL_DOCS)
_TOOL_DOCS.update(_PIPELINE_TOOL_DOCS)
_TOOL_DOCS.update(_FINANCE_TOOL_DOCS)
_TOOL_DOCS.update(_SKILLS_TOOL_DOCS)
_TOOL_DOCS.update(_TRUTH_TOOL_DOCS)

# Same brand/feature pass as the v1 schemas: PMI wording → this brand's, and
# tools the brand does not ship are not offered to the v2 agents either.
from services.agent.tools import TOOL_EXECUTORS as _V1_EXECUTORS, brand_tool_text as _brand_text, erp_tool_name as _erp_name  # noqa: E402

_TOOL_DOCS = {
    _erp_name(name): _brand_text(doc)
    for name, doc in _TOOL_DOCS.items()
    if name in _V1_EXECUTORS or name == "delegate_to_agent"
}


def make_lc_tools(ctx) -> list:
    """
    Return a list of LangChain @tool-decorated callables, each pre-bound to ctx.
    Called once per agent invocation with the active ToolContext.
    """
    from services.agent.tools import dispatch_tool
    import asyncio

    tools = []
    for tool_name, doc in _TOOL_DOCS.items():
        # We need a closure to capture tool_name
        def _make(name: str, description: str):
            # NOTE: the parameter MUST NOT be called "args" — LangChain's schema
            # generation treats that as a reserved name and silently rewrites it
            # to "v__args" with type array, which broke every tool call (the
            # model could only ever send {"v__args": [...]}).
            @lc_tool(name, description=description)
            async def _tool(payload: str = "") -> str:
                """payload: a JSON object string with this tool's fields, e.g. '{"query": "..."}'."""
                import json
                raw = payload.strip() if isinstance(payload, str) else payload
                if isinstance(raw, dict):
                    parsed = raw
                elif raw and raw[0] in "{[":
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        parsed = {"input": raw}
                    if not isinstance(parsed, dict):
                        parsed = {"input": parsed}
                else:
                    parsed = {"input": raw} if raw else {}
                return await dispatch_tool(ctx, name, parsed)
            return _tool

        tools.append(_make(tool_name, doc))

    return tools
