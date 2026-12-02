"""
Google Workspace integration service.

Handles OAuth token lifecycle and provides read methods for
Gmail, Drive, Calendar, and Contacts plus write methods
(used only after explicit user approval via the proposals API).
"""
from __future__ import annotations

import base64
import email.mime.text
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from config import settings

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    # Editing a file the user already owns needs the broad Drive scope:
    # drive.file only ever covers files this app itself created. Which files
    # Gerry may actually write to is gated per file in drive_edit_grants.
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/documents",
    # Reading and editing decks. Like Docs, which deck Gerry may write to is
    # gated per file in drive_edit_grants rather than by the scope.
    "https://www.googleapis.com/auth/presentations",
    # Creating Google Forms (surveys, questionnaires, sign-up sheets).
    # forms.body covers create/edit of the form itself, not its responses.
    "https://www.googleapis.com/auth/forms.body",
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]

_BACKEND = Path(__file__).parent.parent
CREDS_FILE = _BACKEND / "google_credentials.json"
TOKEN_FILE  = _BACKEND / "google_token.json"

logger = logging.getLogger(__name__)

_auth_status: str = "disconnected"
_auth_lock = threading.Lock()


class _Headers(dict):
    """Message headers keyed case-insensitively. Gmail hands back header names
    as the sender wrote them — Exchange writes "CC", some clients "cc" — and a
    plain dict lookup for "Cc" silently lost every recipient on those mails."""

    def __init__(self, raw: list[dict] | None):
        super().__init__()
        for h in raw or []:
            name = str(h.get("name", "")).lower()
            # Keep the first occurrence; duplicates are rare and the first is canonical.
            if name and name not in self:
                self[name] = h.get("value", "")

    def get(self, key, default=""):  # type: ignore[override]
        return super().get(str(key).lower(), default)

    def __getitem__(self, key):
        return super().__getitem__(str(key).lower())

    def __contains__(self, key):  # type: ignore[override]
        return super().__contains__(str(key).lower())


def _headers_of(payload: dict) -> _Headers:
    return _Headers((payload or {}).get("headers", []))


def clean_address_list(raw: str | None) -> str:
    """Normalise a To/Cc/Bcc string to ``Name <addr>, addr2`` with every
    entry carrying a real address.

    Display names may contain commas (``"Hoefer, Matthew" <m@x.mil>``), so a
    naive split on commas produced fragments like ``"Hoefer`` that Gmail
    rejected with "Invalid Cc header". ``email.utils.getaddresses`` is
    quote-aware; anything left without an ``@`` is dropped.
    """
    from email.utils import formataddr, getaddresses

    if not raw or not raw.strip():
        return ""
    out: list[str] = []
    seen: set[str] = set()
    for name, addr in getaddresses([raw.replace(";", ",")]):
        addr = (addr or "").strip().strip('"').strip()
        if "@" not in addr or addr.lower() in seen:
            continue
        seen.add(addr.lower())
        name = (name or "").strip().strip('"').strip()
        out.append(formataddr((name, addr)) if name else addr)
    # Unbalanced quotes (the broken strings this exists for) make the RFC
    # parser give up on whole stretches; recover any address it skipped, bare.
    import re as _re

    for m in _re.finditer(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", raw):
        addr = m.group(0)
        if addr.lower() not in seen:
            seen.add(addr.lower())
            out.append(addr)
    return ", ".join(out)


# ── credential helpers ────────────────────────────────────────────────────

def _log_refresh_failure(exc: Exception) -> None:
    """Token refresh failures were silently swallowed, which made the field
    problem ('Workspace disconnects between sessions') undiagnosable. Leave a
    breadcrumb the feedback diagnostics bundle picks up."""
    try:
        log_dir = _BACKEND / "logs"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "google_refresh.log", "a", encoding="utf-8") as f:
            f.write(
                f"{datetime.now(timezone.utc).isoformat()} REFRESH FAILED: "
                f"{type(exc).__name__}: {exc}\n"
            )
    except Exception:
        pass


def get_credentials():
    """Return valid Credentials or None."""
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    if settings.hub_mode:
        # Shared server: this request's user, or nobody. Never the token file,
        # which on a hub would be one identity borrowed by everyone.
        from services import google_user_creds

        return google_user_creds.credentials_for_current_user()

    if not TOKEN_FILE.exists():
        return None
    # Load with the token's OWN granted scopes (scopes=None). Forcing the
    # current SCOPES list here made EVERY refresh fail with "Not all requested
    # scopes were granted" whenever the stored grant was narrower than the
    # app's list — granular consent checkboxes, or tokens issued by an older
    # build before a scope was added. That was the field cause of "Workspace
    # disconnects between sessions": access tokens live one hour, so the
    # session worked, then the next launch's refresh failed silently. A
    # refresh can never widen a grant anyway; a genuinely missing scope now
    # surfaces as a 403 on the specific call, fixed by reconnecting.
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN_FILE.write_text(creds.to_json())
        except Exception as exc:  # noqa: BLE001 — log, then report disconnected
            _log_refresh_failure(exc)
            return None
    return creds if (creds and creds.valid) else None


def granted_scopes() -> set[str]:
    """Scopes the stored token actually carries (empty when disconnected).

    A token issued before a scope was added keeps its narrower grant forever —
    refreshing never widens it — so callers that need write access must check
    this rather than assume SCOPES was granted.
    """
    import json

    if settings.hub_mode:
        from services import google_user_creds

        return google_user_creds.granted_scopes_for_current_user()

    if not TOKEN_FILE.exists():
        return set()
    try:
        return set(json.loads(TOKEN_FILE.read_text()).get("scopes") or [])
    except Exception:  # noqa: BLE001 — a malformed token is simply no scopes
        return set()


def get_status() -> dict:
    if settings.hub_mode:
        from services import google_user_creds

        if google_user_creds.credentials_for_current_user():
            return {
                "connected": True,
                "status": "connected",
                "email": google_user_creds.cached_email(),
            }
        return {
            "connected": False,
            "status": "disconnected",
            "configured": google_user_creds.is_configured(),
        }

    creds = get_credentials()
    if creds:
        import json
        token_data = json.loads(TOKEN_FILE.read_text())
        return {
            "connected": True,
            "status": "connected",
            "email": token_data.get("id_token", {}) if isinstance(token_data.get("id_token"), dict) else "",
        }
    with _auth_lock:
        status = _auth_status
    result: dict = {"connected": False, "status": status}
    if status.startswith("error:"):
        result["error"] = status[6:]
    return result


def start_auth_flow() -> None:
    """Kick off InstalledAppFlow in a background thread — opens browser automatically."""
    global _auth_status
    with _auth_lock:
        if _auth_status == "pending":
            return
        _auth_status = "pending"

    _LOG_FILE = _BACKEND / "logs" / "google_auth.log"

    def _log(msg: str) -> None:
        try:
            _LOG_FILE.parent.mkdir(exist_ok=True)
            import datetime as _dt
            with open(_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"{_dt.datetime.now()}: {msg}\n")
        except Exception:
            pass

    def _open_url(url: str, *a, **kw) -> bool:
        """Open a URL from a no-console process using platform-specific fallbacks."""
        _log(f"Opening URL (first 80 chars): {url[:80]}")
        import sys as _sys
        if _sys.platform == "darwin":
            # macOS: hand the URL to the default browser via `open`.
            try:
                import subprocess as _sp
                _sp.Popen(["open", url])
                _log("Browser opened via open")
                return True
            except Exception as e:
                _log(f"open failed: {e}")
            try:
                import webbrowser as _wb
                if _wb.open(url):
                    _log("Browser opened via webbrowser")
                    return True
            except Exception as e:
                _log(f"webbrowser failed: {e}")
            _log("All browser-open attempts failed")
            return False
        # 1. os.startfile — passes URL to Windows shell (default browser handler)
        try:
            import os as _os2
            _os2.startfile(url)
            _log("Browser opened via os.startfile")
            return True
        except Exception as e:
            _log(f"os.startfile failed: {e}")
        # 2. cmd /c start — explicit shell command, always works on Windows
        try:
            import subprocess as _sp
            _sp.Popen(
                ["cmd", "/c", "start", "", url],
                creationflags=_sp.CREATE_NO_WINDOW,
                shell=False,
            )
            _log("Browser opened via cmd /c start")
            return True
        except Exception as e:
            _log(f"cmd /c start failed: {e}")
        # 3. rundll32 — last resort
        try:
            import subprocess as _sp
            _sp.Popen(
                ["rundll32", "url.dll,FileProtocolHandler", url],
                creationflags=_sp.CREATE_NO_WINDOW,
            )
            _log("Browser opened via rundll32")
            return True
        except Exception as e:
            _log(f"rundll32 failed: {e}")
        _log("All browser-open attempts failed")
        return False

    def _run() -> None:
        global _auth_status
        import traceback as _tb
        try:
            _log("Auth thread started")
            import webbrowser
            from google_auth_oauthlib.flow import InstalledAppFlow

            # Patch all webbrowser open variants so run_local_server uses our
            # reliable opener regardless of which method it calls internally.
            webbrowser.open = _open_url
            webbrowser.open_new = _open_url
            webbrowser.open_new_tab = _open_url
            _log("webbrowser patched")

            if not CREDS_FILE.exists():
                raise FileNotFoundError(f"google_credentials.json not found at {CREDS_FILE}")

            flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
            _log("Flow created, calling run_local_server...")
            # prompt='consent' forces Google to show ALL scopes every time,
            # bypassing the server-side consent cache from previous partial grants.
            creds = flow.run_local_server(port=0, open_browser=True, prompt="consent")
            _log("run_local_server returned — writing token")
            TOKEN_FILE.write_text(creds.to_json())
            with _auth_lock:
                _auth_status = "connected"
            _log("Auth complete — status = connected")
        except Exception as exc:
            err = str(exc)
            _log(f"EXCEPTION: {err}\n{_tb.format_exc()}")
            with _auth_lock:
                _auth_status = f"error:{err}"

    threading.Thread(target=_run, daemon=True).start()


def revoke() -> None:
    global _auth_status
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()
    with _auth_lock:
        _auth_status = "disconnected"


def _require_creds():
    creds = get_credentials()
    if not creds:
        raise RuntimeError("Google account not connected. Please authenticate first.")
    return creds


def _build(service: str, version: str):
    from googleapiclient.discovery import build
    return build(service, version, credentials=_require_creds())


# ── Gmail ─────────────────────────────────────────────────────────────────

def gmail_search(query: str, max_results: int = 10) -> list[dict]:
    svc = _build("gmail", "v1")
    resp = svc.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    msgs = resp.get("messages", [])
    out = []
    for m in msgs:
        detail = svc.users().messages().get(
            userId="me", id=m["id"], format="metadata",
            metadataHeaders=["From", "To", "Cc", "Subject", "Date"],
        ).execute()
        headers = _headers_of(detail.get("payload", {}))
        out.append({
            "id": m["id"],
            "thread_id": detail.get("threadId", "") or m.get("threadId", ""),
            "from": headers.get("From", ""),
            "to": headers.get("To", ""),
            "cc": headers.get("Cc", ""),
            "subject": headers.get("Subject", ""),
            "date": headers.get("Date", ""),
            "snippet": detail.get("snippet", ""),
        })
    return out


def gmail_list_message_ids(query: str, max_results: int = 200) -> list[dict]:
    """Every message matching ``query``, newest first, as ``{id, thread_id}``.

    Ids only, so a wide search costs one call per hundred messages rather
    than one per message as ``gmail_search`` does.
    """
    svc = _build("gmail", "v1")
    out: list[dict] = []
    token = None
    while len(out) < max_results:
        resp = svc.users().messages().list(
            userId="me", q=query, maxResults=min(100, max_results - len(out)), pageToken=token,
        ).execute()
        out += [
            {"id": m["id"], "thread_id": m.get("threadId", "")}
            for m in resp.get("messages", [])
        ]
        token = resp.get("nextPageToken")
        if not token:
            break
    return out


def gmail_get_message(message_id: str) -> dict:
    svc = _build("gmail", "v1")
    m = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
    headers = _headers_of(m.get("payload", {}))
    payload = m.get("payload", {})
    return {
        "id": message_id,
        "thread_id": m.get("threadId", ""),
        # When Gmail received it, which is what a search's ``after:`` compares.
        "received_ms": int(m.get("internalDate") or 0),
        "from": headers.get("From", ""),
        "to": headers.get("To", ""),
        "cc": headers.get("Cc", ""),
        "subject": headers.get("Subject", ""),
        "date": headers.get("Date", ""),
        "body": _extract_body(payload),
        # Metadata only (no bytes): what is attached, and which of those are
        # merely inline signature images.
        "attachments": _list_attachments(payload),
    }


def gmail_list_drafts(max_results: int = 20) -> list[dict]:
    """List Gmail DRAFTS (unsent) — closes the draft→send blind spot."""
    svc = _build("gmail", "v1")
    resp = svc.users().drafts().list(userId="me", maxResults=max_results).execute()
    out = []
    for d in resp.get("drafts", []):
        msg_id = (d.get("message") or {}).get("id", "")
        item = {"draft_id": d.get("id", ""), "message_id": msg_id,
                "to": "", "subject": "", "date": "", "snippet": ""}
        if msg_id:
            detail = svc.users().messages().get(
                userId="me", id=msg_id, format="metadata",
                metadataHeaders=["To", "Subject", "Date"],
            ).execute()
            headers = _headers_of(detail.get("payload", {}))
            item.update(
                to=headers.get("To", ""),
                subject=headers.get("Subject", ""),
                date=headers.get("Date", ""),
                snippet=detail.get("snippet", ""),
            )
        out.append(item)
    return out


def gmail_get_draft(draft_id: str) -> dict:
    """Read one Gmail draft's full content (unsent)."""
    svc = _build("gmail", "v1")
    d = svc.users().drafts().get(userId="me", id=draft_id, format="full").execute()
    m = d.get("message", {}) or {}
    headers = _headers_of(m.get("payload", {}))
    return {
        "draft_id": d.get("id", draft_id),
        "message_id": m.get("id", ""),
        "to": headers.get("To", ""),
        "cc": headers.get("Cc", ""),
        "subject": headers.get("Subject", ""),
        "date": headers.get("Date", ""),
        "body": _extract_body(m.get("payload", {})),
    }


def _extract_body(payload: dict) -> str:
    mime = payload.get("mimeType", "")
    if mime == "text/plain":
        data = payload.get("body", {}).get("data", "")
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
    if mime.startswith("multipart/"):
        for part in payload.get("parts", []):
            text = _extract_body(part)
            if text:
                return text
    return payload.get("snippet", "")


def _extract_bodies(payload: dict) -> tuple[str, str]:
    """Walk a message payload and return ``(plain_text, html)``.

    Either may be empty. HTML is the raw email HTML (rendered safely in a
    sandboxed iframe on the client).
    """
    text = ""
    html = ""

    def _walk(part: dict) -> None:
        nonlocal text, html
        mime = part.get("mimeType", "")
        data = (part.get("body", {}) or {}).get("data", "")
        if mime == "text/plain" and data and not text:
            text = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
        elif mime == "text/html" and data and not html:
            html = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
        for child in part.get("parts", []) or []:
            _walk(child)

    _walk(payload)
    return text, html


def gmail_send(
    to: str,
    subject: str,
    body: str,
    thread_id: str | None = None,
    reply_to_message_id: str | None = None,
    cc: str | None = None,
    bcc: str | None = None,
    attachments: list[dict] | None = None,
) -> dict:
    """Send a Gmail message.

    When ``reply_to_message_id`` is given, the original message's RFC
    ``Message-ID`` / ``References`` headers are looked up and set as
    ``In-Reply-To`` / ``References`` so the reply threads correctly. When
    ``thread_id`` is given the message is attached to that Gmail thread.
    Threading is best-effort: the email still sends if header lookup fails.

    ``cc`` / ``bcc`` are optional comma-separated address strings. Each item of
    ``attachments`` is ``{filename, mime_type, data (bytes)}``; when any are
    present (or cc/bcc are set) a multipart message is built.
    """
    svc = _build("gmail", "v1")
    attachments = attachments or []
    if attachments:
        import email.mime.multipart
        import email.mime.base
        import email.mime.text as _mt
        from email import encoders as _encoders

        msg: Any = email.mime.multipart.MIMEMultipart()
        msg.attach(_mt.MIMEText(body))
        for att in attachments:
            raw_bytes = att.get("data") or b""
            mime_type = att.get("mime_type") or "application/octet-stream"
            maintype, _, subtype = mime_type.partition("/")
            part = email.mime.base.MIMEBase(maintype or "application", subtype or "octet-stream")
            part.set_payload(raw_bytes)
            _encoders.encode_base64(part)
            part.add_header(
                "Content-Disposition",
                "attachment",
                filename=att.get("filename") or "attachment",
            )
            msg.attach(part)
    else:
        import email.mime.text as _mt

        msg = _mt.MIMEText(body)
    msg["to"] = clean_address_list(to) or to
    msg["subject"] = subject
    cc = clean_address_list(cc)
    bcc = clean_address_list(bcc)
    if cc:
        msg["cc"] = cc
    if bcc:
        msg["bcc"] = bcc
    if reply_to_message_id:
        try:
            orig = (
                svc.users()
                .messages()
                .get(
                    userId="me",
                    id=reply_to_message_id,
                    format="metadata",
                    metadataHeaders=["Message-ID", "References"],
                )
                .execute()
            )
            headers = {
                h["name"].lower(): h["value"]
                for h in orig.get("payload", {}).get("headers", [])
            }
            orig_msg_id = headers.get("message-id", "")
            orig_refs = headers.get("references", "")
            if orig_msg_id:
                msg["In-Reply-To"] = orig_msg_id
                msg["References"] = (orig_refs + " " + orig_msg_id).strip()
        except Exception:
            pass  # threading is best-effort
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    send_body: dict = {"raw": raw}
    if thread_id:
        send_body["threadId"] = thread_id
    result = svc.users().messages().send(userId="me", body=send_body).execute()
    return {"message_id": result["id"], "status": "sent"}


def _list_attachments(payload: dict) -> list[dict]:
    """List file + inline-image attachments in a message payload (no bytes).

    Each item: ``{filename, mime_type, attachment_id, size, content_id,
    inline}``. Inline images (referenced from HTML via ``cid:``) are included
    so the client can resolve them; ``content_id`` is stripped of <> brackets.
    """
    out: list[dict] = []

    def _walk(part: dict) -> None:
        body = part.get("body", {}) or {}
        att_id = body.get("attachmentId")
        if not att_id:
            for child in part.get("parts", []) or []:
                _walk(child)
            return
        headers = {h["name"].lower(): h["value"] for h in part.get("headers", []) or []}
        content_id = (headers.get("content-id") or "").strip().strip("<>")
        disposition = headers.get("content-disposition", "")
        mime = part.get("mimeType", "")
        filename = part.get("filename") or ""
        inline = bool(content_id) or disposition.lower().startswith("inline")
        if not filename:
            # Inline image without a filename — synthesize one from the MIME type.
            ext = mime.split("/")[-1] if "/" in mime else "bin"
            filename = f"image.{ext}" if mime.startswith("image/") else f"attachment.{ext}"
        out.append({
            "filename": filename,
            "mime_type": mime,
            "attachment_id": att_id,
            "size": body.get("size", 0),
            "content_id": content_id,
            "inline": inline,
        })
        for child in part.get("parts", []) or []:
            _walk(child)

    _walk(payload)
    return out


def gmail_list_threads(query: str = "in:inbox", max_results: int = 25) -> list[dict]:
    """List threads as lightweight summaries for the Inbox view.

    Each item: ``{thread_id, subject, from, date, received_ms, snippet,
    message_count, unread}``. ``from``/``date``/``received_ms`` come from the
    newest message in the thread, and the list is ordered by ``received_ms``
    descending — Gmail's own order, so a reply on an old thread rises to the
    top. ``received_ms`` is Gmail's ``internalDate`` (when Gmail received the
    message), not the sender's ``Date`` header, which can be unparseable or
    hours out.
    """
    svc = _build("gmail", "v1")
    resp = svc.users().threads().list(
        userId="me", q=query, maxResults=max_results
    ).execute()
    out: list[dict] = []
    for t in resp.get("threads", []):
        detail = svc.users().threads().get(
            userId="me", id=t["id"], format="metadata",
            metadataHeaders=["From", "Subject", "Date"],
        ).execute()
        msgs = detail.get("messages", [])

        def _ms(m: dict) -> int:
            try:
                return int(m.get("internalDate") or 0)
            except (TypeError, ValueError):
                return 0

        first = msgs[0] if msgs else {}
        last = max(msgs, key=_ms) if msgs else {}
        first_h = _headers_of(first.get("payload", {}))
        last_h = _headers_of(last.get("payload", {}))
        labels: set[str] = set()
        for m in msgs:
            labels.update(m.get("labelIds", []) or [])
        out.append({
            "thread_id": t["id"],
            "subject": first_h.get("Subject", "") or last_h.get("Subject", ""),
            "from": last_h.get("From", ""),
            "date": last_h.get("Date", ""),
            "received_ms": _ms(last),
            "snippet": t.get("snippet", ""),
            "message_count": len(msgs),
            "unread": "UNREAD" in labels,
        })
    out.sort(key=lambda x: x["received_ms"], reverse=True)
    return out


def gmail_get_thread(thread_id: str) -> dict:
    """Return every message in a Gmail thread with bodies + attachment metadata.

    Shape: ``{thread_id, subject, messages: [{id, from, to, subject, date,
    body, attachments: [{filename, mime_type, attachment_id, size}]}]}``.
    Attachment *bytes* are not downloaded here — use ``gmail_get_attachments``
    at import time. Used by the "Add email thread to Knowledge Base" feature.
    """
    svc = _build("gmail", "v1")
    thread = svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
    messages: list[dict] = []
    subject = ""
    for m in thread.get("messages", []):
        payload = m.get("payload", {})
        headers = _headers_of(payload)
        if not subject:
            subject = headers.get("Subject", "")
        text, html = _extract_bodies(payload)
        messages.append({
            "id": m.get("id", ""),
            "from": headers.get("From", ""),
            "to": headers.get("To", ""),
            "cc": headers.get("Cc", ""),
            "subject": headers.get("Subject", ""),
            "date": headers.get("Date", ""),
            "body": text or _extract_body(payload),
            "body_html": html,
            # Per-message, so the reader can expand only what hasn't been read.
            "unread": "UNREAD" in (m.get("labelIds", []) or []),
            "attachments": _list_attachments(payload),
        })
    # Every address this account owns, so the UI can exclude them from
    # Reply-all. The profile address alone is not enough: mail addressed to a
    # send-as alias (the company-domain alias vs the primary
    # the admin's own address) was being Cc'd back to the user.
    own = gmail_own_addresses()
    me = own[0] if own else ""
    return {
        "thread_id": thread_id,
        "subject": subject,
        "me": me,
        "me_addresses": own,
        "messages": messages,
    }


def _split_addresses(header: str) -> list[str]:
    """Bare lowercase emails from a To/Cc header (names and brackets dropped).
    Quote-aware: a display name may itself contain a comma."""
    from email.utils import getaddresses

    out: list[str] = []
    for _name, addr in getaddresses([(header or "").replace(";", ",")]):
        addr = (addr or "").strip().lower()
        if "@" in addr and addr not in out:
            out.append(addr)
    return out


def reply_recipients(message: dict, own_addresses: list[str] | None = None) -> dict:
    """Who a reply and a reply-all to *message* go to, with the account's own
    addresses removed. ``{"to": str, "reply_all_to": str, "reply_all_cc": str,
    "others": [str]}`` — ``others`` is everyone a reply-all would add beyond the
    plain reply, which is what the UI uses to decide whether to ask."""
    own = {a.lower() for a in (own_addresses if own_addresses is not None else gmail_own_addresses())}
    sender = (_split_addresses(message.get("from", "")) or [""])[0]
    pool: list[str] = []
    for addr in _split_addresses(message.get("to", "")) + _split_addresses(message.get("cc", "")):
        if addr not in own and addr != sender and addr not in pool:
            pool.append(addr)
    # Replying to something you sent: address its recipients instead of yourself.
    recipients = pool if (sender in own or not sender) else [sender, *pool]
    return {
        "to": "" if sender in own else sender,
        "reply_all_to": recipients[0] if recipients else "",
        "reply_all_cc": ", ".join(recipients[1:]),
        "others": recipients[1:] if sender not in own else recipients,
    }


def gmail_trash_thread(thread_id: str) -> dict:
    """Move an entire thread to the Gmail Trash (recoverable for 30 days).

    Requires the ``gmail.modify`` scope. Returns ``{thread_id, status}``.
    """
    svc = _build("gmail", "v1")
    svc.users().threads().trash(userId="me", id=thread_id).execute()
    return {"thread_id": thread_id, "status": "trashed"}


def gmail_set_thread_unread(thread_id: str, unread: bool) -> dict:
    """Add or remove the UNREAD label across every message in a thread.

    Requires the ``gmail.modify`` scope. ``threads().modify`` applies the change
    to all messages at once, so re-reading an old thread doesn't leave earlier
    messages stuck unread.
    """
    svc = _build("gmail", "v1")
    body = {"addLabelIds": ["UNREAD"]} if unread else {"removeLabelIds": ["UNREAD"]}
    svc.users().threads().modify(userId="me", id=thread_id, body=body).execute()
    return {"thread_id": thread_id, "unread": unread}


def gmail_set_message_unread(message_id: str, unread: bool) -> dict:
    """Add or remove the UNREAD label on a single message."""
    svc = _build("gmail", "v1")
    body = {"addLabelIds": ["UNREAD"]} if unread else {"removeLabelIds": ["UNREAD"]}
    svc.users().messages().modify(userId="me", id=message_id, body=body).execute()
    return {"message_id": message_id, "unread": unread}


def gmail_forward(
    message_id: str,
    to: str,
    note: str = "",
    cc: str | None = None,
    bcc: str | None = None,
    include_attachments: bool = True,
) -> dict:
    """Forward an existing message, quoting it below an optional note.

    The original's attachments are re-downloaded and re-attached so the
    forwarded copy is complete — a forward that silently drops attachments is
    worse than no forward at all.
    """
    svc = _build("gmail", "v1")
    original = svc.users().messages().get(
        userId="me", id=message_id, format="full"
    ).execute()
    payload = original.get("payload", {})
    headers = _headers_of(payload)
    subject = headers.get("Subject", "") or "(no subject)"
    if not subject.lower().startswith("fwd:"):
        subject = f"Fwd: {subject}"

    text, _html = _extract_bodies(payload)
    quoted = text or _extract_body(payload)
    header_block = (
        "---------- Forwarded message ----------\n"
        f"From: {headers.get('From', '')}\n"
        f"Date: {headers.get('Date', '')}\n"
        f"Subject: {headers.get('Subject', '')}\n"
        f"To: {headers.get('To', '')}\n"
    )
    if headers.get("Cc"):
        header_block += f"Cc: {headers['Cc']}\n"
    body = f"{note}\n\n{header_block}\n{quoted}" if note.strip() else f"{header_block}\n{quoted}"

    attachments: list[dict] = []
    if include_attachments:
        for att in _list_attachments(payload):
            try:
                data = svc.users().messages().attachments().get(
                    userId="me", messageId=message_id, id=att["attachment_id"]
                ).execute()
                raw = base64.urlsafe_b64decode(data.get("data", ""))
                attachments.append({
                    "filename": att.get("filename") or "attachment",
                    "mime_type": att.get("mime_type") or "application/octet-stream",
                    "data": raw,
                })
            except Exception:
                logger.exception("Could not attach %s to forward", att.get("filename"))

    return gmail_send(
        to=to, subject=subject, body=body, cc=cc, bcc=bcc, attachments=attachments
    )


def gmail_profile_email() -> str:
    """Return the connected Gmail account's email address ('' on failure)."""
    try:
        svc = _build("gmail", "v1")
        return svc.users().getProfile(userId="me").execute().get("emailAddress", "")
    except Exception:
        return ""


_own_addresses_cache: tuple[float, list[str]] | None = None


def gmail_own_addresses() -> list[str]:
    """Every address the connected account sends as — profile email first.

    ``settings.sendAs.list`` is covered by the existing gmail.readonly scope,
    so no re-consent is needed. Cached for an hour; aliases rarely change.
    """
    global _own_addresses_cache
    now = time.time()
    if _own_addresses_cache and now - _own_addresses_cache[0] < 3600:
        return list(_own_addresses_cache[1])

    addresses: list[str] = []
    primary = gmail_profile_email()
    if primary:
        addresses.append(primary.lower())
    try:
        svc = _build("gmail", "v1")
        resp = svc.users().settings().sendAs().list(userId="me").execute()
        for sa in resp.get("sendAs", []):
            addr = (sa.get("sendAsEmail") or "").strip().lower()
            if addr and addr not in addresses:
                addresses.append(addr)
    except Exception:
        logger.exception("Could not list send-as aliases")

    if addresses:
        _own_addresses_cache = (now, addresses)
    return list(addresses)


def gmail_get_signature() -> str:
    """Return the HTML signature of the primary send-as address ('' if none).

    Reads ``users.settings.sendAs`` — covered by the existing gmail.readonly
    scope, so no re-consent is required. The ``sendAs.list`` response does not
    reliably populate the ``signature`` field, so we fall back to fetching each
    alias individually (primary first) with ``sendAs.get``.
    """
    svc = _build("gmail", "v1")
    resp = svc.users().settings().sendAs().list(userId="me").execute()
    send_as = resp.get("sendAs", [])

    # Primary alias first, then the rest.
    ordered = sorted(send_as, key=lambda sa: not sa.get("isPrimary"))

    # 1) Use any signature already present in the list response.
    for sa in ordered:
        if sa.get("signature"):
            return sa["signature"]

    # 2) list() often omits the signature — fetch each alias to retrieve it.
    for sa in ordered:
        addr = sa.get("sendAsEmail")
        if not addr:
            continue
        try:
            full = (
                svc.users()
                .settings()
                .sendAs()
                .get(userId="me", sendAsEmail=addr)
                .execute()
            )
        except Exception:
            continue
        if full.get("signature"):
            return full["signature"]

    return ""


def gmail_get_attachment(message_id: str, attachment_id: str) -> bytes:
    """Download the raw bytes of a single Gmail attachment."""
    svc = _build("gmail", "v1")
    att = (
        svc.users()
        .messages()
        .attachments()
        .get(userId="me", messageId=message_id, id=attachment_id)
        .execute()
    )
    data = att.get("data", "")
    return base64.urlsafe_b64decode(data + "==") if data else b""


def gmail_get_attachments(message_id: str) -> list[dict]:
    """Return downloadable file attachments for a Gmail message.

    Each item: ``{filename, mime_type, attachment_id, size, inline, data (bytes)}``.
    ``inline`` is True for parts embedded in the HTML body (a Content-ID or an
    inline Content-Disposition) — signature logos and pasted screenshots, not
    files someone attached on purpose. Parts without a filename are skipped.
    Used by the daily assistant scan to auto-import meeting-summary attachments
    into the Knowledge Base and by the per-budget Gmail invoice check.
    """
    svc = _build("gmail", "v1")
    msg = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
    out: list[dict] = []

    def _walk(part: dict) -> None:
        filename = part.get("filename") or ""
        body = part.get("body", {}) or {}
        att_id = body.get("attachmentId")
        if filename and att_id:
            headers = {
                (h.get("name") or "").lower(): h.get("value") or ""
                for h in part.get("headers", []) or []
            }
            inline = bool((headers.get("content-id") or "").strip()) or (
                headers.get("content-disposition", "").strip().lower().startswith("inline")
            )
            att = (
                svc.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id, id=att_id)
                .execute()
            )
            data = att.get("data", "")
            raw = base64.urlsafe_b64decode(data + "==") if data else b""
            out.append({
                "filename": filename,
                "mime_type": part.get("mimeType", ""),
                "attachment_id": att_id,
                "size": body.get("size", 0),
                "inline": inline,
                "data": raw,
            })
        for child in part.get("parts", []) or []:
            _walk(child)

    _walk(msg.get("payload", {}))
    return out



# ── Drive ─────────────────────────────────────────────────────────────────

def drive_search(query: str, max_results: int = 10) -> list[dict]:
    svc = _build("drive", "v3")
    resp = svc.files().list(
        q=f"fullText contains '{query}' and trashed=false",
        pageSize=max_results,
        fields="files(id,name,mimeType,modifiedTime,webViewLink,owners)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    return [
        {
            "id": f["id"],
            "name": f["name"],
            "type": f.get("mimeType", ""),
            "modified": f.get("modifiedTime", ""),
            "url": f.get("webViewLink", ""),
            "owner": (f.get("owners") or [{}])[0].get("displayName", ""),
        }
        for f in resp.get("files", [])
    ]


def drive_recent_files(max_results: int = 8) -> list[dict]:
    """The user's most recently modified Drive files (docs first, newest first)."""
    svc = _build("drive", "v3")
    resp = svc.files().list(
        q="trashed=false and mimeType != 'application/vnd.google-apps.folder'",
        orderBy="modifiedTime desc",
        pageSize=max_results,
        fields="files(id,name,mimeType,modifiedTime,webViewLink,owners)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    return [
        {
            "id": f["id"],
            "name": f["name"],
            "type": f.get("mimeType", ""),
            "modified": f.get("modifiedTime", ""),
            "url": f.get("webViewLink", ""),
            "owner": (f.get("owners") or [{}])[0].get("displayName", ""),
        }
        for f in resp.get("files", [])
    ]


def drive_upload_file(
    local_path: str,
    name: str | None = None,
    folder_id: str | None = None,
) -> dict:
    """Upload a local file to the user's Google Drive and return its metadata.

    Requires the ``drive.file`` scope (granted on connect). ``name`` overrides the
    Drive filename; ``folder_id`` places the file inside a folder. Returns
    ``{id, name, url}`` where ``url`` is the shareable webViewLink.
    """
    import mimetypes
    from googleapiclient.http import MediaFileUpload

    p = Path(local_path)
    if not p.is_file():
        raise RuntimeError(f"Local file not found: {local_path}")

    drive_name = name or p.name
    mime_type = mimetypes.guess_type(p.name)[0] or "application/octet-stream"

    metadata: dict[str, Any] = {"name": drive_name}
    if folder_id:
        metadata["parents"] = [folder_id]

    svc = _build("drive", "v3")
    media = MediaFileUpload(str(p), mimetype=mime_type, resumable=False)
    created = svc.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": created.get("id", ""),
        "name": created.get("name", drive_name),
        "url": created.get("webViewLink", ""),
    }


def drive_upload_bytes(
    data: bytes,
    name: str,
    mime_type: str | None = None,
    folder_id: str | None = None,
) -> dict:
    """Upload in-memory bytes to the user's Google Drive and return its metadata.

    ``folder_id`` places the file inside a folder (My Drive root when omitted).
    Returns ``{id, name, url}`` where ``url`` is the shareable webViewLink.
    """
    import io
    import mimetypes
    from googleapiclient.http import MediaIoBaseUpload

    mt = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    metadata: dict[str, Any] = {"name": name}
    if folder_id:
        metadata["parents"] = [folder_id]

    svc = _build("drive", "v3")
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mt, resumable=False)
    created = svc.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": created.get("id", ""),
        "name": created.get("name", name),
        "url": created.get("webViewLink", ""),
    }


# Office / text formats Google Drive can convert into native Workspace docs.
_WORKSPACE_IMPORT_MAP = {
    # → Google Docs
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        "application/vnd.google-apps.document",
    "application/msword": "application/vnd.google-apps.document",
    "application/rtf": "application/vnd.google-apps.document",
    "text/rtf": "application/vnd.google-apps.document",
    "application/vnd.oasis.opendocument.text": "application/vnd.google-apps.document",
    "text/plain": "application/vnd.google-apps.document",
    "text/html": "application/vnd.google-apps.document",
    # → Google Sheets
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        "application/vnd.google-apps.spreadsheet",
    "application/vnd.ms-excel": "application/vnd.google-apps.spreadsheet",
    "application/vnd.oasis.opendocument.spreadsheet": "application/vnd.google-apps.spreadsheet",
    "text/csv": "application/vnd.google-apps.spreadsheet",
    "text/tab-separated-values": "application/vnd.google-apps.spreadsheet",
    # → Google Slides
    "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        "application/vnd.google-apps.presentation",
    "application/vnd.ms-powerpoint": "application/vnd.google-apps.presentation",
    "application/vnd.oasis.opendocument.presentation": "application/vnd.google-apps.presentation",
}


def drive_import_attachment(
    data: bytes, name: str, source_mime: str | None = None, folder_id: str | None = None
) -> dict:
    """Upload bytes to Drive so they open in Google Workspace, and return the link.

    Office/text files (docx, xlsx, pptx, csv, txt, …) are converted into the
    matching native Google doc (Docs/Sheets/Slides) so they open in the Workspace
    editor. Non-convertible types (PDF, images, archives, …) are uploaded as-is
    and open in the Drive viewer. ``folder_id`` places the file in a folder
    (My Drive root when omitted). Requires the ``drive.file`` scope (granted on
    connect). Returns ``{id, name, url}`` where ``url`` is the webViewLink.
    """
    import io
    import mimetypes
    from googleapiclient.http import MediaIoBaseUpload

    src = (source_mime or mimetypes.guess_type(name)[0] or "application/octet-stream")
    src_key = src.split(";")[0].strip().lower()
    target = _WORKSPACE_IMPORT_MAP.get(src_key)

    metadata: dict[str, Any] = {"name": name}
    if target:
        metadata["mimeType"] = target
    if folder_id:
        metadata["parents"] = [folder_id]

    svc = _build("drive", "v3")
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype=src_key, resumable=False)
    created = svc.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": created.get("id", ""),
        "name": created.get("name", name),
        "url": created.get("webViewLink", ""),
    }


def drive_ocr_extract_text(data: bytes, name: str, source_mime: str | None = None) -> str:
    """OCR image/PDF bytes by converting them into a TEMPORARY Google Doc.

    The temp doc is app-created (rides the ``drive.file`` scope), its text is
    exported, and it is trashed immediately — nothing is left behind. Returns
    the extracted text ("" when Google couldn't OCR the content).
    """
    import io
    import mimetypes
    from googleapiclient.http import MediaIoBaseUpload

    src = (source_mime or mimetypes.guess_type(name)[0] or "application/octet-stream")
    svc = _build("drive", "v3")
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype=src.split(";")[0].strip(), resumable=False)
    created = svc.files().create(
        body={"name": f"[gerry-ocr-temp] {name}"[:200],
              "mimeType": "application/vnd.google-apps.document"},
        media_body=media,
        fields="id",
    ).execute()
    temp_id = created.get("id", "")
    if not temp_id:
        return ""
    try:
        raw = svc.files().export(fileId=temp_id, mimeType="text/plain").execute()
        return raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw or "")
    finally:
        try:
            svc.files().update(fileId=temp_id, body={"trashed": True}).execute()
        except Exception:  # noqa: BLE001 — a stray temp doc is cosmetic, not fatal
            logger.warning("Failed to trash OCR temp doc %s", temp_id)


def drive_find_file_matches(name: str, max_results: int = 25) -> list[dict]:
    """Find non-trashed Drive files whose name EXACTLY equals ``name``.

    Returns candidates with id, name, size (int|None), type, modified, url —
    newest first. Used to relink locally-uploaded Knowledge Base documents to
    their Drive original so they become update-trackable and shareable.
    """
    svc = _build("drive", "v3")
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    resp = svc.files().list(
        q=f"name = '{safe}' and trashed=false",
        pageSize=max_results,
        orderBy="modifiedTime desc",
        fields="files(id,name,size,mimeType,modifiedTime,webViewLink)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    out: list[dict] = []
    for f in resp.get("files", []):
        sz = f.get("size")
        out.append(
            {
                "id": f["id"],
                "name": f["name"],
                "size": int(sz) if sz is not None else None,
                "type": f.get("mimeType", ""),
                "modified": f.get("modifiedTime", ""),
                "url": f.get("webViewLink", ""),
            }
        )
    return out


def drive_search_by_name(name_contains: str, max_results: int = 25) -> list[dict]:
    """Find Drive files whose name contains ``name_contains`` (newest first).

    Used by the daily assistant scan to locate Gemini meeting-notes Docs, which
    Google names like ``"<Meeting> - <date> - Notes by Gemini"``.
    """
    svc = _build("drive", "v3")
    safe = name_contains.replace("\\", "\\\\").replace("'", "\\'")
    resp = svc.files().list(
        q=f"name contains '{safe}' and trashed=false",
        pageSize=max_results,
        orderBy="modifiedTime desc",
        fields="files(id,name,mimeType,modifiedTime,webViewLink,owners)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    return [
        {
            "id": f["id"],
            "name": f["name"],
            "type": f.get("mimeType", ""),
            "modified": f.get("modifiedTime", ""),
            "url": f.get("webViewLink", ""),
            "owner": (f.get("owners") or [{}])[0].get("displayName", ""),
        }
        for f in resp.get("files", [])
    ]


def drive_get_file_meta(file_id: str) -> dict:
    """Fetch minimal metadata for a Drive item: {id, name, mime_type}."""
    svc = _build("drive", "v3")
    meta = svc.files().get(
        fileId=file_id, fields="id,name,mimeType", supportsAllDrives=True
    ).execute()
    return {"id": meta.get("id", file_id), "name": meta.get("name", ""), "mime_type": meta.get("mimeType", "")}


def drive_list_folder(
    folder_id: str = "root",
    drive_id: str | None = None,
    max_results: int = 100,
) -> list[dict]:
    """List the direct children (files and folders) of a Drive folder, including shared drives.

    When ``drive_id`` is supplied the caller is navigating the ROOT of a shared
    drive.  The Google Drive API requires ``corpora='drive'`` + ``driveId`` in
    that case; the regular ``'{id}' in parents`` query returns nothing.
    """
    svc = _build("drive", "v3")

    # Shared-drive root: use corpora='drive' mode
    if drive_id:
        resp = svc.files().list(
            corpora="drive",
            driveId=drive_id,
            q=f"'{folder_id}' in parents and trashed=false",
            pageSize=max_results,
            orderBy="folder,name",
            fields="files(id,name,mimeType,modifiedTime,webViewLink)",
            includeItemsFromAllDrives=True,
            supportsAllDrives=True,
        ).execute()
    else:
        resp = svc.files().list(
            q=f"'{folder_id}' in parents and trashed=false",
            pageSize=max_results,
            orderBy="folder,name",
            fields="files(id,name,mimeType,modifiedTime,webViewLink)",
            includeItemsFromAllDrives=True,
            supportsAllDrives=True,
        ).execute()
    items = []
    for f in resp.get("files", []):
        mime = f.get("mimeType", "")
        is_folder = mime == "application/vnd.google-apps.folder"
        items.append({
            "id": f["id"],
            "name": f["name"],
            "type": "folder" if is_folder else mime,
            "modified": f.get("modifiedTime", ""),
            "url": f.get("webViewLink", ""),
        })
    return items


def drive_list_shared_drives(max_results: int = 20) -> list[dict]:
    """List all shared/team drives the user has access to."""
    svc = _build("drive", "v3")
    resp = svc.drives().list(
        pageSize=max_results,
        fields="drives(id,name)",
    ).execute()
    return [
        {"id": d["id"], "name": d["name"], "type": "shared_drive"}
        for d in resp.get("drives", [])
    ]


def drive_find_or_create_folder(name: str, parent_id: str | None = None) -> dict:
    """Find a folder by exact name (across all drives) or create it.

    ``parent_id`` scopes creation (a folder id, or a shared-drive id to create
    in that drive's root). Returns ``{id, name, url, created}``.
    """
    svc = _build("drive", "v3")
    safe = name.replace("'", "\\'")
    q = (
        f"name = '{safe}' and mimeType = 'application/vnd.google-apps.folder' "
        "and trashed = false"
    )
    resp = svc.files().list(
        q=q,
        pageSize=5,
        fields="files(id,name,webViewLink)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    files = resp.get("files", [])
    if files:
        f = files[0]
        return {"id": f["id"], "name": f["name"], "url": f.get("webViewLink", ""), "created": False}

    metadata: dict[str, Any] = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id:
        metadata["parents"] = [parent_id]
    created = svc.files().create(
        body=metadata,
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": created.get("id", ""),
        "name": created.get("name", name),
        "url": created.get("webViewLink", ""),
        "created": True,
    }


def drive_find_or_create_child_folder(name: str, parent_id: str) -> dict:
    """Find a folder named ``name`` directly inside ``parent_id`` or create it there.

    Unlike :func:`drive_find_or_create_folder` this never adopts a same-named
    folder elsewhere on Drive — the company layout must sit where the admin
    pointed. ``parent_id`` may be a folder id or a shared drive's id (its root).
    Returns ``{id, name, url, created}``.
    """
    svc = _build("drive", "v3")
    safe = name.replace("\\", "\\\\").replace("'", "\\'")
    resp = svc.files().list(
        q=(
            f"name = '{safe}' and '{parent_id}' in parents and "
            "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        ),
        pageSize=5,
        fields="files(id,name,webViewLink)",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        corpora="allDrives",
    ).execute()
    files = resp.get("files", [])
    if files:
        f = files[0]
        return {"id": f["id"], "name": f["name"], "url": f.get("webViewLink", ""), "created": False}
    created = svc.files().create(
        body={"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]},
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": created.get("id", ""),
        "name": created.get("name", name),
        "url": created.get("webViewLink", ""),
        "created": True,
    }


def drive_update_bytes(file_id: str, data: bytes, mime_type: str | None = None) -> dict:
    """Overwrite an existing Drive file's content in place, keeping its id.

    Returns ``{id, name, url}``. Raises googleapiclient HttpError on 404 so
    callers can fall back to creating a fresh file.
    """
    import io
    from googleapiclient.http import MediaIoBaseUpload

    svc = _build("drive", "v3")
    media = MediaIoBaseUpload(
        io.BytesIO(data),
        mimetype=mime_type or "application/octet-stream",
        resumable=False,
    )
    updated = svc.files().update(
        fileId=file_id,
        media_body=media,
        fields="id,name,webViewLink",
        supportsAllDrives=True,
    ).execute()
    return {
        "id": updated.get("id", file_id),
        "name": updated.get("name", ""),
        "url": updated.get("webViewLink", ""),
    }


def drive_get_content(file_id: str, max_chars: int | None = 10_000) -> dict:
    """Fetch a Drive file's text content.

    ``max_chars`` caps the returned ``content`` (None = full text). The result
    always reports ``total_chars`` (pre-cap length) and ``truncated`` so callers
    can surface an explicit marker instead of silently cutting mid-sentence.
    """
    svc = _build("drive", "v3")
    meta = svc.files().get(
        fileId=file_id,
        fields="id,name,mimeType,webViewLink,modifiedTime,lastModifyingUser(displayName)",
        supportsAllDrives=True,
    ).execute()
    mime = meta.get("mimeType", "")
    content = ""
    raw_file_bytes: bytes | None = None
    file_extension = ""

    export_map = {
        "application/vnd.google-apps.document":     "text/plain",
        "application/vnd.google-apps.spreadsheet":  "text/csv",
        "application/vnd.google-apps.presentation": "text/plain",
    }
    if mime in export_map:
        raw = svc.files().export(fileId=file_id, mimeType=export_map[mime]).execute()
        content = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
    elif mime.startswith("text/") or mime in ("application/json",):
        raw = svc.files().get_media(fileId=file_id).execute()
        content = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
    elif mime == "application/pdf":
        # Return the raw PDF bytes (for the import path to extract via PyMuPDF,
        # identical to uploads) and also extract text here with PyMuPDF for the
        # agent reader and update-sync. pypdf (used previously) silently returned
        # empty text on many PDFs, so Drive imports failed where the identical
        # uploaded file worked.
        raw_bytes = svc.files().get_media(fileId=file_id).execute()
        if isinstance(raw_bytes, bytes):
            raw_file_bytes = raw_bytes
            file_extension = ".pdf"
            try:
                import fitz  # PyMuPDF
                with fitz.open(stream=raw_bytes, filetype="pdf") as pdf:
                    content = "\n\n".join(
                        t for t in (page.get_text() for page in pdf) if t.strip()
                    )
            except Exception:
                content = ""
    elif mime in (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword",
    ):
        # Uploaded Word docs are NOT Google-native, so files().export() returns
        # 403 fileNotExportable. Return the raw bytes for the import path to parse
        # with python-docx (identical to the upload path) and also extract text
        # here for the agent reader and update-sync.
        raw_bytes = svc.files().get_media(fileId=file_id).execute()
        if isinstance(raw_bytes, bytes):
            raw_file_bytes = raw_bytes
            file_extension = ".docx"
            try:
                import io
                import docx
                document = docx.Document(io.BytesIO(raw_bytes))
                parts = [p.text for p in document.paragraphs if p.text.strip()]
                # Include table cell text, common in cover letters/forms.
                for table in document.tables:
                    for row in table.rows:
                        for cell in row.cells:
                            if cell.text.strip():
                                parts.append(cell.text)
                content = "\n".join(parts)
            except Exception:
                content = ""

    total_chars = len(content)
    was_truncated = max_chars is not None and total_chars > max_chars
    if was_truncated:
        content = content[:max_chars]

    return {
        "id": file_id,
        "name": meta.get("name", ""),
        "type": mime,
        "url": meta.get("webViewLink", ""),
        "modified": meta.get("modifiedTime", ""),
        "modified_by": (meta.get("lastModifyingUser") or {}).get("displayName", ""),
        "content": content,
        "truncated": was_truncated,
        "total_chars": total_chars,
        "raw_bytes": raw_file_bytes,
        "extension": file_extension,
    }


def drive_download_bytes(file_id: str) -> dict:
    """Download a Drive file's raw bytes for storage in the regulatory file store.

    Google-native files (Docs/Sheets/Slides) are exported to their Office
    equivalents (.docx/.xlsx/.pptx); everything else is downloaded as-is via
    get_media. Returns ``{name, mime_type, extension, content (bytes),
    modified, url}``. The returned ``name`` already carries the right extension.
    """
    svc = _build("drive", "v3")
    meta = svc.files().get(
        fileId=file_id,
        fields="id,name,mimeType,webViewLink,modifiedTime",
        supportsAllDrives=True,
    ).execute()
    mime = meta.get("mimeType", "")
    name = meta.get("name", "file")

    # Google-native → export to an Office format
    google_export = {
        "application/vnd.google-apps.document": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".docx",
        ),
        "application/vnd.google-apps.spreadsheet": (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xlsx",
        ),
        "application/vnd.google-apps.presentation": (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".pptx",
        ),
    }

    if mime in google_export:
        out_mime, ext = google_export[mime]
        raw = svc.files().export(fileId=file_id, mimeType=out_mime).execute()
        if not name.lower().endswith(ext):
            name = f"{name}{ext}"
        content = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
        result_mime = out_mime
    else:
        raw = svc.files().get_media(fileId=file_id).execute()
        content = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
        result_mime = mime
        ext = ""
        if "." in name:
            ext = name[name.rfind("."):]

    return {
        "name": name,
        "mime_type": result_mime,
        "extension": ext.lower(),
        "content": content,
        "modified": meta.get("modifiedTime", ""),
        "url": meta.get("webViewLink", ""),
    }


def drive_list_comments(file_id: str, max_results: int = 50) -> list[dict]:
    """List comment threads on a Drive file (any type) — author, anchor text,
    content, resolved state, and replies. Deleted comments are excluded."""
    svc = _build("drive", "v3")
    out: list[dict] = []
    page_token = None
    while len(out) < max_results:
        resp = svc.comments().list(
            fileId=file_id,
            fields=(
                "nextPageToken,comments(author(displayName),content,"
                "quotedFileContent(value),resolved,createdTime,"
                "replies(author(displayName),content,createdTime))"
            ),
            pageSize=min(100, max_results),
            pageToken=page_token,
            includeDeleted=False,
        ).execute()
        for c in resp.get("comments", []):
            out.append(
                {
                    "author": (c.get("author") or {}).get("displayName", ""),
                    "content": c.get("content", ""),
                    "anchor": (c.get("quotedFileContent") or {}).get("value", ""),
                    "resolved": bool(c.get("resolved")),
                    "created": (c.get("createdTime") or "")[:10],
                    "replies": [
                        {
                            "author": (r.get("author") or {}).get("displayName", ""),
                            "content": r.get("content", ""),
                            "created": (r.get("createdTime") or "")[:10],
                        }
                        for r in c.get("replies", [])
                    ],
                }
            )
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return out[:max_results]


def docs_get_suggestions(file_id: str) -> dict:
    """Suggested edits on a NATIVE Google Doc, rendered per paragraph with
    inline markers: {++suggested insertion++} / {--suggested deletion--}.

    Only paragraphs containing suggestions are returned. Raises HttpError for
    non-Docs files (400/404) — callers translate that honestly. Note: the Docs
    API does not expose WHO made a suggestion, only its content.
    """
    svc = _build("docs", "v1")
    doc = svc.documents().get(
        documentId=file_id, suggestionsViewMode="SUGGESTIONS_INLINE"
    ).execute()

    paragraphs: list[str] = []
    for element in (doc.get("body") or {}).get("content", []):
        para = element.get("paragraph")
        if not para:
            continue
        parts: list[str] = []
        has_suggestion = False
        for pe in para.get("elements", []):
            run = pe.get("textRun")
            if not run:
                continue
            text = run.get("content", "")
            if run.get("suggestedInsertionIds"):
                parts.append("{++" + text.rstrip("\n") + "++}")
                has_suggestion = True
            elif run.get("suggestedDeletionIds"):
                parts.append("{--" + text.rstrip("\n") + "--}")
                has_suggestion = True
            else:
                parts.append(text)
        if has_suggestion:
            paragraphs.append("".join(parts).strip())
    return {"title": doc.get("title", ""), "paragraphs": paragraphs}


def _docs_body_end(svc, file_id: str) -> tuple[str, int]:
    """(title, endIndex of the body) for a native Google Doc."""
    doc = svc.documents().get(
        documentId=file_id, fields="title,body(content(endIndex))"
    ).execute()
    content = (doc.get("body") or {}).get("content") or []
    end = content[-1].get("endIndex", 1) if content else 1
    return doc.get("title", ""), int(end)


def docs_append_text(file_id: str, text: str) -> dict:
    """Append text to the end of a native Google Doc. Returns ``{title, chars}``."""
    svc = _build("docs", "v1")
    title, end = _docs_body_end(svc, file_id)
    # The segment's trailing newline is not a legal insertion index.
    svc.documents().batchUpdate(
        documentId=file_id,
        body={"requests": [{"insertText": {"location": {"index": max(1, end - 1)}, "text": text}}]},
    ).execute()
    return {"title": title, "chars": len(text)}


def docs_replace_text(file_id: str, find: str, replace: str, match_case: bool = True) -> dict:
    """Replace every occurrence of ``find`` in a native Google Doc.

    Returns ``{title, occurrences}``; 0 occurrences is not an error.
    """
    svc = _build("docs", "v1")
    resp = svc.documents().batchUpdate(
        documentId=file_id,
        body={
            "requests": [
                {
                    "replaceAllText": {
                        "containsText": {"text": find, "matchCase": match_case},
                        "replaceText": replace,
                    }
                }
            ]
        },
    ).execute()
    replies = resp.get("replies") or [{}]
    changed = int((replies[0].get("replaceAllText") or {}).get("occurrencesChanged", 0) or 0)
    meta = svc.documents().get(documentId=file_id, fields="title").execute()
    return {"title": meta.get("title", ""), "occurrences": changed}


def _docs_flat_text(svc, file_id: str) -> tuple[str, str, list[int]]:
    """``(title, plain text, doc index per character)`` for a native Google Doc.

    The index list is what makes a single-occurrence replace possible: Docs
    addresses content by integer offset, so a match found in the flat text can
    be turned back into the exact range to delete.
    """

    def walk(elements: list, out: list) -> None:
        for el in elements or []:
            para = el.get("paragraph")
            if para:
                for pe in para.get("elements") or []:
                    run = pe.get("textRun") or {}
                    if run.get("content"):
                        out.append((int(pe.get("startIndex", 0)), run["content"]))
            table = el.get("table")
            if table:
                for row in table.get("tableRows") or []:
                    for cell in row.get("tableCells") or []:
                        walk(cell.get("content") or [], out)
            toc = el.get("tableOfContents")
            if toc:
                walk(toc.get("content") or [], out)

    doc = svc.documents().get(documentId=file_id).execute()
    segments: list[tuple[int, str]] = []
    walk((doc.get("body") or {}).get("content") or [], segments)
    segments.sort(key=lambda seg: seg[0])

    parts: list[str] = []
    positions: list[int] = []
    for start, content in segments:
        parts.append(content)
        positions.extend(range(start, start + len(content)))
    return doc.get("title", ""), "".join(parts), positions


def _has_astral(text: str) -> bool:
    """True when text contains non-BMP characters (emoji, rare CJK).

    Docs counts index positions in UTF-16 code units; Python counts code
    points. They agree everywhere except here, so index maths is abandoned
    rather than risk deleting the wrong range.
    """
    return any(ord(ch) > 0xFFFF for ch in text)


def docs_find_occurrences(
    file_id: str, find: str, *, match_case: bool = True, context: int = 70
) -> dict:
    """Locate every occurrence of ``find``, with its doc range and surroundings.

    Returns ``{title, text, indexable, matches}``. Each match carries ``start``
    and ``end`` (a Docs content range), ``before``/``after`` snippets so a
    caller can tell two matches apart, and ``contiguous`` — false when the text
    straddles a table or section boundary and must not be deleted as one range.
    """
    svc = _build("docs", "v1")
    title, text, positions = _docs_flat_text(svc, file_id)
    indexable = not _has_astral(text)

    matches: list[dict] = []
    if find and indexable:
        hay = text if match_case else text.lower()
        needle = find if match_case else find.lower()
        i = hay.find(needle)
        while i != -1:
            start = positions[i]
            end = positions[i + len(needle) - 1] + 1
            matches.append(
                {
                    "start": start,
                    "end": end,
                    "contiguous": end - start == len(needle),
                    "before": text[max(0, i - context) : i].replace("\n", " ⏎ "),
                    "after": text[i + len(needle) : i + len(needle) + context].replace("\n", " ⏎ "),
                }
            )
            i = hay.find(needle, i + len(needle))
    return {"title": title, "text": text, "indexable": indexable, "matches": matches}


def docs_replace_range(file_id: str, start: int, end: int, new_text: str) -> dict:
    """Swap one exact range of a Google Doc for ``new_text``.

    Unlike ``docs_replace_text`` this touches a single occurrence, which is the
    only safe option in a form full of identical blank placeholders.
    """
    svc = _build("docs", "v1")
    requests: list[dict] = []
    if end > start:
        requests.append(
            {"deleteContentRange": {"range": {"startIndex": start, "endIndex": end}}}
        )
    if new_text:
        requests.append({"insertText": {"location": {"index": start}, "text": new_text}})
    if requests:
        svc.documents().batchUpdate(documentId=file_id, body={"requests": requests}).execute()
    return {"chars": len(new_text)}


def docs_plain_text(file_id: str) -> str:
    """The committed body text of a native Google Doc, for post-edit verification."""
    svc = _build("docs", "v1")
    _, text, _ = _docs_flat_text(svc, file_id)
    return text


def drive_convert_to_google(file_id: str) -> dict:
    """Create a native Google Workspace copy of a Word/Excel/PowerPoint file.

    Returns ``{id, name, mime_type, url, source_name}``, or ``{}`` when the
    source is not a convertible format. The original is left untouched — Drive
    conversion always produces a new file with a new id.
    """
    import re as _re

    svc = _build("drive", "v3")
    meta = svc.files().get(
        fileId=file_id, fields="id,name,mimeType", supportsAllDrives=True
    ).execute()
    target = _WORKSPACE_IMPORT_MAP.get(meta.get("mimeType", ""))
    if not target:
        return {}
    source_name = meta.get("name", "") or file_id
    name = _re.sub(
        r"\.(docx?|xlsx?|pptx?|rtf|odt|ods|odp|csv|tsv|txt|html?)$", "", source_name, flags=_re.I
    )
    copied = svc.files().copy(
        fileId=file_id,
        body={"name": name or source_name, "mimeType": target},
        supportsAllDrives=True,
        fields="id,name,mimeType,webViewLink",
    ).execute()
    return {
        "id": copied.get("id", ""),
        "name": copied.get("name", ""),
        "mime_type": copied.get("mimeType", target),
        "url": copied.get("webViewLink", ""),
        "source_name": source_name,
    }



def docs_overwrite_text(file_id: str, text: str) -> dict:
    """Replace a native Google Doc's entire body with ``text``.

    Destructive by design — callers must have a per-file grant, and Drive's own
    version history is the undo path.
    """
    svc = _build("docs", "v1")
    title, end = _docs_body_end(svc, file_id)
    requests: list[dict] = []
    if end > 2:
        requests.append({"deleteContentRange": {"range": {"startIndex": 1, "endIndex": end - 1}}})
    requests.append({"insertText": {"location": {"index": 1}, "text": text}})
    svc.documents().batchUpdate(documentId=file_id, body={"requests": requests}).execute()
    return {"title": title, "chars": len(text)}


def _slides_shape_text(shape_el: dict) -> str:
    """Concatenate the text runs of one page element."""
    parts: list[str] = []
    for el in ((shape_el.get("shape") or {}).get("text") or {}).get("textElements") or []:
        run = el.get("textRun") or {}
        if run.get("content"):
            parts.append(run["content"])
    return "".join(parts).strip()


_EMU_PER_INCH = 914400


def _slides_box(el: dict) -> dict | None:
    """A page element's position and size in inches, or None if unstated."""
    size = el.get("size") or {}
    tf = el.get("transform") or {}
    w = ((size.get("width") or {}).get("magnitude") or 0) * (tf.get("scaleX") or 1)
    h = ((size.get("height") or {}).get("magnitude") or 0) * (tf.get("scaleY") or 1)
    if not w and not h:
        return None
    return {
        "left": round((tf.get("translateX") or 0) / _EMU_PER_INCH, 2),
        "top": round((tf.get("translateY") or 0) / _EMU_PER_INCH, 2),
        "width": round(w / _EMU_PER_INCH, 2),
        "height": round(h / _EMU_PER_INCH, 2),
    }


def slides_read(file_id: str) -> dict:
    """Read a Google Slides deck as plain structure.

    Returns ``{title, width_in, height_in, slide_count, slides: [...]}``. Each
    slide lists EVERYTHING on it in ``elements``: text, pictures, shapes,
    tables, lines and groups, each with its object id and box, which is what
    the model needs to reason about a deck it cannot see. ``text`` keeps the
    text shapes alone, in reading order.
    """
    from services.decks import deck_elements

    svc = _build("slides", "v1")
    deck = svc.presentations().get(presentationId=file_id).execute()
    page = deck.get("pageSize") or {}
    slides = []
    for i, pg in enumerate(deck.get("slides") or []):
        texts = []
        for el in pg.get("pageElements") or []:
            body = _slides_shape_text(el)
            if not body:
                continue
            entry = {"object_id": el.get("objectId", ""), "text": body}
            box = _slides_box(el)
            if box:
                entry.update(box)
            texts.append(entry)
        slides.append({
            "index": i + 1,
            "object_id": pg.get("objectId", ""),
            "text": texts,
            "elements": deck_elements.describe_page(pg),
        })
    return {
        "title": deck.get("title", ""),
        "width_in": round(((page.get("width") or {}).get("magnitude") or 0) / _EMU_PER_INCH, 2),
        "height_in": round(((page.get("height") or {}).get("magnitude") or 0) / _EMU_PER_INCH, 2),
        "slide_count": len(slides),
        "pictures": deck_elements.count(deck, "picture"),
        "slides": slides,
    }


def slides_get(file_id: str, fields: str | None = None) -> dict:
    """The presentation as the Slides API returns it."""
    svc = _build("slides", "v1")
    extra = {"fields": fields} if fields else {}
    return svc.presentations().get(presentationId=file_id, **extra).execute()


def slides_batch(file_id: str, requests: list[dict]) -> list[dict]:
    """Send prepared requests as one all-or-nothing update. Returns the replies."""
    if not requests:
        return []
    svc = _build("slides", "v1")
    result = svc.presentations().batchUpdate(
        presentationId=file_id, body={"requests": requests}
    ).execute()
    return result.get("replies") or []


def fetch_bytes(url: str, *, limit: int = 40 * 1024 * 1024) -> tuple[bytes, str]:
    """Download a short-lived address Google handed out (a slide thumbnail, a
    picture's contentUrl). They carry their own access, so no credentials go with it."""
    import httpx

    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        if len(resp.content) > limit:
            raise ValueError("That picture is too large to fetch.")
        return resp.content, (resp.headers.get("content-type") or "").split(";")[0].strip().lower()


def slides_thumbnail(file_id: str, page_id: str) -> bytes:
    """One slide rendered as a PNG, 1600 pixels wide: what a person sees."""
    svc = _build("slides", "v1")
    thumb = svc.presentations().pages().getThumbnail(
        presentationId=file_id,
        pageObjectId=page_id,
        thumbnailProperties_mimeType="PNG",
        thumbnailProperties_thumbnailSize="LARGE",
    ).execute()
    return fetch_bytes(thumb["contentUrl"])[0]


def drive_copy_file(file_id: str, name: str = "") -> dict:
    """Make a copy of a Drive file beside the original. Returns ``{id, name, mime_type, url, source_name}``."""
    svc = _build("drive", "v3")
    meta = svc.files().get(fileId=file_id, fields="id,name,mimeType", supportsAllDrives=True).execute()
    source_name = meta.get("name", "") or file_id
    copied = svc.files().copy(
        fileId=file_id,
        body={"name": name.strip() or f"Copy of {source_name}"},
        supportsAllDrives=True,
        fields="id,name,mimeType,webViewLink",
    ).execute()
    return {
        "id": copied.get("id", ""),
        "name": copied.get("name", ""),
        "mime_type": copied.get("mimeType", meta.get("mimeType", "")),
        "url": copied.get("webViewLink", ""),
        "source_name": source_name,
    }


def slides_page_geometry(file_id: str) -> dict:
    """Every page element's box plus its text and per-slide styling hints.

    Separate from slides_read because placing a NEW box needs to know about
    images and background rectangles too, not just the text shapes.
    """
    svc = _build("slides", "v1")
    deck = svc.presentations().get(
        presentationId=file_id, fields="pageSize,slides(objectId,pageElements)"
    ).execute()
    page = deck.get("pageSize") or {}
    slides = []
    for i, pg in enumerate(deck.get("slides") or []):
        elements = []
        for el in pg.get("pageElements") or []:
            box = _slides_box(el) or {}
            run_style, _ = _slides_shape_style(el)
            elements.append({
                "object_id": el.get("objectId", ""),
                "text": _slides_shape_text(el),
                "style": run_style,
                **box,
            })
        slides.append({
            "index": i + 1,
            "object_id": pg.get("objectId", ""),
            "elements": elements,
        })
    return {
        "width_in": round(((page.get("width") or {}).get("magnitude") or 0) / _EMU_PER_INCH, 2),
        "height_in": round(((page.get("height") or {}).get("magnitude") or 0) / _EMU_PER_INCH, 2),
        "slides": slides,
    }


def _slides_rgb(hex_colour: str) -> dict:
    h = hex_colour.lstrip("#")
    return {"rgbColor": {
        "red": int(h[0:2], 16) / 255,
        "green": int(h[2:4], 16) / 255,
        "blue": int(h[4:6], 16) / 255,
    }}


def slides_add_textbox(
    file_id: str,
    slide_object_id: str,
    text: str,
    *,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    font: str,
    size_pt: float,
    colour: str,
    bold: bool = False,
    align: str = "START",
) -> str:
    """Create a text box on one slide and style it. Returns the new object id."""
    svc = _build("slides", "v1")
    object_id = f"lg{uuid.uuid4().hex[:14]}"
    emu = lambda v: int(round(v * _EMU_PER_INCH))  # noqa: E731
    whole = {"type": "ALL"}
    requests = [
        {"createShape": {
            "objectId": object_id,
            "shapeType": "TEXT_BOX",
            "elementProperties": {
                "pageObjectId": slide_object_id,
                "size": {
                    "width": {"magnitude": emu(width_in), "unit": "EMU"},
                    "height": {"magnitude": emu(height_in), "unit": "EMU"},
                },
                "transform": {
                    "scaleX": 1, "scaleY": 1,
                    "translateX": emu(left_in), "translateY": emu(top_in),
                    "unit": "EMU",
                },
            },
        }},
        {"insertText": {"objectId": object_id, "insertionIndex": 0, "text": text}},
        {"updateTextStyle": {
            "objectId": object_id,
            "textRange": whole,
            "style": {
                "fontFamily": font,
                "bold": bold,
                "fontSize": {"magnitude": size_pt, "unit": "PT"},
                "foregroundColor": {"opaqueColor": _slides_rgb(colour)},
            },
            "fields": "fontFamily,bold,fontSize,foregroundColor",
        }},
        {"updateParagraphStyle": {
            "objectId": object_id,
            "textRange": whole,
            # 100 = single. Slides measures lineSpacing as a percentage here,
            # unlike the .pptx path where it has to be absolute points.
            "style": {"alignment": align, "lineSpacing": 100},
            "fields": "alignment,lineSpacing",
        }},
    ]
    svc.presentations().batchUpdate(
        presentationId=file_id, body={"requests": requests}
    ).execute()
    return object_id


def slides_delete_object(file_id: str, object_id: str) -> None:
    """Delete one page element (a picture, shape, table, line, group or text box) by its object id."""
    svc = _build("slides", "v1")
    svc.presentations().batchUpdate(
        presentationId=file_id,
        body={"requests": [{"deleteObject": {"objectId": object_id}}]},
    ).execute()


def slides_slide_ids(file_id: str) -> list[str]:
    """Every slide's object id, in deck order."""
    svc = _build("slides", "v1")
    deck = svc.presentations().get(
        presentationId=file_id, fields="slides(objectId)"
    ).execute()
    return [s.get("objectId", "") for s in deck.get("slides") or []]


def slides_add_slide(
    file_id: str, requests: list[dict], *, index: int | None = None
) -> str:
    """Create a blank slide and draw `requests` onto it. Returns its object id.

    `requests` must be built for the returned page id, so a placeholder token is
    substituted here — the caller cannot know the id before the slide exists.
    """
    svc = _build("slides", "v1")
    page_id = f"lgs{uuid.uuid4().hex[:13]}"
    create: dict[str, Any] = {
        "objectId": page_id,
        "slideLayoutReference": {"predefinedLayout": "BLANK"},
    }
    if index is not None:
        create["insertionIndex"] = index
    body = [{"createSlide": create}]
    for req in requests:
        body.append(_slides_retarget(req, page_id))
    svc.presentations().batchUpdate(
        presentationId=file_id, body={"requests": body}
    ).execute()
    return page_id


def _slides_retarget(request: dict, page_id: str) -> dict:
    """Point a prepared request at the real page id."""
    # Imported here, not at module scope: slides_renderer pulls in python-pptx,
    # and google_service is imported on nearly every request path.
    from services.decks.slides_renderer import PAGE_TOKEN

    out = {}
    for key, value in request.items():
        if isinstance(value, dict):
            value = dict(value)
            props = value.get("elementProperties")
            if isinstance(props, dict) and props.get("pageObjectId") == PAGE_TOKEN:
                value["elementProperties"] = {**props, "pageObjectId": page_id}
        out[key] = value
    return out


def slides_set_background(file_id: str, page_id: str, hex_colour: str) -> None:
    """Set one slide's background to a solid colour."""
    svc = _build("slides", "v1")
    svc.presentations().batchUpdate(
        presentationId=file_id,
        body={"requests": [{"updatePageProperties": {
            "objectId": page_id,
            "pageProperties": {"pageBackgroundFill": {
                "solidFill": {"color": _slides_rgb(hex_colour)},
            }},
            "fields": "pageBackgroundFill.solidFill.color",
        }}]},
    ).execute()


def slides_replace_text(file_id: str, find: str, replace: str, match_case: bool = True) -> dict:
    """Replace every occurrence of ``find`` across a deck. Returns occurrences changed."""
    svc = _build("slides", "v1")
    result = svc.presentations().batchUpdate(
        presentationId=file_id,
        body={"requests": [{
            "replaceAllText": {
                "containsText": {"text": find, "matchCase": match_case},
                "replaceText": replace,
            }
        }]},
    ).execute()
    replies = result.get("replies") or [{}]
    changed = int((replies[0].get("replaceAllText") or {}).get("occurrencesChanged", 0) or 0)
    meta = svc.presentations().get(presentationId=file_id, fields="title").execute()
    return {"title": meta.get("title", ""), "occurrences": changed}


_TEXT_STYLE_FIELDS = (
    "backgroundColor", "baselineOffset", "bold", "fontFamily", "fontSize",
    "foregroundColor", "italic", "smallCaps", "strikethrough", "underline",
    "weightedFontFamily",
)
_PARA_STYLE_FIELDS = (
    "alignment", "direction", "indentEnd", "indentFirstLine", "indentStart",
    "lineSpacing", "spaceAbove", "spaceBelow", "spacingMode",
)


def _slides_find_element(deck: dict, object_id: str) -> dict | None:
    """Locate a page element by id, descending into groups."""
    def walk(elements: list[dict]) -> dict | None:
        for el in elements:
            if el.get("objectId") == object_id:
                return el
            children = (el.get("elementGroup") or {}).get("children") or []
            found = walk(children)
            if found:
                return found
        return None

    return walk([el for page in deck.get("slides") or [] for el in page.get("pageElements") or []])


def _slides_shape_style(shape_el: dict) -> tuple[dict, dict]:
    """The shape's first run style and first paragraph style, filtered to writable fields.

    Fields the shape inherits come back unset, which is what we want — reapplying
    only what was explicitly set leaves inheritance intact.
    """
    text = (shape_el.get("shape") or {}).get("text") or {}
    run_style: dict = {}
    para_style: dict = {}
    for item in text.get("textElements") or []:
        if not run_style:
            run_style = (item.get("textRun") or {}).get("style") or {}
        if not para_style:
            para_style = (item.get("paragraphMarker") or {}).get("style") or {}
        if run_style and para_style:
            break
    return (
        {k: v for k, v in run_style.items() if k in _TEXT_STYLE_FIELDS},
        {k: v for k, v in para_style.items() if k in _PARA_STYLE_FIELDS},
    )


def slides_set_shape_text(file_id: str, object_id: str, text: str) -> dict:
    """Replace the text of one shape, identified by the object id slides_read returns.

    Deleting a shape's text throws away its run styling, so the existing font,
    size, colour and paragraph spacing are captured first and reapplied to the
    new text. Without that, every edit silently resets the slide to Slides'
    defaults.
    """
    svc = _build("slides", "v1")
    deck = svc.presentations().get(
        presentationId=file_id, fields="slides(pageElements)"
    ).execute()
    element = _slides_find_element(deck, object_id)
    if element is None:
        raise ValueError(
            f'No shape "{object_id}" in this deck. Read it first — object ids are '
            "per-deck and change when a slide is recreated."
        )
    run_style, para_style = _slides_shape_style(element)

    whole = {"type": "ALL"}
    requests: list[dict] = []
    if _slides_shape_text(element):
        requests.append({"deleteText": {"objectId": object_id, "textRange": whole}})
    requests.append({"insertText": {"objectId": object_id, "insertionIndex": 0, "text": text}})
    if run_style:
        requests.append({"updateTextStyle": {
            "objectId": object_id,
            "textRange": whole,
            "style": run_style,
            "fields": ",".join(sorted(run_style)),
        }})
    if para_style:
        requests.append({"updateParagraphStyle": {
            "objectId": object_id,
            "textRange": whole,
            "style": para_style,
            "fields": ",".join(sorted(para_style)),
        }})

    svc.presentations().batchUpdate(
        presentationId=file_id, body={"requests": requests}
    ).execute()
    return {"object_id": object_id, "chars": len(text), "style_kept": bool(run_style)}


def slides_delete_slide(file_id: str, object_id: str) -> None:
    """Delete one slide by its page object id."""
    svc = _build("slides", "v1")
    svc.presentations().batchUpdate(
        presentationId=file_id,
        body={"requests": [{"deleteObject": {"objectId": object_id}}]},
    ).execute()


def drive_get_metadata(file_id: str) -> dict | None:

    """Fetch lightweight Drive file metadata for update detection.

    Returns ``{id, name, mimeType, modifiedTime, trashed, url}`` or ``None`` if
    the file no longer exists (404) / is otherwise inaccessible.  This is a
    cheap metadata-only call (no content download) suitable for polling.
    """
    from googleapiclient.errors import HttpError

    svc = _build("drive", "v3")
    try:
        meta = svc.files().get(
            fileId=file_id,
            fields=(
                "id,name,mimeType,modifiedTime,trashed,webViewLink,parents,"
                "lastModifyingUser(displayName)"
            ),
            supportsAllDrives=True,
        ).execute()
    except HttpError as exc:
        if getattr(exc, "resp", None) is not None and exc.resp.status in (404, 403):
            return None
        raise
    return {
        "id": meta.get("id", file_id),
        "name": meta.get("name", ""),
        "mimeType": meta.get("mimeType", ""),
        "modified": meta.get("modifiedTime", ""),
        "modified_by": (meta.get("lastModifyingUser") or {}).get("displayName", ""),
        "trashed": bool(meta.get("trashed", False)),
        "url": meta.get("webViewLink", ""),
        "parents": list(meta.get("parents") or []),
    }


# ── Calendar ──────────────────────────────────────────────────────────────

def calendar_events(days_behind: int = 0, days_ahead: int = 7) -> list[dict]:
    svc = _build("calendar", "v3")
    now = datetime.now(timezone.utc)
    resp = svc.events().list(
        calendarId="primary",
        timeMin=(now - timedelta(days=days_behind)).isoformat(),
        timeMax=(now + timedelta(days=days_ahead)).isoformat(),
        maxResults=500, singleEvents=True, orderBy="startTime",
    ).execute()
    out = []
    for e in resp.get("items", []):
        start = e.get("start", {})
        end   = e.get("end", {})
        out.append({
            "id": e.get("id", ""),
            "title": e.get("summary", "(No title)"),
            "start": start.get("dateTime", start.get("date", "")),
            "end":   end.get("dateTime", end.get("date", "")),
            "location": e.get("location", ""),
            "description": (e.get("description") or "")[:500],
            "attendees": [a.get("email", "") for a in e.get("attendees", [])],
            "url": e.get("htmlLink", ""),
        })
    return out


# ── Invitations that live in Gmail, not (yet) on the calendar ─────────────────
#
# Most invites arrive as mail carrying a text/calendar part. Until the person
# accepts, the event is not on the primary calendar at all (or sits there as
# "needsAction" with no reminder), so a meeting precheck that reads only the
# calendar sees nobody. The iCalendar part names every attendee; this reads it.

_ICAL_ADDR_RE = re.compile(r"mailto:([^\s;,>\"']+)", re.IGNORECASE)
_ICAL_CN_RE = re.compile(r";CN=\"?([^\";:]+)\"?", re.IGNORECASE)


def _unfold_ical(text: str) -> str:
    """RFC 5545 folds long lines with CRLF + space; join them back."""
    return re.sub(r"\r?\n[ \t]", "", text)


def parse_ical_invite(text: str) -> dict:
    """Pull the useful facts out of an iCalendar body.

    Returns ``{title, start, attendees: [{email, name}], organizer}`` with
    whatever was present; missing pieces are empty. Never raises.
    """
    out: dict = {"title": "", "start": "", "attendees": [], "organizer": ""}
    try:
        body = _unfold_ical(text or "")
        seen: set[str] = set()
        for line in body.splitlines():
            key = line.split(":", 1)[0].split(";", 1)[0].upper()
            if key == "SUMMARY":
                out["title"] = line.split(":", 1)[1].strip()
            elif key == "DTSTART":
                raw = line.split(":", 1)[1].strip()
                # 20261030T150000Z or 20261030T150000 or 20261030 (all-day)
                try:
                    if raw.endswith("Z"):
                        out["start"] = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
                    elif "T" in raw:
                        out["start"] = datetime.strptime(raw, "%Y%m%dT%H%M%S").isoformat()
                    else:
                        out["start"] = datetime.strptime(raw, "%Y%m%d").date().isoformat()
                except ValueError:
                    out["start"] = raw
            elif key in ("ATTENDEE", "ORGANIZER"):
                m = _ICAL_ADDR_RE.search(line)
                if not m:
                    continue
                email = m.group(1).strip().lower()
                cn = _ICAL_CN_RE.search(line)
                name = cn.group(1).strip() if cn else ""
                if key == "ORGANIZER":
                    out["organizer"] = email
                if email not in seen:
                    seen.add(email)
                    out["attendees"].append({"email": email, "name": name})
    except Exception:  # noqa: BLE001 — a malformed invite is just an empty answer
        pass
    return out


def _find_ical_part(payload: dict) -> str:
    """The decoded text/calendar part of a message, or ""."""
    stack = [payload or {}]
    while stack:
        part = stack.pop()
        mime = (part.get("mimeType") or "").lower()
        body = part.get("body", {}) or {}
        if mime == "text/calendar" and body.get("data"):
            try:
                return base64.urlsafe_b64decode(body["data"] + "==").decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                return ""
        stack.extend(part.get("parts", []) or [])
    return ""


def gmail_recent_invitations(days: int = 7, max_results: int = 25) -> list[dict]:
    """Meeting invitations found in Gmail over the last ``days``.

    Each item: ``{message_id, thread_id, subject, from, date, title, start,
    attendees: [{email, name}], organizer, source}`` where ``source`` is
    ``ical`` when the attendees came from the calendar part and ``headers``
    when they had to be read from To/Cc (an invite forwarded as plain mail).
    Newest first. Declined and cancelled invites are skipped.
    """
    svc = _build("gmail", "v1")
    query = (
        f"newer_than:{max(1, days)}d "
        "(filename:ics OR has:attachment filename:invite.ics OR "
        "subject:(invitation OR invite OR \"updated invitation\" OR \"meeting request\") OR "
        "\"has invited you\")"
    )
    resp = svc.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    out: list[dict] = []
    for m in resp.get("messages", []) or []:
        try:
            detail = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        except Exception:  # noqa: BLE001 — one unreadable message must not spoil the search
            continue
        payload = detail.get("payload", {}) or {}
        headers = _headers_of(payload)
        subject = headers.get("Subject", "") or ""
        low = subject.lower()
        if low.startswith(("declined:", "canceled:", "cancelled:", "canceled event", "cancelled event")):
            continue
        ical = _find_ical_part(payload)
        if ical:
            facts = parse_ical_invite(ical)
            source = "ical"
            if "METHOD:CANCEL" in _unfold_ical(ical).upper():
                continue
        else:
            facts = {"title": "", "start": "", "attendees": [], "organizer": ""}
            source = "headers"
        if not facts["attendees"]:
            # No calendar part: everyone on the mail is the best we have.
            from email.utils import getaddresses

            raw = ", ".join(x for x in (headers.get("From", ""), headers.get("To", ""), headers.get("Cc", "")) if x)
            seen: set[str] = set()
            for name, addr in getaddresses([raw.replace(";", ",")]):
                addr = (addr or "").strip().lower()
                if "@" in addr and addr not in seen:
                    seen.add(addr)
                    facts["attendees"].append({"email": addr, "name": (name or "").strip()})
            source = "headers"
        title = facts["title"] or re.sub(
            r"^(updated invitation|invitation|invite|meeting request|fwd|fw|re):\s*", "", subject, flags=re.IGNORECASE
        ).split("@")[0].strip()
        out.append(
            {
                "message_id": m["id"],
                "thread_id": detail.get("threadId", ""),
                "subject": subject,
                "from": headers.get("From", ""),
                "date": headers.get("Date", ""),
                "title": title,
                "start": facts["start"],
                "attendees": facts["attendees"],
                "organizer": facts["organizer"],
                "source": source,
            }
        )
    return out


def calendar_create_event(
    title: str, start: str, end: str,
    description: str = "", location: str = "", attendees: list[str] | None = None,
) -> dict:
    svc = _build("calendar", "v3")
    body: dict[str, Any] = {
        "summary": title,
        "start": {"dateTime": start, "timeZone": "UTC"},
        "end":   {"dateTime": end,   "timeZone": "UTC"},
        "description": description,
        "location": location,
        "attendees": [{"email": e} for e in (attendees or [])],
    }
    event = svc.events().insert(calendarId="primary", body=body).execute()
    return {"id": event["id"], "url": event.get("htmlLink", ""), "status": "created"}


# ── Contacts ──────────────────────────────────────────────────────────────

def contacts_search(query: str, max_results: int = 10) -> list[dict]:
    svc = _build("people", "v1")
    resp = svc.people().searchContacts(
        query=query,
        readMask="names,emailAddresses,phoneNumbers,organizations",
        pageSize=max_results,
    ).execute()
    out = []
    for r in resp.get("results", []):
        p = r.get("person", {})
        names  = p.get("names", [])
        emails = p.get("emailAddresses", [])
        phones = p.get("phoneNumbers", [])
        orgs   = p.get("organizations", [])
        out.append({
            "name":    names[0].get("displayName", "")  if names  else "",
            "email":   emails[0].get("value", "")       if emails else "",
            "phone":   phones[0].get("value", "")       if phones else "",
            "company": orgs[0].get("name", "")          if orgs   else "",
        })
    return out


# ── Forms ─────────────────────────────────────────────────────────────────

FORMS_SCOPE = "https://www.googleapis.com/auth/forms.body"

# Question kinds the agent may ask for → how the Forms API spells them.
_FORM_CHOICE_TYPES = {
    "multiple_choice": "RADIO",
    "checkboxes": "CHECKBOX",
    "dropdown": "DROP_DOWN",
}
FORM_QUESTION_TYPES = (
    "short_text", "paragraph", "multiple_choice", "checkboxes", "dropdown",
    "linear_scale", "date", "time", "section",
)


def forms_build_requests(questions: list[dict]) -> list[dict]:
    """Turn the agent's question list into Forms API ``batchUpdate`` requests.

    Pure (no API calls) so it can be tested. Raises ``ValueError`` on a question
    the API would reject — a choice question without options, an unknown
    type — with a message the agent can act on.
    """
    requests: list[dict] = []
    for idx, q in enumerate(questions):
        if not isinstance(q, dict):
            raise ValueError(f"question {idx + 1} must be an object")
        title = str(q.get("title") or q.get("question") or "").strip()
        qtype = str(q.get("type") or "short_text").strip().lower()
        if not title:
            raise ValueError(f"question {idx + 1} has no title")
        if qtype not in FORM_QUESTION_TYPES:
            raise ValueError(
                f"question {idx + 1} ('{title}') has unknown type '{qtype}'; "
                f"use one of {', '.join(FORM_QUESTION_TYPES)}"
            )
        item: dict[str, Any] = {"title": title}
        desc = str(q.get("description") or "").strip()
        if desc:
            item["description"] = desc

        if qtype == "section":
            item["pageBreakItem"] = {}
        else:
            question: dict[str, Any] = {"required": bool(q.get("required", False))}
            if qtype == "short_text":
                question["textQuestion"] = {"paragraph": False}
            elif qtype == "paragraph":
                question["textQuestion"] = {"paragraph": True}
            elif qtype in _FORM_CHOICE_TYPES:
                options = [str(o).strip() for o in (q.get("options") or []) if str(o).strip()]
                if len(options) < 1:
                    raise ValueError(f"question {idx + 1} ('{title}') is a {qtype} question but has no options")
                choice: dict[str, Any] = {
                    "type": _FORM_CHOICE_TYPES[qtype],
                    "options": [{"value": o} for o in options],
                }
                if q.get("other_option") and qtype != "dropdown":
                    choice["options"].append({"isOther": True})
                question["choiceQuestion"] = choice
            elif qtype == "linear_scale":
                low = int(q.get("low", 1))
                high = int(q.get("high", 5))
                if not (0 <= low <= 1 and 2 <= high <= 10 and low < high):
                    raise ValueError(
                        f"question {idx + 1} ('{title}'): linear scale must start at 0 or 1 and end between 2 and 10"
                    )
                scale: dict[str, Any] = {"low": low, "high": high}
                if q.get("low_label"):
                    scale["lowLabel"] = str(q["low_label"])
                if q.get("high_label"):
                    scale["highLabel"] = str(q["high_label"])
                question["scaleQuestion"] = scale
            elif qtype == "date":
                question["dateQuestion"] = {"includeYear": True}
            elif qtype == "time":
                question["timeQuestion"] = {}
            item["questionItem"] = {"question": question}

        requests.append({"createItem": {"item": item, "location": {"index": idx}}})
    return requests


def forms_create(
    title: str,
    description: str = "",
    questions: list[dict] | None = None,
    collect_email: bool = False,
    folder_id: str | None = None,
) -> dict:
    """Create a Google Form and return ``{id, title, edit_url, responder_url}``.

    ``forms.create`` only accepts a title; everything else goes through one
    ``batchUpdate``. The form lands in My Drive root unless ``folder_id`` moves
    it. Requires the ``forms.body`` scope.
    """
    svc = _build("forms", "v1")
    created = svc.forms().create(body={"info": {"title": title, "documentTitle": title}}).execute()
    form_id = created["formId"]

    requests: list[dict] = []
    info_fields = []
    info: dict[str, Any] = {}
    if description:
        info["description"] = description
        info_fields.append("description")
    if info_fields:
        requests.append({"updateFormInfo": {"info": info, "updateMask": ",".join(info_fields)}})
    if collect_email:
        requests.append({
            "updateSettings": {
                "settings": {"emailCollectionType": "VERIFIED"},
                "updateMask": "emailCollectionType",
            }
        })
    requests.extend(forms_build_requests(questions or []))
    if requests:
        svc.forms().batchUpdate(formId=form_id, body={"requests": requests}).execute()

    final = svc.forms().get(formId=form_id).execute()

    if folder_id:
        drive = _build("drive", "v3")
        try:
            meta = drive.files().get(fileId=form_id, fields="parents", supportsAllDrives=True).execute()
            drive.files().update(
                fileId=form_id,
                addParents=folder_id,
                removeParents=",".join(meta.get("parents", [])),
                fields="id",
                supportsAllDrives=True,
            ).execute()
        except Exception:  # noqa: BLE001 — placement is cosmetic; the form works from root
            logger.warning("Form %s created but could not be moved to folder %s", form_id, folder_id)

    return {
        "id": form_id,
        "title": (final.get("info") or {}).get("title") or title,
        "edit_url": f"https://docs.google.com/forms/d/{form_id}/edit",
        "responder_url": final.get("responderUri") or f"https://docs.google.com/forms/d/{form_id}/viewform",
        "question_count": sum(1 for it in final.get("items", []) if "questionItem" in it),
    }


# ── Sheets ────────────────────────────────────────────────────────────────

def sheets_read(spreadsheet_id: str, range_: str = "Sheet1") -> dict:
    """Read values from a Google Sheet range (e.g. 'Sheet1!A1:Z100')."""
    svc = _build("sheets", "v4")
    result = svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=range_,
    ).execute()
    rows = result.get("values", [])
    return {
        "spreadsheet_id": spreadsheet_id,
        "range": result.get("range", range_),
        "rows": rows,
        "row_count": len(rows),
    }


def sheets_get_metadata(spreadsheet_id: str) -> dict:
    """Get sheet names and basic metadata for a spreadsheet."""
    svc = _build("sheets", "v4")
    meta = svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id,
        fields="spreadsheetId,properties.title,sheets.properties",
    ).execute()
    return {
        "id": meta.get("spreadsheetId", ""),
        "title": meta.get("properties", {}).get("title", ""),
        "sheets": [
            s["properties"]["title"]
            for s in meta.get("sheets", [])
        ],
    }


# ── Sheets write helpers (Little Gerry Budgets) ───────────────────────────
# These only ever touch spreadsheets CREATED by Little Gerry — which is why
# they work under the existing drive.file scope with no re-consent.

def sheets_create_budget_spreadsheet(
    title: str,
    allotment: float | None,
    currency: str,
    categories: list[str],
    folder_id: str | None = None,
) -> dict:
    """Create a standardized budget spreadsheet (Ledger/Categories/Settings
    tabs, headers, and summary formulas), optionally moved into a folder.
    Returns ``{id, url}``."""
    svc = _build("sheets", "v4")

    body = {
        "properties": {"title": f"{title} — Little Gerry Budget"},
        "sheets": [
            {"properties": {"title": "Ledger", "gridProperties": {"frozenRowCount": 1}}},
            {"properties": {"title": "Estimate", "gridProperties": {"frozenRowCount": 1}}},
            {"properties": {"title": "Categories", "gridProperties": {"frozenRowCount": 1}}},
            {"properties": {"title": "Settings"}},
        ],
    }
    created = svc.spreadsheets().create(
        body=body, fields="spreadsheetId,spreadsheetUrl"
    ).execute()
    sid = created["spreadsheetId"]

    from datetime import datetime as _dt

    values_payload = [
        {"range": "Ledger!A1:G1",
         "values": [["Date", "Description", "Category", "Amount", "Source", "Note", "Status"]]},
        {"range": "Estimate!A1:H1",
         "values": [["Phase", "Kind", "Description", "Qty", "Unit cost", "Amount", "Note", "Category"]]},
        {"range": "Categories!A1:B1", "values": [["Category", "Cap"]]},
        # Rows 12–16: how the Estimate tab is totalled. Simple = sum of lines;
        # Cost build-up applies the four rates the way a proposal is priced.
        {"range": "Settings!A12:B17", "values": [
            ["Estimate Mode", "Simple"],
            ["Fringe %", ""],
            ["Overhead %", ""],
            ["G&A %", ""],
            ["Fee %", ""],
            ["Contingency %", ""],
        ]},
        {"range": "Settings!A1:B10", "values": [
            ["Title", title],
            ["Allotment", allotment if allotment is not None else ""],
            ["Currency", currency],
            ["Created", _dt.now().strftime("%Y-%m-%d")],
            ["Managed By", "Little Gerry"],
            # Status column G: blank counts as Spent, so a row typed straight
            # into the sheet behaves the way it always did.
            ["Total Spent", '=SUMIF(Ledger!G2:G,"Spent",Ledger!D2:D)'
                            '+SUMIFS(Ledger!D2:D,Ledger!G2:G,"",Ledger!B2:B,"<>")'],
            ["Allocated", '=SUMIF(Ledger!G2:G,"Allocated",Ledger!D2:D)'],
            ["Collected", '=SUMIF(Ledger!G2:G,"Collected",Ledger!D2:D)'],
            ["Expected", '=SUMIF(Ledger!G2:G,"Expected",Ledger!D2:D)'],
            ["Remaining", '=IF(B2="","",B2-B6-B7)'],
        ]},
    ]
    if categories:
        values_payload.append({
            "range": f"Categories!A2:A{1 + len(categories)}",
            "values": [[c] for c in categories],
        })
    svc.spreadsheets().values().batchUpdate(
        spreadsheetId=sid,
        body={"valueInputOption": "USER_ENTERED", "data": values_payload},
    ).execute()

    url = created.get("spreadsheetUrl", f"https://docs.google.com/spreadsheets/d/{sid}")

    if folder_id:
        drive = _build("drive", "v3")
        try:
            meta = drive.files().get(fileId=sid, fields="parents", supportsAllDrives=True).execute()
            prev = ",".join(meta.get("parents", []))
            drive.files().update(
                fileId=sid,
                addParents=folder_id,
                removeParents=prev,
                fields="id",
                supportsAllDrives=True,
            ).execute()
        except Exception:  # noqa: BLE001 — placement is cosmetic; the sheet works from root
            logger.warning("Budget sheet %s created but could not be moved to folder", sid)

    return {"id": sid, "url": url}


def sheets_append_row(spreadsheet_id: str, range_: str, values: list) -> None:
    """Append one row of values to a table range (e.g. 'Ledger!A:F')."""
    svc = _build("sheets", "v4")
    svc.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=range_,
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": [values]},
    ).execute()


def sheets_append_rows(spreadsheet_id: str, range_: str, rows: list[list]) -> None:
    """Append several rows at once to a table range."""
    if not rows:
        return
    svc = _build("sheets", "v4")
    svc.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=range_,
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": rows},
    ).execute()


def sheets_add_tab(spreadsheet_id: str, title: str, frozen_rows: int = 0) -> None:
    """Add an empty tab to a spreadsheet. Raises ``ValueError`` when a tab of
    that name already exists (the API would otherwise fail opaquely)."""
    svc = _build("sheets", "v4")
    meta = svc.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties.title").execute()
    existing = {s["properties"].get("title", "").lower() for s in meta.get("sheets", [])}
    if title.lower() in existing:
        raise ValueError(f"A tab named '{title}' already exists in this spreadsheet.")
    props: dict = {"title": title}
    if frozen_rows:
        props["gridProperties"] = {"frozenRowCount": frozen_rows}
    svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{"addSheet": {"properties": props}}]},
    ).execute()


def sheets_bold_header(spreadsheet_id: str, tab_title: str) -> None:
    """Bold row 1 of a named tab."""
    svc = _build("sheets", "v4")
    gid = _sheet_gid(svc, spreadsheet_id, tab_title)
    if gid is None:
        return
    svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "repeatCell": {
                "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }
        }]},
    ).execute()


def _sheet_gid(svc, spreadsheet_id: str, tab_title: str) -> int | None:
    meta = svc.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties").execute()
    for s in meta.get("sheets", []):
        if s["properties"].get("title", "").lower() == tab_title.lower():
            return s["properties"]["sheetId"]
    return None


_A1_RE = re.compile(r"^(?:'([^']+)'|([^'!]+))!([A-Za-z]{1,3})(\d*):([A-Za-z]{1,3})(\d*)$")


def parse_a1_range(a1: str) -> tuple[str, int, int, int | None, int | None]:
    """'Tab'!B2:B100 → (tab, col_start0, col_end0_exclusive, row_start0, row_end0_exclusive).

    Rows are None when the range is whole columns ('Tab'!B:B). Pure, so the
    agent's range mistakes are reported before any API call.
    """
    m = _A1_RE.match(a1.strip())
    if not m:
        raise ValueError(f"'{a1}' is not a range like 'Tab'!B2:B100 or Tab!B:B (tab name required)")
    tab = m.group(1) or m.group(2)

    def col(s: str) -> int:
        n = 0
        for ch in s.upper():
            n = n * 26 + ord(ch) - 64
        return n - 1

    c1, c2 = col(m.group(3)), col(m.group(5))
    if c2 < c1:
        c1, c2 = c2, c1
    r1 = int(m.group(4)) - 1 if m.group(4) else None
    r2 = int(m.group(6)) if m.group(6) else None
    if (r1 is None) != (r2 is None):
        raise ValueError(f"'{a1}': give both row numbers or neither (B2:B100 or B:B)")
    if r1 is not None and r2 is not None and r2 <= r1:
        r1, r2 = r2 - 1, r1 + 1
    return tab, c1, c2 + 1, r1, r2


def sheets_set_dropdown(
    spreadsheet_id: str, a1_range: str, options: list[str], strict: bool = True
) -> int:
    """Put a dropdown (ONE_OF_LIST data validation) on every cell of a range.
    Returns the number of cells covered (0 when rows are unbounded)."""
    tab, c1, c2, r1, r2 = parse_a1_range(a1_range)
    opts = [str(o).strip() for o in options if str(o).strip()]
    if not opts:
        raise ValueError("a dropdown needs at least one option")
    svc = _build("sheets", "v4")
    gid = _sheet_gid(svc, spreadsheet_id, tab)
    if gid is None:
        raise ValueError(f"Tab '{tab}' not found in spreadsheet.")
    grid: dict[str, Any] = {"sheetId": gid, "startColumnIndex": c1, "endColumnIndex": c2}
    if r1 is not None:
        grid["startRowIndex"], grid["endRowIndex"] = r1, r2
    svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "setDataValidation": {
                "range": grid,
                "rule": {
                    "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": o} for o in opts]},
                    "showCustomUi": True,
                    "strict": bool(strict),
                },
            }
        }]},
    ).execute()
    return (c2 - c1) * ((r2 or 0) - (r1 or 0)) if r1 is not None else 0


def sheets_move_tab(spreadsheet_id: str, tab_title: str, position: int) -> list[str]:
    """Move a tab to a 1-based position among the tabs. Returns the new order."""
    svc = _build("sheets", "v4")
    meta = svc.spreadsheets().get(spreadsheetId=spreadsheet_id, fields="sheets.properties").execute()
    sheets = sorted(meta.get("sheets", []), key=lambda s: s["properties"].get("index", 0))
    titles = [s["properties"]["title"] for s in sheets]
    match = [s for s in sheets if s["properties"]["title"].lower() == tab_title.lower()]
    if not match:
        raise ValueError(f"Tab '{tab_title}' not found; tabs are: {', '.join(titles)}")
    if not 1 <= position <= len(sheets):
        raise ValueError(f"position must be between 1 and {len(sheets)}")
    cur = match[0]["properties"]["index"]
    # The API's index is where the tab lands *before* removal, so a move to the
    # right needs +1 to land on the position the user means.
    target = position - 1
    api_index = target + 1 if target > cur else target
    svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "updateSheetProperties": {
                "properties": {"sheetId": match[0]["properties"]["sheetId"], "index": api_index},
                "fields": "index",
            }
        }]},
    ).execute()
    t = titles.pop(cur)
    titles.insert(target, t)
    return titles


def sheets_update_range(spreadsheet_id: str, range_: str, values: list[list]) -> None:
    """Overwrite an exact range with values (targeted, never wholesale)."""
    svc = _build("sheets", "v4")
    svc.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=range_,
        valueInputOption="USER_ENTERED",
        body={"values": values},
    ).execute()


def sheets_delete_row(spreadsheet_id: str, tab_title: str, row_index_1based: int) -> None:
    """Delete a single row from a named tab (row 1 = first row)."""
    svc = _build("sheets", "v4")
    meta = svc.spreadsheets().get(
        spreadsheetId=spreadsheet_id, fields="sheets.properties"
    ).execute()
    gid = None
    for s in meta.get("sheets", []):
        if s["properties"].get("title") == tab_title:
            gid = s["properties"].get("sheetId")
            break
    if gid is None:
        raise ValueError(f"Tab '{tab_title}' not found in spreadsheet.")
    svc.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={"requests": [{
            "deleteDimension": {
                "range": {
                    "sheetId": gid,
                    "dimension": "ROWS",
                    "startIndex": row_index_1based - 1,
                    "endIndex": row_index_1based,
                }
            }
        }]},
    ).execute()


# ── Tasks ─────────────────────────────────────────────────────────────────

def tasks_list(max_results: int = 25, show_completed: bool = False) -> list[dict]:
    """List tasks across all Google Task lists (default: incomplete only)."""
    svc = _build("tasks", "v1")
    lists_resp = svc.tasklists().list(maxResults=10).execute()
    out: list[dict] = []
    for lst in lists_resp.get("items", []):
        tasks_resp = svc.tasks().list(
            tasklist=lst["id"],
            maxResults=max_results,
            showCompleted=show_completed,
            showHidden=False,
        ).execute()
        for t in tasks_resp.get("items", []):
            out.append({
                "id": t["id"],
                "title": t.get("title", ""),
                "list": lst.get("title", ""),
                "due": t.get("due", ""),
                "notes": t.get("notes", ""),
                "status": t.get("status", ""),
            })
    return out
