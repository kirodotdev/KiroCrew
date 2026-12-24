"""A session whose runtime process was reaped carries no pid in ``runtime_pids``.

Readers of the snapshot map a row's pid to its session key (the dashboard's
peer check, the turn-identity publisher). The kernel recycles a pid number once
its process is reaped, so a reaped runtime's number may already name another
process, which would then be taken for that session. The session keeps its row
(the Sessions tab still lists it) with ``pid`` None. A dead transport over a
process that still runs keeps the pid: the number is still that process's.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.testing.ids import unallocatable_pids

PID, OTHER_PID = unallocatable_pids(2)


def _manager():
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    return SessionManager(cfg=cfg, provider_factory=None)


def _pid_of_session(runtime: object) -> object:
    from kiro_crew.session import _Session

    mgr = _manager()
    provider = SimpleNamespace(_client=SimpleNamespace(_runtime=runtime))
    mgr._sessions["dashboard:chat-1"] = _Session(provider=provider)
    (row,) = [r for r in mgr.runtime_pids() if "sid" in r]
    return row["pid"]


def _runtime(process: object, *, dead_transport: bool = False) -> SimpleNamespace:
    return SimpleNamespace(pid=PID, _process=process, _dead=dead_transport)


@pytest.mark.parametrize(
    "process",
    [SimpleNamespace(returncode=0), SimpleNamespace(returncode=-9), None],
    ids=["exited", "killed", "handle-dropped"],
)
def test_a_session_whose_runtime_was_reaped_has_no_pid(process: object) -> None:
    assert _pid_of_session(_runtime(process)) is None


def test_a_session_whose_runtime_runs_keeps_its_pid() -> None:
    assert _pid_of_session(_runtime(SimpleNamespace(returncode=None))) == PID


def test_a_dead_transport_over_a_running_process_keeps_its_pid() -> None:
    runtime = _runtime(SimpleNamespace(returncode=None), dead_transport=True)
    assert _pid_of_session(runtime) == PID


def test_a_runtime_with_no_process_handle_keeps_its_pid() -> None:
    assert _pid_of_session(SimpleNamespace(pid=OTHER_PID)) == OTHER_PID


# ── a runtime that recorded its start token at spawn ──


def _tokened(process: object) -> SimpleNamespace:
    return SimpleNamespace(pid=PID, _process=process, _dead=False, _spawn_start_token="spawned")


def test_a_tokened_runtime_whose_pid_carries_another_token_has_no_pid(monkeypatch) -> None:
    """Covers the window before asyncio sets ``returncode`` on a reaped child."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "another-process")
    assert _pid_of_session(_tokened(SimpleNamespace(returncode=None))) is None


@pytest.mark.parametrize(
    ("process", "pid"),
    [(SimpleNamespace(returncode=None), PID), (SimpleNamespace(returncode=0), None), (None, None)],
    ids=["running", "exited", "handle-dropped"],
)
def test_an_unreadable_token_falls_to_the_process_handle(monkeypatch, process, pid) -> None:
    """A failed read is not a verdict: a live parent keeps its pid, so a shared
    runtime is never published as one session's alone."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: None)
    assert _pid_of_session(_tokened(process)) == pid


def test_a_tokened_root_that_survived_its_kill_keeps_its_pid(monkeypatch) -> None:
    """The kill ladder drops the handle even when the root did not exit."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(
        platform_compat, "get_process_start_id", lambda pid: "spawned" if pid == PID else None
    )
    assert _pid_of_session(_tokened(None)) == PID
