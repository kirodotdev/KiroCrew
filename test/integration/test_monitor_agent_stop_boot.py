"""Who stopped a structured monitor decides the next arm, across a real boot.

The agent's own ``monitor_stop`` records ``agent_stop``; the session may then
arm again, for any pull request, the stopped one included. A person's Stop from the
dashboard route records ``user_stop`` and refuses every re-arm. Both records
survive a restart with their rule. Each arm is the agent's real path: the MCP
tool reads the booted gateway's ``/api/autonudge/session-monitor`` and emits a
directive, and the gateway's directive applier arms it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import mcp_core, session_directive
from kiro_crew.autonudge import get_instance, structured_monitor_binding_key_for
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.testing.wait import async_wait_until

PR_A = "https://github.com/acme/widgets/pull/101"
PR_B = "https://github.com/acme/widgets/pull/102"
PR_C = "https://github.com/acme/widgets/pull/103"


async def _reading(gw: Any, session_key: str) -> dict[str, Any]:
    return await gw.get_json(
        "/api/autonudge/session-monitor", auth=False, headers=gw.mcp_headers(session_key)
    )


async def _tool(gw: Any, session_key: str, tool: str, args: dict[str, Any]) -> str:
    """The MCP tool's answer, reading the booted gateway's endpoint as it would."""
    reading = await _reading(gw, session_key)
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=session_key),
        patch("kiro_crew.mcp_core._get", return_value=reading),
    ):
        return mcp_core._call_tool_inner(tool, args)


async def _agent(gw: Any, slot: str, tool: str, args: dict[str, Any]) -> str:
    """One agent tool call end to end: the tool, then the gateway's applier."""
    session_key = f"dashboard:{slot}"
    answer = await _tool(gw, session_key, tool, args)
    directive = session_directive.decode(answer, tool)
    if directive is None:
        return answer
    return await apply_session_directive(
        gw.state,
        gw.state.get_slot(slot),
        session_key,
        tool,
        directive,
        producer_is_user_facing=True,
    )


def _watch(target: str) -> dict[str, Any]:
    return {"kind": "github_pull_request", "target": target, "objective": "review_ready"}


async def _service_started() -> None:
    """A boot is ready once it serves HTTP; the monitor service starts after that."""
    await async_wait_until(lambda: get_instance() is not None)


def _monitor(slot: str) -> Any:
    svc = get_instance()
    assert svc is not None
    return svc.get_by_slot(structured_monitor_binding_key_for(f"dashboard:{slot}") or "")


@pytest.mark.asyncio
async def test_who_stopped_decides_the_next_arm_across_a_restart(gateway_boot) -> None:
    async with gateway_boot() as gw:
        await _service_started()
        agent_slot = (await gw.post_json("/api/chat/slots", {"memory_mode": "persistent"}))["key"]
        person_slot = (await gw.post_json("/api/chat/slots", {"memory_mode": "persistent"}))["key"]

        # The agent stops its own watch, then watches the same pull request again.
        assert "started" in await _agent(gw, agent_slot, "monitor_watch", _watch(PR_A))
        assert "retained" in await _agent(gw, agent_slot, "monitor_stop", {"reason": "merged"})
        stopped = _monitor(agent_slot)
        assert stopped.monitor.stopped_reason == "agent_stop"
        reading = await _reading(gw, f"dashboard:{agent_slot}")
        assert reading["monitor"]["stopped_reason"] == "agent_stop"

        assert "started" in await _agent(gw, agent_slot, "monitor_watch", _watch(PR_A))
        assert _monitor(agent_slot).id != stopped.id
        assert _monitor(agent_slot).monitor.target == PR_A

        # A person's Stop from the dashboard refuses every re-arm.
        assert "started" in await _agent(gw, person_slot, "monitor_watch", _watch(PR_A))
        person_loop = _monitor(person_slot)
        await gw.post_json(f"/api/monitors/{person_loop.id}/stop", {})
        assert _monitor(person_slot).monitor.stopped_reason == "user_stop"
        refused = await _agent(gw, person_slot, "monitor_watch", _watch(PR_C))
        assert "NOT applied" in refused and "retained as evidence" in refused

        # The agent stops its second watch too, so a restart carries one of each.
        assert "retained" in await _agent(gw, agent_slot, "monitor_stop", {"reason": "done"})

        await gw.restart()
        await _service_started()

        assert _monitor(agent_slot).monitor.stopped_reason == "agent_stop"
        assert _monitor(person_slot).monitor.stopped_reason == "user_stop"
        assert "started" in await _agent(gw, agent_slot, "monitor_watch", _watch(PR_B))
        assert _monitor(agent_slot).monitor.target == PR_B
        assert "NOT applied" in await _agent(gw, person_slot, "monitor_watch", _watch(PR_C))
        assert _monitor(person_slot).id == person_loop.id
