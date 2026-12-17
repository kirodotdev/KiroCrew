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
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from jsonschema import Draft202012Validator
from turn_harness import APPROVED, Do, Raise, TurnRecord, TurnScript, run_turn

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
from kiro_crew.dashboard.turn_end_event import RESULTS
from kiro_crew.testing.wait import await_until

OWNER = "U_HOST_OWNER"
CHAT = "chat_" + "a" * 32
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "kiro_crew"
_SPEC = ROOT / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PUBLIC = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))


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


# ── the seams, through the real _run_chat ────────────────────────────────────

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

    def _spy(state: Any, slot: Any, turn: int, start_mid: str = "") -> None:
        real(state, slot, turn, start_mid)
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
    ctx = SimpleNamespace(is_owner=lambda: (lambda _p: True), shared=False)

    async def _find(found_state: Any, chat: str):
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

    async def _valid(_request) -> bool:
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
async def test_an_app_credential_is_refused() -> None:
    request = _mocked("app:g1")
    request["app"] = "local-grant:g1"
    request[CREDENTIAL_KEY] = SimpleNamespace(grant_id="g1")
    response = await route.api_chat_stream(request)
    assert response.status == 403


def test_the_route_is_one_row_in_every_table() -> None:
    key = ("GET", route.PATH)
    assert key not in crew_api_auth.APP_SERVED_ROUTES
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[route.PATH] == route.OPERATION
    assert route_access.ROUTES[key].action == route.OPERATION
    op = _PUBLIC["paths"][route.PATH]["get"]
    assert op["x-crew-available-to"] in ("owner", ["owner"])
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
    ("dashboard/chat_turn/agent_started.py", "_on_agent_turn"): "agent-started: opens",
    ("dashboard/chat_turn/queue_cycle.py", "_run_pending_synthesis"): "subagent synthesis: opens",
    ("dashboard/chat_turn/queue_drain.py", "_start_next_queued_turn"): (
        "queued send, nudge, inject, cron message: opens"
    ),
    ("dashboard/chat_turn/slash_commands.py", "_turn_slash_gate"): "a command's turn: opens",
    ("dashboard/crew_api_bot_wake.py", "_run_turn"): "Bot wake: opens",
    ("dashboard/crew_api_responses.py", "_run"): "a /v1/responses turn's chat: not listed",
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

    def _spy(state: Any, slot: Any, turn: int, start_mid: str = "") -> None:
        real(state, slot, turn, start_mid)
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


def test_a_record_opens_where_the_crew_log_turn_opens_and_nowhere_else() -> None:
    gate = {("dashboard/chat_turn/turn_dispatch_gates.py", "_turn_dispatch_gates")}
    assert _calls("on_turn_started") == gate
    assert _calls("open_turn", "crew_api_chat_stream") == gate
    assert _calls("close_turn", "crew_api_chat_stream") == {
        ("dashboard/chat_turn/queue_cycle.py", "_end_turn_tail")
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
    assert _calls("note_text", owner) | _calls("note_given_back", owner) == fed | restored
    assert _calls("cut", owner) == {("dashboard/chat_turn/segment_flush.py", "_flush_segment")}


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
    assert _calls("drop", "_live_stream") == dropped


# A cron-born tab: the scheduler runs its turns on the tab's ``cron:<id>`` session,
# outside the slot, so no record opens and the stream is 404 turn_not_running while
# the list may say running. A known limit, tracked as a follow-up; not asserted here
# as intended behaviour.
