"""What a learned skill is allowed to do, worked out from what it says it does.

A skill does not choose its scope. It lists the tools its procedure calls, any
tool named in its text is added to that list, and the scope is the widest
thing on it:

* routine: reads, searches and drafts that stay on this side of an approval.
* consequential: anything that sends, moves, changes or ingests.
* regulatory: anything written by the regulatory or quality agents, or that
  names the FDA, a federal rule, or an ISO standard (and the two other bodies
  of rules the company works to, EU MDR and IEC 60601). General words such as
  "compliance" or "SOP" do not make a skill regulatory.

A regulatory skill is advisory: it may look things up and suggest references
or solutions, and may not create, edit or change a document.

A tool nobody has classified counts as consequential.
"""

from __future__ import annotations

import re

ROUTINE = "routine"
CONSEQUENTIAL = "consequential"
REGULATORY = "regulatory"
_RANK = {ROUTINE: 0, CONSEQUENTIAL: 1, REGULATORY: 2}

# Tools named like this only read.
_READ_PREFIXES = ("search_", "read_", "list_", "get_", "look_at_", "compile_", "check_", "fetch_")
# Not named like a read, but nothing leaves, moves or is ingested: a private
# note, a draft that still needs approval to send, a file in Generated Files.
_ROUTINE_TOOLS = frozenset(
    {
        "extract_document",
        "save_note",
        "create_email_draft",
        "generate_file",
        "compare_budget_to_odoo",
        "compare_budget_to_erp",
        "view_skill",
        "save_skill",
        "propose_truth_change",
        "audit_company_truth",
        "submit_truth_audit",
    }
)

_REGULATORY_AGENTS = frozenset({"regulatory", "qms"})
_REGULATORY_TOOLS = frozenset({"get_regulatory_status"})
# FDA, federal and ISO only (Morgan, 2026-12-08): "SOP", "compliance" and the
# like are used far too widely to mean regulatory work. ISO 8601 is a date format.
_REGULATORY_WORDS = re.compile(
    r"\b(?:"
    r"fda|food and drug administration|510\s*\(?k\)?|"
    r"federal|cfr|"
    r"iso(?![\s-]?8601)|"
    r"eu[\s-]?mdr|iec[\s-]?60601"
    r")\b",
    re.IGNORECASE,
)

# Tools that create, edit, convert, copy, upload, file or delete a document.
# A regulatory skill may use none of them: it suggests, a person changes.
DOCUMENT_TOOLS = frozenset(
    {
        "request_drive_edit_permission",
        "edit_drive_file",
        "convert_drive_file",
        "copy_drive_file",
        "upload_to_drive",
        "generate_file",
        "create_docx",
        "create_xlsx",
        "create_deck",
        "create_chart",
        "create_google_form",
        "add_to_knowledge_base",
        "request_kb_deletion",
        "manage_knowledge_base",
        "manage_generated_file",
        "file_invoice_from_email",
    }
)


def rank(scope: str) -> int:
    return _RANK.get(scope, _RANK[CONSEQUENTIAL])


def tool_class(name: str) -> str:
    """routine or consequential, for one tool."""
    if name in _ROUTINE_TOOLS or name.startswith(_READ_PREFIXES):
        return ROUTINE
    return CONSEQUENTIAL


def tools_named_in(text: str, known_tools) -> list[str]:
    """Known tool names that appear in a skill's text, so none goes undeclared."""
    words = set(re.findall(r"[a-z][a-z0-9_]{3,}", (text or "").lower()))
    return sorted(name for name in known_tools if name in words)


def is_regulatory(*, agent: str, text: str, tools) -> bool:
    return (
        (agent or "").strip().lower() in _REGULATORY_AGENTS
        or any(t in _REGULATORY_TOOLS for t in tools)
        or bool(_REGULATORY_WORDS.search(text or ""))
    )


def compute_scope(*, tools, text: str, agent: str) -> str:
    if is_regulatory(agent=agent, text=text, tools=tools):
        return REGULATORY
    if any(tool_class(t) == CONSEQUENTIAL for t in tools):
        return CONSEQUENTIAL
    return ROUTINE


# What a reviewer confirms before a regulatory skill may be used.
REVIEW_CHECKLIST: tuple[tuple[str, str], ...] = (
    ("matches_controlled_source", "The procedure matches the current approved SOP or standard it relies on."),
    ("no_regulatory_decision", "It makes no regulatory claim or decision itself: a person decides."),
    ("sources_named_and_current", "Every source it relies on is named, and is the current revision."),
    ("changes_no_document", "It only looks things up and suggests references or solutions: it creates, edits or changes no document."),
    ("scope_no_wider_than_needed", "Its tools and scope are no wider than the task needs."),
)
