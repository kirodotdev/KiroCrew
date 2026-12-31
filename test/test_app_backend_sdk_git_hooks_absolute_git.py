"""The backend SDK's ``git=`` on the git hook listing (seam level 70).

What is pinned: the git a caller names is the listing's ``argv[0]`` on every scan call,
in the sync and async forms, still prepared by the gateway's sandbox chokepoint at the
caller's ``mode`` and ``env``; ``None`` runs ``git`` by name; a relative, empty, missing,
non-regular or non-executable path, or one holding a NUL, raises ``ValueError`` and a
value that is no path ``TypeError``, before anything is prepared; the async form stats
the path on a worker thread; and a listing the sandbox launcher did not start, or whose
git cannot be started unwrapped, raises ``GitHookScanError`` while a git that ran and
found no hook still lists none.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import git_config_hooks
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import git_hooks
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_FOUND = shutil.which("git")
needs_git = pytest.mark.skipif(_FOUND is None, reason="no git on PATH")
_LAUNCHER_EXEC_FAILURE = "sandbox: FATAL — cannot exec /opt/tools/git (No such file or directory)"


@pytest.fixture(autouse=True)
def _no_host_git_config(tmp_path, _floor_monkeypatch):
    # Only the hooks a test plants exist. Set through the isolation floor's own
    # MonkeyPatch, so a test's monkeypatch.undo() does not lift these pins.
    _floor_monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    _floor_monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    _floor_monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


def _absolute_git() -> str:
    assert _FOUND is not None
    return os.path.abspath(_FOUND)


def _repo_with_a_config_hook(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "hook.planted.command", "true"],
        ["config", "hook.planted.event", "pre-commit"],
    ):
        subprocess.run(
            ["git", *args],
            cwd=str(repo),
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    return repo


class _Chokepoint:
    """Stands in for ``sandbox.sandboxed_spawn_argv``: records, then runs the argv unwrapped."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str, dict[str, str] | None]] = []

    def __call__(self, argv, mode="standard", *, env=None, **_kw):
        self.calls.append((list(argv), mode, env))
        return list(argv), dict(env) if env is not None else dict(os.environ), None


@pytest.fixture
def chokepoint(monkeypatch) -> _Chokepoint:
    recorder = _Chokepoint()
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", recorder)
    return recorder


def _scan(asynchronous: bool, cwd: Any, **options: Any) -> list[str]:
    if asynchronous:
        return _run(sdk.git_hook_disable_args_async(cwd, **options))
    return sdk.git_hook_disable_args(cwd, **options)


_FORMS = pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])


# ── the git the caller names runs the listing ───────────────────────────────


@needs_git
@_FORMS
def test_the_named_git_is_every_listing_calls_program(
    tmp_path, chokepoint, asynchronous: bool
) -> None:
    repo = _repo_with_a_config_hook(tmp_path)
    git = _absolute_git()
    env = {**os.environ, "PROBE": "1"}
    args = _scan(asynchronous, repo, mode="strict", env=env, git=git)
    assert "hook.planted.enabled=false" in args
    assert chokepoint.calls, "the listing ran no git through the chokepoint"
    for argv, mode, seen_env in chokepoint.calls:
        assert argv[0] == git
        assert mode == "strict"
        assert seen_env is not None and seen_env.get("PROBE") == "1"


@needs_git
@_FORMS
def test_a_path_object_runs_as_the_path_it_names(tmp_path, chokepoint, asynchronous: bool) -> None:
    repo = _repo_with_a_config_hook(tmp_path)
    git = _absolute_git()
    _scan(asynchronous, repo, git=Path(git))
    assert {argv[0] for argv, _mode, _env in chokepoint.calls} == {str(Path(git))}


@needs_git
@_FORMS
def test_no_git_runs_git_by_name(tmp_path, chokepoint, asynchronous: bool) -> None:
    repo = _repo_with_a_config_hook(tmp_path)
    _scan(asynchronous, repo, git=None)
    assert chokepoint.calls and {argv[0] for argv, _mode, _env in chokepoint.calls} == {"git"}


@needs_git
@pytest.mark.skipif(os.name == "nt", reason="a symlink needs a privilege on Windows")
def test_a_link_to_an_executable_is_passed_on_as_given(tmp_path, chokepoint) -> None:
    repo = _repo_with_a_config_hook(tmp_path)
    link = tmp_path / "bin" / "git"
    link.parent.mkdir()
    link.symlink_to(_absolute_git())
    args = sdk.git_hook_disable_args(repo, git=str(link))
    assert "hook.planted.enabled=false" in args
    assert {argv[0] for argv, _mode, _env in chokepoint.calls} == {str(link)}


# ── what is refused before anything is prepared ─────────────────────────────


_NOT_AN_ABSOLUTE_FILE = {
    "relative name": lambda _root: "git",
    "relative path": lambda _root: os.path.join("bin", "git"),
    "empty": lambda _root: "",
    "missing": lambda root: str(root / "missing" / "git"),
    "directory": lambda root: str(root),
    "nul": lambda root: str(root / "git\x00tail"),
}


@_FORMS
@pytest.mark.parametrize("case", sorted(_NOT_AN_ABSOLUTE_FILE))
def test_a_git_that_is_not_an_absolute_existing_file_is_refused(
    tmp_path, chokepoint, asynchronous: bool, case: str
) -> None:
    with pytest.raises(ValueError):
        _scan(asynchronous, tmp_path, git=_NOT_AN_ABSOLUTE_FILE[case](tmp_path))
    assert chokepoint.calls == []


@_FORMS
@pytest.mark.skipif(os.name == "nt", reason="Windows reports every existing file as executable")
def test_a_file_that_cannot_be_executed_is_refused(tmp_path, chokepoint, asynchronous) -> None:
    plain = tmp_path / "git"
    plain.write_text("#!/bin/sh\n", encoding="utf-8")
    plain.chmod(stat.S_IRUSR | stat.S_IWUSR)
    with pytest.raises(ValueError, match="executable"):
        _scan(asynchronous, tmp_path, git=str(plain))
    assert chokepoint.calls == []


@_FORMS
@pytest.mark.parametrize(
    "value", [b"/usr/bin/git", 7, ["/usr/bin/git"]], ids=["bytes", "int", "list"]
)
def test_a_value_that_is_no_path_is_a_type_error(tmp_path, chokepoint, asynchronous, value) -> None:
    with pytest.raises(TypeError):
        _scan(asynchronous, tmp_path, git=value)
    assert chokepoint.calls == []


@_FORMS
def test_another_tier_is_refused_before_the_git_is_read(
    monkeypatch, tmp_path, chokepoint, asynchronous: bool
) -> None:
    stats: list[Any] = []
    monkeypatch.setattr(git_hooks, "_checked_git", lambda git: stats.append(git) or "git")
    with pytest.raises(ValueError):
        _scan(asynchronous, tmp_path, mode="cc", git="/usr/bin/git")
    assert stats == [] and chokepoint.calls == []


@needs_git
def test_the_async_form_reads_the_git_on_a_worker_thread(monkeypatch, tmp_path, chokepoint) -> None:
    repo = _repo_with_a_config_hook(tmp_path)
    git = _absolute_git()
    real = git_hooks._checked_git
    threads: list[int] = []

    def recording(value: Any) -> str:
        threads.append(threading.get_ident())
        return real(value)

    async def scan() -> tuple[list[str], int]:
        return await sdk.git_hook_disable_args_async(repo, git=git), threading.get_ident()

    monkeypatch.setattr(git_hooks, "_checked_git", recording)
    args, loop_thread = _run(scan())
    assert "hook.planted.enabled=false" in args
    assert len(threads) == 1 and threads[0] != loop_thread


# ── a listing the launcher did not start ────────────────────────────────────


def _scan_exits(monkeypatch, returncode: int, stderr: bytes) -> list[list[str]]:
    ran: list[list[str]] = []

    def run(argv, **_kw):
        ran.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode, b"", stderr)

    monkeypatch.setattr(git_config_hooks, "_run", run)
    return ran


@needs_git
@_FORMS
@pytest.mark.parametrize("named", [False, True], ids=["by-name", "absolute"])
def test_a_listing_the_launcher_did_not_start_raises_the_scan_error(
    monkeypatch, tmp_path, chokepoint, asynchronous: bool, named: bool
) -> None:
    ran = _scan_exits(monkeypatch, 1, f"{_LAUNCHER_EXEC_FAILURE}\n".encode())
    git = _absolute_git() if named else None
    with pytest.raises(sdk.GitHookScanError, match="did not start") as raised:
        _scan(asynchronous, tmp_path, mode="strict", git=git)
    assert _LAUNCHER_EXEC_FAILURE in (raised.value.git_stderr or "")
    assert len(ran) == 1 and ran[0][0] == (git or "git")


@_FORMS
def test_a_listing_whose_git_cannot_be_started_raises_the_scan_error(
    monkeypatch, tmp_path, chokepoint, asynchronous: bool
) -> None:
    # The chokepoint here hands the argv back unwrapped, as a spawned backend's own
    # sandbox does, so a git missing by its name is the spawn's own FileNotFoundError.
    def run(argv, **_kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(git_config_hooks, "_run", run)
    with pytest.raises(sdk.GitHookScanError, match="could not be started"):
        _scan(asynchronous, tmp_path, mode="strict")
    assert chokepoint.calls


@_FORMS
def test_a_git_that_found_no_hook_still_lists_none(
    monkeypatch, tmp_path, chokepoint, asynchronous: bool
) -> None:
    ran = _scan_exits(monkeypatch, 1, b"")
    args = _scan(asynchronous, tmp_path)
    assert ran and not any(arg.startswith("hook.") for arg in args)
    assert "submodule.recurse=false" in args
