"""A person's controls of a gated watch on MCP events beside its tick counts and judge
labels: a Pause, a Resume, an edit or a Run now keep the fields the row's ticks and labels
live on, a label only ever reaches its own wake's verdict, and a Run now is counted and
charged as the loop's ``fire_now`` is, once, when its turn starts."""

from __future__ import annotations

from typing import Any

import pytest
from test_events_watch_tick_labels import (  # noqa: F401 - the fixtures and helpers
    DELIVERED,
    _ended,
    _gated_defaults,
    _judged,
    _seed,
    _started,
    _verdicts,
    _wake_turn,
    _World,
)
from test_monitor_start_events import DAY, _Forge, _loop, _page, _reading, _state

from kiro_crew.events import pr_watch_gated, watch_controls
from kiro_crew.events.pr_watch import FLIGHT
from kiro_crew.testing.wait import async_wait_until

LABEL_DUE, TURN_END = pr_watch_gated.LABEL_DUE, pr_watch_gated.TURN_END


async def _stamped_wake() -> tuple[dict, str]:
    """A judged wake whose start stamped its verdict: it owes that verdict a label."""
    woke = await _page(_judged(_state()), _Forge(_reading()), at=DAY + 60)
    occurrence = woke.state[FLIGHT]["occurrence"]
    started = _started(woke.state, DAY + 61)
    assert started.state[LABEL_DUE] == occurrence
    return started.state, occurrence


@pytest.mark.asyncio
async def test_a_pause_and_resume_keep_the_label_owed_to_their_own_wake() -> None:
    """Pause between a wake and its turn end, then Resume: the turn's end still labels the
    verdict its start stamped, as a paused loop's turn still completes, and every field
    the ticks and labels read stays."""
    state, occurrence = await _stamped_wake()
    paused = watch_controls.gated_paused(state, now=DAY + 62)
    assert paused is not None and paused.state[LABEL_DUE] == occurrence
    ended = _ended(paused.state, DAY + 63)
    resumed = watch_controls.gated_resumed(ended, fresh_run=False, now=DAY + 64)
    assert resumed is not None
    assert resumed.state[LABEL_DUE] == occurrence and TURN_END in resumed.state
    labelled = pr_watch_gated.turn_labelled(resumed.state, occurrence, True)
    assert labelled is not None and labelled[1], "its own verdict is labelled"


@pytest.mark.asyncio
async def test_a_run_now_after_a_paused_wake_never_takes_its_label() -> None:
    """The paused wake's label was never sent; Resume, then Run now: that wake stamps no
    verdict, so its start drops the old label owed, and neither turn labels the old
    verdict with the new turn's reading."""
    state, old = await _stamped_wake()
    paused = watch_controls.gated_paused(state, now=DAY + 62)
    assert paused is not None
    ended = _ended(paused.state, DAY + 63)
    resumed = watch_controls.gated_resumed(ended, fresh_run=False, now=DAY + 64)
    assert resumed is not None
    before = _verdicts(resumed.state)
    fired = await watch_controls.gated_fired(resumed.state, now=DAY + 65, compose=None)
    assert fired is not None and fired.ticks == [], "decided, counted when it starts"
    new = fired.state[FLIGHT]["occurrence"]
    started = _started(fired.state, DAY + 66)
    assert started.ticks == [DELIVERED], "one delivered tick, as the loop's fire_now counts"
    assert _loop(started.state).cycle_count == _loop(resumed.state).cycle_count + 1
    assert LABEL_DUE not in started.state
    after = _ended(started.state, DAY + 67)
    assert pr_watch_gated.turn_labelled(after, new, True) is None
    assert pr_watch_gated.turn_labelled(after, old, True) is None
    assert _verdicts(after) == before, "the old verdict keeps no reading of the new turn"


@pytest.mark.asyncio
async def test_a_stored_label_reaches_the_popovers_view(tmp_path: Any) -> None:
    """``watch_label`` writes the row's judge history: the view of the rows
    (``watch_view``, the auto-nudge service's copy) is told, as after any other write."""
    world = _World(tmp_path)
    await world.bind()
    gated = await world.arm_gated()
    _seed(world, gated)
    told: list[tuple[str, Any]] = []
    world.source.watch_view(lambda row_id, row: told.append((row_id, row)))
    await _wake_turn(world, gated, landed=True, tool_calls=1, reply_text="done")

    def view_has_label() -> bool:
        mine = [row for row_id, row in told if row_id == gated]
        return bool(mine) and mine[-1] is not None and LABEL_DUE not in mine[-1]["state"]

    # The view is told after the store's write returns: wait on the view itself.
    await async_wait_until(view_has_label)
    last = [row for row_id, row in told if row_id == gated][-1]
    assert last["state"] == world.row(gated)["state"], "the view holds what is stored"


@pytest.mark.asyncio
async def test_an_edit_keeps_the_owed_label_and_a_reaim_leaves_it_nothing_to_label() -> None:
    """An edit writes the row through the same state, so its label fields stay; a new
    message clears the judged history, as ``mutations.update`` re-aims a loop, so the old
    wake's end labels nothing of the new question."""
    state, occurrence = await _stamped_wake()
    edited = watch_controls.gated_edited(state, idle_secs=120)
    assert edited.state[LABEL_DUE] == occurrence and FLIGHT in edited.state
    reaimed = watch_controls.gated_edited(state, message="Watch it for a new reason.")
    assert reaimed.state[LABEL_DUE] == occurrence
    labelled = pr_watch_gated.turn_labelled(_ended(reaimed.state, DAY + 63), occurrence, True)
    assert labelled is not None and labelled[1] == [] and _verdicts(labelled[0]) == []
