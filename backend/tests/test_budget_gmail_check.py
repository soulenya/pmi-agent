"""The per-budget inbox check for invoices.

It used to look at the last two days of mail and take the amount from the
email's text, so an invoice that arrived before a weekend, or whose email only
said "please find attached", was never offered. These hold it to reading the
attachment and to carrying on from wherever the last check stopped.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from models.db.assistant import AssistantSuggestion
from models.db.budget import Budget
from services import budget_folder_service as bfs
from services import google_service as gs


def _ago(**delta) -> int:
    return int((datetime.now(timezone.utc) - timedelta(**delta)).timestamp() * 1000)


def _email(msg_id: str, received_ms: int, *files: str, body: str = "Please find attached.", mime: str = "application/pdf") -> dict:
    return {
        "id": msg_id,
        "thread_id": f"t-{msg_id}",
        "received_ms": received_ms,
        "from": '"Acme Billing" <billing@acme.test>',
        "subject": "Your invoice",
        "body": body,
        "attachments": [
            {"filename": f, "mime_type": mime, "attachment_id": f"{msg_id}-{i}", "inline": False}
            for i, f in enumerate(files)
        ],
    }


class Inbox:
    """Gmail as the check sees it: a search that honours ``after:``, and a
    reader that says what each attachment holds."""

    def __init__(self, monkeypatch):
        self.emails: dict[str, dict] = {}
        self.queries: list[str] = []
        self.read: list[str] = []
        self.reader_down = False
        monkeypatch.setattr(gs, "get_credentials", lambda: object())
        monkeypatch.setattr(gs, "gmail_list_message_ids", self._list)
        monkeypatch.setattr(gs, "gmail_get_message", lambda mid: self.emails[mid])
        monkeypatch.setattr(gs, "gmail_get_attachment", lambda mid, aid: aid.encode())
        monkeypatch.setattr(bfs, "_get_text_smart", self._text)
        monkeypatch.setattr(bfs, "_llm_extract", self._extract)

    def add(self, *emails: dict) -> None:
        self.emails.update({e["id"]: e for e in emails})

    def _list(self, query: str, max_results: int = 200) -> list[dict]:
        self.queries.append(query)
        after = int(re.match(r"after:(\d+) ", query).group(1)) * 1000
        hits = [e for e in self.emails.values() if e["received_ms"] > after]
        hits.sort(key=lambda e: e["received_ms"], reverse=True)
        return [{"id": e["id"], "thread_id": e["thread_id"]} for e in hits]

    async def _text(self, db, data: bytes, name: str, mime: str) -> str:
        self.read.append(name)
        return f"text of {name}"

    async def _extract(self, db, text, categories, *, strict=False) -> dict:
        if self.reader_down:
            raise bfs._ReaderUnavailable("model unreachable")
        return {"vendor": "Acme", "date": "2026-11-19", "amount": 1250.5, "category": "Legal"}


@pytest.fixture
def inbox(monkeypatch) -> Inbox:
    return Inbox(monkeypatch)


@pytest.fixture
async def budget(db_session, test_user) -> Budget:
    b = Budget(user_id=test_user.id, title="CLIN 001", drive_file_id="sheet-1")
    db_session.add(b)
    await db_session.flush()
    return b


async def _suggested(db_session, budget) -> list[AssistantSuggestion]:
    return list(
        (
            await db_session.execute(
                select(AssistantSuggestion)
                .where(
                    AssistantSuggestion.user_id == budget.user_id,
                    AssistantSuggestion.kind == "gmail_invoice",
                )
                .order_by(AssistantSuggestion.source_id)
            )
        ).scalars()
    )


async def test_the_amount_is_read_off_the_attachment(db_session, budget, inbox):
    """No figure in the email and no invoice folder: this was passed over."""
    inbox.add(_email("m1", _ago(hours=5), "Invoice_1004775.pdf"))

    result = await bfs.gmail_check_budget(db_session, budget)

    assert result == {"suggested": 1, "more": False, "unread": False}
    [s] = await _suggested(db_session, budget)
    assert s.payload["entry"]["amount"] == 1250.5
    assert s.payload["entry"]["date"] == "2026-11-19"
    assert s.payload["entry"]["category"] == "Legal"
    assert s.payload["attachment_filename"] == "Invoice_1004775.pdf"


async def test_a_check_takes_up_where_the_last_one_stopped(db_session, budget, inbox):
    """Days away from the app must not put the mail of those days out of reach."""
    inbox.add(_email("m1", _ago(days=9), "old.pdf"))
    await bfs.gmail_check_budget(db_session, budget)
    first_from = int(re.match(r"after:(\d+) ", inbox.queries[0]).group(1))
    assert abs(first_from - _ago(days=30) / 1000) < 60

    inbox.add(_email("m2", _ago(minutes=5), "new.pdf"))
    result = await bfs.gmail_check_budget(db_session, budget)

    second_from = int(re.match(r"after:(\d+) ", inbox.queries[1]).group(1))
    assert abs(second_from - _ago(hours=1) / 1000) < 60
    assert result["suggested"] == 1
    assert inbox.read == ["old.pdf", "new.pdf"]


async def test_every_attachment_is_considered_whatever_type_it_claims(db_session, budget, inbox):
    """Two used to be the limit, and a PDF sent as a generic file was ignored."""
    email = _email("m1", _ago(hours=2), "a.pdf", "b.pdf", "c.pdf")
    email["attachments"][2]["mime_type"] = "application/octet-stream"
    email["attachments"].append(
        {"filename": "image001.png", "mime_type": "image/png", "attachment_id": "sig", "inline": True}
    )
    inbox.add(email)

    result = await bfs.gmail_check_budget(db_session, budget)

    assert result["suggested"] == 3
    assert inbox.read == ["a.pdf", "b.pdf", "c.pdf"]


async def test_an_email_that_cannot_be_read_waits_for_the_next_check(db_session, budget, inbox):
    """A model outage is not the same as "no invoice here"."""
    inbox.add(_email("m1", _ago(hours=6), "first.pdf"), _email("m2", _ago(hours=3), "second.pdf"))
    inbox.reader_down = True

    result = await bfs.gmail_check_budget(db_session, budget)
    assert result == {"suggested": 0, "more": False, "unread": True}

    inbox.reader_down = False
    result = await bfs.gmail_check_budget(db_session, budget)
    assert result == {"suggested": 2, "more": False, "unread": False}


async def test_an_email_that_never_reads_does_not_hold_up_the_rest(db_session, budget, inbox):
    inbox.add(_email("m1", _ago(hours=6), "broken.pdf"))
    inbox.reader_down = True
    stops = [(await bfs.gmail_check_budget(db_session, budget))["unread"] for _ in range(3)]
    assert stops == [True, True, False]

    inbox.reader_down = False
    inbox.add(_email("m2", _ago(minutes=2), "next.pdf"))
    assert (await bfs.gmail_check_budget(db_session, budget))["suggested"] == 1


async def test_a_check_that_reaches_its_limit_is_finished_by_the_next(db_session, budget, inbox):
    inbox.add(*[_email(f"m{i}", _ago(hours=10 - i), f"inv{i}.pdf") for i in range(1, 4)])

    first = await bfs.gmail_check_budget(db_session, budget, max_reads=2)
    assert first == {"suggested": 2, "more": True, "unread": False}

    second = await bfs.gmail_check_budget(db_session, budget, max_reads=2)
    assert second == {"suggested": 1, "more": False, "unread": False}
    assert inbox.read == ["inv1.pdf", "inv2.pdf", "inv3.pdf"]


async def test_the_figure_in_the_email_stands_in_for_one_attachment_only(
    db_session, budget, inbox, monkeypatch
):
    """Two PDFs with no total of their own are not two invoices for $400."""
    inbox.add(_email("m1", _ago(hours=1), "scan.pdf", "terms.pdf", body="Amount due: $400.00"))

    async def nothing(db, text, categories, *, strict=False):
        return {}

    monkeypatch.setattr(bfs, "_llm_extract", nothing)

    assert (await bfs.gmail_check_budget(db_session, budget))["suggested"] == 1
    [s] = await _suggested(db_session, budget)
    assert s.payload["entry"]["amount"] == 400.0
