"""Queued webhook messages whose connection has ended: dropped, never run.

A busy chat holds a connection's message as a queue entry that names the connection
(:data:`CONNECTION_META_KEY`). Removing or pausing the connection, its expiry, an app
losing its grant or the Bot it sends to and the switch for all webhooks end it, and with it what it still has
queued: a leaked token's messages must not run after the owner cut it off. A rotate that
stops the old token at once drops them too, since they may have come on it. A watch
(``event_watch``) names itself the same way, so pausing or deleting it does the same.
Turning any of them on again brings none of it back: the store keeps when each was last
cut off (``cut_at``), and what was admitted before that never runs.

Two paths, one rule. A change made in this process drops at once
(:func:`drop_connections`). The queue drain asks the store again before it starts a turn
(:func:`read_connections`, off the loop, then :func:`drop_ended` at each of its two
sweeps), which also covers an expiry, an uninstall and a change another process wrote.
"""

from __future__ import annotations

import asyncio
import logging
import time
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
#: When the call that brought the message came in, before its token was checked.
ADMITTED_META_KEY = "webhookAdmittedAt"

#: What the store said of each connection a queue names: its entry, or None once ended.
Connections = Mapping[str, "dict[str, Any] | None"]


def _connection_of(entry: Mapping[str, Any]) -> str:
    from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND

    meta = entry.get("meta")
    if entry.get("kind") != WEBHOOK_MESSAGE_KIND or not isinstance(meta, dict):
        return ""
    return str(meta.get(CONNECTION_META_KEY) or "")


def _cut_off(queued: Mapping[str, Any], entry: Mapping[str, Any]) -> bool:
    """Whether *queued* was admitted before its connection was last cut off.

    Read from the store, so it holds when another gateway on the same data did it.
    """
    cut = float(entry.get("cut_at") or 0.0)
    return bool(cut) and cut >= float(queued["meta"].get(ADMITTED_META_KEY) or 0.0)


def _live_entry(entry: dict[str, Any], chat_app: str) -> dict[str, Any] | None:
    """*entry* while its messages may run in a chat that *chat_app* owns, else None."""
    from kiro_crew.apps.webhook_connections_sdk import bot_refusal, grant_refusal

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
    lost = (kind == TARGET_CHAT and chat_app != app) or (
        kind == TARGET_BOT and bool(bot_refusal(app, target.get("id") or ""))
    )
    return None if lost or grant_refusal(app) else entry


def _watches() -> list[dict[str, Any]]:
    """Every watch, or none while their file cannot be read: connections do not need it."""
    try:
        return WatchStore().watches()
    except webhooks.WebhookStoreUnreadable:
        logger.warning("the watches could not be read; their queued messages end", exc_info=True)
        return []


def _read(ids: Collection[str], chat_app: str) -> dict[str, dict[str, Any] | None]:
    """The live entry of each of *ids*, None where it ended. Reads files: off the loop.

    A store that cannot be read admits no webhook, so it lets none it admitted run.
    """
    found: dict[str, dict[str, Any] | None] = dict.fromkeys(ids)
    store = webhooks.token_store()
    try:
        if not store.is_switch_on():
            return found
        entries = store.list_entries()
        if any(name.startswith(WATCH_ID_PREFIX) for name in found):
            entries = [*entries, *_watches()]
        for entry in entries:
            if entry.get("id") in found:
                found[entry["id"]] = _live_entry(entry, chat_app)
        off_at = store.switched_off_at()
    except webhooks.WebhookStoreUnreadable:
        return dict.fromkeys(ids)
    for live in filter(None, found.values()):
        live["cut_at"] = max(live.get("cut_at") or 0.0, off_at)
    return found


async def read_connections(slot: _ChatSlot) -> Connections:
    """What the store says now of the connections *slot*'s queue names.

    With none queued it neither reads nor suspends. While it reads, the slot counts as
    taken: a message typed meanwhile queues, so it cannot start a turn beside the drain's.
    """
    ids = {name for name in map(_connection_of, slot._queue) if name}
    if not ids:
        return {}
    reserved = slot._turn_admission_reserved
    slot._turn_admission_reserved = True
    try:
        return await asyncio.to_thread(_read, ids, slot._app)
    finally:
        slot._turn_admission_reserved = reserved


def is_waiting(state: Any, token_id: str) -> bool:
    """Whether a message of *token_id* still waits in some chat's queue."""
    slots = getattr(state, "_slots", None)
    return isinstance(slots, dict) and any(
        _connection_of(entry) == token_id for slot in slots.values() for entry in slot._queue
    )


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

    A connection *read* does not name was admitted after that read and stays.
    """

    def ended(name: str, queued: dict[str, Any]) -> bool:
        if name not in read:
            return False
        entry = read[name]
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


def drop_connections(state: Any, token_ids: Collection[str] | None) -> int:
    """Drop every chat's queued messages of *token_ids*, or of all connections (None)."""
    slots = getattr(state, "_slots", None)
    if not isinstance(slots, dict):
        return 0
    return sum(
        _drop(state, slot, lambda name, _: token_ids is None or name in token_ids)
        for slot in list(slots.values())
    )
