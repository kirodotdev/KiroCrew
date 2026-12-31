"""The reply text goes out in the model's order, against every other frame of the turn.

Each text chunk's wire text goes through one queue to the live-stream redactor
(``stream_chunks._send_queued_text``). Every event's arm, every reader of the live-stream
redactor and every end of the turn sends what it holds first, so the text keeps its place
against every other frame: a tool call after a held placeholder, a steer or notice cut
made from another task, a Stop, a thinking chunk, a compaction's start.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import asyncio

import pytest
from turn_harness import Do, Raise, TurnContext, TurnRecord, TurnScript, Wait, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.security import StreamRedactor

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
#: A frame left on the wire at a point of the stream.
_MARK = "stream_text_queue_mark"


def _text(text: str, **fields: bool) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text, **fields)


def _chunks(record: TurnRecord) -> list[str]:
    return [frame.payload["content"] for frame in record.frames("chat_chunk")]


def _wire(record: TurnRecord) -> str:
    return "".join(_chunks(record))


def _timeline(record: TurnRecord, kind: str, role: str = "") -> list[str]:
    """The streamed text before, between and after the *kind* frames (of row *role*)."""
    spans: list[str] = []
    text: list[str] = []
    for frame in record.ws_frames:
        if frame.kind == "chat_chunk":
            text.append(frame.payload["content"])
        elif frame.kind == kind and (not role or frame.payload.get("role") == role):
            spans.append("".join(text))
            text = []
    return [*spans, "".join(text)]


def _chunks_after_done(record: TurnRecord) -> list[str]:
    kinds = [frame.kind for frame in record.ws_frames]
    if "chat_done" not in kinds:
        pytest.fail("the turn sent no chat_done", pytrace=False)
    return [
        frame.payload["content"]
        for frame in record.ws_frames[kinds.index("chat_done") :]
        if frame.kind == "chat_chunk"
    ]


def _one_at_a_time(chunks: list[str]) -> list[str]:
    """The frames the live stream sends for *chunks* when each one arrives alone."""
    redactor = StreamRedactor()
    sent = [redactor.feed(chunk) + redactor.release_sentence_end() for chunk in chunks]
    return [text for text in [*sent, redactor.flush()] if text]


@pytest.mark.asyncio
async def test_a_burst_goes_out_whole_in_order_and_before_the_turn_ends() -> None:
    deltas = ["Step ", "one ", "is ", "done. ", "Step ", "two ", "runs ", "next.\n"] * 25
    record = await run_turn(TurnScript(events=[*map(_text, deltas), _DONE]))

    seqs = [frame.payload["seq"] for frame in record.frames("chat_chunk")]
    assert _wire(record) == "".join(deltas)
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    assert _chunks_after_done(record) == []
    assert [row["content"] for row in record.rows("assistant")] == ["".join(deltas)]


@pytest.mark.asyncio
async def test_paced_chunks_go_out_one_frame_each_when_they_arrive() -> None:
    deltas = ["The ", "build ", "passed. ", "Ship ", "it."]
    events = [step for delta in deltas for step in (_text(delta), Wait(0.01))]
    record = await run_turn(TurnScript(events=[*events, _DONE]))

    frames = record.frames("chat_chunk")
    assert _chunks(record) == _one_at_a_time(deltas) == deltas
    # Each went out at the virtual second its chunk arrived, not with the next one.
    assert [frame.at - frames[0].at for frame in frames] == pytest.approx(
        [0.0, 0.01, 0.02, 0.03, 0.04]
    )


@pytest.mark.parametrize(
    ("event", "kind", "role"),
    [
        pytest.param(
            AcpEvent(kind=EVENT_THINKING_CHUNK, text="Checking the logs. "),
            "chat_thinking",
            "",
            id="a thinking chunk",
        ),
        pytest.param(
            AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
            "chat_message",
            "compacting",
            id="a compaction's start",
        ),
    ],
)
@pytest.mark.asyncio
async def test_text_read_before_another_event_goes_out_before_that_events_frame(
    event: AcpEvent, kind: str, role: str
) -> None:
    burst = ["First ", "part. "]
    record = await run_turn(
        TurnScript(events=[*map(_text, burst), event, _text("Second part."), _DONE])
    )

    assert _timeline(record, kind, role)[0] == "".join(burst)


@pytest.mark.asyncio
async def test_a_held_placeholder_replayed_at_a_tool_call_goes_out_before_the_call() -> None:
    # It opens like the backend's alternation placeholder, so it is held until the
    # tool call shows it is not one; its open fence leaves the call no cut to make.
    held = ["(No assistant response was recorded\n", "```bash\n"]
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_file", tool_kind="read")
    result = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="ok", tool_final=True)
    after = ["ls\n", "```\n", "Done."]
    record = await run_turn(
        TurnScript(events=[*map(_text, held), call, result, *map(_text, after), _DONE])
    )

    assert _timeline(record, "tool_call") == ["".join(held), "".join(after)]


@pytest.mark.asyncio
async def test_a_notice_line_replayed_at_the_next_compaction_goes_out_before_its_card() -> None:
    # A compaction with no end keeps its notice's line when the next one starts: the
    # line is replayed there, and the new compaction's card is sent right after it.
    line = "Compacting conversation\n"
    started = AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started")
    record = await run_turn(
        TurnScript(
            events=[
                _text("Before. "),
                started,
                _text(line, control_notice=True, notice_proven=True),
                started,
                AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
                _text("After."),
                _DONE,
            ]
        )
    )

    assert _timeline(record, "chat_message", "compacting") == ["Before. ", line, "After."]


@pytest.mark.parametrize(
    "cut",
    [
        pytest.param("_steer_segment_cut", id="a steer"),
        pytest.param("_notice_segment_cut", id="a notice row"),
    ],
)
@pytest.mark.asyncio
async def test_a_cut_from_another_task_between_queued_chunks_sends_them_once_before_it(
    cut: str,
) -> None:
    def _cut(ctx: TurnContext) -> None:
        # What a steer or a notice handler does from its own task: cut, then show its row.
        getattr(ctx.slot, cut)()
        ctx.state.broadcast_ws(_MARK, {})

    before = ["Here is ", "the plan. "]
    after = ["Then ", "the rest."]
    record = await run_turn(
        TurnScript(events=[*map(_text, before), Do(_cut), *map(_text, after), _DONE])
    )

    assert _timeline(record, _MARK) == ["".join(before), "".join(after)]
    saved = [row["content"] for row in record.rows("assistant")]
    assert saved == ["".join(before), "".join(after)]
    assert [row for row in record.window if row.get("role") == "chunk"] == []


@pytest.mark.asyncio
async def test_a_run_held_at_a_cut_from_another_task_takes_the_queued_text_with_it() -> None:
    # The redactor withholds "abcdef" from the first loop turn; "ghij" is still queued
    # when the cut comes. The cut reads the run after the queued text reached the
    # redactor, so the whole run is held across it and goes back on its row.
    def _cut(ctx: TurnContext) -> None:
        ctx.slot._notice_segment_cut()
        ctx.state.broadcast_ws(_MARK, {})

    record = await run_turn(
        TurnScript(
            events=[_text("Run: abcdef"), Wait(0), _text("ghij"), Do(_cut), _text(" done."), _DONE]
        )
    )

    assert _timeline(record, _MARK) == ["Run: ", " done."]
    assert [row["content"] for row in record.rows("assistant")] == ["Run: abcdefghij", " done."]


def _stop_pressed(ctx: TurnContext) -> None:
    ctx.slot.task.cancel()


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param([Do(_stop_pressed), Wait(1)], id="a Stop the turn reads at its next wait"),
        pytest.param([Raise(asyncio.CancelledError())], id="a cancel the stream raises at once"),
    ],
)
@pytest.mark.asyncio
async def test_a_stop_after_a_burst_sends_the_burst_and_no_chunk_after_the_turn_ends(
    stop: list,
) -> None:
    burst = ["Working ", "on it "]
    record = await run_turn(
        TurnScript(events=[*map(_text, burst), *stop, _text("never sent"), _DONE])
    )

    assert _wire(record) == "".join(burst)
    assert _chunks_after_done(record) == []
    assert all("never sent" not in str(frame.payload) for frame in record.ws_frames)


@pytest.mark.asyncio
async def test_a_proven_compaction_notice_never_reaches_the_queue_or_a_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[str] = []
    send = chat_runner._send_queued_text

    def _watched_send(turn) -> None:
        queued.extend(turn._wire_queue)
        send(turn)

    monkeypatch.setattr(chat_runner, "_send_queued_text", _watched_send)
    notice = "Compacting..."
    record = await run_turn(
        TurnScript(
            events=[
                _text("Before. "),
                AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
                _text(notice, control_notice=True, notice_proven=True),
                AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
                _text("After."),
                _DONE,
            ]
        )
    )

    assert queued == ["Before. ", "After."]
    assert _timeline(record, "chat_message", "compacting") == ["Before. ", "After."]
    assert all(notice not in str(frame.payload) for frame in record.ws_frames)
