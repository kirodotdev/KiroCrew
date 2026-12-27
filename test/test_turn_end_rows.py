"""Where a turn ended, told by the gateway and by no kind of row.

An ``error`` row is written at many points: some end the turn, some are written while it
goes on, and some before the same work is taken up again. So none says by itself that a
turn ended; ``_mark_turn_end`` does, on the row that was
the newest as the turn ended (``meta.turn_end``), and the page's live cards read that mark
alone (``endsRunTurn``). The tests drive the real turn runner.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import (
    _complete,
    _drive,
    _runner_state,
    _set_stream,
    _slot,
    _state,
)

import kiro_crew
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn.queue_drain import _mark_turn_end, _tell_turn_end
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY, SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.chat_utils_completion import SYNTHESIS_CLEAR
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent


def test_no_writer_marks_its_own_row() -> None:
    """The mark has one writer, so an error row written mid-turn can never carry it."""
    root = Path(kiro_crew.__file__).parent
    said = [p.name for p in root.rglob("*.py") if '"turn_end": True' in p.read_text("utf-8")]
    assert said == ["queue_drain.py"]


def _marked(slot: Any) -> list[int]:
    return [i for i, m in enumerate(slot.messages) if (m.get("meta") or {}).get("turn_end")]


@pytest.mark.asyncio
async def test_a_turn_that_failed_with_no_reply_is_marked_at_its_last_row(tmp_path) -> None:
    state, client = _runner_state(tmp_path)
    slot = _slot()
    client.stream = lambda *_a, **_k: _raising(RuntimeError("the model is gone"))
    await _drive(state, slot)
    (last,) = _marked(slot)
    assert slot.messages[last]["role"] == "error"
    # Only the wire's own "done" row comes after it, which no page draws.
    assert [m["role"] for m in slot.messages[last + 1 :]] == ["done"]


@pytest.mark.asyncio
async def test_an_error_row_written_while_the_turn_goes_on_is_not_marked(tmp_path) -> None:
    """The row of a call the host declined, with the turn's own work after it."""
    state, client = _runner_state(tmp_path)
    slot = _slot()

    async def stream(*_a: Any, **_k: Any):
        meta = {HOST_DECLINE_CAUSE_META_KEY: "policy"}
        slot.append("error", "declined", "msg msg-err", meta=meta)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="I went on without it.")
        yield _complete()

    client.stream = stream
    await _drive(state, slot)
    declined = next(i for i, m in enumerate(slot.messages) if m["role"] == "error")
    assert declined not in _marked(slot)
    assert declined < len(slot.messages) - 1


@pytest.mark.asyncio
async def test_a_lost_connection_is_not_the_end_while_its_own_retry_waits(
    tmp_path, monkeypatch
) -> None:
    state, client = _runner_state(tmp_path)
    slot = _slot()
    client.stream = lambda *_a, **_k: _raising(AcpProcessDied("gone"))
    marks: list[int] = []
    drained = AsyncMock(side_effect=lambda *_a, **_k: marks.append(len(_marked(slot))) or True)
    monkeypatch.setattr(chat_runner, "_hand_off_queue", drained)
    await _drive(state, slot)
    row = slot.messages[-1]
    assert (row["role"], row["meta"]["kind"]) == ("error", "transient_retry")
    assert marks == [0] and _marked(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", [True, False], ids=["a message waits", "the chat goes idle"])
async def test_an_open_page_is_told_only_when_no_chat_done_will_tell_it(tmp_path, waiting) -> None:
    """Through the real runner and drain: the finished turn's reply is patched on open pages
    before the waiting message's own row, and an ordinary turn sends nothing new."""
    state, client = _runner_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    sent: list[tuple[str, dict[str, Any]]] = []
    state.broadcast_ws = lambda kind, data: sent.append((kind, data))
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="All done."), _complete()])
    if waiting:
        slot.queue_append("and the totals")
    await _drive(state, slot)
    reply = next(m for m in slot.messages if m["role"] == "assistant")
    assert reply["meta"]["turn_end"] is True
    told = [
        i
        for i, (kind, data) in enumerate(sent)
        if kind == "chat_message_update" and "turn_end" in (data.get("meta") or {})
    ]
    if not waiting:
        assert told == [] and "chat_done" in [kind for kind, _data in sent]
        return
    assert {sent[i][1]["mid"] for i in told} == {reply["meta"]["mid"]}
    assert min(told) < [kind for kind, _data in sent].index("chat_segment")


def test_a_waiting_messages_row_never_takes_the_mark() -> None:
    """That row goes when the message is sent, and the end of the turn with it."""
    slot = _slot()
    rows = [("assistant", "1"), ("queued", "2")]
    slot.messages.extend({"role": role, "content": "x", "ts": ts} for role, ts in rows)
    _mark_turn_end(slot)
    assert _marked(slot) == [0]


@pytest.mark.asyncio
@pytest.mark.parametrize("follower", ["synthesis", "arrival"])
async def test_a_turn_that_starts_as_the_cycle_ends_tells_open_pages_first(
    tmp_path, monkeypatch, follower
) -> None:
    """The queue was empty when the turn's end was marked: then the sub-agents' synthesis
    starts, or a message arrives while the ``chat_done`` frame is read. Neither sends one."""
    state = _state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    reply = {"role": "assistant", "content": "Done.", "ts": "2", "meta": {"mid": "m1"}}
    slot.messages.append(reply)
    _mark_turn_end(slot)
    sent: list[Any] = []
    state.broadcast_ws = lambda kind, data: sent.append((kind, data.get("meta")))
    told = ("chat_message_update", {"turn_end": True})

    def started(_state: Any, _slot: Any, turn: Any = None) -> Any:
        if turn is not None:
            turn.close()
        sent.append("started")
        return MagicMock(done=lambda: True)

    if follower == "synthesis":
        slot._pending_synthesis = True
        state.subagents = MagicMock()
        clear = AsyncMock(return_value=SYNTHESIS_CLEAR)
        monkeypatch.setattr(chat_runner, "synthesis_fire_verdict", clear)
        monkeypatch.setattr(chat_runner, "_launch_synthesis", started)
    else:

        async def read(*_a: Any, **_k: Any) -> dict[str, Any]:
            slot.queue_append("one more thing")
            return {}

        monkeypatch.setattr(chat_runner, "chat_done_payload", read)
        monkeypatch.setattr(chat_runner, "spawn_guarded_turn", started)
    await chat_runner._finish_queue_cycle(state, slot)
    assert told in sent and sent.index(told) < sent.index("started")
    assert "chat_done" not in [one[0] for one in sent]


@pytest.mark.asyncio
@pytest.mark.parametrize("next_up", ["its recovery", "another message"])
async def test_a_recovery_held_for_a_sign_in_goes_on_with_its_turn(
    tmp_path, monkeypatch, next_up
) -> None:
    """The cycle ends while the recovery waits at the queue's head, and it starts later with
    no turn before it: the row says that the turn ended only when another one takes over."""
    state = _state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    slot.messages.append({"role": "tool", "content": "x", "ts": "2", "meta": {"mid": "m1"}})
    slot.queue_append("continue", kind=SYNTHETIC_RECOVERY_KIND)
    sent: list[Any] = []
    state.broadcast_ws = lambda kind, data: sent.append((kind, data.get("meta")))
    told = ("chat_message_update", {"turn_end": True})
    with monkeypatch.context() as held:
        held.setattr(chat_runner, "_start_next_queued_turn", AsyncMock(return_value=False))
        await chat_runner._finish_queue_cycle(state, slot)
    assert _marked(slot) == [] and told not in sent
    if next_up == "another message":
        slot._queue.clear()
        slot.queue_append("something else")

    def started(_state: Any, _slot: Any, turn: Any = None) -> Any:
        turn.close()
        return MagicMock(done=lambda: True)

    monkeypatch.setattr(chat_runner, "spawn_guarded_turn", started)
    assert await chat_runner._start_next_queued_turn(state, slot)
    goes_on = next_up == "its recovery"
    assert _marked(slot) == ([] if goes_on else [0])
    assert (told in sent) is not goes_on


async def _raising(exc: BaseException):
    raise exc
    yield  # pragma: no cover - makes this an async generator


@pytest.mark.parametrize(
    "row",
    [
        {"role": "tool", "meta": {"mid": "m1"}},
        {"role": "error", "meta": None},
        {"role": "user", "meta": {"queuedEntryId": "q1"}},
        # A footer alone is also on a turn that its own recovery takes up again.
        {"role": "assistant", "meta": {"mid": "m1", "turn_stats": {"credits": 1}}},
    ],
)
def test_the_mark_goes_on_the_newest_row_and_on_open_pages_if_work_follows(row) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    class State:
        def broadcast_ws(self, event: str, data: dict[str, Any]) -> None:
            sent.append((event, data))

        def on_message(self, *_a: Any) -> None: ...

    slot = _slot()
    slot._on_message = State().on_message
    kept = row["meta"]
    slot.messages.extend([{"role": "user", "content": "go", "ts": "1"}, {**row, "ts": "2"}])
    _mark_turn_end(slot)
    assert _marked(slot) == [1]
    assert slot.messages[-1]["meta"] == {**(kept or {}), "turn_end": True}
    # The chat goes idle: ``chat_done`` makes each page read its rows again.
    assert sent == []
    frame = {
        "slot": slot.key,
        "ts": "2",
        "mid": (kept or {}).get("mid") or "",
        "meta": {"turn_end": True},
    }
    # Told also when the row was marked before anyone knew that a turn follows.
    _tell_turn_end(slot)
    assert sent == [("chat_message_update", frame)]
    slot._queue.append({"id": "q1", "text": "next"})
    _mark_turn_end(slot)
    assert sent == [("chat_message_update", frame)] * 2
    assert _marked(slot) == [1]
