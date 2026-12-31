"""A sandboxed hook scan the launcher did not start fails closed (``git_config_hooks``).

The sandbox launcher stops a spawn it cannot complete with one line under
``sandbox_unavailable.LAUNCHER_EXIT_PREFIXES`` and exit 1, which is also what
``git config --get-regexp`` returns for "no match". What is pinned: a sandboxed scan that
exits non-zero with such a line raises ``ConfigHookScanError`` carrying the launcher's
stderr, in the superproject and in a submodule; a scan whose program cannot be started
raises too, while its working directory is still there; a git that exits 1 with an empty stderr,
a launcher warning or a line that only contains a prefix still lists no names; and the
worktree endpoint's ``_run_git`` answers a scan the launcher refused as it answers its
real call's refusal, running no real call. ``_run`` is the stand-in, so no git starts.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import git_config_hooks as gch
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.sandbox_unavailable import LAUNCHER_EXIT_PREFIXES

#: One line per prefix, in the launcher's own spellings.
_LAUNCHER_EXITS = {
    "sandbox: BLOCKED": "sandbox: BLOCKED — mount /srv/x failed: errno 1",
    "sandbox: FATAL": "sandbox: FATAL — cannot exec /opt/tools/git (No such file or directory)",
    "sandbox: unshare(": "sandbox: unshare(NEWNS) failed: errno 1",
    "sandbox_launcher:": "sandbox_launcher: no command given",
}
_WARNING = "sandbox: WARNING — pre-exec hardlink scan truncated; scan incomplete"
_UNSHARE = _LAUNCHER_EXITS["sandbox: unshare("]
_EXEC_FAILURE = _LAUNCHER_EXITS["sandbox: FATAL"]


def _passthrough(argv, mode="standard", *, env=None, **_kw):
    return list(argv), dict(env) if env is not None else {}, None


def _answer(monkeypatch, answer) -> list[list[str]]:
    """Every scan git argv ``_run`` is handed; *answer(argv)* is its ``(rc, out, err)``."""
    ran: list[list[str]] = []

    def run(argv, **_kw):
        ran.append(list(argv))
        rc, out, err = answer(argv)
        return subprocess.CompletedProcess(argv, rc, out, err)

    monkeypatch.setattr(gch, "_run", run)
    return ran


def _scan(cwd: Path) -> list[str]:
    return gch.config_hook_disable_args_sandboxed(cwd, spawn_argv=_passthrough, mode="strict")


def test_every_prefix_has_a_line_here() -> None:
    assert set(_LAUNCHER_EXITS) == set(LAUNCHER_EXIT_PREFIXES)
    assert all(line.startswith(prefix) for prefix, line in _LAUNCHER_EXITS.items())


@pytest.mark.parametrize("prefix", sorted(_LAUNCHER_EXITS))
@pytest.mark.parametrize("returncode", [1, 2, 127])
@pytest.mark.parametrize("warned", [False, True], ids=["alone", "after-a-warning"])
def test_a_scan_the_launcher_did_not_start_raises(
    monkeypatch, tmp_path, prefix: str, returncode: int, warned: bool
) -> None:
    line = _LAUNCHER_EXITS[prefix]
    err = (f"{_WARNING}\n" if warned else "") + f"  {line}\n"
    ran = _answer(monkeypatch, lambda argv: (returncode, b"", err.encode()))
    with pytest.raises(gch.ConfigHookScanError, match="did not start") as raised:
        _scan(tmp_path)
    assert line in str(raised.value)
    assert raised.value.git_stderr == err
    assert len(ran) == 1


@pytest.mark.parametrize(
    "err",
    [
        b"",
        f"{_WARNING}\n".encode(),
        f"fatal: cannot read '/srv/{_UNSHARE}'\n".encode(),
    ],
    ids=["empty", "a-warning", "a-prefix-inside-a-line"],
)
def test_a_git_that_exits_one_without_a_launcher_line_lists_no_names(
    monkeypatch, tmp_path, err: bytes
) -> None:
    ran = _answer(monkeypatch, lambda argv: (1, b"", err))
    assert _scan(tmp_path) == gch._SUBMODULE_RECURSION_PINS
    assert ran


def test_a_launcher_line_on_a_zero_exit_is_read_as_gits_answer(monkeypatch, tmp_path) -> None:
    found = b"hook.planted.command\0"

    def answer(argv):
        if "--get-regexp" in argv:
            return 0, found, f"{_UNSHARE}\n".encode()
        return 1, b"", b""

    _answer(monkeypatch, answer)
    assert _scan(tmp_path)[:2] == ["-c", "hook.planted.enabled=false"]


def test_a_scan_git_that_cannot_be_started_raises(monkeypatch, tmp_path) -> None:
    # Handed back unwrapped (``_passthrough`` here, an enclosing sandbox's passthrough in a
    # backend), a git missing by its name never ran, so its absence is not "no hooks".
    def run(argv, **_kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(gch, "_run", run)
    with pytest.raises(gch.ConfigHookScanError, match="could not be started"):
        _scan(tmp_path)


def test_a_scan_whose_directory_is_gone_still_lists_no_names(monkeypatch, tmp_path) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()

    def run(argv, **_kw):
        gone.rmdir()
        raise FileNotFoundError(2, "No such file or directory", str(gone))

    monkeypatch.setattr(gch, "_run", run)
    assert _scan(gone) == gch._SUBMODULE_RECURSION_PINS


def test_a_submodule_scan_the_launcher_did_not_start_raises(monkeypatch, tmp_path) -> None:
    top = str(tmp_path)
    sub = os.path.join(top, "sub")

    def answer(argv: list[str]) -> tuple[int, bytes, bytes]:
        where = argv[argv.index("-C") + 1]
        if "rev-parse" in argv:
            return 0, f"{top}\n".encode(), b""
        if "ls-files" in argv and where == top:
            return 0, b"160000 " + b"0" * 40 + b" 0\tsub\0", b""
        if "--get-regexp" in argv and where == sub:
            return 1, b"", f"{_EXEC_FAILURE}\n".encode()
        return 1, b"", b""

    ran = _answer(monkeypatch, answer)
    with pytest.raises(gch.ConfigHookScanError, match="did not start"):
        _scan(tmp_path)
    assert ran[-1][ran[-1].index("-C") + 1] == sub


def test_a_submodule_scan_that_times_out_raises(monkeypatch, tmp_path) -> None:
    # git started in the submodule and did not answer in time, so the real call's git can
    # run there too: a missing answer is a refusal, not "no hooks".
    top = str(tmp_path)
    sub = os.path.join(top, "sub")

    def answer(argv: list[str]) -> tuple[int, bytes, bytes]:
        where = argv[argv.index("-C") + 1]
        if "rev-parse" in argv:
            return 0, f"{top}\n".encode(), b""
        if "ls-files" in argv and where == top:
            return 0, b"160000 " + b"0" * 40 + b" 0\tsub\0", b""
        if "--get-regexp" in argv and where == sub:
            raise subprocess.TimeoutExpired(argv, 10)
        return 1, b"", b""

    _answer(monkeypatch, answer)
    with pytest.raises(gch.ConfigHookScanError, match="timed out"):
        _scan(tmp_path)


# ── the worktree endpoint's git ─────────────────────────────────────────────


@pytest.fixture
def worktree_git(monkeypatch) -> list[Any]:
    """The worktree endpoint's real call, recorded and never run."""
    real_calls: list[Any] = []
    monkeypatch.setattr(wt, "sandboxed_spawn_argv", _passthrough)
    monkeypatch.setattr(wt, "run_limited", lambda *a, **k: real_calls.append(a) or None)
    return real_calls


@pytest.mark.parametrize(
    "line", [_UNSHARE, _LAUNCHER_EXITS["sandbox: BLOCKED"]], ids=["unshare", "blocked"]
)
def test_the_worktree_call_answers_a_launcher_refused_scan_as_its_own_refusal(
    monkeypatch, tmp_path, worktree_git, line: str
) -> None:
    _answer(monkeypatch, lambda argv: (1, b"", f"{line}\n".encode()))
    with pytest.raises(wt.SandboxUnavailable, match="sandbox"):
        wt._run_git(["worktree", "list"], str(tmp_path))
    assert worktree_git == []


def test_a_scan_whose_git_could_not_exec_reads_as_a_git_failure(
    monkeypatch, tmp_path, worktree_git
) -> None:
    # The launcher built the sandbox and git did not start in it: not a missing backend,
    # so the call fails as git, and a caller that reads git's reason gets the line.
    _answer(monkeypatch, lambda argv: (1, b"", f"{_EXEC_FAILURE}\n".encode()))
    own = wt._run_git(["rev-parse", "--show-toplevel"], str(tmp_path), scan_git_stderr=True)
    assert (own.returncode, own.stderr) == (128, f"{_EXEC_FAILURE}\n")
    short = wt._run_git(["worktree", "list"], str(tmp_path))
    assert short.returncode == 128
    assert short.stderr.startswith("fatal: the sandbox did not start the scan's git (1): ")
    assert worktree_git == []
