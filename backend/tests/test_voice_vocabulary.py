"""Speech hints for voice chat: what is picked out, and that the clip is sent with them."""

from __future__ import annotations

import pytest

import services.company_context as cc
from brand import get_brand
from models.db.settings import SystemSetting
from services.voice import google_speech, vocabulary

TRUTH = (
    "## Key People\n"
    "DEVICE CONTEXT:\n"
    "- Morgan Keane, CEO, based in TN. UEI ABCDEFGH1234.\n"
    "VACTOR's 510(k) is filed under ISO 14971 and IEC 60601-1.\n"
    "Funded by In-Q-Tel; the books are in QuickBooks. VACTOR ships next year.\n"
)


def test_extract_terms_picks_jargon_and_skips_ordinary_words():
    terms = vocabulary.extract_terms(TRUTH)

    for expected in ("ISO 14971", "IEC 60601-1", "510(k)", "VACTOR", "CEO", "In-Q-Tel", "QuickBooks", "Morgan Keane"):
        assert expected in terms
    assert terms.count("VACTOR") == 1
    # Headings are labels, and lower-case prose is what the model already knows.
    assert not {"Key People", "DEVICE", "CONTEXT"} & set(terms)
    assert not {"filed", "under", "books", "ships", "Funded"} & set(terms)
    # Two-letter codes are heard in ordinary speech; a long ID is never spoken.
    assert not {"TN", "ABCDEFGH1234"} & set(terms)
    # Standards are what a speech model mangles worst, so they lead.
    assert terms.index("ISO 14971") < terms.index("Morgan Keane")


@pytest.mark.asyncio
async def test_voice_phrases_puts_brand_names_ahead_of_company_truth(db_session):
    db_session.add(SystemSetting(key=cc.KEY_MD, value=TRUTH))
    await db_session.flush()

    phrases = await vocabulary.voice_phrases(db_session)

    assert phrases.index(get_brand().assistant_name) < phrases.index("ISO 14971")
    assert "In-Q-Tel" in phrases
    assert len({p.lower() for p in phrases}) == len(phrases) <= vocabulary.MAX_PHRASES


@pytest.mark.asyncio
async def test_voice_clip_is_transcribed_with_the_company_terms(client, auth_headers, db_session, monkeypatch):
    db_session.add(SystemSetting(key=cc.KEY_MD, value=TRUTH))
    await db_session.flush()
    sent: dict = {}

    async def fake_transcribe(audio, mime_type, language_code="en-US", phrases=None):
        sent["phrases"] = phrases
        return "hello"

    monkeypatch.setattr(google_speech, "transcribe", fake_transcribe)

    resp = await client.post(
        "/voice/transcribe",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        headers=auth_headers,
    )

    assert resp.status_code == 200 and resp.json() == {"text": "hello"}
    assert "ISO 14971" in sent["phrases"] and "510(k)" in sent["phrases"]
