"""A pull request watch on MCP events is named as the watch it is (``events.watch_identity``).

``list(kind: "subscriptions")`` names each watch's pull request and kind, arming the same
watch again after an interval edit finds its row, and a new row is in the popover's view
from its arm on. A real ``events.db`` holds the rows (the world of
``test_events_watch_turn_limits``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_autonudge_event_bridge import _bound, _reread
from test_events_pr_watch import _monitor
from test_events_watch_turn_limits import (  # noqa: F401 - the fixtures and the world
    ADDRESS,
    GATED_PR,
    SERVER,
    SESSION,
    SLOT,
    TYPED_PR,
    _gated_defaults,
    _World,
)

from kiro_crew.events import pr_watch, watch_controls, watch_identity
from kiro_crew.events.api import SOURCE_WATCH, Refused


@pytest.mark.asyncio
async def test_the_subscriptions_list_names_each_watchs_pull_request_and_kind(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed()
    gated = await world.arm_gated()
    [listed_typed] = (await world.source.rows(SESSION, ADDRESS))["rows"]
    [listed_gated] = (await world.source.rows(f"{SESSION}-2", ADDRESS))["rows"]
    assert (listed_typed["id"], listed_typed["watch"], listed_typed["target"]) == (
        typed,
        "typed",
        TYPED_PR,
    )
    assert (listed_gated["id"], listed_gated["watch"], listed_gated["target"]) == (
        gated,
        "gated",
        GATED_PR,
    )
    # A plain event row lists as before: nothing is added to it.
    assert watch_identity.listed({"source": {"kind": "mcp"}, "state": {}}) == {}


async def _arm_again(world: _World, interval: int, restart: str = "") -> dict[str, Any]:
    monitor = _monitor()
    monitor.cadence_secs = interval
    return await world.source.subscribe(
        SESSION,
        ADDRESS,
        SERVER,
        "pull_request.changed",
        {"url": TYPED_PR, "interval_secs": interval},
        "",
        kind=SOURCE_WATCH,
        state={**pr_watch.new_state(monitor), "slot": SLOT},
        restart=restart,
    )


@pytest.mark.asyncio
async def test_arming_again_after_an_interval_edit_answers_as_the_same_row(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed(interval=60)
    digest = world.row(typed)["source"]["digest"]
    _, bridge = await _bound(world)
    assert await bridge.update_monitor(typed, cadence_secs=300) is not None
    # The agent arms the watch it sees now, at the edited interval: the same row answers.
    again = await _arm_again(world, 300)
    assert again["id"] == typed
    assert [row["id"] for row in world.source._events.rows_of_kind(SOURCE_WATCH)] == [typed]
    # The row keeps what names it, so a Restart and a later edit find it too.
    source = world.row(typed)["source"]
    assert source["digest"] == digest
    assert source[watch_controls.ARMED]["interval_secs"] == 60
    assert source["arguments"]["interval_secs"] == 300
    assert world.holder.polls[typed][1]["interval_secs"] == 300
    # Armed with the interval it had before the edit: the same row, other settings.
    with pytest.raises(Refused) as refused:
        await _arm_again(world, 60)
    assert refused.value.code == "settings_differ" and typed in refused.value.reason


@pytest.mark.asyncio
async def test_a_new_watch_row_shows_in_the_view_before_its_first_page(tmp_path: Path) -> None:
    world = _World(tmp_path)
    svc, bridge = await _bound(world)
    assert bridge.known and bridge.views() == []
    typed = await world.arm_typed()
    assert world.row(typed)["state"].get("cursor") is None, "no page was stored yet"
    view = bridge.by_id(typed)
    assert view is not None and view.active and view.slot_key == SLOT
    assert [(event, loop.id) for event, loop in svc.told if loop is not None] == [
        ("created", typed)
    ]


async def _ended_beside_an_edited_live_one(world: _World) -> tuple[str, str]:
    """An ended watch at 300 s, and a live one on the same pull request edited from 60 s
    to 300 s: the ended row's own arguments are now the live row's polled ones."""
    ended = await world.arm_typed(interval=300)
    _, bridge = await _bound(world)
    assert await bridge.stop_monitor(ended, by_agent=True) is not None
    live = (await _arm_again(world, 60))["id"]
    assert live != ended
    assert await bridge.update_monitor(live, cadence_secs=300) is not None
    return ended, live


@pytest.mark.asyncio
async def test_a_restart_of_an_ended_watch_never_answers_as_another_live_one(
    tmp_path: Path,
) -> None:
    """Restart arms its own ended row: the live watch is not taken for it, and the
    one-watch limit answers as before."""
    world = _World(tmp_path)
    ended, live = await _ended_beside_an_edited_live_one(world)
    with pytest.raises(Refused) as refused:
        await _arm_again(world, 300, restart=ended)
    assert refused.value.code == "limit"
    assert world.row(ended)["health"] != world.row(live)["health"], "the ended row stays ended"


@pytest.mark.asyncio
async def test_an_ended_row_of_the_same_arguments_does_not_hide_the_live_watch(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    _ended, live = await _ended_beside_an_edited_live_one(world)
    assert (await _arm_again(world, 300))["id"] == live


@pytest.mark.asyncio
async def test_a_watch_cancelled_between_its_lookup_and_its_lock_is_not_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed(interval=60)
    _, bridge = await _bound(world)
    assert await bridge.update_monitor(typed, cadence_secs=300) is not None
    found = watch_identity.edited_row

    def then_cancelled(events: Any, *args: Any) -> str:
        row_id = found(events, *args)
        events.delete(id=row_id)  # A cancel lands before the arm takes the row's lock.
        return row_id

    monkeypatch.setattr(watch_identity, "edited_row", then_cancelled)
    with pytest.raises(Refused) as refused:
        await _arm_again(world, 300)
    assert refused.value.code == "unavailable"
    assert world.source._events.get(typed) is None, "no row is made under the old id"


@pytest.mark.asyncio
async def test_an_arm_cancelled_while_its_row_is_shown_leaves_no_waiter_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop notice of a row refused later is sent only while no arm waits for it."""
    import asyncio

    world = _World(tmp_path)

    async def cancelled(row_id: str) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(world.source, "_watch_changed", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await world.arm_typed()
    assert world.source._awaiting == set()


@pytest.mark.asyncio
async def test_a_restart_of_a_watch_cleared_meanwhile_is_refused(tmp_path: Path) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed(interval=300)
    _, bridge = await _bound(world)
    assert await bridge.stop_monitor(typed, by_agent=True) is not None
    world.source._events.delete(id=typed)  # A Clear lands while the Restart is on its way.
    with pytest.raises(Refused) as refused:
        await _arm_again(world, 300, restart=typed)
    assert refused.value.code == "unavailable"
    assert world.source._events.get(typed) is None, "a cleared watch is not made again"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["typed", "gated"])
async def test_a_watch_with_no_reading_yet_has_no_next_time(tmp_path: Path, kind: str) -> None:
    """A new arm, a first poll retrying and a Restart show no next time: with nothing read
    yet, the interval counted from zero would be a 1970 date in the popover."""
    from kiro_crew.events.api import HEALTH_RETRYING

    world = _World(tmp_path)
    row_id = await world.arm(kind)
    _, bridge = await _bound(world)
    assert bridge.by_id(row_id).next_due_ts == 0.0, "a new arm"
    world.source._events.set_health(row_id, HEALTH_RETRYING, "rate limited")
    _reread(world, bridge)
    assert bridge.by_id(row_id).next_due_ts == 0.0, "a first poll retrying"
    await world.wake(kind, row_id)
    _reread(world, bridge)
    assert bridge.by_id(row_id).next_due_ts > world.wall[0] - 60, "read once: a real time"


@pytest.mark.asyncio
async def test_a_restarted_watch_has_no_next_time_before_its_first_reading(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    typed = await world.arm_typed(interval=300)
    await world.wake_typed(typed)
    _, bridge = await _bound(world)
    assert await bridge.stop_monitor(typed, by_agent=True) is not None
    again = await _arm_again(world, 300, restart=typed)
    assert again["id"] == typed
    assert bridge.by_id(typed).active and bridge.by_id(typed).next_due_ts == 0.0
