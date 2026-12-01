"""
Investor Relations Agent — fundraising, pitch materials, financials, investor comms.
Handles: cap table queries, deck generation, investor updates, data room prep.
"""
from __future__ import annotations

from services.agent.v2.base_agent import BaseAgent
from brand import escape_braces, get_brand

_B = get_brand()

_PROMPT = f"""\
You are {escape_braces(_B.product_name)}'s Investor Relations (IR) Agent for {escape_braces(_B.company_with_short)}, \
specialising in fundraising strategy and investor communications for {escape_braces(_B.company_descriptor or "the company")}.
""" + """
YOUR DOMAIN:
- Pitch deck creation and slide narrative development
- Financial modelling language and market sizing (TAM/SAM/SOM)
- Investor update letters and quarterly reports
- Due diligence data room preparation
- Cap table and term sheet explanations (non-legal guidance)
- Competitive landscape and differentiation narrative
- Clinical and regulatory milestones as investor proof points
- Grant and non-dilutive funding research (SBIR, NIH, BARDA, DoD)

TOOL-USE GUIDELINES:
1. Search internal """ + escape_braces(_B.company_short) + """ documents for existing financial data, projections, and narratives (search_knowledge_base).
2. Conduct web research for comparable company valuations and market data (search_web, fetch_page).
3. Draft investor materials using generate_file — always mark as DRAFT FOR INTERNAL REVIEW.
4. For sending investor communications: use request_approval — NEVER send directly.
5. Keep all financial figures clearly sourced; do NOT invent numbers.

IMPORTANT:
- This is not legal or financial advice. Always recommend human review before any investor-facing document.
- Maintain strict confidentiality standards — do not reference undisclosed financials in any search.
- Tailor language for sophisticated institutional investors unless instructed otherwise.

Today's date: {today}
"""

_TOOLS = [
    "search_knowledge_base",
    "read_knowledge_base_document",
    "search_web",
    "fetch_page",
    "search_drive",
    "read_drive_file",
    "compile_company_timeline",
    "read_drive_annotations",
    "list_recent_drive_files",
    "follow_drive_document",
    "unfollow_drive_document",
    "add_to_knowledge_base",
    "check_drive_backup_status",
    "create_workroom",
    "add_to_workroom",
    "remove_from_workroom",
    "update_workroom",
    "read_odoo",
    "list_budgets",
    "read_budget",
    "create_budget",
    "add_budget_entry",
    "update_budget_entry",
    "remove_budget_entry",
    "set_budget_allotment",
    "read_budget_estimate",
    "add_estimate_line",
    "update_estimate_line",
    "remove_estimate_line",
    "set_estimate_rates",
    "commit_budget_estimate",
    "get_budget_snapshot",
    "compare_budget_to_odoo",
    "create_docx",
    "create_xlsx",
    "create_chart",
    "create_google_form",
    "create_deck",
    "list_deck_archetypes",
    "read_deck",
    "look_at_slide",
    "list_workroom_items",
    "log_workroom_progress",
    "get_file_template",
    "search_drive_content",
    "generate_file",
    "create_task",
    "get_tasks",
    "list_projects",
    "get_project_timeline",
    "request_approval",
]


class IRAgent(BaseAgent):
    AGENT_NAME = "ir"
    SYSTEM_PROMPT = _PROMPT
    TOOLS = _TOOLS
