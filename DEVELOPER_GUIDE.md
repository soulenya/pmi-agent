# Little Gerry — Developer Guide

**Version 5.26.1 · build 307 · October 2026**

The engineering map of Little Gerry: how the pieces fit, where the code is,
how a change becomes a release, and how a second company runs its own copy.
The user-facing description of every feature is in [USER_GUIDE.md](USER_GUIDE.md);
the feature table, configuration reference and deck-theme format are in
[README.md](README.md); every change since build 1 is in [CHANGELOG.md](CHANGELOG.md).

---

## Table of contents

1. [System overview](#1-system-overview)
2. [Repository structure](#2-repository-structure)
3. [Local development](#3-local-development)
4. [Brand and white-label](#4-brand-and-white-label)
5. [Backend](#5-backend)
6. [The agent](#6-the-agent)
7. [Documents, extraction and the knowledge base](#7-documents-extraction-and-the-knowledge-base)
8. [Frontend](#8-frontend)
9. [Desktop launcher](#9-desktop-launcher)
10. [The hub](#10-the-hub)
11. [Database and migrations](#11-database-and-migrations)
12. [Security model](#12-security-model)
13. [Testing and gates](#13-testing-and-gates)
14. [Releasing](#14-releasing)
15. [Operating a company's copy](#15-operating-a-companys-copy)
16. [Conventions](#16-conventions)
17. [Known issues and debt](#17-known-issues-and-debt)

---

## 1. System overview

Little Gerry is one codebase deployed three ways:

| Deployment | What runs | Who signs in |
|---|---|---|
| **Desktop (Windows, macOS)** | `launcher.py` (pywebview window) starts PostgreSQL (Docker), the FastAPI backend on `127.0.0.1:8000` and the Vite dev server on `localhost:5173`, then loads the React app. All data local; encrypted at rest. | One person per install, Google SSO, auto-provisioned |
| **Hub** | The same backend image and the same frontend bundle on one GCE VM behind an HTTPS load balancer with Identity-Aware Proxy. System of record for shared projects, tasks, budgets, Team chat and travelling conversations. `HUB_MODE=true` gates desktop-only features off. | Everyone at the company, via IAP (browser/phone) or a per-machine hub credential (desktop) |
| **Phone** | The hub's address in a mobile browser: bottom-tab layout, installable PWA, Web Push | Same as hub |

```
 Desktop install                                   The hub (GCP)
 ┌─────────────────────────────────────┐           ┌──────────────────────────────┐
 │ pywebview window (WebView2 / WKWebView)         │ HTTPS LB ─ IAP ─ hub VM       │
 │   React 19 app   ← Vite :5173       │  HTTPS    │   pmi_api  (same image)       │
 │   FastAPI        ← uvicorn :8000    │ ────────▶ │   pmi_postgres (pgvector)     │
 │   PostgreSQL 16 + pgvector (Docker) │  per-user │   nightly backup → GCS        │
 │   keyring: JWT, Fernet, API keys    │ credential└──────────────────────────────┘
 └──────────┬──────────────────────────┘
            │  Anthropic (chat, vision) · Voyage (embeddings) · Google STT/TTS
            │  Google Workspace OAuth (Gmail, Drive, Calendar, Contacts, Docs, Sheets, Slides, Tasks)
            │  Odoo XML-RPC (optional) · GitHub Releases (self-update)
```

Design rules that explain most of the code:

- **Local-first.** Documents, chat, tasks and keys live on the user's machine. Only what is deliberately shared goes to the hub, and the desktop reads it from there each time rather than copying it.
- **Human in the loop.** Anything that sends, writes or deletes outside the app goes through `approval_intents`; the agent proposes, a person approves.
- **One brand file.** Every company-specific value is in `brand/brand.json` with PMI's values as the compiled-in defaults, so PMI's build is byte-identical whether or not the file is present (§4).
- **Honest tools.** Tool results say what was and was not read; long documents are paged; nothing is summarised before it has been read to the end.

---

## 2. Repository structure

```
pmi-agent/
├── brand/brand.json                 # the company (§4)
├── backend/
│   ├── main.py                      # app factory, 46 routers, /ws/chat and /ws/notifications
│   ├── config.py                    # pydantic-settings; defaults from brand.py; keyring accessors
│   ├── brand.py                     # loads brand.json; PMI defaults; feature()/db/gcp/drive accessors
│   ├── database.py  dependencies.py # async engine; get_current_user / require_admin
│   ├── alembic.ini  migrations/     # 51 revisions; env.py reads DATABASE_URL_SYNC, then backend/.env
│   ├── models/db/                   # SQLAlchemy models, one module per domain
│   ├── repositories/                # DB access layer
│   ├── routers/                     # FastAPI routers (§5)
│   ├── services/
│   │   ├── agent/                   # executor (v1 loop), tools.py (~80 tools), v2/ (LangGraph supervisor)
│   │   ├── llm/                     # providers.py (the one list) + router + Anthropic / OpenAI-compatible / Ollama clients
│   │   ├── embeddings/              # provider router (Voyage / OpenAI / Gemini / Mistral / Ollama)
│   │   ├── documents/               # ingestion (PDF rows, DOCX, XLSX, PPTX), Drive/email import, sync
│   │   ├── document_extraction.py   # vision transcription of PDFs/images (chunked, stored)
│   │   ├── design_system.py  design_tokens.py  decks/   # .docx + Google Slides in the house style
│   │   ├── erp/                     # ErpProvider protocol: odoo, none
│   │   ├── hub/  projects/  push/   # hub client/sync, project space, Web Push
│   │   ├── meetings/  voice/        # capture, STT, live assist, naming; TTS
│   │   ├── assistant/  scheduler/   # daily scan + suggestions; routines runner (loops live in main.py)
│   │   ├── company_drive.py  company_context.py  file_templates.py
│   │   ├── budget_*.py  invoice_service.py  drive_policy.py  drive_edit.py
│   │   └── google_service.py  gmail_watch.py  conversation_backup.py  data_transfer.py …
│   ├── assets/starter/              # Company Truth skeleton + templates seeded by Company Setup
│   ├── scripts/                     # seed_admin.py, _brand_probe.py (PMI identity probe)
│   └── tests/                       # pytest, 25 modules
├── frontend/
│   ├── vite.config.ts               # brandPlugin → __BRAND__; mode=hub derives VITE_WS_BASE
│   └── src/
│       ├── version.ts               # BUILD_NUMBER + in-app changelog (bump every release)
│       ├── lib/brand.ts  lib/workbench.ts  lib/externalLinks.ts
│       ├── api/  pages/  components/  stores/  hooks/
│       └── App.tsx                  # routes, feature gating
├── launcher.py                      # desktop shell (Windows + macOS)
├── docker-compose.yml               # PostgreSQL; names interpolated from the root .env
├── gbrain/                          # Dockerfile + entrypoint for the hub's optional GBrain container (§10)
├── installer/                       # setup.iss (/D defines), brand-defines.ps1, cert/ (1-, 2-, 3- scripts)
├── scripts/
│   ├── install.ps1|.sh  update.ps1|.sh  apply_update.ps1|.sh  build-macos.sh  publish-*.{ps1,sh}
│   ├── hub-startup.sh  init_db.sh   # VM bring-up from instance metadata
│   ├── hub/deploy-hub.ps1|.sh       # release to the hub
│   ├── finish-release.ps1           # steps 3-6 of a release in one run (§14)
│   └── new-company/bootstrap.ps1  update-from-upstream.ps1
├── .github/workflows/               # windows-release, macos-release, sync-upstream
├── Start / Stop / Update Little Gerry.{bat,command}   Install Little Gerry.bat
└── README.md  USER_GUIDE.md  DEVELOPER_GUIDE.md  CHANGELOG.md  SECURITY.md  docs/
```

---

## 3. Local development

Prerequisites: Windows 10/11 or an Apple-silicon Mac; Docker Desktop; Node 24; Python 3.14 through `uv` (`backend/.python-version`); Git. Keys: Anthropic, Voyage (the free tier is enough).

```bash
git clone https://github.com/soulenya/pmi-agent.git && cd pmi-agent
docker compose up -d                       # pmi_postgres (names from the root .env; PMI defaults when absent)
cd backend && uv sync && uv run alembic upgrade head && uv run python scripts/seed_admin.py
cd ../frontend && npm install
```

Run everything the way users do — `python launcher.py` — or separately:

```bash
cd backend  && uv run uvicorn main:app --host 127.0.0.1 --port 8000 --reload
cd frontend && npm run dev          # http://localhost:5173
```

`backend/.env` is optional on a dev box (settings fall back to `config.py` defaults; keys come from the OS keyring via Settings). Installed copies always have one — the installer writes it, with `DATABASE_URL*` built from the brand's role and database names.

---

## 4. Brand and white-label

The product is *Little Gerry*; the company is a parameter.

**`brand/brand.json`** holds: slug, product/assistant name, company name/short/descriptor, flagship product, sign-in `domains`, `admin_email`, `github_repo`, `hub_url`, `windows {app_id, install_dir_name, setup_name, cert_cn, cert_thumbprints}`, `macos {bundle_id, pkg_name, team_ids}` (the two lists pin the installer signers the updater accepts — docs/AUTO_UPDATE.md), `data_dir_name`, `keyring_service`, `db {name, superuser, app_role, audit_role, api_container, postgres_container}`, `drive.*` folder defaults, `gcp.*` (project, region, zone, VM, registry, buckets, IAP audience), `features`, `erp {providers, default, odoo}`, `agents`.

| Reader | Mechanism |
|---|---|
| `backend/brand.py` | Loads once; `_DEFAULTS` are PMI's values; `config.Settings` field defaults come from it, so an environment variable still wins |
| `migrations/_roles.py` | `APP_ROLE` / `AUDIT_ROLE`: env → brand → `pmi_app` / `pmi_audit` |
| `frontend/vite.config.ts` | `brandPlugin` injects the file as `__BRAND__` at build time (`BRAND_FILE` overrides); `src/lib/brand.ts` exposes `BRAND`, `hasFeature()`, `exampleEmail()` |
| `launcher.py` | Repository for updates, asset names, container/db names, install dir, splash |
| `installer/brand-defines.ps1` | `/D` defines for `setup.iss` (AppPublisher, AppId, SetupName, …); PMI defaults compiled into the `.iss` |
| `scripts/*` | `install.*` write the root `.env` (compose names) and rewrite `DATABASE_URL*`; `build-macos.sh`, the cert scripts, `deploy-hub` and `bootstrap` read it |
| `services/agent/tools.py` | `brand_tool_text()` rewrites PMI wording in tool descriptions; `_FEATURE_TOOLS` drops tools for features that are off; ERP tool names become `read_erp` / … when `erp.default != odoo` |

**Features** gate routers (`main.py`), rail items and routes (`lib/workbench.ts`, `App.tsx`), the agent roster and tools. PMI has everything on; Noctu runs with `regulatory`, `qms_agent`, `drive_restrictions`, `investor_relations` off. Three are opt-in (default off in `brand.py`; in the frontend use `hasOptInFeature`, since `hasFeature` treats a missing key as on): `company_brain`, `brain_conversations` and `setup_guide`. A fourth, `pipeline`, is the sales pipeline: tables `pipeline_stages` / `pipeline_leads` / `pipeline_notes` (migration 055) on the hub, `services/pipeline.py`, `routers/pipeline.py` (reached from a desktop as `/hub/api/pipeline`), `pages/PipelinePage.tsx` under Mail, and the read-only tool `read_pipeline` (`services/agent/pipeline_tools.py`; a desktop asks the hub's `/pipeline/overview`). `POST /pipeline/import/odoo` reads leads, stages and messages through the administrator's own `ErpConnection` and inserts only what is missing, keyed by `(source, source_id)`. It is the first module of the ERP plan (`ERP-PLAN.md`, kept locally). **Website inquiries** (`services/pipeline_inquiries.py`; on when the brand's `website_inquiries.senders` names an address and `pipeline` is on) turn a contact form's notification emails into leads: on a hub, `_website_inquiries_loop` in `main.py` runs `check_mailbox` every five minutes for each person with Google connected (bound with `_as_google_user`, and the Gmail read goes through `asyncio.to_thread` so the binding reaches the thread). `_read_mailbox_sync` searches `from:(senders)`, accepts a message only when the `Authentication-Results` header written by `mx.google.com` shows a DKIM pass for the sender's domain, and `parse` reads label-then-answer fields. `intake` skips what is already here (a `source="website"` lead or a note whose `source_id` is the submission's fingerprint, or the same text already on a lead with that email), adds a note to an open lead with that email, and otherwise creates the lead. `POST /pipeline/inquiries/check` does one look for the caller's own mailbox. Pacing: `MAX_PER_LOOK`, a rate-limit answer ends the look with `more`, and the per-user setting `pipeline_inquiries.read_through` bounds later searches with `after:`. **Email from the pipeline** (`services/pipeline_mail.py`, routes under `/pipeline/email`, `components/pipeline/EmailLeadsDialog.tsx`): `recipients` reduces the chosen leads to one entry per address, `render` fills `{first_name}` / `{name}` / `{company}`, `preview` reports what a send would do, and `start` runs `_run` as a background task that sends one message per address through `gs.gmail_send` as the caller (their Google binding is in the task's context; `_session` gives it its own database session and is what tests replace), writing a `kind="email"` note with `source_id="mail:<job>"` on each lead as it goes. Progress lives in memory (`_jobs`); after a restart `status` answers from those notes.

**Finance** (`features.finance`, opt-in; on for PMI since 5.39.0, against the bank's and Intuit's sandboxes until production access exists) is money, read-only. `services/bank/usbank.py` is the client for U.S. Bank's Corporate Account Information API v2 (token cache, `accounts()`, `balances()`, `transactions()`; every request leaves through `_send`, which tests replace). `USBANK_ENVIRONMENT` selects `sandbox` (default), `certification` or `production`. The sandbox signs in with the key and secret alone; the other two send the same request over mutual TLS, presenting `USBANK_CLIENT_CERT_FILE` (the full chain, PEM) and `USBANK_CLIENT_KEY_FILE` (passphrase in `USBANK_CLIENT_KEY_PASSWORD` or the keyring; `USBANK_CA_FILE` adds the bank's root to the trusted ones; `USBANK_TOKEN_URL` overrides the general sign-in address `<host>/auth/oauth2/v1/token`), and raise `BankUnavailable` without contacting anyone when no certificate is set. That path is tested by a real handshake against a local server that demands a client certificate (`test_finance.py`), not against the bank. Key and secret: `USBANK_API_KEY` / `USBANK_API_SECRET` in the environment, then `usbank_api_key` / `usbank_api_secret` in the keyring, then `app_secrets` (an administrator on the finance list saves them on the Bank page on a hub, `PUT /finance/bank/keys`; the certificate and its key are never stored there). `services/finance.py` holds the access rule and the copy: the finance list is the system setting `finance.viewers` (lowercase emails); `can_view` is being on it, `can_manage` is being on it or being an administrator while it is empty, so an administrator off the list sees nothing. `sync_bank` upserts `bank_accounts` and inserts `bank_transactions` (migration 056) keyed by `(account_id, dedupe_key)`, a hash of the line plus its ordinal among identical lines; rows carry `environment`, and nothing but an account's last four digits is stored of its number. `routers/finance.py` is mounted only with the feature and is on the hub proxy's allow list (`/hub/api/finance`); `pages/BankPage.tsx` sits under Finance; the tool `read_bank` (`services/agent/finance_tools.py`) calls `overview_for`, which runs here on a hub and asks the hub's `/finance/overview` from a desktop. Anything else that shows money goes behind `finance.require_view`.

**QuickBooks Online** is the second source under the same flag and the same list. `services/quickbooks/client.py` is Intuit and nothing else: the OAuth authorization-code sign-in (`authorize_url`, `exchange`, `refresh`, `revoke`) and `read`, a GET, which is the only function that reaches the books; Intuit has no read-only scope, so that is what keeps it read-only. Keys: `QUICKBOOKS_CLIENT_ID` / `QUICKBOOKS_CLIENT_SECRET` in the environment, then the keyring, then `app_secrets` (an administrator on the finance list saves them on the page on a hub; `quickbooks_environment` is saved beside them). `QUICKBOOKS_ENVIRONMENT` (`sandbox` or `production`) and `QUICKBOOKS_REDIRECT_URI` override; the default return address is `<hub_url>/api/quickbooks/callback` on a hub and `http://localhost:8000/api/quickbooks/callback` otherwise, and it must be listed in the Intuit app. `services/quickbooks/service.py` holds the one connection per environment (`quickbooks_connections`, migration 057, tokens Fernet-encrypted): `connect_url` issues a ten-minute signed `state` naming the person, `finish_connect` checks it and that the person is still on the list before exchanging the code, and `_access_token` renews under a row lock and commits at once because Intuit rotates the refresh token. `report` flattens Intuit's nested report into lines (`flatten`); `listing` runs a query built only from the fixed `DATASETS` table and filters the result for the search words. Nothing read is stored. `routers/quickbooks.py` has the `/finance/quickbooks` routes and the unauthenticated callback, which trusts only the signed `state`; `pages/QuickBooksPage.tsx` sits under Finance; the tools `quickbooks_report` and `read_quickbooks` live with `read_bank` in `finance_tools.py` and go through `report_for` / `listing_for` (here on a hub, the hub's routes from a desktop).

**Setup guide** (`features.setup_guide`; the bootstrap turns it on for a new company): instead of the linear `SetupWizard`, a new person's first sight is `components/setup/SetupGuide.tsx`, a "Would you like to..." popup listing connections, each with what/why/gain/cost/strings (`guideContent.ts`) and the action itself. `GET/PUT /setup-guide` (`routers/setup_guide.py`) holds the per-person "don't show again" and reports where each provider key comes from. The AI and search steps offer what the provider registry lists (`choicesFor` in `SetupGuide.tsx`, through `useAiProviders`): a provider added to `services/llm/providers.py` appears in the guide with its key page and general steps, and only Claude, OpenAI and Voyage have steps written out by hand. It is what lets a company finish its own setup in the web app, which needed two things on the hub: **keys saved in the app** (`services/secret_store.py`, table `app_secrets`, migration 054: Fernet-encrypted, administrators only, read by `Settings.get_api_key` after the environment and the keyring, so a key from Secret Manager still wins and a desktop's keyring is untouched), and **a Web Push key pair the hub makes for itself** when the environment has none (`ensure_push_keys`).

**Company Setup** (admin-only, `routers/company_setup.py`; Settings → Company → Company Drive, and the first administrator's wizard step) creates the Drive layout — Company Truth, Templates, Budgets, Invoices, Workrooms, Backups, app-clients — seeds it from `backend/assets/starter/`, and publishes `<slug>-company.json` so other installs learn the folder ids. `services/company_drive.py` resolves each location as SystemSetting → brand default → unset.

**Design tokens** (`services/design_tokens.py`, `/design`, Settings → Company → Design): fonts, logos and colours stored per install; `design_system.tokens()` returns the shipped PMI system when nothing is stored. PMI's fonts are deliberately not shipped in the hub image.

**The invariant: PMI's behaviour must not change.** `backend/scripts/_brand_probe.py dump` writes every text PMI users receive (tool descriptions, prompts, agent roster); the release recipe compares HEAD against the working tree and requires `FC: no differences`.

---

## 5. Backend

FastAPI, Python 3.14, SQLAlchemy 2.1 async + asyncpg, Alembic, pgvector, `slowapi` rate limiting, `keyring`, PyJWT (`pyjwt[crypto]` — not python-jose, whose algorithm-confusion guard was bypassed again in 2026 with no fix). `main.py` builds the app, mounts 46 routers and two WebSockets.

| Area | Routers |
|---|---|
| Identity | `auth` (Google SSO — desktop poll flow and IAP header flow; auto-provision; first account on an empty database or the brand's `admin_email` → admin), `users`, `audit`, `feedback` |
| Conversation | `conversations` (CRUD, attachments, approvals resolve), `agents`, `voice`, `writing_voice` |
| Knowledge | `documents`, `search`, `files` (generated files), `extractions`, `research`, `browser` (research-browser bookmarks and capture) |
| Work | `tasks`, `project_space`, `project_links`, `canvas`, `workrooms`, `scheduled_tasks`, `assistant` (daily scan), `briefings` |
| Finance | `budgets`, `erp` (mounted at `/api/erp` and `/api/odoo`) |
| Communication | `emails`, `google_integration`, `meetings`, `team`, `push` |
| Compliance | `regulatory`, `regulatory_files`, `regulatory_templates` (feature `regulatory`) |
| Platform | `settings`, `health`, `update`, `hub`, `company_setup`, `design`, `data_transfer`, `conversation_backup` |

WebSockets: `/ws/chat/{conversation_id}?token=` streams `token`, `tool_status`, `artifact_link`, `done` and `error` frames; `/ws/notifications` pushes bell events.

**Settings** are a key-value table (`system_settings`) read through `get_setting` / `set_setting`; per-user keys live in `user_settings`. API keys never touch the database — `config.py` reads and writes them through `keyring` under the brand's `keyring_service`.

**LLM router** (`services/llm/router.py`): one provider+model per *task* (`chat`, `briefings`, `email`, `meetings`, `document_extraction`, `regulatory`, …), chosen in Settings → Models per task; `ensure_vision_capable()` refuses to send images to a text-only model. Clients share a `chat()` / `chat_stream()` interface returning `StreamChunk`s; the Anthropic client converts tool calls and passes `document` / `image` content blocks through untouched.

**AI providers** (`services/llm/providers.py`) is the one list of services the app can use; the router, the agent, the catalog, the health pings, the settings routes and the Settings page all read it. Each entry has a `kind`: `anthropic` and `ollama` have their own clients, `openai` is OpenAI, `voyage` is embeddings only, and `compatible` is any service that speaks OpenAI's chat-completions API at its own `base_url` (Gemini, Grok, Mistral, DeepSeek, Groq, OpenRouter). A compatible provider is `OpenAIClient(base_url=…)` (and `ChatOpenAI(base_url=…)` on the LangGraph path), so adding one is an entry in that file. Its key is `<KEY>_API_KEY` / `<key>_api_key` like any other (`gemini` is separate from `google`, which is the Cloud speech key). Chat model names are never listed in code: `providers.list_models` asks `GET {base_url}/models` with the key (the catalog, `test-connection` and the health ping all use it) and keeps what `is_chat_model` accepts. `OpenAIClient` returns whatever a service attached to its own tool call (`extra_content`, where Gemini puts the thought signature it insists on getting back) and starts a new call when a new id arrives under an index already in use, because some services send each call whole and reuse index 0. `GET /settings/ai-providers` describes the list for the page; `PUT /settings/api-key` saves any provider's key and rescans the catalog.

**Embeddings** (`services/embeddings/service.py`): Voyage (default, 1024 dims), OpenAI, Ollama, and any compatible provider whose registry entry lists embedding models (`CompatibleEmbeddingService`: Gemini, Mistral). The stored size comes from the registry; a model marked `truncate` is cut to that size and re-normalised (Gemini returns 3072 numbers, pgvector cannot index more than 2000, and Google documents the shorter vector as supported). The chunk table's vector column is altered on first use. `PUT /settings` sets `llm.kb_needs_reindex` exactly when a stored vector was made by a model other than the one now chosen (every chunk records its `embedding_model`), so two models of the same size are not mistaken for each other and changing back clears the flag; Settings offers a streamed re-index. **Embeddings follow the provider**: when a request changes `llm_provider` to one that has a `default_embedding`, leaves the embedding fields alone, and no document is embedded yet, the embedding provider and model move with it (`embeddings_followed` in the answer). With documents embedded they never move as a side effect; the Settings page offers the switch and says how many documents it would re-index.

**Google** (`services/google_service.py`): the desktop uses one OAuth token file; the hub stores a credential per user (`google_user_creds.py`) so background jobs run as the person they belong to. Scopes are listed at the top of the module; the consent screen must be *Internal* and *In production*.

**ERP** (`services/erp/`): `ErpProvider` protocol (read, propose write, bank balances, connect fields); `odoo` wraps `odoo_service.py`; `none` answers honestly. Connection rows: `erp_connections`.

**Background work:** asyncio loops started from the app's lifespan in `main.py` — notifications, Drive sync, the daily assistant scan (desktop and hub), routines (`services/scheduler/runner.py`, `scheduled_tasks`), Gerry-draft cleanup, budget folder scans, workroom digests, Gmail-watch renewal. Each loop logs failures and never raises; there is no external scheduler.

---

## 6. The agent

Two engines share one tool set.

- **v1 executor** (`services/agent/executor.py`) — the default. A streaming loop: system prompt (company context, attached files, room context, writing voice, hub notes) → model → tool calls dispatched through `TOOL_EXECUTORS` → results back → repeat until a final answer. Stop is honoured between tool calls.
- **v2 LangGraph** (`services/agent/v2/`) — enabled by `llm.use_langgraph=true`. A supervisor classifies the request and routes to a specialist (`executive_assistant`, `research`, `regulatory`, `qms`, `ir`, `engineering`, `operations`, `house_manager`), each a `base_agent` over LangChain `@tool` wrappers (`lc_tools.py`) around the same executors.

**Tools** (`services/agent/tools.py`, ~80 definitions plus project/custodian tool modules): schema + executor pairs. `_apply_brand()` rewrites descriptions for the brand and removes tools for disabled features; `_PRIMARY_ARG` names the argument shown in the live "working" indicator. Tool results that create something append an `artifact_link` so the UI shows a chip. Conventions: say exactly what was read; page long content with explicit offsets; never claim a file was attached when it was not; writes outside the app go through `propose_*` → `approval_intents`.

**Long turns** (`services/agent/working_memory.py`, used by both engines). Every tool result stays in the conversation and is sent again each round, so a job with many large reads used to grow until the provider refused the turn. Once a turn's tool output passes `settings.agent_context_budget_chars` (240,000; 0 turns it off), the oldest results are replaced in place by a stub and by notes the model writes from them in one call with no tools; the newest third of the budget, and the results a turn is carried out from (`PINNED_TOOLS`: `view_skill`, `audit_company_truth`), are left alone. If the notes call fails the results are still cleared and the model is told to read again. Only the text of tool results changes: the message structure, `dispatch_tool` and everything in `ToolContext` are untouched, so no gate depends on what is cleared. When v1 runs out of rounds, the closing answer is asked to say what is done and what remains, because tool results are not kept between messages.

**Is a turn running?** `GET /conversations/{id}/turn` answers from `stream_runner.is_running`, which is true from the moment a message arrives on the socket (`mark_starting`, before a shared project's chat is read from the hub) until the detached run ends. Both chat surfaces ask it through `hooks/useTurnStatus.ts` while a message has no reply: running shows the working state, not running (after `TURN_SETTLE_MS`) re-reads the conversation and offers Resend, and Resend itself asks again first. A message sent during a running turn is not lost, it waits on the socket and runs when that turn ends, which is why Resend must never be offered on a timer alone.

**Context builders:** `company_context.py` (Company Truth folder → composed block, cached), `chat_attachments.build_attachments_context()`, `workroom_context.py`, `browser_context.py` (the page the user is browsing), `writing_voice.py`, `skills.prompt_block_for()` (the approved skills).

**Learned skills** (brand feature `skills`, opt-in; patterns ported from Hermes Agent, nothing of it is installed). One store, company-wide: tables `skills`, `skill_versions`, `skill_reviews` (migration 058) on the hub, or locally for a brand with no hub. `services/skills.py` is the only code that writes it and holds the gate; a desktop's assistant reaches it through the hub's `/skills/index`, `/use` and `/save` as the signed-in person and keeps no copy, and the Skills page (`pages/SkillsPage.tsx`, under Knowledge) goes through `/hub/api/skills`. A version's text is never edited: a change is a new row and `skills.active_version_id` says which is in use. **Scope is computed** (`services/skill_scope.py`): every tool listed, plus any tool named in the text, is classed routine (reads, notes, drafts) or consequential (everything else, including any tool nobody has classified), and a skill from the regulatory or quality agent, or naming the FDA, a federal rule, an ISO standard, EU MDR or IEC 60601 (`_REGULATORY_WORDS`; deliberately not "compliance", "SOP" or "QMS"), is regulatory. A regulatory skill is advisory: `skills.save` refuses one whose tools include any of `DOCUMENT_TOOLS` (anything that creates, edits, converts, copies, uploads, files or deletes a document), for the assistant and the administrator alike, and `dispatch_tool` refuses those tools while one is loaded. That limits the skill, not the regulatory and quality agents' own document work: the skills block tells the assistant not to open a regulatory skill in a turn where the user has directly asked for a document, and the refusal says to give the advice and write the document when the user then asks. A routine version on a skill that is not wider is active at once; anything else stays `pending` and raises a `skill_change` approval for the brand administrator (`company_context.may_change_company_truth`), plus the people listed in `quality_reviewers` when it is regulatory (a table of its own, with who designated each and when, so the migration does not alter `users`), judged at the wider of the old and new scope so a skill can neither widen nor narrow itself. `routers/conversations.py` checks who is deciding and, for a regulatory version, that every item of `REVIEW_CHECKLIST` is confirmed, before the approval is recorded; `skills.decide` then activates or rejects the version, writes the `SkillReview`, and answers the other people who were asked. Every step is in the audit log (`skill.*`). The tools are `view_skill` and `save_skill` (`services/agent/skills_tools.py`), offered to every v2 specialist by `BaseAgent._build_tools`. `view_skill` sets `ToolContext.active_skill`, and for the rest of the turn `dispatch_tool` refuses any consequential tool outside the tools the loaded skills were approved with. `dispatch_tool` also appends one reminder to write the job down after eight tool calls in a turn that touched no skill. A scheduled run (`ToolContext.unattended`, set from the executor's `fresh_context`) follows skills but `save_skill` refuses and the reminder is not added. The skill list costs every prompt, so `prompt_block_for` clips each line and stops at `MAX_INDEX_CHARS`, and a desktop waits at most `_INDEX_HUB_WAIT_SECONDS` for its hub, then leaves a hub that did not answer alone for `_INDEX_RETRY_SECONDS`. An approved skill that nobody has followed, changed or put back for `RETIRE_UNUSED_AFTER_DAYS` (90) is retired by `skills.retire_unused`, run daily where the store is (`main._skill_upkeep_loop`): logged as `skill.retired` with `automatic: true` and no actor, the administrator notified, a skill with a version waiting for review skipped; `rollback` to the version it had brings it back and restarts the clock. A wording a reviewer turned down is not raised again, and the reviewer's reason comes back in `save_skill`'s result the next time that skill is proposed. `request_approval` refuses the `skill_change`, `truth_proposal` and `truth_edit_review` types, which are raised only by their own flows.

**Company truth is never written by the assistant on its own.** Two paths change it, both ending in the same `truth_edit_review` approval (keep, undo, or the owner's own wording; `drive_edit.settle_truth_review`). (1) The owner asks: a per-file grant that only the brand administrator can get, that covers one `edit_drive_file` call and is revoked by it (`drive_edit._finish_truth_edit`). (2) The assistant suggests: `propose_truth_change` (`services/agent/truth_tools.py`, `services/truth_proposals.py`, table `truth_proposals`) raises a `truth_proposal` approval for the administrator on the hub with the entry, the suggested wording, the reason and the evidence; approving calls `drive_edit.apply_approved_truth_change`, which refuses if the wording is no longer in the file exactly once or the change would pass the context size cap. A rejected suggestion is found again by its fingerprint (file, wording out, wording in) and not re-raised. **An audit** is path (2) in bulk, for the administrator only: `audit_company_truth` refreshes the local copy from Drive, returns it section by section with the protocol to follow, and sets `ToolContext.truth_audit`, after which `dispatch_tool` refuses `search_web` and `fetch_page` for the turn; `submit_truth_audit` sends the list (`truth_proposals.submit_audit`, hub route `POST /truth-proposals/audit`), which checks each item on its own, drops web-sourced evidence, and raises one `truth_audit` approval grouped by file. `ResolveApprovalRequest.selections` carries which items were ticked and their wording; a bare approve is refused before it is recorded (`check_audit_decision`), and `decide_audit` writes each file once through `drive_edit.apply_approved_truth_changes`, raises one `truth_edit_review` per file changed, and marks unticked items rejected. The card is `components/approvals/TruthAuditList.tsx`. Copies of a truth file and uploads into the truth folder are refused for everyone. **Each install's copy** (`company.profile_md`, at most `MAX_COMPANY_CONTEXT_CHARS`) is re-read from Drive at startup, every `REFRESH_EVERY_SECONDS` (`main._company_context_sync_loop`), where a change is decided (`truth_proposals.decide`/`decide_audit`, `drive_edit.settle_truth_review`), and on a desktop whose owner decided one on the hub through the proxy (`routers/hub.py` calls `company_context.refresh_soon`). The timer follows Drive, so a change still waiting on keep or undo is carried too, and so is the undo. `TRUTH_CONFLICT_NOTE` and `DOCUMENT_INFERENCE_NOTE` in `guardrails.py` are the standing rules that go with this.

**Decks beyond their text** (`services/decks/`). `deck_elements.py` turns the Slides API's page elements into what the agent is shown: every picture, shape, table, line and group with its id and its box in inches (a group's children are placed relative to it, so transforms are composed; a table's box comes from its columns and rows, its stated size is a placeholder). `read_deck` lists them; `look_at_slide` fetches a slide's thumbnail (`presentations.pages.getThumbnail`) or one picture's `contentUrl` and passes it to `document_extraction.extract_document`, so the agent is told what a picture is of. `edit_drive_file` has the Slides modes, all behind the same per-file grant: `delete_element` (any element; `delete_shape` still dispatches), `move_element`, `add_image`, `copy_image` and `retheme`. **Copying a picture** between decks (`slide_images.py`) is `createImage` given the source picture's short-lived `contentUrl`, with the source's size and transform: the bytes never leave Google and the source deck is only read. A crop cannot be set through the API, so a cropped picture arrives whole and the result says which. **`retheme`** (`retheme.py`) restyles a deck where it is, in two layers: the master's colour scheme and background (best effort: all twelve colours must be sent, and `DARK1`/`LIGHT1` are the text and the page whatever the theme's polarity), then each slide explicitly — background, font and colour of every text (titles the theme's primary, the rest its body), and fills, lines and table cells that would not read on the new background. A colour set on a run that still reads is re-applied after the blanket style. It decides against the colours the deck has when the slide pass runs, so it works when Google refuses the master change. Pure request builders, tested against the JSON of a real deck (`tests/fixtures/slides_deck.json`); `copy_drive_file` (`drive_edit.copy_file`) makes the copy that is restyled, carrying the grant as a conversion does. Things learned from the API: an object id needs five characters; a box holding only its closing line break "has no text" and refuses `updateTextStyle`; a slide reports `propertyState: INHERIT` for a background it does not set itself.

---

## 7. Documents, extraction and the knowledge base

`services/documents/ingestion.py`: SHA-256 dedup → Fernet-encrypted store under `STORAGE_ROOT` → text extraction → chunk (~512 tokens, 64 overlap; newlines and column gaps preserved) → batch embed → `document_chunks`. PDF text is rebuilt **row by row from word coordinates** so statements and invoices keep date, description and amount on one line; pages detected as two-column prose keep block order. DOCX includes tables; XLSX reports every sheet, formula results and cell-fill colours; PPTX includes notes.

Scanned PDFs (< 200 chars of text) and images go to **vision** (`document_extraction.py`): split into ≤ 8-page parts, transcribed concurrently by the `document_extraction` model, re-split when a reply is cut off, stored in `document_extractions` keyed by content hash so the same bytes are never read twice. The `extract_document` tool pages the stored transcription in 30 000-character windows and accepts a schema for structured output (`extraction_schemas.py`).

Chat attachments (`chat_attachments.py`) use the same extractors, store encrypted bytes per conversation, and inject up to 50 k chars per file / 150 k total into the system prompt. Generated files (`routers/files.py`) live in `backend/generated_files/`; a link in a reply becomes a `FileActionCard` (download, open in Workspace, add to KB, pin), and `/api/files/` links are intercepted so the window never navigates to the backend.

---

## 8. Frontend

React 19, TypeScript 5.9, Vite 8, Tailwind 4 (CSS-first: theme in `src/index.css` `@theme`, no `tailwind.config`), shadcn/ui, TanStack Query (server state), Zustand (client state), React Router 7. `@/` → `src/`.

- **Workbench shell** (`lib/workbench.ts`, `components/layout/`): left rail (Today, Gerry, Projects, Tasks, Team, Mail, Knowledge, Calendar, Compliance, Finance — filtered by `features`), recent places, You menu, Ctrl+K search, peek drawer, Gerry side panel bound to the open project. Phone layout under 768 px on the hub.
- **Pages** (`src/pages/`, lazy-loaded): Dashboard (Today), Chat, Projects / ProjectSpace / Portfolio, Tasks, Team, Inbox / Emails / Contacts, Documents / Search / GeneratedFiles, Calendar, Meetings, Regulatory, Research / ResearchBrowser, Budgets, Erp, Workrooms, ScheduledTasks, Assistant, Waiting, Settings, Users, Audit, Backups, Agents, Login.
- **Auth:** JWT in `localStorage`, refresh via the Axios interceptor (`api/client.ts`). On the hub IAP has already authenticated; the backend trusts the IAP header and issues the same JWT.
- **External links** (`lib/externalLinks.ts`): a capture-phase click handler — real web links open in the system browser through `window.pywebview.api.open_external`; `/api/files/` links download with the session and hand the file to the OS; everything else stays in the window.
- **Native bridge** (`window.pywebview.api`): `open_external`, `save_file`, the research-browser methods (`browser_open / navigate / fit / capture / …`).
- **Settings pattern:** `localSettings` accumulates edits; save → `PUT /settings` → invalidate `["settings"]`.
- **version.ts:** `BUILD_NUMBER`, `BUILD_DATE` and the in-app changelog shown in What's New; the "seen" marker is stored server-side so it survives reinstalls.

---

## 9. Desktop launcher

`launcher.py` is one file, platform-branched (`IS_WINDOWS` / `IS_MAC`):

1. Reads `brand/brand.json`; exports `POSTGRES_*` / `DB_*_ROLE` for compose.
2. **Auto-update** (installed copies): `GET …/releases/latest` with the token in `update_token.txt`; if newer, downloads `<setup_name>.exe` / `<pkg_name>.pkg` and hands off to `scripts/apply_update.ps1|.sh`, which installs silently and relaunches. Two failed attempts at the same version stop the retry loop (`update_attempt.json`). Developer checkouts `git fetch` and fast-forward instead.
3. Starts Docker if needed, `docker compose up -d`, waits for Postgres, runs `alembic upgrade head`, starts uvicorn and Vite **in their own process groups** (POSIX) so teardown kills the whole tree.
4. Creates the pywebview window (WinForms/WebView2 on Windows, Cocoa/WKWebView on macOS) at the last saved size and position — restored only if it lies inside the primary screen on macOS — shows the splash, and loads `localhost:5173` when `/health` answers.
5. Poll thread: the control file (`restart`, `stop`, `update` from Settings → System) and a guard that reloads the app if the window ever leaves it.
6. Close: Windows asks to confirm (the tray icon also offers Stop/Restart); macOS treats close as quit. `atexit` and SIGTERM/SIGINT/SIGHUP all run `_stop_all()` (services, ports, `docker stop`) with a 12-second watchdog.

Window state, launcher log and control file are in `backend/logs/`. The Research Browser is a second pywebview window, owned by the main one on Windows.

---

## 10. The hub

One GCE VM (`hub`, e2-standard-2, Ubuntu 24.04, no external IP, Cloud NAT) runs `pmi_postgres` and `pmi_api` from `docker-compose.yml` under `/opt/littlegerry`, behind an HTTPS load balancer (backend service `hub-backend`, named port `http:8000`, health check `/health/live`, 3600 s timeout for WebSockets) with IAP enabled for the company's Workspace domain and a *programmatic* OAuth client for the desktop.

- **Bring-up:** `scripts/hub-startup.sh` runs on boot from instance metadata (`project, region, registry, image, hub-domain, iap-audience, backup-bucket, db-*, api-container, postgres-container, vapid-subject, gbrain-image`; PMI defaults). It pulls secrets from Secret Manager into `/opt/littlegerry/.env` (never `source`d — values are read with `sed`), renders compose and the init SQL, installs `backup.sh` (nightly cron → GCS: `pg_dump` + `/data` tarball) and `restore.sh`, and starts the stack. There is no auto-migrate: the deploy script runs alembic.
- **Deploy:** `scripts/hub/deploy-hub.ps1 [-Tag X] [-Migrate] [-UpdateStartupScript] [-VerifyOnly]` (bash twin `.sh`): backup → registry login → pull → optional `alembic upgrade head` as the DB superuser (Postgres brought up first) → `compose up -d --force-recreate api` → verify image digest, alembic head and `/health/live` (polled for 60 s). All coordinates come from `brand.gcp.*`.
- **Image:** `backend/Dockerfile` — `python:3.14-slim-trixie` (Debian 13: OpenSSL 3.5, current `ca-certificates`) with the frontend built in a `node:24-slim` stage, which copies `brand/` to `/brand` because `vite.config.ts` reads `../brand/brand.json` (until 5.44.2 it did not, so every hub's web app was built on the defaults, with the opt-in features off; a `--mode hub` build with no brand file now fails); `.dockerignore` excludes `backend/assets/` except `starter/`. Build with `--platform linux/amd64` (buildx) — an arm64 Mac would otherwise build an image the VM cannot run.
- **Roles:** `superuser` owns migrations; `app_role` is what the API connects as (owner of every table since migration 051; `audit_events` append-only); `audit_role` may read and insert audit rows.
- **Desktop ↔ hub:** `services/hub/` — the desktop obtains an IAP-scoped credential once per machine, then proxies project/task/budget/Team/conversation calls; nothing is cached locally; an amber bar reports unreachability. Conversations are mirrored both ways by id.
- **GBrain (optional):** a hub whose instance sets `gbrain-image` also runs a `gbrain` container ([GBrain](https://github.com/garrytan/gbrain), built by `gbrain/Dockerfile` from a pinned upstream commit) serving MCP at `http://gbrain:3131/mcp` on the compose network only — no published port. `hub-startup.sh` provisions its own database and non-superuser role on the same Postgres (`provision_gbrain_db`: extensions, `BYPASSRLS`, and the event trigger its schema needs a superuser for) and starts it last, behind the `gbrain` compose profile, so a failure there never stops the hub and `deploy-hub` never touches it. `backup.sh` dumps that database to `gbrain/` in the bucket. Gerry uses it through three tools (`services/agent/brain_tools.py`: search, record, withdraw), registered only when the brand's `company_brain` feature is on. `services/company_brain.py` is the one place that talks to it: over MCP on the hub (`GBRAIN_MCP_URL` / `GBRAIN_MCP_TOKEN`), and from a desktop through the hub's `/brain` routes, where the hub stamps who recorded each fact from its own session. With the brand's `brain_conversations` feature also on, the hub stores a searchable copy of each conversation it holds in the brain (`services/brain_conversations.py`, table `brain_conversation_archives`), returned only to people who can open that conversation; that needs a database-only brain, which the hub checks before it stores anything. Runbook: [docs/GBRAIN.md](docs/GBRAIN.md).

---

## 11. Database and migrations

PostgreSQL 16 + pgvector, 56 tables. Domains: identity (`users`, `user_sessions`, `user_settings`, `google_credentials`, `google_sync_state`), conversation (`conversations`, `messages`, `agent_runs`, `conversation_attachments`, `approval_intents`), knowledge (`documents`, `document_chunks`, `document_categories`, `document_extractions`, `research_*`, `browser_bookmarks`), work (`projects`, `project_members`, `project_links`, `project_item_custody`, `project_canvases`, `canvas_nodes` / `canvas_edges`, `tasks`, `task_dependencies`, `task_comments`, `workrooms`, `workroom_items`, `workroom_journal`, `scheduled_tasks`, `assistant_suggestions`, `briefings`), finance (`budgets`, `budget_folders`, `budget_references`, `erp_connections`), communication (`email_drafts`, `meeting_notes`, `team_channels`, `team_channel_members`, `team_messages`, `device_tokens`, `push_subscriptions`, `notifications`), compliance (`regulatory_documents`, `regulatory_nodes`, `capas`, `risk_items`), platform (`system_settings`, `model_routing_rules`, `drive_edit_grants`, `hub_links`, `feedback`, `audit_events`).

Migrations are hand-written in `backend/migrations/versions/` (`001` … `051`). Rules:

- `revision` / `down_revision` are three-digit strings; one file per release that changes the schema.
- Every `CREATE TABLE` is followed by `ALTER TABLE … OWNER TO {APP_ROLE}` (from `migrations._roles`). Migration 051 repaired every table that had missed this and set default privileges, so a forgotten transfer is no longer fatal — keep doing it anyway.
- `env.py` resolves the URL as `DATABASE_URL_SYNC` env → `backend/.env` → `alembic.ini` (PMI's dev default). Desktop installs run `alembic upgrade head` on every launch; the hub runs it from `deploy-hub -Migrate`.
- Test a new migration up and down on a scratch database (`create database lg_mig_test`, point `DATABASE_URL_SYNC` at it) before committing; the hub deploy has no rollback.

---

## 12. Security model

- The backend binds to `127.0.0.1` on the desktop; on the hub only IAP reaches port 8000 (the firewall allows the health-check ranges and IAP's SSH range).
- Sign-in is Google SSO only, restricted to the brand's `domains`; IAP enforces the same on the hub. Accounts auto-provision; the first account on an empty database or the brand's `admin_email` is admin; everyone else is a full-access member with per-user regulatory write.
- Secrets: JWT secret, Fernet key and API keys in the OS keyring (desktop) or Secret Manager → `.env` (hub). Never in the database, never in git. `backend/google_credentials.json`, `google_token.json`, `google_stt_sa.json`, `update_token.txt` and `installer/cert/*.pfx` are gitignored; the OAuth client and STT key are distributed through the app-clients Drive folder.
- Documents and chat attachments are Fernet-encrypted at rest; backups (`.lgbackup`) decrypt on export and re-encrypt on import so the key never leaves the machine.
- Every consequential agent action is an `approval_intents` row; `audit_events` is hash-chained and append-only for the app role.
- Drive restrictions (feature `drive_restrictions`): the QMS folder and `*draft*` files are withheld unless the user explicitly asks and confirms; Drive edits need a per-file grant (`drive_edit_grants`).
- Rate limiting (`slowapi`), CORS limited to the app origins; the research browser only hands over page text the user explicitly captures.

See [SECURITY.md](SECURITY.md) for the threat model and reporting.

---

## 13. Testing and gates

```
backend\.venv\Scripts\python.exe -m pytest backend\tests --noconftest -p no:cacheprovider -q
    # 130 passed; 81 errors = DB-backed tests without a live database (the baseline)
cd frontend && node node_modules\typescript\bin\tsc -p tsconfig.app.json --noEmit
cd frontend && node node_modules\vite\bin\vite.js build
backend\scripts\_brand_probe.py dump <out.json>     # PMI identity probe: compare HEAD vs working tree
```

There is no ESLint configuration; `tsc` is the frontend gate. New backend behaviour gets a test in `backend/tests/` that runs without a database where possible (`test_pdf_layout.py`, `test_erp.py`, `test_design_tokens.py` are the pattern).

**Provider SDK upgrades** (`anthropic`, `openai`): the import check and the unit tests are not enough — SDK 2.x removed `temperature` from `messages.stream()` and every chat failed for two days (5.29.0 → 5.30.1). `tests/test_anthropic_client.py` binds the wrapper's kwargs against the installed SDK's real signatures and catches that class of break; still make one live call through each wrapper path (`chat_stream` and `chat`) with a real key before publishing a release that bumps a provider SDK's major version.

---

## 14. Releasing

Every release is one commit on `master` (mirrored to `dev/v1.5`) and one GitHub release. In order:

1. **Docs gate.** `CHANGELOG.md` entry (`### vX.Y.Z · build N — date`); `USER_GUIDE.md` / `README.md` where behaviour changed; `frontend/src/version.ts` (`BUILD_NUMBER`, `BUILD_DATE`, a plain-English changelog entry); `VERSION` (no trailing newline); `installer/setup.iss` `AppVersion`.
2. **Gates** (§13); commit with a message file (`git commit -F`); push `master` and `master:dev/v1.5`.
3. **Installer.** `powershell -ExecutionPolicy Bypass -Command "$defs = & installer\brand-defines.ps1; & iscc.exe /Q @defs installer\setup.iss"` → `installer\Output\LittleGerry_Setup.exe` (Inno Setup 7 at `C:\Program Files\Inno Setup 7\`, or 6 at `C:\Program Files (x86)\Inno Setup 6\`; both compile the script); sign with `installer\cert\2-Sign-LittleGerry.ps1` (PMI's PFX, interactive); verify `Get-AuthenticodeSignature` is `Valid`.
4. **Hub image.** With the Cloud SDK on PATH (so `docker-credential-gcloud` resolves): `docker build -f backend/Dockerfile -t <registry>/<project>/littlegerry/backend:X.Y.Z -t …:latest .`, push both tags, confirm the digest line.
5. **Hub deploy.** `scripts\hub\deploy-hub.ps1 -Tag X.Y.Z [-Migrate]`; confirm digest, alembic head, `health=200`.
6. **Publish.** `gh release create vX.Y.Z installer\Output\LittleGerry_Setup.exe Trust-Little-Gerry.bat --target master --title "Little Gerry X.Y.Z" --notes-file notes.md`. `macos-release.yml` builds, signs and notarises `LittleGerry.pkg` and attaches it; `windows-release.yml` sees the exe already present and does nothing (for a fork it builds and signs instead). **Both jobs wait for approval**: Actions → the run → *Review deployments* → `release` → *Approve* — the signing secrets live in that environment (required reviewer: the owner; refs `v*` only). The dispatch must be on the tag ref.
7. Installed copies pick the release up at next launch — after verifying the installer's signature against `brand.json` (`windows.cert_thumbprints` / `macos.team_ids`; docs/AUTO_UPDATE.md "The signature gate"). A new signing certificate goes into that list one release *before* it is first used.

**Steps 3 to 6 in one run:** `scripts\finish-release.ps1 [-CheckOnly] [-Migrate] [-SkipHub] [-NotesFile path]`, once the release commit is on `origin/master` and the notes are in `installer\Output\notes-X.Y.Z.md`. It compiles, signs (asks for the PFX password), and goes no further unless the installer it just built reports the version in `VERSION` and passes `update_verify.py`; then hub image, hub deploy (must report `health=200`), publish, and a download of the published installer to confirm it is the signed file. Doing these by hand has twice put the wrong file in front of the signing step or the release (the previous build signed; an unsigned build published). `-CheckOnly` runs the checks and stops. `scripts\publish-release.ps1` is the older one-step script: it makes its own version-bump commit and skips the hub, so it does not fit this process.

A company fork does steps 1–2 by merging upstream and 3–6 entirely in CI: `gh release create v$(cat VERSION)` is the whole release.

---

## 15. Operating a company's copy

A second company runs the same code from its own private repository, GCP project and hub. Nothing of theirs lands in PMI's repository; PMI's fixes flow to them through git.

- **First setup:** `scripts/new-company/bootstrap.ps1` (Windows PowerShell or `pwsh` on macOS; `-DryRun`, `-Answers file.json`, `-SkipHub`). Run it from a fresh clone made for that company: it refuses a folder that already holds another company's signing certificate or keys, because it would overwrite that `brand.json` and upload that certificate to the new repository. Signs in to `gh` and `gcloud`, creates the private repository from the checkout, writes `brand/brand.json`, creates the GCP project (billing picked from a list), enables APIs, creates the STT service account/bucket/key and the Drive-backup bucket, sets `UPDATE_TOKEN`, creates the self-signed signing certificate (Windows store or `openssl`) and the Actions secrets, builds and pushes the `linux/amd64` image, creates Secret Manager secrets (db/JWT/Fernet generated; validated API-key prompts), the VM, NAT, load balancer, managed certificate, static IP and IAP (domain grant + programmatic client). Console steps remain for the OAuth consent screen, the three OAuth clients and the DNS record. Re-runnable; detects `iam.disableServiceAccountKeyCreation` and offers to lift it for the project.
- **Adding the hub later:** a company that ran the bootstrap with `-SkipHub` (or no `hub_url`) re-runs it with an answers file built from its existing `brand.json` so the desktop identity (AppId) is unchanged. The operator runbook is [docs/HUB_SETUP.md](docs/HUB_SETUP.md).
- **Taking PMI's releases — by itself:** `sync-upstream.yml` runs daily on the fork. It merges upstream's **latest release tag** (not master) into the fork's default branch, and when the merge is clean it publishes `v<VERSION>` and dispatches the two installer workflows directly (a release made with `GITHUB_TOKEN` does not fire `release:` triggers). Installed copies update at their next launch. Only a conflict stops it: the merge goes to a `sync/upstream-*` branch with a pull request (or, if the repository forbids Actions-made PRs, a warning naming the branch). `brand/brand.json` keeps the fork's version; workflow files, `VERSION`, `CHANGELOG.md`, `version.ts` and `setup.iss` take upstream's. Needs the `UPSTREAM_REPO` variable (set by the bootstrap); `UPSTREAM_AUTO_RELEASE=false` restores review-first PRs. A fork on the pre-5.27.1 workflow has to take one release by hand (`update-from-upstream.ps1`, or merge + `gh release create`) before the new workflow is the one running.
- **Taking PMI's releases — by hand:** `scripts/new-company/update-from-upstream.ps1` merges `upstream/master` (workflow files take upstream, `brand.json` stays), pushes, runs `gh release create v<VERSION>`, then for the hub: checks the API-key secrets for bad pastes, rebuilds and pushes the image, `deploy-hub -UpdateStartupScript` + `-Migrate`, re-runs the startup script and a backup, and counts permission errors in the API log. On macOS: `pwsh ./scripts/new-company/update-from-upstream.ps1`.
- **Roles on a fresh database:** the first sign-in becomes administrator; the brand's `admin_email` is promoted on sign-in; administrators promote others on the Users page.
- **Signing:** Windows installers are signed in CI from `WINDOWS_CERT_PFX_BASE64` / `WINDOWS_CERT_PASSWORD` (the runner trusts the self-signed certificate before checking); `Trust-Little-Gerry-<slug>.bat` installs the public certificate on users' PCs. macOS signing and notarisation need the five `MACOS_*` secrets from an Apple Developer account; without them the `.pkg` is unsigned and users right-click → Open. All of these, plus `UPDATE_TOKEN`, are **environment** secrets on `release` (the bootstrap creates it with the administrator as required reviewer), so every installer build pauses for the administrator's approval under Actions — including the ones `sync-upstream.yml` starts. The certificate's thumbprint and the Apple Team ID are pinned in `brand.json`; installed copies refuse an update signed by anything else. A fork that predates the environment keeps working — `environment: release` is auto-created without rules and `secrets.*` still falls back to repository secrets — until the administrator re-runs the bootstrap (or creates the environment and moves the secrets by hand) and gains the approval step.

Noctu (the first white-label) ran this path in October 2026; their four reports produced the fixes in 5.26.0 – 5.26.1 (see `CHANGELOG.md`).

---

## 16. Conventions

- Facts, not fluff — in code comments, the changelog, docs and anything the agent says. State what happened; a why-clause only when it is not obvious.
- PMI must not change: run the brand probe when touching prompts, tool text or defaults; keep PMI's values as the compiled-in defaults.
- Every table-creating migration transfers ownership to `APP_ROLE`.
- Tool results are honest about what was read; long content is paged, never truncated silently.
- Scripts are re-runnable: check what exists before creating it.
- `*.ps1` / `*.bat` are CRLF, `*.sh` / `*.command` are LF (`.gitattributes`); PowerShell files that must run under Windows PowerShell 5 are ASCII or carry a UTF-8 BOM.
- Commit messages: imperative subject with an area prefix, body from a message file. Push `master` and `master:dev/v1.5`.

---

## 17. Known issues and debt

| Area | Note |
|---|---|
| Frontend in the shipped app | Both platforms run the Vite dev server on `localhost:5173` inside the installed app (bound to loopback). A static build served by the backend is intended but not scheduled. |
| Tests | 81 DB-backed tests error without a live Postgres; the suite is run with `--noconftest`. A containerised test database would turn them green. |
| Native PDF to Claude | Chat attachments are sent as extracted text, not as `document` blocks; row-preserving extraction (5.25.0) covers statements and invoices, but a native path would help for complex layouts. |
| macOS tray | pywebview's Cocoa backend owns the main thread, so there is no tray icon on macOS; close = quit. |
| bootstrap | PowerShell only (runs under `pwsh` on macOS/Linux); no bash twin. |
| Ollama | Supported as a provider but untested against current models. |
