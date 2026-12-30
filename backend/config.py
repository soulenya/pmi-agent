"""
Application settings — reads from environment variables / .env file.

Secrets (JWT, Fernet, provider API keys) come from the OS keyring on desktop
installs. The hub has no keyring, so each one falls back to an environment
variable populated from Secret Manager; a provider API key may also be one
its administrator saved in the web app (services/secret_store.py).
"""

from __future__ import annotations

import os
import secrets
from functools import lru_cache

import keyring
from cryptography.fernet import Fernet
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from brand import get_brand

_BRAND = get_brand()
_KEYRING_SERVICE = _BRAND.keyring_service


def _keyring_get(key: str) -> str | None:
    """Read from the OS keyring, tolerating hosts that have none."""
    try:
        return keyring.get_password(_KEYRING_SERVICE, key)
    except Exception:
        return None


def _keyring_set(key: str, value: str) -> bool:
    """Write to the OS keyring; False when the host has none."""
    try:
        keyring.set_password(_KEYRING_SERVICE, key, value)
        return True
    except Exception:
        return False


class Settings(BaseSettings):
    # ── Application ──────────────────────────────────────────────────────────
    app_name: str = f"{_BRAND.company_short} AI Assistant"
    app_version: str = "0.1.0"
    debug: bool = False

    # ── Server ───────────────────────────────────────────────────────────────
    host: str = "127.0.0.1"
    port: int = 8000
    # Origins allowed to call the API. Desktop shell (pywebview) + local dev by
    # default; the hub replaces this with its own origin via CORS_ORIGINS.
    # pywebview opens the frontend on 127.0.0.1:5173, not localhost:5173, so
    # both spellings are required.
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    # ── Hub deployment ───────────────────────────────────────────────────────
    # True only on the shared server. Disables desktop-only machinery (meeting
    # capture, self-update) and switches sign-in over to IAP.
    hub_mode: bool = False
    # Full IAP audience: /projects/<project-number>/global/backendServices/<id>
    iap_audience: str = ""
    # The downloaded "web" OAuth client, for per-user Google sign-in on the
    # hub. Supply the JSON directly, or point at the downloaded file. The
    # desktop keeps using its own installed-app client.
    google_web_client_json: str = ""
    google_web_client_file: str = ""
    # Web Push (phones on the hub). VAPID key pair, base64url raw keys as
    # `py_vapid` writes them. Blank turns push off; subscriptions are refused.
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = _BRAND.vapid_subject
    # The company brain (GBrain) beside the API on the hub's compose network;
    # docs/GBRAIN.md. Both blank on a desktop, which asks the hub instead.
    gbrain_mcp_url: str = ""
    gbrain_mcp_token: str = ""
    # Which U.S. Bank environment the bank reader talks to: sandbox (simulated
    # data), certification or production. See services/bank/usbank.py.
    usbank_environment: str = "sandbox"
    # Certification and production also need the company's own certificate
    # (mutual TLS): the full chain in one PEM file, and its private key. The
    # key's passphrase, if it has one, is USBANK_CLIENT_KEY_PASSWORD or the
    # keyring's usbank_client_key_password.
    usbank_client_cert_file: str = ""
    usbank_client_key_file: str = ""
    # The bank's root certificate, trusted in addition to the usual ones. Blank
    # unless the bank's servers do not verify without it.
    usbank_ca_file: str = ""
    # The sign-in address, when the bank's onboarding team names one different
    # from the general one in services/bank/usbank.py.
    usbank_token_url: str = ""
    # QuickBooks Online (services/quickbooks). Which of Intuit's worlds the
    # keys belong to: sandbox or production. Blank means whatever was saved
    # with the keys in the app, else sandbox.
    quickbooks_environment: str = ""
    # Where Intuit sends the person back after they approve. Must be listed in
    # the Intuit app. Blank means this hub's own address, or localhost.
    quickbooks_redirect_uri: str = ""

    # ── Reaching the hub from a desktop install ──────────────────────────────
    # Where the shared project spaces live. Blank turns the feature off.
    hub_url: str = _BRAND.hub_url if _BRAND.feature("hub") else ""
    # A desktop-type OAuth client that the hub's IAP allows through for
    # programmatic access. Not the same client as Google sign-in: IAP only
    # accepts tokens from clients on its allowlist. Normally left blank: the
    # app collects the client from the firm's Drive on first run.
    hub_desktop_client_id: str = ""
    # The Drive file holding that client. Blank means look it up by name.
    hub_client_drive_file_id: str = _BRAND.drive.get("hub_client_file", "")

    # Names of the database, its roles and containers. PMI installs keep the
    # pmi_* names; a white-label brand sets generic ones. Migrations read
    # DB_APP_ROLE from the environment with the brand value as the default.
    db_name: str = _BRAND.db["name"]
    db_superuser: str = _BRAND.db["superuser"]
    db_app_role: str = _BRAND.db["app_role"]
    db_audit_role: str = _BRAND.db["audit_role"]
    db_api_container: str = _BRAND.db["api_container"]
    db_postgres_container: str = _BRAND.db["postgres_container"]
    database_url: str = Field(
        default=f"postgresql+asyncpg://{_BRAND.db['app_role']}:pmi_dev_password@localhost:5432/{_BRAND.db['name']}"
    )
    # Sync URL is used by Alembic migrations only
    database_url_sync: str = Field(
        default=f"postgresql://{_BRAND.db['app_role']}:pmi_dev_password@localhost:5432/{_BRAND.db['name']}"
    )

    # ── JWT ───────────────────────────────────────────────────────────────────
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30

    # ── AI Providers ──────────────────────────────────────────────────────────
    # Ollama is optional (third-tier local/LAN). Default provider is Anthropic.
    ollama_base_url: str = "http://localhost:11434"
    default_llm_provider: str = "anthropic"
    default_llm_model: str = "claude-sonnet-5"
    default_embedding_provider: str = "voyage"
    default_embedding_model: str = "voyage-3"
    default_embedding_dimension: int = 1024

    # ── Company context ───────────────────────────────────────────────────────
    # Default shared Google Drive file ID for the company-context profile.
    # Comes from brand.json so every install syncs the same file with zero
    # per-user setup; a SystemSetting ("company.profile_drive_file_id") set
    # via Settings → Company Profile overrides it on that machine.
    company_context_drive_file_id: str = _BRAND.drive.get("company_context", "")
    # Shared Drive folder of document templates (see services/file_templates.py).
    # Every doc in it (and its subfolders) is a template.
    file_templates_drive_folder_id: str = _BRAND.drive.get("templates_folder", "")
    # Shared Drive folder where workroom manifests live (see
    # services/workroom_share.py); a SystemSetting
    # ("workrooms.share_folder_id_override") overrides it on that machine.
    workrooms_share_folder_id: str = _BRAND.drive.get("workrooms_share_folder", "")

    # ── RAG ──────────────────────────────────────────────────────────────────
    chunk_size_tokens: int = 512
    chunk_overlap_tokens: int = 64
    rag_top_k: int = 5

    # ── Agent ────────────────────────────────────────────────────────────────
    # Max recursive tool-call rounds for a single chat turn. Complex multi-step
    # tasks (e.g. search → fetch many threads → build a doc → upload) need many
    # rounds; this caps runaway loops while leaving generous headroom.
    agent_max_tool_rounds: int = 30
    # How much tool output (characters) one turn may hold before the oldest
    # results are cleared and replaced by notes. Every round sends all of it
    # again, and past the model's limit the whole turn is refused. 0 turns
    # this off. See services/agent/working_memory.py.
    agent_context_budget_chars: int = 240_000

    # ── Storage ──────────────────────────────────────────────────────────────
    # Root directory where encrypted document files are stored
    storage_root: str = f"~/{_BRAND.data_dir_name}/documents"

    # ── Approval ─────────────────────────────────────────────────────────────
    approval_expiry_hours: int = 48

    # ── Feedback ─────────────────────────────────────────────────────────────
    # User-submitted bug reports / feature requests are routed to this account's
    # notifications. Falls back to all admin users if the email isn't found.
    feedback_recipient_email: str = _BRAND.support_email

    # ── Push notifications (APNs) ────────────────────────────────────────────
    # Token-based (.p8) auth for the iOS app. Leave blank to disable push — the
    # backend then runs unchanged (the sender becomes a no-op). TestFlight builds
    # use the PRODUCTION host, so keep apns_use_sandbox False except for local
    # Xcode debug builds.
    apns_key_id: str = ""        # 10-char Key ID of the AuthKey .p8
    apns_team_id: str = ""       # 10-char Apple Developer Team ID
    apns_bundle_id: str = ""     # app bundle id, used as the APNs topic
    apns_key_path: str = ""      # path to AuthKey_XXXXXXXXXX.p8
    apns_use_sandbox: bool = False

    # ── Speech-to-Text (Google Cloud STT v2, long meeting audio) ─────────────
    # Long recordings (>60 s) use the v2 batchRecognize API, which needs a GCS
    # bucket plus a service account (the app's "google" API key does NOT work
    # for v2 or GCS). Leave the bucket/credentials blank to disable — the
    # backend then falls back to the synchronous ≤60 s Google STT path.
    #   GCP_STT_BUCKET            — GCS bucket for temporary audio uploads
    #   GCP_SERVICE_ACCOUNT_FILE  — path to the service-account JSON key
    #                               (optional; ADC is used when blank)
    #   GCP_PROJECT_ID            — project id (only needed if ADC can't infer it)
    #   GCP_STT_LOCATION          — STT region (must support the chosen model)
    #   GCP_STT_MODEL             — recognition model (long, chirp_2, …)
    #   GCP_STT_VOICE_MODEL       — model for voice-chat clips, on the v2 sync
    #                               API with the same credentials. Blank keeps
    #                               voice chat on the older v1 API-key path.
    #   GCP_STT_LANGUAGE          — BCP-47 language code
    #   GCP_STT_DIARIZE           — tag speakers (model/region must support it)
    gcp_stt_bucket: str = _BRAND.gcp.get("stt_bucket", "")
    gcp_service_account_file: str = ""
    gcp_project_id: str = ""
    # Multi-region (us/eu) is required for speaker diarization in batchRecognize;
    # single-region locations (e.g. us-central1) reject it.
    gcp_stt_location: str = "us"
    gcp_stt_model: str = "long"
    gcp_stt_voice_model: str = "chirp_3"
    gcp_stt_language: str = "en-US"
    # Speaker diarization is off by default: batchRecognize support varies by
    # model/region and rejects the request where unsupported. Enable only with a
    # compatible model + location.
    gcp_stt_diarize: bool = False

    # ── Meeting auto-capture ─────────────────────────────────────────────────
    # When enabled, a background monitor watches for video-call apps (Zoom,
    # Teams, Google Meet, …) and records the machine's audio while a call is
    # active, then transcribes (Google STT v2) + summarizes into a meeting note.
    # Audio capture works on Windows (WASAPI loopback); other platforms detect
    # the meeting but can't capture system audio without a virtual device.
    #   The on/off toggle is a per-install runtime setting ("meetings.autorecord"
    #   in SystemSetting); this flag is only the factory default.
    meeting_autorecord_default: bool = False
    # Seconds between meeting-detection scans.
    meeting_detect_interval_seconds: int = 5
    # A detected call must persist this many seconds before recording starts
    # (debounce against transient windows / accidental matches).
    meeting_detect_debounce_seconds: int = 8
    # A call must be gone this many seconds before recording stops (avoids
    # cutting on a brief screen-share switch or focus change).
    meeting_end_grace_seconds: int = 20
    # Hard cap on a single recording (safety net so a stuck detector can't fill
    # the disk). 4 h of 16 kHz mono PCM ≈ 460 MB.
    meeting_max_record_seconds: int = 4 * 60 * 60

    # ── Access / onboarding ──────────────────────────────────────────────────
    # The single application owner. On first Google SSO sign-in this email is
    # provisioned as "admin"; every other allowed-domain account is provisioned
    # as a full-access "member". Each user runs their own local copy.
    admin_email: str = _BRAND.admin_email
    # Every domain that counts as "our own company". Anyone at one of these is
    # a colleague (CC'd, never the target of an outbound thank-you); everyone
    # else in a meeting is the other party. Also the sign-in allow-list.
    company_domains: list[str] = _BRAND.domains
    # How the company is written in generated names, e.g. meeting notes
    # "PMI/Hatch High Level Review (External)".
    company_short_name: str = _BRAND.company_short
    # Link emailed to invitees so they can download and install the app.
    installer_download_url: str = f"https://github.com/{_BRAND.github_repo}/releases/latest"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Secret properties (env var on the hub, OS keyring on desktop) ────────

    @property
    def jwt_secret(self) -> str:
        """JWT signing secret. Shared across a hub, per-install on desktop."""
        env = os.environ.get("JWT_SECRET")
        if env:
            return env
        value = _keyring_get("jwt_secret")
        if value:
            return value
        value = secrets.token_urlsafe(64)
        if not _keyring_set("jwt_secret", value):
            # Returning a fresh secret per call would invalidate every token.
            raise RuntimeError(
                "No JWT secret available: set JWT_SECRET, or run on a host with "
                "an OS keyring."
            )
        return value

    @property
    def fernet_key(self) -> str:
        """Document encryption key. Losing it makes stored documents unreadable."""
        env = os.environ.get("FERNET_KEY")
        if env:
            return env
        value = _keyring_get("fernet_key")
        if value:
            return value
        value = Fernet.generate_key().decode()
        if not _keyring_set("fernet_key", value):
            raise RuntimeError(
                "No Fernet key available: set FERNET_KEY, or run on a host with "
                "an OS keyring. Generating a new one would orphan every "
                "existing document."
            )
        return value

    def get_api_key(self, provider: str) -> str | None:
        """Provider API key: environment, then the OS keyring, then one saved in the app."""
        env = os.environ.get(f"{provider.upper()}_API_KEY")
        if env:
            return env
        value = _keyring_get(f"{provider}_api_key")
        if value:
            return value
        # A hub has no keyring; its administrator may have entered the key in
        # the web app (services/secret_store.py).
        from services import secret_store

        return secret_store.get(f"{provider}_api_key")

    def set_api_key(self, provider: str, key: str) -> None:
        """Store a cloud provider API key in the OS keyring."""
        keyring.set_password(_KEYRING_SERVICE, f"{provider}_api_key", key)

    @property
    def hub_desktop_client_secret(self) -> str:
        """Secret half of the hub sign-in client. Never leaves this machine."""
        return os.environ.get("HUB_DESKTOP_CLIENT_SECRET") or _keyring_get(
            "hub_desktop_client_secret"
        ) or ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
