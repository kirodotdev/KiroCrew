"""On a runner, a subagent that needs more memory than it has is refused, not queued.

A subagent runs where its chat runs, so one in a 2 GB cloud sandbox can never clear
a 3 GB bar. Only a runner lease's own gateway refuses: anywhere else the start waits. Every kernel input is fabricated, so the tests run the same on every OS.
"""

from __future__ import annotations

from io import StringIO
from pathlib import PurePosixPath
from unittest.mock import MagicMock, patch

import pytest

import kiro_crew.subagent as sa
from kiro_crew.connected_servers import hosted_sessions
from kiro_crew.testing.wait import async_wait_until

GIB = 1024**3
ROOT = PurePosixPath("/sys/fs/cgroup")

pytestmark = pytest.mark.usefixtures("close_subagent_managers")


def _host(
    monkeypatch, *, total: float, free: float, limit: float | None = None, machine: float = 64
) -> None:
    """``/proc/meminfo`` with *total* and *free* GB, in a cgroup of *limit* GB, on a
    host that reports *machine* GB."""
    kb = 1024 * 1024
    text = f"MemTotal: {int(total * kb)} kB\nMemAvailable: {int(free * kb)} kB\n"

    levels = {}
    if limit is not None:
        levels = {f"{ROOT}/memory.max": int(limit * GIB), f"{ROOT}/memory.current": 0}

    def fake_open(path, *args, **kwargs):
        if str(path) != "/proc/meminfo":
            raise FileNotFoundError(path)
        return StringIO(text)

    monkeypatch.setattr(sa.platform_compat, "IS_LINUX", True, raising=False)
    monkeypatch.setattr(sa.platform_compat, "IS_MACOS", False, raising=False)
    monkeypatch.setattr(sa, "open", fake_open, raising=False)
    monkeypatch.setattr(sa, "_read_int_file", levels.get)
    monkeypatch.setattr(sa, "_cgroup_memory_roots", lambda: [(ROOT, ROOT, True)])
    monkeypatch.setattr(sa, "_agents_slice_available_gb", lambda: -1.0)
    monkeypatch.setattr(sa, "_agents_slice_cgroup_dir", lambda: None)
    monkeypatch.setattr(sa, "_agents_slice_levels", lambda: [])
    monkeypatch.setattr(sa.platform_compat, "host_total_mib", lambda: int(machine * 1024))


@pytest.fixture
def spawner(monkeypatch):
    """Managers with the shipped floor (2 GB) and an unmeasured start (1 GB)."""
    sessions = MagicMock()
    sessions.get_agent_selection.return_value = ("template", "")
    with patch("kiro_crew.subagent.KiroCrewConfig") as cfg, patch("kiro_crew.subagent.sel") as sel:
        cfg.load.return_value.agent.spawn_min_memory_gb = 2.0
        cfg.load.return_value.agent.subagent_cost_gb = 0.5
        manager = sa.SubagentManager(
            sessions=sessions, ctx_builder=MagicMock(), on_done=MagicMock(), max_concurrent=3
        )
        yield manager, sel.return_value.log_tool_invocation


@pytest.fixture
def on_runner(monkeypatch):
    """What makes this gateway a lease's own; call it to say its sandbox can be copied."""

    def hosted(copies: bool) -> None:
        chat = hosted_sessions.HostedSession("s", "w", "unix:/x", "k", copies=copies)
        monkeypatch.setitem(hosted_sessions.HOSTED, "s", chat)

    hosted(False)
    return hosted


def test_the_same_start_waits_anywhere_but_on_a_runner(monkeypatch, spawner) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=2.0, free=0.8)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.queued and not info.done and not info.error


def test_a_start_the_runner_can_never_fit_is_refused(monkeypatch, spawner, on_runner) -> None:
    manager, log = spawner
    _host(monkeypatch, total=2.0, free=0.8)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.done and not info.queued
    assert info.error_code == "memory_never_fits"
    assert "2.0 GB of memory in all" in info.error and "3.0 GB free" in info.error
    assert "never start here" in info.error and "fork_sandbox" not in info.error
    assert log.call_args[1]["outcome"] == "rejected_memory_never_fits"
    assert not manager._memory_waits and not manager._queue


def test_a_containers_limit_is_its_total(monkeypatch, spawner, on_runner) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=32, free=20, limit=2)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.error_code == "memory_never_fits" and "has 2.0 GB" in info.error


def test_the_hosts_own_total_counts(monkeypatch, spawner, on_runner) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=32, free=0.8, machine=2)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.error_code == "memory_never_fits" and "has 2.0 GB" in info.error


def test_a_start_that_could_fit_later_still_waits(monkeypatch, spawner, on_runner) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=8, free=0.8)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.queued and not info.done and not info.error


@pytest.mark.asyncio
async def test_an_accepted_row_fails_and_names_the_copy_a_cloud_sandbox_offers(
    monkeypatch, spawner, on_runner
) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=2.0, free=0.8)
    on_runner(copies=True)
    info = await manager.spawn_async("t", parent_session_key="s")
    assert info.done and info.error_code == "memory_never_fits"
    assert "session_create and fork_sandbox: true" in info.error
    store = manager._admission.taskq_store()
    assert store is not None
    await async_wait_until(lambda: store.state_of(info.id) == "failed")


def test_an_unknown_total_refuses_nothing(monkeypatch, spawner, on_runner) -> None:
    manager, _log = spawner
    _host(monkeypatch, total=2.0, free=0.8)
    monkeypatch.setattr(sa, "spawn_memory_total_gb", lambda: -1.0)
    info = manager.spawn(task="t", parent_session_key="s")
    assert info.queued and not info.done
