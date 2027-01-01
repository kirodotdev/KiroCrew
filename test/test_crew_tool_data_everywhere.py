"""What the engine said of a tool call, by every way out of the gateway.

Every field the machine owner's Crew API adds holds a credential here, and the turn runs
for real with the owner's redaction setting on and off. No reader of these fields is given
one, and every other reader of the chat is given none of the fields. The call's id is the
same wherever it is shown, two calls whose ids are shown as one share nothing, and an
answer reaches the engine under the id the engine itself gave.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_tool_details import (
    ASK,
    CALL,
    INPUT,
    PLACE,
    _calls,
    _checked,
    _end,
    _ended,
    _kept,
    _response,
    _text,
    _Turn,
)

from kiro_crew import redaction_seams
from kiro_crew.acp._dispatch import parse_session_update
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent, JsonRpcMessage
from kiro_crew.dashboard import chat_tool_data, crew_api_approvals
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_tool_data
from kiro_crew.dashboard.crew_tool_data import FIELDS, META_KEY
from kiro_crew.history import ConversationLog
from kiro_crew.testing.synthetic_credentials import github_classic

SWITCH = pytest.mark.parametrize("off", [False, True], ids=["redaction-on", "redaction-off"])
SECRET = {
    name: github_classic(seed=200 + n)
    for n, name in enumerate(
        ("kind", "input", "diffs", "locations", "stop", "options", "call", "output")
    )
}


def _switch(monkeypatch: Any, off: bool) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", off)


class _Watched(_Turn):
    """A turn that also reads the owner's approvals while its card waits."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.approvals: list[dict[str, Any]] = []

    def _answer(self) -> None:
        for _ in range(2):  # Given first from the live request, then from the kept record.
            _, records = crew_api_approvals._records(self.state)
            self.approvals += [
                crew_api_approvals._approval(record, self.state, None)
                for record in records.values()
            ]
        super()._answer()

    def items(self, owner: bool, rows: Any = None) -> list[dict[str, Any]]:
        rows = self.slot.messages if rows is None else rows
        return items_mod._items(rows, b"k", "dashboard:details", owner)

    def asks(self) -> list[dict[str, Any]]:
        return [i for i in _ended(self.live) if i["type"] == "mcp_approval_request"]


@pytest.fixture
def turn(tmp_path, monkeypatch) -> _Watched:
    return _Watched(tmp_path, monkeypatch)


def _call(call: str = CALL, **fields: Any) -> dict[str, Any]:
    base = {"sessionUpdate": "tool_call", "title": "Edit a.py", "kind": "edit"}
    return {**base, "toolCallId": call, "status": "pending", "rawInput": INPUT, **fields}


def _update(call: str = CALL, **fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call_update", "toolCallId": call, **fields}


def _leaky(call: str) -> list[Any]:
    """A turn whose every new field holds a credential of its own."""
    edit = {
        "type": "diff",
        "path": f"/{SECRET['diffs']}",
        "oldText": SECRET["diffs"],
        "newText": f"x {SECRET['diffs']}",
    }
    return [
        _call(
            call,
            kind=f"k {SECRET['kind']}",
            rawInput={"a": [{SECRET["input"]: SECRET["input"]}]},
            locations=[{"path": f"/{SECRET['locations']}", "line": 3}],
        ),
        ASK,
        _update(call, status="completed", content=[edit, _text(f"out {SECRET['output']}")]),
        _end("end_turn", f"why {SECRET['stop']}"),
    ]


def _clean(value: Any) -> None:
    text = json.dumps(value, default=str)
    assert [name for name, secret in SECRET.items() if secret in text] == []


@pytest.mark.asyncio
@SWITCH
async def test_no_reader_of_the_new_fields_is_given_a_credential(
    off: bool, turn: _Watched, tmp_path, monkeypatch, caplog
) -> None:
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.handlers import api_session_archive_read, api_session_detail
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    _switch(monkeypatch, off)
    caplog.set_level(logging.DEBUG)
    turn.asked_call = f"call-{SECRET['call']}"
    option = SECRET["options"]
    turn.options = [{"optionId": option, "kind": "allow_once", "name": option}]
    await turn.run(_leaky(turn.asked_call))

    # The live stream and its replay: every new field is there, and clean.
    (live,) = [i for i in _ended(turn.live) if i["type"] == "mcp_call"]
    (asked,) = turn.asks()
    shown_id = live["crew"]["tool_call_id"]
    assert turn.replay() == turn.live
    for event in turn.live:
        _checked("ResponseStreamEvent", event)
        item = event.get("item") or {}
        _clean([item.get("crew"), event.get("response", {}).get("crew")])
    assert "REDACTED" in _response(turn.live)["crew"]["stop_reason"]
    for name in ("kind", "input", "diffs", "locations", "tool_call_id"):
        assert "REDACTED" in json.dumps(live["crew"][name]), name
    assert "REDACTED" in asked["crew"]["options"][0]["label"]

    # The owner's approval, from the live request and from the kept record.
    assert len(turn.approvals) == 2
    for approval in turn.approvals:
        _clean(approval["crew"])
        assert approval["crew"]["options"] == asked["crew"]["options"]

    # The chat's items, for the owner's own dashboard and for any other caller, before
    # and after the rows are read back from disk; and the rows themselves.
    assert _save_slot_to_history(turn.state, turn.slot, force=True)
    key, log = slot_history_key(turn.slot), ConversationLog(base_dir=tmp_path)
    saved, _ = log.derive_messages_chained_full_with_keys(key)
    ids = {asked["crew"]["tool_call_id"], *(a["crew"]["tool_call_id"] for a in turn.approvals)}
    for rows in (turn.slot.messages, saved):
        assert any(META_KEY in (row.get("meta") or {}) for row in rows)
        _clean([(row.get("meta") or {}).get(META_KEY) for row in rows])
        for owner in (True, False):
            (item,) = [
                i
                for i in turn.items(owner, rows)
                if i["type"] == "mcp_call" and i["crew"]["kind"] is not None
            ]
            _clean({name: item["crew"][name] for name in (*FIELDS, "tool_call_id")})
            assert _said_of(item) == _kept(live["crew"])
            ids.add(item["crew"]["tool_call_id"])
    # One call, one id, wherever it is shown.
    assert ids == {shown_id}

    # Every other reader of the chat gets none of the fields.
    await asyncio.to_thread(log.update_metadata, key, {"app": ""})
    turn.state.conversation_log = log
    (file,) = [p for p in tmp_path.rglob("*.jsonl") if META_KEY in p.read_text("utf-8")]
    archive = tmp_path / "kept"
    archive.mkdir()
    (archive / "a__1.jsonl").write_text(file.read_text("utf-8"), "utf-8")
    monkeypatch.setattr(history_reads, "_archive_dir", lambda *_: archive)

    @web.middleware
    async def _who(request: web.Request, handler: Any) -> Any:
        request["app"], request["user"], request["is_dashboard_user"] = "", "local-app", True
        return await handler(request)

    server = web.Application(middlewares=[_who])
    server["state"] = turn.state
    server.router.add_get("/api/sessions/{key}", api_session_detail)
    server.router.add_get("/api/session/archive/{name}", api_session_archive_read)
    given = []
    async with TestClient(TestServer(server)) as client:
        for path in (f"/api/sessions/{key}", "/api/session/archive/a__1.jsonl"):
            reply = await client.get(path)
            assert reply.status == 200
            given.append(await reply.text())
    turn.state._slots["desk-details"] = turn.slot
    monkeypatch.setattr(ChatSlotSDK, "owns", lambda self, slot: True)
    given.append(str(await ChatSlotSDK("desk").transcript(turn.state, "desk-details")))
    given.append(str([c.args for c in turn.state.broadcast_ws.call_args_list]))
    for text in given:
        assert "Edit a.py" in text
        assert META_KEY not in text and "output_bytes" not in text
        # What only the new fields hold.
        assert not any(SECRET[name] in text for name in ("locations", "stop", "options"))

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert not any(SECRET[name] in logged for name in ("kind", "locations", "stop", "options"))


@pytest.mark.asyncio
async def test_a_failure_logs_no_text_of_a_field(turn: _Watched, monkeypatch, caplog) -> None:
    def _fail(*_: Any) -> Any:
        raise ValueError(SECRET["input"])

    monkeypatch.setattr(crew_tool_data, "shown_facts", _fail)
    monkeypatch.setattr(crew_tool_data, "shown_options", _fail)
    await turn.run([_call(), ASK, _update(status="completed"), _end()])
    assert "Tool call data not kept: ValueError" in caplog.text
    assert "Approval details not kept: ValueError" in caplog.text
    assert SECRET["input"] not in caplog.text
    assert _calls(_ended(turn.live))[0]["crew"]["input"] is None


# ── ids that are shown as one ────────────────────────────────────────────────

ONE, TWO = (f"call-{github_classic(seed=n)}" for n in (301, 302))
NOTHING = {name: None for name in FIELDS}


def _said_of(item: dict[str, Any]) -> dict[str, Any]:
    return {name: item["crew"][name] for name in FIELDS}


@pytest.mark.asyncio
@SWITCH
async def test_two_calls_shown_under_one_id_share_nothing(
    off: bool, turn: _Watched, monkeypatch
) -> None:
    _switch(monkeypatch, off)
    turn.asked_call = TWO
    frames = [
        _call(ONE, rawInput={"of": "one"}, locations=[{"path": "one.py"}]),
        _update(ONE, status="in_progress"),
        _call(TWO, rawInput={"of": "two"}),
        ASK,
        _update(TWO, status="completed", locations=[{"path": "two.py"}], content=[_text("2")]),
        _update(ONE, status="failed", content=[_text("1")]),
        _end(),
    ]
    await turn.run(frames)
    ended = [i for i in _ended(turn.live) if i["type"] == "mcp_call"]
    assert ended and all(_said_of(item) == NOTHING for item in ended)
    for owner in (True, False):
        calls = [i for i in turn.items(owner) if i["type"] == "mcp_call"]
        assert calls and all(_said_of(item) == NOTHING for item in calls)
    assert all(_said_of(i) == NOTHING for i in turn.after_restart() if i["type"] == "mcp_call")
    # The approval was raised once both ids were known: it cannot say which one it is for.
    assert [ask["crew"]["tool_call_id"] for ask in turn.asks()] == [None]
    assert {a["crew"]["tool_call_id"] for a in turn.approvals} == {None}
    # The dashboard keeps its own rows and ids.
    rows = {m["meta"]["tool_call_id"] for m in turn.slot.messages if m.get("role") == "tool"}
    assert rows == {ONE, TWO} if off else len(rows) == 1


@pytest.mark.asyncio
@SWITCH
async def test_an_approval_raised_before_the_second_id_keeps_its_own(
    off: bool, turn: _Watched, monkeypatch
) -> None:
    _switch(monkeypatch, off)
    turn.asked_call = ONE
    done = [_update(c, status="completed", content=[_text("ok")]) for c in (ONE, TWO)]
    await turn.run([_call(ONE), ASK, done[0], _call(TWO), done[1], _end()])
    (ask,) = turn.asks()
    assert ask["crew"]["tool_call_id"] == crew_tool_data.shown_id(ONE)
    # What the stream said of the first call when it ended stays said, for every reader.
    first = [i for i in _ended(turn.live) if i["type"] == "mcp_call"][0]
    assert first["crew"]["input"] == INPUT and turn.replay() == turn.live
    assert all(_said_of(i) == NOTHING for i in turn.items(True) if i["type"] == "mcp_call")


@pytest.mark.asyncio
@SWITCH
@pytest.mark.parametrize("why", ["many", "long"])
async def test_an_approval_names_no_call_the_turn_does_not_track(
    why: str, off: bool, turn: _Watched, monkeypatch
) -> None:
    _switch(monkeypatch, off)
    if why == "many":
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._MAX_TCID_SOURCES", 2)
    turn.asked_call = "third" if why == "many" else "i" * 1025
    await turn.run([_call("first"), _call("second"), _call(turn.asked_call), ASK, _end()])
    assert [ask["crew"]["tool_call_id"] for ask in turn.asks()] == [None]
    assert {a["crew"]["tool_call_id"] for a in turn.approvals} == {None}
    named = [row["crew"]["tool_call_id_truncated"] for row in [*turn.asks(), *turn.approvals]]
    assert named == [True] * len(named)
    said = [_said_of(i) for i in turn.items(True) if i["type"] == "mcp_call"]
    assert said[-1] == NOTHING and [row["kind"] for row in said[:2]] == ["edit", "edit"]


# ── an answer goes to the engine's own id ────────────────────────────────────


def _client() -> tuple[Any, Any]:
    client = AcpClient()
    client._send_response = AsyncMock()
    return client, client._send_response


def _handle() -> tuple[Any, Any]:
    runtime = MagicMock()
    runtime.acp_backend = "kiro"
    runtime.is_alive.return_value = True
    runtime._remote_workspace = None
    runtime.send_response = AsyncMock()
    handle = AcpSessionHandle(session_id="s", queue=asyncio.Queue(), runtime=runtime)
    return handle, runtime.send_response


@pytest.mark.asyncio
@SWITCH
@pytest.mark.parametrize("transport", [_client, _handle], ids=["client", "handle"])
@pytest.mark.parametrize("answer", ["approved", "rejected"])
async def test_an_answer_reaches_the_engine_under_its_own_option_id(
    answer: str, transport: Any, off: bool, turn: _Watched, monkeypatch
) -> None:
    _switch(monkeypatch, off)
    # Two ids the owner is shown as one.
    yes, no = github_classic(seed=401), github_classic(seed=402)
    turn.options = [
        {"optionId": yes, "kind": "allow_once", "name": "Yes"},
        {"optionId": no, "kind": "reject_once", "name": "No"},
    ]
    turn.transport, sent = transport()
    turn.answer = answer
    await turn.run([_call(), ASK, _update(status="completed"), _end()])
    (ask,) = turn.asks()
    shown = [option["id"] for option in ask["crew"]["options"]]
    assert shown[0] == shown[1] and "REDACTED" in shown[0]
    ((request, response),) = [call.args for call in sent.await_args_list]
    want = yes if answer == "approved" else no
    assert request == "req-1"
    assert response["outcome"] == {"outcome": "selected", "optionId": want}


@pytest.mark.asyncio
async def test_options_past_the_bound_still_show_how_to_answer(turn: _Watched) -> None:
    pair = [
        {"optionId": "no", "kind": "reject_once", "name": "No"},
        {"optionId": "yes", "kind": "allow_once", "name": "Yes"},
    ]
    turn.options = [{"optionId": "more", "kind": "odd", "name": "x" * 20_000}, *pair]
    await turn.run([_call(), ASK, _update(status="completed"), _end()])
    want = {
        "tool_call_id": CALL,
        "tool_call_id_truncated": False,
        "options": [
            {"id": "more", "kind": "odd", "label": None},
            {"id": "no", "kind": "reject_once", "label": "No"},
            {"id": "yes", "kind": "allow_once", "label": "Yes"},
        ],
        "options_truncated": True,
    }
    assert [ask["crew"] for ask in turn.asks()] == [want]
    held = {**want, "chat": None, "marks": None}
    assert [{**a["crew"], "chat": None} for a in turn.approvals] == [held] * 2


@pytest.mark.parametrize("watched", [True, False])
def test_a_records_options_are_charged_and_past_its_budget_their_kinds_stay(
    watched: bool, monkeypatch
) -> None:
    options = [
        {"id": "a" * 100, "kind": "allow_once", "label": "Yes"},
        {"id": "z", "kind": "odd", "label": "z"},
    ]
    call = "i" * (stream.LABEL_MAX + 1)
    meta = {"request_id": "r", "tool_call_id": call, "tool_input": "the input"}

    class _Future:
        """What waits on the answer: anything a weak reference can name."""

    future = _Future()
    shown, least = crew_tool_data.shown_options(options), crew_tool_data.kinds_that_answer(options)
    held = crew_tool_data.ApprovalAsk(call, *shown, False, least)
    crew_tool_data.hold_ask(future, held)
    slot = SimpleNamespace(
        key="s",
        approval_instance=lambda _id: "m",
        messages=[{"meta": {"mid": "m"}, "mid": "m", "cls": json.dumps(meta)}],
        _approval_futures={"r": future},
    )
    record = stream._Turn(
        key="s", history_key="h", turn=1, response_id="resp_1", created_at=0, model="m"
    )
    record.watched = watched
    monkeypatch.setattr("kiro_crew.dashboard.state.row_mid", lambda row: row.get("mid"))
    monkeypatch.setattr(stream, "_gateway_result_call", lambda *_: False)
    monkeypatch.setattr(stream._Ask, "start", lambda self: None)
    monkeypatch.setattr(stream, "running", lambda state, key: record)

    cost = len(json.dumps(options)) + len(call)
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", cost)
    for _ in range(2):
        stream.note_approval(None, slot, "r", AsyncMock())
    whole, cut = (part[1] for part in record.parts)
    assert (whole.options, whole.options_truncated, whole.tool_call_id) == (options, False, call)
    assert cut.options == [{"id": None, "kind": "allow_once", "label": None}]
    assert (cut.options_truncated, cut.tool_call_id) == (True, None)
    assert (whole.tool_call_id_truncated, cut.tool_call_id_truncated) == (False, True)
    # Nothing else is charged for them, and nothing else is cut.
    assert whole.arguments == cut.arguments == "the input"
    older = 2 * len("r" + stream.BUILTIN + "the input")
    assert (record.tool_size, record.size) == ((older, 0) if watched else (0, older))
    assert record.data_size == cost
    assert (record.tools_full, record.bounded, record.result) == (False, None, None)
    # One that is not kept is not charged.
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 10 * cost)
    monkeypatch.setattr(stream, "MAX_PARTS", 2)
    stream.note_approval(None, slot, "r", AsyncMock())
    assert (len(record.parts), record.data_size) == (2, cost)


#: Options with no kind, as engines have sent them, each with its two answers.
NO_KIND = {
    "legacy-ids": [{"id": "allow_once", "label": "Yes"}, {"id": "reject_once", "label": "No"}],
    "deny-ids": [{"optionId": "allow", "name": "Yes"}, {"optionId": "deny", "name": "No"}],
    "behavior": [{"id": "allow", "label": "Yes"}, {"id": "n-1", "label": "No", "behavior": "deny"}],
}
#: What puts a list past each limit on the options.
PAST = {
    "bytes": [{"id": "more", "name": "x" * 20_000}],
    "bytes-of-ids": [{"id": f"{n:0200}", "name": "m"} for n in range(200)],
    "count": [{"id": "more"}] * 1100,
    "scan": [{"id": "more", "name": "x" * 1_000_001}],
    "stream": [],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("past", PAST)
@pytest.mark.parametrize("shape", [*NO_KIND, "none-answers"])
async def test_options_with_no_kind_still_show_how_to_answer_past_a_limit(
    shape: str, past: str, turn: _Watched, monkeypatch
) -> None:
    known = NO_KIND.get(shape, [{"id": "y" * 20_000, "name": "Yes"}])
    turn.options = [*PAST[past], *known]
    if past == "stream":
        opened = stream.open_turn

        def _open(state: Any, slot: Any, *rest: Any) -> None:
            opened(state, slot, *rest)
            stream.running(state, slot.key).watched = True

        monkeypatch.setattr(stream, "open_turn", _open)
        monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 1)
    await turn.run([_call(), ASK, _update(status="completed"), _end()])
    replayed = [i for i in _ended(turn.replay()) if i["type"] == "mcp_approval_request"]
    asks = [ask["crew"] for ask in [*turn.asks(), *replayed]]
    assert len(asks) == 2 and asks[0] == asks[1]
    if past != "stream" or shape == "none-answers":
        assert len(turn.approvals) == 2
        asks += [approval["crew"] for approval in turn.approvals]
    for ask in asks:
        _checked("ApprovalOptions", ask["options"])
        assert ask["options_truncated"] is True and ask["options"] != []
        kinds = [option["kind"] for option in ask["options"] or []]
        if shape == "none-answers":
            assert set(kinds) <= {None}
        else:
            assert "allow_once" in kinds and "reject_once" in kinds
    if past == "stream" and shape != "none-answers":  # The approval itself has room.
        for approval in turn.approvals:
            assert [o["kind"] for o in approval["crew"]["options"]] == [None, None]
            assert approval["crew"]["options_truncated"] is False


# ── a value of another type that Python holds equal ──────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True], ids=["top", "nested"])
@pytest.mark.parametrize(
    ("first", "then"),
    [(0, False), (False, 0), (1, True), (True, 1), (1, 1.0), (1.0, 1), (0, 0.0), (0.0, False)],
)
async def test_an_input_changed_only_in_type_is_shown_as_last_sent(
    first: Any, then: Any, nested: bool, turn: _Watched
) -> None:
    old, new = ({"a": [{"b": v}]} if nested else {"flag": v} for v in (first, then))
    again = _update(rawInput=new)
    await turn.run([_call(rawInput=old), again, again, _update(status="completed"), _end()])
    for items in (_ended(turn.live), _ended(turn.replay())):
        (item,) = _calls(items)
        # As JSON: Python holds the two inputs equal.
        assert json.dumps(item["crew"]["input"]) == json.dumps(new)


# ── a value that empties or cannot be read, and comes back ───────────────────


@pytest.mark.asyncio
async def test_the_same_files_sent_again_after_none_are_shown(turn: _Watched) -> None:
    places = [_update(locations=found) for found in (PLACE, [], PLACE)]
    await turn.run([_call(), *places, _update(status="completed"), _end()])
    assert _calls(_ended(turn.live))[0]["crew"]["locations"] == PLACE


def test_an_input_that_cannot_be_read_is_not_the_one_before_it() -> None:
    sent: dict[str, str] = {}
    deep: Any = {}
    for _ in range(100_000):
        deep = {"k": deep}
    for value, want in ((INPUT, INPUT), (deep, None), (INPUT, INPUT)):
        shown, _ = chat_tool_data._shown_once(ToolCallFacts(raw_input=value), sent)
        assert shown["input"] == want


@pytest.mark.asyncio
async def test_past_the_streams_bound_an_earlier_part_is_not_given_as_the_last_one(
    turn: _Watched, monkeypatch
) -> None:
    whole = {**INPUT, "content": "x" * 900}
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 500)
    grows = _update(rawInput=whole, locations=[{"path": "b.py"}])
    await turn.run([_call(locations=PLACE), grows, _update(status="completed"), _end()])
    (live,) = _calls(_ended(turn.live))
    assert (live["crew"]["input"], live["crew"]["input_truncated"]) == (None, True)
    # The files of the same frame fit, so they are given.
    assert live["crew"]["locations"] == [{"path": "b.py", "line": None}]
    assert live["crew"]["locations_truncated"] is False and turn.replay() == turn.live


# ── the size of an output ────────────────────────────────────────────────────


def _bytes_said(events: list[Any]) -> int | None:
    (event,) = [e for e in events if e is not None and e.kind == "tool_result"]
    return event.tool_facts.output_bytes


@pytest.mark.parametrize("read", ["shared", "client", "read-back"])
def test_an_outputs_size_does_not_change_with_the_owners_setting(read: str, monkeypatch) -> None:
    output = f"out {SECRET['output']} é"
    update = _update(status="completed", content=[_text(output)])

    def _said() -> int | None:
        with redaction_seams.output_seam(redaction_seams.CHAT):
            if read == "shared":
                caches: dict[str, Any] = {
                    f"{name}_cache": {}
                    for name in (
                        "tool_input",
                        "shell",
                        "raw_params",
                        "mcp_server_name",
                        "tool_name",
                    )
                }
                return _bytes_said(parse_session_update(update, **caches))
            if read == "client":
                msg = JsonRpcMessage(params={"update": update})
                return _bytes_said([AcpClient()._extract_tool_call_update(msg)])
            return chat_tool_data._read_back(output, None)["output_bytes"]

    said = []
    for off in (False, True):
        _switch(monkeypatch, off)
        said.append(_said())
    shown = crew_tool_data.scan(output)
    assert SECRET["output"] not in shown
    assert said == [len(shown.encode())] * 2


# ── the archive's read ───────────────────────────────────────────────────────

#: The most characters one read of an archive gives.
CAP = 250_000


@pytest.mark.asyncio
async def test_an_archive_is_given_without_what_the_engine_said(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import api_session_archive_read
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    monkeypatch.setattr(history_reads, "_archive_dir", lambda *_: tmp_path)
    app = web.Application()
    app.router.add_get("/a/{name}", api_session_archive_read)

    def _row(content: str, **said: Any) -> str:
        meta = {"tool_call_id": "c", **({META_KEY: said} if said else {}), "output": content}
        return json.dumps({"role": "tool", "content": "Tool: a", "meta": meta}) + "\n"

    async with TestClient(TestServer(app)) as client:

        async def _get(text: str) -> str:
            (tmp_path / "a.jsonl").write_bytes(text.encode())
            reply = await client.get("/a/a.jsonl")
            assert reply.status == 200
            return await reply.text()

        said = {"kind": "edit", "status": "completed"}
        assert await _get(_row("one") + _row("two", **said)) == _row("one") + _row("two")
        # A character that ends a line for str.splitlines, and not in a JSON lines file.
        odd = '{"content": "a\u2028b"}\n'
        assert await _get(odd + _row("two", **said)) == odd + _row("two")
        # Half of a character pair, as an output cut inside an emoji leaves it.
        assert await _get(_row("cut \ud83d", **said)) == _row("cut \ud83d")
        # They are not counted: just under the bound, at it and past it the rows are the same.
        for size in (100, 1000, CAP - 1, CAP, CAP + 1, 3 * CAP):
            few = max(3, 3 * CAP // size)
            assert await _get(_row("x" * size, **said) * few) == await _get(_row("x" * size) * few)
        # So they are for a row the read ends in, and with damage past the bound.
        plain, kept = _row("x" * 1000), _row("x" * 1000, **said)
        whole = await _get(plain * 300)
        assert whole.count("\n") == CAP // len(plain)
        (tmp_path / "a.jsonl").write_bytes((kept * 300).encode() + b"\xff" * 9000)
        reply = await client.get("/a/a.jsonl")
        assert reply.status == 200 and await reply.text() == whole
        for damaged in (b"\xff" + kept.encode(), kept.encode().replace(b"xxx", b"x\xffx", 1)):
            (tmp_path / "a.jsonl").write_bytes(damaged)
            assert (await client.get("/a/a.jsonl")).status == 422


# ── the chat's file ──────────────────────────────────────────────────────────

#: The most the new fields add to one row of the file (``MAX_SAVED_BYTES``).
ROW = 128


async def _saved_turn(tmp_path: Path, monkeypatch: Any, keep: bool) -> tuple[Any, str, Path]:
    """A turn of eight calls with large inputs and edits, saved, and one message more.
    Without *keep* no row keeps what the engine said, as before these fields."""
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    frames: list[Any] = []
    for n in range(8):
        edit = {"type": "diff", "path": "a.py", "oldText": "o" * 20_000, "newText": "n" * 20_000}
        frames += [
            _call(f"call-{n}", rawInput={"text": "i" * 40_000}, locations=PLACE),
            _update(f"call-{n}", status="completed", content=[edit, _text("done")]),
        ]
    with monkeypatch.context() as patch:
        turn = _Watched(tmp_path, patch)
        if not keep:
            patch.setattr(chat_tool_data, "stamp", lambda *_: None)
        await turn.run([*frames, _end()])
    ended = [i for i in _ended(turn.live) if i["type"] == "mcp_call"]
    assert all(i["crew"]["input"] and i["crew"]["diffs"][0]["new_text"] for i in ended)
    assert _save_slot_to_history(turn.state, turn.slot, force=True)
    key, log = slot_history_key(turn.slot), ConversationLog(base_dir=tmp_path)
    log.append(key, "user", "next")
    return log, key, log._path(key)


@pytest.mark.asyncio
async def test_large_inputs_and_edits_add_only_a_few_bytes_a_row_to_the_file(
    tmp_path, monkeypatch
) -> None:
    _, _, before = await _saved_turn(tmp_path / "before", monkeypatch, keep=False)
    _, _, after = await _saved_turn(tmp_path / "after", monkeypatch, keep=True)
    rows = len(after.read_text("utf-8").splitlines()) - 1
    assert rows == len(before.read_text("utf-8").splitlines()) - 1 >= 9
    grown = after.stat().st_size - before.stat().st_size
    assert 0 < grown <= rows * ROW


@pytest.mark.asyncio
async def test_a_chat_just_under_its_rotation_keeps_its_first_message(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew import history, history_files

    _, _, before = await _saved_turn(tmp_path / "before", monkeypatch, keep=False)
    rows = len(before.read_text("utf-8").splitlines()) - 1
    # The chat fits, with room for what the kept fields can add and no more.
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", before.stat().st_size + rows * ROW)
    log, key, _ = await _saved_turn(tmp_path / "after", monkeypatch, keep=True)
    # What a rotation archived is deleted once it is old.
    archived = list(history_files._archive_dir(tmp_path / "after").glob("*.jsonl"))
    for path in archived:
        os.utime(path, (1, 1))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(30, tmp_path / "after")
    saved, _ = ConversationLog(base_dir=tmp_path / "after").derive_messages_chained_full_with_keys(
        key
    )
    said = [row["content"] for row in saved if row["role"] == "user"]
    assert said == ["go", "next"] and archived == []


# ── the older fields beside the new ones ─────────────────────────────────────

#: What a reader is given besides the new fields of ``crew``, and ids made anew each time.
NEW = {*FIELDS, "options", "options_truncated", "tool_call_id_truncated", "stop_reason"}
MADE = {"id", "item_id", "created_at", "completed_at"}


def _older(value: Any, drop: set[str]) -> Any:
    if isinstance(value, list):
        return [_older(item, drop) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        k: _older({n: x for n, x in v.items() if n not in NEW} if k == "crew" and v else v, drop)
        for k, v in value.items()
        if k not in drop
    }


async def _stream_reads(
    watched: bool, room: int, over: int, tmp_path: Path, monkeypatch: Any
) -> tuple[Any, Any]:
    """A turn whose older texts take its bound less *room*, without and with new fields that
    take theirs and *over* more."""

    async def _run(name: str, pad: int, bound: int = 0, off: bool = False) -> _Watched:
        with monkeypatch.context() as patch:
            turn = _Watched(tmp_path / name, patch)
            if watched:
                stream.watch(turn.state, turn.slot.key)
            if bound:
                patch.setattr(stream, "MAX_TOOL_CHARS", bound)
                if not watched:
                    patch.setattr(stream, "MAX_TEXT_CHARS", bound)
            if off:
                patch.setattr(stream, "note_tool_data", lambda *_: None)
                patch.setattr(crew_tool_data, "ask_of", lambda *_: crew_tool_data.ApprovalAsk())
            frames = [
                _call(locations=[{"path": "p" * pad}]),
                ASK,
                _update(status="completed", content=[_text("out " * 200)]),
                _call("call-2", rawInput={"b": "later"}),
                _update("call-2", status="completed", content=[_text("last")]),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
                _end(),
            ]
            await turn.run(frames)
            assert [json.dumps(e) for e in turn.replay()] == [json.dumps(e) for e in turn.live]
            return turn

    base = (await _run("free", 1, off=True)).record
    bound = (base.tool_size if watched else base.size) - room
    # The approval's own charge is the last that has to fit: what is noted before it is
    # the first call's, and the second call's is null past it.
    asked = (await _run("asked", 1)).record
    before = asked.data["call-2"]
    later = len(json.dumps(before["input"]))
    pad = 1 + bound - (asked.data_size - later) + over
    assert pad > 1
    without, with_new = [
        await _run("off", pad, bound, off=True),
        await _run("on", pad, bound),
    ]
    (ask,) = with_new.asks()
    assert ask["crew"]["options_truncated"] is (over > 0)
    assert [o["kind"] for o in ask["crew"]["options"]] == ["allow_once", "reject_once"]
    assert (ask["crew"]["options"][0]["id"] is None) == (over > 0)
    assert len(with_new.approvals) == 2
    seen = [
        [
            _older(turn.live, {*MADE, "tool_call_id"}),
            [{k: a[k] for k in ("tool", "reason", "arguments")} for a in turn.approvals],
            # What a response's reader takes ``incomplete_details`` from.
            [turn.record.result, turn.record.bounded, turn.record.omitted],
            [turn.record.size, turn.record.tool_size],
        ]
        for turn in (without, with_new)
    ]
    assert without.record.bounded == (stream.TEXT_LIMIT if room else None)
    return seen[0], seen[1]


READS = {
    "stream-watched": (_stream_reads, True),
    "stream-unwatched": (_stream_reads, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [-1, 0, 1], ids=["under", "at", "past"])
@pytest.mark.parametrize("room", [0, 1], ids=["older-fit", "older-past"])
@pytest.mark.parametrize("read", READS)
async def test_new_fields_never_change_what_an_older_field_shows(
    read: str, room: int, over: int, tmp_path, monkeypatch
) -> None:
    reads, way = READS[read]
    without, with_new = await reads(way, room, over, tmp_path, monkeypatch)
    assert json.dumps(with_new) == json.dumps(without)


@pytest.mark.parametrize("newest_first", [False, True], ids=["asc", "desc"])
@pytest.mark.parametrize("room", [0, 1], ids=["older-fit", "older-past"])
def test_new_fields_never_change_which_items_a_page_holds(
    room: int, newest_first: bool, monkeypatch
) -> None:
    def _pages(said: dict[str, Any]) -> list[dict[str, Any]]:
        rows = []
        for n in range(6):
            meta = {"mid": f"m-{n}", "tool_call_id": f"call-{n}", "output": "o" * 300, **said}
            rows.append({"role": "tool", "content": "Tool: Edit", "ts": f"t{n}", "meta": meta})
        items = items_mod._items(rows, b"k", "h", True)
        pages, after = [], None
        while not pages or pages[-1]["has_more"]:
            pages.append(items_mod._within_budget(items, 100, newest_first, after))
            after = pages[-1]["last_id"]
        return pages

    (whole,) = _pages({})
    old = [_older(item, set()) for item in whole["data"][:3]]
    budget = sum(len(json.dumps(item)) + 2 for item in old) - room
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.SLOT_DETAIL_PAGE_BYTE_BUDGET", budget)
    # A value too long for a row to keep, put there by hand, is not given either.
    said = {"kind": "k" * 64, "status": "in_progress", "input": {"a": "x" * budget}}
    plain, full = _pages({}), _pages({META_KEY: said})
    assert [len(page["data"]) for page in plain][0] == 3 - room
    assert [_older(p, set()) for p in full] == [_older(p, set()) for p in plain]
    crews = [item["crew"] for page in full for item in page["data"]]
    assert {(c["kind"], c["status"], c["input"]) for c in crews} == {
        ("k" * 64, "in_progress", None)
    }
