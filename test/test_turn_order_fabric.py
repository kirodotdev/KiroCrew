"""With the runtime fabric on, many turns people send to one engine go one after another."""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from turn_harness import Do, TurnContext, TurnScript, run_turn

from kiro_crew import engine_heap_fabric, memory_startup, runtime_ownership, turn_timing
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import turn_order_fabric as order
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.runtime_ownership_leases_fabric import BUSY_TURNS, _Entry
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, default_timeout, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_REPLY = (
    AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
)
_HOLD = order.HOLD_SECS


class _Engine:
    """A shared engine process."""

    alive = True

    def is_alive(self) -> bool:
        return self.alive


class _Turn:
    """What the order reads of a turn: a person's, in a chat whose session is open."""

    _turn_priority = StartPriority.FOREGROUND
    _queued_entries: tuple[dict, ...] = ()

    def __init__(self, engine: _Engine | None, name: str = "a", **fields: Any) -> None:
        self.session_key = name
        client = SimpleNamespace(_runtime=engine)
        provider = SimpleNamespace(session_id=f"sess_{name}", _client=client) if engine else None
        self.sessions = SimpleNamespace(get_provider=lambda _key: provider)
        vars(self).update(fields)


@pytest.fixture(autouse=True)
def _no_order_of_another_test(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(order, "_orders", type(order._orders)())


@pytest.fixture
def engine() -> _Engine:
    return _Engine()


def _waiting(engine: _Engine) -> list[str]:
    """The chats whose turns wait for *engine*, the next one first."""
    queue = order._orders[engine].waiting if engine in order._orders else {}
    return [turn.session_key for turn in sorted(queue, key=lambda turn: queue[turn][0])]


class _Burst:
    """Turns on one loop, each prepared as ``_run_chat`` prepares it."""

    def __init__(self, engine: _Engine) -> None:
        self.engine = engine
        self.began: list[str] = []
        self.turns: dict[str, _Turn] = {}
        self.built: dict[str, asyncio.Event] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}

    async def _prepare(self, turn: _Turn) -> None:
        try:
            await order.wait(turn)
            self.began.append(turn.session_key)
            await self.built[turn.session_key].wait()
        finally:
            order.give_back(turn)

    async def arrive(self, *names: str, engine: _Engine | None = None) -> None:
        """Each turn begins, or stands in the queue, before the next one comes."""
        engine = engine or self.engine
        for name in names:
            self.turns[name] = turn = _Turn(engine, name)
            self.built[name] = asyncio.Event()
            self.tasks[name] = asyncio.create_task(self._prepare(turn))
            await async_wait_until(lambda: name in self.began or name in _waiting(engine))

    async def build(self, name: str) -> None:
        """*name*'s prompt is built."""
        self.built[name].set()
        await finished(self.tasks[name], name)

    async def stop(self, name: str) -> None:
        """A Stop ends *name*'s turn."""
        self.tasks[name].cancel()
        with pytest.raises(asyncio.CancelledError):
            await finished(self.tasks[name], name)

    async def go_on(self, count: int) -> list[str]:
        """The turns that began, once *count* have."""
        await async_wait_until(lambda: len(self.began) >= count)
        return self.began

    async def end(self) -> list[str]:
        """Each turn in the order it began, once every one that is left was built."""
        for event in self.built.values():
            event.set()
        await asyncio.wait(self.tasks.values(), timeout=default_timeout())
        return self.began


@pytest.fixture
def burst(engine: _Engine, monkeypatch: pytest.MonkeyPatch) -> _Burst:
    """On an engine that takes no two turns side by side."""
    monkeypatch.setattr(order, "BUSY_TURNS", 1)
    # Longer than any wait below: a turn that goes only at its bound comes too late.
    monkeypatch.setattr(order, "HOLD_SECS", 10 * default_timeout())  # flake-ok: never runs out
    return _Burst(engine)


def _history(monkeypatch: pytest.MonkeyPatch, name: str, mib: float) -> None:
    history = engine_heap_fabric._History(Path(name), size=int(mib * 1024 * 1024 / 2))
    assert history.mib == mib
    monkeypatch.setitem(runtime_ownership.table().heap.histories, f"sess_{name}", history)


def _turns_run(monkeypatch: pytest.MonkeyPatch, *counts: int) -> None:
    """Each of the gateway's engines runs so many turns."""
    runtimes: list[Any] = [SimpleNamespace(_turn_active_sessions=set(range(n))) for n in counts]
    entries = [_Entry(runtime, key=number) for number, runtime in enumerate(runtimes)]
    monkeypatch.setattr(runtime_ownership.table(), "_entries", entries)


def _memory_is_open(monkeypatch: pytest.MonkeyPatch) -> memory_startup.MemoryStartup:
    """In a gateway that has started; its stop closes memory before it ends any turn."""
    memory = memory_startup.MemoryStartup()
    monkeypatch.setattr(memory_startup, "_active", memory)
    assert memory.complete()
    return memory


def _goes_at_once(turn: _Turn) -> bool:
    """Whether *turn* goes on without giving up the loop once."""
    with pytest.raises(StopIteration):
        order.wait(turn).send(None)
    return True


@pytest.mark.asyncio
async def test_a_turn_alone_goes_at_once(engine: _Engine) -> None:
    turn = _Turn(engine)
    assert _goes_at_once(turn)
    assert turn in order._places


@pytest.mark.asyncio
async def test_turns_sent_together_are_prepared_one_after_another(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    ManualClock().install(monkeypatch, order)  # all at one reading of the clock
    await burst.arrive(*"abcd")
    assert burst.began == ["a"]
    await burst.build("a")
    assert await burst.go_on(2) == ["a", "b"]
    assert await burst.end() == ["a", "b", "c", "d"]
    assert _goes_at_once(_Turn(burst.engine, "e"))  # the order is over


@pytest.mark.asyncio
async def test_an_engine_takes_a_few_turns_side_by_side_and_then_one_at_a_time(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", BUSY_TURNS)
    few = [f"few {number}" for number in range(BUSY_TURNS)]
    await burst.arrive(*few, *"abc")
    assert burst.began == few
    for name in few[1:]:
        await burst.build(name)
    await burst.arrive("d")  # goes before none of those that wait
    assert _waiting(burst.engine) == ["a", "b", "c", "d"]
    await burst.build(few[0])
    assert await burst.go_on(BUSY_TURNS + 1) == [*few, "a"]
    assert _waiting(burst.engine) == ["b", "c", "d"]
    assert await burst.end() == [*few, "a", "b", "c", "d"]


@pytest.mark.asyncio
async def test_chats_on_two_engines_do_not_wait_for_each_other(burst: _Burst) -> None:
    await burst.arrive("a")
    await burst.arrive("b", engine=_Engine())
    assert burst.began == ["a", "b"]
    await burst.end()


@pytest.mark.asyncio
async def test_no_turn_waits_for_an_engine_with_less_than_two_thirds_of_the_turns(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 2)
    await burst.arrive(*"abcd")
    await burst.arrive("x", engine=_Engine())
    other = _Engine()
    await burst.arrive("y", engine=other)
    assert _waiting(burst.engine) == ["c", "d"]
    await burst.arrive("z", engine=other)
    assert sorted(await burst.go_on(7)) == ["a", "b", "c", "d", "x", "y", "z"]
    await burst.arrive("e")
    assert burst.began[7:] == ["e"]
    await burst.end()
    await burst.arrive(*"fgh")
    assert _waiting(burst.engine) == ["h"]  # one engine has them all again
    await burst.end()


@pytest.mark.asyncio
async def test_turns_for_an_engine_with_few_go_at_once_beside_an_order(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 2)
    await burst.arrive(*"abcdefgh")
    await burst.arrive(*"xyz", engine=_Engine())
    assert sorted(await burst.go_on(5)) == ["a", "b", "x", "y", "z"]
    assert _waiting(burst.engine) == [*"cdefgh"]
    await burst.end()


@pytest.mark.asyncio
async def test_the_shorter_chat_goes_first(burst: _Burst, monkeypatch: pytest.MonkeyPatch) -> None:
    _history(monkeypatch, "long", 1.0)
    _history(monkeypatch, "middle", 0.5)
    await burst.arrive("first", "long", "middle", "short")
    assert await burst.end() == ["first", "short", "middle", "long"]


@pytest.mark.asyncio
async def test_a_long_chat_lets_shorter_ones_pass_for_a_bounded_time(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, order)
    _history(monkeypatch, "longest", 2.0)
    await burst.arrive("first", "longest")
    clock.advance(order.YIELD_SECS - 1)
    await burst.arrive("before")
    clock.advance(2)
    await burst.arrive("after")
    assert await burst.end() == ["first", "before", "longest", "after"]


@pytest.mark.asyncio
async def test_a_turn_notes_how_long_it_waited(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, order)
    notes: list[dict[str, Any]] = []
    monkeypatch.setattr(turn_timing, "note", lambda **fields: notes.append(fields))
    await burst.arrive("first", "second")
    clock.advance(1.5)
    await burst.end()
    assert notes == [{"turn_order_wait_ms": 1500.0}]


@pytest.mark.asyncio
async def test_a_turn_stopped_in_the_queue_leaves_it_at_once(burst: _Burst) -> None:
    await burst.arrive(*"abc")
    burst.tasks["b"].cancel()
    order.give_back(burst.turns["a"])  # before the stopped one has run again
    assert burst.turns["c"] in order._places
    assert await burst.go_on(2) == ["a", "c"]
    await burst.end()


@pytest.mark.asyncio
async def test_a_stopped_turn_keeps_no_later_one_from_a_free_place(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 2)
    await burst.arrive(*"abc")
    await burst.stop("c")
    await burst.build("b")
    await burst.arrive("d")
    assert burst.began == ["a", "b", "d"]
    await burst.end()


@pytest.mark.asyncio
async def test_a_turn_stopped_in_the_queue_gives_back_no_place_it_never_had(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else its engine counts one turn too few, and prepares two where one is its turn."""
    monkeypatch.setattr(order, "BUSY_TURNS", 2)
    await burst.arrive(*"abcd")
    await burst.stop("c")
    await burst.build("b")
    assert burst.turns["d"] not in order._places and burst.began == ["a", "b"]
    await burst.end()


@pytest.mark.asyncio
async def test_a_stopped_turn_no_longer_counts_for_its_engine(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 2)
    await burst.arrive(*"abcd")
    await burst.stop("c")
    await burst.arrive(*"xy", engine=_Engine())  # the first one has three of five turns now
    assert sorted(await burst.go_on(5)) == ["a", "b", "d", "x", "y"]
    await burst.end()


@pytest.mark.asyncio
async def test_a_turn_stopped_as_it_is_let_in_lets_the_next_one_in(burst: _Burst) -> None:
    await burst.arrive(*"abc")
    order.give_back(burst.turns["a"])
    assert burst.turns["b"] in order._places
    burst.tasks["b"].cancel()  # it was let in and has not run since
    assert await burst.go_on(2) == ["a", "c"]
    await burst.end()


@pytest.mark.asyncio
async def test_the_engine_takes_a_few_side_by_side_again_when_a_turn_overruns_its_time(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 3)
    await burst.arrive(*"abcdefg")
    await burst.build("c")
    order.give_back(burst.turns["a"], order.BUSY_TURNS)  # its time is over
    assert await burst.go_on(5) == ["a", "b", "c", "d", "e"]
    await burst.build("b")
    await burst.build("d")
    assert _waiting(burst.engine) == ["f", "g"]  # one at a time again
    await burst.build("e")
    assert await burst.go_on(6) == ["a", "b", "c", "d", "e", "f"]
    assert _waiting(burst.engine) == ["g"]
    await burst.end()


@pytest.mark.asyncio
async def test_no_order_begins_while_many_other_turns_run(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    _turns_run(monkeypatch, order.OTHER_TURNS, 1)
    await burst.arrive(*"abc")
    assert burst.began == ["a", "b", "c"]
    await burst.end()


@pytest.mark.asyncio
async def test_an_order_begins_beside_a_few_other_turns(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    _turns_run(monkeypatch, order.OTHER_TURNS - 1, 1)
    await burst.arrive(*"abc")
    assert burst.began == ["a"]
    assert await burst.end() == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_an_order_goes_on_when_the_turns_it_let_in_run(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch
) -> None:
    await burst.arrive(*"ab")
    _turns_run(monkeypatch, order.OTHER_TURNS + 1)
    await burst.arrive("c")
    await burst.build("a")
    assert await burst.go_on(2) == ["a", "b"]
    assert _waiting(burst.engine) == ["c"]
    assert await burst.end() == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_the_time_of_a_turn_that_is_prepared_already_ends_nothing(burst: _Burst) -> None:
    await burst.arrive(*"abc")
    await burst.build("a")
    assert await burst.go_on(2) == ["a", "b"]
    order.give_back(burst.turns["a"], BUSY_TURNS)
    assert burst.turns["b"] in order._places
    assert _waiting(burst.engine) == ["c"]
    await burst.end()


@pytest.mark.asyncio
async def test_when_the_engine_dies_every_turn_that_waits_for_it_goes(burst: _Burst) -> None:
    await burst.arrive(*"abcd")
    burst.engine.alive = False
    await burst.build("a")
    assert await burst.go_on(4) == ["a", "b", "c", "d"]
    await burst.arrive(*"ef")  # nor do its other chats wait, whose claims open their sessions
    assert burst.began == ["a", "b", "c", "d", "e", "f"]
    await burst.end()


@pytest.mark.asyncio
async def test_nothing_is_kept_of_an_engine_that_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(order, "HOLD_SECS", 0)

    async def _one_turn() -> None:
        turn = _Turn(_Engine())
        assert _goes_at_once(turn)
        await async_wait_until(lambda: turn not in order._places)
        assert len(order._orders) == 1

    await _one_turn()
    gc.collect()
    assert len(order._orders) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["the gateway stops", "memory failed"])
async def test_a_turn_that_waits_goes_on_while_its_runner_has_an_answer(
    burst: _Burst, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """A stopping gateway answers turns until it closes memory. One whose memory failed tells
    each turn so."""
    memory = _memory_is_open(monkeypatch)
    await burst.arrive(*"ab")
    if fails:
        memory.fail(OSError("disk"))
    else:
        burst.turns["b"].sessions.final_drain_started = True
    await burst.build("a")
    assert await burst.go_on(2) == ["a", "b"]
    await burst.end()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"_turn_priority": StartPriority.BACKGROUND}, id="nobody waits for it"),
        pytest.param({"_queued_entries": ({"content": "hi"},)}, id="it waited in its chat's queue"),
    ],
)
async def test_a_turn_outside_the_order_neither_waits_nor_keeps_others_waiting(
    burst: _Burst, fields: dict[str, Any]
) -> None:
    turn = _Turn(burst.engine, **fields)
    assert _goes_at_once(turn)
    await burst.arrive("a")
    assert burst.began == ["a"]
    assert _goes_at_once(turn)
    await burst.end()


@pytest.mark.asyncio
async def test_a_turn_whose_claim_opens_its_session_does_not_wait() -> None:
    turn = _Turn(None)
    assert _goes_at_once(turn)
    assert turn not in order._places


@pytest.mark.asyncio
async def test_a_person_goes_at_once_beside_thirty_turns_nobody_waits_for(engine: _Engine) -> None:
    for number in range(30):
        assert _goes_at_once(
            _Turn(engine, f"job {number}", _turn_priority=StartPriority.BACKGROUND)
        )
    assert _goes_at_once(_Turn(engine, "person"))


# ── in the chat runner ──────────────────────────────────────────────────────


def _session_is_open(ctx: TurnContext, engine: _Engine) -> None:
    provider: Any = ctx.provider
    provider._client = SimpleNamespace(_runtime=engine)
    ctx.state.sessions.get_provider.side_effect = lambda _key: provider


async def _others_are_prepared(ctx: TurnContext, engine: _Engine) -> None:
    """As many as the engine takes side by side."""
    _session_is_open(ctx, engine)
    for number in range(order.BUSY_TURNS):
        await order.wait(_Turn(engine, f"other {number}"))


def _streamed_at(record: Any) -> list[float]:
    return [call.at for call in record.calls("stream")]


@pytest.mark.asyncio
async def test_a_turn_waits_with_its_session_named_and_its_message_saved(engine: _Engine) -> None:
    seen: list[Any] = []

    async def setup(ctx: TurnContext) -> None:
        await _others_are_prepared(ctx, engine)

        def _look() -> None:
            seen.append(ctx.slot._active_turn_session_key)
            seen.append(chat_runner.turn_rows_on_disk(ctx.slot, unstarted=0))

        asyncio.get_running_loop().call_later(_HOLD / 2, _look)

    record = await run_turn(TurnScript(events=_REPLY, setup=setup))
    # What Stop and the busy scans look for, and what the next start would show.
    assert seen == ["dashboard:chat-1", 1]
    assert _streamed_at(record) == [pytest.approx(_HOLD)]


@pytest.mark.asyncio
async def test_a_turn_that_waits_while_the_gateway_stops_ends_as_cut_and_not_as_failed(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = _memory_is_open(monkeypatch)
    slots: list[Any] = []

    async def setup(ctx: TurnContext) -> None:
        await _others_are_prepared(ctx, engine)
        slots.append(ctx.slot)

        def _gateway_stops() -> None:
            ctx.state.sessions.final_drain_started = True
            memory.stop()

        asyncio.get_running_loop().call_later(_HOLD / 2, _gateway_stops)

    record = await run_turn(TurnScript(events=_REPLY, setup=setup))
    assert _streamed_at(record) == []
    # The next start says that the restart interrupted a turn with this mark and no error row.
    assert slots[0]._turn_in_flight_generation
    assert [row for row in record.window if row["role"] == "error"] == []


@pytest.mark.asyncio
async def test_turns_that_stand_still_hold_the_others_up_for_a_bounded_time(
    engine: _Engine,
) -> None:
    went: list[float] = []

    async def setup(ctx: TurnContext) -> None:
        await _others_are_prepared(ctx, engine)

        async def _stands_still(name: str) -> None:
            await order.wait(_Turn(engine, name))
            went.append(ctx.clock.elapsed())

        names = [f"next {number}" for number in range(order.BUSY_TURNS)]
        ctx.state._background_tasks.update(asyncio.create_task(_stands_still(n)) for n in names)

    record = await run_turn(TurnScript(events=_REPLY, setup=setup))
    assert went == [pytest.approx(_HOLD)] * order.BUSY_TURNS
    assert _streamed_at(record) == [pytest.approx(2 * _HOLD)]


@pytest.mark.asyncio
async def test_a_turn_counts_as_prepared_until_its_prompt_is_built(engine: _Engine) -> None:
    holders: list[Any] = []

    def setup(ctx: TurnContext) -> None:
        _session_is_open(ctx, engine)
        claim = ctx.state.sessions.get_or_create.side_effect

        async def _claim(*args: Any, **kwargs: Any) -> Any:
            holders.append([turn.slot for turn in order._places])
            return await claim(*args, **kwargs)

        ctx.state.sessions.get_or_create.side_effect = _claim

    def streaming(ctx: TurnContext) -> None:
        holders.extend([list(order._places), [ctx.slot], ctx.clock.elapsed()])

    await run_turn(TurnScript(events=(Do(streaming), *_REPLY), setup=setup))
    claimed_by, streamed_by, slot, at = holders
    assert claimed_by == slot
    assert streamed_by == []
    assert at == 0.0  # not because its time had passed


@pytest.mark.asyncio
async def test_a_turn_that_ends_before_its_prompt_lets_the_next_one_in(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(order, "BUSY_TURNS", 1)
    at: dict[str, float] = {}

    def setup(ctx: TurnContext) -> None:
        _session_is_open(ctx, engine)

        async def _next() -> None:
            await order.wait(_Turn(engine, "next"))
            at["next let in"] = ctx.clock.elapsed()

        async def _fails(*_args: Any, **_kwargs: Any) -> Any:
            ctx.state._background_tasks.add(asyncio.create_task(_next()))
            await async_wait_until(lambda: _waiting(engine) == ["next"])
            at["failed"] = ctx.clock.elapsed()
            raise RuntimeError("the engine is gone")

        ctx.state.sessions.get_or_create.side_effect = _fails

    record = await run_turn(TurnScript(events=_REPLY, setup=setup))
    assert _streamed_at(record) == []
    assert at["next let in"] == at["failed"]  # not because its time had passed


@pytest.mark.asyncio
async def test_stop_ends_a_turn_that_waits_for_its_place(engine: _Engine) -> None:
    stopped: list[bool] = []

    async def setup(ctx: TurnContext) -> None:
        await _others_are_prepared(ctx, engine)
        asyncio.get_running_loop().call_later(
            _HOLD / 2,
            lambda: stopped.append(
                turn_stop._cancel_preparing_runner(ctx.slot, ctx.slot._preparing_turn)
            ),
        )

    record = await run_turn(TurnScript(events=_REPLY, setup=setup))
    assert stopped == [True]
    assert record.allocations == [] and _streamed_at(record) == []
    assert record.elapsed == pytest.approx(_HOLD / 2)


@pytest.mark.asyncio
async def test_with_the_switch_off_no_turn_waits(
    engine: _Engine, runtime_fabric_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(order, "wait", lambda _turn: calls.append("wait"))
    monkeypatch.setattr(order, "give_back", lambda _turn: calls.append("give_back"))
    record = await run_turn(
        TurnScript(events=_REPLY, setup=lambda ctx: _session_is_open(ctx, engine))
    )
    assert _streamed_at(record) == [0.0]
    assert calls == []
