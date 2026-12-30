"""The children ``kirocrew gateway`` starts before its big imports, and when each may start.

``gateway_early_start.start_early`` asks mise for the environment and git for the build
info on daemon threads while ``cli_server`` and ``dashboard.state`` load. What makes that
safe is pinned here: it runs after the steps that need one thread and no child, the
answer is read from the environment as it was, a refused thread or a failed question
reaches the taker, and the gateway command joins the build info before the loop starts
and hands the mise answer on.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew import env as env_mod
from kiro_crew import gateway_early_start
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout


def test_both_questions_are_asked_off_the_calling_thread(monkeypatch) -> None:
    """The caller goes on at once: each question is held here until the caller has."""
    go_on = threading.Event()
    asked_on: dict[str, bool] = {}

    def _mise(env: dict[str, str]) -> dict[str, str]:
        assert go_on.wait(default_timeout())
        asked_on["mise"] = threading.current_thread() is threading.main_thread()
        return {"PATH": "/mise/bin", "SEEN": env["KC_TEST_EARLY"]}

    def _build_info() -> tuple[str, str]:
        assert go_on.wait(default_timeout())
        asked_on["git"] = threading.current_thread() is threading.main_thread()
        return ("main", "abc123")

    monkeypatch.setattr(gateway_early_start, "mise_env_changes", _mise)
    monkeypatch.setenv("KC_TEST_EARLY", "as it was")
    early = gateway_early_start.start_early(_build_info)
    monkeypatch.setenv("KC_TEST_EARLY", "written since")
    assert not early.mise.done() and not early.build_info.done()
    go_on.set()
    assert early.build_info.result(default_timeout()) == ("main", "abc123")
    assert early.mise.result(default_timeout()) == {"PATH": "/mise/bin", "SEEN": "as it was"}
    assert asked_on == {"mise": False, "git": False}


def test_a_host_that_refuses_the_thread_gets_the_answer_inline(monkeypatch) -> None:
    class _Refused(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(gateway_early_start, "threading", SimpleNamespace(Thread=_Refused))
    monkeypatch.setattr(gateway_early_start, "mise_env_changes", lambda _env: {})
    early = gateway_early_start.start_early(lambda: ("main", "abc123"))
    assert early.build_info.done() and early.mise.done()
    assert (early.build_info.result(), early.mise.result()) == (("main", "abc123"), {})


def test_what_a_question_raises_is_raised_where_its_answer_is_taken(monkeypatch) -> None:
    def _no_home(_env: dict[str, str]) -> dict[str, str]:
        raise OSError("no home")

    monkeypatch.setattr(gateway_early_start, "mise_env_changes", _no_home)
    early = gateway_early_start.start_early(lambda: ("", ""))
    with pytest.raises(OSError, match="no home"):
        early.mise.result(default_timeout())


def test_a_cancelled_taker_leaves_the_thread_free_to_answer(monkeypatch) -> None:
    """A Ctrl-C cancels the start while it waits for mise. The thread's answer then lands
    in the future like any other, so the exit prints no traceback of the thread's."""
    release = threading.Event()
    failed: list[object] = []
    before = set(threading.enumerate())

    def _failed(args: threading.ExceptHookArgs) -> None:
        if args.thread in asking:
            failed.append(args.exc_type)

    monkeypatch.setattr(threading, "excepthook", _failed)

    def _mise(_env: dict[str, str]) -> dict[str, str]:
        assert release.wait(default_timeout())
        return {"PATH": "/mise/bin"}

    monkeypatch.setattr(gateway_early_start, "mise_env_changes", _mise)
    early = gateway_early_start.start_early(lambda: ("", ""))
    asking = [t for t in set(threading.enumerate()) - before if t.name == "kc-early-mise"]

    async def _take() -> None:
        await asyncio.wrap_future(early.mise)

    async def _cancelled_start() -> bool:
        taker = asyncio.create_task(_take())
        done, _pending = await asyncio.wait({taker}, timeout=0)
        assert not done
        taker.cancel()
        await asyncio.wait({taker}, timeout=default_timeout())
        return taker.cancelled()

    try:
        assert asyncio.run(_cancelled_start())
    finally:
        release.set()
        for thread in asking:
            thread.join(default_timeout())
    assert len(asking) == 1 and not asking[0].is_alive()
    assert failed == []
    assert early.mise.done() and early.mise.result() == {"PATH": "/mise/bin"}


def test_the_gateway_command_starts_them_after_the_one_thread_steps_and_before_the_imports(
    monkeypatch,
) -> None:
    """numpy's BLAS pool and the malloc cap need a process with one thread and no child,
    and a child inherits the Crashpad port unless it is cleared first."""
    from kiro_crew import cli, crashpad_inherit, numpy_blas_pool, platform_compat, reexec_children
    from kiro_crew.dashboard import state

    order: list[str] = []

    def _note(module: object, name: str, label: str, answer: object = None) -> None:
        monkeypatch.setattr(module, name, lambda *_a, **_k: order.append(label) or answer)

    _note(platform_compat, "limit_malloc_arenas", "malloc", platform_compat.MallocArenaCap())
    _note(numpy_blas_pool, "load_numpy_single_threaded", "numpy")
    _note(crashpad_inherit, "detach_inherited_crash_handler", "crashpad")
    _note(cli, "disarm_inherited_alarm", "alarm", True)
    _note(reexec_children, "adopt_inherited_children", "children")
    _note(state, "set_build_info", "build info set")
    monkeypatch.setattr(
        gateway_early_start, "mise_env_changes", lambda _env: {"KC_TEST_MISE": "set later"}
    )
    real_start = gateway_early_start.start_early

    def _start(build_info):
        order.append("early")
        return real_start(build_info)

    monkeypatch.setattr(gateway_early_start, "start_early", _start)
    gateway = MagicMock()
    monkeypatch.setattr(sys, "argv", ["kirocrew", "gateway"])
    with (
        patch("kiro_crew.cli_server._gateway", gateway),
        patch("kiro_crew.cli.asyncio.run"),
        patch("faulthandler.enable"),
    ):
        cli.main()
    assert order == ["malloc", "numpy", "crashpad", "alarm", "children", "early", "build info set"]
    answer = gateway.call_args.kwargs["mise_env"]
    assert answer.result(default_timeout()) == {"KC_TEST_MISE": "set later"}
    assert "KC_TEST_MISE" not in os.environ  # ``_gateway`` sets it, on the loop's thread


def test_the_imports_come_after_the_children_are_started() -> None:
    """The overlap is the point: started behind the imports, the children save nothing."""
    import inspect

    from kiro_crew import gateway_entry

    source = inspect.getsource(gateway_entry.start)
    started = source.index("early = start_early(git_build_info)")
    assert started < source.index("from kiro_crew.cli_server import _gateway")
    assert started < source.index("from kiro_crew.dashboard.state import set_build_info")


# ── the two questions ─────────────────────────────────────────────────────────


def test_mise_is_asked_without_touching_the_environment(monkeypatch, tmp_path: Path) -> None:
    """The question runs beside the imports; only the taker writes ``os.environ``."""
    monkeypatch.setenv("HOME", str(tmp_path))  # no mise shims folder, so no MISE_*_DIR pin
    monkeypatch.setattr(env_mod, "_mise_bin", lambda: "/m")
    answered = json.dumps({"PATH": "/mise/node:/usr/bin", "KEEP": "same"})
    done = subprocess.CompletedProcess(["/m"], 0, stdout=answered, stderr="")
    env = {"PATH": "/usr/bin", "KEEP": "same"}
    with patch_on_this_thread("subprocess.run", return_value=done):
        assert env_mod.mise_env_changes(env) == {"PATH": "/mise/node:/usr/bin"}
    assert env == {"PATH": "/usr/bin", "KEEP": "same"}


@pytest.mark.parametrize("detached", [False, True], ids=["on-a-branch", "detached"])
def test_one_git_child_answers_the_branch_and_the_commit(
    monkeypatch, tmp_path: Path, detached: bool
) -> None:
    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=tmp_path,
            capture_output=True,
            check=True,
            timeout=FALLBACK_TIMEOUT_SECS,
            **UTF8_TEXT,
        )
        return done.stdout.strip()

    git("init", "-q", "-b", "topic/one")
    git("commit", "-q", "--allow-empty", "-m", "first")
    if detached:
        git("checkout", "-q", "--detach")
    head = git("rev-parse", "HEAD")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path))
    env_mod.git_build_info.cache_clear()
    try:
        with patch_on_this_thread("subprocess.run", side_effect=subprocess.run) as spawned:
            assert env_mod.git_build_info() == ("HEAD" if detached else "topic/one", head[:12])
        spawned.assert_called_once()
    finally:
        env_mod.git_build_info.cache_clear()
