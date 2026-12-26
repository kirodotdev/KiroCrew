"""A run launched into a chat where nobody typed keeps the chat's session record.

Kiro Crew deletes the engine record of a KAS session that ends having run nothing
(``kas_record_retirement``): every teardown verb and the gateway's close read the
session handle's ``holds_engine_state``, which a prompt or a KAS command sets before
it goes out. The launch route starts a run on the chat's live session with no
prompt, and that session is the run's parent. So the route marks it before the run
goes out, and a reset, close or delete of the chat, or a gateway stop, while the run
goes keeps the parent's record, and at a stop the chat's resume of it.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_kas_workflows_launch_settle import hooks  # noqa: F401 -- an empty hooks setup
from test_kas_workflows_launch_settle import KEY, _Agent, _resolved_as, _sessions
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _Chat, _launch

from kiro_crew import released_sessions
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ``kas`` puts the routes' router in place; ``hooks`` gives agent a1 and no hook.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("kas", "hooks")]

SID = "sess_5d0c1e2f-3a4b-4c5d-8e6f-7a8b9c0d1e2f"


class _KasAgent(_Agent):
    """Sessions as the record delete reads them: each owns its process, with a real handle."""

    def __init__(self) -> None:
        super().__init__(frozenset())

    def factory(self, session_key=None, agent=None, channel_id=None, **kwargs):
        provider = super().factory(session_key, agent, channel_id, **kwargs)
        inner = provider.client
        inner.session_id = inner._session_id = SID
        inner._owns_runtime = True
        inner._handle = AcpSessionHandle(SID, asyncio.Queue(), inner.runtime)
        provider._client = inner
        provider.is_kas_backend = True
        provider.session_id = SID
        provider.cwd = ""
        provider.kas_memory_mode = ""
        provider._kas_shutdown_unconfirmed = False
        return provider


def _deleted() -> list[str]:
    """The session ids whose engine record a teardown scheduled for deletion."""
    directory = released_sessions.released_sessions_dir()
    return sorted(p.stem for p in directory.glob("*.json")) if directory.exists() else []


async def _launched_where_nobody_typed(tmp_path, monkeypatch):
    """A run launched in an idle chat whose session the background start brought up."""
    agent = _KasAgent()
    sessions = _sessions(agent)
    _resolved_as(monkeypatch, "a1")
    await asyncio.wait_for(sessions.get_or_create(KEY, agent="a1"), FALLBACK_TIMEOUT_SECS)
    sessions.release(KEY)
    status, body = await _launch(_Chat(str(tmp_path), agent="a1"), sessions)
    return agent, sessions, status, body


@pytest.mark.parametrize("verb", ["reset", "remove", "destroy"])
async def test_a_teardown_after_a_launch_where_nobody_typed_keeps_the_runs_parent(
    tmp_path, monkeypatch, verb
):
    # Given: a run launched in a chat where nobody typed, on the chat's live session
    agent, sessions, status, body = await _launched_where_nobody_typed(tmp_path, monkeypatch)
    try:
        # When: the chat's session is reset, removed or destroyed while the run goes
        await getattr(sessions, verb)(KEY)
    finally:
        await sessions.close_all()

    # Then: the run started on that session, and no delete of its record is scheduled
    assert status == 200, body
    assert [m for m, _p in agent.runtimes[0].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert _deleted() == []


async def test_a_gateway_stop_after_a_launch_where_nobody_typed_keeps_the_runs_parent(
    tmp_path, monkeypatch
):
    from kiro_crew import session as session_mod

    # Given: a run launched in a chat where nobody typed, on the chat's live session;
    # the gateway's close maps and retires ACP providers, and reads the stand-in as one
    monkeypatch.setattr(session_mod, "_load_acp_provider_type", lambda: AsyncMock)
    agent, sessions, status, body = await _launched_where_nobody_typed(tmp_path, monkeypatch)

    # When: the gateway stops while the run goes
    await sessions.close_all()

    # Then: the run's parent keeps its record, and the chat resumes it after the restart
    assert status == 200, body
    assert [m for m, _p in agent.runtimes[0].calls] == [wire.METHOD_NEW, wire.METHOD_INVOKE]
    assert _deleted() == []
    assert sessions._session_map.sid_unlanded_pending(KEY) is False
