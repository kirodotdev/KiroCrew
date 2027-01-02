"""The reply text one loop turn reads goes out as one frame, in the model's order.

The dashboard turn queues the wire text of each chunk its stream loop reads and feeds
what one loop turn queued to the live-stream redactor once
(``stream_chunks._send_queued_text``), so a burst that KAS reads with no wait between
its chunks costs one feed and one ``chat_chunk`` frame. A chunk read after a wait still
goes out on its own, at the moment it arrives. Every event's arm, every reader of the
live-stream redactor and every end of the turn sends the queued text first, so the text
keeps its place against every other frame: a tool call after a held placeholder, a
steer cut made from another task, a Stop. The redactor reads the same characters in the
same order, so the wire never shows a raw secret.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``), except the
corpus differential, which feeds ``StreamRedactor`` the way the queue does.
"""

from __future__ import annotations

import asyncio
import contextvars
import random

import pytest
from redaction_structured_cases import benign_cases, secret_cases
from redaction_verifier_corpus import AMBIGUOUS, BENIGN, LEAKS
from test_answer_before_notice import _SLOT as _NOTICE_SLOT
from test_answer_before_notice import _read as _side_notice
from turn_harness import Do, Raise, TurnContext, TurnRecord, TurnScript, Wait, run_turn

from kiro_crew import redaction_seams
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
from kiro_crew.security import StreamRedactor, redact, redaction_switch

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


def _github_secret_burst() -> tuple[str, str]:
    _name, burst, _expected, _rules = next(
        case for case in secret_cases() if case[0] == "github.classic"
    )
    return burst, burst.removeprefix("token ").removesuffix(" end")


@pytest.mark.asyncio
async def test_a_cut_from_another_context_keeps_the_turns_redaction_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)

    def _cut(ctx: TurnContext) -> None:
        contextvars.Context().run(ctx.slot._steer_segment_cut)

    burst, secret = _github_secret_burst()
    record = await run_turn(TurnScript(events=[_text(burst), Do(_cut), _DONE]))

    assert secret in "".join(_chunks(record))


@pytest.mark.asyncio
async def test_a_cut_from_an_owner_view_keeps_the_turns_redaction_on() -> None:
    def _cut(ctx: TurnContext) -> None:
        with redaction_switch.owner_view():
            ctx.slot._steer_segment_cut()

    burst, secret = _github_secret_burst()
    record = await run_turn(TurnScript(events=[_text(burst), Do(_cut), _DONE]))

    assert secret not in "".join(_chunks(record))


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


def _marked(record: TurnRecord) -> list[tuple[str, bool]]:
    """This turn's saved replies, each with whether it is marked as the answer a side
    notice followed (``answer_before_notice``)."""
    return [
        (row["content"], (row.get("meta") or {}).get("answer_before_notice") is True)
        for row in record.rows("assistant")
        if row["content"] != "earlier answer"
    ]


@pytest.mark.asyncio
async def test_a_burst_before_a_side_notice_goes_out_before_its_marked_row() -> None:
    # The notice's arm sends the queued answer; the report's first chunk then saves the
    # answer as the row the notice followed.
    answer = ["A lighthouse ", "warns ships ", "of rocks."]
    report = ["Step a ", "is done."]
    record = await run_turn(
        TurnScript(events=[*map(_text, answer), _side_notice(), *map(_text, report), _DONE]),
        slot=_NOTICE_SLOT,
    )

    assert _marked(record) == [("".join(answer), True), ("".join(report), False)]
    assert _timeline(record, "chat_message", "assistant") == ["".join(answer), "".join(report), ""]


@pytest.mark.asyncio
async def test_text_queued_after_a_side_notice_goes_out_unmarked_before_a_tool_call() -> None:
    # The report's first chunk clears the mark, and the call saves the report as its own
    # row once its text went out.
    report = ["Let me ", "check the run."]
    call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_file", tool_kind="read")
    result = AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_output="ok", tool_final=True)
    record = await run_turn(
        TurnScript(
            events=[
                _text("Done. "),
                _side_notice(),
                *map(_text, report),
                call,
                result,
                _text("Finished."),
                _DONE,
            ]
        ),
        slot=_NOTICE_SLOT,
    )

    assert _marked(record) == [("Done. ", True), ("".join(report), False), ("Finished.", False)]
    assert _timeline(record, "tool_call") == ["Done. " + "".join(report), "Finished."]
    assert _timeline(record, "chat_message", "assistant")[:2] == ["Done. ", "".join(report)]


@pytest.mark.asyncio
async def test_text_queued_at_a_compaction_after_a_side_notice_is_saved_before_its_notice() -> None:
    # The compaction saves the queued report, unmarked, after its text went out and
    # before the compaction's own row.
    report = ["Step a ", "is done."]
    compacted = AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary")
    record = await run_turn(
        TurnScript(
            events=[
                _text("Done. "),
                _side_notice(),
                *map(_text, report),
                compacted,
                _text("After."),
                _DONE,
            ]
        ),
        slot=_NOTICE_SLOT,
    )

    rows = _marked(record)
    assert rows[:2] == [("Done. ", True), ("".join(report), False)]
    assert rows[-1] == ("After.", False)
    assert _timeline(record, "chat_message", "assistant")[:3] == ["Done. ", "".join(report), ""]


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


# ── the redaction differential ─────────────────────────────────────────────────

#: Every text the shared redaction corpora hold, and the exact secret values a leak holds.
_CORPUS = (
    [(f"secret:{name}", text, []) for name, text, _expected, _rules in secret_cases()]
    + [(f"benign:{name}", text, []) for name, text in benign_cases()]
    + [(iid, text, []) for iid, _cat, text in BENIGN]
    + [(iid, text, list(values)) for iid, _cat, text, values in LEAKS]
    + [(iid, text, []) for iid, _cat, text, _note in AMBIGUOUS]
)


def _in_bursts(chunks: list[str], sizes: list[int]) -> str:
    """The wire for *chunks* read in bursts of *sizes*, each fed once as the queue does."""
    redactor = StreamRedactor()
    out, start = [], 0
    for size in sizes:
        out.append(redactor.feed("".join(chunks[start : start + size])))
        out.append(redactor.release_sentence_end())
        start += size
    return "".join(out) + redactor.flush()


def _groupings(count: int, rng: random.Random) -> list[list[int]]:
    """One burst of everything, then seeded random cuts into two to five bursts."""
    groupings = [[count]]
    for bursts in range(2, 6):
        if count < bursts:
            break
        cuts = sorted(rng.sample(range(1, count), bursts - 1))
        bounds = [0, *cuts, count]
        groupings.append([b - a for a, b in zip(bounds, bounds[1:])])
    return groupings


@pytest.mark.parametrize(("name", "text", "values"), _CORPUS, ids=[n for n, _t, _v in _CORPUS])
def test_a_burst_fed_once_shows_no_raw_secret_and_masks_as_its_chunks_do(
    name: str, text: str, values: list[str]
) -> None:
    """Read in bursts, the stream holds no secret the corpus names, and wherever the
    same chunks one at a time write what one batch pass writes, so do the bursts."""
    expected = redact(text)
    rng = random.Random(name)
    for size in (3, 17):
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
        alone = "".join(_one_at_a_time(chunks))
        for sizes in _groupings(len(chunks), rng):
            merged = _in_bursts(chunks, sizes)
            assert [value for value in values if value in merged] == [], (size, sizes)
            if alone == expected:
                assert merged == expected, (size, sizes)


#: The first leak of each kind the verifier corpus holds.
_FIRST_OF_KIND: dict[str, tuple[str, str, list[str]]] = {}
for _iid, _cat, _leak, _values in LEAKS:
    _FIRST_OF_KIND.setdefault(_cat, (_iid, _leak, list(_values)))
_LEAK_KINDS = list(_FIRST_OF_KIND.values())


@pytest.mark.parametrize(
    ("text", "values"),
    [(text, values) for _iid, text, values in _LEAK_KINDS],
    ids=[iid for iid, _text, _values in _LEAK_KINDS],
)
@pytest.mark.asyncio
async def test_a_leak_streamed_as_a_burst_never_reaches_the_wire(
    text: str, values: list[str]
) -> None:
    chunks = [text[i : i + 7] for i in range(0, len(text), 7)]
    record = await run_turn(TurnScript(events=[*map(_text, chunks), _DONE]))

    assert _wire(record) == _in_bursts(chunks, [len(chunks)])
    sent = [str(frame.payload) for frame in record.ws_frames]
    assert [value for value in values if any(value in frame for frame in sent)] == []
