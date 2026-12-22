"""With the runtime fabric off, the return gate is main: no hooks announced to an
engine, main's answer to a hooks list, nothing held and no binding read.

Main is MAIN_BASE. Every test here runs with the fabric off, the suite's default.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_taskq_admission_integration import (  # noqa: F401  (quiet: a fixture)
    SubagentManager,
    _manager,
    _store_path,
    quiet,
)

from kiro_crew.acp import kas_wire
from kiro_crew.acp import runtime_spawn_launch as launch_mod
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, KAS_CLIENT_CAPABILITIES, JsonRpcMessage
from kiro_crew.agent_budget import AGENT_BUDGET, PRIORITY_BACKGROUND
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.fabric_engine_capacity import ANYONE
from kiro_crew.hooks import ScriptHookStore, set_global_hook_store
from kiro_crew.learned_throttle_cap import StartWidth
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import finished


class _NoRoom(StartWidth):
    def width(self, in_flight: int, now: float) -> int | None:
        return 0


class _Runtime:
    def __init__(self) -> None:
        self.responses: list[tuple[Any, dict]] = []
        self.acp_backend = ACP_BACKEND_KAS

    async def send_response(self, request_id: Any, result: dict) -> None:
        self.responses.append((request_id, result))


@pytest.fixture(autouse=True)
def _no_global_store(_floor_monkeypatch):
    _floor_monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)  # off, whatever the run
    yield
    set_global_hook_store(None)  # type: ignore[arg-type]


def _list(trigger: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=5, method="_kiro/hooks/list", params={"trigger": trigger, "sessionId": "x"}
    )


def test_the_suite_runs_with_the_fabric_off():
    assert runtime_fabric_on() is False


def test_off_no_engine_is_told_hooks_are_on(monkeypatch):
    monkeypatch.setattr("kiro_crew.learned_throttle_cap.enabled_now", lambda: True)
    host = SimpleNamespace(acp_backend=ACP_BACKEND_KAS, _background_qos=True)
    caps = launch_mod._with_return_gate(host, KAS_CLIENT_CAPABILITIES)
    assert caps is KAS_CLIENT_CAPABILITIES  # main's object, not a copy
    assert "hooks" not in caps["_meta"]["kiro"]


@pytest.mark.parametrize("trigger", kas_wire.ACP_HOOK_TRIGGERS)
@pytest.mark.asyncio
async def test_off_a_hooks_list_gets_mains_answer_and_nothing_is_held(tmp_path, trigger):
    store = ScriptHookStore(tmp_path)
    store.create({"name": "audit", "event": "PreToolUse", "command": "echo hi"})
    store.create({"name": "after", "event": "PostToolUse", "command": "echo hi"})
    set_global_hook_store(store)
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = "r-5"
    expected = kas_wire.hooks_list_response(
        _list(trigger).params, session_key="r-5", listed=kas_wire.ListedHookStore()
    )
    await finished(AGENT_BUDGET.acquire("r-5", priority=PRIORITY_BACKGROUND), "acquire")
    await handle._answer_kas_hooks_request(_list(trigger))
    assert handle._runtime.responses == [(5, expected)]
    assert not handle._hook_tasks and AGENT_BUDGET._all_resumers() == []
    assert AGENT_BUDGET._held == {}  # the budget is lifted off: nothing is counted


@pytest.mark.asyncio
async def test_off_the_binding_stat_is_never_reached(monkeypatch):
    def _never(*_a):
        raise AssertionError("the binding stat ran with the fabric off")

    monkeypatch.setattr("kiro_crew.acp.session_handle_kas._held_kind", _never)
    handle = AcpSessionHandle("sid", asyncio.Queue(), _Runtime())
    handle._session_key = "w-1"
    handle.kas_projected_agent = MATE_WORKER_AGENT
    monkeypatch.setattr(
        AGENT_BUDGET.capacity.throttle(ANYONE), "start_width", _NoRoom()
    )  # a line that is full
    await finished(AGENT_BUDGET.acquire("w-1", priority=PRIORITY_BACKGROUND), "acquire")
    AGENT_BUDGET.note_in_tool("w-1", True)
    if "w-1" in AGENT_BUDGET._in_tool:  # parked at once; off, nothing is tracked at all
        AGENT_BUDGET._in_tool["w-1"] = float("-inf")
    AGENT_BUDGET.note_in_tool("w-1", False, restart=True)
    await handle._answer_kas_hooks_request(_list(kas_wire.ACP_TRIGGER_POST_TOOL_USE))
    assert len(handle._runtime.responses) == 1 and not handle._hook_tasks


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers", "quiet")
async def test_a_persons_sub_agent_is_plain_with_the_fabric_off():
    """Fabric off, the budget is off: a sub-agent a person's own turn asks for stores a
    queued row with no ``_person_child`` key and reads ``person_child`` False, as on main."""
    import json
    import sqlite3
    from unittest.mock import AsyncMock, patch

    from kiro_crew import claims_fabric
    from kiro_crew.messaging.link import canonical_key

    chat = "dashboard:chat"
    assert not runtime_fabric_on() and not AGENT_BUDGET.enabled
    mgr = await _manager(max_concurrent=1)
    task = asyncio.current_task()
    holder = {canonical_key(chat): task}
    mgr._sessions.turn_holder = lambda key: holder.get(canonical_key(key))
    claims_fabric._PERSON_CLAIMS.setdefault(task, set()).add(canonical_key(chat))
    try:
        with patch.object(SubagentManager, "_run", new=AsyncMock()):
            mgr.spawn("occupy", parent_session_key=chat)
            row = mgr.spawn("queued", parent_session_key=chat)
        conn = sqlite3.connect(_store_path())
        try:
            stored = conn.execute("SELECT params_json FROM tasks WHERE id=?", (row.id,)).fetchone()
        finally:
            conn.close()
        assert "_person_child" not in json.loads(stored[0])
        assert row.person_child is False
    finally:
        claims_fabric._PERSON_CLAIMS.pop(task, None)
        await mgr.cancel_all()
