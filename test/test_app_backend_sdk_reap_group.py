"""``reap_group`` on the backend SDK's ``run_sandboxed_async`` (seam level 82).

What is pinned is what an app cannot check for itself: with ``reap_group=True`` the
child's process group is killed once the child exits normally, before the call returns,
so a background process the child left in its group does not outlive the call; the read
ends at the child's exit, so a leftover that keeps a pipe open does not turn the answer
into a timeout, and the read keeps draining while it waits, so a child that writes more
than a pipe holds still returns all of it; the default leaves today's behaviour as it
was; and a value that is not a bool, or ``True`` on Windows, is refused before anything
is prepared.

The preparation is stubbed to pass the argv through, so these children run unsandboxed;
the real sandbox is shown on a real machine.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import sys
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.backend_sdk import spawn as sdk_spawn
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_POSIX_ONLY = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="process groups are POSIX")

#: Leaves a background sleep with its output closed, prints its pid and exits.
_DETACHED_SLEEP = "sleep 600 >/dev/null 2>&1 & echo $!"
#: Leaves a background sleep that keeps the captured stdout open, then answers.
_PIPE_HOLDING_SLEEP = "sleep 600 & echo $!; echo answer"
#: More than a pipe buffer holds, written before the child exits.
_LARGE_OUTPUT_BYTES = 256 * 1024


def _pass_through(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    prepared: list[list[str]] = []

    async def fake_prepare(argv, mode, *, env, strip_python_env, **_masks):
        prepared.append(list(argv))
        return (list(argv), {"PATH": os.environ.get("PATH", "")}, None)

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", fake_prepare)
    return prepared


def _run(argv: list[str], **kwargs: Any) -> Any:
    return asyncio.run(
        asyncio.wait_for(
            sdk.run_sandboxed_async(argv, timeout=FALLBACK_TIMEOUT_SECS, **kwargs),
            timeout=FALLBACK_TIMEOUT_SECS * 2,
        )
    )


def _first_pid(stdout: bytes) -> int:
    return int(stdout.split()[0])


def _gone(pid: int) -> None:
    wait_until(
        lambda: not platform_compat.pid_exists(pid),
        timeout=FALLBACK_TIMEOUT_SECS,
        describe=lambda: f"background sleep {pid} outlived the call",
    )


def _kill_leftover(pid: int | None) -> None:
    if pid is not None and platform_compat.pid_exists(pid):
        platform_compat.kill_pid(pid, platform_compat.SIGKILL)


def test_the_keyword_is_published_at_level_eighty_two() -> None:
    parameter = inspect.signature(sdk.run_sandboxed_async).parameters["reap_group"]
    assert parameter.default is False
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert sdk._KEYWORD_LEVELS["reap_group"] == 82 <= sdk.SDK_LEVEL == APP_SDK_LEVEL
    assert "reap_group" not in sdk.__all__


@_POSIX_ONLY
def test_a_normal_exit_kills_what_the_child_left_in_its_group(monkeypatch) -> None:
    _pass_through(monkeypatch)
    pid = None
    try:
        done = _run(["sh", "-c", _DETACHED_SLEEP], reap_group=True)
        pid = _first_pid(done.stdout)
        assert done.returncode == 0
        _gone(pid)
    finally:
        _kill_leftover(pid)


@_POSIX_ONLY
def test_the_default_still_leaves_the_background_process_running(monkeypatch) -> None:
    _pass_through(monkeypatch)
    pid = None
    try:
        done = _run(["sh", "-c", _DETACHED_SLEEP])
        pid = _first_pid(done.stdout)
        assert platform_compat.pid_exists(pid)
    finally:
        _kill_leftover(pid)


@_POSIX_ONLY
def test_a_leftover_holding_the_pipe_does_not_turn_the_answer_into_a_timeout(
    monkeypatch,
) -> None:
    _pass_through(monkeypatch)
    pid = None
    try:
        done = _run(["sh", "-c", _PIPE_HOLDING_SLEEP], reap_group=True)
        pid = _first_pid(done.stdout)
        assert done.stdout.split()[1:] == [b"answer"]
        _gone(pid)
    finally:
        _kill_leftover(pid)


@_POSIX_ONLY
def test_the_group_kill_composes_with_the_output_cap(monkeypatch) -> None:
    _pass_through(monkeypatch)
    pid = None
    try:
        done = _run(["sh", "-c", _DETACHED_SLEEP], reap_group=True, max_output_bytes=64)
        pid = _first_pid(done.stdout)
        _gone(pid)
    finally:
        _kill_leftover(pid)


@_POSIX_ONLY
@pytest.mark.parametrize("cap", [None, _LARGE_OUTPUT_BYTES])
def test_the_read_keeps_draining_while_it_waits_for_the_exit(monkeypatch, cap) -> None:
    _pass_through(monkeypatch)
    write = f"import sys; sys.stdout.buffer.write(b'x' * {_LARGE_OUTPUT_BYTES})"
    done = _run([sys.executable, "-c", write], reap_group=True, max_output_bytes=cap)
    assert done.returncode == 0
    assert done.stdout == b"x" * _LARGE_OUTPUT_BYTES


@_POSIX_ONLY
def test_a_group_not_read_while_the_child_lived_is_killed_through_its_members(
    monkeypatch,
) -> None:
    _pass_through(monkeypatch)
    monkeypatch.setattr(platform_compat, "_isolated_group_of_live_child", lambda pid, **_: None)
    pid = None
    try:
        done = _run(["sh", "-c", _DETACHED_SLEEP], reap_group=True)
        pid = _first_pid(done.stdout)
        _gone(pid)
    finally:
        _kill_leftover(pid)


def test_a_group_with_no_member_left_is_not_signalled(monkeypatch) -> None:
    signalled: list[tuple[int, int]] = []
    monkeypatch.setattr(platform_compat, "pgroup_exists", lambda pgid: False)
    monkeypatch.setattr(
        platform_compat, "kill_process_group", lambda pgid, sig: signalled.append((pgid, sig))
    )

    class _Exited:
        pid = 4242

    sdk_spawn._kill_exited_group(_Exited(), None)  # type: ignore[arg-type]
    assert signalled == []
    sdk_spawn._kill_exited_group(_Exited(), 4242)  # type: ignore[arg-type]
    assert signalled == [(4242, platform_compat.SIGKILL)]


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_a_value_that_is_not_a_bool_is_refused_before_anything_is_prepared(
    monkeypatch, value
) -> None:
    prepared = _pass_through(monkeypatch)
    with pytest.raises(TypeError, match="reap_group must be a bool"):
        _run(["sh", "-c", "true"], reap_group=value)
    assert prepared == []


def test_true_is_refused_on_windows_before_anything_is_prepared(monkeypatch) -> None:
    prepared = _pass_through(monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    with pytest.raises(ValueError, match="refused on Windows"):
        _run(["cmd", "/c", "echo", "answer"], reap_group=True)
    assert prepared == []
