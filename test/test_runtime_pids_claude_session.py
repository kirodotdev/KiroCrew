"""A session whose client owns its own process reports that pid in ``runtime_pids``.

Kiro, KAS and Codex sessions run on a shared runtime (``client._runtime``); a
Claude Code session's client starts its own process instead and has no
``_runtime``. Its row carries the client's own ``_pid`` (not ``pid`` None, which
``resource_status`` reads as "unmeasured, ? processes"),
judged by the same reaped-pid rules as a runtime's: an exited process, a dropped
handle or another start token gives None.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.testing.ids import unallocatable_pids

PID, RUNTIME_PID, MCP_PID = unallocatable_pids(3)
KEY = "dashboard:chat-1"


def _manager():
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    return SessionManager(cfg=cfg, provider_factory=None)


def _claude_client(process: object = None, **extra: object) -> SimpleNamespace:
    if process is None:
        process = SimpleNamespace(returncode=None)
    return SimpleNamespace(_pid=PID, _process=process, **extra)


def _with_session(client: object):
    from kiro_crew.session import _Session

    mgr = _manager()
    provider = SimpleNamespace(_client=client, client=client)
    mgr._sessions[KEY] = _Session(provider=provider)
    return mgr


def _row(mgr) -> dict:
    (row,) = [r for r in mgr.runtime_pids() if "sid" in r]
    return row


def test_a_claude_session_row_carries_its_clients_pid() -> None:
    assert _row(_with_session(_claude_client()))["pid"] == PID


@pytest.mark.parametrize(
    "process",
    [SimpleNamespace(returncode=0), SimpleNamespace(returncode=-9)],
    ids=["exited", "killed"],
)
def test_a_reaped_claude_client_has_no_pid(process) -> None:
    assert _row(_with_session(_claude_client(process)))["pid"] is None


def test_a_claude_client_whose_handle_was_dropped_has_no_pid() -> None:
    client = SimpleNamespace(_pid=PID, _process=None)
    assert _row(_with_session(client))["pid"] is None


def test_a_recycled_pid_with_another_start_token_is_not_reported(monkeypatch) -> None:
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: "another-process")
    client = _claude_client(_spawn_start_token="spawned")
    assert _row(_with_session(client))["pid"] is None


def test_a_claude_client_not_started_yet_has_no_pid() -> None:
    client = SimpleNamespace(_pid=None, _process=None)
    assert _row(_with_session(client))["pid"] is None


# ── legit uses that keep working ──


def test_a_shared_runtime_session_still_reports_the_runtime_pid() -> None:
    runtime = SimpleNamespace(pid=RUNTIME_PID, _process=SimpleNamespace(returncode=None))
    # The client's own _pid (if any) does not replace the runtime's.
    client = SimpleNamespace(_runtime=runtime, _pid=PID, _owns_runtime=False)
    row = _row(_with_session(client))
    assert row["pid"] == RUNTIME_PID
    assert row["owns_runtime"] is False


def test_a_reaped_shared_runtime_still_reports_no_pid() -> None:
    runtime = SimpleNamespace(pid=RUNTIME_PID, _process=SimpleNamespace(returncode=0))
    assert _row(_with_session(SimpleNamespace(_runtime=runtime, _pid=PID)))["pid"] is None


def test_the_memory_guard_pairs_are_unchanged() -> None:
    """The RSS guard reads ``get_pid`` (the client's ``_pid``), not this row."""
    mgr = _with_session(_claude_client())
    assert mgr.get_pid(KEY) == PID


def test_identity_publication_still_names_one_tenant() -> None:
    from kiro_crew.messaging import identity

    mgr = _with_session(_claude_client())
    # One tenant: the pid file is written in its single-session shape.
    assert identity._sessions_on_pid(mgr, PID) == [KEY]


def test_a_claude_session_mcp_call_is_attributed_to_that_session() -> None:
    from kiro_crew.dashboard.token_auth_callers import _live_session_keys_on_chain

    mgr = _with_session(_claude_client())
    request = SimpleNamespace(app={"state": SimpleNamespace(sessions=mgr)})
    # The MCP server's own pid first, then its Claude Code ancestor.
    assert _live_session_keys_on_chain(request, [MCP_PID, PID]) == frozenset({KEY})
