"""Speech hints for voice chat: the words a general speech model gets wrong.

Product names, standards, acronyms and people's names are taken from the brand
and from the cached company context, and sent with each clip as phrases to
favour. Nothing here calls Google or Drive; it reads what is already cached.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from brand import get_brand

# Google accepts thousands; a few hundred short phrases is plenty and keeps
# each request small.
MAX_PHRASES = 300
_MAX_PHRASE_CHARS = 100

# In order of how badly a speech model mangles them.
_PATTERNS = (
    # Standards and regulations: ISO 14971, IEC 60601-1, 21 CFR 820
    re.compile(r"\b(?:ISO|IEC|EN|ASTM|ANSI|AAMI|UL|MIL-STD)(?:/[A-Z]+)*[ -]?\d[\w.:-]*\w"),
    re.compile(r"\b\d+ CFR(?: Part)? \d+(?:\.\d+)?"),
    # Clearance and form codes: 510(k), 513(g)
    re.compile(r"\b\d{2,}\([a-z]\)"),
    # Acronyms and all-caps names: VACTOR, FDA, QMS, R&D. Two letters (CA, PO)
    # are too easily heard in ordinary speech; longer than ten is an ID number.
    re.compile(r"\b[A-Z][A-Z0-9&]{1,8}[A-Z0-9]\b"),
    # Joined or hyphenated names: QuickBooks, In-Q-Tel
    re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b|\b[A-Z][A-Za-z]*(?:-[A-Z][A-Za-z]*)+\b"),
    # People and organisations: two or three capitalised words together
    re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+){1,2}\b"),
)


def _is_heading(line: str) -> bool:
    """A section label ("## Key People", "DEVICE CONTEXT:"), not something anyone says."""
    stripped = line.strip()
    if stripped.startswith("#"):
        return True
    return stripped.endswith(":") and stripped.isupper()


def extract_terms(text: str) -> list[str]:
    """Jargon found in *text*: most error-prone kinds first, no repeats."""
    body = "\n".join(line for line in text.splitlines() if not _is_heading(line))
    found: list[str] = []
    seen: set[str] = set()
    for pattern in _PATTERNS:
        for match in pattern.finditer(body):
            term = match.group(0).strip()
            if len(term) < 2 or len(term) > _MAX_PHRASE_CHARS or term.lower() in seen:
                continue
            seen.add(term.lower())
            found.append(term)
    return found


async def voice_phrases(db: AsyncSession) -> list[str]:
    """The phrases to send with a voice-chat clip, most important first."""
    from services.company_context import get_company_context_text

    brand = get_brand()
    product = brand.product
    names = [
        str(product.get("name") or ""),
        brand.assistant_name,
        brand.product_name,
        brand.company_short,
        brand.company_name,
    ]
    described = "\n".join(str(product.get(k) or "") for k in ("one_liner", "engineering_context"))
    phrases: list[str] = []
    seen: set[str] = set()
    for term in [*names, *extract_terms(described), *extract_terms(await get_company_context_text(db))]:
        term = term.strip()
        if term and term.lower() not in seen:
            seen.add(term.lower())
            phrases.append(term)
    return phrases[:MAX_PHRASES]
