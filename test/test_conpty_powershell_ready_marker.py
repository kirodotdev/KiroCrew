"""A real ConPTY PowerShell writes the terminal's ready marker, and it reaches the reader.

Windows only: it starts PowerShell 5.1, and ``pwsh`` when the host has it, through the
real ``WindowsPty`` with the argv ``_windows_shell_argv`` builds. It shows the marker
survives the ConPTY command-line join and ConPTY's own output filter, so a PowerShell
tab can turn ready. The runner's own profile is skipped, so the test does not hang on
one that prompts.
"""

from __future__ import annotations

import os
import queue
import shutil
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows ConPTY")

_DEADLINE_SECS = 60.0


def _powershells() -> list[str]:
    found = [shutil.which("powershell.exe"), shutil.which("pwsh.exe")]
    return [path for path in found if path]


def _read_until(pty, needle: bytes, deadline: float) -> bytes:
    """Read *pty* on a worker thread until *needle* shows up or *deadline* passes."""
    chunks: queue.Queue[bytes] = queue.Queue()

    def pump() -> None:
        while True:
            data = pty.read(4096)
            chunks.put(data)
            if not data:
                return

    threading.Thread(target=pump, daemon=True).start()
    seen = b""
    while needle not in seen:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            data = chunks.get(timeout=left)  # flake-ok: what is left of one overall deadline
        except queue.Empty:
            break
        if not data:
            break
        seen += data
    return seen


@pytest.mark.parametrize("shell", _powershells() or ["powershell.exe"])
def test_real_conpty_powershell_emits_the_ready_marker(shell, tmp_path):
    pytest.importorskip("winpty")
    from kiro_crew.conpty import WindowsPty
    from kiro_crew.dashboard.handlers.terminal_shell import _windows_shell_argv

    token = "0123456789abcdef0123456789abcdef"
    marker = f"\x1b]697;KiroCrewReady;{token}\x07".encode("ascii")
    argv = _windows_shell_argv(shell, str(tmp_path), token)
    # The runner account's own profile is not this test's input: one that prompts
    # would hold the marker back. Everything else is the dashboard's argv.
    argv.insert(argv.index("-NoExit"), "-NoProfile")
    pty = WindowsPty(argv, cwd=str(tmp_path), env=dict(os.environ), cols=120, rows=30)
    try:
        seen = _read_until(pty, marker, time.monotonic() + _DEADLINE_SECS)
    finally:
        pty.terminate(force=True)
    assert marker in seen, seen[-400:]
