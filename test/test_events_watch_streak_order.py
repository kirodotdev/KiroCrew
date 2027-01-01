"""A gated pull request watch on the Event service starts and ends its failure streaks
as the monitor loop does.

The loop counts a failed cycle only where a turn raised (``turn_failures``) and clears
both streaks only in the landed branch of ``stop_recovery`` (``notify_cycle_landed``). A
row counts by the cause the exception arm left and clears on the mark the landed branch
leaves (``mcp_watch_turns.landed``), in the order of the facts (``next_seq``), over a
restart too. A real ``events.db`` holds the rows, as in ``test_events_watch_turn_limits``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any

import pytest
from test_events_mcp_source import _sent
from test_events_watch_delivery_limits import _red_again, _Refusing
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    _events_started_on,
    _gated_defaults,
    _restart,
    _settled,
    _slot,
    _took,
    _World,
)
from turn_harness import Raise, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.events import pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE
from kiro_crew.events.mcp_watch_rows import next_seq
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

STANDDOWN = pr_watch_gated.FAILED_TURNS_STANDDOWN
#: A landed turn's wait bound short enough that a held write outlasts it.
BOUND = 0.05
#: The real switch reader, kept before the fixtures stand it in.
_EVENTS_ON = mcp_watch_turns._events_on


async def _wake_turn(
    world: _World, row_id: str, *, stop: str = "end_turn", cause: str = "", landed: bool = False
) -> None:
    """One wake of *row_id* runs as a turn that ends with *stop*: *cause* is what its
    exception arm left, and *landed* says it reached the runner's landed branch, which
    runs after the turn marker is retired."""
    _red_again(world)
    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    slot._last_stop_reason, slot._last_turn_cause = stop, cause
    mcp_watch_turns.retired(slot)
    if landed:
        await mcp_watch_turns.landed(slot)
    await _settled()
    await mcp_watch_turns.flush(wait=True)


async def _person_lands(generation: int = 99) -> None:
    slot = _slot(generation=generation)
    await mcp_watch_turns.admitted(slot, {"meta": {}})
    mcp_watch_turns.retired(slot)
    await mcp_watch_turns.landed(slot)
    await mcp_watch_turns.flush(wait=True)


def _streaks(world: _World, row_id: str) -> tuple[int, int]:
    loop = world.loop(row_id)
    return loop.consecutive_failed_cycles, loop.consecutive_start_failures


# -- every way a turn ends --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop", "cause", "landed", "after"),
    [
        pytest.param("end_turn", "", True, (0, 0), id="landed"),
        pytest.param("cancelled", "", True, (0, 0), id="stopped-by-the-person-landed"),
        pytest.param("max_tokens", "", True, (0, 0), id="other-stop-landed-never-counts"),
        pytest.param("end_turn", "", False, (2, 0), id="empty-retry-or-recovery-queued"),
        pytest.param("stale_recover", "", False, (2, 0), id="stall-recovery"),
        pytest.param("cancelled", "", False, (2, 0), id="cancelled-mid-call"),
        pytest.param("", "", False, (2, 0), id="pre-dispatch-fault-or-process-died"),
        pytest.param("", "failed", False, (3, 0), id="died-after-it-started"),
        pytest.param("", "start_failure", False, (2, 1), id="start-failed"),
    ],
)
async def test_each_way_a_wake_turn_ends_counts_as_the_loop_counts_it(
    tmp_path: Path, stop: str, cause: str, landed: bool, after: tuple[int, int]
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(2):
        await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (2, 0)
    await _wake_turn(world, gated, stop=stop, cause=cause, landed=landed)
    assert _streaks(world, gated) == after


@pytest.mark.asyncio
async def test_a_wake_that_keeps_dying_stands_down_at_five(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for n in range(1, STANDDOWN):
        await _wake_turn(world, gated, stop="", cause="failed")
        assert _streaks(world, gated) == (n, 0), "a dying turn clears nothing"
    await _wake_turn(world, gated, stop="", cause="failed")
    assert world.row(gated)["health"] == HEALTH_GONE
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON


@pytest.mark.asyncio
async def test_a_landed_turn_after_four_deaths_keeps_the_watch(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    await _wake_turn(world, gated, stop="max_tokens", landed=True)
    assert world.row(gated)["health"] != HEALTH_GONE, "a landed turn is not the fifth"
    assert _streaks(world, gated) == (0, 0)


def _turn_watched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each slot key the runner hands ``mcp_watch_turns.landed``."""
    told: list[str] = []

    async def landed(slot: Any) -> None:
        told.append(slot.key)

    monkeypatch.setattr(mcp_watch_turns, "landed", landed)
    return told


async def _real_turn(*events: Any) -> tuple[Any, Any]:
    """Run one real dashboard turn whose provider yields *events*; return its record and
    its slot."""
    seen: dict[str, Any] = {}
    record = await run_turn(
        TurnScript(events=events, setup=lambda ctx: seen.update(slot=ctx.slot)),
        slot=SlotSpec(autonudge=True),
    )
    return record, seen["slot"]


def _loop_told(record: Any) -> list[str]:
    return [call.args[0] for call in record.autonudge_calls if call.name == "notify_cycle_landed"]


@pytest.mark.asyncio
async def test_a_real_landed_turn_tells_the_watch_where_it_tells_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real turn that lands tells the watch once, where it tells the loop; a turn that
    raised tells neither."""
    told = _turn_watched(monkeypatch)
    record, slot = await _real_turn(AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply"))
    assert told == _loop_told(record) == [slot.key]

    told.clear()
    record, _ = await _real_turn(Raise(RuntimeError("boom")))
    assert told == _loop_told(record) == []


# -- one predicate for the loop and the row ----------------------------------------------


def _faults() -> list[Any]:
    from types import SimpleNamespace

    from kiro_crew.agent_capabilities import CapabilityError

    return [
        pytest.param(SimpleNamespace(session_start_failed=True), None, "start_failure", id="start"),
        pytest.param(
            SimpleNamespace(structural_terminal=True), None, "structural_terminal", id="structural"
        ),
        pytest.param(
            RuntimeError("pool"), {"code": "memory_unavailable"}, "", id="memory-unavailable"
        ),
        pytest.param(
            CapabilityError("materialization_changed"),
            {"code": "materialization_changed"},
            "",
            id="materialization-changed",
        ),
        pytest.param(SimpleNamespace(usage_limit=True), None, "usage_limit", id="usage-limit"),
        pytest.param(RuntimeError("timeout"), None, "failed", id="died"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "meta", "kind"), _faults())
async def test_the_loop_and_the_row_read_one_predicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Any, meta: Any, kind: str
) -> None:
    """Each case ``_note_cycle_failure`` skips, charges or leaves to its own stop, on both
    paths: the loop's report and a gated row's count."""
    import kiro_crew.autonudge as autonudge
    from kiro_crew.dashboard.chat_turn import recovery

    assert recovery.cycle_failure_kind(exc, meta) == kind
    charged: list[dict[str, Any]] = []

    class _Loops:
        async def notify_cycle_failed(self, slot_key: str, **kw: Any) -> None:
            charged.append(kw)

    monkeypatch.setattr(autonudge, "get_instance", lambda: _Loops())
    await recovery._note_cycle_failure(
        "chat-1", exc, self_wake=True, loop_id="l1", expected_generation=1, err_meta=meta
    )
    loop_charge = {"failed": [False], "usage_limit": [True]}.get(kind, [])
    assert [kw["spent_limit"] for kw in charged] == loop_charge

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause=kind)
    row = world.row(gated)
    stopped = world.stopped[-1].stopped_reason if world.stopped else ""
    if kind == "structural_terminal":
        from kiro_crew.autonudge_service.model import STRUCTURAL_TERMINAL_REASON
        from kiro_crew.events.mcp_watch_rows import CAUSE_STRUCTURAL

        assert CAUSE_STRUCTURAL == STRUCTURAL_TERMINAL_REASON, "the loop's own stop reason"
        assert row["health"] == HEALTH_GONE and stopped == CAUSE_STRUCTURAL, "stops at once"
    elif kind == "usage_limit":
        assert row["health"] == HEALTH_GONE
        assert stopped == pr_watch_gated.CONSECUTIVE_FAILURE_REASON
    else:
        assert row["health"] != HEALTH_GONE
        assert _streaks(world, gated) == {"failed": (1, 0), "start_failure": (0, 1)}.get(
            kind, (0, 0)
        )


# -- the order of the facts ---------------------------------------------------------------


class _LandsWhileSending(_Refusing):
    """The inbox refuses the wake, and a turn lands in the chat while the sender awaits
    its reply under the row's lock."""

    def __init__(self, inner: Any, source: Any) -> None:
        super().__init__(inner)
        self.source, self.land = source, False

    def send(self, *, address: str, event: dict) -> dict:
        if self.land and "watch" in ((event.get("data") or {}).get("payload") or {}):
            self.source.note_landed(ADDRESS, next_seq())
        return super().send(address=address, event=event)


@pytest.mark.asyncio
async def test_a_refusal_after_a_landed_turn_counts_one_not_five(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    refusing = _LandsWhileSending(world.source._events._sender, world.source)
    world.source._events._sender = refusing
    gated = await world.arm_gated()
    for n in range(1, STANDDOWN):
        world.wall[0] += 60
        await world.source.on_page(gated, [], f"c{n}", False)
        await _sent(world.source)
    assert _streaks(world, gated) == (0, STANDDOWN - 1)
    refusing.land = True
    world.wall[0] += 60
    await world.source.on_page(gated, [], "c-last", False)
    await _sent(world.source)
    assert world.row(gated)["health"] != HEALTH_GONE, "the landing came before this refusal"
    assert _streaks(world, gated) == (0, 1)


def _writes_fail(world: _World, *, marks: bool = False) -> list[int]:
    """Make each turn end's write (and with *marks*, each mark's) through the source raise
    until the returned list is emptied."""
    left = [1]
    watch_turn, clear = world.source.watch_turn, world.source.clear_streaks

    async def flaky_end(*args: Any, **kw: Any) -> bool:
        if kw.get("ended") is not None and left[0]:
            raise OSError("the store is busy")
        return await watch_turn(*args, **kw)

    async def flaky_mark(chat: str, mark: int) -> bool:
        if left[0]:
            raise OSError("the store is busy")
        return await clear(chat, mark)

    world.source.watch_turn = flaky_end  # type: ignore[method-assign]
    if marks:
        world.source.clear_streaks = flaky_mark  # type: ignore[method-assign]
    return left


async def _wake_turn_kept(world: _World, row_id: str, cause: str) -> None:
    """A wake turn that ends with *cause*, its end kept (not stored yet)."""
    _red_again(world)
    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    slot._last_stop_reason, slot._last_turn_cause = "", cause
    mcp_watch_turns.retired(slot)
    await mcp_watch_turns.flush(wait=True)


@pytest.mark.asyncio
async def test_a_landing_waits_behind_an_end_whose_write_failed(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    left = _writes_fail(world)
    await _wake_turn_kept(world, gated, "usage_limit")
    assert world.row(gated)["health"] != HEALTH_GONE, "its end is not stored yet"
    await _person_lands()
    assert [list(f) for f in mcp_watch_turns._FACTS[ADDRESS]] == [["end"], ["landed"]]
    left[0] = 0
    await mcp_watch_turns.flush(wait=True)
    assert world.row(gated)["health"] == HEALTH_GONE, "the usage limit still stands it down"
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON
    assert mcp_watch_turns._FACTS == {}


async def _land_fail_land(world: _World, gated: str) -> list[int]:
    """Four deaths stored; then a landing, a death and a landing, none stored yet."""
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (STANDDOWN - 1, 0)
    left = _writes_fail(world, marks=True)
    await _person_lands()
    await _wake_turn_kept(world, gated, "failed")
    await _person_lands(generation=98)
    assert [list(f) for f in mcp_watch_turns._FACTS[ADDRESS]] == [["landed"], ["end"], ["landed"]]
    assert _streaks(world, gated) == (STANDDOWN - 1, 0), "nothing stored yet"
    return left


@pytest.mark.asyncio
async def test_two_landings_around_a_failed_wake_apply_in_order(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    left = await _land_fail_land(world, gated)
    left[0] = 0
    await mcp_watch_turns.flush(wait=True)
    assert world.row(gated)["health"] != HEALTH_GONE, "the death was the first after a landing"
    assert _streaks(world, gated) == (0, 0), "and the second landing cleared it"


@pytest.mark.asyncio
async def test_two_landings_around_a_failed_wake_apply_in_order_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _land_fail_land(world, gated)
    await async_wait_until(lambda: len(world.kept()) == 3)
    kept = world.kept()
    assert ["landed" in record for record in kept] == [True, False, True], "kept in order"
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    await world.source.start()
    await mcp_watch_turns.flush(wait=True)
    assert world.row(gated)["health"] != HEALTH_GONE
    assert _streaks(world, gated) == (0, 0)
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_two_landings_with_no_end_between_are_one(tmp_path: Path) -> None:
    await mcp_watch_turns.landed(_slot(generation=5))
    await mcp_watch_turns.landed(_slot(generation=6))
    assert len(mcp_watch_turns._FACTS[ADDRESS]) == 1


# -- a restart ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_landed_mark_outlives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    for _ in range(STANDDOWN - 1):
        await _wake_turn(world, gated, stop="", cause="failed")
    # The source closes (a restart is under way); a person's turn lands meanwhile.
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    await _person_lands()
    assert {"landed": ADDRESS} in world.kept(), "kept on disk beside the ends"
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    await world.source.start()
    await mcp_watch_turns.flush(wait=True)
    assert _streaks(world, gated) == (0, 0), "the mark is applied at the next bind"
    assert mcp_watch_turns._FACTS == {}
    await _wake_turn(world, gated, stop="", cause="failed")
    assert _streaks(world, gated) == (1, 0), "the next death is the first"


@pytest.mark.asyncio
async def test_a_fact_of_this_process_before_the_first_bind_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    with monkeypatch.context() as quiet:
        # No flush of its own runs while the bind reads the file: only the bind writes it.
        quiet.setattr(mcp_watch_turns, "_flush_soon", lambda attempt=0: None)
        await mcp_watch_turns.landed(_slot(generation=5))  # No source bound: kept in memory only.
    await world.bind()
    await async_wait_until(lambda: world.ends.exists() and {"landed": ADDRESS} in world.kept())


# -- bounded, and for its own conversation -------------------------------------------------


@pytest.mark.asyncio
async def test_no_mark_is_kept_while_mcp_events_are_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _events_started_on(monkeypatch, on=False)
    await _person_lands()
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_a_mark_goes_once_applied_or_when_no_row_wakes_the_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    await _person_lands()
    assert mcp_watch_turns._FACTS == {} and world.source._marks == {}
    assert _streaks(world, gated) == (0, 0)
    monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:other")
    )
    await mcp_watch_turns.landed(_slot(generation=77))
    assert mcp_watch_turns._FACTS == {}, "no live row wakes that conversation: not kept"
    assert world.source._marks == {}


@pytest.mark.asyncio
async def test_a_mark_clears_only_the_conversation_the_turn_ran_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    # The tab switched to another saved conversation before the landed branch ran.
    monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:other")
    )
    await _person_lands()
    assert _streaks(world, gated) == (1, 0)
    assert ADDRESS not in mcp_watch_turns._FACTS


# -- the runner's call never waits or fails ------------------------------------------------


@pytest.mark.asyncio
async def test_landed_returns_at_once_and_a_failed_apply_is_tried_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    clear = world.source.clear_streaks
    failures = [1]

    async def flaky(chat: str, mark: int) -> bool:
        if failures[0]:
            failures[0] -= 1
            raise OSError("the store is busy")
        return await clear(chat, mark)

    world.source.clear_streaks = flaky  # type: ignore[method-assign]
    async with world.source._lock(gated):  # A sender holds the row: landed does not wait.
        with caplog.at_level(logging.WARNING, logger=mcp_watch_turns.__name__):
            await mcp_watch_turns.landed(_slot(generation=99))
    # The row is written before its fact leaves the list: wait for both, not the first.
    await async_wait_until(
        lambda: _streaks(world, gated) == (0, 0) and mcp_watch_turns._FACTS == {}
    )
    assert any("not recorded yet" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_with_no_source_bound_the_mark_is_kept_and_nothing_waits() -> None:
    await mcp_watch_turns.landed(_slot(generation=5))
    assert ADDRESS in mcp_watch_turns._FACTS, "kept for the next flush"


# -- a landing is saved before the turn goes on -----------------------------------------


@pytest.mark.asyncio
async def test_a_landed_turn_returns_with_its_mark_in_the_file(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    gate = asyncio.Event()
    clear = world.source.clear_streaks

    async def held_apply(chat: str, mark: int) -> bool:
        await gate.wait()  # The rows are not written yet: only the file is.
        return await clear(chat, mark)

    world.source.clear_streaks = held_apply  # type: ignore[method-assign]
    await asyncio.wait_for(mcp_watch_turns.landed(_slot(generation=99)), FALLBACK_TIMEOUT_SECS)
    assert {"landed": ADDRESS} in world.kept(), "durable when the turn goes on"
    assert _streaks(world, gated) == (1, 0), "the rows are written after, not waited for"
    gate.set()
    await async_wait_until(lambda: _streaks(world, gated) == (0, 0))


@pytest.mark.asyncio
async def test_a_slow_journal_write_lets_the_turn_go_on_after_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    gate = threading.Event()
    write = mcp_watch_turns._write_ends

    def slow(path: Path, records: list[dict[str, Any]]) -> None:
        gate.wait(FALLBACK_TIMEOUT_SECS)
        write(path, records)

    monkeypatch.setattr(mcp_watch_turns, "_write_ends", slow)
    monkeypatch.setattr(mcp_watch_turns, "LANDED_WRITE_SECS", BOUND)  # flake-ok: tested bound
    with caplog.at_level(logging.WARNING, logger=mcp_watch_turns.__name__):
        await asyncio.wait_for(mcp_watch_turns.landed(_slot(generation=99)), FALLBACK_TIMEOUT_SECS)
    assert any("not saved within" in r.getMessage() for r in caplog.records)
    assert ADDRESS in mcp_watch_turns._FACTS or _streaks(world, gated) == (0, 0), "kept"
    gate.set()
    await async_wait_until(lambda: _streaks(world, gated) == (0, 0))


@pytest.mark.asyncio
async def test_a_failed_journal_write_never_fails_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")

    def broken(path: Path, records: list[dict[str, Any]]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mcp_watch_turns, "_write_ends", broken)
    with caplog.at_level(logging.WARNING, logger=mcp_watch_turns.__name__):
        await asyncio.wait_for(mcp_watch_turns.landed(_slot(generation=99)), FALLBACK_TIMEOUT_SECS)
    assert any("mark was not saved" in r.getMessage() for r in caplog.records)
    await async_wait_until(lambda: _streaks(world, gated) == (0, 0)), "still applied"


# -- the journal is stored before the rows poll at start --------------------------------


@pytest.mark.asyncio
async def test_a_kept_landing_and_usage_limit_end_are_stored_before_polls_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    _red_again(world)
    occurrence = await world.wake_gated(gated, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((gated, occurrence)))
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    await _person_lands()  # A landing ...
    slot._last_stop_reason, slot._last_turn_cause = "", "usage_limit"
    mcp_watch_turns.retired(slot)  # ... then a usage-limit end, both kept.
    await async_wait_until(
        lambda: world.ends.exists() and [("landed" in r) for r in world.kept()] == [True, False]
    )
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()  # The rows are not read yet: both wait.
    assert world.row(gated)["health"] != HEALTH_GONE
    polled: list[str] = []
    poll = world.source._poll
    world.source._poll = lambda holder, row: (polled.append(row["id"]), poll(holder, row))[1]
    await world.source.start()
    assert world.row(gated)["health"] == HEALTH_GONE, "stored before any poll"
    assert world.stopped[-1].stopped_reason == pr_watch_gated.CONSECUTIVE_FAILURE_REASON
    assert gated not in polled
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_a_fact_that_cannot_be_stored_holds_back_only_its_chats_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    _red_again(world)
    occurrence = await world.wake_gated(gated, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((gated, occurrence)))
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    slot._last_stop_reason, slot._last_turn_cause = "", "failed"
    mcp_watch_turns.retired(slot)
    await async_wait_until(lambda: world.ends.exists() and len(world.kept()) == 1)
    _restart(monkeypatch, "second")
    world.source = world.start()
    left = _writes_fail(world)  # Its end cannot be stored at the bind or the start.
    await world.bind()
    sleeps: list[float] = []
    resumed = asyncio.Event()

    async def sleep(secs: float) -> None:
        sleeps.append(secs)
        left[0] = 0  # The store is writable again by the next try.
        resumed.set()

    world.source._sleep = sleep
    await world.source.start()
    assert world.source._journal_held == frozenset({ADDRESS}), "only that chat waits"
    await asyncio.wait_for(resumed.wait(), FALLBACK_TIMEOUT_SECS)
    await async_wait_until(lambda: world.source._journal_held == frozenset())
    assert _streaks(world, gated) == (1, 0), "stored, then its rows resume"


# -- an older flush never takes a newer landing -----------------------------------------


@pytest.mark.asyncio
async def test_a_landing_merged_while_an_older_one_applies_is_still_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    gate, entered = asyncio.Event(), asyncio.Event()
    clear = world.source.clear_streaks
    applied: list[int] = []

    async def slow_first(chat: str, mark: int) -> bool:
        applied.append(mark)
        if len(applied) == 1:
            entered.set()
            await gate.wait()
        return await clear(chat, mark)

    world.source.clear_streaks = slow_first  # type: ignore[method-assign]
    first = asyncio.ensure_future(mcp_watch_turns.landed(_slot(generation=98)))
    await asyncio.wait_for(entered.wait(), FALLBACK_TIMEOUT_SECS)
    with monkeypatch.context() as quiet:
        # Only the older flush walks the list: it reads the queue after the newer landing.
        quiet.setattr(mcp_watch_turns, "_flush_soon", lambda attempt=0: None)
        second = asyncio.ensure_future(mcp_watch_turns.landed(_slot(generation=99)))
        await async_wait_until(lambda: mcp_watch_turns._FACTS[ADDRESS][-1]["landed"] > applied[0])
    # The newer landing is an entry of its own, so the older flush cannot take it away.
    gate.set()
    await asyncio.wait_for(asyncio.gather(first, second), FALLBACK_TIMEOUT_SECS)
    await async_wait_until(lambda: mcp_watch_turns._FACTS == {})
    newer = max(applied)
    assert newer > applied[0], "the newer landing is applied, not taken away"
    assert world.source._cleared[gated] == newer


# -- the switch as the broker reads it --------------------------------------------------


def test_the_switch_is_read_as_the_broker_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.config import live
    from kiro_crew.dashboard import mcp_event_sink

    on = SimpleNamespace(
        mcp_gateway=SimpleNamespace(event_subscriptions=SimpleNamespace(enabled=True))
    )
    monkeypatch.setattr(live, "snapshot", lambda: None)  # None loaded: the boot config holds.
    assert mcp_event_sink._events_switch(SimpleNamespace(_cfg=on)) is True


@pytest.mark.asyncio
async def test_landed_reads_the_switch_given_at_bind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from kiro_crew.config import live

    monkeypatch.setattr(mcp_watch_turns, "_events_on", _EVENTS_ON)  # The real reader.
    on = SimpleNamespace(
        mcp_gateway=SimpleNamespace(event_subscriptions=SimpleNamespace(enabled=True))
    )
    monkeypatch.setattr(live, "snapshot", lambda: on)  # The bare snapshot says on ...
    world = _World(tmp_path)
    # ... the broker's reading says off: that one decides.
    await mcp_watch_turns.bind(world.source, world.ends, None, events_on=lambda: False)
    await mcp_watch_turns.landed(_slot(generation=5))
    assert mcp_watch_turns._FACTS == {}


def _arm_faults() -> list[Any]:
    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.dashboard.chat_runner import _MemoryUnavailable

    return [
        pytest.param(lambda: AcpError("bad request", transient=False), "failed", id="acp-arm"),
        pytest.param(lambda: RuntimeError("boom"), "failed", id="generic-arm"),
        pytest.param(
            lambda: _MemoryUnavailable("memory_unavailable"), "", id="generic-arm-pre-dispatch"
        ),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("fault", "cause"), _arm_faults())
async def test_each_terminal_arm_leaves_the_cause_the_loop_reads(
    fault: Any, cause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real turn that dies in either terminal arm leaves the cause
    ``cycle_failure_kind`` gives for its error and its row's meta: a fault before
    dispatch counts neither way, which only the meta the arm resolved can say."""
    _turn_watched(monkeypatch)
    _, slot = await _real_turn(Raise(fault()))
    assert slot._last_turn_cause == cause


# -- a waiter never cuts a journal write short ----------------------------------------------


def _held_first_write(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Hold the first write of the kept-ends file until the returned event is set."""
    gate, calls = threading.Event(), [0]
    write = mcp_watch_turns._write_ends

    def held(path: Path, records: list[dict[str, Any]]) -> None:
        calls[0] += 1
        if calls[0] == 1:
            gate.wait(FALLBACK_TIMEOUT_SECS)
        write(path, records)

    monkeypatch.setattr(mcp_watch_turns, "_write_ends", held)
    return gate


def _scheduled_flushes(monkeypatch: pytest.MonkeyPatch) -> "list[asyncio.Future[None]]":
    """Keep every flush :func:`mcp_watch_turns._flush_soon` schedules, so a test can wait
    for the very flush a landed turn or an admission left running."""
    futures: "list[asyncio.Future[None]]" = []

    def kept(attempt: int = 0) -> None:
        futures.append(asyncio.ensure_future(mcp_watch_turns.flush(attempt)))

    monkeypatch.setattr(mcp_watch_turns, "_flush_soon", kept)
    return futures


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["timed-out", "cancelled"])
async def test_a_write_the_landed_turn_stops_waiting_for_is_never_overtaken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, stop="", cause="failed")
    gate = _held_first_write(monkeypatch)
    flushes = _scheduled_flushes(monkeypatch)
    monkeypatch.setattr(mcp_watch_turns, "LANDED_WRITE_SECS", BOUND)  # flake-ok: tested bound
    turn = asyncio.ensure_future(mcp_watch_turns.landed(_slot(generation=98)))
    if how == "cancelled":
        await async_wait_until(lambda: not mcp_watch_turns._ENDS_WRITER["task"].done())
        turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    # A newer fact is saved while the first write still runs.
    mcp_watch_turns._FACTS["inbox:other"] = [{"landed": next_seq()}]
    newer = asyncio.ensure_future(mcp_watch_turns._save_ends())
    gate.set()
    await asyncio.wait_for(newer, FALLBACK_TIMEOUT_SECS)
    # The flush the landed turn scheduled, and any it scheduled again, end first.
    while not all(future.done() for future in flushes):
        await asyncio.wait_for(asyncio.gather(*flushes), FALLBACK_TIMEOUT_SECS)
    await asyncio.wait_for(mcp_watch_turns._save_ends(), FALLBACK_TIMEOUT_SECS)
    on_disk = world.kept() if world.ends.exists() else []
    assert on_disk == mcp_watch_turns._ends_now() == mcp_watch_turns._ENDS_WRITER["written"]


# -- held sends are released when the chat's facts are stored ----------------------------


async def _restart_with_a_held_chat(
    world: _World, monkeypatch: pytest.MonkeyPatch, gated: str, *, ended: bool
) -> tuple[list[int], list[str], asyncio.Event]:
    """Keep a death of *gated* unstored over a restart, with a send in its outbox; with
    *ended* the row is stopped first (it owes its last send). Returns the switch that
    makes writes work again, the rows sent, and an event set at the first retry sleep."""
    _red_again(world)
    occurrence = await world.wake_gated(gated, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((gated, occurrence)))
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    slot._last_stop_reason, slot._last_turn_cause = "", "failed"
    mcp_watch_turns.retired(slot)
    await async_wait_until(lambda: world.ends.exists() and len(world.kept()) == 1)
    current = world.row(gated)
    world.source._events.take(
        gated,
        state=current["state"],
        entries=[("w:owed", {"wake": {"occurrence": "owed", "text": "owed"}})],
        health="gone" if ended else None,
    )
    _restart(monkeypatch, "second")
    world.source = world.start()
    left = _writes_fail(world)
    await world.bind()
    sent: list[str] = []
    world.source._send_soon = sent.append  # type: ignore[method-assign,assignment]
    slept = asyncio.Event()

    async def sleep(secs: float) -> None:
        left[0] = 0  # Writable again by the next try.
        slept.set()

    world.source._sleep = sleep
    return left, sent, slept


@pytest.mark.asyncio
async def test_a_stopped_rows_held_send_goes_once_its_chat_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    _, sent, slept = await _restart_with_a_held_chat(world, monkeypatch, gated, ended=True)
    await world.source.start()
    assert world.source._journal_held == frozenset({ADDRESS}) and gated not in sent
    await asyncio.wait_for(slept.wait(), FALLBACK_TIMEOUT_SECS)
    await async_wait_until(lambda: gated in sent), "sent with no live row left to poll"
    assert world.source._journal_held == frozenset()


@pytest.mark.asyncio
async def test_a_row_the_stored_facts_end_still_sends_what_it_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated(max_cycles=1)
    _, sent, slept = await _restart_with_a_held_chat(world, monkeypatch, gated, ended=False)
    await world.source.start()
    assert gated not in sent
    await asyncio.wait_for(slept.wait(), FALLBACK_TIMEOUT_SECS)
    await async_wait_until(lambda: gated in sent)


@pytest.mark.asyncio
async def test_a_held_chat_holds_back_only_its_watch_rows(tmp_path: Path) -> None:
    """An ordinary subscription in the chat keeps no watch state: it polls and sends."""
    from kiro_crew.events.api import SOURCE_WATCH

    world = _World(tmp_path)
    world.source._journal_held = frozenset({ADDRESS})
    watch = {"id": "evs_a", "to": ADDRESS, "source": {"kind": SOURCE_WATCH}}
    event = {"id": "evs_b", "to": ADDRESS, "source": {"kind": "event"}}
    waiting: list[dict[str, Any]] = []
    assert world.source._journal_allows([watch, event], waiting) == [event]
    assert waiting == [watch]
    sent: list[str] = []
    world.source._send_soon = sent.append  # type: ignore[method-assign,assignment]
    world.source._send_or_hold(event)
    world.source._send_or_hold(watch)
    assert sent == ["evs_b"]


@pytest.mark.asyncio
async def test_a_chat_only_a_typed_watch_wakes_keeps_no_mark_and_does_not_wait(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    await world.arm_typed()
    assert world.source.wakes(ADDRESS) is False, "a typed watch has no streak to clear"
    await mcp_watch_turns.landed(_slot(generation=5))
    assert mcp_watch_turns._FACTS == {}


@pytest.mark.asyncio
async def test_no_chat_turn_waits_for_a_held_journal_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the kept-ends file's write held open: a wake turn, a person's turn in the
    watched chat and a turn in an unrelated chat all start; the landed turns wait only
    their bound."""
    from types import SimpleNamespace

    import kiro_crew.scheduling.chat_wakes as chat_wakes

    world = _World(tmp_path)
    await world.bind()
    await world.source.start()
    gated = await world.arm_gated()
    _red_again(world)
    occurrence = await world.wake_gated(gated, after=120)
    gate = _held_first_write(monkeypatch)
    monkeypatch.setattr(mcp_watch_turns, "LANDED_WRITE_SECS", BOUND)  # flake-ok: tested bound
    _scheduled_flushes(monkeypatch)
    mcp_watch_turns._FACTS["inbox:other"] = [{"landed": next_seq()}]
    writer = asyncio.ensure_future(mcp_watch_turns._save_ends())  # Held open from here.
    await async_wait_until(lambda: not mcp_watch_turns._ENDS_WRITER["task"].done())
    bound = 5.0  # Far below the held write's FALLBACK_TIMEOUT_SECS.
    wake = _slot(generation=world.wall[0])
    await asyncio.wait_for(mcp_watch_turns.admitted(wake, _took((gated, occurrence))), bound)
    assert world.row(gated)["state"][FLIGHT].get("chat") == ADDRESS, "its start is stored"
    person = _slot(generation=99)
    await asyncio.wait_for(mcp_watch_turns.admitted(person, {"meta": {}}), bound)
    await asyncio.wait_for(mcp_watch_turns.landed(person), bound)
    with monkeypatch.context() as other:
        other.setattr(chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox="inbox:x"))
        unrelated = _slot(generation=77)
        await asyncio.wait_for(mcp_watch_turns.admitted(unrelated, {"meta": {}}), bound)
        await asyncio.wait_for(mcp_watch_turns.landed(unrelated), bound)
    gate.set()
    await asyncio.wait_for(writer, FALLBACK_TIMEOUT_SECS)
