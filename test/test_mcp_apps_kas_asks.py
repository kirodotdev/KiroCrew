"""An MCP elicitation raised during an MCP App view's call on the KAS path.

KAS names such an ask by the card's tool call id and relays it while no turn may
read the session. The reader loop hands it to the view's caller instead of the
queue (``kas_mcp_apps.take_app_ask``); the dashboard draws it as the chat's
elicitation card and answers it (``handlers.kas_app_calls``); the call's own bound
does not run while it is open (``kas_mcp_apps.AskHold``); and an ask its call
outlives is cancelled. The mid-session sign-in link of a view's call reaches the
chat between turns through the session's consent hook.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew import mcp_apps_render
from kiro_crew.acp import kas_mcp_apps, kas_mcp_lazy_sign_in
from kiro_crew.acp.types import METHOD_KAS_MCP_ELICITATION, JsonRpcMessage
from kiro_crew.dashboard.handlers import kas_app_calls
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.mcp_gateway import app_call
from kiro_crew.mcp_gateway.apps import write_spool
from kiro_crew.testing.wait import async_wait_until, await_until

#: A bound that has already run out the moment it starts.
_SPENT = 0.0
#: The fake-clock bound test: the view call's bound, the time each sign-in check
#: passes, and when the sign-in ends (after several bounds).
_BOUND = 0.35
_STEP = 0.1
_SIGN_IN_ENDS = 1.0

_FORM = {
    "mode": "form",
    "message": "Name the copy",
    "requestedSchema": {
        "type": "object",
        "properties": {"name": {"type": "string", "title": "Name"}},
        "required": ["name"],
    },
}


def _ask(tool_call_id: str = "tc-1", request_id: int = 7, **over: Any) -> JsonRpcMessage:
    params = {"sessionId": "sess-1", "toolCallId": tool_call_id, "elicitation": _FORM, **over}
    return JsonRpcMessage(id=request_id, method=METHOD_KAS_MCP_ELICITATION, params=params)


class _Runtime:
    """The runtime half a view's call touches: its routes, its answers and its calls."""

    def __init__(self) -> None:
        self._mcp_apps_declared = True
        self._dead = False
        self._mcp_app_ask_routes: dict[Any, Any] = {}
        self._session_mcp_reports: dict[str, Any] = {}
        self._session_queues: dict[str, Any] = {"sess-1": asyncio.Queue()}
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.responses: list[tuple[Any, dict[str, Any]]] = []
        self.call: asyncio.Future[Any] | None = None
        self.calls: list[asyncio.Future[Any]] = []

    async def _send_and_await(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self.sent.append((method, params))
        return {}

    async def send_request_for_answer(self, method: str, params: dict[str, Any]) -> Any:
        self.sent.append((method, params))
        self.call = asyncio.get_running_loop().create_future()
        self.calls.append(self.call)
        return self.call

    async def send_response(self, request_id: Any, result: dict[str, Any]) -> None:
        self.responses.append((request_id, result))


# ── routing off the queue ───────────────────────────────────────────────────


def test_only_an_elicitation_naming_an_open_view_call_is_taken() -> None:
    rt = _Runtime()
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None
    taken: list[Any] = []
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask()) is False
    route = channel.ask_route("tc-1", lambda: taken.append)
    # A second call of the same card shares the route.
    assert channel.ask_route("tc-1", lambda: print) is route
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask()) is True
    # Another card's ask, another session's, and a notification stay queued.
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask("tc-2")) is False
    assert kas_mcp_apps.take_app_ask(rt, "sess-2", _ask()) is False
    note = JsonRpcMessage(method=METHOD_KAS_MCP_ELICITATION, params=_ask().params)
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", note) is False
    channel.drop_ask_route("tc-1", print)  # not the route: kept
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask()) is True
    channel.drop_ask_route("tc-1", route)
    assert len(taken) == 2
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask()) is False
    assert rt._mcp_app_ask_routes == {}


@pytest.mark.asyncio
async def test_the_reader_loop_hands_a_view_calls_ask_over_and_queues_any_other() -> None:
    from acp_runtime_helpers import (
        _drain,
        _feed,
        _make_runtime,
        _register,
        _start_reader,
        _stop_reader,
    )

    rt, reader, _proc = _make_runtime()
    queues = _register(rt, "sess-1")
    rt._mcp_apps_declared = True
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None
    taken: list[Any] = []
    task = await _start_reader(rt)
    channel.ask_route("tc-1", lambda: taken.append)
    try:
        _feed(reader, {"jsonrpc": "2.0", **_wire(_ask())})
        _feed(reader, {"jsonrpc": "2.0", **_wire(_ask("tc-9", request_id=8))})
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert [msg.id for msg in taken] == [7]
    assert queues["sess-1"].get_nowait().id == 8
    assert queues["sess-1"].empty()


def _wire(msg: JsonRpcMessage) -> dict[str, Any]:
    return {"id": msg.id, "method": msg.method, "params": msg.params}


def test_a_deliverer_that_raises_leaves_the_ask_to_the_queue() -> None:
    rt = _Runtime()
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None

    def _boom(msg: Any) -> None:
        raise RuntimeError("no card")

    channel.ask_route("tc-1", lambda: _boom)
    assert kas_mcp_apps.take_app_ask(rt, "sess-1", _ask()) is False


def test_a_session_that_leaves_drops_its_routes() -> None:
    rt = _Runtime()
    rt._mcp_app_ask_routes = {("sess-1", "tc-1"): print, ("sess-2", "tc-1"): print}
    kas_mcp_apps.forget_app_asks(rt, "sess-1")
    assert list(rt._mcp_app_ask_routes) == [("sess-2", "tc-1")]


# ── the call's bound while a person is asked ────────────────────────────────


@pytest.mark.asyncio
async def test_the_bound_does_not_run_while_an_ask_is_open_and_restarts_after() -> None:
    loop = asyncio.get_running_loop()
    hold = kas_mcp_apps.AskHold()
    hold.begin()
    future: asyncio.Future[Any] = loop.create_future()
    waiting = asyncio.ensure_future(kas_mcp_apps._await_answer(future, _SPENT, hold))
    await asyncio.sleep(0)
    assert not waiting.done()
    future.set_result({"ok": True})
    assert await await_until(waiting) == {"ok": True}

    # Once the ask closes, the bound runs again, from its start.
    second: asyncio.Future[Any] = loop.create_future()
    waiting = asyncio.ensure_future(kas_mcp_apps._await_answer(second, _SPENT, hold))
    await asyncio.sleep(0)
    hold.end()
    with pytest.raises(asyncio.TimeoutError):
        await await_until(waiting)
    assert not second.cancelled()


@pytest.mark.asyncio
async def test_an_app_ask_answers_once_and_checks_the_form() -> None:
    from kiro_crew.acp.elicitation import ElicitationContentError

    rt = _Runtime()
    ask = await kas_mcp_apps.open_app_ask(rt, _ask())
    assert ask is not None and ask.event().tool_call_id == "tc-1"
    with pytest.raises(ElicitationContentError):
        await ask.answer_elicitation(7, "accept", {"name": 3})
    assert rt.responses == [] and not ask.answered
    assert await ask.answer_elicitation(7, "accept", {"name": "copy"}) is True
    assert await ask.answer_elicitation(7, "cancel") is False
    assert rt.responses == [(7, {"action": "accept", "content": {"name": "copy"}})]


@pytest.mark.asyncio
async def test_an_ask_no_card_can_draw_is_declined() -> None:
    rt = _Runtime()
    bad = _ask(elicitation={"mode": "form", "message": "x", "requestedSchema": {"type": "array"}})
    assert await kas_mcp_apps.open_app_ask(rt, bad) is None
    assert rt.responses == [(7, {"action": "decline"})]


# ── the dashboard card ──────────────────────────────────────────────────────


@pytest.fixture
def ask_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_MCP_APPS_SPOOL", str(tmp_path / "mcp-apps"))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(app_call, "_governance_denial", lambda *a, **k: None)
    records: list[dict[str, Any]] = []
    fake_sel = MagicMock()
    fake_sel.log_tool_invocation.side_effect = lambda **kw: records.append(kw)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: fake_sel)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: fake_sel)
    monkeypatch.setattr(kas_app_calls, "_audit", lambda *a: None)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    rt = _Runtime()
    client = SimpleNamespace(
        kas_projected_agent="kirocrew",
        kas_mcp_app_channel=lambda: kas_mcp_apps.app_channel(rt, "sess-1"),
    )
    state.sessions.get_provider = MagicMock(return_value=client)
    return SimpleNamespace(state=state, rt=rt, audits=records)


def _start_call(
    env: Any,
    tool: str = "save_copy",
    *,
    session_key: str = "dashboard:sess-cb",
    caller_session: str = "dashboard:sess-cb",
) -> "asyncio.Task[Any]":
    sid = write_spool(
        {
            "origin": "kas",
            "server": "drawio",
            "tool": "create_diagram",
            "session_key": session_key,
            "agent": "kirocrew",
            "html": "<p>d</p>",
            "kas_session_id": "sess-1",
            "app_tool_call_id": "tc-1",
        }
    )
    record = mcp_apps_render.load_spool(sid) or {}
    request = SimpleNamespace(app={"state": env.state})
    return asyncio.ensure_future(
        kas_app_calls.kas_app_call(
            request,  # type: ignore[arg-type]
            record,
            spool_id=sid,
            callback_secret=record["callback_secret"],
            tool=tool,
            arguments={},
            caller_session=caller_session,
            redact=lambda v: v,
        )
    )


def _card(slot: Any) -> dict[str, Any]:
    row = next(m for m in slot.messages if m.get("role") == "elicitation")
    meta: dict[str, Any] = json.loads(row["cls"])
    return meta


@pytest.mark.asyncio
async def test_a_view_calls_ask_is_drawn_in_its_chat_and_answered_by_the_person(ask_env) -> None:
    slot = ask_env.state.get_or_create_slot("sess-cb", origin=SlotOrigin.USER)
    call = _start_call(ask_env)
    await async_wait_until(lambda: ask_env.rt.call is not None)
    # The reader loop offers the engine's request: no turn is running.
    assert kas_mcp_apps.take_app_ask(ask_env.rt, "sess-1", _ask()) is True
    await async_wait_until(lambda: "7" in slot._approval_futures)
    meta = _card(slot)
    # The card names the app's server and the tool the view called, from the record.
    assert (meta["mcp_server"], meta["tool_name"], meta["tool_call_id"]) == (
        "drawio",
        "save_copy",
        "tc-1",
    )
    row = next(m for m in slot.messages if m.get("role") == "elicitation")
    meta["answer"] = {"name": "copy"}
    row["cls"] = json.dumps(meta)
    slot._approval_futures["7"].set_result("accept")
    await async_wait_until(lambda: bool(ask_env.rt.responses))
    assert ask_env.rt.responses == [(7, {"action": "accept", "content": {"name": "copy"}})]
    assert ask_env.rt.call is not None
    ask_env.rt.call.set_result({"content": [{"type": "text", "text": "saved"}]})
    resp = await await_until(call)
    assert json.loads(resp.text) == {"result": {"content": [{"type": "text", "text": "saved"}]}}
    assert [(a["outcome"], a["metadata"]["reason"]) for a in ask_env.audits] == [
        ("accept", "resolved")
    ]
    assert ask_env.rt._mcp_app_ask_routes == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,key",
    [
        ("task-review-tok", "taskrunner:task-7c2e:chat:tok"),
        ("workflow-r1", "dashboard:chat-closed-42"),
    ],
    ids=["task-review", "workflow-result"],
)
async def test_an_ask_opens_in_an_open_result_tab(ask_env, name, key) -> None:
    slot = ask_env.state.get_or_create_slot(name, linked_session_key=key)
    call = _start_call(ask_env, session_key=key, caller_session=key)
    await async_wait_until(lambda: ask_env.rt.call is not None)
    assert kas_mcp_apps.take_app_ask(ask_env.rt, "sess-1", _ask()) is True
    await async_wait_until(lambda: "7" in slot._approval_futures)
    assert _card(slot)["tool_call_id"] == "tc-1"
    assert ask_env.rt.call is not None
    ask_env.rt.call.set_result({"content": [], "isError": True})
    await await_until(call)
    assert ask_env.rt.responses == [(7, {"action": "cancel"})]


@pytest.mark.asyncio
async def test_an_ask_its_call_outlives_is_cancelled_and_its_card_closed(ask_env) -> None:
    slot = ask_env.state.get_or_create_slot("sess-cb", origin=SlotOrigin.USER)
    call = _start_call(ask_env)
    await async_wait_until(lambda: ask_env.rt.call is not None)
    assert kas_mcp_apps.take_app_ask(ask_env.rt, "sess-1", _ask()) is True
    await async_wait_until(lambda: "7" in slot._approval_futures)
    # The engine ends the call first (the server gave up waiting).
    assert ask_env.rt.call is not None
    ask_env.rt.call.set_result({"content": [], "isError": True})
    await await_until(call)
    assert ask_env.rt.responses == [(7, {"action": "cancel"})]
    assert _card(slot)["resolved"] == "cancel"
    assert "7" not in slot._approval_futures
    assert [(a["outcome"], a["metadata"]["reason"]) for a in ask_env.audits] == [
        ("cancel", kas_app_calls.ASK_CALL_ENDED)
    ]


@pytest.mark.asyncio
async def test_an_ask_with_no_open_chat_is_cancelled_and_audited(ask_env) -> None:
    call = _start_call(ask_env)
    await async_wait_until(lambda: ask_env.rt.call is not None)
    assert kas_mcp_apps.take_app_ask(ask_env.rt, "sess-1", _ask()) is True
    await async_wait_until(lambda: bool(ask_env.rt.responses))
    assert ask_env.rt.responses == [(7, {"action": "cancel"})]
    assert [(a["outcome"], a["metadata"]["reason"]) for a in ask_env.audits] == [
        ("cancel", "no_open_chat")
    ]
    assert ask_env.rt.call is not None
    ask_env.rt.call.set_result({"content": []})
    await await_until(call)


@pytest.mark.asyncio
async def test_two_calls_of_one_card_share_its_ask_until_the_last_one_ends(ask_env) -> None:
    slot = ask_env.state.get_or_create_slot("sess-cb", origin=SlotOrigin.USER)
    first = _start_call(ask_env, "save_copy")
    await async_wait_until(lambda: len(ask_env.rt.calls) == 1)
    second = _start_call(ask_env, "poll")
    await async_wait_until(lambda: len(ask_env.rt.calls) == 2)
    assert kas_mcp_apps.take_app_ask(ask_env.rt, "sess-1", _ask()) is True
    await async_wait_until(lambda: "7" in slot._approval_futures)
    # The ask does not say which call raised it, so the card names no tool.
    meta = _card(slot)
    assert meta["mcp_server"] == "drawio" and "tool_name" not in meta
    # One call ending leaves the ask open for the other.
    ask_env.rt.calls[1].set_result({"content": []})
    await await_until(second)
    assert ask_env.rt.responses == [] and "7" in slot._approval_futures
    slot._approval_futures["7"].set_result("decline")
    await async_wait_until(lambda: bool(ask_env.rt.responses))
    assert ask_env.rt.responses == [(7, {"action": "decline"})]
    ask_env.rt.calls[0].set_result({"content": []})
    await await_until(first)
    assert ask_env.rt._mcp_app_ask_routes == {}


@pytest.mark.asyncio
async def test_an_ask_whose_card_closes_before_it_runs_is_cancelled_and_audited(ask_env) -> None:
    channel = kas_mcp_apps.app_channel(ask_env.rt, "sess-1")
    asks = kas_app_calls._CardAsks(ask_env.state, "sess-cb", "dashboard:sess-cb", channel, "drawio")
    asks(_ask())
    # Opened on the reader loop, before the ask's task runs.
    assert asks.hold.is_open
    await asks.close()
    assert ask_env.rt.responses == [(7, {"action": "cancel"})]
    assert not asks.hold.is_open
    assert [(a["outcome"], a["metadata"]["reason"]) for a in ask_env.audits] == [
        ("cancel", kas_app_calls.ASK_CALL_ENDED)
    ]


@pytest.mark.asyncio
async def test_an_ask_is_not_cut_by_the_deadline_of_the_turn_that_spawned_the_runtime(
    ask_env,
) -> None:
    import contextvars

    from kiro_crew.dashboard.turn_dispatch import _TURN_DEADLINE
    from kiro_crew.turn_limit import TURN_LIMIT_SECS

    slot = ask_env.state.get_or_create_slot("sess-cb", origin=SlotOrigin.USER)
    channel = kas_mcp_apps.app_channel(ask_env.rt, "sess-1")
    asks = kas_app_calls._CardAsks(ask_env.state, "sess-cb", "dashboard:sess-cb", channel, "drawio")

    def _reader_pass() -> None:
        # The reader loop's context still carries its founding turn's spent deadline.
        _TURN_DEADLINE.set(asyncio.get_running_loop().time() - 1.0)
        TURN_LIMIT_SECS.set(1.0)
        asks(_ask())

    contextvars.copy_context().run(_reader_pass)
    # Drawn and waiting on the person, not cancelled for want of a turn budget.
    await async_wait_until(lambda: "7" in slot._approval_futures)
    assert ask_env.rt.responses == []
    await asks.close()
    assert ask_env.rt.responses == [(7, {"action": "cancel"})]


# ── sign-in during a view's call ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_mid_session_link_reaches_the_chat_between_turns_through_the_consent_hook(
    monkeypatch,
) -> None:
    queue: asyncio.Queue[Any] = asyncio.Queue()
    drawn: list[Any] = []
    runtime = SimpleNamespace(
        _session_queues={"sess-1": queue},
        _mcp_consent_hooks={"sess-1": lambda frame: drawn.append(frame) or True},
        _mcp_sign_in=None,
        _fold_mcp_frame=lambda *a: None,
    )
    monkeypatch.setattr(kas_mcp_lazy_sign_in, "lone_holder", lambda self, name: ("sess-1", ""))
    params = {"serverName": "drawio", "oauthFlowId": "f-1", "url": "https://idp.example/a"}
    assert (
        await kas_mcp_lazy_sign_in.deliver_mid_session_consent(
            runtime, params, params["url"]  # type: ignore[arg-type]
        )
        == ""
    )
    assert [frame.params["oauthUrl"] for frame in drawn] == ["https://idp.example/a"]
    # Marked to pass the handle's per-server dedupe: an earlier sign-in's end may
    # still be unread on the queue when no turn ran since.
    assert drawn[0].params[kas_mcp_lazy_sign_in.REPLACES_LINK] is True
    assert queue.empty()

    # A turn reads the queue (the hook declines): the link is queued as before.
    runtime._mcp_consent_hooks["sess-1"] = lambda frame: False
    params = {**params, "oauthFlowId": "f-2", "url": "https://idp.example/b"}
    await kas_mcp_lazy_sign_in.deliver_mid_session_consent(
        runtime, params, params["url"]  # type: ignore[arg-type]
    )
    assert queue.get_nowait().params["oauthUrl"] == "https://idp.example/b"


@pytest.mark.asyncio
async def test_a_sign_in_holds_the_bound_and_the_retry_gets_a_full_one_after_it(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        kas_mcp_apps,
        "SIGN_IN_POLL_SECS",
        _SPENT,  # flake-ok: the test runs on a fake clock, so no real time is waited
    )
    # A fake clock that each sign-in check moves on by one step: the sign-in is
    # open until _SIGN_IN_ENDS, and checks are what pass the time.
    now = [0.0]
    last_open = [0.0]

    def _signing_in() -> bool:
        now[0] += _STEP
        if now[0] < _SIGN_IN_ENDS:
            last_open[0] = now[0]
            return True
        return False

    hold = kas_mcp_apps.AskHold(_signing_in)
    future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    waiting = asyncio.ensure_future(
        kas_mcp_apps._await_answer(future, _BOUND, hold, clock=lambda: now[0])
    )
    with pytest.raises(asyncio.TimeoutError):
        await await_until(waiting)
    # The sign-in outlasted several bounds, and the bound then ran in full from
    # the last check that saw it open.
    assert last_open[0] >= _SIGN_IN_ENDS - _STEP
    assert now[0] >= last_open[0] + _BOUND

    # Past the cap, a sign-in still open does not hold the call.
    monkeypatch.setattr(
        kas_mcp_apps,
        "SIGN_IN_WAIT_CAP_SECS",
        _SPENT,  # flake-ok: a spent cap waits no time, so nothing races a clock
    )
    always = kas_mcp_apps.AskHold(lambda: True)
    with pytest.raises(asyncio.TimeoutError):
        await await_until(asyncio.ensure_future(kas_mcp_apps._await_answer(future, _SPENT, always)))
