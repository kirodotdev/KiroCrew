"""A tool call's own fields and a turn's stop reason, from the engine's frames to the
owner's reader, through the real turn (``chat_runner._run_chat``).

One table: each way a call can end, read by each way the owner can read it. The chat's
items give the kind and the status alone; the rest is only in the stream. The frames
go through the real parser, the turn's live record feeds the stream, and the rows it
wrote give the chat's items, before and after they are read back from disk by another
gateway.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from jsonschema import Draft202012Validator
from test_crew_api_chat_items import _COMPONENTS
from test_nothing_to_do_directive import _stub_state

from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.tool_call_facts import read_tool_call_facts
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL_FACTS,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.dashboard import (
    chat_runner,
    chat_tool_data,
    crew_api_chat_events,
)
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import (
    crew_tool_data,
)
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils_display import _prepare_messages
from kiro_crew.dashboard.crew_tool_data import FIELDS, META_KEY
from kiro_crew.history import ConversationLog
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.testing.synthetic_credentials import github_classic

CALL = "call-1"
TOKEN = github_classic(seed=91)
OPTIONS = [
    {"optionId": "yes", "kind": "allow_once", "name": "Allow"},
    {"optionId": "no", "kind": "reject_once", "name": f"Reject {TOKEN}"},
]
INPUT = {"command": "ls", "path": "a.py"}


def _call(**fields: Any) -> dict[str, Any]:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": CALL,
        "title": "Edit a.py",
        "kind": "edit",
        "status": "pending",
        "rawInput": INPUT,
        **fields,
    }


def _update(**fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call_update", "toolCallId": CALL, **fields}


def _text(text: str) -> dict[str, Any]:
    return {"type": "content", "content": {"type": "text", "text": text}}


ASK = "ask"
SAY = AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
RUNS = _update(status="in_progress", locations=[{"path": "a.py", "line": 7}])


def _end(reason: str = "end_turn", engine: str | None = None) -> AcpEvent:
    said = reason if engine is None else engine
    return AcpEvent(kind=EVENT_COMPLETE, stop_reason=reason, engine_stop_reason=said)


class _Turn:
    """One turn of *frames* run for real, with what a reader of it got."""

    def __init__(self, tmp_path: Any, monkeypatch: Any) -> None:
        self.state = _stub_state(tmp_path)
        self.state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
        self.state.broadcast_ws = MagicMock(side_effect=self._frame)
        self.slot = self.state.get_or_create_slot("details")
        self.slot._titled = True
        # An empty reply's follow-up turn would outlive the test.
        self.slot._empty_response_retries = 2
        self.dir = tmp_path
        self.live: list[dict[str, Any]] = []
        self.record: stream._Turn | None = None
        self.answer = "approved"
        self.options, self.asked_call = OPTIONS, CALL
        #: An engine transport that builds the request and takes its answer for real.
        self.transport: Any = None
        monkeypatch.setattr(chat_runner, "_start_next_queued_turn", AsyncMock(return_value=False))
        opened, added, ended = stream.open_turn, stream._Turn.add, stream._Turn.end
        turn = self

        def _open(state: Any, slot: Any, number: int, *rest: Any) -> None:
            opened(state, slot, number, *rest)
            turn.record = stream.running(state, slot.key)
            turn.builder = stream._Builder(turn.record, "chat_" + "a" * 32)
            turn.live += turn.builder.start()

        def _add(record: Any, kind: str, text: Any = "", size: int | None = None) -> None:
            before = len(record.parts)
            added(record, kind, text, size)
            for part in record.parts[before:]:
                if part[0] == stream._ASK:
                    part[1].settle("apr_" + "0" * 32)
                    turn._answer()
                turn.live += turn.builder.feed(*part)

        def _close(record: Any, result: str) -> None:
            ended(record, result)
            turn.live += turn.builder.end(record.result)

        monkeypatch.setattr(stream, "open_turn", _open)
        monkeypatch.setattr(stream._Turn, "add", _add)
        monkeypatch.setattr(stream._Turn, "end", _close)

    def _answer(self) -> None:
        """A person answers the card once the stream has it."""
        for future in list(self.slot._approval_futures.values()):
            if not future.done():
                future.set_result(self.answer)

    def _frame(self, kind: str, data: Any, *_: Any, **__: Any) -> None:
        crew_api_chat_events.on_frame(self.state, kind, data)

    def _events(self, frames: list[Any]) -> Any:
        caches: dict[str, Any] = {
            f"{name}_cache": {}
            for name in ("tool_input", "shell", "raw_params", "mcp_server_name", "tool_name")
        }

        async def _stream(_message: Any) -> Any:
            for frame in frames:
                if isinstance(frame, AcpEvent):
                    yield _to_llm_event(frame)
                elif frame == ASK:
                    call = {"toolCallId": self.asked_call, "title": "Edit a.py", "kind": "edit"}
                    request = {"options": self.options, "toolCall": {**call, "rawInput": INPUT}}
                    message = JsonRpcMessage(
                        id="req-1", method="session/request_permission", params=request
                    )
                    if self.transport is not None:
                        yield _to_llm_event(self.transport._build_permission_event(message))
                    else:
                        yield _to_llm_event(build_permission_event(message, **caches)[0])
                else:
                    for event in parse_session_update(frame, **caches):
                        yield _to_llm_event(event)

        return _stream

    async def run(self, frames: list[Any]) -> None:
        client = AsyncMock()
        client.context_usage_unknown = MagicMock(return_value=False)
        client.context_window_tokens = MagicMock(return_value=0)
        client.context_used_tokens = MagicMock(return_value=0)
        client.mcp_session_report = MagicMock(return_value=None)
        client.last_prompt_stats = client.exit_code = None
        client.stream = client.stream_command = self._events(frames)
        client.context_usage_pct = MagicMock(return_value=1.0)
        client.client = None
        if self.transport is not None:
            client.approve_tool = self.transport.approve_tool
            client.reject_tool = self.transport.reject_tool
        self.state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

        self.slot.messages.append({"role": "user", "content": "go", "ts": "t0", "cls": ""})
        try:
            await chat_runner._run_chat(self.state, self.slot, "go", _directive_user_origin=True)
        finally:
            tasks = list(self.state._background_tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def replay(self) -> list[dict[str, Any]]:
        builder = stream._Builder(self.record, "chat_" + "a" * 32)
        events = builder.start()
        for part in self.record.parts:
            events += builder.feed(*part)
        return events + builder.end(self.record.result)

    def history(self) -> list[dict[str, Any]]:
        return items_mod._items(self.slot.messages, b"k", "dashboard:details")

    def after_restart(self) -> list[dict[str, Any]]:
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        assert _save_slot_to_history(self.state, self.slot, force=True)
        log = ConversationLog(base_dir=self.dir)
        rows, _ = log.derive_messages_chained_full_with_keys(slot_history_key(self.slot))
        return items_mod._items(rows, b"k", "dashboard:details")


@pytest.fixture
def turn(tmp_path, monkeypatch) -> _Turn:
    return _Turn(tmp_path, monkeypatch)


def _calls(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items of the call itself: a refusal is a row, so an item, of its own."""
    calls = [item for item in items if item["type"] == "mcp_call"]
    return [item for item in calls if item["crew"]["tool_call_id"] == CALL]


def _ended(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["item"] for e in events if e["type"] == "response.output_item.done"]


def _response(events: list[dict[str, Any]]) -> dict[str, Any]:
    return events[-1]["response"]


def _checked(name: str, value: Any) -> None:
    schema = {"$ref": f"#/components/schemas/{name}", "components": _COMPONENTS}
    Draft202012Validator(schema).validate(value)


#: What ``crew`` holds when the engine said nothing: no part of it is left out.
UNSAID = {name: False if name in crew_tool_data.FLAGS else None for name in FIELDS}


def _said(status: str | None, **fields: Any) -> dict[str, Any]:
    """What ``crew`` of the call holds, past its id: the input every row here sends."""
    return {**UNSAID, "kind": "edit", "status": status, "input": INPUT, **fields}


def _kept(said: dict[str, Any]) -> dict[str, Any]:
    """What the chat's items give of *said*: a row keeps no more."""
    return {name: said[name] if name in ("kind", "status") else None for name in FIELDS}


PLACE = [{"path": "a.py", "line": 7}]
EDIT = {"type": "diff", "path": "a.py", "oldText": "1", "newText": "2"}
EDITS = [{"path": "a.py", "old_text": "1", "new_text": "2"}]

#: name: the frames of the turn, what ``crew`` says of the call, the item's own
#: ``status`` in the stream, and the turn's stop reason.
ROWS: dict[str, tuple[list[Any], dict[str, Any], str, str | None]] = {
    "completed": (
        [_call(), RUNS, _update(status="completed", content=[_text("ok"), EDIT]), SAY, _end()],
        _said("completed", locations=PLACE, diffs=EDITS, output_truncated=False, output_bytes=2),
        "completed",
        "end_turn",
    ),
    "completed-no-output": (
        [_call(), _update(status="completed"), _end()],
        _said("completed"),
        "completed",
        "end_turn",
    ),
    "failed": (
        [_call(), RUNS, _update(status="failed", content=[_text("boom")]), _end("max_tokens")],
        _said("failed", locations=PLACE, output_truncated=False, output_bytes=4),
        "completed",
        "max_tokens",
    ),
    "failed-no-output": (
        [_call(), _update(status="failed"), _end()],
        _said("failed"),
        "completed",
        "end_turn",
    ),
    "an-error-text-is-not-a-failure": (
        [_call(), _update(status="completed", content=[_text("Error: failed")]), _end()],
        _said("completed", output_truncated=False, output_bytes=13),
        "completed",
        "end_turn",
    ),
    "a-status-acp-does-not-name": (
        [_call(), _update(status="odd"), _end()],
        _said(None),
        "incomplete",
        "end_turn",
    ),
    "approved": (
        [_call(), ASK, RUNS, _update(status="completed", content=[_text("ok")]), _end()],
        _said("completed", locations=PLACE, output_truncated=False, output_bytes=2),
        "completed",
        "end_turn",
    ),
    "denied": (
        [_call(), ASK, _update(status="failed", content=[_text("User refused")]), _end()],
        _said("failed", output_truncated=False, output_bytes=12),
        "completed",
        "end_turn",
    ),
    "denied-and-the-engine-says-no-more": (
        [_call(), ASK, _end("cancelled")],
        _said("pending"),
        "incomplete",
        "cancelled",
    ),
    "cancelled": (
        [_call(), RUNS, _end("cancelled")],
        _said("in_progress", locations=PLACE),
        "incomplete",
        "cancelled",
    ),
    "interrupted-by-the-gateway": (
        [_call(), RUNS, _end("error: stale recover", "")],
        _said("in_progress", locations=PLACE),
        "incomplete",
        None,
    ),
    "the-engine-gives-nothing": (
        [
            {"sessionUpdate": "tool_call", "toolCallId": CALL, "title": "Edit a.py"},
            _update(content=[_text("ok")]),
            _end(),
        ],
        {**UNSAID, "output_truncated": False, "output_bytes": 2},
        "incomplete",
        "end_turn",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ROWS)
async def test_each_end_of_a_call_reads_the_same_everywhere(name: str, turn: _Turn) -> None:
    frames, said, own_status, stop = ROWS[name]
    turn.answer = "rejected" if name.startswith("denied") else "approved"
    await turn.run(frames)
    want = {"tool_call_id": CALL, **said}

    (live,) = _calls(_ended(turn.live))
    assert live["crew"] == want
    assert (live["status"], live["error"]) == (own_status, None)
    assert _response(turn.live)["crew"] == {"stop_reason": stop, "message_ids": []}
    assert turn.live[0]["response"]["crew"] == {"stop_reason": None, "message_ids": []}
    for event in turn.live:
        _checked("ResponseStreamEvent", event)
    # A reader that joins late, or resumes, gets the same events, numbers included.
    assert turn.replay() == turn.live

    for read in (turn.history, turn.after_restart):
        (item,) = _calls(read())
        kept = {"tool_call_id": CALL, **_kept(said)}
        assert {k: v for k, v in item["crew"].items() if k != "ts"} == kept
        _checked("McpCallItem", item)


@pytest.mark.asyncio
async def test_the_item_says_more_as_the_call_goes_on(turn: _Turn) -> None:
    await turn.run(ROWS["failed"][0])
    added = [e["item"] for e in turn.live if e["type"] == "response.output_item.added"]
    (first,) = _calls(added)
    assert first["crew"] == {"tool_call_id": CALL, **_said("pending")}


@pytest.mark.asyncio
async def test_an_approval_names_its_call_and_its_options(turn: _Turn) -> None:
    await turn.run(ROWS["approved"][0])
    (ask,) = [i for i in _ended(turn.live) if i["type"] == "mcp_approval_request"]
    assert ask["crew"]["tool_call_id"] == CALL
    yes, no = ask["crew"]["options"]
    assert yes == {"id": "yes", "kind": "allow_once", "label": "Allow"}
    assert (no["id"], no["kind"]) == ("no", "reject_once")
    assert TOKEN not in json.dumps(turn.live)
    # The options go to the owner's API alone: no row and no dashboard frame holds them.
    rows = json.dumps(turn.slot.messages, default=str)
    sent = json.dumps([c.args for c in turn.state.broadcast_ws.call_args_list], default=str)
    assert "reject_once" not in rows and "reject_once" not in sent


@pytest.mark.asyncio
async def test_a_credential_in_any_field_reaches_no_reader_and_no_row(turn: _Turn) -> None:
    frames = [
        _call(rawInput={TOKEN: {"a": [TOKEN]}}, locations=[{"path": f"/x/{TOKEN}"}]),
        _update(
            status="completed",
            content=[
                {"type": "diff", "path": f"/x/{TOKEN}", "oldText": TOKEN, "newText": TOKEN},
                _text(TOKEN),
            ],
        ),
        _end(),
    ]
    await turn.run(frames)
    items = turn.after_restart()
    (call,) = _calls(items)
    (live,) = _calls(_ended(turn.live))
    assert live["crew"]["input"] and live["crew"]["diffs"] and live["crew"]["locations"]
    assert call["crew"]["status"] == "completed"
    assert TOKEN not in json.dumps([turn.live, turn.slot.messages, items], default=str)


@pytest.mark.asyncio
async def test_the_dashboard_and_its_frames_get_nothing_new(turn: _Turn) -> None:
    await turn.run(ROWS["completed"][0])
    assert any(META_KEY in (m.get("meta") or {}) for m in turn.slot.messages)
    assert META_KEY not in json.dumps(
        _prepare_messages(turn.slot.messages, running=False, live_child=False), default=str
    )
    sent = json.dumps([c.args for c in turn.state.broadcast_ws.call_args_list], default=str)
    assert META_KEY not in sent and "output_bytes" not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize("app", ["", "desk"])
async def test_the_routes_that_give_saved_rows_give_nothing_new(
    app: str, turn: _Turn, tmp_path, monkeypatch
) -> None:
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.handlers import api_session_archive_read, api_session_detail
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    await turn.run(ROWS["completed"][0])
    assert _calls(turn.after_restart())[0]["crew"]["status"] == "completed"
    key = slot_history_key(turn.slot)
    log = ConversationLog(base_dir=tmp_path)
    await asyncio.to_thread(log.update_metadata, key, {"app": app})
    turn.state.conversation_log = log
    (saved,) = [p for p in tmp_path.rglob("*.jsonl") if META_KEY in p.read_text("utf-8")]
    archive = tmp_path / "kept"
    archive.mkdir()
    (archive / "a__1.jsonl").write_text(saved.read_text("utf-8"), "utf-8")
    monkeypatch.setattr(history_reads, "_archive_dir", lambda *_: archive)

    @web.middleware
    async def _who(request: web.Request, handler: Any) -> Any:
        request["app"] = app
        request["user"] = "" if app else "local-app"
        request["is_dashboard_user"] = not app
        return await handler(request)

    server = web.Application(middlewares=[_who])
    server["state"] = turn.state
    server.router.add_get("/api/sessions/{key}", api_session_detail)
    server.router.add_get("/api/session/archive/{name}", api_session_archive_read)
    paths = [f"/api/sessions/{key}"]
    if not app:
        paths += [f"/api/sessions/{key}?exclude_incognito=1", "/api/session/archive/a__1.jsonl"]
    async with TestClient(TestServer(server)) as client:
        for path in paths:
            reply = await client.get(path)
            text = await reply.text()
            assert reply.status == 200 and CALL in text, (path, text[:300])
            assert META_KEY not in text and "output_bytes" not in text, path
    if app:
        turn.state._slots["desk-details"] = turn.slot
        monkeypatch.setattr(ChatSlotSDK, "owns", lambda self, slot: True)
        rows = await ChatSlotSDK(app).transcript(turn.state, "desk-details")
        assert CALL in str(rows) and META_KEY not in str(rows)
    assert META_KEY in str(turn.slot.messages)


@pytest.mark.asyncio
async def test_a_status_between_two_thoughts_sends_no_half_of_a_credential(turn: _Turn) -> None:
    secret = "hunter2abcd9"
    await turn.run(
        [
            _call(),
            AcpEvent(kind=EVENT_THINKING_CHUNK, text="set DB_PASS"),
            _update(status="in_progress"),
            AcpEvent(kind=EVENT_THINKING_CHUNK, text=f"WORD={secret} ok"),
            _update(status="completed"),
            _end(),
        ]
    )
    sent = json.dumps([c.args for c in turn.state.broadcast_ws.call_args_list], default=str)
    assert "DB_PASS" in sent and secret not in sent
    assert _calls(turn.history())[0]["crew"]["status"] == "completed"


@pytest.mark.asyncio
async def test_what_a_status_says_ends_no_held_text() -> None:
    from kiro_crew.acp.end_token import QUIET_END_TOKEN, drop_end_token
    from kiro_crew.acp.failure_text_hold import hold_failure_text

    said = AcpEvent(kind=EVENT_TOOL_CALL_FACTS, tool_call_id=CALL)

    async def _of(*events: AcpEvent) -> Any:
        for event in events:
            yield event

    halves = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=t) for t in (QUIET_END_TOKEN[:3], QUIET_END_TOKEN[3:])
    ]
    assert [e async for e in drop_end_token(_of(halves[0], said, halves[1]))] == [said]
    first = AcpEvent(kind=EVENT_TEXT_CHUNK, text="a", message_id="m1")
    assert [e async for e in hold_failure_text(_of(first, said, _end()))][0] is said


def test_an_empty_edit_block_is_no_edit() -> None:
    empty = {"type": "diff", "path": "", "oldText": "", "newText": ""}
    assert read_tool_call_facts({"content": [empty]}).diffs is None
    emptied = {"type": "diff", "path": "a", "oldText": "x", "newText": ""}
    unsaid = {"type": "diff", "path": "a", "oldText": "x"}
    facts = read_tool_call_facts({"content": [empty, emptied, unsaid]})
    assert facts.diffs == (("a", "x", ""), ("a", "x", None))


def test_a_later_row_of_a_call_changes_only_what_it_says() -> None:
    rows = [
        {"role": "tool", "content": "Tool: a", "meta": {"tool_call_id": "c", META_KEY: said}}
        for said in ({"kind": "edit", "status": "in_progress"}, {"status": "failed"}, {})
    ]
    (item,) = items_mod._items(rows, b"k", "h")
    assert (item["crew"]["kind"], item["crew"]["status"]) == ("edit", "failed")


@pytest.mark.asyncio
async def test_a_repeated_long_part_is_read_and_charged_once(turn: _Turn, monkeypatch) -> None:
    seen: list[Any] = []
    real = crew_tool_data.shown_facts
    monkeypatch.setattr(
        crew_tool_data, "shown_facts", lambda facts: seen.append(facts) or real(facts)
    )
    long = {**INPUT, "text": "x" * 5000}
    held: list[Any] = []
    stamp = chat_tool_data.stamp
    monkeypatch.setattr(
        chat_tool_data,
        "stamp",
        lambda turn, event: held.extend(turn._tool_data.values()) or stamp(turn, event),
    )
    again = [_update(rawInput=long), _update(rawInput={}), _update(status="completed")]
    await turn.run([_call(rawInput=long), *again, _end()])
    assert [facts.raw_input for facts in seen if facts.raw_input] == [long]
    # The stream's record alone holds the long parts, within its budget.
    assert max(len(json.dumps(data)) for data in held) < 200
    assert _calls(_ended(turn.live))[0]["crew"]["input"] == long


@pytest.mark.parametrize(
    ("held", "output", "want"),
    [
        pytest.param({"output_bytes": 9}, "né", (False, 3), id="whole"),
        pytest.param({"output_bytes": 9}, "x" * 4000, (None, None), id="may-be-cut"),
        pytest.param({"output_truncated": True}, "x", (True, None), id="cut-before"),
    ],
)
def test_a_result_read_back_is_counted_as_the_row_holds_it(held, output, want) -> None:
    said = chat_tool_data._read_back(output, held)
    assert (said["output_truncated"], said["output_bytes"]) == want


@pytest.mark.asyncio
async def test_a_row_saved_before_gives_nulls(turn: _Turn) -> None:
    await turn.run(ROWS["completed"][0])
    for message in turn.slot.messages:
        (message.get("meta") or {}).pop(META_KEY, None)
    (item,) = _calls(turn.after_restart())
    assert {name: item["crew"][name] for name in FIELDS} == {name: None for name in FIELDS}
    _checked("McpCallItem", item)


@pytest.mark.asyncio
async def test_a_large_input_is_null_and_the_turn_goes_on(turn: _Turn) -> None:
    frames = [_call(rawInput={"c": "x" * 1_000_001}), _update(status="completed"), _end()]
    await turn.run(frames)
    live, kept = _calls(_ended(turn.live))[0]["crew"], _calls(turn.history())[0]["crew"]
    assert (live["input"], live["input_truncated"]) == (None, True)
    assert (kept["input"], kept["input_truncated"]) == (None, None)
    assert live["status"] == kept["status"] == "completed"


def test_past_its_own_bound_the_stream_leaves_later_long_parts_out(monkeypatch) -> None:
    slot = SimpleNamespace(key="s", agent="a")
    state = type("S", (), {"owner_id": "o", "_slots": {"s": slot}})()
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 10)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda s: f"dashboard:{s.key}"
    )
    stream.open_turn(state, slot, 1)
    record = stream.running(state, "s")
    said, sizes = crew_tool_data.shown_facts(
        read_tool_call_facts(
            {
                "status": "pending",
                "rawInput": {"a": "x" * 80},
                "locations": PLACE,
                "content": [EDIT],
            }
        )
    )
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", sum(sizes.values()) + sizes["locations"])
    stream.note_tool_data(state, "s", "one", said, sizes)
    stream.note_tool_data(state, "s", "two", said, sizes)
    assert record.data["one"] == said and record.data_size == stream.MAX_TOOL_CHARS
    left = {"input": None, "input_truncated": True, "diffs": None, "diffs_truncated": True}
    assert record.data["two"] == {**said, **left}
    # What a call had is null too once a later frame says more than fits.
    stream.note_tool_data(state, "s", "one", {**said, "status": "failed"}, sizes)
    none = {**left, "locations": None, "locations_truncated": True}
    assert record.data["one"] == {**said, "status": "failed", **none}
    # The texts' own budget is untouched: this never ends a turn's stream early.
    assert (record.tool_size, record.size, record.full) == (0, 0, False)


@pytest.mark.asyncio
async def test_near_the_turns_bound_small_parts_stay_and_a_null_says_why(
    turn: _Turn, monkeypatch
) -> None:
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 600)
    big = {"type": "diff", "path": "b.py", "oldText": "o" * 900, "newText": "n"}
    first = _call(rawInput={"text": "x" * 400})
    second = {**_call(rawInput={"text": "y" * 900}, locations=PLACE, content=[big])}
    third = _call(rawInput=None)
    frames = [first, {**second, "toolCallId": "call-2"}, {**third, "toolCallId": "call-3"}, _end()]
    await turn.run(frames)
    assert turn.replay() == turn.live
    items = [item for item in _ended(turn.live) if item["type"] == "mcp_call"]
    said = {item["crew"]["tool_call_id"]: item["crew"] for item in items}
    flags = {name: [row[flag] for flag in crew_tool_data.FLAGS] for name, row in said.items()}
    assert flags == {
        CALL: [False] * 3,
        "call-2": [True, True, False],
        "call-3": [False] * 3,
    }
    assert said[CALL]["input"] == {"text": "x" * 400}
    assert (said["call-2"]["input"], said["call-2"]["locations"]) == (None, PLACE)
    assert said["call-2"]["diffs"] == [{"path": "b.py", "old_text": None, "new_text": None}]
    assert [said["call-3"][name] for name in crew_tool_data.LONG] == [None] * 3
    for item in items:
        _checked("McpCallItem", item)
    assert not any("_truncated" in str(row.get("meta")) for row in turn.slot.messages)


@pytest.mark.parametrize("name", ["McpCallItemCrew", "ApprovalOption"])
def test_the_contract_names_every_field(name: str) -> None:
    want = {
        "McpCallItemCrew": {"ts", "tool_call_id", *FIELDS},
        "ApprovalOption": {"id", "kind", "label"},
    }
    assert set(_COMPONENTS["schemas"][name]["properties"]) == want[name]
