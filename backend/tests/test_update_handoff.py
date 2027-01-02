"""Settings → Install Update must really start the script that installs the update.

It used to spawn PowerShell with no console at all (DETACHED_PROCESS). PowerShell
then exits without running the script, and the button reported success anyway.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from routers import update

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the Windows hand-off")

SCRIPT = Path(r"C:\Apps\Little Gerry\scripts\apply_update.ps1")
ARGS = ["-Installer", r"C:\Temp\Little Gerry Setup.exe", "-AppDir", r"C:\Apps\Little Gerry"]


def test_the_script_is_started_through_the_shell_with_a_hidden_window(monkeypatch):
    started: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(os, "startfile", lambda *a, **k: started.append((a, k)), raising=False)
    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **k: pytest.fail("not spawned when the shell starts it")
    )

    update._start_windows_script(SCRIPT, ARGS)

    [(positional, named)] = started
    assert positional == ("powershell.exe",)
    assert named["show_cmd"] == 0
    # Paths with spaces stay one argument each.
    assert named["arguments"].endswith(
        rf'-File "{SCRIPT}" -Installer "C:\Temp\Little Gerry Setup.exe" -AppDir "C:\Apps\Little Gerry"'
    )


def test_if_the_shell_refuses_it_is_spawned_with_a_console_it_can_run_in(monkeypatch):
    spawned: list[tuple[list[str], dict]] = []

    def refuse(*args, **kwargs):
        raise OSError("shell refused")

    monkeypatch.setattr(os, "startfile", refuse, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **k: spawned.append((cmd, k)))

    update._start_windows_script(SCRIPT, ARGS)

    [(command, named)] = spawned
    assert command[-6:] == ["-File", str(SCRIPT), *ARGS]
    flags = named["creationflags"]
    assert flags & subprocess.CREATE_NO_WINDOW
    assert not flags & subprocess.DETACHED_PROCESS
