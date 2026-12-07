"""A Slack message reaches a linked dashboard slot only from the channel its link names.

The dashboard's link index is keyed by the thread ``ts`` alone, so a lookup by ``ts``
would hand a slot a message from any conversation whose thread carries that ``ts``.
``slack.linked_channel`` drops a message whose channel is not the
link's; a link that names no channel routes as it always did.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

from kiro_crew.slack.linked_channel import linked_channel_mismatch

THREAD = "1796324248.053789"
DM_CHANNEL = "D0OWNERDM01"
PUBLIC = "C0PUBLIC01"


def _slack():
    slack = MagicMock()
    slack.post_message = AsyncMock()
    slack.post_blocks = AsyncMock()
    return slack


def _linked(slot_channel=DM_CHANNEL, stored=(THREAD, DM_CHANNEL), slot_thread=THREAD, raises=False):
    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=False)
    slot.key = "chat-conductor"
    slot.linked_session_key = ""
    slot._queue = []
    slot._slack_thread_ts = slot_thread
    slot._slack_channel = slot_channel
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=slot)
    ds._background_tasks = set()
    ds.broadcast_ws = MagicMock()
    ds.push_slots_update = MagicMock()
    if raises:
        ds.sessions.get_slack_link = MagicMock(side_effect=RuntimeError("store unreadable"))
    else:
        ds.sessions.get_slack_link = MagicMock(return_value=stored)
    return ds, slot


async def _route(ds, channel, text="please start a worker", **kwargs):
    from kiro_crew.slack import handler

    slack = _slack()
    with (
        patch.object(handler, "_dashboard_state", ds),
        patch.object(handler, "is_allowed_user", return_value=True),
        patch("kiro_crew.dashboard.chat._run_chat", new_callable=AsyncMock),
    ):
        handled = await handler.maybe_route_linked_thread(
            text, f"slack:{THREAD}", "U0ALLOWED", channel, slack, THREAD, **kwargs
        )
    return handled, slack


@pytest.mark.asyncio
async def test_a_message_from_the_links_channel_reaches_the_slot():
    ds, slot = _linked()
    handled, _ = await _route(ds, DM_CHANNEL)
    assert handled is True
    slot.append.assert_called_once()


@pytest.mark.asyncio
async def test_a_message_from_another_channel_with_the_same_ts_is_dropped(caplog):
    ds, slot = _linked()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.handler"):
        handled, slack = await _route(ds, PUBLIC, text="secret words")
    # Handled (the caller stops) and never appended, answered or handed on.
    assert handled is True
    slot.append.assert_not_called()
    slot.queue_append.assert_not_called()
    slack.post_message.assert_not_called()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(THREAD in r.getMessage() and PUBLIC in r.getMessage() for r in warnings)
    assert all("secret words" not in r.getMessage() for r in warnings)


@pytest.mark.asyncio
async def test_a_pinned_route_to_a_slot_linked_elsewhere_is_dropped():
    ds, slot = _linked()
    handled, _ = await _route(ds, PUBLIC, target_slot=slot, route_pinned=True)
    assert handled is True
    slot.append.assert_not_called()


@pytest.mark.asyncio
async def test_a_link_that_names_no_channel_routes_as_before():
    ds, slot = _linked(slot_channel="", stored=(THREAD, ""))
    handled, _ = await _route(ds, PUBLIC)
    assert handled is True
    slot.append.assert_called_once()


def test_the_clause_reads_each_name_the_link_carries():
    ds, slot = _linked()
    assert asyncio.run(linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)) is False
    assert asyncio.run(linked_channel_mismatch(ds, slot, PUBLIC, THREAD)) is True
    # The store row alone, or the slot alone, naming another channel is enough.
    ds, slot = _linked(slot_channel="", stored=(THREAD, DM_CHANNEL))
    assert asyncio.run(linked_channel_mismatch(ds, slot, PUBLIC, THREAD)) is True
    ds, slot = _linked(slot_channel=DM_CHANNEL, stored=(THREAD, ""))
    assert asyncio.run(linked_channel_mismatch(ds, slot, PUBLIC, THREAD)) is True
    # A Slack-namespaced store channel is the same channel.
    ds, slot = _linked(stored=(THREAD, f"slack:{DM_CHANNEL}"))
    assert asyncio.run(linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)) is False
    # Another surface's bucket in that field is not this channel.
    ds, slot = _linked(slot_channel="", stored=(THREAD, "discord:123"))
    assert asyncio.run(linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)) is True


def test_an_unreadable_store_fails_closed():
    ds, slot = _linked(raises=True)
    assert asyncio.run(linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)) is True


def test_a_slot_whose_link_names_another_thread_is_not_judged():
    ds, slot = _linked(slot_thread="1786300000.000200", stored=("1786300000.000200", "C9"))
    assert asyncio.run(linked_channel_mismatch(ds, slot, PUBLIC, THREAD)) is False


# ── A closed tab: no live slot, the thread's dashboard owner is judged on its row. ──


def _closed(owner="dashboard:chat-conductor", stored=(THREAD, DM_CHANNEL), raises=False):
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=None)
    ds._background_tasks = set()
    ds.sessions.get_session_for_thread = MagicMock(return_value=owner)
    if raises:
        ds.sessions.get_slack_link = MagicMock(side_effect=RuntimeError("store unreadable"))
    else:
        ds.sessions.get_slack_link = MagicMock(return_value=stored)
    return ds


@pytest.mark.asyncio
async def test_a_closed_tabs_thread_drops_a_message_from_another_channel():
    handled, slack = await _route(_closed(), PUBLIC, text="secret words")
    assert handled is True
    slack.post_message.assert_not_called()


@pytest.mark.asyncio
async def test_a_closed_tabs_thread_from_its_own_channel_falls_through_as_before():
    handled, _ = await _route(_closed(), DM_CHANNEL)
    assert handled is False


def test_the_closed_owner_clause():
    from kiro_crew.slack.linked_channel import closed_owner_channel_mismatch

    assert asyncio.run(closed_owner_channel_mismatch(_closed(), THREAD, DM_CHANNEL)) is False
    assert asyncio.run(closed_owner_channel_mismatch(_closed(), THREAD, PUBLIC)) is True
    # An unreadable store fails closed.
    assert (
        asyncio.run(closed_owner_channel_mismatch(_closed(raises=True), THREAD, DM_CHANNEL)) is True
    )
    # A Slack-born owner, no owner, a row naming no channel or another thread: not judged.
    assert (
        asyncio.run(closed_owner_channel_mismatch(_closed(owner=f"slack:{THREAD}"), THREAD, PUBLIC))
        is False
    )
    assert asyncio.run(closed_owner_channel_mismatch(_closed(owner=None), THREAD, PUBLIC)) is False
    assert (
        asyncio.run(closed_owner_channel_mismatch(_closed(stored=(THREAD, "")), THREAD, PUBLIC))
        is False
    )
    assert (
        asyncio.run(closed_owner_channel_mismatch(_closed(stored=("1.2", "C9")), THREAD, PUBLIC))
        is False
    )
    # A slack: prefix is the same channel.
    stored = (THREAD, f"slack:{DM_CHANNEL}")
    assert (
        asyncio.run(closed_owner_channel_mismatch(_closed(stored=stored), THREAD, DM_CHANNEL))
        is False
    )


def test_a_prefixed_slot_channel_is_the_same_channel():
    ds, slot = _linked(slot_channel=f"slack:{DM_CHANNEL}")
    assert asyncio.run(linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)) is False


@pytest.mark.asyncio
async def test_a_pinned_route_with_no_live_slot_keeps_its_asker_route():
    """An answer pinned to an asker that holds no slot is delivered to that asker's
    session, not to the thread's current owner, so that owner's link is not judged."""
    handled, _ = await _route(_closed(), PUBLIC, target_slot=None, route_pinned=True)
    assert handled is False


def test_the_store_reads_run_off_the_event_loop():
    """``get_slack_link`` takes the session map lock, which a save holds through its
    write, so neither predicate reads the store on the loop's own thread."""
    import threading

    from kiro_crew.slack.linked_channel import closed_owner_channel_mismatch

    threads: list[int] = []

    def _record(*_a):
        threads.append(threading.get_ident())
        return (THREAD, DM_CHANNEL)

    async def _run():
        loop_thread = threading.get_ident()
        ds, slot = _linked()
        ds.sessions.get_slack_link = MagicMock(side_effect=_record)
        await linked_channel_mismatch(ds, slot, DM_CHANNEL, THREAD)
        closed = _closed()
        closed.sessions.get_slack_link = MagicMock(side_effect=_record)
        await closed_owner_channel_mismatch(closed, THREAD, DM_CHANNEL)
        return loop_thread

    loop_thread = asyncio.run(_run())
    assert len(threads) == 2
    assert loop_thread not in threads


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [False, True], ids=["live", "closed"])
async def test_a_dropped_reply_is_recorded_as_denied_in_sel(closed):
    from kiro_crew.sel import sel

    ds = _closed() if closed else _linked()[0]
    await _route(ds, PUBLIC, text="secret words")
    rows = [
        e
        for e in sel().recent()
        if e["operation"] == "slack.message"
        and e["outcome"] == "denied"
        and f"thread_ts={THREAD}" in str(e.get("resources", ""))
    ]
    assert rows
    assert all("secret words" not in str(e) for e in rows)


@pytest.mark.asyncio
async def test_a_relink_during_the_store_read_routes_to_the_new_slot():
    """The thread moves to another chat while the link row is read: the reply goes
    to the chat that owns the thread now, never the one it was linked to before."""
    ds, old = _linked()
    new = MagicMock()
    type(new).running = PropertyMock(return_value=False)
    new.key = "chat-new"
    new.linked_session_key = ""
    new._queue = []
    new._slack_thread_ts = THREAD
    new._slack_channel = DM_CHANNEL
    owners = iter([old])

    def _owner(_ts):
        return next(owners, new)

    ds.get_linked_slot = MagicMock(side_effect=_owner)
    handled, _ = await _route(ds, DM_CHANNEL)
    assert handled is True
    old.append.assert_not_called()
    new.append.assert_called_once()
