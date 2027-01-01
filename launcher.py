"""
Little Gerry — silent launcher.

* Shows a branded splash screen while all services start
* Runs backend, frontend, Docker, and Ollama with no visible terminal windows
* Sits in the system tray; double-click = open app, right-click = Stop / Open
* Errors are logged to backend/logs/launcher.log
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import update_verify  # sibling module; shipped by the installer next to this file

ROOT         = Path(__file__).parent
BACKEND_DIR  = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
LOGO_PATH    = ROOT / "Spaceman on Black BG.png"


def _load_brand() -> dict:
    """brand/brand.json (same file the backend reads); PMI's values when absent."""
    defaults = {
        "slug": "littlegerry",
        "product_name": "Little Gerry",
        "company_name": "Precisian Medical Instruments",
        "company_short": "PMI",
        "github_repo": "soulenya/pmi-agent",
        "data_dir_name": ".pmi-agent",
        "windows": {"setup_name": "LittleGerry_Setup", "install_dir_name": "Little Gerry"},
        "macos": {"pkg_name": "LittleGerry"},
        "db": {"name": "pmi_dev", "superuser": "pmi", "postgres_container": "pmi_postgres"},
    }
    try:
        raw = json.loads((ROOT / "brand" / "brand.json").read_text(encoding="utf-8"))
    except Exception:
        return defaults
    out = dict(defaults)
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


BRAND = _load_brand()
SETUP_NAME = str(BRAND["windows"].get("setup_name") or "LittleGerry_Setup")
PKG_NAME   = str(BRAND["macos"].get("pkg_name") or "LittleGerry")
PG_CONTAINER = str(BRAND["db"].get("postgres_container") or "pmi_postgres")
PG_USER      = str(BRAND["db"].get("superuser") or "pmi")
PG_DB        = str(BRAND["db"].get("name") or "pmi_dev")
DATA_DIR_NAME = str(BRAND.get("data_dir_name") or ".pmi-agent")

# docker-compose.yml interpolates these (defaults are PMI's) — export them so
# every `docker compose` call from the launcher names the brand's containers.
for _k, _v in {
    "POSTGRES_CONTAINER": PG_CONTAINER,
    "POSTGRES_USER": PG_USER,
    "POSTGRES_DB": PG_DB,
    "DB_APP_ROLE": str(BRAND["db"].get("app_role") or "pmi_app"),
    "DB_AUDIT_ROLE": str(BRAND["db"].get("audit_role") or "pmi_audit"),
}.items():
    os.environ.setdefault(_k, _v)

# ── platform abstraction ─────────────────────────────────────────────────────
IS_WINDOWS = (os.name == "nt")
IS_MAC     = (sys.platform == "darwin")

if IS_WINDOWS:
    VENV_PYTHON = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
else:
    VENV_PYTHON = BACKEND_DIR / ".venv" / "bin" / "python"

# Per-platform release asset + apply-update script used by the installed-copy
# auto-updater (see _auto_update_release / _launch_updater).
if IS_WINDOWS:
    UPDATE_ASSET_NAME  = f"{SETUP_NAME}.exe"
    UPDATE_TARGET_NAME = f"{SETUP_NAME}_update.exe"
    APPLY_SCRIPT       = ROOT / "scripts" / "apply_update.ps1"
elif IS_MAC:
    UPDATE_ASSET_NAME  = f"{PKG_NAME}.pkg"
    UPDATE_TARGET_NAME = f"{PKG_NAME}_update.pkg"
    APPLY_SCRIPT       = ROOT / "scripts" / "apply_update.sh"
else:
    UPDATE_ASSET_NAME  = ""
    UPDATE_TARGET_NAME = f"{PKG_NAME}_update.bin"
    APPLY_SCRIPT       = ROOT / "scripts" / "apply_update.sh"

HEALTH_URL    = "http://127.0.0.1:8000/health"
APP_URL       = "http://localhost:5173"
CONTROL_FILE  = BACKEND_DIR / "logs" / "launcher_cmd.txt"
WINDOW_STATE_FILE = BACKEND_DIR / "logs" / "window_state.json"


def _load_window_state() -> dict:
    """Window geometry saved on the last close (empty dict if none/invalid)."""
    try:
        data = json.loads(WINDOW_STATE_FILE.read_text(encoding="utf-8"))
        w, h = int(data["width"]), int(data["height"])
        x, y = int(data["x"]), int(data["y"])
        if w < 900 or h < 600:
            return {}
        # Drop positions captured while minimized (Windows reports -32000).
        if x < -10000 or y < -10000:
            return {"width": w, "height": h}
        return {"width": w, "height": h, "x": x, "y": y}
    except Exception:
        return {}


def _save_window_state(win) -> None:
    """Persist current window geometry so the next launch restores it."""
    try:
        x, y, w, h = win.x, win.y, win.width, win.height
        if w < 200 or h < 200 or x < -10000 or y < -10000:
            return  # minimized / bogus geometry — keep the previous state
        WINDOW_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        WINDOW_STATE_FILE.write_text(
            json.dumps({"x": x, "y": y, "width": w, "height": h}),
            encoding="utf-8",
        )
    except Exception:
        pass


def _no_window_kwargs() -> dict:
    """Popen/run kwargs that hide a console window on Windows (no-op elsewhere)."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _service_kwargs() -> dict:
    """Popen kwargs for the backend/frontend services.

    On POSIX each service gets its own process group so teardown can kill the
    whole tree (``npm run dev`` -> node -> esbuild) rather than only the shell.
    """
    if IS_WINDOWS:
        return _no_window_kwargs()
    return {"start_new_session": True}


def _terminate_service(p: subprocess.Popen) -> None:
    if IS_WINDOWS:
        p.terminate()
        return
    import signal
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except Exception:
            pass


# Auto-update (installed copies pull signed installers from the private repo's
# Releases using a read-only token baked in at build time).
GITHUB_RELEASES_API = f"https://api.github.com/repos/{BRAND['github_repo']}/releases/latest"
VERSION_FILE        = ROOT / "VERSION"
UPDATE_TOKEN_FILE   = ROOT / "update_token.txt"
_DEPS_TIMEOUT       = 300    # seconds, per dependency command

# Oldest Node.js this release runs on. Node carries its own root-certificate
# list (the eMudhra roots were pulled in 24.22.1) and reaches the network for
# npm, so an old Node on a user's PC is a security hole no app update closes
# by itself. Below this the launcher runs scripts/upgrade-node.* once a day.
NODE_MIN = (24, 22, 1)
NODE_MARKER_FILE = BACKEND_DIR / "logs" / "node_upgrade.json"

_procs: list[subprocess.Popen] = []
_status_text = "Initializing..."
_status_step = 0
_ready       = threading.Event()
_win_ref     = None          # set to webview.Window once created
_icon_ref    = None          # set to pystray.Icon once created
_skip_close_confirm = False  # set True by tray "Stop" to skip second dialog
_browser_win = None          # second window used by the in-app research browser
_browser_lock = threading.Lock()
_browser_owned = [False]           # research window parented to the main window (Windows)
_browser_actions: list[str] = []   # button presses from the in-page floating bar
_browser_following = [False]       # so an injected bar renders the right label


# ── helpers ──────────────────────────────────────────────────────────────────

def _set_status(text: str, step: int | None = None) -> None:
    global _status_text, _status_step, _win_ref
    _status_text = text
    if step is not None:
        _status_step = step
    # Push update into the pywebview loading page
    if _win_ref is not None:
        try:
            _win_ref.evaluate_js(
                f"var s=document.getElementById('s'),f=document.getElementById('f');"
                f"if(s)s.textContent={json.dumps(text)};"
                f"if(f)f.style.width='{min(max(_status_step,0),6)/6*100:.0f}%';"
            )
        except Exception:
            pass


def _run(cmd: str, cwd: str | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd, cwd=cwd, shell=True,
            capture_output=True, timeout=timeout, **_no_window_kwargs(),
        )
    except subprocess.TimeoutExpired:
        # Treat a timeout like a failed command — callers only inspect
        # returncode/stdout, and this keeps shutdown from ever blocking.
        return subprocess.CompletedProcess(cmd, 124, b"", b"")
    except Exception:
        return subprocess.CompletedProcess(cmd, 1, b"", b"")


def _kill_port(port: int) -> None:
    if IS_WINDOWS:
        r = _run(f'netstat -aon | findstr ":{port} "', timeout=10)
        for line in r.stdout.decode(errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 5 and f":{port}" in parts[1]:
                _run(f"taskkill /f /pid {parts[4]}", timeout=10)
    else:
        # macOS / Unix: find the PID(s) bound to the port and kill them.
        r = _run(f"lsof -ti tcp:{port}", timeout=10)
        for pid in r.stdout.decode(errors="ignore").split():
            if pid.strip():
                _run(f"kill -9 {pid.strip()}", timeout=10)



def _health_ok() -> bool:
    try:
        urllib.request.urlopen(HEALTH_URL, timeout=3)
        return True
    except Exception:
        return False


def _log_error() -> None:
    try:
        log_dir = BACKEND_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "launcher.log", "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.datetime.now()} ---\n")
            traceback.print_exc(file=f)
    except Exception:
        pass


def _log(text: str) -> None:
    try:
        log_dir = BACKEND_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "launcher.log", "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.datetime.now()} ---\n{text}\n")
    except Exception:
        pass


# ── service startup (runs in background thread) ───────────────────────────────

def _parse_version(text: str) -> tuple[int, int, int]:
    """Parse a version string like 'v1.2.3' or '1.2.3' into a comparable tuple."""
    cleaned = (text or "").strip().lstrip("vV")
    nums: list[int] = []
    for part in cleaned.split(".")[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def _local_version() -> tuple[int, int, int]:
    try:
        return _parse_version(VERSION_FILE.read_text(encoding="utf-8"))
    except Exception:
        return (0, 0, 0)


def _update_token() -> str | None:
    """Return the read-only GitHub token baked into the installer, if present."""
    try:
        if not UPDATE_TOKEN_FILE.exists():
            return None
        token = UPDATE_TOKEN_FILE.read_text(encoding="utf-8").strip()
        if not token or token.startswith("PASTE_"):
            return None
        return token
    except Exception:
        return None


def _bundled_tls_context() -> ssl.SSLContext | None:
    """The certificate authorities that ship with the app (certifi), or None without it."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return None


def _open_url(req: urllib.request.Request, timeout: float):
    """urlopen for the update check and the installer download.

    On Windows, Python trusts the whole Windows certificate store, including
    the intermediate certificates Windows keeps from past connections. When
    one of those has expired and a site's chain runs through the same name,
    OpenSSL takes the stored copy and refuses a chain every browser accepts.
    GitHub moved to a chain through ISRG Root X2 in December 2026; PCs holding
    the cross-signed copy that expired in 2025 then failed this check on every
    launch, said nothing, and never updated again.

    So a certificate refusal is tried once more against the list that ships
    with the app. Nothing is trusted that was not before: the connection is
    still verified, and the installer's signature is still checked after it.
    """
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except (urllib.error.URLError, ssl.SSLCertVerificationError) as exc:
        reason = exc if isinstance(exc, ssl.SSLCertVerificationError) else getattr(exc, "reason", None)
        if not isinstance(reason, ssl.SSLCertVerificationError):
            raise
        context = _bundled_tls_context()
        if context is None:
            raise
        _log(
            "update: this computer's certificate store refused the connection "
            f"({getattr(reason, 'verify_message', '') or reason}); checking it against the app's own list instead"
        )
        return urllib.request.urlopen(req, timeout=timeout, context=context)


# Failed-update loop breaker: the apply script ALWAYS relaunches the app (so a
# failed install never leaves Gerry permanently down), but if the install fails
# repeatedly (e.g. the user declines the UAC elevation prompt) the relaunched
# old version would immediately re-download and retry forever. The launcher
# records every attempt here; the apply script deletes the marker on a
# successful install. Two failed attempts at the same version within 24h stops
# auto-retrying and starts the current version instead.
UPDATE_MARKER_FILE = BACKEND_DIR / "logs" / "update_attempt.json"


def _load_update_marker() -> dict:
    try:
        return json.loads(UPDATE_MARKER_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _record_update_attempt(version_str: str, last_error: str | None = None) -> None:
    try:
        marker = _load_update_marker()
        attempts = marker.get("attempts", 0) + 1 if marker.get("version") == version_str else 1
        UPDATE_MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "version": version_str,
            "attempts": attempts,
            "last_attempt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        if last_error:
            record["last_error"] = last_error
        UPDATE_MARKER_FILE.write_text(json.dumps(record), encoding="utf-8")
    except Exception:
        _log_error()


def _too_many_failed_attempts(version_str: str) -> bool:
    marker = _load_update_marker()
    if marker.get("version") != version_str or marker.get("attempts", 0) < 2:
        return False
    try:
        last = datetime.datetime.fromisoformat(marker.get("last_attempt", ""))
        age_h = (datetime.datetime.now(datetime.timezone.utc) - last).total_seconds() / 3600
    except Exception:
        age_h = 0.0
    return age_h < 24


def _launch_updater(apply_script: Path, target: Path) -> None:
    """
    Hand off to the platform's apply-update script as a process that OUTLIVES
    this launcher so it can replace files after we exit.

    macOS / Unix: there is no kill-on-close Job Object, so a detached session
    (start_new_session=True → setsid) reliably survives the parent's os._exit().

    Windows: the launcher (pythonw.exe) frequently runs inside a Windows Job
    Object with kill-on-close semantics. A child created with subprocess.Popen —
    even with DETACHED_PROCESS or CREATE_BREAKAWAY_FROM_JOB — joins (or fails to
    break out of) that job and is killed the instant this process calls
    os._exit(0), before apply_update.ps1 can run (its log file is never even
    created — confirmed in the field and in a controlled kill-on-close-job repro).
    os.startfile() uses ShellExecute, so the new process is created by the shell
    (Explorer) — parented OUTSIDE our job — and runs in the interactive desktop
    (so the installer's UAC prompt can appear). This is the launch method that
    reliably survives. Fallbacks keep older behaviour if ShellExecute fails.
    """
    if not IS_WINDOWS:
        try:
            subprocess.Popen(
                ["/bin/bash", str(apply_script), str(target), str(ROOT)],
                start_new_session=True, close_fds=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            _log_error()
        return

    ps_args = (
        f'-NoProfile -ExecutionPolicy Bypass '
        f'-File "{apply_script}" -Installer "{target}" -AppDir "{ROOT}"'
    )
    try:
        # show_cmd=0 (SW_HIDE) hides the PowerShell host window; the installer's
        # UAC consent prompt still appears on the secure desktop.
        os.startfile("powershell.exe", arguments=ps_args, show_cmd=0)
        return
    except Exception:
        _log_error()

    # Fallback: detached spawn with job breakaway (best-effort).
    DETACHED = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    CREATE_BREAKAWAY_FROM_JOB = 0x01000000
    args = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(apply_script),
        "-Installer", str(target),
        "-AppDir", str(ROOT),
    ]
    try:
        subprocess.Popen(
            args,
            creationflags=DETACHED | CREATE_BREAKAWAY_FROM_JOB,
            close_fds=True,
        )
    except OSError:
        subprocess.Popen(args, creationflags=DETACHED, close_fds=True)


def _auto_update_release() -> bool:
    """
    Installed-copy updater: check the private repo's GitHub Releases for a newer
    signed installer. If one exists, download it and hand off to apply_update.ps1,
    then signal the caller to exit so files can be replaced.

    Returns True when an update is being applied (caller MUST exit immediately).
    Skips silently on dev checkouts (handled by git via _auto_update) or when no
    update token is present.
    """
    if (ROOT / ".git").exists():
        return False  # developer checkout — uses the git update path instead
    token = _update_token()
    if not token:
        return False
    if not UPDATE_ASSET_NAME:
        return False  # unsupported platform for installed-copy updates
    try:
        _set_status("Checking for updates...", 0)
        req = urllib.request.Request(
            GITHUB_RELEASES_API,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "LittleGerry-Updater",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with _open_url(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        latest = _parse_version(data.get("tag_name", "0.0.0"))
        if latest <= _local_version():
            return False  # already current

        version_str = ".".join(map(str, latest))
        if _too_many_failed_attempts(version_str):
            last_err = str(_load_update_marker().get("last_error") or "")
            if "Application Control" in last_err:
                hint = (
                    "Windows Smart App Control is blocking the installer - turn it "
                    "off under Windows Security > App & browser control > Smart App "
                    "Control, then run 'Update Little Gerry'."
                )
            elif last_err.startswith("signature:"):
                hint = (
                    f"The downloaded installer was not signed by {BRAND.get('publisher') or BRAND['company_name']} "
                    "and was not installed. Tell your administrator."
                )
            else:
                hint = "Run 'Update Little Gerry' to retry."
            _set_status(
                f"Update {version_str} couldn't be installed automatically - "
                f"starting the current version. {hint}",
                0,
            )
            return False

        asset = next(
            (a for a in data.get("assets", []) if a.get("name") == UPDATE_ASSET_NAME),
            None,
        )
        if not asset:
            # Published, but this platform's installer has not been attached yet
            # (the release workflow builds it after publishing).
            _log(f"update {version_str} published without {UPDATE_ASSET_NAME}; will check again next launch")
            _set_status(f"Update {version_str} is published; its installer is still being built. Starting the current version.", 0)
            time.sleep(2)
            return False

        _set_status(f"Downloading update {'.'.join(map(str, latest))}...", 0)
        dl_req = urllib.request.Request(
            asset["url"],
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/octet-stream",
                "User-Agent": "LittleGerry-Updater",
            },
        )
        target = Path(tempfile.gettempdir()) / UPDATE_TARGET_NAME
        # A leftover installer from a previous failed attempt can still be
        # locked (running installer, antivirus scan) - PermissionError on open
        # crashed the launcher in the field. Remove it, or fall back to a
        # unique name.
        try:
            if target.exists():
                target.unlink()
        except OSError:
            target = target.with_name(f"{target.stem}_{os.getpid()}{target.suffix}")
        with _open_url(dl_req, timeout=300) as r, open(target, "wb") as out:
            shutil.copyfileobj(r, out)

        # The installer runs as administrator. Refuse anything not signed by us,
        # even though it came from our own GitHub release: a stolen GitHub
        # login could publish a release, but it cannot sign with our key.
        _set_status(f"Verifying update {version_str}...", 0)
        verdict = update_verify.verify_installer(target, BRAND)
        if not verdict.ok:
            _log(f"update {version_str} REFUSED - {verdict.reason}")
            try:
                target.unlink()
            except OSError:
                pass
            _record_update_attempt(version_str, last_error=f"signature: {verdict.reason}")
            _set_status(
                f"Update {version_str} couldn't be verified as published by "
                f"{BRAND.get('publisher') or BRAND['company_name']} - starting the current version.",
                0,
            )
            time.sleep(3)
            return False
        _log(f"update {version_str} signature OK - {verdict.describe()}")

        _set_status("Installing update...", 0)
        _record_update_attempt(version_str)
        _launch_updater(APPLY_SCRIPT, target)
        return True
    except Exception:
        _log_error()
        return False


def _auto_update() -> None:
    """
    Pull the latest code from GitHub at launch so updates reach every user
    automatically. Safety guards:
      * skips silently if this isn't a git checkout,
      * skips unless the checkout is on ``master`` — the reset below would
        otherwise throw away committed work on a development branch,
      * skips if the working tree is dirty (protects developer machines with
        uncommitted changes from a destructive reset),
      * only runs the heavier dependency install when the code actually changed.
    Database migrations run later, after PostgreSQL is up.
    """
    if not (ROOT / ".git").exists():
        return
    try:
        _set_status("Checking for updates...", 0)

        branch = _run(
            "git rev-parse --abbrev-ref HEAD", cwd=str(ROOT)
        ).stdout.decode(errors="ignore").strip()
        if branch != "master":
            return

        # Don't clobber local work (dev machines / in-progress edits).
        dirty = _run("git status --porcelain", cwd=str(ROOT)).stdout.decode(errors="ignore").strip()
        if dirty:
            return

        _run("git fetch origin", cwd=str(ROOT), timeout=120)
        local = _run("git rev-parse HEAD", cwd=str(ROOT)).stdout.decode(errors="ignore").strip()
        remote = _run("git rev-parse origin/master", cwd=str(ROOT)).stdout.decode(errors="ignore").strip()
        if not local or not remote or local == remote:
            return  # already current

        _set_status("Installing the latest update...", 0)
        _run("git reset --hard origin/master", cwd=str(ROOT))
        # Refresh dependencies to match the new code.
        _run("uv sync", cwd=str(BACKEND_DIR), timeout=300)
        _run("npm install --silent", cwd=str(FRONTEND_DIR), timeout=300)
        _set_status("Update installed.", 0)
    except Exception:
        _log_error()


def _node_version() -> tuple[int, int, int] | None:
    try:
        out = _run("node --version", timeout=20)
        text = out.stdout.decode("utf-8", "ignore") if isinstance(out.stdout, bytes) else str(out.stdout or "")
        if out.returncode != 0 or not text.strip():
            return None
        return _parse_version(text.strip().splitlines()[0])
    except Exception:
        return None


def _ensure_node() -> None:
    """Upgrade Node.js in place when it is below NODE_MIN (see there).

    Windows: one UAC prompt for scripts/upgrade-node.ps1 (winget, machine-wide
    MSI). macOS: Homebrew, no elevation. Tried at most once a day so a declined
    prompt or an offline machine doesn't nag on every launch; the app still
    starts on the old Node either way.
    """
    have = _node_version()
    if have is None or have >= NODE_MIN or have[0] > NODE_MIN[0]:
        return
    try:
        marker = json.loads(NODE_MARKER_FILE.read_text(encoding="utf-8"))
        if time.time() - float(marker.get("at", 0)) < 86400:
            _log(f"node {'.'.join(map(str, have))} is below {'.'.join(map(str, NODE_MIN))}; upgrade tried recently, skipping")
            return
    except Exception:
        pass
    want = ".".join(map(str, NODE_MIN))
    _set_status(f"Updating Node.js to {want}+ (one-time security update)...", 0)
    ok = False
    try:
        if IS_WINDOWS:
            script = ROOT / "scripts" / "upgrade-node.ps1"
            inner = f"-NoProfile -ExecutionPolicy Bypass -File \"{script}\" -MinVersion {want}"
            cmd = (
                "powershell.exe -NoProfile -NonInteractive -Command "
                f"\"$p = Start-Process powershell.exe -ArgumentList '{inner}' -Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode\""
            )
            ok = _run(cmd, timeout=900).returncode == 0
        elif IS_MAC:
            script = ROOT / "scripts" / "upgrade-node.sh"
            ok = _run(f"/bin/bash \"{script}\" {want}", timeout=900).returncode == 0
    except Exception:
        _log_error()
    now = _node_version()
    _log(f"node upgrade {'ok' if ok else 'did not complete'}: {have} -> {now}")
    try:
        NODE_MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        NODE_MARKER_FILE.write_text(json.dumps({"at": time.time(), "ok": ok, "from": have, "to": now}), encoding="utf-8")
    except Exception:
        pass
    if not ok:
        _set_status(f"Node.js is older than {want}; the update didn't finish. Gerry will start anyway - please tell your administrator.", 0)
        time.sleep(4)


def _sync_dependencies() -> None:
    """Reconcile the venv and node_modules with the current code.

    Both commands reach the network, and `npm install` on a slow line can sit
    for many minutes without a single byte of progress. Startup used to wait on
    that with no bound, so a bad connection left the splash on "Checking
    dependencies..." forever. Skip the work entirely unless the manifests
    actually changed, and never wait more than a few minutes when they have —
    stale dependencies cost a feature, a hung launcher costs the whole app.
    """
    manifests = [BACKEND_DIR / "pyproject.toml", FRONTEND_DIR / "package.json"]
    stamp_path = BACKEND_DIR / "logs" / "deps.stamp"
    stamp = None
    try:
        digest = hashlib.sha256()
        for path in manifests:
            digest.update(path.read_bytes())
        stamp = digest.hexdigest()
        previous = stamp_path.read_text(encoding="utf-8").strip()
        try:
            record = json.loads(previous)
        except ValueError:
            record = {"hash": previous, "ok": True}  # the original bare-hash stamp
        if record.get("hash") == stamp:
            # A failed attempt is worth retrying, but not on every single launch:
            # on a bad line it costs minutes each time and never gets further.
            if record.get("ok") or time.time() - record.get("at", 0) < 86400:
                return
    except Exception:
        pass

    _set_status("Checking dependencies — this can take a few minutes after an update...", 0)
    finished = threading.Event()

    def _tick() -> None:
        started = time.time()
        while not finished.wait(5):
            elapsed = int(time.time() - started)
            _set_status(
                f"Checking dependencies — {elapsed // 60}m {elapsed % 60:02d}s "
                "(only needed after an update)", 0
            )

    threading.Thread(target=_tick, daemon=True).start()
    ok = True
    try:
        # --frozen skips re-resolving a lock file that shipped with the code, and
        # the npm flags drop the audit and funding round-trips and answer from the
        # local cache first. All four are network requests we already know the
        # answer to.
        for cmd, cwd in (
            ("uv sync --frozen", BACKEND_DIR),
            ("npm install --silent --prefer-offline --no-audit --no-fund", FRONTEND_DIR),
        ):
            if _run(cmd, cwd=str(cwd), timeout=_DEPS_TIMEOUT).returncode != 0:
                ok = False
    finally:
        finished.set()

    if stamp is not None:
        try:
            stamp_path.parent.mkdir(exist_ok=True)
            stamp_path.write_text(
                json.dumps({"hash": stamp, "ok": ok, "at": time.time()}), encoding="utf-8"
            )
        except Exception:
            _log_error()


def _start_services() -> None:
    try:
        # 0. Auto-update from GitHub (skipped on a dirty working tree, e.g. dev machines)
        # 0a. Installed copies: download + apply a newer signed installer, then exit.
        if _auto_update_release():
            os._exit(0)
        # 0b. Developer checkouts: pull the latest code via git.
        _auto_update()

        # 0c. Node.js below the supported floor is upgraded in place (one UAC
        # prompt on Windows); installer-based updates never touch it otherwise.
        _ensure_node()

        # 0d. Always reconcile dependencies with the current code. Installer-based
        # updates replace the code but never touched the Python venv or node_modules,
        # so a release that adds a dependency would silently break (e.g. the ddgs
        # search package). Both commands are fast no-ops when already in sync.
        _sync_dependencies()

        # 1. Docker
        _set_status("Checking Docker...", 1)
        if _run("docker info").returncode != 0:
            _set_status("Starting Docker...", 1)
            if IS_WINDOWS:
                # Try Windows service (harmless if it fails) and launch Desktop.exe
                _run("sc start com.docker.service")
                desktop_exe = r"C:\Program Files\Docker\Docker\Docker Desktop.exe"
                if Path(desktop_exe).exists():
                    subprocess.Popen([desktop_exe], **_no_window_kwargs())
            elif IS_MAC:
                _run("open -a Docker")
            for _ in range(30):
                time.sleep(3)
                if _run("docker info").returncode == 0:
                    break

        # 2. PostgreSQL — always use compose so the container is recreated if deleted
        _set_status("Starting PostgreSQL...", 2)
        # Self-heal: a leftover postgres container from another project (e.g. a
        # dev checkout) would block compose with a name conflict. If this project
        # doesn't already own the container, remove any stray one before bringing ours up.
        if not _run("docker compose ps -q postgres", cwd=str(ROOT)).stdout.strip():
            _run(f"docker rm -f {PG_CONTAINER}", cwd=str(ROOT))
        _run("docker compose up -d", cwd=str(ROOT))
        # Wait up to 30 s for postgres to accept connections
        for _ in range(10):
            chk = _run(f"docker exec {PG_CONTAINER} pg_isready -U {PG_USER} -d {PG_DB}")
            if chk.returncode == 0:
                break
            time.sleep(3)

        # 2b. Apply any pending database migrations (cheap no-op when up to date)
        _set_status("Updating database...", 2)
        try:
            _run(f'"{VENV_PYTHON}" -m alembic upgrade head', cwd=str(BACKEND_DIR))
        except Exception:
            _log_error()

        # 3. Backend
        _set_status("Starting backend...", 3)
        _kill_port(8000)
        time.sleep(0.5)
        (BACKEND_DIR / "logs").mkdir(exist_ok=True)
        _backend_log = open(BACKEND_DIR / "logs" / "backend_stderr.log", "w", encoding="utf-8")
        _procs.append(subprocess.Popen(
            [str(VENV_PYTHON), "-m", "uvicorn", "main:app",
             "--host", "127.0.0.1", "--port", "8000"],
            cwd=str(BACKEND_DIR),
            stdout=_backend_log,
            stderr=_backend_log,
            **_service_kwargs(),
        ))

        # 4. Frontend
        _set_status("Starting frontend...", 4)
        _kill_port(5173)
        time.sleep(0.5)
        _procs.append(subprocess.Popen(
            "npm run dev",
            cwd=str(FRONTEND_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=True,
            **_service_kwargs(),
        ))

        # Wait for backend health-check
        _set_status("Waiting for app...", 5)
        for _ in range(40):
            if _health_ok():
                break
            time.sleep(1)

        _set_status("Ready!", 6)
        time.sleep(0.5)

    except Exception:
        _log_error()
        _set_status("Error — see logs/launcher.log", -1)
        time.sleep(3)

    _ready.set()


# ── stop all ─────────────────────────────────────────────────────────────────

def _force_exit_after(seconds: float) -> None:
    """Safety net so the user never has to force quit.

    Teardown can briefly block (most often a sluggish ``docker stop`` on
    macOS). We start this watchdog right before shutdown begins; if the normal
    ``os._exit(0)`` hasn't fired within the grace period, this one does.
    """
    def _kill() -> None:
        time.sleep(seconds)
        os._exit(0)
    threading.Thread(target=_kill, daemon=True).start()


_stopped = [False]


def _stop_all() -> None:
    if _stopped[0]:
        return
    _stopped[0] = True
    for p in _procs:
        try:
            _terminate_service(p)
        except Exception:
            pass
    _kill_port(8000)
    _kill_port(5173)
    # Bounded so a slow/unresponsive Docker can't hang shutdown. ``-t 3`` gives
    # Postgres a 3 s grace period; the outer timeout caps the whole call.
    _run(f"docker stop -t 3 {PG_CONTAINER}", timeout=15)


def _install_exit_hooks() -> None:
    """Stop the services when the launcher is ended from outside the window
    (Terminal closed, SIGTERM, interpreter exit) so nothing is left running."""
    import atexit
    import signal

    atexit.register(_stop_all)
    if IS_WINDOWS:
        return

    def _on_signal(_signum, _frame) -> None:
        _force_exit_after(12)
        _stop_all()
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass



# ── control-file command handler (called from poll thread) ──────────────────

def _handle_control_cmd(cmd: str) -> None:
    global _skip_close_confirm
    if cmd == "restart":
        threading.Thread(target=_restart_services, daemon=True).start()
    elif cmd == "stop":
        _skip_close_confirm = True
        _force_exit_after(12)  # guarantee exit even if teardown blocks
        if _win_ref:
            try:
                _win_ref.destroy()
            except Exception:
                pass
        _stop_all()
        if _icon_ref:
            try:
                _icon_ref.stop()
            except Exception:
                pass
        os._exit(0)
    elif cmd == "update":
        threading.Thread(target=_do_update, daemon=True).start()
    elif cmd == "update_restart":
        threading.Thread(target=_do_update_restart, daemon=True).start()


def _poll_control_file() -> None:
    """Background thread: watches for backend-written commands, and keeps the
    main window on the app."""
    while True:
        time.sleep(1)
        try:
            if CONTROL_FILE.exists():
                cmd = CONTROL_FILE.read_text(encoding="utf-8").strip()
                try:
                    CONTROL_FILE.unlink(missing_ok=True)
                except Exception:
                    pass
                if cmd:
                    _handle_control_cmd(cmd)
            _keep_window_on_app()
        except Exception:
            _log_error()


_APP_HOSTS = ("localhost:5173", "127.0.0.1:5173")


def _keep_window_on_app() -> None:
    """The window has no address bar: a link that navigates it to a backend
    URL (a generated .html file, a 401 page) strands the user with no way
    back. If the main window is anywhere but the app, load the app again."""
    if _win_ref is None or not _ready.is_set():
        return
    try:
        url = _win_ref.get_current_url() or ""
    except Exception:
        return
    if not url.startswith(("http://", "https://")):
        return  # splash (data/about) or not reported
    host = url.split("/", 3)[2]
    if host in _APP_HOSTS:
        return
    _log(f"window left the app ({url[:120]}); returning to {APP_URL}")
    _win_ref.load_url(APP_URL)


# ── restart / update helpers ─────────────────────────────────────────────────

def _restart_services() -> None:
    """Stop everything (except the window) and bring services back up."""
    _set_status("Restarting — stopping services...", 0)
    for p in _procs:
        try:
            _terminate_service(p)
        except Exception:
            pass
    _procs.clear()
    _kill_port(8000)
    _kill_port(5173)
    _run(f"docker stop {PG_CONTAINER}")
    time.sleep(1)
    _start_services()


def _do_update() -> None:
    """Pull latest code from GitHub. Does not restart services."""
    _set_status("Updating — pulling latest code...", 0)
    try:
        result = _run("git pull --ff-only", cwd=str(ROOT))
        msg = result.stdout.decode(errors="ignore").strip() or "Already up to date."
        _set_status(f"Update complete: {msg[:60]}", 0)
    except Exception:
        _log_error()
        _set_status("Update failed — see logs/launcher.log", -1)
    time.sleep(3)
    # Clear the splash text (app is still running)
    _set_status("", 0)


def _do_update_restart() -> None:
    """Pull latest code then restart all services."""
    _set_status("Updating — pulling latest code...", 0)
    try:
        result = _run("git pull --ff-only", cwd=str(ROOT))
        msg = result.stdout.decode(errors="ignore").strip() or "Already up to date."
        _set_status(f"Update pulled: {msg[:60]}", 0)
        time.sleep(1)
    except Exception:
        _log_error()
        _set_status("Update failed — see logs/launcher.log", -1)
        time.sleep(3)
        return
    _restart_services()


# ── system tray ──────────────────────────────────────────────────────────────

def _make_tray(win=None):
    from PIL import Image, ImageDraw
    import pystray

    try:
        icon_img = Image.open(LOGO_PATH).resize((64, 64), Image.LANCZOS)
    except Exception:
        icon_img = Image.new("RGB", (64, 64), (0, 0, 0))
        ImageDraw.Draw(icon_img).ellipse([8, 8, 56, 56], fill=(200, 200, 200))

    def on_open(_icon, _item) -> None:
        if win:
            try:
                win.show()
            except Exception:
                pass

    def on_stop(icon, _item) -> None:
        global _skip_close_confirm
        _skip_close_confirm = True   # bypass the close dialog — user already confirmed via tray
        if win:
            try:
                win.destroy()
            except Exception:
                pass
        _stop_all()
        icon.stop()
        os._exit(0)

    def on_restart(_icon, _item) -> None:
        """Stop all services, then restart them without closing the window."""
        threading.Thread(target=_restart_services, daemon=True).start()

    def on_update(_icon, _item) -> None:
        """Pull latest code from GitHub (no restart)."""
        threading.Thread(target=_do_update, daemon=True).start()

    def on_update_restart(_icon, _item) -> None:
        """Pull latest code then restart all services."""
        threading.Thread(target=_do_update_restart, daemon=True).start()

    return pystray.Icon(
        "LittleGerry", icon_img, "Little Gerry",
        pystray.Menu(
            pystray.MenuItem("Little Gerry", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open App", on_open, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Restart Services", on_restart),
            pystray.MenuItem("Update", on_update),
            pystray.MenuItem("Update & Restart", on_update_restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Stop All Services", on_stop),
        ),
    )


# ── entry point ───────────────────────────────────────────────────────────────

# Runs inside the browsed page. Picks the densest article-ish container, drops
# chrome and scripts, and returns readable text — WebView2 has already executed
# the page's JavaScript, so this sees what the user sees.
_EXTRACT_JS = r"""
(function () {
  try {
    var best = null, bestLen = 0;
    var cands = document.querySelectorAll(
      'article, main, [role="main"], #content, .content, .post, .article, .entry-content'
    );
    for (var i = 0; i < cands.length; i++) {
      var len = (cands[i].innerText || '').trim().length;
      if (len > bestLen) { bestLen = len; best = cands[i]; }
    }
    var root = (bestLen > 400 && best) ? best : document.body;
    if (!root) return { url: location.href, title: document.title || '', text: '' };
    var clone = root.cloneNode(true);
    var junk = clone.querySelectorAll(
      'script,style,noscript,nav,aside,footer,header,form,iframe,svg,button,' +
      '[aria-hidden="true"],[role="navigation"],[role="banner"],[role="contentinfo"]'
    );
    for (var j = 0; j < junk.length; j++) { junk[j].remove(); }
    var text = (clone.innerText || '')
      .replace(/[ \t]{2,}/g, ' ')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
    return { url: location.href, title: document.title || '', text: text.slice(0, 200000) };
  } catch (e) {
    var fallback = document.body ? (document.body.innerText || '') : '';
    return {
      url: location.href, title: document.title || '',
      text: fallback.slice(0, 200000), error: String(e)
    };
  }
})()
"""

# Floating action bar drawn on top of whatever site is loaded. Injected after
# every navigation because a page load wipes it. Buttons only queue a request —
# the React app polls for it and does the actual work, since it is the side that
# holds the login token.
_TOOLBAR_JS = r"""
(function () {
  if (window.__lgBar) return true;
  var wrap = document.createElement('div');
  wrap.style.cssText = [
    'position:fixed', 'left:12px', 'bottom:12px', 'z-index:2147483647',
    'display:flex', 'gap:6px', 'padding:6px',
    'background:rgba(17,17,20,0.92)', 'border:1px solid rgba(255,255,255,0.16)',
    'border-radius:10px', 'box-shadow:0 6px 24px rgba(0,0,0,0.45)',
    'font:500 12px/1.2 system-ui,Segoe UI,sans-serif', 'color:#fff',
    'opacity:0.45', 'transition:opacity .15s'
  ].join(';');
  wrap.onmouseenter = function () { wrap.style.opacity = '1'; };
  wrap.onmouseleave = function () { wrap.style.opacity = '0.45'; };

  function send(action) {
    try { window.pywebview.api.browser_action(action); } catch (e) { /* bridge not ready */ }
  }
  function button(label, action, toggles) {
    var b = document.createElement('button');
    b.textContent = label;
    b.style.cssText = [
      'all:unset', 'cursor:pointer', 'padding:6px 10px', 'border-radius:6px',
      'background:rgba(255,255,255,0.10)', 'white-space:nowrap'
    ].join(';');
    b.onmouseover = function () { b.style.background = 'rgba(255,255,255,0.22)'; };
    b.onmouseout = function () { b.style.background = b.dataset.on === '1'
      ? 'rgba(96,165,250,0.55)' : 'rgba(255,255,255,0.10)'; };
    b.onclick = function () {
      if (toggles) {
        b.dataset.on = b.dataset.on === '1' ? '0' : '1';
        b.textContent = b.dataset.on === '1' ? 'Gerry is watching' : 'Browse with Gerry';
        b.style.background = b.dataset.on === '1'
          ? 'rgba(96,165,250,0.55)' : 'rgba(255,255,255,0.10)';
      }
      send(action);
    };
    return b;
  }

  var watch = button('Browse with Gerry', 'follow', true);
  if (window.__lgFollowing) {
    watch.dataset.on = '1';
    watch.textContent = 'Gerry is watching';
    watch.style.background = 'rgba(96,165,250,0.55)';
  }
  wrap.appendChild(watch);
  wrap.appendChild(button('Ask Gerry', 'ask', false));
  wrap.appendChild(button('Save to KB', 'kb', false));
  wrap.appendChild(button('Pin', 'pin', false));
  wrap.appendChild(button('Canvas', 'canvas', false));
  (document.body || document.documentElement).appendChild(wrap);
  window.__lgBar = wrap;
  return true;
})()
"""


class _JsApi:
    """JavaScript bridge exposed to the React app as ``window.pywebview.api``."""

    # ── research browser ──────────────────────────────────────────────────
    # A second webview window the user drives themselves. Little Gerry renders
    # the address bar, tabs and bookmarks in the main window and steers this one
    # through the methods below; nothing here navigates on its own.

    @staticmethod
    def _safe_url(url: str) -> str:
        """Return a normalised http(s) URL, or '' if it is not one."""
        if not isinstance(url, str):
            return ""
        url = url.strip()
        if not url:
            return ""
        if not url.startswith(("http://", "https://")):
            url = "https://" + url.lstrip("/")
        return url if url.startswith(("http://", "https://")) else ""

    def browser_open(self, url: str = "") -> dict:
        """Show the research browser, navigating to ``url`` if given."""
        global _browser_win
        import webview

        target = self._safe_url(url) or "https://duckduckgo.com"
        try:
            with _browser_lock:
                if _browser_win is None:
                    def _closed() -> None:
                        global _browser_win
                        _browser_win = None

                    _browser_win = webview.create_window(
                        "Research — Little Gerry",
                        url=target,
                        width=1180,
                        height=880,
                        min_size=(600, 400),
                        text_select=True,
                        js_api=self,
                    )
                    _browser_win.events.closed += _closed
                    _browser_win.events.loaded += self._inject_toolbar
                    _browser_win.events.loaded += self._adopt_browser_window
                    _browser_owned[0] = False
                    return {"ok": True, "url": target, "title": ""}
                _browser_win.load_url(target)
                _browser_win.show()
            return {"ok": True, "url": target, "title": ""}
        except Exception:
            _log_error()
            return {"ok": False, "error": "Could not open the research browser."}

    def _adopt_browser_window(self, *_args) -> None:
        """Make the research window OWNED by the main window.

        Two independent top-level windows fight for the front: a click in the
        chat panel focused the main window and the browser dropped behind it,
        so nobody could type to Gerry and read the page at once. An owned
        WinForms window always stays above its owner (and only its owner),
        minimises with it, and takes no separate taskbar slot. Owner must be
        set on the UI thread.
        """
        if not IS_WINDOWS or _browser_owned[0]:
            return
        try:
            if _browser_win is None or _win_ref is None:
                return
            child = getattr(_browser_win, "native", None)
            parent = getattr(_win_ref, "native", None)
            if child is None or parent is None:
                return
            from System import Action

            def apply() -> None:
                child.Owner = parent
                child.ShowInTaskbar = False

            child.Invoke(Action(apply))
            _browser_owned[0] = True
        except Exception:
            _log_error()

    def _inject_toolbar(self) -> None:
        try:
            if _browser_win is not None:
                _browser_win.evaluate_js(
                    f"window.__lgFollowing={'true' if _browser_following[0] else 'false'};"
                    + _TOOLBAR_JS
                )
        except Exception:
            _log_error()

    # ── requests raised from the floating bar ────────────────────────────

    def browser_action(self, action: str) -> bool:
        """Queue a button press from the in-page bar for the React app to run."""
        if action in ("ask", "kb", "pin", "canvas", "follow"):
            _browser_actions.append(action)
        return True

    def browser_take_actions(self) -> list:
        """Hand over queued button presses and clear the queue."""
        pending, _browser_actions[:] = list(_browser_actions), []
        return pending

    def browser_set_following(self, following: bool) -> bool:
        _browser_following[0] = bool(following)
        return True

    def browser_navigate(self, url: str) -> dict:
        target = self._safe_url(url)
        if not target:
            return {"ok": False, "error": "That does not look like a web address."}
        if _browser_win is None:
            return self.browser_open(target)
        try:
            _browser_win.load_url(target)
            return {"ok": True, "url": target}
        except Exception:
            _log_error()
            return {"ok": False, "error": "Could not open that page."}

    def _browser_js(self, script: str):
        if _browser_win is None:
            return None
        try:
            return _browser_win.evaluate_js(script)
        except Exception:
            _log_error()
            return None

    def browser_back(self) -> bool:
        self._browser_js("history.back()")
        return True

    def browser_forward(self) -> bool:
        self._browser_js("history.forward()")
        return True

    def browser_reload(self) -> bool:
        self._browser_js("location.reload()")
        return True

    def browser_state(self) -> dict:
        """Where the browser currently is, for the address bar and tab strip."""
        if _browser_win is None:
            return {"open": False, "url": "", "title": ""}
        try:
            url = _browser_win.get_current_url() or ""
        except Exception:
            url = ""
        title = self._browser_js("document.title") or ""
        return {"open": True, "url": url, "title": title}

    def browser_fit(
        self, left: float, top: float, width: float, height: float,
        view_w: float, view_h: float,
    ) -> bool:
        """Park the browser window over a rectangle of the main window's page.

        The caller works in CSS pixels inside its own viewport; pywebview works
        in logical pixels around the outer window frame. Comparing the main
        window's frame size with the viewport size the caller reports gives the
        exact width of the title bar and borders, which both windows share — so
        no guessing and nothing to get wrong at fractional DPI scaling.

        The browser's own frame is placed inside the rectangle, title bar
        included, so its buttons never sit over the address bar above it.
        """
        if _browser_win is None or _win_ref is None:
            return False
        try:
            frame_w, frame_h = _win_ref.width, _win_ref.height
            chrome_w = max(0, frame_w - int(view_w))
            chrome_h = max(0, frame_h - int(view_h))
            border = chrome_w // 2
            title = max(0, chrome_h - border)

            _browser_win.move(int(_win_ref.x + border + left), int(_win_ref.y + title + top))
            _browser_win.resize(int(width), int(height))
            return True
        except Exception:
            _log_error()
            return False

    def browser_hide(self) -> bool:
        """Tuck the window away when the user moves to another part of the app."""
        if _browser_win is None:
            return False
        try:
            _browser_win.hide()
            return True
        except Exception:
            _log_error()
            return False

    def browser_show(self) -> bool:
        if _browser_win is None:
            return False
        try:
            _browser_win.show()
            return True
        except Exception:
            _log_error()
            return False

    def browser_capture(self) -> dict:
        """Read the rendered page — this is the only way content leaves the browser."""
        if _browser_win is None:
            return {"ok": False, "error": "The research browser is not open."}
        result = self._browser_js(_EXTRACT_JS)
        if not isinstance(result, dict):
            return {"ok": False, "error": "Could not read that page."}
        return {
            "ok": True,
            "url": result.get("url") or "",
            "title": result.get("title") or "",
            "text": result.get("text") or "",
        }

    def browser_close(self) -> bool:
        global _browser_win
        with _browser_lock:
            win, _browser_win = _browser_win, None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                _log_error()
        return True

    def open_external(self, url: str) -> bool:
        """Open a URL in the user's default system browser.

        The embedded webview has no navigation chrome, so the frontend routes
        every external link here instead of navigating the app window.
        """
        try:
            if not isinstance(url, str):
                return False
            if not (url.startswith("http://") or url.startswith("https://")):
                return False  # only real web links — never file:// or scripts
            import webbrowser
            webbrowser.open(url)
            return True
        except Exception:
            _log_error()
            return False

    def save_file(self, filename: str, b64_data: str, open_after: bool = False) -> str:
        """Save attachment bytes to the user's Downloads folder; optionally open it.

        The embedded webview does not handle ``<a download>`` / ``window.open``
        for blob URLs, so the React app fetches the (authenticated) attachment
        bytes itself and hands them here as base64. Returns the saved path on
        success, or '' on failure.
        """
        try:
            import base64 as _b64
            import re as _re

            if not isinstance(filename, str) or not isinstance(b64_data, str):
                return ""

            # Accept a bare base64 string or a full data: URL.
            if "," in b64_data and b64_data.strip().lower().startswith("data:"):
                b64_data = b64_data.split(",", 1)[1]

            raw = _b64.b64decode(b64_data + "=" * (-len(b64_data) % 4))

            # Sanitize the filename — basename only, no traversal/odd chars.
            name = os.path.basename(filename or "attachment")
            name = _re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip() or "attachment"

            downloads = Path.home() / "Downloads"
            downloads.mkdir(parents=True, exist_ok=True)

            # Avoid clobbering an existing file: append " (n)" before the extension.
            target = downloads / name
            if target.exists():
                stem, ext = os.path.splitext(name)
                i = 1
                while True:
                    candidate = downloads / f"{stem} ({i}){ext}"
                    if not candidate.exists():
                        target = candidate
                        break
                    i += 1

            target.write_bytes(raw)

            if open_after:
                try:
                    if IS_WINDOWS:
                        os.startfile(str(target))  # noqa: S606
                    elif IS_MAC:
                        subprocess.Popen(["open", str(target)])
                    else:
                        subprocess.Popen(["xdg-open", str(target)])
                except Exception:
                    _log_error()

            return str(target)
        except Exception:
            _log_error()
            return ""


def main() -> None:
    global _win_ref
    import webview

    # Build loading-page HTML (inline — no external files needed)
    # Embed logo as base64 so it works inside inline HTML (file:// is blocked by WebView2)
    logo_tag = ""
    if LOGO_PATH.exists():
        import base64
        logo_b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode()
        logo_tag = (
            f'<img src="data:image/png;base64,{logo_b64}" '
            'style="width:150px;height:150px;object-fit:contain;display:block;" />'
        )
    loading_html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:#000;display:flex;align-items:center;justify-content:center;
     height:100vh;font-family:'Segoe UI',system-ui,sans-serif;
     overflow:hidden;user-select:none;-webkit-user-select:none}}
.wrap{{display:flex;align-items:center;gap:32px}}
.text{{color:#fff}}
h1{{font-size:34px;font-weight:700;line-height:1}}
.sub{{color:#CC0000;font-size:14px;margin-top:7px}}
.div{{width:285px;height:1px;background:#CC0000;margin:14px 0 10px}}
#s{{color:#666;font-size:10px;margin-bottom:9px}}
.bar{{width:285px;height:3px;background:#1a1a1a;border-radius:2px;overflow:hidden}}
#f{{height:100%;background:#CC0000;width:0%;transition:width .35s ease}}
.copy{{position:fixed;bottom:14px;width:100%;text-align:center;color:#222;font-size:9px}}
</style></head>
<body>
<div class="wrap">
  <div class="logo">{logo_tag}</div>
  <div class="text">
    <h1>Little Gerry</h1>
    <div class="sub">{BRAND['company_short']} Agent</div>
    <div class="div"></div>
    <div id="s">Initializing...</div>
    <div class="bar"><div id="f"></div></div>
  </div>
</div>
<div class="copy">&copy; {BRAND['company_name']}</div>
</body></html>"""

    # Restore the window size/position from the last run (centered 1440x900 default).
    state = _load_window_state()
    if "x" in state:
        try:
            screens = list(webview.screens)
            # pywebview's Cocoa backend places the window in the primary screen's
            # coordinates; a point on another display can land outside every
            # screen and crash in windowDidMove (screen() is None). Only restore
            # a position that lies inside one screen - the primary one on macOS.
            if IS_MAC:
                screens = screens[:1]
            inside = any(
                s.x <= state["x"] <= s.x + s.width - 100 and s.y <= state["y"] <= s.y + s.height - 100
                for s in screens
            )
            if not inside:
                state.pop("x", None)
                state.pop("y", None)
        except Exception:
            state.pop("x", None)
            state.pop("y", None)

    win = webview.create_window(
        "Little Gerry",
        html=loading_html,
        width=state.get("width", 1440),
        height=state.get("height", 900),
        x=state.get("x"),
        y=state.get("y"),
        min_size=(900, 600),
        background_color="#000000",
        text_select=True,  # allow selecting/copying text (pywebview disables it by default)
        js_api=_JsApi(),   # exposes window.pywebview.api.open_external for system-browser links
    )
    _win_ref = win

    # Belt-and-braces: if any external link slips past the frontend handler,
    # pywebview should still open it in the system browser rather than navigating
    # the chrome-less app window.
    try:
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    except Exception:
        pass


    def _on_closing() -> bool | None:
        """Return False to cancel the close; return None to allow it."""
        global _skip_close_confirm
        _save_window_state(win)  # remember size/position for the next launch
        if _skip_close_confirm:
            return None  # tray already confirmed - allow
        if IS_MAC:
            # Cmd+Q runs this inside app termination; a modal here deadlocks the
            # event loop (spinning cursor, Force Quit). Closing is quitting on
            # macOS, as the user expects.
            _skip_close_confirm = True
            return None
        message = (
            "Shut down Little Gerry and stop all services?\n\n"
            "This will close the backend, frontend, database, and Ollama."
        )
        title = "Little Gerry — Confirm Exit"
        if IS_WINDOWS:
            import ctypes
            IDYES = 6
            confirmed = ctypes.windll.user32.MessageBoxW(
                0, message, title, 0x24,  # MB_YESNO | MB_ICONQUESTION
            ) == IDYES
        else:
            # macOS / Unix: ask via the webview's native confirmation dialog.
            try:
                confirmed = bool(win.create_confirmation_dialog(title, message))
            except Exception:
                confirmed = True  # fall back to allowing the close
        if not confirmed:
            return False  # user chose No — cancel the close
        _skip_close_confirm = True  # prevent re-entry if destroy fires closing again
        return None  # allow close

    win.events.closing += _on_closing

    # Spelling. WebView2 underlines misspellings on its own, but pywebview turns
    # the browser's right-click menu off together with dev tools, so the
    # underline offered no corrections. Turn the menu back on for text only,
    # trimmed to editing and spelling; elsewhere the app's own menus stand.
    _menu_state = {"done": False}
    _DROP_MENU_ITEMS = {
        "back", "forward", "reload", "saveAs", "print", "share", "webCapture",
        "inspectElement", "emoji", "openLinkInNewWindow", "saveLinkAs",
        "copyLinkToHighlight", "saveImageAs", "copyImage", "copyImageLink",
        "openImageInNewWindow", "saveMediaAs", "copyVideoFrame", "pictureInPicture",
        "loop", "showAllControls", "other",
    }

    def _text_context_menu(*_args) -> None:
        if not IS_WINDOWS or _menu_state["done"]:
            return
        try:
            from System import Action
            from Microsoft.Web.WebView2.Core import CoreWebView2ContextMenuItemKind

            view = win.native.browser.webview

            def on_menu(_sender, args) -> None:
                try:
                    target = args.ContextMenuTarget
                    if not (target.IsEditable or target.HasSelection):
                        args.Handled = True
                        return
                    items = args.MenuItems
                    for i in range(items.Count - 1, -1, -1):
                        if str(items[i].Name) in _DROP_MENU_ITEMS:
                            items.RemoveAt(i)
                    # No separators at the ends or doubled up after the trim.
                    i = items.Count - 1
                    while i >= 0:
                        sep = items[i].Kind == CoreWebView2ContextMenuItemKind.Separator
                        edge = i == 0 or i == items.Count - 1
                        after_sep = i > 0 and items[i - 1].Kind == CoreWebView2ContextMenuItemKind.Separator
                        if sep and (edge or after_sep):
                            items.RemoveAt(i)
                        i -= 1
                except Exception:
                    _log_error()

            def apply() -> None:
                core = view.CoreWebView2
                core.Settings.AreDefaultContextMenusEnabled = True
                core.ContextMenuRequested += on_menu

            view.Invoke(Action(apply))
            _menu_state["done"] = True
        except Exception:
            _log_error()

    win.events.loaded += _text_context_menu

    def _after_start(w) -> None:
        """Called by pywebview after the GUI is ready — start services in background."""
        threading.Thread(target=_boot, args=(w,), daemon=True).start()

    def _boot(w) -> None:
        _start_services()        # updates splash via _set_status → evaluate_js
        try:
            w.load_url(APP_URL)  # navigate to the React app
        except Exception:
            _log_error()

    # System tray: pystray's detached mode (run_detached) is Windows/X11 only.
    # The macOS (Cocoa) backend must own the main thread, which pywebview already
    # uses, so we skip the tray there. The window-close handler still stops every
    # service, and in-app Restart/Update commands arrive via the control file.
    icon = None
    global _icon_ref
    if IS_WINDOWS:
        icon = _make_tray(win)
        _icon_ref = icon
    threading.Thread(target=_poll_control_file, daemon=True).start()
    if icon is not None:
        icon.run_detached(setup=lambda i: setattr(i, "visible", True))

    # gui="winforms" is the most stable Windows backend (WinForms + Edge WebView2).
    # On macOS pywebview uses its native Cocoa/WebKit backend automatically.
    # private_mode=False keeps cookies on disk so a site the user signs into in
    # the research browser is still signed in next launch.
    store = Path.home() / DATA_DIR_NAME / "webview"
    try:
        store.mkdir(parents=True, exist_ok=True)
    except Exception:
        _log_error()
    _install_exit_hooks()
    if IS_WINDOWS:
        webview.start(
            _after_start, win, gui="winforms", debug=False,
            private_mode=False, storage_path=str(store),
        )
    else:
        try:
            webview.start(
                _after_start, win, debug=False,
                private_mode=False, storage_path=str(store),
            )
        except Exception:
            # Window creation failed (seen: restored position off-screen on a
            # multi-display Mac). Forget the position, stop what was started,
            # and relaunch once with a centred window.
            _log_error()
            try:
                WINDOW_STATE_FILE.unlink()
            except Exception:
                pass
            _force_exit_after(12)
            _stop_all()
            if not os.environ.get("LG_RELAUNCHED"):
                os.environ["LG_RELAUNCHED"] = "1"
                subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=str(ROOT),
                                 start_new_session=True, close_fds=True)
            os._exit(1)

    # Reached here only when the window is closed
    _force_exit_after(12)  # guarantee exit even if teardown blocks
    _stop_all()
    if icon is not None:
        icon.stop()
    os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _log_error()
