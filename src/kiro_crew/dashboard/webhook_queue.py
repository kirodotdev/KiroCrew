"""Queued webhook messages whose connection has ended: dropped, never run.

A busy chat holds a connection's message as a queue entry that names the connection
(:data:`CONNECTION_META_KEY`). Removing or pausing the connection, its expiry, an app
losing its grant or the Bot it sends to and the switch for all webhooks end it, and with it what it still has
queued: a leaked token's messages must not run after the owner cut it off. A rotate that
stops the old token at once drops them too, since they may have come on it. A watch
(``event_watch``) names itself the same way, so pausing or deleting it does the same.
Turning any of them on again brings none of it back: each message holds its connection's
``webhooks.cut_mark`` from when it was let in, and never runs once that has changed.

Two paths, one rule. A change made in this process drops at once
(:func:`drop_connections`). The queue drain asks the store again before it starts a turn
(:func:`read_connections`, off the loop, then :func:`drop_ended` at each of its two
sweeps), which also covers an expiry, an uninstall and a change another process wrote.

A store that cannot be read says nothing about a connection, so its messages neither run
nor go: they wait behind the rest of the queue, the chat says so once, and the drain is
tried again (:func:`hold_unread`).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import weakref
from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING, Any

from kiro_crew import webhooks
from kiro_crew.event_watch.store import PAUSED_BY_OWNER, WATCH_ID_PREFIX, WatchStore
from kiro_crew.webhook_connections import TARGET_BOT, TARGET_CHAT, app_of

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The queue entry's meta key for the id of the connection its message came on.
CONNECTION_META_KEY = "webhookConnection"
#: That connection's ``webhooks.cut_mark``, read before the call's token was checked.
CUT_META_KEY = "webhookCut"

#: What the store said of the connection of each queue entry, by the entry's id: the
#: connection's entry, None once ended, or :data:`UNREAD`.
Connections = Mapping[str, "dict[str, Any] | None"]
#: In place of an entry when what it depends on could not be read.
UNREAD: dict[str, Any] = {}

#: Seconds to each next try of a chat whose messages wait for a store that cannot be
#: read, about an hour in all. After that they wait for the chat's next turn to end.
RETRY_SECONDS = (5, 10, 20, 40, 80, 160, *(300,) * 11)


def _connection_of(entry: Mapping[str, Any]) -> str:
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND

    meta = entry.get("meta")
    if entry.get("kind") != WEBHOOK_MESSAGE_KIND or not isinstance(meta, dict):
        return ""
    return str(meta.get(CONNECTION_META_KEY) or "")


def _cut_off(queued: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """Whether *queued*'s connection was cut off since it was let in.

    Read from the store, so it holds when another gateway on the same data did it.
    """
    return entry.get("cut_mark", "") != queued["meta"].get(CUT_META_KEY, "")


def _live_entry(entry: dict[str, Any], chat_app: str) -> dict[str, Any] | None:
    """*entry* while its messages may run in a chat that *chat_app* owns, else None.

    An app's grant that cannot be read is one it lost: the seal reads the same for both.
    """
    from kiro_crew.apps.webhook_connections_sdk import UNAVAILABLE, bot_refusal, grant_refusal

    if entry.get("enabled", True) is False and entry.get("paused_reason") in (
        None,
        "",
        PAUSED_BY_OWNER,
    ):
        # A watch its own failures paused keeps the messages it had sent by then.
        return None
    app = app_of(str(entry.get("created_by") or ""))
    if not app:
        return entry
    target = entry.get("target") or {}
    kind = target.get("kind")
    if (kind == TARGET_CHAT and chat_app != app) or grant_refusal(app):
        return None
    lost = bot_refusal(app, target.get("id") or "") if kind == TARGET_BOT else ""
    if lost == UNAVAILABLE:
        return UNREAD
    return None if lost else entry


def _read(ids: Collection[str], chat_app: str) -> dict[str, dict[str, Any] | None]:
    """The live entry of each of *ids*, None where it ended and :data:`UNREAD` where that
    cannot be told. Reads files: off the loop."""
    found: dict[str, dict[str, Any] | None] = dict.fromkeys(ids)
    store = webhooks.token_store()
    try:
        if not store.is_switch_on():
            return found
        entries = store.list_entries()
        off_at = store.switched_off_at()
    except webhooks.WebhookStoreUnreadable:
        logger.warning("the webhook store could not be read; its messages wait", exc_info=True)
        return dict.fromkeys(ids, UNREAD)
    watch_ids = [name for name in found if name.startswith(WATCH_ID_PREFIX)]
    if watch_ids:
        try:
            entries = [*entries, *WatchStore().watches()]
        except webhooks.WebhookStoreUnreadable:
            # The connections do not need that file.
            logger.warning("the watches could not be read; their messages wait", exc_info=True)
            found.update(dict.fromkeys(watch_ids, UNREAD))
    for entry in entries:
        if entry.get("id") in found:
            live = _live_entry(entry, chat_app)
            if live:
                live["cut_mark"] = webhooks.cut_mark(off_at, live.get("cut_at"))
            found[entry["id"]] = live
    return found


async def read_connections(slot: _ChatSlot) -> Connections:
    """What the store says now of the connections *slot*'s queue names.

    With none queued it neither reads nor suspends. While it reads, the slot counts as
    taken: a message typed meanwhile queues, so it cannot start a turn beside the drain's.
    """
    named = {entry["id"]: name for entry in slot._queue if (name := _connection_of(entry))}
    if not named:
        return {}
    reserved = slot._turn_admission_reserved
    slot._turn_admission_reserved = True
    try:
        found = await asyncio.to_thread(_read, set(named.values()), slot._app)
        return {queue_id: found[name] for queue_id, name in named.items()}
    finally:
        slot._turn_admission_reserved = reserved


def waiting_ids(slot: Any, connection: str) -> list[str]:
    """The entries of *connection* in *slot*'s queue, oldest first."""
    return [entry["id"] for entry in slot._queue if _connection_of(entry) == connection]


def all_waiting_ids(state: Any) -> set[str]:
    """The entries of every connection in every chat's queue."""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return set()
    return {e["id"] for slot in slots.values() for e in slot._queue if _connection_of(e)}


def _drop(
    state: DashboardState, slot: _ChatSlot, ended: Callable[[str, dict[str, Any]], bool]
) -> int:
    from kiro_crew.dashboard.chat_utils_injected_rows import _remove_queued_by_id

    doomed = [e["id"] for e in slot._queue if (name := _connection_of(e)) and ended(name, e)]
    for queue_id in doomed:
        slot.queue_remove_by_id(queue_id)
        _remove_queued_by_id(slot.messages, queue_id)
        state.broadcast_ws("queue_cancel", {"slot": slot.key, "queue_id": queue_id})
    if doomed:
        logger.info("Dropped %d queued webhook message(s) for slot %s", len(doomed), slot.key)
        state.push_slots_update()
    return len(doomed)


def drop_ended(state: DashboardState, slot: _ChatSlot, read: Connections) -> None:
    """Drop *slot*'s queued messages whose connection *read* shows ended or cut off since.

    An entry *read* does not name was admitted after that read, maybe on the token that
    replaced the one it saw, and stays.
    """

    def ended(_: str, queued: dict[str, Any]) -> bool:
        if queued["id"] not in read:
            return False
        entry = read[queued["id"]]
        if entry is UNREAD:
            return False
        return (
            entry is None or webhooks.token_expired(entry, time.time()) or _cut_off(queued, entry)
        )

    _drop(state, slot, ended)


def drop_delivery(state: Any, delivery_id: str) -> bool:
    """Take back the queued webhook message of *delivery_id*; whether one was queued."""
    from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY

    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return False
    return any(
        _drop(state, slot, lambda _, e: e["meta"].get(DELIVERY_ID_META_KEY) == delivery_id)
        for slot in list(slots.values())
    )


def hold_unread(
    state: DashboardState,
    slot: _ChatSlot,
    read: Connections,
    asked_for: str | None = None,
    accepted: Collection[str] = (),
) -> bool:
    """Keep back what *read* could not tell; whether the drain has anything else to start.

    What is kept back goes behind the rest, so it delays no other message. *asked_for* is
    the one entry the drain was told to run, if any, and *accepted* the restored cards a
    gateway start may send.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        WEBHOOK_UNREAD_KEY,
        _reorder_queued_rows,
    )
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
    )

    waited = any(map(is_held, slot._queue))
    held, rest = [], []
    for entry in slot._queue:
        if read.get(entry["id"]) is UNREAD:
            entry[WEBHOOK_UNREAD_KEY] = True
            held.append(entry)
        else:
            entry.pop(WEBHOOK_UNREAD_KEY, None)
            rest.append(entry)
    if not held:
        return True
    order = [*rest, *held]
    if [entry["id"] for entry in order] != [entry["id"] for entry in slot._queue]:
        slot._queue[:] = order
        ids = [entry["id"] for entry in order]
        _reorder_queued_rows(slot.messages, ids)
        state.broadcast_ws("queue_reorder", {"slot": slot.key, "order": ids})
    if not waited:
        _retry_later(state, slot)
    if asked_for:
        return all(entry["id"] != asked_for for entry in held)
    # A restored card the person did not choose is no drain's to start.
    return any(
        not e.get(RESTORED_QUEUE_KEY) or e.get(RESTORED_SEND_CHOSEN_KEY) or e["id"] in accepted
        for e in rest
    )


def is_held(entry: Mapping[str, Any]) -> bool:
    """Whether :func:`hold_unread` kept *entry* back at the last drain."""
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_UNREAD_KEY

    return bool(entry.get(WEBHOOK_UNREAD_KEY))


#: The chats whose drain is being tried again.
_retrying: weakref.WeakSet[Any] = weakref.WeakSet()


def _retry_later(state: DashboardState, slot: _ChatSlot) -> None:
    """Say in *slot* that a message waits and try its drain again, once per wait."""
    from kiro_crew.dashboard import gateway_notice as gn

    if slot in _retrying:
        return
    _retrying.add(slot)
    slot.append(
        "notice",
        gn.GATEWAY_WEBHOOK_MESSAGE_WAITING_TEXT,
        "msg msg-info",
        meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_WEBHOOK_MESSAGE_WAITING),
    )
    # In a context of its own: the drain's holds ids that are for that one drain.
    task: asyncio.Task[None] = contextvars.Context().run(
        asyncio.create_task, _retry(state, slot), name=f"webhook-retry-{slot.key}"
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _retry(state: DashboardState, slot: _ChatSlot) -> None:
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues

    try:
        for seconds in RETRY_SECONDS:
            await asyncio.sleep(seconds)
            if state._slots.get(slot.key) is not slot:
                return
            # A running chat drains at its turn's end, and this one starts nothing then.
            await _drain_parked_queues(state, [slot.key])
            if not any(is_held(entry) for entry in slot._queue):
                return
        logger.warning("A webhook message in %s waits for the chat's next turn end", slot.key)
    finally:
        _retrying.discard(slot)


def drop_connections(state: Any, token_ids: Collection[str] | None) -> int:
    """Drop every chat's queued messages of *token_ids*, or of all connections (None)."""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return 0
    return sum(
        _drop(state, slot, lambda name, _: token_ids is None or name in token_ids)
        for slot in list(slots.values())
    )
