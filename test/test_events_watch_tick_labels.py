"""A gated pull request watch on the Event service counts its ticks and labels its judge
deliveries as the monitor loop does.

The loop counts one ``kirocrew.autonudge.ticks`` per tick that decided (``firing.py``:
quiet, delivered, refused, failed) and labels its judge's delivery at the turn's end
(``timers.notify_turn_complete``). A gated row counts the same outcomes at the steps that
decide them, once each step is stored, and labels the verdict its own wake's start
stamped. The pure steps are ``events.pr_watch_gated``; the rows are a real ``events.db``,
as in ``test_events_watch_turn_limits``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_events_watch_delivery_limits import _red_again
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    _gated_defaults,
    _settled,
    _slot,
    _took,
    _World,
)
from test_monitor_start_events import (
    DAY,
    RED,
    _change,
    _Forge,
    _loop,
    _page,
    _reading,
    _state,
)
from turn_harness import Raise, SlotSpec, TurnScript, run_turn

from kiro_crew import autonudge_judge as judge
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.dashboard import mcp_watch_turns
from kiro_crew.events import mcp_watch_rows, pr_watch_gated
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.metrics import monitor_loops
from kiro_crew.monitoring.models import (
    MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS,
    MonitorActionDisposition,
)
from kiro_crew.testing.wait import async_wait_until

QUIET, DELIVERED = monitor_loops.OUTCOME_QUIET, monitor_loops.OUTCOME_DELIVERED
REFUSED, FAILED = monitor_loops.OUTCOME_REFUSED, monitor_loops.OUTCOME_FAILED
CHAT = "inbox:chat"
#: A judge history whose newest row is a wake verdict no start stamped yet, behind one
#: suppression: the shape a judged wake leaves (``gated_tick.record_judge_verdict``).
JUDGED = [
    {"outcome": "quiet", "suppressed": True, "answered": True, "id": "v1", "at": DAY},
    {"outcome": "wake", "answered": True, "id": "v2", "at": DAY + 30},
]


@pytest.fixture
def ticks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Each ``record_tick`` call as ``(kind, outcome)``, through the real labelling."""
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        monitor_loops,
        "record_tick",
        lambda loop, outcome: seen.append((monitor_loops.loop_kind(loop), outcome)),
    )
    return seen


def _judged(state: dict[str, Any], history: list[dict[str, Any]] | None = None) -> dict:
    return {**state, "loop": {**state["loop"], "judge_recent_verdicts": list(history or JUDGED)}}


def _started(state: dict[str, Any], at: float) -> Any:
    occurrence = state[FLIGHT]["occurrence"]
    return pr_watch_gated.turn_started(state, occurrence, CHAT, now=at)


def _ended(state: dict[str, Any], at: float) -> dict[str, Any]:
    occurrence = state[FLIGHT]["occurrence"]
    return pr_watch_gated.turn_ended(
        state, CHAT, MonitorActionDisposition.SUCCESS, occurrence=occurrence, now=at
    ).state


def _verdicts(state: dict[str, Any]) -> list[dict[str, Any]]:
    return list(_loop(state).judge_recent_verdicts)


# -- each outcome, at the step that decides it --------------------------------------------


@pytest.mark.asyncio
async def test_each_step_carries_the_tick_the_loop_counts_for_it() -> None:
    """A wake counts at its start (delivered), a quiet tick as quiet, and a page before the
    interval, a start told again and the turn's end count nothing."""
    forge = _Forge(_reading(), _reading())
    woke = await _page(_state(), forge, at=DAY + 60)
    assert woke.wake is not None and woke.ticks == [], "decided, counted when it starts"
    started = _started(woke.state, DAY + 61)
    assert started.ticks == [DELIVERED]
    again = _started(started.state, DAY + 62)
    assert again.ticks == [], "a start told again charges and counts nothing"
    ended = _ended(started.state, DAY + 63)
    early = await _page(ended, forge, at=DAY + 70, change=False)
    assert early.ticks == [], "not due: no tick, as the loop's timer has not fired"
    quiet = await _page(ended, forge, at=DAY + 130, change=False)
    assert quiet.wake is None and quiet.ticks == [QUIET]


@pytest.mark.asyncio
async def test_a_refused_wake_counts_refused_and_the_fifth_on_its_stop() -> None:
    """Each refusal counts, the fifth too, which stops the row: the loop counts the
    refusal before its stand-down. A second refusal of one wake counts nothing."""
    state = _state()
    for at in range(5):
        woke = await _page(state, _Forge(_reading()), at=DAY + 60 + 120 * at)
        occurrence = woke.state[FLIGHT]["occurrence"]
        refused = pr_watch_gated.wake_refused(woke.state, occurrence, now=DAY + 61 + 120 * at)
        assert refused is not None and refused.ticks == [REFUSED]
        assert pr_watch_gated.wake_refused(refused.state, occurrence, now=DAY) is None
        state = refused.state
    assert refused.stopped is not None, "the fifth refusal stops the row and still counts"


@pytest.mark.asyncio
async def test_a_wake_no_turn_took_by_the_deadline_counts_refused_once() -> None:
    """Past the completion deadline the wake is dropped and retried: refused, then the
    page's own tick. Its late start charges nothing, so it counts nothing."""
    forge = _Forge(_reading(), _reading())
    woke = await _page(_state(), forge, at=DAY + 60)
    old = woke.state[FLIGHT]["occurrence"]
    late = DAY + 61 + MONITOR_COMPLETION_EVIDENCE_TIMEOUT_SECS
    retried = await _page(woke.state, forge, at=late, change=False)
    assert retried.ticks[0] == REFUSED and retried.ticks.count(REFUSED) == 1
    assert retried.wake is not None, "the retry is the page's own decision"
    assert pr_watch_gated.turn_started(retried.state, old, CHAT, now=late + 1).ticks == []


@pytest.mark.asyncio
async def test_a_bound_a_hold_and_a_settlement_count_nothing() -> None:
    """A tick that stops or holds decides no turn, as the loop's returns before it."""
    capped = await _page(_state(max_cycles=1), _Forge(_reading()), at=DAY + 60)
    state = _ended(_started(capped.state, DAY + 61).state, DAY + 62)
    stopped = await _page(state, _Forge(_reading()), at=DAY + 400)
    assert stopped.stopped is not None and stopped.ticks == []
    held = pr_watch_gated.hold(_state(), now=DAY)
    assert held is not None
    page = await _page(held.state, _Forge(_reading()), at=DAY + 9999)
    assert page.ticks == []
    merged = _Forge(_reading(state="MERGED"), _reading(state="MERGED"))
    final = await _page(_state(), merged, at=DAY + 60)
    final_state = _ended(_started(final.state, DAY + 61).state, DAY + 62)
    settled = await _page(final_state, merged, at=DAY + 63)
    assert settled.stopped is not None and settled.ticks == []


# -- the judge label, on its own wake's verdict only -------------------------------------


@pytest.mark.asyncio
async def test_a_landed_turn_labels_the_verdict_its_start_stamped() -> None:
    """The delivery and the suppression behind it get the turn's reading, as
    ``label_latest_delivery`` gives the loop; a second label for that turn adds nothing."""
    woke = await _page(_judged(_state()), _Forge(_reading()), at=DAY + 60)
    started = _started(woke.state, DAY + 61)
    occurrence = woke.state[FLIGHT]["occurrence"]
    assert started.state[pr_watch_gated.LABEL_DUE] == occurrence
    labelled = pr_watch_gated.turn_labelled(_ended(started.state, DAY + 62), occurrence, True)
    assert labelled is not None
    state, changed = labelled
    expected, _ = judge.label_latest_delivery(_verdicts(started.state), acted=True)
    assert _verdicts(state) == expected
    assert [row["id"] for row in changed] == ["v2", "v1"]
    assert pr_watch_gated.turn_labelled(state, occurrence, False) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("a_turn", ["lost", "not-landed"])
async def test_an_older_delivery_never_takes_a_later_unstamped_turns_label(a_turn: str) -> None:
    """Wake A stamped its verdict and got no label (a restart lost it, or its turn did not
    land). Wake B stamps none (no verdict asked for it): B's landed turn labels nothing,
    so A's verdict is never given B's reading."""
    woke_a = await _page(_judged(_state()), _Forge(_reading()), at=DAY + 60)
    a = _ended(_started(woke_a.state, DAY + 61).state, DAY + 62)
    if a_turn == "lost":
        a = {**a, pr_watch_gated.LABEL_DUE: "a label nobody will send"}
    woke_b = await _page(a, _Forge(_reading(checks=RED)), at=DAY + 200)
    occurrence_b = woke_b.state[FLIGHT]["occurrence"]
    started_b = _started(woke_b.state, DAY + 201)
    assert pr_watch_gated.LABEL_DUE not in started_b.state
    b = _ended(started_b.state, DAY + 202)
    assert pr_watch_gated.turn_labelled(b, occurrence_b, True) is None
    assert not any("owner_acted" in row or "missed" in row for row in _verdicts(b))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "takes"),
    [
        pytest.param(pr_watch_gated.MONITOR_TERMINAL_REASON, True, id="settled"),
        pytest.param(pr_watch_gated.CYCLE_CAP_REASON, True, id="cycle-cap"),
        pytest.param(pr_watch_gated.RUNTIME_BUDGET_REASON, True, id="runtime-budget"),
        pytest.param("provider_gone", False, id="server-ended"),
        pytest.param("stopped", False, id="a-person-stopped"),
    ],
)
async def test_a_label_after_the_row_ended_lands_only_as_the_loops_would(
    reason: str, takes: bool
) -> None:
    """The loop labels while it is still active at the turn's end: its settlement, cap and
    budget stop it only after that; a person's stop removes it first."""
    woke = await _page(_judged(_state()), _Forge(_reading()), at=DAY + 60)
    occurrence = woke.state[FLIGHT]["occurrence"]
    state = _ended(_started(woke.state, DAY + 61).state, DAY + 62)
    loop = _loop(state)
    stopped = pr_watch_gated._stopped(state, loop, reason, pr_watch_gated.MonitorOutcome.BLOCKED)
    labelled = pr_watch_gated.turn_labelled(stopped.state, occurrence, True)
    assert (labelled is not None) is takes


# -- the rows: counted once stored ---------------------------------------------------------


async def _wake_turn(world: _World, row_id: str, *, landed: bool, **facts: Any) -> Any:
    """One wake of *row_id* runs as a turn whose tail tells *facts*."""
    _red_again(world)
    occurrence = await world.wake_gated(row_id, after=120)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((row_id, occurrence)))
    mcp_watch_turns.retired(slot)
    await _settled()
    await mcp_watch_turns.flush(wait=True)
    mcp_watch_turns.turn_facts(slot, landed=landed, **facts)
    return occurrence


def _seed(world: _World, row_id: str) -> None:
    row = world.row(row_id)
    world.source._events.take(row_id, state=_judged(row["state"]))


@pytest.mark.asyncio
async def test_a_wake_turn_counts_one_delivered_tick_once_stored(
    tmp_path: Any, ticks: list[tuple[str, str]]
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    await _wake_turn(world, gated, landed=False)
    assert ticks == [("monitor", DELIVERED)]
    occurrence = world.row(gated)["state"].get(FLIGHT, {}).get("occurrence", "")
    assert occurrence == "", "its end is stored"
    assert not await world.source.watch_turn(gated, "g_gone", ADDRESS)
    assert ticks == [("monitor", DELIVERED)]


@pytest.mark.asyncio
async def test_a_failed_write_of_a_wake_counts_failed_and_raises_unchanged(
    tmp_path: Any, ticks: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decided wake was never sent: one failed tick, the error as it was, and the
    page read again. A cancelled write counts nothing."""
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    take = world.source._events.take
    errors: list[BaseException] = [OSError("disk full"), asyncio.CancelledError()]

    def broken(row_id: str, **kw: Any) -> Any:
        if kw.get("entries") and errors:
            raise errors.pop(0)
        return take(row_id, **kw)

    monkeypatch.setattr(world.source._events, "take", broken)
    row = world.row(gated)
    step = await pr_watch_gated.on_page(
        row["state"], _change(), target="", now=world.wall[0] + 60, fetch=world.forge
    )
    with pytest.raises(OSError, match="disk full"):
        await world.source._apply_watch(row, step)
    assert ticks == [("monitor", FAILED)]
    with pytest.raises(asyncio.CancelledError):
        await world.source._apply_watch(row, step)
    assert ticks == [("monitor", FAILED)]


@pytest.mark.asyncio
async def test_the_fifth_refusal_is_counted_on_the_stopped_row(
    tmp_path: Any, ticks: list[tuple[str, str]]
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    row = world.row(gated)
    state = {**row["state"], "loop": {**row["state"]["loop"], "consecutive_start_failures": 4}}
    woke = await pr_watch_gated.on_page(
        state, _change(), target="", now=world.wall[0] + 60, fetch=_Forge(_reading())
    )
    occurrence = woke.state[FLIGHT]["occurrence"]
    stop = pr_watch_gated.wake_refused(woke.state, occurrence, now=world.wall[0] + 61)
    assert stop is not None and stop.stopped is not None
    assert await world.source._apply_watch(row, stop)
    assert ticks == [("monitor", REFUSED)]


@pytest.mark.asyncio
async def test_a_counter_that_raises_never_breaks_the_stored_step(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page is answered stored and its wake is sent: the counter's error is logged."""
    from test_events_mcp_source import _sent

    from kiro_crew.mcp_gateway.event_holder import STORED

    def broken(_loop: Any, _outcome: str) -> None:
        raise RuntimeError("telemetry down")

    monkeypatch.setattr(monitor_loops, "record_tick", broken)
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    _red_again(world)
    world.wall[0] += 120
    assert await world.source.on_page(gated, _change(), "c1", False) == STORED
    await _sent(world.source)
    assert world.inbox.events, "the wake was still sent"
    occurrence = world.row(gated)["state"][FLIGHT]["occurrence"]
    assert await world.source.watch_turn(gated, occurrence, ADDRESS), "its start is stored"
    assert world.row(gated)["state"][FLIGHT]["chat"] == ADDRESS


@pytest.mark.asyncio
async def test_a_step_the_store_did_not_write_counts_nothing(
    tmp_path: Any, ticks: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row gone before the write (``take`` answers False): nothing was decided for it."""
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    row = world.row(gated)
    monkeypatch.setattr(world.source._events, "take", lambda *a, **kw: False)
    woke = await pr_watch_gated.on_page(
        row["state"], _change(), target="", now=world.wall[0] + 60, fetch=_Forge(_reading())
    )
    started = _started(woke.state, world.wall[0] + 61)
    await world.source._apply_watch(row, started)
    occurrence = woke.state[FLIGHT]["occurrence"]
    stop = pr_watch_gated.wake_refused(
        {**woke.state, "loop": {**woke.state["loop"], "consecutive_start_failures": 4}},
        occurrence,
        now=world.wall[0] + 62,
    )
    assert stop is not None and stop.stopped is not None
    await world.source._apply_watch(row, stop)
    assert ticks == []


# -- the rows: the label at the turn's end -----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "facts",
    [
        pytest.param({"tool_calls": 0, "reply_text": "ok"}, id="nothing-done"),
        pytest.param({"tool_calls": 3, "reply_text": "fixed the lint"}, id="tools-run"),
        pytest.param(
            {"tool_calls": 1, "tool_identities": (("read", "", "fs_read"),), "reply_text": "x"},
            id="read-only",
        ),
    ],
)
async def test_a_landed_wake_turn_labels_as_the_loop_reads_the_same_facts(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, facts: dict[str, Any]
) -> None:
    """The reading is ``owner_action_reading``'s, as ``notify_turn_complete`` takes it;
    the calibration rows go out once the row stored the label."""
    from kiro_crew.decisions import log as decisions_log

    written: list[dict[str, Any]] = []
    monkeypatch.setattr(decisions_log, "append", written.append)
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    _seed(world, gated)
    await _wake_turn(world, gated, landed=True, **facts)
    acted = judge.owner_action_reading(
        facts.get("tool_calls"),
        facts.get("reply_text"),
        tool_identities=facts.get("tool_identities"),
    )[0]
    await async_wait_until(lambda: len(written) == 2)
    history = world.loop(gated).judge_recent_verdicts
    assert history[-1]["owner_acted"] is acted and history[-2]["missed"] is acted
    assert pr_watch_gated.LABEL_DUE not in world.row(gated)["state"]
    assert {row["verdict_id"] for row in written} == {"v1", "v2"}


@pytest.mark.asyncio
async def test_a_wake_turn_that_did_not_land_labels_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    _seed(world, gated)
    asked: list[tuple[Any, ...]] = []

    def label(*args: Any, **kw: Any) -> Any:
        asked.append(args)  # Asked when the call is made, before the label would run.

        async def nothing() -> bool:
            return False

        return nothing()

    monkeypatch.setattr(world.source, "watch_label", label)
    occurrence = await _wake_turn(world, gated, landed=False, tool_calls=3, reply_text="x")
    assert asked == [], "no label is asked for"
    assert world.row(gated)["state"][pr_watch_gated.LABEL_DUE] == occurrence
    assert not any("owner_acted" in row for row in world.loop(gated).judge_recent_verdicts)


@pytest.mark.asyncio
async def test_a_label_the_store_did_not_write_writes_no_calibration_row(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.decisions import log as decisions_log

    written: list[dict[str, Any]] = []
    monkeypatch.setattr(decisions_log, "append", written.append)
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    _seed(world, gated)
    occurrence = await _wake_turn(world, gated, landed=False)
    monkeypatch.setattr(world.source._events, "take", lambda *a, **kw: False)
    stored = await world.source.watch_label(
        gated, occurrence, ADDRESS, acted=True, tool_calls=1, reply_chars=9, tool_names_known=True
    )
    await asyncio.gather(*mcp_watch_rows._LABEL_WRITES)
    assert stored is False and written == []


@pytest.mark.asyncio
async def test_one_turn_that_took_two_watches_wakes_labels_both_alike(tmp_path: Any) -> None:
    """The facts are the turn's, not a wake's: both rows get the same reading."""
    world = _World(tmp_path)
    await world.bind()
    first, second = await world.arm_gated(armed="gw1"), await world.arm_gated(armed="gw2")
    _seed(world, first)
    _seed(world, second)
    _red_again(world)
    one = await world.wake_gated(first, after=120)
    _red_again(world)
    two = await world.wake_gated(second)
    slot = _slot(generation=world.wall[0])
    await mcp_watch_turns.admitted(slot, _took((first, one), (second, two)))
    mcp_watch_turns.retired(slot)
    await _settled()
    mcp_watch_turns.turn_facts(slot, landed=True, tool_calls=2, reply_text="done")

    def labelled(row_id: str) -> Any:
        return world.loop(row_id).judge_recent_verdicts[-1].get("owner_acted")

    await async_wait_until(lambda: labelled(first) is not None and labelled(second) is not None)
    assert labelled(first) is labelled(second) is True


# -- what does not change ----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("events_on", [False, True], ids=["switch-off", "loop-turn-switch-on"])
@pytest.mark.parametrize("lands", [True, False], ids=["landed", "raised"])
async def test_a_turn_with_no_watch_wake_counts_and_labels_as_before(
    monkeypatch: pytest.MonkeyPatch, ticks: list[tuple[str, str]], events_on: bool, lands: bool
) -> None:
    """With the switch off no gated row can exist (``monitor_start`` refuses
    ``deliver: "events"``, ``test_monitor_start_with_deliver_events_is_refused_with_events_off``),
    and a loop's own turn with it on took no watch wake: the loop is told what it was told
    before, and nothing is counted or labelled for a row."""
    monkeypatch.setattr(mcp_watch_turns, "_events_on", lambda: events_on)
    told: list[dict[str, Any]] = []
    real = mcp_watch_turns.turn_facts

    def spy(slot: Any, **facts: Any) -> None:
        told.append(facts)
        real(slot, **facts)

    monkeypatch.setattr(mcp_watch_turns, "turn_facts", spy)
    step = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply") if lands else Raise(OSError("x"))
    record = await run_turn(TurnScript(events=[step]), slot=SlotSpec(autonudge=True))
    [complete] = [c for c in record.autonudge_calls if c.name == "notify_turn_complete"]
    assert set(complete.kwargs) == {
        "tool_calls",
        "tool_identities",
        "reply_text",
        "reply_flushed",
        "nudge_turn",
    }
    assert [facts.pop("landed") for facts in told] == [lands]
    assert told == [complete.kwargs], "the watch reads the very facts the loop is given"
    assert ticks == []
    assert not mcp_watch_turns._ENDED
