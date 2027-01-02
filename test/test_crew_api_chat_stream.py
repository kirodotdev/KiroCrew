"""``GET /v1/crew/chats/{chat_id}/stream``: the running turn of one dashboard chat.

Four layers:

* the record and its events (``crew_api_chat_stream``): every reader numbers the
  events alike, and a reader that opens at any point, or resumes with
  ``response_id`` and ``starting_after``, gets the rest with no gap and no repeat;
* the seams, through the real ``_run_chat`` (``turn_harness``): the record holds
  exactly the text the ``chat_chunk`` wire carried, plus a run given back to its row
  after a cut, and with no reader the turn sends what it sent before;
* the route over a real socket: which chats it serves, its errors and limits;
* the tables of every place a turn starts or streams text, read from the source, so
  a new one fails here until someone decides what the stream does for it.
"""

from __future__ import annotations

import ast
import asyncio
import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from jsonschema import Draft202012Validator
from turn_harness import APPROVED, Do, Raise, TurnRecord, TurnScript, run_turn
from yaml_helpers import load_yaml_file

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
    AcpEvent,
)
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as route
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_tool_data import fields
from kiro_crew.dashboard.turn_end_event import RESULTS
from kiro_crew.testing.wait import await_until

OWNER = "U_HOST_OWNER"
CHAT = "chat_" + "a" * 32
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "kiro_crew"
_SPEC = ROOT / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]
_PUBLIC = load_yaml_file(_SPEC / "crew-public.yaml")


class _State:
    """A dashboard state with one slot; weak-referenceable, as the real one is."""

    def __init__(self, key: str = "chat-1") -> None:
        self.owner_id = OWNER
        self.slot = SimpleNamespace(key=key, agent="kirocrew")
        self._slots = {key: self.slot}


def _open(state: _State, turn: int = 1) -> stream._Turn:
    stream.open_turn(state, state.slot, turn)
    record = stream.running(state, state.slot.key)
    assert record is not None
    return record


@pytest.fixture(autouse=True)
def _history_key(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_slots.slot_history_key",
        lambda slot: f"dashboard:{slot.key}",
    )


def _events(record: stream._Turn, *, ended: bool = True) -> list[dict[str, Any]]:
    """Every event one reader of *record* gets, from its start."""
    builder = stream._Builder(record, CHAT)
    events = builder.start()
    for kind, text in record.parts:
        events += builder.feed(kind, text)
    if ended and record.result is not None:
        events += builder.end(record.result)
    return events


def _deltas(events: list[dict[str, Any]]) -> str:
    return "".join(e["delta"] for e in events if e["type"] == "response.output_text.delta")


def _valid(event: dict[str, Any]) -> None:
    schema = {"$ref": "#/components/schemas/ResponseStreamEvent", "components": _COMPONENTS}
    Draft202012Validator(schema).validate(event)


# ── the record and its events ────────────────────────────────────────────────


def _random_parts(rng: random.Random) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    for _ in range(rng.randint(1, 30)):
        roll = rng.random()
        if roll < 0.15:
            parts.append((stream._CUT, ""))
        elif roll < 0.2:
            parts.append((stream._DROP, ""))
        elif roll < 0.3 and parts:
            parts.append((stream._BACK, rng.choice(["word", " x", "."])))
        else:
            parts.append((stream._TEXT, rng.choice(["Hello", " there", ", ", "ok", "\n"])))
    return parts


@pytest.mark.parametrize("seed", range(40))
def test_any_reader_gets_the_rest_with_no_gap_no_repeat_and_the_same_numbers(seed: int) -> None:
    rng = random.Random(seed)
    parts = _random_parts(rng)
    result = rng.choice(sorted(RESULTS))
    state = _State()
    record = _open(state)
    whole: list[dict[str, Any]] = []
    for kind, text in parts:
        stream._add(state, record.key, kind, text)
    stream.close_turn(state, record.key, 1, result)
    whole = _events(record)
    numbers = [e["sequence_number"] for e in whole]
    assert numbers == list(range(len(whole)))
    assert _deltas(whole) == "".join(t for _k, t in parts)
    added = [e["output_index"] for e in whole if e["type"] == "response.output_item.added"]
    assert added == list(range(len(added)))
    # A reader that opens after any number of parts gets the same events.
    for opened_at in range(len(parts) + 1):
        late = stream._Turn(**{**record.__dict__, "parts": list(record.parts)})
        assert _events(late) == whole, opened_at
    # Resuming after any event gives exactly the rest.
    for after in range(-1, len(whole)):
        rest = [e for e in _events(record) if e["sequence_number"] > after]
        assert rest == whole[after + 1 :]
    for event in whole:
        _valid(event)
    assert whole[-1]["response"]["id"] == record.response_id
    assert whole[-1]["response"]["metadata"] == {"chat": CHAT, "turn": "1"}
    assert whole[-1]["response"]["crew"]["message_ids"] == []


def test_one_message_item_per_segment_and_a_run_given_back_stays_in_its_item() -> None:
    state = _State()
    record = _open(state)
    for kind, text in [
        (stream._TEXT, "Let me check the con"),
        (stream._TEXT, "fig"),
        (stream._CUT, ""),
        (stream._BACK, " file"),
        (stream._TEXT, "Found it."),
        (stream._CUT, ""),
    ]:
        stream._add(state, record.key, kind, text)
    stream.close_turn(state, record.key, 1, "completed")
    events = _events(record)
    done = [e["item"] for e in events if e["type"] == "response.output_item.done"]
    assert [item["content"][0]["text"] for item in done] == [
        "Let me check the config file",
        "Found it.",
    ]
    assert [e["output_index"] for e in events if e["type"] == "response.output_item.added"] == [
        0,
        1,
    ]
    assert events[-1]["type"] == "response.completed"
    assert events[-1]["response"]["output"] == done


@pytest.mark.parametrize(
    ("result", "last", "status"),
    [
        ("completed", "response.completed", "completed"),
        ("failed", "response.failed", "failed"),
        ("incomplete", "response.incomplete", "incomplete"),
        ("cancelled", "response.incomplete", "cancelled"),
        (None, "response.incomplete", "incomplete"),
        ("not-a-result", "response.incomplete", "incomplete"),
    ],
)
def test_the_last_event_follows_the_turns_result(result, last, status) -> None:
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "partial")
    stream.close_turn(state, record.key, 1, result)
    events = _events(record)
    assert (events[-1]["type"], events[-1]["response"]["status"]) == (last, status)
    item = events[-2]["item"]
    assert item["status"] == ("completed" if status == "completed" else "incomplete")
    assert stream.running(state, record.key) is None


def test_a_turn_with_no_text_ends_with_its_terminal_event_only() -> None:
    state = _State()
    record = _open(state)
    stream.cut(state, record.key)
    stream.close_turn(state, record.key, 1, "completed")
    assert [e["type"] for e in _events(record)] == [
        "response.created",
        "response.in_progress",
        "response.completed",
    ]


def test_a_regenerated_turn_gets_a_new_response_id_under_the_same_turn_number() -> None:
    state = _State()
    first = _open(state, turn=1)
    stream.note_text(state, first.key, "the first run's long reply")
    stream.close_turn(state, first.key, 1, "completed")
    rerun = _open(state, turn=1)
    assert rerun.response_id != first.response_id
    stream.note_text(state, rerun.key, "short")
    # The first run's record took no text of the rerun.
    assert "".join(t for _, t in first.parts) == "the first run's long reply"
    assert _events(rerun, ended=False)[0]["response"]["metadata"]["turn"] == "1"


def test_an_open_that_finds_an_unended_record_ends_it() -> None:
    state = _State()
    older = _open(state)
    newer = _open(state, turn=2)
    assert older.result == "incomplete" and newer.result is None
    # The older turn's late end does not close the newer one.
    stream.close_turn(state, older.key, 1, "completed")
    assert stream.running(state, newer.key) is newer


def test_no_text_is_taken_after_the_end_or_for_a_slot_with_no_record() -> None:
    state = _State()
    record = _open(state)
    stream.close_turn(state, record.key, 1, "completed")
    stream.note_text(state, record.key, "late")
    stream.note_text(state, "other", "elsewhere")
    assert record.parts == [] and stream.running(state, "other") is None


def test_a_segment_held_whole_and_given_back_stays_its_own_item() -> None:
    # The redactor held all of "Checking": the cut comes before any item opened,
    # the run comes back after it, then the next segment's text.
    state = _State()
    record = _open(state)
    for kind, text in [
        (stream._CUT, ""),
        (stream._BACK, "Checking"),
        (stream._TEXT, " done."),
    ]:
        stream._add(state, record.key, kind, text)
    stream.close_turn(state, record.key, 1, "completed")
    done = [e["item"] for e in _events(record) if e["type"] == "response.output_item.done"]
    assert [item["content"][0]["text"] for item in done] == ["Checking", " done."]


def _feed(*parts: tuple[str, str], result: str = "completed") -> list[dict[str, Any]]:
    state = _State()
    record = _open(state)
    for kind, text in parts:
        stream._add(state, record.key, kind, text)
    stream.close_turn(state, record.key, 1, result)
    return _events(record)


def test_a_drop_ends_the_open_item_incomplete_and_leaves_it_out_of_the_output() -> None:
    events = _feed(
        (stream._TEXT, "Kept."),
        (stream._CUT, ""),
        (stream._TEXT, "I can't help"),
        (stream._DROP, ""),
        (stream._TEXT, "Here is the answer."),
    )
    done = [e for e in events if e["type"] == "response.output_item.done"]
    assert [(e["output_index"], e["item"]["status"]) for e in done] == [
        (0, "completed"),
        (1, "incomplete"),
        (2, "completed"),
    ]
    dropped = [e for e in events if e.get("output_index") == 1]
    assert [e["type"] for e in dropped][-3:] == [
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
    ]
    assert [item["content"][0]["text"] for item in events[-1]["response"]["output"]] == [
        "Kept.",
        "Here is the answer.",
    ]
    ids = [e["item"]["id"] for e in done]
    assert len(set(ids)) == 3
    for event in events:
        _valid(event)


def test_a_drop_with_no_open_item_changes_nothing_and_keeps_a_pending_cut() -> None:
    def shape(events: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        # Each run has its own response id, so compare all but the ids.
        return [
            (e["type"], e["sequence_number"], e.get("output_index"), e.get("delta"), e.get("text"))
            for e in events
        ]

    # No item open at all.
    alone = _feed((stream._DROP, ""), (stream._TEXT, "Hi."))
    assert shape(alone) == shape(_feed((stream._TEXT, "Hi.")))
    # A cut is pending: the open item is the segment that ended, and its row stays.
    with_drop = _feed(
        (stream._TEXT, "First."),
        (stream._CUT, ""),
        (stream._DROP, ""),
        (stream._TEXT, "Second."),
    )
    without = _feed((stream._TEXT, "First."), (stream._CUT, ""), (stream._TEXT, "Second."))
    assert shape(with_drop) == shape(without)
    assert [i["content"][0]["text"] for i in with_drop[-1]["response"]["output"]] == [
        "First.",
        "Second.",
    ]


def test_refused_text_put_back_after_a_drop_is_the_output() -> None:
    # The refusal hop withdrew the text, nothing answered, and the turn's end put it
    # back: the record gets it as text again, so the output matches the saved reply.
    events = _feed(
        (stream._TEXT, "I can't help with that."),
        (stream._DROP, ""),
        (stream._TEXT, "I can't help with that."),
        result="completed",
    )
    output = events[-1]["response"]["output"]
    assert [i["content"][0]["text"] for i in output] == ["I can't help with that."]
    assert [e["output_index"] for e in events if e["type"] == "response.output_item.added"] == [
        0,
        1,
    ]


def test_a_drop_seam_never_raises(monkeypatch, caplog) -> None:
    state = _State()
    _open(state)

    def boom(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(stream._Turn, "add", boom)
    stream.drop(state, state.slot.key)
    stream.drop(SimpleNamespace(), "nowhere")
    assert "not fed" in caplog.text


def test_past_its_text_bound_a_record_ends_and_the_turn_runs_on(monkeypatch, caplog) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 10)
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "12345")
    stream.note_text(state, record.key, "678901")
    assert record.result == "incomplete"
    assert stream.running(state, record.key) is None
    assert [t for _, t in record.parts] == ["12345"]
    assert _events(record)[-1]["type"] == "response.incomplete"
    # The turn's own end later finds no record and changes nothing.
    stream.close_turn(state, record.key, 1, "completed")
    assert record.result == "incomplete" and "text bound" in caplog.text


@pytest.mark.parametrize("control", [stream.drop, stream.cut])
@pytest.mark.parametrize("text", ["", "abc"])
def test_empty_control_parts_share_the_text_bound(monkeypatch, control, text) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 10)
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, text)
    for _ in range(10 - len(text)):
        control(state, record.key)
    assert stream.running(state, record.key) is record
    assert record.result is None
    assert record.size == 10
    parts = list(record.parts)
    changed = record.changed

    control(state, record.key)
    assert record.result == "incomplete"
    assert stream.running(state, record.key) is None
    assert changed.is_set()
    assert record.parts == parts
    assert _events(record)[-1]["type"] == "response.incomplete"
    for _ in range(20):
        control(state, record.key)
    stream.close_turn(state, record.key, 1, "completed")
    assert record.parts == parts
    assert record.result == "incomplete"


def _watched(state: _State) -> stream._Turn:
    stream.watch(state, state.slot.key)
    record = _open(state)
    assert record.watched
    return record


def _call(state: _State, call: str) -> None:
    stream.note_tool_call(state, state.slot.key, {"tool_call_id": call, "tool_name": "fs_read"})


def test_a_watched_records_reason_is_the_first_bound_it_passed(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 30)
    state = _State()
    record = _watched(state)
    _call(state, "call-1")
    _call(state, "call-2")
    assert (record.bounded, record.omitted) == ("tool_call_limit", 1)
    stream.note_text(state, record.key, "x" * 40)
    # Past the text bound too: it takes no more text, and keeps its first reason.
    assert record.full and record.bounded == "tool_call_limit"
    assert record.result is None and [kind for kind, _ in record.parts] == ["call"]


def test_a_watched_record_at_its_mark_bound_keeps_every_message_it_holds(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 2)
    state = _State()
    record = _watched(state)
    for text in ("one", "two", "three"):
        stream.note_text(state, record.key, text)
        stream.cut(state, record.key)
    # The third cut closes "three"; then the record takes no more text and no more
    # marks, so the drop of the segment the engine opened after it withdraws nothing.
    stream.note_text(state, record.key, "four")
    stream.cut(state, record.key)
    stream.drop(state, record.key)
    assert [kind for kind, _ in record.parts] == [
        "text", "cut", "text", "cut", "text", "cut"
    ]  # fmt: skip
    assert (record.full, record.closed, record.bounded) == (True, True, "tool_call_limit")
    # Tool parts still fit under the part bound.
    _call(state, "call-1")
    assert record.parts[-1][0] == "call" and record.result is None
    stream.close_turn(state, record.key, 1, "completed")
    output = _events(record)[-1]["response"]["output"]
    assert [i["content"][0]["text"] for i in output if i["type"] == "message"] == [
        "one",
        "two",
        "three",
    ]


def test_a_call_whose_id_passes_the_label_bound_is_counted_once(monkeypatch) -> None:
    state = _State()
    record = _watched(state)
    long = "c" * (stream.LABEL_MAX + 1)
    for _ in range(3):
        _call(state, long)
    stream.note_tool_result(state, record.key, {"tool_call_id": long, "final": True})
    assert (record.parts, record.omitted, record.bounded) == ([], 1, "tool_call_limit")


def test_a_record_keeps_at_most_its_part_bound_of_left_out_ids(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 2)
    state = _State()
    record = _watched(state)
    for call in ("call-1", "call-2", "call-3", "call-4", "call-5"):
        _call(state, call)
    # Two kept, three left out: each counted, and only two of their ids held.
    assert [kind for kind, _ in record.parts] == ["call", "call"]
    assert (record.omitted, len(record.left_out)) == (3, 2)


def test_a_record_marks_a_cut_title_only_on_a_call_it_holds(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 2)
    state = _State()
    record = _watched(state)
    long = "t" * (stream.LABEL_MAX + 1)
    for call in ("call-1", "call-2", "call-3", "call-4"):
        stream.note_tool_call(state, record.key, {"tool_call_id": call, "tool": long})
    # Two kept, two refused past the part bound: only the kept ones are marked.
    assert [kind for kind, _ in record.parts] == ["call", "call"]
    assert record.cut_titles == {"call-1", "call-2"}
    assert [payload["title_cut"] for _, payload in record.parts] == [True, True]


def test_the_watched_records_of_one_slot_share_their_bounds(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    state = _State()
    first = _watched(state)
    _call(state, "call-1")
    stream.close_turn(state, first.key, 1, "completed")
    second = _open(state, 2)
    _call(state, "call-2")
    assert [kind for kind, _ in second.parts] == []
    assert (second.bounded, second.omitted) == ("tool_call_limit", 1)


def test_a_state_with_no_weak_reference_keeps_no_record() -> None:
    plain = SimpleNamespace(slot=SimpleNamespace(key="k"))
    stream.open_turn(plain, plain.slot, 1)
    stream.note_text(plain, "k", "x")
    assert stream.running(plain, "k") is None


def test_a_seam_never_raises_into_the_turn(monkeypatch, caplog) -> None:
    state = _State()
    _open(state)

    def boom(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(stream._Turn, "add", boom)
    monkeypatch.setattr(stream._Turn, "end", boom)
    stream.note_text(state, state.slot.key, "x")
    stream.cut(state, state.slot.key)
    stream.close_turn(state, state.slot.key, 1, "completed")
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", boom)
    stream.open_turn(state, state.slot, 2)
    assert "not fed" in caplog.text and "not opened" in caplog.text


# ── tool calls and approvals ─────────────────────────────────────────────────

_APR = "apr_" + "c" * 32


def _call_frame(call: str = "tc-1", **fields: Any) -> dict[str, Any]:
    return {"slot": "chat-1", "tool_call_id": call, "tool": "Reading a.txt", **fields}


def _result_frame(call: str = "tc-1", output: str = "ok", final: bool = True) -> dict[str, Any]:
    return {"slot": "chat-1", "tool_call_id": call, "output": output, "final": final}


class _AskSlot(SimpleNamespace):
    """A slot whose native card registered one request, with its permission row."""

    def approval_instance(self, request_id: str) -> str | None:
        return "m-perm" if request_id == "r1" else None


def _ask_slot(**meta: str) -> _AskSlot:
    row = {"role": "permission", "cls": json.dumps(meta), "meta": {"mid": "m-perm"}}
    return _AskSlot(key="chat-1", agent="kirocrew", messages=[row])


def _lookup(*records: dict[str, Any]) -> Any:
    calls: list[int] = []

    async def read() -> list[tuple[dict[str, Any], Any]]:
        calls.append(1)
        return [(record, None) for record in records]

    read.calls = calls  # type: ignore[attr-defined]
    return read


def _taken(record: stream._Turn) -> list[dict[str, Any]]:
    """Every event one reader of *record* gets, as the route takes them."""
    builder = stream._Builder(record, CHAT)
    events = builder.start()
    taken, used = builder.take(record.parts)
    events += taken
    if record.result is not None and used == len(record.parts):
        events += builder.end(record.result)
    return events


def _done(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["item"] for e in events if e["type"] == "response.output_item.done"]


@pytest.fixture
def row_mid(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.row_mid", lambda row: (row.get("meta") or {}).get("mid")
    )


@pytest.mark.asyncio
async def test_text_a_call_text_and_an_approval_are_items_in_turn_order(row_mid) -> None:
    state = _State()
    slot = _ask_slot(tool_name="fs_write", mcp_server="files", tool_input='{"path": "b"}')
    state._slots["chat-1"] = state.slot = slot
    record = _open(state)
    stream.note_text(state, record.key, "Let me look.")
    stream.note_tool_call(state, record.key, _call_frame(tool_name="fs_read"))
    # A refining frame names the real input; what it leaves out stays.
    stream.note_tool_call(
        state, record.key, _call_frame(tool="Reading", input_preview='{"path": "a"}')
    )
    stream.note_tool_result(state, record.key, _result_frame(output="file text"))
    stream.note_text(state, record.key, "Found it.")
    read = _lookup({"request_id": "r1", "id": _APR})
    stream.note_approval(state, slot, "r1", read, now=True)
    ask = record.parts[-1][1]
    await ask.task
    stream.close_turn(state, record.key, 1, "completed")
    events = _taken(record)
    for event in events:
        _valid(event)
    added = [e for e in events if e["type"] == "response.output_item.added"]
    assert [(e["output_index"], e["item"]["type"]) for e in added] == [
        (0, "message"),
        (1, "mcp_call"),
        (2, "message"),
        (3, "mcp_approval_request"),
    ]
    assert added[1]["item"]["status"] == "in_progress" and added[1]["item"]["output"] is None
    call = {
        "type": "mcp_call",
        "id": f"mcp_{record.response_id[5:]}_1",
        "status": "completed",
        "server_label": "builtin",
        "name": "fs_read",
        "arguments": '{"path": "a"}',
        "output": "file text",
        "error": None,
        # Nothing noted what the engine said of it (test_crew_api_tool_details).
        "crew": {"tool_call_id": "tc-1", **fields(None)},
    }
    approval = {
        "type": "mcp_approval_request",
        "id": _APR,
        "server_label": "files",
        "name": "fs_write",
        "arguments": '{"path": "b"}',
        "crew": dict.fromkeys(
            ("tool_call_id", "tool_call_id_truncated", "options", "options_truncated")
        ),
    }
    done = _done(events)
    assert done[1] == call and done[3] == approval
    # The text item the call closed ended before the call opened.
    kinds = [(e["type"], e.get("output_index")) for e in events]
    assert kinds.index(("response.output_item.done", 0)) < kinds.index(
        ("response.output_item.added", 1)
    )
    assert [i["type"] for i in events[-1]["response"]["output"]] == [
        "message",
        "mcp_call",
        "message",
        "mcp_approval_request",
    ]
    assert events[-1]["response"]["output"][1] == call
    assert read.calls == [1]


def test_a_call_still_open_at_the_turns_end_ends_incomplete() -> None:
    state = _State()
    record = _open(state)
    stream.note_tool_call(state, record.key, _call_frame(mcp_server="srv", tool_name="t"))
    stream.note_tool_result(state, record.key, _result_frame(output="part", final=False))
    stream.close_turn(state, record.key, 1, "cancelled")
    events = _taken(record)
    (item,) = _done(events)
    assert (item["status"], item["output"], item["server_label"]) == ("incomplete", None, "srv")
    assert events[-1]["type"] == "response.incomplete"
    assert events[-1]["response"]["output"] == [item]


def test_one_call_is_one_item_however_often_its_frames_repeat() -> None:
    state = _State()
    record = _open(state)
    for _ in range(2):
        stream.note_tool_call(state, record.key, _call_frame())
    stream.note_tool_result(state, record.key, _result_frame())
    stream.note_tool_result(state, record.key, _result_frame(output="again"))
    # A refinement after the result, and a result of a call never opened.
    stream.note_tool_call(state, record.key, _call_frame(input_preview="late"))
    stream.note_tool_result(state, record.key, _result_frame(call="tc-9"))
    assert [kind for kind, _ in record.parts] == [stream._CALL, stream._RESULT]


def test_readers_resuming_after_a_tool_event_get_the_rest_numbered_alike() -> None:
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "Hi")
    stream.cut(state, record.key)
    stream.note_tool_call(state, record.key, _call_frame())
    stream.note_tool_call(state, record.key, _call_frame(call="tc-2"))
    stream.note_tool_result(state, record.key, _result_frame(call="tc-2"))
    stream.note_given_back(state, record.key, " there")
    stream.note_text(state, record.key, "Bye")
    stream.note_tool_result(state, record.key, _result_frame())
    stream.close_turn(state, record.key, 1, "completed")
    whole = _taken(record)
    assert _taken(record) == whole
    assert [e["sequence_number"] for e in whole] == list(range(len(whole)))
    added = [e["output_index"] for e in whole if e["type"] == "response.output_item.added"]
    assert added == list(range(len(added))) == [0, 1, 2, 3]
    for after in range(-1, len(whole)):
        assert [e for e in _taken(record) if e["sequence_number"] > after] == whole[after + 1 :]
    assert [i["type"] for i in whole[-1]["response"]["output"]] == [
        "message",
        "mcp_call",
        "mcp_call",
        "message",
    ]
    assert _deltas(whole) == "Hi thereBye"


def test_tool_texts_count_against_the_text_bound(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 34)
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "short")
    stream.note_tool_call(state, record.key, _call_frame(input_preview="x" * 10))
    assert stream.running(state, record.key) is record
    stream.note_tool_result(state, record.key, _result_frame(output="y" * 20))
    assert stream.running(state, record.key) is None
    assert record.result == "incomplete"
    _message, call = _done(_taken(record))
    assert call["status"] == "incomplete"


def test_ids_count_against_the_text_bound(monkeypatch, row_mid) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 100)
    state = _State()
    slot = _ask_slot(tool_name="t")
    state._slots["chat-1"] = state.slot = slot
    record = _open(state)
    stream.note_approval(state, slot, "r1", _lookup())
    assert record.size == len("r1") + len("builtin") + len("t")
    long_id = "i" * 45
    stream.note_tool_call(state, record.key, _call_frame(call=long_id, tool="t"))
    assert record.size == 10 + 46
    # The result names the call again: its id is kept a second time.
    stream.note_tool_result(state, record.key, _result_frame(call=long_id, output="o"))
    assert stream.running(state, record.key) is None
    assert record.result == "incomplete"


def test_a_final_result_with_no_output_keeps_the_output_an_earlier_frame_sent() -> None:
    state = _State()
    record = _open(state)
    for call in ("tc-1", "tc-2", "tc-3"):
        stream.note_tool_call(state, record.key, _call_frame(call=call))
    stream.note_tool_result(state, record.key, _result_frame("tc-1", "line 1", final=False))
    stream.note_tool_result(state, record.key, _result_frame("tc-1", "line 1\n2", final=False))
    # A later mid-stream frame with no output does not empty it either.
    stream.note_tool_result(state, record.key, _result_frame("tc-1", "", final=False))
    stream.note_tool_result(state, record.key, _result_frame("tc-1", "", final=True))
    stream.note_tool_result(state, record.key, _result_frame("tc-2", "partial", final=False))
    stream.note_tool_result(state, record.key, _result_frame("tc-2", "whole", final=True))
    stream.note_tool_result(state, record.key, _result_frame("tc-3", "", final=True))
    stream.close_turn(state, record.key, 1, "completed")
    outputs = [(i["status"], i["output"]) for i in _done(_taken(record))]
    assert outputs == [("completed", "line 1\n2"), ("completed", "whole"), ("completed", "")]
    assert record.outputs == {}


def test_only_the_latest_mid_stream_output_counts_against_the_text_bound(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 200)
    state = _State()
    record = _open(state)
    stream.note_tool_call(state, record.key, _call_frame())
    for n in range(50):
        stream.note_tool_result(state, record.key, _result_frame(output=f"{n:010d}", final=False))
    assert stream.running(state, record.key) is record
    called = len("tc-1") + len("Reading a.txt")
    assert record.size == called + len("tc-1") + 10
    stream.note_tool_result(state, record.key, _result_frame(output="", final=True))
    assert record.size == called + len("tc-1") + 10
    stream.close_turn(state, record.key, 1, "completed")
    assert _done(_taken(record))[0]["output"] == f"{49:010d}"


def test_a_drop_withdraws_the_segments_text_a_call_closed() -> None:
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "Kept.")
    stream.cut(state, record.key)
    # A call inside the next segment defers its cut; the segment is then withdrawn.
    stream.note_text(state, record.key, "I can't")
    stream.note_tool_call(state, record.key, _call_frame())
    stream.note_text(state, record.key, " help")
    stream.drop(state, record.key)
    stream.note_text(state, record.key, "Answer.")
    stream.note_tool_result(state, record.key, _result_frame())
    stream.close_turn(state, record.key, 1, "completed")
    events = _taken(record)
    for event in events:
        _valid(event)
    output = events[-1]["response"]["output"]
    assert [(i["type"], i.get("content", [{}])[0].get("text")) for i in output] == [
        ("message", "Kept."),
        ("mcp_call", None),
        ("message", "Answer."),
    ]
    added = [e["output_index"] for e in events if e["type"] == "response.output_item.added"]
    assert added == [0, 1, 2, 3, 4]


def test_a_drop_keeps_the_ended_segments_text_a_call_closed() -> None:
    state = _State()
    record = _open(state)
    stream.note_text(state, record.key, "First.")
    stream.cut(state, record.key)
    stream.note_tool_call(state, record.key, _call_frame())
    stream.drop(state, record.key)
    stream.note_tool_result(state, record.key, _result_frame())
    stream.close_turn(state, record.key, 1, "completed")
    output = _taken(record)[-1]["response"]["output"]
    assert [i["type"] for i in output] == ["message", "mcp_call"]
    assert output[0]["content"][0]["text"] == "First."


@pytest.mark.asyncio
async def test_readers_wait_at_an_approval_until_its_id_is_read(row_mid) -> None:
    state = _State()
    slot = _ask_slot(tool_title="Writing b")
    state._slots["chat-1"] = state.slot = slot
    record = _open(state)
    read = _lookup({"request_id": "r1", "id": _APR})
    stream.note_approval(state, slot, "r1", read)
    stream.note_text(state, record.key, "after")
    # Nothing is read before a reader reaches it.
    assert read.calls == []
    builder = stream._Builder(record, CHAT)
    taken, used = builder.take(record.parts)
    assert (taken, used) == ([], 0)
    ask = record.parts[0][1]
    changed = record.changed
    await ask.task
    assert changed.is_set() and read.calls == [1]
    rest, used = builder.take(record.parts)
    assert used == 2
    assert [e["item"]["type"] for e in rest if e["type"] == "response.output_item.done"] == [
        "mcp_approval_request"
    ]
    assert _done(rest)[0]["name"] == "Writing b" and _done(rest)[0]["server_label"] == "builtin"


@pytest.mark.asyncio
async def test_an_approval_with_no_record_or_unread_at_the_end_has_no_item(row_mid) -> None:
    state = _State()
    slot = _ask_slot(tool_name="t")
    state._slots["chat-1"] = state.slot = slot
    record = _open(state)
    stream.note_approval(state, slot, "r1", _lookup({"request_id": "other", "id": _APR}), now=True)
    await record.parts[0][1].task
    stream.note_approval(state, slot, "r1", _lookup({"request_id": "r1", "id": _APR}))
    # A request whose card drew no row is not taken.
    stream.note_approval(state, slot, "r2", _lookup())
    stream.close_turn(state, record.key, 1, "completed")
    assert len(record.parts) == 2 and all(ask.settled for _, ask in record.parts)
    events = _taken(record)
    assert not _done(events)
    assert events[-1]["response"]["output"] == []


_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _tool(n: int) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"tc-{n}", title="Reading", tool_kind="read")


async def _turn(*segments: str | tuple[str, ...]) -> tuple[TurnRecord, list[stream._Turn]]:
    """Run one turn of *segments* with a tool call between each two; return what the
    turn sent and every record it opened."""
    events: list[Any] = []
    for n, segment in enumerate(segments):
        if n:
            events.append(_tool(n))
        for chunk in (segment,) if isinstance(segment, str) else segment:
            events.append(AcpEvent(kind=EVENT_TEXT_CHUNK, text=chunk))
    events.append(_DONE)
    return await _run(events)


async def _run(events: list[Any]) -> tuple[TurnRecord, list[stream._Turn]]:
    """Run one turn of the provider *events*; return what it sent and its records."""
    opened: list[stream._Turn] = []
    real = stream.open_turn

    def _spy(state: Any, slot: Any, turn: int, *rest: Any) -> None:
        real(state, slot, turn, *rest)
        found = stream.running(state, slot.key)
        if found is not None:
            opened.append(found)

    stream.open_turn = _spy  # type: ignore[assignment]
    try:
        record = await run_turn(TurnScript(events=events, answers={"req-1": APPROVED}))
    finally:
        stream.open_turn = real  # type: ignore[assignment]
    return record, opened


def _wire(record: TurnRecord) -> str:
    return "".join(frame.payload["content"] for frame in record.frames("chat_chunk"))


@pytest.mark.asyncio
async def test_the_record_holds_the_turns_chat_chunk_text_and_ends_with_it() -> None:
    record, opened = await _turn(("Hello", " there, ", "friend."))
    assert len(opened) == 1
    turn = opened[0]
    assert turn.result == "completed"
    events = _events(turn)
    assert _deltas(events) == _wire(record) == "Hello there, friend."
    assert [r["content"] for r in record.rows("assistant")] == ["Hello there, friend."]


def _items(events: list[dict[str, Any]]) -> list[str]:
    return [
        e["item"]["content"][0]["text"] for e in events if e["type"] == "response.output_item.done"
    ]


@pytest.mark.asyncio
async def test_a_run_held_at_the_boundary_and_given_back_reaches_the_stream() -> None:
    # "config" is held at the tool call. The text after it shows it was a word of
    # its own, so it goes back on the first row as a row patch: tabs get it as a
    # chat_message_update, never as a chat_chunk, and the stream's first item has it.
    record, opened = await _turn("Let me check the config", " file now.")
    events = _events(opened[0])
    rows = [row["content"] for row in record.rows("assistant")]
    assert rows == ["Let me check the config", " file now."]
    assert _items(events) == rows
    assert _deltas(events) == "".join(rows)
    assert "config" not in _wire(record)
    assert any(
        "config" in f.payload.get("content", "") for f in record.frames("chat_message_update")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("continued", [False, True])
async def test_a_steer_keeps_the_redactors_tail_once_without_changing_delivery(
    monkeypatch, held: bool, continued: bool
) -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    key = github_classic(seed=41)
    first = "Let me check the config"
    # A continued held word must return to its earlier row exactly once.
    # Without a tool boundary, also check a credential split across chunks.
    head = "token=" + key[:6] if continued and not held else first
    tail = (" file" if held else key[6:]) if continued else ""
    pending = []

    def steer(ctx):
        ctx.slot._steer_segment_cut()
        pending.append([dict(row) for row in ctx.slot._pending])

    script = [AcpEvent(kind=EVENT_TEXT_CHUNK, text=head)]
    if held:
        script.append(_tool(1))
    if tail:
        script.append(AcpEvent(kind=EVENT_TEXT_CHUNK, text=tail))
    script += [Do(steer), AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."), _DONE]
    record, opened = await _run(script)
    events = _events(opened[0])
    rows = [row["content"] for row in record.rows("assistant")]
    assert _items(events) == rows
    assert [item["content"][0]["text"] for item in events[-1]["response"]["output"]] == rows
    assert _deltas(events) == "".join(rows)
    assert key not in json.dumps(events)
    if not continued:
        assert rows == [first, "Done."]
        assert "config" not in _wire(record)

    # Compare the repair with the original drop path, with no stream record.
    from kiro_crew.dashboard import chat_runner

    original_drop = chat_runner._drop_wire_tail

    def legacy_drop(turn, **_kwargs):
        return original_drop(turn)

    monkeypatch.setattr(chat_runner, "_drop_wire_tail", legacy_drop)
    monkeypatch.setattr(stream, "open_turn", lambda *_a, **_k: None)
    without, no_records = await _run(script)
    assert no_records == []
    assert _seen(without) == _seen(record)
    assert [(r["role"], r["content"]) for r in without.window] == [
        (r["role"], r["content"]) for r in record.window
    ]
    assert [(r["role"], r["content"]) for r in pending[0]] == [
        (r["role"], r["content"]) for r in pending[1]
    ]


@pytest.mark.asyncio
async def test_an_interrupted_reply_keeps_the_redactors_tail() -> None:
    text = "Let me check the config"
    record, opened = await _run(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=text), Raise(RuntimeError("boom"))]
    )
    events = _events(opened[0])
    assert text in [row["content"] for row in record.rows("assistant")]
    assert _items(events) == [text]
    assert _deltas(events) == text
    assert "config" not in _wire(record)


@pytest.mark.asyncio
async def test_one_item_per_segment_across_tool_calls() -> None:
    record, opened = await _turn(("Hello", " there."), "All done.")
    events = _events(opened[0])
    assert _items(events) == [row["content"] for row in record.rows("assistant")]
    assert [e["output_index"] for e in events if e["type"] == "response.output_item.added"] == [
        0,
        1,
    ]


def _seen(record: TurnRecord) -> list[tuple[str, str]]:
    """What the turn sent, without the ids a run makes afresh."""
    out = []
    for frame in record.ws_frames:
        payload: Any = frame.payload
        content = payload.get("content") if isinstance(payload, dict) else None
        out.append((frame.kind, content if isinstance(content, str) else ""))
    return out


@pytest.mark.asyncio
async def test_with_no_record_the_turn_sends_and_keeps_what_it_did_before(monkeypatch) -> None:
    with_record, _ = await _turn(("Hi", " you"), "Let me check the config", " file now.")
    monkeypatch.setattr(stream, "open_turn", lambda *_a, **_k: None)
    without, opened = await _turn(("Hi", " you"), "Let me check the config", " file now.")
    assert opened == []
    assert _seen(without) == _seen(with_record)
    assert [r["content"] for r in without.window if r["role"] != "chunk"] == [
        r["content"] for r in with_record.window if r["role"] != "chunk"
    ]


_REFUSED = "I can't help with that."
_ANSWER = "Here is the answer."


def _refusal_hop() -> AcpEvent:
    # kiro-cli's refusal hop (test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl).
    return AcpEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=ModelFallbackNotice("model-a", "model-b", "refused", engine="v2"),
    )


@pytest.mark.asyncio
async def test_a_refusal_hop_leaves_the_refused_text_out_of_the_output() -> None:
    record, opened = await _run(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REFUSED), _refusal_hop()]
        + [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER), _DONE]
    )
    events = _events(opened[0])
    rows = [row["content"] for row in record.rows("assistant")]
    assert rows == [_ANSWER]
    assert _REFUSED in _wire(record)
    assert [i["content"][0]["text"] for i in events[-1]["response"]["output"]] == rows
    done = [e["item"] for e in events if e["type"] == "response.output_item.done"]
    assert [(i["status"], i["content"][0]["text"]) for i in done] == [
        ("incomplete", _REFUSED),
        ("completed", _ANSWER),
    ]


@pytest.mark.asyncio
async def test_refused_text_no_model_answered_after_is_the_output_again() -> None:
    record, opened = await _run(
        [AcpEvent(kind=EVENT_TEXT_CHUNK, text=_REFUSED), _refusal_hop()]
        + [AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_REFUSAL)]
    )
    events = _events(opened[0])
    rows = [row["content"] for row in record.rows("assistant")]
    assert rows == [_REFUSED]
    assert [i["content"][0]["text"] for i in events[-1]["response"]["output"]] == rows


@pytest.mark.asyncio
async def test_restored_refused_text_is_redacted_as_its_saved_row() -> None:
    # A credential split across two refused deltas: each delta alone matches no
    # pattern, so only a whole-text pass removes it.
    from kiro_crew.testing.synthetic_credentials import github_classic

    key = github_classic(seed=41)
    head, tail = key[:6], key[6:]
    record, opened = await _run(
        [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="The token is " + head),
            AcpEvent(kind=EVENT_TEXT_CHUNK, text=tail + " here."),
            _refusal_hop(),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_REFUSAL),
        ]
    )
    events = _events(opened[0])
    rows = [row["content"] for row in record.rows("assistant")]
    output = [i["content"][0]["text"] for i in events[-1]["response"]["output"]]
    assert output == rows
    assert key not in json.dumps(events) and tail not in "".join(output)


@pytest.mark.asyncio
async def test_restoring_refused_text_keeps_the_raw_copy_its_saved_row_needs() -> None:
    # The per-delta pass removes the first piece of the value and leaves its tail;
    # only the flush's whole-text pass over the raw copy removes the tail too.
    from kiro_crew.testing.synthetic_credentials import github_classic

    key = github_classic(seed=41)
    head, tail = key[:30], key[30:]
    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="token=" + head),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text=tail + " is the key."),
        _refusal_hop(),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_REFUSAL),
    ]
    record, opened = await _run(events)
    rows = [row["content"] for row in record.rows("assistant")]
    output = [i["content"][0]["text"] for i in _events(opened[0])[-1]["response"]["output"]]
    assert rows and tail not in rows[0]
    assert output == rows


@pytest.fixture
def framed(monkeypatch) -> None:
    """The harness's ``broadcast_ws`` hands each frame to ``on_frame``, as the real
    one does (``slots_push.broadcast_ws``)."""
    import turn_harness

    from kiro_crew.dashboard import crew_api_chat_events

    real = turn_harness._state_for

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        state = real(*args, **kwargs)
        send = state.broadcast_ws

        def both(kind: str, payload: Any = None) -> int:
            sent = send(kind, payload)
            crew_api_chat_events.on_frame(state, kind, payload)
            return sent

        state.broadcast_ws = both
        return state

    monkeypatch.setattr(turn_harness, "_state_for", wrapped)


def _gated_call() -> list[Any]:
    """A tool call that waits on an approval, its result, then a reply."""
    from kiro_crew.acp.types import EVENT_PERMISSION_REQUEST, EVENT_TOOL_RESULT

    return [
        AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="tc-1",
            title="fs_write",
            tool_kind="edit",
            tool_input='{"path": "notes.txt"}',
        ),
        AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="req-1",
            tool_call_id="tc-1",
            title="fs_write",
            tool_kind="edit",
            tool_input='{"path": "notes.txt"}',
        ),
        AcpEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="tc-1",
            tool_output="written",
            tool_final=True,
            tool_status="completed",
        ),
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
        _DONE,
    ]


@pytest.mark.asyncio
async def test_the_frames_and_the_card_feed_one_call_and_one_approval(framed) -> None:
    record, opened = await _run(_gated_call())
    (turn,) = opened
    tools = [(kind, payload) for kind, payload in turn.parts if kind not in (stream._TEXT,)]
    kinds = [kind for kind, _ in tools if kind in (stream._CALL, stream._ASK, stream._RESULT)]
    assert kinds == [stream._CALL, stream._ASK, stream._RESULT], turn.parts
    call = next(p for k, p in tools if k == stream._CALL)
    ask = next(p for k, p in tools if k == stream._ASK)
    result = next(p for k, p in tools if k == stream._RESULT)
    assert (call["call"], call["title"], call["arguments"]) == (
        "tc-1",
        "fs_write",
        '{"path": "notes.txt"}',
    )
    assert (ask.request_id, ask.server_label, ask.arguments) == (
        "req-1",
        "builtin",
        '{"path": "notes.txt"}',
    )
    # A result with no frame of its own is the row's whole output, so its size is known.
    size = {"output_truncated": False, "output_bytes": 7}
    assert result == {"call": "tc-1", "output": "written", "data": size}
    # No reader and no chat stream: the approval record was never read.
    assert ask.task is None and ask.settled and ask.approval_id is None
    events = _taken(turn)
    assert [i["type"] for i in events[-1]["response"]["output"]] == ["mcp_call", "message"]
    assert _done(events)[0]["status"] == "completed"
    assert record.rows("assistant")


@pytest.mark.asyncio
async def test_a_raising_record_never_changes_a_turn_with_a_tool_call(framed, monkeypatch) -> None:
    calm, _ = await _run(_gated_call())

    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(stream._Turn, "add", boom)
    loud, _ = await _run(_gated_call())
    monkeypatch.setattr(stream, "note_tool_call", boom)
    monkeypatch.setattr(stream, "note_tool_result", boom)
    monkeypatch.setattr(stream, "note_approval", boom)
    louder, _ = await _run(_gated_call())
    assert _seen(loud) == _seen(calm) == _seen(louder)
    assert [(r["role"], r["content"]) for r in louder.window] == [
        (r["role"], r["content"]) for r in calm.window
    ]


@pytest.mark.asyncio
async def test_with_no_record_a_turn_with_a_tool_call_does_what_it_did(framed, monkeypatch) -> None:
    with_record, _ = await _run(_gated_call())
    monkeypatch.setattr(stream, "open_turn", lambda *_a, **_k: None)
    without, opened = await _run(_gated_call())
    assert opened == []
    assert _seen(without) == _seen(with_record)
    assert [(r["role"], r["content"]) for r in without.window if r["role"] != "chunk"] == [
        (r["role"], r["content"]) for r in with_record.window if r["role"] != "chunk"
    ]


@pytest.mark.asyncio
async def test_a_record_that_raises_never_changes_the_turn(monkeypatch) -> None:
    calm, _ = await _turn("Hello", "Done.")

    def boom(*_a, **_k):
        raise RuntimeError("no")

    monkeypatch.setattr(stream._Turn, "add", boom)
    loud, _ = await _turn("Hello", "Done.")
    assert _seen(loud) == _seen(calm)


# ── the route ────────────────────────────────────────────────────────────────


@pytest.fixture
def served(monkeypatch) -> SimpleNamespace:
    """One listed chat, ``CHAT``, in slot ``chat-1``; its listing can be switched off."""
    state = _State()
    seen = SimpleNamespace(state=state, listed=True, finds=0)
    row = {"key": "chat-1", "history_key": "dashboard:chat-1"}
    ctx = SimpleNamespace(is_owner=lambda: (lambda _p: True), shared=False, door_grant="")

    async def _find(found_state: Any, chat: str, _grant: str = ""):
        seen.finds += 1
        if chat != CHAT or not seen.listed:
            return None
        return dict(row), state.slot, ctx

    monkeypatch.setattr(route, "_find", _find)
    monkeypatch.setattr(route, "_still_listed", lambda *_a: seen.listed)
    return seen


def _app(state: Any) -> web.Application:
    @web.middleware
    async def owner(request: web.Request, handler):
        request["app"] = ""
        request["user"] = OWNER
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = state
    app.router.add_get(route.PATH, route.api_chat_stream)
    return app


async def _read(resp) -> list[dict[str, Any]]:
    """The events of one SSE answer, read to its end."""
    body = (await resp.read()).decode()
    events = []
    for frame in body.split("\n\n"):
        data = [line[6:] for line in frame.splitlines() if line.startswith("data: ")]
        if data:
            events.append(json.loads(data[0]))
    return events


async def _first(resp, count: int) -> list[dict[str, Any]]:
    """The first *count* events of a stream still open."""
    events: list[dict[str, Any]] = []
    while len(events) < count:
        line = (
            await await_until(
                asyncio.ensure_future(resp.content.readline()), what="the next stream line"
            )
        ).decode()
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


@pytest.mark.asyncio
async def test_a_reader_mid_turn_gets_it_all_and_one_resuming_gets_the_rest(served) -> None:
    state = served.state
    record = _open(state)
    stream.note_text(state, record.key, "Hello")
    async with TestClient(TestServer(_app(state))) as client:
        whole = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        assert whole.status == 200
        assert whole.headers["Content-Type"].startswith("text/event-stream")
        head = await _first(whole, 5)
        assert head[0]["response"]["id"] == record.response_id
        cursor = head[-1]["sequence_number"]
        stream.note_text(state, record.key, " world")
        stream.cut(state, record.key)
        stream.note_text(state, record.key, "Bye.")
        late = await client.get(
            f"/v1/crew/chats/{CHAT}/stream",
            params={"response_id": record.response_id, "starting_after": str(cursor)},
        )
        await asyncio.sleep(0)
        stream.close_turn(state, record.key, 1, "completed")
        rest = await _read(late)
        tail = await _read(whole)
    assert [e["sequence_number"] for e in head + tail] == list(range(len(head + tail)))
    assert rest == tail
    assert _deltas(head + tail) == "Hello worldBye."
    assert tail[-1]["type"] == "response.completed"
    assert stream.book(state).readers == 0


@pytest.mark.asyncio
async def test_a_chat_turn_past_its_part_bound_keeps_its_reply_and_ends_incomplete(
    served, monkeypatch
) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    state = served.state
    record = _open(state)
    stream.note_text(state, record.key, "Let me look. ")
    _call(state, "call-1")
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        await _first(resp, 2)
        # The second call passes the bound: it alone is left out, and counted.
        _call(state, "call-2")
        stream.note_tool_result(state, record.key, {"tool_call_id": "call-2", "final": True})
        assert stream.running(state, record.key) is record
        # The reply goes on, and so does the result of the call the record holds.
        stream.note_tool_result(
            state, record.key, {"tool_call_id": "call-1", "final": True, "output": "the notes"}
        )
        stream.note_text(state, record.key, "Found it.")
        stream.close_turn(state, record.key, 1, "completed")
        events = await _read(resp)
    assert (record.omitted, record.bounded) == (1, "tool_call_limit")
    assert _deltas(events) == "Let me look. Found it."
    last = events[-1]
    assert last["type"] == "response.incomplete"
    assert (last["response"]["status"], last["response"]["incomplete_details"]) == (
        "incomplete",
        {"reason": "tool_call_limit"},
    )
    output = last["response"]["output"]
    assert [i["type"] for i in output] == ["message", "mcp_call", "message"]
    assert (output[1]["status"], output[1]["output"]) == ("completed", "the notes")
    for event in events:
        _valid(event)


def test_a_record_nobody_watches_keeps_its_text_bound_past_its_part_bound(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 30)
    state = _State()
    record = _open(state)
    _call(state, "call-1")
    _call(state, "call-2")
    assert record.result is None and record.bounded == "tool_call_limit"
    # Past its part bound its reply and results are still charged to its text bound,
    # and past that it ends as before, with the first bound it passed as its reason.
    stream.note_text(state, record.key, "x" * 40)
    assert stream.running(state, record.key) is None
    assert record.result == "incomplete"
    last = _events(record)[-1]
    assert last["response"]["incomplete_details"] == {"reason": "tool_call_limit"}


def test_a_call_past_the_part_bound_never_ends_a_record_nobody_watches(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 60)
    state = _State()
    record = _open(state)
    _call(state, "call-1")
    # The excess call is larger than the text left: it is refused for the count alone,
    # and the record keeps going.
    stream.note_tool_call(state, record.key, {"tool_call_id": "call-2", "tool_name": "x" * 80})
    assert stream.running(state, record.key) is record
    assert (record.full, record.bounded, record.omitted) == (False, "tool_call_limit", 1)
    stream.note_tool_result(state, record.key, _result_frame("call-1"))
    stream.note_text(state, record.key, "after")
    stream.close_turn(state, record.key, 1, "completed")
    assert [kind for kind, _ in record.parts] == ["call", "result", "text"]
    output = _events(record)[-1]["response"]["output"]
    assert [i["type"] for i in output] == ["mcp_call", "message"]
    assert output[0]["output"] == "ok" and output[1]["content"][0]["text"] == "after"


@pytest.mark.asyncio
@pytest.mark.parametrize("excess", ["call", "approval"])
async def test_a_part_past_the_part_bound_leaves_a_watched_records_tool_budget(
    monkeypatch, row_mid, excess
) -> None:
    monkeypatch.setattr(stream, "MAX_PARTS", 1)
    monkeypatch.setattr(stream, "MAX_TOOL_CHARS", 100)
    state = _State()
    slot = _ask_slot(tool_name="t", tool_input="a" * 200)
    state._slots["chat-1"] = state.slot = slot
    record = _watched(state)
    _call(state, "call-1")
    if excess == "call":
        stream.note_tool_call(
            state, record.key, {"tool_call_id": "call-2", "input_preview": "a" * 200}
        )
    else:
        stream.note_approval(state, slot, "r1", _lookup({"request_id": "r1", "id": _APR}))
    # The excess part is refused for the count alone: the tool budget is not full.
    assert (record.tools_full, record.bounded, record.omitted) == (False, "tool_call_limit", 1)
    stream.note_tool_result(state, record.key, _result_frame("call-1", "o" * 50))
    assert record.parts[-1] == ("result", {"call": "call-1", "output": "o" * 50})


@pytest.mark.asyncio
async def test_a_chat_stream_keeps_a_long_title_and_call_id_whole(served) -> None:
    state = served.state
    record = _open(state)
    call, title = "c" * 300, "t" * 300
    stream.note_tool_call(state, record.key, {"tool_call_id": call, "tool": title})
    stream.note_tool_result(state, record.key, {"tool_call_id": call, "final": True})
    stream.note_text(state, record.key, "Done.")
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        await _first(resp, 2)
        stream.close_turn(state, record.key, 1, "completed")
        events = await _read(resp)
    # A record nobody watches keeps its labels and ids as they came.
    assert events[-1]["type"] == "response.completed"
    (item,) = [i for i in events[-1]["response"]["output"] if i["type"] == "mcp_call"]
    assert item["name"] == title
    assert record.bounded is None and record.omitted == 0


@pytest.mark.asyncio
async def test_a_live_reader_gets_the_call_and_the_approval_it_reads(served, row_mid) -> None:
    state = served.state
    record = _open(state)
    stream.note_tool_call(state, record.key, _call_frame(tool_name="fs_write"))
    read = _lookup({"request_id": "r1", "id": _APR})
    stream.note_approval(state, _ask_slot(tool_name="fs_write"), "r1", read)
    async with TestClient(TestServer(_app(state))) as client:
        live = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        # created, in_progress, the call added, the approval added and done
        head = await _first(live, 5)
        assert [e["item"]["type"] for e in head[2:]] == ["mcp_call"] + ["mcp_approval_request"] * 2
        assert head[4]["item"]["id"] == _APR
        stream.note_tool_result(state, record.key, _result_frame(output="written"))
        stream.close_turn(state, record.key, 1, "completed")
        tail = await _read(live)
    assert read.calls == [1]
    assert [e["sequence_number"] for e in head + tail] == list(range(len(head + tail)))
    assert [(e["type"], e["item"]["status"]) for e in tail[:1]] == [
        ("response.output_item.done", "completed")
    ]
    assert [i["type"] for i in tail[-1]["response"]["output"]] == [
        "mcp_call",
        "mcp_approval_request",
    ]


@pytest.mark.asyncio
async def test_two_chats_running_at_once_never_mix(served, monkeypatch) -> None:
    state = served.state
    other = SimpleNamespace(key="chat-2", agent="kirocrew")
    state._slots["chat-2"] = other
    record = _open(state)
    stream.open_turn(state, other, 7)
    stream.note_text(state, "chat-2", "other chat's words")
    stream.note_text(state, record.key, "mine")
    stream.close_turn(state, "chat-2", 7, "completed")
    stream.close_turn(state, record.key, 1, "completed")
    assert _deltas(_events(record)) == "mine"


@pytest.mark.asyncio
async def test_unknown_and_unlisted_are_the_same_404(served, monkeypatch) -> None:
    audits: list[str] = []

    async def _audit(_request, _operation, resources, error=""):
        audits.append(resources)

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_conversations.audit", _audit)
    _open(served.state)
    async with TestClient(TestServer(_app(served.state))) as client:
        unknown = await client.get("/v1/crew/chats/chat_" + "b" * 32 + "/stream")
        served.listed = False
        unlisted = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        bodies = [await unknown.json(), await unlisted.json()]
    assert unknown.status == unlisted.status == 404
    for body in bodies:
        del body["error"]["request_id"]
    assert bodies[0] == bodies[1] and bodies[0]["error"]["code"] == "not_found"
    assert audits == ["found=no", "found=no"]


@pytest.mark.asyncio
async def test_an_idle_chat_is_404_turn_not_running(served) -> None:
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        body = await resp.json()
    assert (resp.status, body["error"]["code"]) == (404, "turn_not_running")


@pytest.mark.asyncio
async def test_a_cursor_of_a_turn_that_ended_is_410_response_ended(served) -> None:
    state = served.state
    record = _open(state)
    stream.note_text(state, record.key, "Hello")
    async with TestClient(TestServer(_app(state))) as client:
        live = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        head = await _first(live, 3)
        response_id = head[0]["response"]["id"]
        stream.close_turn(state, record.key, 1, "completed")
        await _read(live)
        ended = await client.get(
            f"/v1/crew/chats/{CHAT}/stream",
            params={"response_id": response_id, "starting_after": str(len(head) - 1)},
        )
        body = await ended.json()
        idle = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        idle_body = await idle.json()
    assert (ended.status, body["error"]["code"]) == (410, "response_ended")
    assert (idle.status, idle_body["error"]["code"]) == (404, "turn_not_running")


@pytest.mark.asyncio
async def test_a_reset_chat_does_not_serve_the_old_record(served) -> None:
    record = _open(served.state)
    record.history_key = "dashboard:before-reset"
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
    assert resp.status == 404


@pytest.mark.asyncio
async def test_the_first_runs_cursor_never_resumes_a_regenerated_rerun(served) -> None:
    state = served.state
    first = _open(state, turn=1)
    stream.note_text(state, first.key, "a long first reply that ran to many events")
    stream.close_turn(state, first.key, 1, "completed")
    cursor = len(_events(first)) - 2
    rerun = _open(state, turn=1)
    stream.note_text(state, rerun.key, "short")
    async with TestClient(TestServer(_app(state))) as client:
        stale = await client.get(
            f"/v1/crew/chats/{CHAT}/stream",
            params={"response_id": first.response_id, "starting_after": str(cursor)},
        )
        body = await stale.json()
        fresh = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        head = await _first(fresh, 5)
        stream.close_turn(state, rerun.key, 1, "completed")
        head += await _read(fresh)
    assert (stale.status, body["error"]["code"]) == (410, "response_ended")
    assert head[0]["response"]["id"] == rerun.response_id
    assert _deltas(head) == "short"


_BAD = (400, "invalid_request")


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"starting_after": "3"}, _BAD),
        ({"response_id": "resp_nothex", "starting_after": "3"}, _BAD),
        ({"response_id": "resp_" + "c" * 32, "starting_after": "-1"}, _BAD),
        ({"response_id": "resp_" + "c" * 32, "starting_after": "x"}, _BAD),
        # A digit str.isdigit() takes and int() refuses.
        ({"response_id": "resp_" + "c" * 32, "starting_after": "\u00b2"}, _BAD),
        # The cursor is capped at 18 digits: 19 is refused, 18 passes the parse and
        # reaches the response check, which refuses this id as not the running turn.
        ({"response_id": "resp_" + "c" * 32, "starting_after": "9" * 19}, _BAD),
        (
            {"response_id": "resp_" + "c" * 32, "starting_after": "9" * 18},
            (410, "response_ended"),
        ),
    ],
)
@pytest.mark.asyncio
async def test_the_query_is_checked(served, params, expected) -> None:
    _open(served.state)
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream", params=params)
        body = await resp.json()
    assert (resp.status, body["error"]["code"]) == expected


@pytest.mark.asyncio
async def test_past_the_limit_a_stream_is_429(served) -> None:
    _open(served.state)
    stream.book(served.state).readers = route.MAX_STREAMS
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        body = await resp.json()
    assert (resp.status, body["error"]["code"], body["error"]["limit"]) == (
        429,
        "concurrency_limit",
        "chat_streams",
    )
    assert resp.headers["Retry-After"] == "1"


@pytest.mark.asyncio
async def test_a_chat_that_leaves_the_list_ends_its_stream(served, monkeypatch) -> None:
    # A short keepalive makes the stream check its listing soon; the test waits for
    # the stream to close, not for a time.
    sse = route.crew_api_event_sse
    monkeypatch.setattr(sse, "HEARTBEAT_SECS", 0.05)  # flake-ok: the test waits for close
    record = _open(served.state)
    stream.note_text(served.state, record.key, "x")
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        await _first(resp, 5)
        served.listed = False
        rest = await await_until(asyncio.ensure_future(_read(resp)), what="the stream to end")
    assert all(not e["type"].startswith("response.completed") for e in rest)
    assert stream.book(served.state).readers == 0


def _listable(key: str, **fields: Any) -> tuple[dict[str, Any], SimpleNamespace]:
    row = {
        "key": key,
        "history_key": f"dashboard:{key}",
        "agent": "kirocrew",
        "memory_mode": "persistent",
        "app": "",
        **fields,
    }
    slot = SimpleNamespace(
        key=key,
        _pending_memory_mode=None,
        _dashboard_card_exempt=False,
        channel_origin=False,
        linked_session_key="",
        _attribution=None,
    )
    return row, slot


@pytest.mark.asyncio
async def test_the_route_serves_exactly_the_ids_the_chat_list_shows(monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_rows, slot_list_pass

    listed_row, listed_slot = _listable("c1")
    secret_row, secret_slot = _listable("secret", memory_mode="incognito")
    rows = [listed_row, secret_row]
    state = SimpleNamespace(
        owner_id=OWNER,
        _slots={"c1": listed_slot, "secret": secret_slot},
        serialize_slot=lambda slot: dict(listed_row if slot is listed_slot else secret_row),
    )

    async def _shared(_state, **_kw):
        return [dict(r) for r in rows]

    monkeypatch.setattr(slot_list_pass, "shared_slot_list", _shared)
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_instance._instance_id", lambda: "i1")
    monkeypatch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", lambda: [])
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: b"s" * 32)
    key = crew_api_chat_rows.id_key(b"s" * 32)
    listed_id = crew_api_chat_rows.chat_id(key, "dashboard:c1")
    secret_id = crew_api_chat_rows.chat_id(key, "dashboard:secret")

    found = await route._find(state, listed_id)
    assert found is not None and found[0]["key"] == "c1"
    assert await route._find(state, secret_id) is None
    assert await route._find(state, "chat_" + "0" * 32) is None
    record = SimpleNamespace(key="c1", history_key="dashboard:c1")
    assert route._still_listed(state, record, found[2])
    listed_row["memory_mode"] = "incognito"
    assert not route._still_listed(state, record, found[2])


@pytest.mark.asyncio
async def test_a_long_backlog_checks_the_credential_between_frames(served, monkeypatch) -> None:
    # A reader that joins late gets the backlog in one batch; the check still runs
    # between its frames once a keepalive interval has passed.
    ticks = iter(range(0, 10_000, 10))
    monkeypatch.setattr(route.crew_api_event_sse, "clock", lambda: float(next(ticks)))
    checks: list[int] = []

    async def _valid(_request, _needs) -> bool:
        checks.append(1)
        return len(checks) < 2

    monkeypatch.setattr(route.crew_api_event_sse, "credential_still_valid", _valid)
    record = _open(served.state)
    for n in range(20):
        stream.note_text(served.state, record.key, f"word{n} ")
    async with TestClient(TestServer(_app(served.state))) as client:
        resp = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        events = await await_until(asyncio.ensure_future(_read(resp)), what="the stream to end")
    assert len(checks) >= 2
    assert len(events) < len(_events(record, ended=False))
    assert not any(e["type"] == "response.completed" for e in events)


def _mocked(user: str = OWNER) -> web.Request:
    app = web.Application()
    app["state"] = _State()
    request = make_mocked_request("GET", f"/v1/crew/chats/{CHAT}/stream", app=app)
    request["app"] = ""
    request["user"] = user
    return request


@pytest.mark.asyncio
async def test_a_teammate_is_403_owner_only() -> None:
    response = await route.api_chat_stream(_mocked("someone-else"))
    body = json.loads(response.body)
    assert (response.status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_an_app_credential_without_chats_write_is_refused() -> None:
    request = _mocked("app:g1")
    request["app"] = "local-grant:g1"
    request[CREDENTIAL_KEY] = SimpleNamespace(
        grant_id="g1", scopes=frozenset({"chats:list"}), entitlements=frozenset()
    )
    response = await route.api_chat_stream(request)
    assert (response.status, json.loads(response.body)["error"]["code"]) == (403, "owner_only")


def test_the_route_is_one_row_in_every_table() -> None:
    key = ("GET", route.PATH)
    # Served to an app on a turn it started in its own chat (``crew_api_app_chats``).
    assert key in crew_api_auth.APP_SERVED_ROUTES
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[route.PATH] == route.OPERATION
    assert route_access.ROUTES[key].action == route.OPERATION
    op = _PUBLIC["paths"][route.PATH]["get"]
    assert op["x-crew-available-to"] == ["owner", "app"]
    assert op["x-crew-scope"] == "chats:write"
    assert op["x-crew-status"] == "available"
    names = {p.get("name") for p in op["parameters"]}
    assert {"chat_id", "response_id", "starting_after"} <= names


# ── every place a turn starts or streams text, from the source ───────────────


class _Sites(ast.NodeVisitor):
    """``(file, innermost function)`` of the calls *match* accepts in one file."""

    def __init__(self, path: str, match: Any) -> None:
        self.path, self.match = path, match
        self.stack: list[str] = []
        self.found: set[tuple[str, str]] = set()

    def visit_FunctionDef(self, node: Any) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        if self.stack and self.match(node):
            self.found.add((self.path, self.stack[-1]))
        self.generic_visit(node)


def _scan(needle: str, match: Any) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if needle in text:
            sites = _Sites(path.relative_to(SRC).as_posix(), match)
            sites.visit(ast.parse(text))
            found |= sites.found
    return found


def _calls(name: str, owner: str | None = None) -> set[tuple[str, str]]:
    """Every call to *name* under ``src/kiro_crew``; with *owner*, only ``owner.name``."""

    def match(node: ast.Call) -> bool:
        func = node.func
        if owner is not None:
            return (
                isinstance(func, ast.Attribute)
                and func.attr == name
                and isinstance(func.value, ast.Name)
                and func.value.id == owner
            )
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return called == name

    return _scan(name + "(", match)


def _wire_frames(kind: str) -> set[tuple[str, str]]:
    """Every ``broadcast_ws(kind, ...)`` and ``push_wire_frame(kind, ...)`` call."""

    def match(node: ast.Call) -> bool:
        return (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in ("broadcast_ws", "push_wire_frame")
            and bool(node.args)
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == kind
        )

    return _scan(f'"{kind}"', match)


#: Every function that starts a dashboard turn, and what the stream does for it.
#: Each runs ``_run_chat``, whose record opens where its crew-log turn opens, or no
#: record when the turn never opens (refused, expired, a local command).
TURN_STARTS = {
    ("cli.py", "main"): "not a dashboard turn: the CLI's own loop",
    ("dashboard/chat_api/chat_send.py", "_api_chat_send"): "send to an idle chat: opens",
    ("dashboard/chat_regenerate.py", "api_chat_slot_regenerate"): "regenerate: opens, new id",
    ("dashboard/chat_regenerate.py", "_edit_resend_dispatch"): "edit-resend, slot copy: opens",
    ("dashboard/chat_rewind.py", "_rewind_dispatch"): "rewind, slot copy: opens",
    ("dashboard/chat_turn/agent_started.py", "_spawn_agent_turn"): "agent-started: opens",
    ("dashboard/chat_turn/queue_cycle.py", "_run_pending_synthesis"): "subagent synthesis: opens",
    ("dashboard/chat_turn/queue_drain.py", "_start_next_queued_turn"): (
        "queued send, nudge, inject, cron message: opens"
    ),
    ("dashboard/chat_turn/slash_commands.py", "_turn_slash_gate"): "a command's turn: opens",
    ("channel_host/deliver.py", "_start_loop_turn"): "loop job's wake: opens",
    ("dashboard/crew_api_bot_wake.py", "_run_turn"): "Bot wake: opens",
    ("dashboard/crew_api_responses.py", "_run"): "a /v1/responses turn's chat: not listed",
    (
        "dashboard/crew_api_responses.py",
        "_start_nudge",
    ): "a json_schema retry in that chat: not listed",
    ("dashboard/crew_api_schedule_runs.py", "_turn"): "a schedule run's chat: not listed",
    ("dashboard/handlers/taskrunner.py", "api_taskrunner_to_chat"): "task run: opens",
    ("dashboard/mate_welcome.py", "dispatch_hidden_turn"): "welcome turn: opens",
    (
        "dashboard/openai_compat.py",
        "api_completions",
    ): "an OpenAI-compatible turn's chat: not listed",
    ("dashboard/session_deliver.py", "_run_peer_chat"): "peer or subagent delivery: opens",
    (
        "slack/gateway_runtime/nudge_dashboard_fire.py",
        "_run_dashboard_turn",
    ): "monitor nudge: opens",
    ("slack/handler_runtime/inbound.py", "_route_linked_thread"): "a channel chat: not listed",
}


@pytest.mark.asyncio
async def test_a_turn_keeps_the_row_it_opened_at_until_it_ends() -> None:
    from kiro_crew.dashboard.state import row_mid

    seen: list[tuple[Any, ...]] = []
    real = stream.open_turn

    def _spy(state: Any, slot: Any, turn: int, *rest: Any) -> None:
        real(state, slot, turn, *rest)
        last = row_mid(slot.messages[-1]) if slot.messages else ""
        seen.append((stream.turn_start(state, slot.key), turn, last, state, slot.key))

    stream.open_turn = _spy  # type: ignore[assignment]
    try:
        await run_turn(TurnScript(events=[AcpEvent(kind=EVENT_TEXT_CHUNK, text="hello"), _DONE]))
    finally:
        stream.open_turn = real  # type: ignore[assignment]
    ((start, turn, last, state, key),) = seen
    assert start == (turn, last) and last
    # Closed with the turn.
    assert stream.turn_start(state, key) is None


def test_a_record_past_its_text_bound_keeps_its_opening_row(monkeypatch) -> None:
    monkeypatch.setattr(stream, "MAX_TEXT_CHARS", 3)
    state = _State()
    stream.open_turn(state, state.slot, 4, "m-9")
    stream.note_text(state, "chat-1", "longer than three")
    assert stream.running(state, "chat-1") is None
    assert stream.turn_start(state, "chat-1") == (4, "m-9")
    stream.close_turn(state, "chat-1", 3, "completed")
    assert stream.turn_start(state, "chat-1") == (4, "m-9")
    stream.close_turn(state, "chat-1", 4, "completed")
    assert stream.turn_start(state, "chat-1") is None


def test_every_turn_start_is_in_the_table() -> None:
    assert _calls("_run_chat") == set(TURN_STARTS)


#: The scheduler's run of a cron-born tab, which opens, feeds and closes the tab's
#: record itself: the run's own turn opens nowhere in the slot.
CRON_RUN = ("slack/gateway_runtime/cron_turn.py", "_cron_run_single")
CRON_FEED = "slack/gateway_runtime/cron_dispatch.py"


def test_a_record_opens_where_the_crew_log_turn_opens_or_a_cron_run_starts() -> None:
    gate = {("dashboard/chat_turn/turn_dispatch_gates.py", "_turn_dispatch_gates")}
    assert _calls("on_turn_started") == gate
    assert _calls("open_turn", "crew_api_chat_stream") == gate
    assert _calls("open_run", "crew_api_chat_stream") == {CRON_RUN}
    assert _calls("close_turn", "crew_api_chat_stream") == {
        ("dashboard/chat_turn/queue_cycle.py", "_end_turn_tail"),
        CRON_RUN,
    }


#: Every place reply text reaches the ``chat_chunk`` wire or the slot's ``chunk``
#: queue, and whether the stream is fed there.
TEXT_SITES = {
    ("dashboard/chat_turn/stream_chunks.py", "_on_text_chunk"): "fed: note_text",
    ("dashboard/chat_turn/turn_reply_seams.py", "_emit_wire"): "fed: note_text",
    ("dashboard/chat_turn/segment_flush.py", "_give_back_run"): "fed: note_given_back",
    ("dashboard/channel_live.py", "on_text"): "a channel turn's chat: not listed",
}


def test_every_text_site_is_in_the_table() -> None:
    assert _wire_frames("chat_chunk") | _wire_frames("chunk") == set(TEXT_SITES)
    fed = {site for site, verdict in TEXT_SITES.items() if verdict.startswith("fed")}
    owner = "_live_stream"
    # The refused text a refusal hop withdrew, put back at the turn's end,
    # and the wire tail kept without a WebSocket broadcast at a steer or failure.
    restored = {
        ("dashboard/chat_turn/session_events.py", "_restore_refused_text"),
        ("dashboard/chat_turn/turn_reply_seams.py", "_drop_wire_tail"),
    }
    # A cron run's text, where a run held at a cut opens the item after it.
    cron = {(CRON_FEED, "_live")}
    assert _calls("note_text", owner) | _calls("note_given_back", owner) == fed | restored | cron
    # Only the dashboard gives a held run back to the item before the cut.
    assert _calls("note_given_back", owner) == {
        ("dashboard/chat_turn/segment_flush.py", "_give_back_run")
    }
    # A cron run's tool call and continue after a transient error.
    assert _calls("cut", owner) == {
        ("dashboard/chat_turn/segment_flush.py", "_flush_segment"),
        (CRON_FEED, "_live_cut"),
    }


#: Every place a turn drops the live tail (``_drop_wire_tail``), and whether the
#: stream drops its open item there: it does where the turn withdraws the open
#: segment's streamed text from the tab.
WITHDRAW_SITES = {
    ("dashboard/chat_turn/session_events.py", "_on_model_fallback"): "drop: a refusal hop",
    ("dashboard/chat_turn/session_events.py", "_keep_cleared_turns"): "drop: a clear",
    ("dashboard/chat_turn/session_events.py", "_on_agent_switched"): "drop: an agent switch",
    ("dashboard/chat_turn/slash_commands.py", "_turn_compact_command"): (
        "drop: /compact's streamed notice"
    ),
    ("dashboard/chat_turn/session_events.py", "_on_compaction_status"): (
        "none: no chunk purge there, so the tab keeps the rows it streamed"
    ),
    ("dashboard/chat_turn/turn_reply_seams.py", "_persist_partial_reply"): (
        "none: saves the interrupted text, not withdrawn"
    ),
    ("dashboard/chat_turn/turn_reply_seams.py", "_steer_segment_cut"): (
        "none: flushes the segment, which cuts"
    ),
}


def test_every_withdrawal_is_in_the_table() -> None:
    assert _calls("_drop_wire_tail") == set(WITHDRAW_SITES)
    dropped = {site for site, verdict in WITHDRAW_SITES.items() if verdict.startswith("drop")}
    # And a cron run's refusal hop, which withdraws the segment its delivered text cuts.
    assert _calls("drop", "_live_stream") == dropped | {(CRON_FEED, "_on_event")}
