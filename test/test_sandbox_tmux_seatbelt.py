"""Sandboxed commands get a tmux socket directory of their own (macOS Seatbelt backend).

``sandbox_exec_argv`` adds ``-u TMUX -u TMUX_PANE`` to its ``env`` prefix and, when the
per-uid directory is usable, a ``TMUX_TMPDIR`` assignment after every ``-u`` flag. The
prefix is built the same way on any POSIX host, so these tests run on Linux too. Each
one stands in for the directory helper, which ``test_sandbox_tmux_socket_dir.py`` tests
along with the namespace backend and the paths that stay unchanged.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_argv
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

try:
    from kiro_crew import sandbox_tmux
except ImportError:  # prove.py runs these tests against the base, which has no helper
    sandbox_tmux = None

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt is a macOS backend")

_DIR = "/x/kirocrew-7"
_PRINT_TMUX_ENV = (
    "import json, os; "
    "print(json.dumps({k: os.environ.get(k) for k in ('TMUX', 'TMUX_PANE', 'TMUX_TMPDIR')}))"
)


def _wrap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, level: str, tmux_dir: str):
    """``sandbox_exec_argv`` for *level*, with the helper answering *tmux_dir*.

    Returns the ``env`` prefix (everything before ``sandbox-exec``) and the uids the
    helper was asked for.
    """
    calls: list[int] = []
    monkeypatch.setattr(sandbox, "_ensure_run_dir", lambda: str(tmp_path))
    if sandbox_tmux is not None:
        monkeypatch.setattr(
            sandbox_tmux, "_tmux_socket_dir", lambda uid, base="/tmp": calls.append(uid) or tmux_dir
        )
    wrapped, profile = sandbox_argv.sandbox_exec_argv([sys.executable, "-c", "pass"], level)
    if profile:
        os.unlink(profile)
    confiner = next(i for i, a in enumerate(wrapped) if os.path.basename(a) == "sandbox-exec")
    return wrapped[:confiner], calls


@pytest.mark.parametrize("level", ["standard", "cc", "strict"])
def test_the_prefix_drops_the_inherited_server_and_names_the_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, level: str
) -> None:
    prefix, calls = _wrap(monkeypatch, tmp_path, level, _DIR)
    assert calls == [os.geteuid()]
    flags = [prefix[i + 1] for i, a in enumerate(prefix) if a == "-u"]
    assert {"TMUX", "TMUX_PANE"} <= set(flags)
    # An assignment after the last -u flag, like the sandbox markers, so no flag drops it.
    last_u = max(i for i, a in enumerate(prefix) if a == "-u")
    assert prefix.index(f"TMUX_TMPDIR={_DIR}") > last_u
    assert [a for a in prefix if a.startswith("TMUX_TMPDIR=")] == [f"TMUX_TMPDIR={_DIR}"]


@pytest.mark.parametrize("tmux_dir", [_DIR, ""], ids=["directory", "degraded"])
def test_the_child_environment_is_the_one_the_prefix_promises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tmux_dir: str
) -> None:
    # The prefix run for real, with the command in place of sandbox-exec.
    prefix, _ = _wrap(monkeypatch, tmp_path, "standard", tmux_dir)
    handed = {"TMUX": "/tmp/tmux-7/default,123,0", "TMUX_PANE": "%3", "TMUX_TMPDIR": "/home/u/t"}
    result = subprocess.run(
        [*prefix, sys.executable, "-c", _PRINT_TMUX_ENV],
        env={**os.environ, **handed},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    seen = json.loads(result.stdout)
    assert seen == {"TMUX": None, "TMUX_PANE": None, "TMUX_TMPDIR": tmux_dir or "/home/u/t"}
