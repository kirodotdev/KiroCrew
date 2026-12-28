"""``work_dispatch`` with ``memory_mode: temporary``: a worker born with its task.

The tool runs against the real routes over real slots and a real work ledger; only the
model turn is a stand-in. Reads the worker's state at its first turn and after it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from mcp_dashboard_folders_helpers import _call
from session_control_helpers import (  # noqa: F401 -- autouse fixtures apply by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _key,
)

from kiro_crew import autonudge, mcp_session_once
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import mate_thread_wakes, owed_tabs
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import session_control as sc_routes
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.execution_context import read_session_execution
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import Caller, ToolContext

_TEMPORARY = "/api/session-control/create/temporary"
_HANDLERS = {
    _TEMPORARY: sc_routes.api_session_control_create,
    "/api/session-control/close": sc_routes.api_session_control_close,
    "/api/work-ledger/record": routes.api_work_ledger_record,
}
_ARGS = {
    "title": "Review the design",
    "acceptance": {"kind": "human_approval"},
    "agent": "kirocrew-worker",
    "agent_kind": "template",
    "seed": "Judge the design on its own.",
    "memory_mode": "temporary",
}


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _agent_resolves(_floor_monkeypatch, "default")
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    _floor_monkeypatch.setattr(mcp_session_once, "LOST_REPLY_PAUSE_SECS", 0.0)
    _floor_monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    _floor_monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    _floor_monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)


@pytest.fixture
def turns(monkeypatch) -> list[tuple[str, str, Any]]:
    """Each turn started, as (slot key, prompt, the binding it found)."""
    seen: list[tuple[str, str, Any]] = []

    async def _run(_state, slot, prompt, **_kw):
        seen.append((slot.key, prompt, wl.read_binding(slot.key)))
        slot.append("user", prompt)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _run)
    return seen


async def _post(handler, state, sk: str, body: Any = None, path: str = "/x") -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = req["peer_verified"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    resp = await handler(req)
    return resp.status, json.loads(resp.text)


class _Gateway:
    """The tool's dashboard client, answered by the real handlers on the test's loop."""

    def __init__(self, state) -> None:
        self.state, self.loop = state, asyncio.get_running_loop()

    def get(self, path, **_kw):
        return [{"key": "chat-1", "title": "Conductor"}]

    def post(self, path, body=None, *, session_key=None, timeout=None):
        call = _post(_HANDLERS[path], self.state, session_key, body, path)
        _status, reply = asyncio.run_coroutine_threadsafe(call, self.loop).result(30)
        if reply.get("error"):
            raise DashboardError(reply)
        return reply


async def _dispatch(tmp_path) -> tuple[Any, Any, str]:
    """(state, conductor, reply) of one temporary dispatch from a conductor with a ledger."""
    state = _make_state(tmp_path)
    conductor = state.get_or_create_slot("chat-1")
    goal = {"action": "goal", "goal": "g", "round": 1}
    status, body = await _post(routes.api_work_ledger_record, state, _key(conductor), goal)
    assert status == 200, body
    ctx = ToolContext(_Gateway(state), Caller.strict(_key(conductor)))
    out = await asyncio.to_thread(TABLE.call, "work_dispatch", dict(_ARGS), ctx)
    for slot in list(state._slots.values()):
        if slot.task is not None:
            await asyncio.wait_for(slot.task, 30)
    return state, conductor, out


def _worker(state) -> Any:
    (worker,) = [s for s in state._slots.values() if s.key != "chat-1"]
    return worker


async def _code(call) -> str:
    with pytest.raises(sc.SessionControlError) as refused:
        await call
    return refused.value.code


@pytest.mark.asyncio
async def test_the_worker_is_bound_and_without_memory_before_its_first_turn(tmp_path, turns):
    state, conductor, out = await _dispatch(tmp_path)
    worker = _worker(state)

    ((key, prompt, binding),) = turns
    assert key == worker.key and prompt.rstrip().endswith(_ARGS["seed"])
    assert binding is not None and binding[0] == conductor.key
    assert f"item_id={binding[1]} worker_session_key={worker.key}" in out
    assert "reads and saves no memory" in out
    # The mode every memory read and write gate asks, on the slot and in its durable record.
    assert worker.memory_mode == "temporary" and worker.blocks_reads and worker.is_restricted
    execution = read_session_execution(_key(worker))
    assert execution is not None and execution.memory_mode == "temporary"
    assert conductor.memory_mode == "persistent"


@pytest.mark.asyncio
async def test_after_its_task_only_its_creator_can_reach_it_and_only_to_close_it(tmp_path, turns):
    state, conductor, _out = await _dispatch(tmp_path)
    worker = _worker(state)
    stranger = state.get_or_create_slot("chat-9")
    turns.clear()

    def send(caller):
        return sc.send_to_target(
            state, caller_session_key=_key(caller), target=worker.key, message="more"
        )

    def close(caller):
        return sc.close_target(state, caller_session_key=_key(caller), target=worker.key)

    assert await _code(send(conductor)) == "ephemeral_target"
    stop = sc.stop_target(state, caller_session_key=_key(conductor), target=worker.key)
    assert await _code(stop) == "ephemeral_target"
    assert await _code(close(stranger)) == "ephemeral_target"
    assert await _code(close(worker)) == "ephemeral_target"
    assert turns == []
    assert (await close(conductor))["ok"] is True
    assert state.get_slot(worker.key) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"bind_item": None}, "message and bind_item are required"),
        ({"bind_item": ""}, "message and bind_item are required"),
        ({"message": None}, "message and bind_item are required"),
        ({"crew": "remote"}, "not with crew"),
        ({"work_item": "it_0000abcd"}, "not with crew"),
    ],
    ids=["no-item", "empty-item", "no-task", "crew", "placed"],
)
async def test_the_route_opens_nothing_it_cannot_bind_and_start_here(
    tmp_path, turns, monkeypatch, change, error
):
    remote = AsyncMock(return_value=web.json_response({}))
    monkeypatch.setattr(sc_routes.crew_routes, "handle_crew_call", remote)
    state = _make_state(tmp_path)
    conductor = state.get_or_create_slot("chat-1")
    body = {"message": "Judge it.", "bind_item": "it_0000abcd", **change}
    body = {k: v for k, v in body.items() if v is not None}
    handler = _HANDLERS[_TEMPORARY]
    status, reply = await _post(handler, state, _key(conductor), body, _TEMPORARY)
    assert status == 400 and error in reply["error"]
    assert list(state._slots) == [conductor.key] and turns == []
    remote.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_tab_reopened_under_its_key_during_the_bind_never_gets_the_task(
    tmp_path, turns, monkeypatch
):
    real = routes._work_ledger_record

    async def _swap(request, bind=None):
        reply = await real(request, bind)
        if bind is not None:
            state = request.app["state"]
            old = state._slots.pop(bind["worker_session_key"])
            state.get_or_create_slot(old.key, memory_mode="temporary")
        return reply

    monkeypatch.setattr(routes, "_work_ledger_record", _swap)

    _state, _conductor, out = await _dispatch(tmp_path)

    assert "step=seed outcome=refused code=ephemeral_target" in out, out
    assert turns == []


@pytest.mark.asyncio
async def test_it_reads_its_brief_and_reports_and_uses_no_other_ledger_route(tmp_path, turns):
    state, conductor, _out = await _dispatch(tmp_path)
    worker = _worker(state)
    report = {"status": "progress", "summary": "half way"}

    for sk in (f"dashboard:{worker.key}", f"dashboard_{worker.key}"):
        status, brief = await _post(routes.api_work_brief, state, sk)
        assert (status, brief["brief"]["title"]) == (200, _ARGS["title"])
        status, body = await _post(routes.api_work_report, state, sk, report)
        assert status == 200, body
    for handler in (routes.api_work_ledger_get, routes.api_work_ledger_record):
        status, body = await _post(handler, state, _key(worker), {"action": "goal", "goal": "x"})
        assert (status, body["code"]) == (403, "restricted_session")

    # Unbound temporary, then incognito: neither has a brief.
    for mode, code in (("temporary", "not_bound"), ("incognito", "restricted_session")):
        other = state.get_or_create_slot(f"chat-{mode}", memory_mode=mode)
        status, body = await _post(routes.api_work_brief, state, _key(other))
        assert (status, body["code"]) == (403, code)


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["bind", "bind_raises", "seed", "seed_raises"])
async def test_a_failure_leaves_no_worker_and_no_open_item(tmp_path, turns, monkeypatch, step):
    if step == "bind":
        refuse = AsyncMock(return_value=web.json_response({"error": "no", "code": "x"}, status=409))
        monkeypatch.setattr(routes, "_refuse_granted_bind_too_deep", refuse)
    elif step == "bind_raises":
        monkeypatch.setattr(
            routes, "_refuse_granted_bind_too_deep", AsyncMock(side_effect=OSError("disk"))
        )
    else:
        why = OSError("disk") if step == "seed_raises" else sc.SessionControlError("no", code="x")
        monkeypatch.setattr(sc, "send_to_target", AsyncMock(side_effect=why))

    state, conductor, out = await _dispatch(tmp_path)

    assert out.startswith("Error: work_dispatch stopped at step=seed outcome=refused"), out
    assert out.count(": done") == 2, out
    assert list(state._slots) == [conductor.key]
    assert turns == []
    item_id = out.split("item_id=")[1].split()[0]
    assert wl.read_work_item(conductor.key, item_id).state == "abandoned"


@pytest.mark.parametrize("restoring", [False, True])
def test_its_reply_is_not_forwarded_to_its_creator(monkeypatch, restoring):
    """Neither to an open Bot thread nor to one a restart still owes."""
    creator = None if restoring else SimpleNamespace(key="member-atlas", agent="atlas")
    recorded: list[str] = []
    monkeypatch.setattr(mate_thread_wakes, "reporting_creator", lambda *_a: creator)
    monkeypatch.setattr(owed_tabs, "owes", lambda *_a: restoring)
    monkeypatch.setattr(owed_tabs, "ask", lambda *_a: None)
    monkeypatch.setattr(owed_tabs, "when_built", lambda *_a: None)
    monkeypatch.setattr(
        mate_thread_wakes,
        "_record_report",
        lambda _s, _c, worker, *_a, **_k: recorded.append(worker),
    )
    for mode in ("persistent", "temporary"):
        slot = SimpleNamespace(
            key=mode,
            memory_mode=mode,
            display_title="t",
            _created_by="member-atlas",
            _lineage_minted=True,
            mcp_report_payload=lambda: None,
        )
        mate_thread_wakes._report_to_creator(None, slot, "the verdict")
    assert recorded == ["persistent"]


_ITEM = {"action": "create", "item": {"item_id": "it_0000abcd"}}


@pytest.mark.parametrize(
    ("reply", "outcome", "says", "item_closed"),
    [
        ({"error": "404: Not Found"}, "refused", "Restart Kiro Crew", True),
        ({"error": "timed out", "transport_error": True}, "outcome_unknown", "left open", False),
    ],
    ids=["older-gateway", "lost-reply"],
)
def test_no_answer_from_the_route_never_opens_a_worker_with_memory(
    reply, outcome, says, item_closed
):
    out, dash = _call(
        "work_dispatch",
        dict(_ARGS),
        {
            "GET /api/chat/slots": [{"key": "chat-1-100", "title": "Conductor"}],
            "POST /api/work-ledger/record": _ITEM,
            f"POST {_TEMPORARY}": reply,
        },
    )
    assert f"outcome={outcome}" in out and says in out
    assert not dash.sent("POST /api/session-control/create")
    assert bool(_item_closes(dash)) is item_closed


def _item_closes(dash) -> list[Any]:
    return [r for r in dash.sent("POST /api/work-ledger/record") if r.body["action"] == "close"]


def test_a_resend_that_ran_twice_never_closes_the_first_workers_item():
    replies = iter(
        [
            {"error": "timed out", "transport_error": True},
            {"target": "chat-2", "delivery_error": {"error": "bound", "code": "already_bound"}},
        ]
    )
    out, dash = _call(
        "work_dispatch",
        dict(_ARGS),
        {
            "GET /api/chat/slots": [{"key": "chat-1-100", "title": "Conductor"}],
            "POST /api/work-ledger/record": _ITEM,
            f"POST {_TEMPORARY}": lambda _req: next(replies),
            "POST /api/session-control/close": {"ok": True},
        },
    )
    assert "outcome=outcome_unknown code=already_bound" in out and "left open" in out, out
    assert "not sent" not in out
    assert [r.body["target"] for r in dash.sent("POST /api/session-control/close")] == ["chat-2"]
    assert _item_closes(dash) == []


def test_a_lost_folder_lookup_closes_the_item_because_no_worker_was_asked_for():
    lost = {"error": "timed out", "transport_error": True}
    out, dash = _call(
        "work_dispatch",
        dict(_ARGS, folder="Reviews/New"),
        {
            "GET /api/chat/slots": [{"key": "chat-1-100", "title": "Conductor"}],
            "GET /api/chat/folders": [],
            "POST /api/work-ledger/record": _ITEM,
            f"POST {_TEMPORARY}": lost,
            "POST /api/session-control/create": lost,
            "POST /api/chat/folders": lost,
        },
    )
    assert "step=session_create outcome=outcome_unknown" in out and "left open" not in out, out
    assert [r for r in dash.sent(f"POST {_TEMPORARY}") if not r.body.get("dry_run")] == []
    assert len(_item_closes(dash)) == 1


@pytest.mark.parametrize("mode", ["incognito", "persistent", "", None])
def test_any_other_mode_is_refused_before_anything_is_created(mode):
    out, dash = _call("work_dispatch", dict(_ARGS, memory_mode=mode), {})
    assert "memory_mode" in out and "temporary" in out
    assert not dash.requests
