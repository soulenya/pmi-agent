"""Voice-chat transcription: the speech hints, and which Google model gets the clip."""

from __future__ import annotations

import pytest

import services.company_context as cc
from brand import get_brand
from models.db.settings import SystemSetting
from services.voice import gcs_stt, google_speech, vocabulary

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

    async def fake_transcribe(audio, mime_type, language_code="en-US", phrases=None, model=None):
        sent["phrases"] = phrases
        sent["model"] = model
        return "hello"

    monkeypatch.setattr(google_speech, "transcribe", fake_transcribe)

    resp = await client.post(
        "/voice/transcribe",
        files={"file": ("clip.webm", b"audio", "audio/webm")},
        headers=auth_headers,
    )

    assert resp.status_code == 200 and resp.json() == {"text": "hello"}
    assert "ISO 14971" in sent["phrases"] and "510(k)" in sent["phrases"]
    assert sent["model"] == "chirp_3"


class _V1Reply:
    status_code = 200

    def json(self):
        return {"results": [{"alternatives": [{"transcript": "from the default model"}]}]}


class _V1Client:
    def __init__(self):
        self.calls = 0

    async def post(self, *_args, **_kwargs):
        self.calls += 1
        return _V1Reply()


@pytest.mark.asyncio
async def test_requested_model_is_used_when_v2_is_set_up(monkeypatch):
    asked: dict = {}

    async def fake_short(audio, mime_type=None, phrases=None, model="latest_short"):
        asked.update(mime=mime_type, phrases=phrases, model=model)
        return "from chirp"

    v1 = _V1Client()
    monkeypatch.setattr(google_speech, "_v2_retry_at", 0.0)
    monkeypatch.setattr(gcs_stt, "is_configured", lambda: True)
    monkeypatch.setattr(gcs_stt, "transcribe_short", fake_short)
    monkeypatch.setattr(google_speech, "_client", lambda: v1)

    text = await google_speech.transcribe(b"audio", "audio/webm;codecs=opus", phrases=["VACTOR"], model="chirp_3")

    assert text == "from chirp"
    assert asked == {"mime": "audio/webm", "phrases": ["VACTOR"], "model": "chirp_3"}
    assert v1.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("v2_ready", [False, True])
async def test_clip_falls_back_to_the_default_model(monkeypatch, v2_ready):
    """No v2 credentials, or a model the region does not have: the turn still gets
    its text, and the clips after it do not wait on the same failure."""
    attempts = 0

    async def failing_short(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise gcs_stt.SttError("recognize failed — HTTP 400: model not available")

    v1 = _V1Client()
    monkeypatch.setattr(google_speech, "_v2_retry_at", 0.0)
    monkeypatch.setattr(gcs_stt, "is_configured", lambda: v2_ready)
    monkeypatch.setattr(gcs_stt, "transcribe_short", failing_short)
    monkeypatch.setattr(google_speech, "_client", lambda: v1)
    monkeypatch.setattr(google_speech, "_api_key", lambda: "key")

    first = await google_speech.transcribe(b"audio", "audio/webm", model="chirp_3")
    second = await google_speech.transcribe(b"audio", "audio/webm", model="chirp_3")

    assert first == second == "from the default model"
    assert v1.calls == 2
    assert attempts == (1 if v2_ready else 0)
