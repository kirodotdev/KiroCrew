"""Pieces of text that arrive together are read as one frame (``acp.text_join``).

Every test runs one turn loop on virtual time: ``loop.time()`` jumps to the next timer, so
each wait ends at an exact instant and costs nothing. The property test compares what the
loop reads with what a plain queue hands out for the same frames, for seeded random
arrivals, slow readers and cancels.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from session_handle_helpers import bare_session_handle
from turn_harness import VirtualClock, _VirtualTimeLoop

from kiro_crew.acp import text_join
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import AgentTurnQueue, KasJobsFrameQueue
from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SID = "s-1"
#: The wait the turn loop asks for; no test reaches it unless it says so.
_WAIT = FALLBACK_TIMEOUT_SECS
_MARKER = "Tool uses were interrupted, waiting for the next user prompt"
#: How a model sends a long answer: groups of this many pieces, this far apart.
_GROUP = 8
_BETWEEN_PIECES = text_join.JOIN_SECS / 20
_BETWEEN_GROUPS = text_join.JOIN_SECS * 30
_STAMPS = {"promptReceivedAt": 1_000, "firstChunkEmittedAt": 1_900}


def _update(update: dict[str, Any], session: str = _SID) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": session, "update": update}
    )


def _said(
    kind: str, text: str, *, message: str = "m-1", session: str = _SID, **kiro: Any
) -> JsonRpcMessage:
    meta = {"kiro": {"turnId": "t-1", "replayId": f"{message}-say", **kiro}}
    content = {"type": "text", "text": text}
    return _update({"sessionUpdate": kind, "content": content, "_meta": meta}, session)


def _text(text: str, **rest: Any) -> JsonRpcMessage:
    """A piece of the reply, in the shape KAS sends it."""
    return _said("agent_message_chunk", text, **rest)


def _thought(text: str, **rest: Any) -> JsonRpcMessage:
    return _said("agent_thought_chunk", text, **rest)


def _tool(call_id: str = "c-1") -> JsonRpcMessage:
    return _update({"sessionUpdate": "tool_call", "toolCallId": call_id, "title": "ls"})


def _asks(request_id: int = 3) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=request_id, method="session/request_permission", params={"sessionId": _SID}
    )


def _shown(msg: JsonRpcMessage | None) -> str:
    """A frame as the tests compare it: its text, or what it is."""
    if msg is None:
        return "<died>"
    if msg.method is None:
        return f"<answer {msg.id}>"
    if msg.method != METHOD_SESSION_UPDATE:
        return f"<{msg.method}>"
    update = msg.params["update"]
    kind = update["sessionUpdate"]
    if kind == "agent_message_chunk":
        return update["content"]["text"]
    return f"<{kind}{': ' + update['content']['text'] if 'content' in update else ''}>"


def _handle(
    queue: asyncio.Queue[Any] | None = None, backend: str = ACP_BACKEND_KAS, session: str = _SID
) -> Any:
    return bare_session_handle(
        session,
        runtime=AcpRuntime(sandbox_mode="off", acp_backend=backend),
        _queue=SessionFrameQueue() if queue is None else queue,
    )


class _Turn:
    """One turn loop that reads *handle*'s queue and notes what it read, and when.

    It asks for a frame for *wait* seconds and, as the dispatch loop does, asks again.
    """

    def __init__(self, clock: VirtualClock, handle: Any = None, wait: float = _WAIT) -> None:
        self.clock = clock
        self.handle = handle or _handle()
        self.queue = self.handle._queue
        self.wait = wait
        #: The ids of answers another reader of the queue waits for.
        self.awaited: set[int] = set()
        self.read: list[tuple[float, str, int]] = []
        self.task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        join = text_join.begin(self.handle)
        try:
            while True:
                try:
                    msg = await text_join.read(self.queue, self.wait)
                except asyncio.TimeoutError:
                    continue
                if msg is not None and msg.id in self.awaited:
                    # As the dispatch loop does with an answer that is not its own.
                    self.queue.put_nowait(msg)
                    await asyncio.sleep(0)
                    continue
                pieces = 0 if msg is None else msg.pieces
                self.read.append((self.clock.elapsed(), _shown(msg), pieces))
        finally:
            text_join.end(self.handle, join)

    def put(self, *frames: JsonRpcMessage | None) -> None:
        for frame in frames:
            self.queue.put_nowait(frame)

    @property
    def texts(self) -> list[str]:
        return [shown for _at, shown, _pieces in self.read]

    async def stop(self) -> None:
        self.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await self.task


async def _hops(count: int = 5) -> None:
    """Let what is ready run, without moving virtual time."""
    for _ in range(count):
        await asyncio.sleep(0)


def _at(moment: float) -> Any:
    return pytest.approx(moment)


def _on_virtual_time(main: Callable[[VirtualClock], Awaitable[Any]]) -> Any:
    clock = VirtualClock(start=0.0)
    with asyncio.Runner(loop_factory=lambda: _VirtualTimeLoop(clock)) as runner:
        return runner.run(main(clock))


# ── pieces that arrive together are one frame ───────────────────────────────


@pytest.mark.parametrize("size", [_GROUP, 1])
def test_a_model_that_sends_groups_is_read_once_per_group(size: int) -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        started = []
        for group in range(5):
            started.append(clock.elapsed())
            for piece in range(size):
                turn.put(_text(f"{group}.{piece} "))
                await asyncio.sleep(_BETWEEN_PIECES)
            await asyncio.sleep(_BETWEEN_GROUPS)
        assert turn.read == [
            (_at(at + text_join.JOIN_SECS), "".join(f"{n}.{p} " for p in range(size)), size)
            for n, at in enumerate(started)
        ]
        await turn.stop()

    _on_virtual_time(main)


@pytest.mark.parametrize(
    "behind, waits",
    [
        (_tool(), 0.0),
        (_asks(), 0.0),
        (JsonRpcMessage(id=7, result={}), 0.0),
        (None, 0.0),
        # These are text of their own, whose group may still come.
        (_thought("hm"), text_join.JOIN_SECS),
        (_text("x", message="m-2"), text_join.JOIN_SECS),
    ],
    ids=["tool", "permission", "end of the turn", "engine died", "thought", "next message"],
)
def test_any_other_frame_ends_the_wait_and_stays_behind_the_text(
    behind: JsonRpcMessage | None, waits: float
) -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text("a"), _text("b"))
        await asyncio.sleep(text_join.JOIN_SECS / 4)
        assert turn.texts == []
        now = clock.elapsed()
        turn.put(behind)
        await asyncio.sleep(2 * text_join.JOIN_SECS)
        assert [(at, shown) for at, shown, _pieces in turn.read] == [
            (_at(now), "ab"),
            (_at(now + waits), _shown(behind)),
        ]
        await turn.stop()

    _on_virtual_time(main)


def test_text_a_busy_loop_comes_back_to_is_read_at_once() -> None:
    """The wait counts from the first piece's arrival, not from the loop's return."""

    async def main(clock: VirtualClock) -> None:
        handle = _handle()
        join = text_join.begin(handle)
        handle._queue.put_nowait(_text("a"))
        await asyncio.sleep(text_join.JOIN_SECS)
        handle._queue.put_nowait(_text("b"))
        before = clock.elapsed()
        assert _shown(await text_join.read(handle._queue, _WAIT)) == "ab"
        assert clock.elapsed() == before
        # Half of the wait is over when the loop comes back: the other half is left.
        handle._queue.put_nowait(_text("c"))
        await asyncio.sleep(text_join.JOIN_SECS / 2)
        assert _shown(await text_join.read(handle._queue, _WAIT)) == "c"
        assert clock.elapsed() == _at(before + text_join.JOIN_SECS)
        text_join.end(handle, join)

    _on_virtual_time(main)


# ── which pieces are joined ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "other",
    [
        _text("x", message="m-2"),
        _text("x", session="child"),
        _text("x", agentSubtaskId="sub-1"),
        _text("x", ttft=_STAMPS),
        _thought("x"),
        _text(""),
        _text(_MARKER),
    ],
    ids=[
        "next message",
        "child session",
        "sub-agent",
        "stamps on a later piece",
        "thought",
        "empty",
        "marker",
    ],
)
def test_only_pieces_of_one_message_are_joined(other: JsonRpcMessage) -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text("a"), other, _tool())
        await _hops(8)
        assert turn.texts == ["a", _shown(other), "<tool_call>"]
        await turn.stop()

    _on_virtual_time(main)


def test_thoughts_are_joined_as_text_is() -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_thought("one "), _thought("two"), _text("a"), _text("b"))
        await asyncio.sleep(2 * text_join.JOIN_SECS)
        assert [(shown, pieces) for _at, shown, pieces in turn.read] == [
            ("<agent_thought_chunk: one two>", 2),
            ("ab", 2),
        ]
        await turn.stop()

    _on_virtual_time(main)


def test_the_stamps_on_a_turns_first_piece_do_not_part_it_from_its_group() -> None:
    """KAS puts the ``ttft`` times on that piece alone; the joined frame keeps them."""

    async def main(clock: VirtualClock) -> None:
        handle = _handle()
        join = text_join.begin(handle)
        for frame in (_text("a", ttft=_STAMPS), _text("b"), _text("c")):
            handle._queue.put_nowait(frame)
        msg = await text_join.read(handle._queue, _WAIT)
        assert (_shown(msg), msg.pieces) == ("abc", 3)
        assert msg.params["update"]["_meta"]["kiro"]["ttft"] == _STAMPS
        text_join.end(handle, join)

    _on_virtual_time(main)


def test_two_halves_of_the_marker_are_not_joined_into_it() -> None:
    """The marker alone in a piece ends the turn: no joined text may become it."""

    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text(_MARKER[:20]), _text(_MARKER[20:]))
        await asyncio.sleep(2 * text_join.JOIN_SECS)
        assert turn.texts == [_MARKER[:20], _MARKER[20:]]
        await turn.stop()

    _on_virtual_time(main)


def test_joined_text_has_a_bound() -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        piece = "x" * (text_join.MAX_JOINED_CHARS // 2)
        turn.put(_text(piece), _text(piece))
        await _hops()
        assert turn.texts == []
        # One more character does not fit, so it is a frame of its own: the full one is
        # read at once, and the rest is text that waits again.
        turn.put(_text("y"))
        await _hops(8)
        assert turn.read == [(0.0, piece * 2, 2)]
        await asyncio.sleep(text_join.JOIN_SECS)
        assert turn.read[1:] == [(_at(text_join.JOIN_SECS), "y", 1)]
        await turn.stop()

    _on_virtual_time(main)


# ── a wait that ends early loses no text ────────────────────────────────────


def test_a_cancel_comes_before_the_frame_behind_the_text() -> None:
    """A turn that reads on meets its cancel somewhere in what it does after its end."""

    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text("a"))
        await _hops()
        turn.task.cancel()
        turn.put(_tool())
        with pytest.raises(asyncio.CancelledError):
            await turn.task
        assert turn.texts == ["a"]
        assert [_shown(frame) for frame in turn.queue._queue] == ["<tool_call>"]

    _on_virtual_time(main)


@pytest.mark.parametrize("messages", [["closing"], ["closing", "again"]], ids=["once", "twice"])
def test_who_cancels_sees_what_a_plain_queue_shows(
    messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``asyncio.timeout`` and ``TaskGroup`` tell their own cancel by the count."""

    async def main(clock: VirtualClock) -> tuple[Any, ...]:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text("a"))
        await _hops()
        for message in messages:
            turn.task.cancel(message)
        with pytest.raises(asyncio.CancelledError) as caught:
            await turn.task
        return turn.texts, caught.value.args, turn.task.cancelling(), clock.elapsed()

    joined = _on_virtual_time(main)
    monkeypatch.setenv(text_join.TEXT_JOIN_ENV, "0")
    assert joined == _on_virtual_time(main) == (["a"], ("closing",), len(messages), 0.0)


def test_a_cancel_is_met_once_wherever_the_loop_waits_next() -> None:
    """A reader that handles the text with a wait meets it there, and not again."""

    async def main(clock: VirtualClock) -> None:
        handle = _handle()
        met: list[str] = []

        async def turn() -> None:
            join = text_join.begin(handle)
            met.append(_shown(await text_join.read(handle._queue, _WAIT)))
            try:
                await asyncio.sleep(_BETWEEN_GROUPS)
            except asyncio.CancelledError:
                met.append("<cancelled>")
            met.append(_shown(await text_join.read(handle._queue, _WAIT)))
            text_join.end(handle, join)

        task = asyncio.get_running_loop().create_task(turn())
        await _hops()
        handle._queue.put_nowait(_text("a"))
        await _hops()
        task.cancel()
        await _hops()
        handle._queue.put_nowait(_tool())
        await asyncio.wait_for(task, timeout=_WAIT)
        assert met == ["a", "<cancelled>", "<tool_call>"]
        assert clock.elapsed() == 0.0

    _on_virtual_time(main)


def test_a_wait_that_times_out_returns_the_text() -> None:
    async def main(clock: VirtualClock) -> None:
        handle = _handle()
        join = text_join.begin(handle)
        handle._queue.put_nowait(_text("a"))
        short = text_join.JOIN_SECS / 2
        assert _shown(await text_join.read(handle._queue, short)) == "a"
        assert clock.elapsed() == _at(short)
        with pytest.raises(asyncio.TimeoutError):
            await text_join.read(handle._queue, short)
        text_join.end(handle, join)

    _on_virtual_time(main)


# ── other readers of the same queue ─────────────────────────────────────────


@pytest.mark.parametrize("made", [SessionFrameQueue, KasJobsFrameQueue])
def test_a_second_reader_gets_its_answer_and_puts_the_text_back(made: type) -> None:
    """``_wait_for_response`` reads the queue beside a running turn."""

    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock, _handle(made()))
        await _hops()

        async def other() -> JsonRpcMessage:
            kept = []
            while True:
                msg = await asyncio.wait_for(turn.queue.get(), timeout=_WAIT)
                if msg.is_response_for(9):
                    for frame in kept:
                        turn.queue.put_nowait(frame)
                    return msg
                kept.append(msg)

        turn.awaited.add(9)
        beside = asyncio.get_running_loop().create_task(other())
        await _hops()
        turn.put(_text("b"), _text("c"), JsonRpcMessage(id=9, result={}))
        assert (await asyncio.wait_for(beside, timeout=_WAIT)).id == 9
        assert clock.elapsed() == 0.0
        turn.put(_text("d"))
        await asyncio.sleep(2 * text_join.JOIN_SECS)
        assert "".join(turn.texts) == "bcd"
        await turn.stop()

    _on_virtual_time(main)


def test_a_reader_that_outlives_the_turn_still_gets_the_next_frame() -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        beside = asyncio.get_running_loop().create_task(turn.queue.get())
        await _hops()
        await turn.stop()
        assert turn.queue.text is None
        turn.put(_text("late"))
        assert _shown(await asyncio.wait_for(beside, timeout=_WAIT)) == "late"

    _on_virtual_time(main)


def test_a_finished_turn_leaves_no_timer_and_a_plain_queue() -> None:
    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock)
        await _hops()
        turn.put(_text("a"))
        await _hops()
        join = turn.queue.text
        assert join._timer is not None
        await turn.stop()
        assert join._timer is None and turn.queue.text is None
        turn.put(_text("c"), _text("d"))
        assert turn.queue.qsize() == 2

    _on_virtual_time(main)


# ── whose text is joined ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "handle, switch",
    [
        pytest.param(lambda: _handle(backend=ACP_BACKEND_CODEX), "1", id="another harness"),
        pytest.param(lambda: _handle(AgentTurnQueue()), "1", id="a queue of another class"),
        pytest.param(_handle, "0", id="switched off"),
    ],
)
def test_only_a_kas_session_queue_joins(
    handle: Callable[[], Any], switch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(text_join.TEXT_JOIN_ENV, switch)

    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock, handle())
        await _hops()
        turn.put(_text("a"), _text("b"))
        await _hops()
        assert turn.texts == ["a", "b"]
        assert clock.elapsed() == 0.0
        await turn.stop()

    _on_virtual_time(main)


def test_a_loop_inside_another_one_leaves_the_join_to_it() -> None:
    async def main(clock: VirtualClock) -> None:
        handle = _handle()
        outer = text_join.begin(handle)
        inner = text_join.begin(handle)
        assert outer is not None and inner is None
        text_join.end(handle, inner)
        assert handle._queue.text is outer
        text_join.end(handle, outer)
        assert handle._queue.text is None

    _on_virtual_time(main)


# ── the same text in the same order, whatever happens ───────────────────────


def _merged(frames: list[JsonRpcMessage | None]) -> list[tuple[str, int]]:
    """*frames* with the neighbouring pieces of one message as one entry: text, pieces."""
    out: list[tuple[str, int]] = []
    last: Any = None
    for msg in frames:
        said = None
        if msg is not None and msg.method == METHOD_SESSION_UPDATE:
            update = msg.params["update"]
            if "content" in update and msg.params["sessionId"] == _SID:
                said = (update["sessionUpdate"], update["_meta"])
        shown = update["content"]["text"] if said is not None else _shown(msg)
        pieces = 0 if msg is None else msg.pieces
        if said is not None and said == last:
            out[-1] = (out[-1][0] + shown, out[-1][1] + pieces)
        else:
            out.append((shown, pieces))
        last = said
    return out


def _arrivals(rng: random.Random, count: int) -> list[JsonRpcMessage]:
    frames: list[JsonRpcMessage] = []
    message = 1
    for n in range(count):
        kind = rng.choices(
            ["text", "thought", "tool", "ask", "answer", "child", "message"], [40, 6, 2, 1, 1, 1, 1]
        )[0]
        if kind == "message":
            message += 1
            kind = "text"
        frames.append(
            {
                "text": lambda: _text(f"{n}é ", message=f"m-{message}"),
                "thought": lambda: _thought(f"{n}? "),
                "tool": lambda: _tool(f"c-{n}"),
                "ask": lambda: _asks(5000 + n),
                "answer": lambda: JsonRpcMessage(id=1000 + n, result={}),
                "child": lambda: _text("child", session="child"),
            }[kind]()
        )
    return frames


@pytest.mark.parametrize("seed", range(12))
def test_every_order_of_events_reads_the_same_text(seed: int) -> None:
    rng = random.Random(seed)
    sent = _arrivals(rng, 250)

    async def main(clock: VirtualClock) -> tuple[list[JsonRpcMessage | None], list[float]]:
        handle = _handle()
        got: list[JsonRpcMessage | None] = []
        #: When each unread frame arrived, and how long the loop waited with one unread.
        arrived: list[float] = []
        waits: list[float] = []

        async def turn() -> None:
            join = text_join.begin(handle)
            try:
                while not got or got[-1] is not None:
                    began = clock.elapsed()
                    msg = await text_join.read(handle._queue, _WAIT)
                    got.append(msg)
                    if msg is not None:
                        waits.append(clock.elapsed() - max(began, arrived[0]))
                        del arrived[: msg.pieces]
                    if rng.random() < 0.1:  # a slow reader: frames pile up meanwhile
                        await asyncio.sleep(rng.random() * _BETWEEN_GROUPS)
            finally:
                text_join.end(handle, join)

        task = asyncio.get_running_loop().create_task(turn())
        for frame in sent:
            arrived.append(clock.elapsed())
            handle._queue.put_nowait(frame)
            pause = rng.choice([0.0, _BETWEEN_PIECES, _BETWEEN_PIECES, _BETWEEN_GROUPS])
            if pause:
                await asyncio.sleep(pause * rng.random())
        handle._queue.put_nowait(None)
        await asyncio.wait_for(task, timeout=10 * _WAIT)
        return got, waits

    got, waits = _on_virtual_time(main)
    assert _merged(got) == _merged([*sent, None])
    # It did join, and an idle loop never let a frame stand for longer than the limit.
    assert len(got) < len(sent)
    assert max(waits) <= text_join.JOIN_SECS + 1e-9


@pytest.mark.parametrize("seed", range(12))
def test_a_cancel_at_any_moment_loses_no_text(seed: int) -> None:
    """Also with a reader whose own waits run out while text stands in the queue."""
    rng = random.Random(1000 + seed)
    pieces = [_text(f"{n} ") for n in range(40)]

    async def main(clock: VirtualClock) -> None:
        turn = _Turn(clock, wait=rng.choice([_WAIT, text_join.JOIN_SECS / 3]))
        await _hops()
        put = rng.randrange(1, len(pieces))
        for frame in pieces[:put]:
            turn.put(frame)
            await asyncio.sleep(rng.choice([0.0, _BETWEEN_PIECES, _BETWEEN_GROUPS]) * rng.random())
        for _ in range(rng.randint(1, 2)):
            turn.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn.task
        assert "".join(turn.texts) == "".join(_shown(frame) for frame in pieces[:put])

    _on_virtual_time(main)
