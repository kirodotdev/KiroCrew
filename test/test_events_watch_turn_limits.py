"""Pull request watches on the Event service keep their wake turns whole.

Each test pins one case where a watch on Event used to stop, double-deliver or miscount: a
turn's end lost by a restart, a wake the inbox delivered again, a turn that took the wakes
of two watches, an approval nobody answered, and a settlement timer meeting a watch armed
again. A real ``events.db`` holds the rows; the turn observer is
``dashboard.mcp_watch_turns`` with the dashboard's turn marker stood in by a plain slot.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_events_mcp_source import DAY, _Holder, _Holders, _Inbox, _sent, _source
from test_events_pr_watch import _event, _monitor
from test_kirocrew_watch_observation import facts
from test_monitor_start_events import RED, _change, _Forge, _loop, _reading, _state
from test_monitor_start_events_review import TWO_RED

from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.events import pr_watch, pr_watch_gated
from kiro_crew.events.api import HEALTH_GONE, SOURCE_WATCH
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.monitoring.models import MonitorActionDisposition, MonitorOutcome, MonitorState
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

SESSION = "dashboard:s1"
ADDRESS = "inbox:chat"
SERVER = "kirocrew-watch"
SLOT = "chat-1"
TYPED_PR = "https://github.com/acme/app/pull/7"
GATED_PR = "https://github.com/acme/widgets/pull/42"
LISTED = [{"name": "pull_request.changed", "delivery": ["poll"], "inputSchema": {}}]
SUCCESS = MonitorActionDisposition.SUCCESS
FAILURE = MonitorActionDisposition.FAILURE


@pytest.fixture(autouse=True)
def _gated_defaults(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No judge lane, no anchor, re-read count or hold start from another test, memory
    admits, and the chat's inbox is :data:`ADDRESS`."""
    import kiro_crew.scheduling.chat_wakes as chat_wakes

    async def none(_host: Any, _loop: Any) -> bool | None:
        return None

    async def admitted() -> bool:
        return True

    _floor_monkeypatch.setattr(pr_watch_gated._RowHost, "_judge_tick_is_quiet", none)
    _floor_monkeypatch.setattr(pr_watch_gated, "_ANCHORS", {})
    _floor_monkeypatch.setattr(pr_watch_gated, "_REREADS", {})
    _floor_monkeypatch.setattr(pr_watch_gated, "_HOLD_STARTS", {})
    _floor_monkeypatch.setattr(pr_watch_gated, "read_admission", admitted)
    _floor_monkeypatch.setattr(
        chat_wakes, "conversation_of", lambda slot: SimpleNamespace(inbox=ADDRESS)
    )
    # No wait between retries: a test waits on the stored fact, not on time.
    _floor_monkeypatch.setattr(
        mcp_watch_turns, "RETRY_SECS", (0.0, 0.0)
    )  # flake-ok: zero retry delays


def _restart(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A new gateway process: its own process id and nothing kept in memory. What is on
    disk (``events.db`` and the kept ends' file) stays."""
    monkeypatch.setattr(pr_watch, "PROCESS", name)
    monkeypatch.setattr(pr_watch_gated, "_PROCESS", name)
    for kept in (
        mcp_watch_turns._RUNNING,
        mcp_watch_turns._KEPT,
        mcp_watch_turns._SOURCE,
        mcp_watch_turns._HELD,
        mcp_watch_turns._ENDS,
        mcp_watch_turns._ENDS_READ,
        mcp_watch_turns._ENDS_WRITER,
        pr_watch_gated._ANCHORS,
        pr_watch_gated._HOLD_STARTS,
    ):
        kept.clear()


class _AnyHolders(_Holders):
    """The holder double, attached for every session."""

    async def attached(self, session_key: str, server: str) -> bool:
        return await super().attached(SESSION, server)

    async def ensure(self, session_key: str, server: str, **kw: Any) -> _Holder:
        return await super().ensure(SESSION, server, **kw)

    async def release(self, session_key: str, server: str, **kw: Any) -> None:
        await super().release(SESSION, server, **kw)

    async def keep(self, session_key: str, server: str) -> None:
        await super().keep(SESSION, server)


class _World:
    """One data home: its ``events.db``, the kept ends' file, a typed and a gated row."""

    def __init__(self, tmp_path: Path, forge: _Forge | None = None) -> None:
        self.tmp_path = tmp_path
        self.ends = tmp_path / mcp_watch_turns.ENDS_FILE
        self.wall = [DAY + 3600.0]
        self.inbox = _Inbox()
        self.holder = _Holder(LISTED)
        self.forge = forge or _Forge(*[_reading(checks=RED)] * 8)
        self.stopped: list[MonitorState] = []
        self.held: list[tuple[str, bool]] = []
        self.made = 0
        self.source = self.start()

    def start(self) -> Any:
        async def told(row: dict[str, Any], monitor: MonitorState) -> None:
            self.stopped.append(monitor)

        async def sleep(secs: float) -> None:
            self.wall[0] += secs

        return _source(
            self.tmp_path,
            self.inbox,
            _AnyHolders({SERVER: self.holder}),
            wall=self.wall,
            sleep=sleep,
            on_watch_stop=told,
            fetch_reading=self.forge,
            turn_running=mcp_watch_turns.holds,
        )

    async def bind(self) -> None:
        await mcp_watch_turns.bind(
            self.source, self.ends, lambda row, held: self.held.append((row["id"], held))
        )

    async def arm_typed(self, interval: int = 60) -> str:
        state = {**pr_watch.new_state(_monitor()), "slot": SLOT}
        return await self._arm({"url": TYPED_PR, "interval_secs": interval}, state)

    async def arm_gated(self, interval: int = 60, **loop: Any) -> str:
        armed = loop.pop("armed", "gw1")
        state = {**_state(**loop), "slot": SLOT}
        state["loop"]["id"] = armed
        state["loop"]["created_ts"] = self.wall[0] - 60  # Armed a minute ago.
        args = {"url": GATED_PR, "start": "current", "interval_secs": interval}
        return await self._arm(args, state)

    async def arm(self, kind: str, interval: int = 60) -> str:
        if kind == "typed":
            return await self.arm_typed(interval)
        return await self.arm_gated(interval, armed=f"gw{interval}")

    async def wake(self, kind: str, row_id: str) -> str:
        return await (self.wake_typed(row_id) if kind == "typed" else self.wake_gated(row_id))

    async def _arm(self, args: dict[str, Any], state: dict[str, Any]) -> str:
        # One watch row per session (``ROWS_PER_MAKER``): each row is another session's.
        self.made += 1
        held = await self.source.subscribe(
            SESSION if self.made == 1 else f"{SESSION}-{self.made}",
            ADDRESS,
            SERVER,
            "pull_request.changed",
            args,
            "",
            kind=SOURCE_WATCH,
            state=state,
        )
        return str(held["id"])

    async def wake_typed(self, row_id: str) -> str:
        await self.source.on_page(row_id, [_event(1, facts(failed=("test",)))], "c1", False)
        await _sent(self.source)
        return self.occurrence(row_id)

    async def wake_gated(self, row_id: str, after: float = 0.0) -> str:
        self.wall[0] += after
        await self.source.on_page(row_id, _change(), f"c{self.wall[0]}", False)
        await _sent(self.source)
        return self.occurrence(row_id)

    def row(self, row_id: str) -> dict[str, Any]:
        found = self.source._events.get(row_id)
        assert found is not None
        return found

    def occurrence(self, row_id: str) -> str:
        return str(self.row(row_id)["state"][FLIGHT]["occurrence"])

    def watch(self, row_id: str) -> MonitorState:
        found = pr_watch.watch_of(self.row(row_id)["state"])
        assert found is not None
        return found

    def loop(self, row_id: str) -> Any:
        return _loop(self.row(row_id)["state"])

    def kept(self) -> Any:
        return json.loads(self.ends.read_text(encoding="utf-8"))["ends"]


def _slot(generation: int = 1, stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        key=SLOT, _last_stop_reason=stop, _billed_usage=None, _turn_in_flight_generation=generation
    )


def _took(*wakes: tuple[str, str]) -> dict[str, Any]:
    ids = [f"evt_{row}_{occurrence}" for row, occurrence in wakes]
    return {"meta": {"inboxDeliveryId": ids[0] if len(ids) == 1 else ids}}


async def _settled() -> None:
    await async_wait_until(
        lambda: not mcp_watch_turns._KEPT and not any(t["busy"] for t in mcp_watch_turns._KEPT)
    )


# -- a turn's end lost by a restart ---------------------------------------------------


@pytest.mark.asyncio
async def test_a_turn_end_a_restart_cut_off_is_replayed_and_counted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    typed, gated = await world.arm_typed(), await world.arm_gated()
    wakes = [(typed, await world.wake_typed(typed)), (gated, await world.wake_gated(gated))]
    slot = _slot()
    await mcp_watch_turns.admitted(slot, _took(*wakes))
    assert world.watch(typed).wake_in_flight and world.loop(gated).cycle_count == 1
    # The source closes (a restart is under way) before the turn's end reaches the rows.
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    slot._last_stop_reason = "error"
    mcp_watch_turns.retired(slot)
    await async_wait_until(lambda: world.ends.exists() and len(world.kept()) == 1)
    saved = world.ends.read_text(encoding="utf-8")
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    assert not world.watch(typed).wake_in_flight and world.watch(typed).agent_turns == 1
    assert world.loop(gated).consecutive_failed_cycles == 1, "the lost failure is counted"
    assert FLIGHT not in world.row(gated)["state"]
    assert world.kept() == [], "stored: the file lets it go"
    # A crash before the file let it go: the same end replays on rows that stored it.
    world.ends.write_text(saved, encoding="utf-8")
    _restart(monkeypatch, "third")
    world.source = world.start()
    await world.bind()
    assert world.watch(typed).agent_turns == 1
    assert world.loop(gated).consecutive_failed_cycles == 1, "the same end counts once"
    assert world.kept() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "written",
    [
        b'{"ends": [{"chat": "inbox:chat", "wakes": [["evs_1"',
        b"\xff\xfe not json",
        b'{"ends": [{"chat": 3}, {"chat": "inbox:chat", "wakes": [], "taken": [], '
        b'"end": ["success", 1, 1], "billed": [0, 0]}, {"chat": "inbox:chat", '
        b'"wakes": [["evs_1", "w1"]], "taken": [], "end": ["not-a-disposition", 1, 1], '
        b'"billed": [0, 0]}]}',
        b'["ends"]',
    ],
)
async def test_a_torn_or_unknown_ends_file_is_passed_over(tmp_path: Path, written: bytes) -> None:
    world = _World(tmp_path)
    world.ends.write_bytes(written)
    await world.bind()
    assert mcp_watch_turns._KEPT == []
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    slot = _slot()
    await mcp_watch_turns.admitted(slot, _took((gated, occurrence)))
    mcp_watch_turns.retired(slot)
    await _settled()
    assert FLIGHT not in world.row(gated)["state"], "the watch's own turns still settle"


@pytest.mark.asyncio
async def test_an_oversized_ends_file_is_passed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_watch_turns, "ENDS_BYTES_MAX", 8)
    world = _World(tmp_path)
    world.ends.write_text(json.dumps({"ends": []}), encoding="utf-8")
    await world.bind()
    assert mcp_watch_turns._KEPT == []


# -- the same wake delivered again ----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["typed", "gated"])
async def test_a_wake_delivered_again_after_a_restart_is_the_same_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    world = _World(tmp_path)
    await world.bind()
    row_id = await (world.arm_typed() if kind == "typed" else world.arm_gated())
    occurrence = await world.wake(kind, row_id)
    await mcp_watch_turns.admitted(_slot(), _took((row_id, occurrence)))
    # The start is stored, then the gateway dies before the chat saved its receipt.
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    # The inbox delivers the same wake again to the same chat: a new turn takes it.
    again = _slot(generation=5)
    await mcp_watch_turns.admitted(again, _took((row_id, occurrence)))
    assert world.row(row_id)["state"][FLIGHT]["process"] == "second", "this process owns it"
    if kind == "typed":
        assert world.watch(row_id).wake_count == 1, "dispatched once"
    else:
        assert world.loop(row_id).cycle_count == 1, "charged once"
    mcp_watch_turns.retired(again)
    await _settled()
    assert FLIGHT not in world.row(row_id)["state"], "the redelivered turn's end counted"
    if kind == "typed":
        assert world.watch(row_id).agent_turns == 1 and not world.watch(row_id).wake_in_flight


@pytest.mark.asyncio
async def test_a_second_turn_of_a_wake_this_process_runs_takes_nothing(tmp_path: Path) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    occurrence = await world.wake_gated(gated)
    first = _slot()
    await mcp_watch_turns.admitted(first, _took((gated, occurrence)))
    # The same wake reaches the chat again while its first turn still runs.
    second = SimpleNamespace(**{**vars(_slot(generation=2)), "key": "chat-1-tab"})
    await mcp_watch_turns.admitted(second, _took((gated, occurrence)))
    assert world.loop(gated).cycle_count == 1, "not charged again"
    mcp_watch_turns.retired(second)
    await _settled()
    assert FLIGHT in world.row(gated)["state"], "the second turn's end is not the first's"
    first._last_stop_reason = "error"
    mcp_watch_turns.retired(first)
    await _settled()
    assert FLIGHT not in world.row(gated)["state"]
    assert world.loop(gated).consecutive_failed_cycles == 1, "the first turn's end counts"


# -- one turn takes the wakes of two watches ------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["", "first", "second"])
@pytest.mark.parametrize("kinds", [("typed", "gated"), ("gated", "typed")])
async def test_a_turn_that_took_two_watches_wakes_settles_both(
    tmp_path: Path, kinds: tuple[str, str], failing: str
) -> None:
    world = _World(tmp_path)
    await world.bind()
    rows = {"typed": await world.arm_typed(), "gated": await world.arm_gated()}
    wakes = [(rows[kind], await world.wake(kind, rows[kind])) for kind in kinds]
    broken = {"first": wakes[0][0], "second": wakes[1][0]}.get(failing, "")
    asked = world.source.watch_turn
    left = [1]

    async def once_broken(row_id: str, *args: Any, **kw: Any) -> bool:
        if row_id == broken and "ended" in kw and left[0]:
            left[0] -= 1
            raise OSError("the store is busy")
        return await asked(row_id, *args, **kw)

    world.source.watch_turn = once_broken  # type: ignore[method-assign]
    slot = _slot()
    await mcp_watch_turns.admitted(slot, _took(*wakes))
    assert world.watch(rows["typed"]).wake_count == 1
    assert world.loop(rows["gated"]).cycle_count == 1
    mcp_watch_turns.retired(slot)
    if broken:
        other = next(row for row, _ in wakes if row != broken)
        await async_wait_until(lambda: FLIGHT not in world.row(other)["state"])
    await _settled()
    for row_id in rows.values():
        assert FLIGHT not in world.row(row_id)["state"], "each watch's end is its own"
    assert world.watch(rows["typed"]).agent_turns == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["typed", "gated"])
async def test_a_turn_that_took_two_wakes_of_one_kind_settles_both(
    tmp_path: Path, kind: str
) -> None:
    world = _World(tmp_path)
    await world.bind()
    rows = [await world.arm(kind, 60), await world.arm(kind, 120)]
    assert rows[0] != rows[1]
    wakes = [(row_id, await world.wake(kind, row_id)) for row_id in rows]
    slot = _slot()
    await mcp_watch_turns.admitted(slot, _took(*wakes))
    mcp_watch_turns.retired(slot)
    await _settled()
    for row_id in rows:
        assert FLIGHT not in world.row(row_id)["state"]
        if kind == "typed":
            assert world.watch(row_id).agent_turns == 1
        else:
            assert world.loop(row_id).cycle_count == 1


# -- an approval nobody answered ------------------------------------------------------


async def _held_world(tmp_path: Path, **loop: Any) -> tuple[_World, str, Any]:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated(**loop)
    occurrence = await world.wake_gated(gated)
    slot = _slot()
    await mcp_watch_turns.admitted(slot, _took((gated, occurrence)))
    mcp_watch_turns.approval_stalled(SLOT)
    await async_wait_until(lambda: pr_watch_gated.is_held(world.row(gated)["state"]))
    return world, gated, slot


@pytest.mark.asyncio
async def test_an_unanswered_approval_holds_the_watch_and_an_answer_resumes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge_service import model
    from kiro_crew.testing.clock import ManualClock

    # The budget's clocks: the wall its first anchor reads, and the awake clock.
    clock = ManualClock(DAY + 3600.0)
    clock.install(monkeypatch, model)
    awake = [0.0]
    monkeypatch.setattr(model.platform_compat, "awake_now", lambda: awake[0])
    world, gated, slot = await _held_world(tmp_path, max_runtime_secs=7200)
    assert world.held == [(gated, True)], "the owner is told once"
    created = world.loop(gated).created_ts
    mcp_watch_turns.retired(slot)
    await _settled()
    assert world.row(gated)["health"] != HEALTH_GONE, "held, not stopped"
    assert world.loop(gated).consecutive_failed_cycles == 0, "the stall counts neither way"
    # Held past its whole budget: no wake, no stop.
    asked = len(world.forge.asked)
    world.wall[0] += pr_watch_gated.HELD_READ_SECS
    await world.source.on_page(gated, [], "c-held", False)
    world.wall[0] += 3 * 3600
    clock.advance(3 * 3600)
    awake[0] += 3 * 3600
    await world.source.on_page(gated, [], "c-late", False)
    await _sent(world.source)
    assert FLIGHT not in world.row(gated)["state"] and world.stopped == []
    assert len(world.forge.asked) == asked + 2, "held, it still reads the pull request"
    mcp_watch_turns.approval_answered(SLOT)
    await async_wait_until(lambda: not pr_watch_gated.is_held(world.row(gated)["state"]))
    assert world.held[-1] == (gated, False)
    assert world.loop(gated).created_ts >= created + 3 * 3600, "the hold spent no budget"
    world.forge.readings[:] = [_reading(checks=TWO_RED)]
    await world.wake_gated(gated)
    assert FLIGHT in world.row(gated)["state"], "a new failure wakes it again"


@pytest.mark.asyncio
async def test_a_merge_while_held_settles_the_watch(tmp_path: Path) -> None:
    world, gated, slot = await _held_world(tmp_path)
    mcp_watch_turns.retired(slot)
    await _settled()
    world.forge.readings[:] = [_reading(state="MERGED")]
    world.wall[0] += pr_watch_gated.HELD_READ_SECS
    await world.source.on_page(gated, [], "c-merged", False)
    assert world.row(gated)["health"] == HEALTH_GONE
    [stopped] = world.stopped
    assert stopped.stopped_reason == pr_watch_gated.MONITOR_TERMINAL_REASON
    assert stopped.outcome is MonitorOutcome.SUCCESS


@pytest.mark.asyncio
async def test_a_new_turn_in_the_chat_resumes_a_held_watch(tmp_path: Path) -> None:
    world, gated, slot = await _held_world(tmp_path)
    mcp_watch_turns.retired(slot)  # Stop pressed on the stalled turn: still held.
    await _settled()
    assert pr_watch_gated.is_held(world.row(gated)["state"])
    await mcp_watch_turns.admitted(_slot(generation=2), {"meta": {}})
    await async_wait_until(lambda: not pr_watch_gated.is_held(world.row(gated)["state"]))


@pytest.mark.asyncio
async def test_a_hold_outlives_a_restart_and_a_person_still_releases_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, gated, slot = await _held_world(tmp_path)
    mcp_watch_turns.retired(slot)
    await _settled()
    mcp_watch_turns.unbind(world.source)
    await world.source.close()
    _restart(monkeypatch, "second")
    world.source = world.start()
    await world.bind()
    assert pr_watch_gated.is_held(world.row(gated)["state"])
    assert mcp_watch_turns._HELD == {SLOT}
    mcp_watch_turns.approval_answered(SLOT)
    await async_wait_until(lambda: not pr_watch_gated.is_held(world.row(gated)["state"]))


@pytest.mark.asyncio
async def test_a_chat_closed_while_held_keeps_the_hold_and_the_note(tmp_path: Path) -> None:
    world, gated, slot = await _held_world(tmp_path)
    slot._turn_in_flight_generation = 0  # Closed: the turn is gone, nothing ends it.
    world.forge.readings[:] = [_reading(checks=TWO_RED)] * 3
    world.wall[0] += 3600
    await world.source.on_page(gated, [], "c-closed", False)
    await _sent(world.source)
    assert FLIGHT not in world.row(gated)["state"], "the lost turn is let go"
    assert pr_watch_gated.is_held(world.row(gated)["state"]), "still held"
    assert world.loop(gated).cycle_count == 1, "held: no wake for the new failure"
    assert world.held == [(gated, True)], "the owner was told"


# -- a settlement timer and a watch armed again ---------------------------------------


@pytest.mark.asyncio
async def test_a_settlement_timer_leaves_a_watch_armed_again_alone(tmp_path: Path) -> None:
    world = _World(tmp_path)
    gated = await world.arm_gated(max_cycles=1, cadence=3600)
    occurrence = await world.wake_gated(gated)
    gate = asyncio.Event()

    async def held_sleep(secs: float) -> None:
        await gate.wait()

    world.source._sleep = held_sleep
    assert await world.source.watch_turn(gated, occurrence, ADDRESS)
    assert await world.source.watch_turn(gated, occurrence, ADDRESS, ended=(SUCCESS, None, None))
    # Cancelled and armed again on the same pull request inside the grace.
    assert await world.source.cancel(SESSION, ADDRESS, gated)
    world.made = 0  # Armed again by the same session.
    again = await world.arm_gated(max_cycles=1, cadence=3600, armed="gw2")
    assert again == gated, "the same arguments name the same row"
    asked = len(world.forge.asked)
    gate.set()
    await asyncio.wait_for(asyncio.gather(*list(world.source._tasks)), FALLBACK_TIMEOUT_SECS)
    state = world.row(again)["state"]
    assert pr_watch_gated.LAST_TICK not in state and len(world.forge.asked) == asked
    assert world.row(again)["health"] != HEALTH_GONE
