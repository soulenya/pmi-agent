"""The launcher's update check must not be stopped by a stale certificate on the PC.

launcher.py lives at the project root; loaded by path, as update_verify.py is.
"""
from __future__ import annotations

import importlib.util
import os
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


if "update_verify" not in sys.modules:
    _load("update_verify")
_env = dict(os.environ)  # importing the launcher sets container names for docker compose
launcher = _load("launcher")
os.environ.clear()
os.environ.update(_env)

REQUEST = launcher.urllib.request.Request("https://api.github.com/repos/o/r/releases/latest")


def _expired() -> urllib.error.URLError:
    return urllib.error.URLError(
        ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired")
    )


def test_a_certificate_refusal_is_tried_again_with_the_apps_own_list(monkeypatch):
    calls: list[object] = []
    bundled = object()

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(context)
        if context is None:
            raise _expired()
        return "response"

    monkeypatch.setattr(launcher.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(launcher, "_bundled_tls_context", lambda: bundled)
    monkeypatch.setattr(launcher, "_log", lambda text: None)

    assert launcher._open_url(REQUEST, timeout=15) == "response"
    assert calls == [None, bundled]


def test_other_failures_and_a_missing_list_are_not_retried(monkeypatch):
    calls: list[object] = []
    failure: list[Exception] = [urllib.error.URLError(ConnectionRefusedError("refused"))]

    def fake_urlopen(req, timeout=None, context=None):
        calls.append(context)
        raise failure[0]

    monkeypatch.setattr(launcher.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(launcher, "_bundled_tls_context", lambda: object())
    monkeypatch.setattr(launcher, "_log", lambda text: None)

    # No network, a refused connection, a 404: nothing a different trust list would change.
    with pytest.raises(urllib.error.URLError):
        launcher._open_url(REQUEST, timeout=15)
    assert calls == [None]

    # A certificate refusal with no list to fall back on is reported as it was.
    failure[0] = _expired()
    monkeypatch.setattr(launcher, "_bundled_tls_context", lambda: None)
    with pytest.raises(urllib.error.URLError):
        launcher._open_url(REQUEST, timeout=15)
    assert calls == [None, None]


def test_the_apps_own_list_still_verifies():
    context = launcher._bundled_tls_context()

    assert context is not None
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
