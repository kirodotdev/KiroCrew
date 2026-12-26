"""A profile bound to an agent judges that agent's calls in a native workflow step.

A governance profile bound with ``{"type": "task", "id": "<agent>"}`` limits that agent
wherever the tool gate is told its name. A native ``ctx.agent()`` step streams under
``AUTO_APPROVE``, so the gate is the only check before the approval: each executor
(the cold ``build_agent_fn``, the pool's warm worker and its unpooled leg) tells it the
agent the step's session runs, as the session manager records it when the step reuses
a session.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401

import kiro_crew.dashboard.handlers.usage as usage_mod
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST
from kiro_crew.sel import SecurityEventLog
from kiro_crew.workflows.agent_exec import build_agent_fn
from kiro_crew.workflows.agent_pool import build_pooled_agent_fn


class _Session:
    """A step's session whose agent asks for one ``execute_bash`` call."""

    def __init__(self, agent: str) -> None:
        self.capabilities = capabilities_for(ACP_BACKEND_KIRO)
        self._agent = agent
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", title="execute_bash")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, **_kw):
        self.rejected.append(request_id)

    def set_delete_delay(self, seconds) -> None:
        return None


class _Sessions:
    """A session manager double that hands every key the one session.

    With *records_agents* it answers ``get_agent`` as a live manager does: the agent the
    key's session first started with, since a later step on that key reuses it.
    """

    def __init__(self, session: _Session, *, records_agents: bool = False) -> None:
        self._session = session
        self._agents: dict[str, str] = {}
        self.release = MagicMock()
        self.destroy = AsyncMock()
        if records_agents:
            self.get_agent = lambda key: self._agents.get(key, "")

    async def get_or_create(self, key, *, agent=None, **_kw):
        self._agents.setdefault(key, agent or "")
        return self._session, False, False


@pytest.fixture
def tool_rows(tmp_path, monkeypatch):
    """A synchronous security log under ``tmp_path``; returns its tool rows."""
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    log = SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    assert log is SecurityEventLog()
    # A step writes its usage row; keep it off disk.
    monkeypatch.setattr(usage_mod, "_write_token_record", lambda record, now: None)

    def _rows() -> list[tuple[str, str]]:
        path = tmp_path / "sel" / "security_events.jsonl"
        if not path.exists():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [
            (e["outcome"], e.get("agent", ""))
            for e in events
            if e.get("event_type") == "tool_invocation" and e.get("request_id") == "rq1"
        ]

    return _rows


def _profile(name: str, bind_type: str, allow: list[str]) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": name},
                "tools": {"mode": "allow", "allow": allow},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _researcher_reads_only() -> None:
    _profile("researcher", "task", ["read"])


async def _cold_step(sessions: _Sessions, agent: str, **opts) -> None:
    fn = build_agent_fn(sessions, run_id="wf1", app=opts.pop("app", ""))
    await fn("do it", {"agent": agent, **opts})


async def _pooled_step(sessions: _Sessions, agent: str, **opts) -> None:
    fn, pool = build_pooled_agent_fn(sessions, run_id="wf1", default_agent=agent)
    try:
        await fn("do it", opts)
    finally:
        await pool.shutdown()


async def _unpooled_step(sessions: _Sessions, agent: str, **opts) -> None:
    fn, pool = build_pooled_agent_fn(sessions, run_id="wf1")
    try:
        await fn("do it", {"agent": agent, "session": "notes", **opts})
    finally:
        await pool.shutdown()


@pytest.mark.parametrize(
    "step", [_cold_step, _pooled_step, _unpooled_step], ids=["cold", "pooled", "unpooled"]
)
@pytest.mark.parametrize(
    ("agent", "refused"), [("researcher", True), ("writer", False)], ids=["bound", "unbound"]
)
def test_a_step_agents_own_profile_judges_its_calls(tool_rows, step, agent, refused):
    _researcher_reads_only()
    session = _Session(agent)
    asyncio.run(step(_Sessions(session), agent))
    # The profile bound to the step's agent refuses the call it does not
    # allow; an agent with no profile of its own runs it.
    assert (session.rejected, session.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    assert tool_rows() == [("denied" if refused else "auto_approved", agent)]


@pytest.mark.parametrize("step", [_cold_step, _unpooled_step], ids=["cold", "unpooled"])
def test_a_reused_session_is_judged_as_the_agent_it_runs(tool_rows, step):
    """A ``session=`` step that names another agent still runs the live session's agent."""
    _researcher_reads_only()
    session = _Session("")
    sessions = _Sessions(session, records_agents=True)

    async def _two_steps() -> None:
        await step(sessions, "researcher", session="notes")
        await step(sessions, "writer", session="notes")

    asyncio.run(_two_steps())
    assert (session.rejected, session.approved) == (["rq1", "rq1"], [])
    assert tool_rows() == [("denied", "researcher")] * 2


def test_the_runs_app_profile_still_decides_before_the_agents(tool_rows):
    _researcher_reads_only()
    _profile("notes-app", "app", ["read", "execute_bash"])
    session = _Session("researcher")
    asyncio.run(_cold_step(_Sessions(session), "researcher", app="notes-app"))
    assert (session.rejected, session.approved) == ([], ["rq1"])
    assert tool_rows() == [("auto_approved", "researcher")]
