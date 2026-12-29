"""Webhook messages that wait for a busy chat, kept on disk so a restart loses none.

Read at gateway start from ``channel_servers.webhook_inbox`` (off by default). Off, this
module is not imported, and a message for a busy chat waits in the chat's queue in memory.

On, ``POST /api/hooks/send`` admits a message as before (``webhook_delivery``). Only a
message that would be answered ``queued`` today, for a chat or Bot that exists and is
busy, is written here, framed and cleaned and with the containment it was admitted under,
before it is answered. A message to an idle chat or to a new chat starts its turn as with
the setting off. A write that fails answers 503 (413 when the stored event is too large)
and keeps nothing.

One rule decides what runs: a stored message starts a turn only if nothing in
:class:`_Drops` says it was dropped. A person's cancel writes "dropped" for its id, and a
hard Stop writes one cutoff for its chat, before either is answered, in one short write
that needs no lease and no lock. The rule is read right before each delivery, whoever
held the row's lease before.

The store is the SQLite provider of ``portable_events``, one file in the webhooks folder
the sandbox hides with the tokens; each chat is its own account with one inbox, so its
messages keep their order. ``portable_events.worker.dispatch_one`` settles the head
(:meth:`WebhookInbox._receive`): one already in the chat is acked once its row is on disk;
one that was dropped, that a closed chat put in the bell, or whose connection ended, is
acked and never runs; one whose chat is closed is put in the bell here
(``slot_close_handoff.tell_closed_chat``) and acked; otherwise it goes into the chat as the chat's one webhook card, or
a turn. A check that may pass later raises, so the row is retried and then parked: kept,
never run. A gateway start removes the rows of chats with nothing left waiting.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import webhooks
from kiro_crew.dashboard import webhook_delivery as delivery
from kiro_crew.dashboard.session_deliver import DELIVERY_ID_META_KEY
from kiro_crew.portable_events.api import EVENT_MAX_BYTES, Fault
from kiro_crew.portable_events.worker import Message, NotNow, dispatch_one

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.portable_events.store import Account, SqliteStore

logger = logging.getLogger(__name__)

FILENAME = "inbox.db"
DROPS_FILENAME = "inbox-drops.db"
ACCOUNT_PREFIX = "webhooks:"
INBOX_KEY = "messages"
EVENT_TYPE = "kiro.webhook.message"
#: How often a chat whose head waits is looked at again.
POLL_SECS = 2.0
RETRY_MAX_SECS = 30.0
STORE_ERRORS = (Fault, OSError, sqlite3.Error)

#: Why :meth:`WebhookInbox.keep` could not keep a message.
TOO_LARGE = "too_large"
NOT_KEPT = "not_kept"

#: This gateway's inbox; :data:`UNAVAILABLE` when it is on but not open (starting, or
#: it could not open).
_running: WebhookInbox | str | None = None
UNAVAILABLE = "unavailable"


def new_id() -> str:
    return f"whk_{secrets.token_hex(16)}"


def _size(event: dict) -> int:
    """The event's size as the store counts it."""
    raw = json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return len(raw.encode())


def _event(
    delivery_id: str,
    message: delivery.Admitted,
    connection: str,
    admitted_at: float,
    cut_mark: str,
    target: dict,
) -> dict | None:
    """The stored form of *message*, its text compressed when plain would not fit; None
    when neither fits."""
    data: dict[str, Any] = {
        "v": 1,
        "source": f"webhook:{connection}",
        "subject": f"chat:{message.slot.key}",
        "due": admitted_at,
        "cut": cut_mark,
        "slot": message.slot.key,
        "history": _history_key(message.slot),
        "target": dict(target),
        "label": message.label,
        "untrusted": message.untrusted,
        "admission": message.admission,
        "text": message.framed,
    }
    event = {"id": delivery_id, "type": EVENT_TYPE, "data": data}
    if _size(event) <= EVENT_MAX_BYTES:
        return event
    del data["text"]
    data["text_z"] = base64.b64encode(zlib.compress(message.framed.encode(), 9)).decode()
    return event if _size(event) <= EVENT_MAX_BYTES else None


def _history_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    return slot_history_key(slot)


def _text(data: dict[str, Any]) -> str:
    if isinstance(data.get("text_z"), str):
        return zlib.decompress(base64.b64decode(data["text_z"])).decode()
    return str(data.get("text") or "")


def queued(slot: Any, delivery_id: str) -> bool:
    """Whether *slot*'s queue holds the webhook message *delivery_id*."""
    return any(
        (entry.get("meta") or {}).get(DELIVERY_ID_META_KEY) == delivery_id
        for entry in list(slot._queue)
    )


def _live_entry(connection: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """The stored connection, with its ``cut_mark``, while the message in *data* it brought
    may still run.

    None once it is removed, paused or expired, or cut off (it, or the switch for all
    webhooks) since that call came in (``webhooks.cut_mark``). Reads files: off the loop. Raises
    :class:`webhooks.WebhookStoreUnreadable`, so a store that cannot be read waits.
    """
    store = webhooks.token_store()
    if not store.is_switch_on():
        return None
    entry = next((e for e in store.list_entries() if e.get("id") == connection), None)
    if entry is None or entry.get("enabled", True) is False:
        return None
    if webhooks.token_expired(entry, time.time()):
        return None
    off_at, cut_at = store.switched_off_at(), entry.get("cut_at")
    entry["cut_mark"] = webhooks.cut_mark(off_at, cut_at)
    if "cut" not in data:
        # Stored by a build that kept no mark: all it has is when the call came in.
        cut = max(float(cut_at or 0.0), off_at)
        return None if cut and cut >= float(data.get("due") or 0.0) else entry
    return entry if entry["cut_mark"] == data["cut"] else None


async def _flushed(state: Any, slot: Any) -> bool:
    """One try to put *slot*'s rows on disk: the row is acked only once it is there. A
    refused save is tried again on a later pass, never waited on here, so nothing that
    waits for this chat's inbox (a Stop, a cancel, the send route) waits on the disk."""
    if slot.is_closing:
        return getattr(slot, "_close_recorded", False) is True
    if await asyncio.to_thread(state.flush_slot_now, slot) is not False:
        return True
    slot._dirty = True
    return False


def _swept(state: Any, slot: Any) -> bool:
    """Whether a webhook message the idle chat did not take was dropped by its drain,
    and not refused because the chat closes or the gateway stops."""
    from kiro_crew.dashboard.chat_runner import _gateway_shutdown_requested

    return not (
        slot.is_closing
        or state.get_slot(slot.key) is not slot
        or _gateway_shutdown_requested(state)
    )


async def _row_saved(state: DashboardState, key: str, delivery_id: str) -> bool:
    """Whether the saved chat *key* holds the row of *delivery_id*. Raises ``OSError`` when
    its file cannot be read this time, which is no failed delivery."""
    from kiro_crew.channel_host.deliver import _row_on_disk

    return await asyncio.to_thread(_row_on_disk, state.conversation_log, key, delivery_id)


class _Retry(Exception):
    """A check that may pass later: the row is tried again, then parked."""


class WebhookInbox:
    """The inbox of one gateway: its store, and one settling task per chat."""

    def __init__(self, store: SqliteStore, orch: Any, drops: _Drops) -> None:
        self._store = store
        self._orch = orch
        self._drops = drops
        #: Hard Stop cutoffs of this process, by chat, before they are on disk.
        self._cut: dict[str, float] = {}
        #: Messages a person cancelled in this process, once that is on disk too.
        self._dropped: set[str] = set()
        self._writes: set[asyncio.Task] = set()
        self._boxes: dict[str, tuple[Account, str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        #: Messages this process put into a chat, not yet settled.
        self._handed: set[str] = set()
        #: Chats whose head waits in the chat's own queue: looked at every poll.
        self._waiting: set[str] = set()

    async def _box(self, slot_key: str) -> tuple[Account, str]:
        if slot_key not in self._boxes:
            port = self._store.for_account(ACCOUNT_PREFIX + slot_key)
            found = await asyncio.to_thread(port.ensure, key=INBOX_KEY)
            self._boxes[slot_key] = (port, found["address"])
        return self._boxes[slot_key]

    def _known(self, slot_key: str) -> bool:
        with self._store.transaction(write=False) as db:
            row = db.execute(
                "SELECT 1 FROM account WHERE name=?", (ACCOUNT_PREFIX + slot_key,)
            ).fetchone()
        return row is not None

    def _dropped_here(self, slot_key: str, delivery_id: str, admitted_at: float) -> bool:
        """What this process knows was dropped: no disk read, so it can be asked at the
        moment a message goes into the chat's queue."""
        return delivery_id in self._dropped or admitted_at <= self._cut.get(slot_key, 0.0)

    def handed(self, delivery_id: str) -> None:
        """*delivery_id* is in its chat's queue already: settled once it leaves it."""
        self._handed.add(delivery_id)

    async def waiting(self, slot_key: str) -> int:
        """How many of *slot_key*'s messages wait here. Raises a store error. A chat with
        no inbox yet gets none made by asking."""
        if slot_key not in self._boxes and not await asyncio.to_thread(self._known, slot_key):
            return 0
        port, address = await self._box(slot_key)
        page = await asyncio.to_thread(port.backlog, address=address)
        return sum(box["waiting"] for box in page["inboxes"])

    async def keep(
        self,
        message: delivery.Admitted,
        delivery_id: str,
        *,
        connection: str,
        admitted_at: float,
        cut_mark: str,
        target: dict[str, str],
    ) -> str:
        """Write an admitted message; ``""`` once it is kept, else why it is not."""
        event = _event(delivery_id, message, connection, admitted_at, cut_mark, target)
        if event is None:
            return TOO_LARGE
        try:
            port, address = await self._box(message.slot.key)
            await asyncio.to_thread(port.send, address=address, event=event)
        except STORE_ERRORS as exc:
            if isinstance(exc, Fault) and exc.code == "conflict":
                # The id is new for each message, so this is a bug: it is stored.
                logger.error("webhook inbox: %s was stored with another body", delivery_id)
                return ""
            logger.warning("webhook inbox: %s not kept: %s", delivery_id, exc)
            return TOO_LARGE if isinstance(exc, Fault) and exc.code == "too_large" else NOT_KEPT
        return ""

    async def pump(self, slot_key: str) -> None:
        """Settle *slot_key*'s head now, then keep its task settling the rest."""
        try:
            await self._dispatch(slot_key)
        except STORE_ERRORS:
            logger.warning("webhook inbox %s: not settled now", slot_key, exc_info=True)
        self._kick(slot_key)

    async def _dispatch(self, slot_key: str) -> bool | None:
        port, address = await self._box(slot_key)
        lock = self._locks.setdefault(slot_key, asyncio.Lock())
        async with lock:
            return await dispatch_one(
                port, address, lambda message: self._receive(slot_key, message)
            )

    def _kick(self, slot_key: str) -> None:
        task = self._tasks.get(slot_key)
        if task is None or task.done():
            self._tasks[slot_key] = asyncio.create_task(
                self._run(slot_key), name=f"webhook-inbox-{slot_key}"
            )

    async def _run(self, slot_key: str) -> None:
        delay = POLL_SECS
        while True:
            self._waiting.discard(slot_key)
            try:
                left = await self._dispatch(slot_key)
                if left is None and not await self.waiting(slot_key):
                    self._forget(slot_key)
                    return
            except STORE_ERRORS:
                logger.warning("webhook inbox %s", slot_key, exc_info=True)
                left = False
            if left:
                delay = POLL_SECS
                continue
            # A head in the chat's queue, or a lease a gone process held, is looked at
            # again soon; a head that cannot go in yet backs off.
            soon = left is None or slot_key in self._waiting
            delay = POLL_SECS if soon else min(delay * 2, RETRY_MAX_SECS)
            await asyncio.sleep(delay)

    def _forget(self, slot_key: str) -> None:
        """Drop what this process holds for a chat with nothing left here."""
        lock = self._locks.get(slot_key)
        if lock is None or not lock.locked():
            self._locks.pop(slot_key, None)
            self._boxes.pop(slot_key, None)
        self._tasks.pop(slot_key, None)
        self._waiting.discard(slot_key)

    async def start(self) -> None:
        """Settle every chat that still holds messages, as a gateway start does."""

        def _chats() -> list[str]:
            with self._store.transaction(write=False) as db:
                rows = db.execute(
                    "SELECT name FROM account WHERE name LIKE ? AND unread > 0",
                    (ACCOUNT_PREFIX + "%",),
                ).fetchall()
            return [row["name"][len(ACCOUNT_PREFIX) :] for row in rows]

        def _prune() -> list[str]:
            """Remove the chats with nothing left here: their finished rows, inbox and
            account, and what was dropped of theirs."""
            with self._store.transaction() as db:
                quiet = [
                    row["name"]
                    for row in db.execute(
                        "SELECT name FROM account WHERE name LIKE ? AND unread = 0",
                        (ACCOUNT_PREFIX + "%",),
                    ).fetchall()
                ]
                for name in quiet:
                    db.execute(
                        "DELETE FROM delivery WHERE address IN"
                        " (SELECT address FROM inbox WHERE owner=?)",
                        (name,),
                    )
                    db.execute("DELETE FROM inbox WHERE owner=?", (name,))
                    db.execute("DELETE FROM account WHERE name=?", (name,))
                busy = {
                    row["name"][len(ACCOUNT_PREFIX) :]
                    for row in db.execute(
                        "SELECT name FROM account WHERE name LIKE ? AND unread > 0",
                        (ACCOUNT_PREFIX + "%",),
                    ).fetchall()
                }
            self._drops.keep_only(busy)
            return [name[len(ACCOUNT_PREFIX) :] for name in quiet]

        await asyncio.to_thread(_prune)
        for slot_key in await asyncio.to_thread(_chats):
            self._kick(slot_key)

    async def stop(self) -> None:
        # Drops being written finish first: they are what a person was told.
        await asyncio.gather(*self._writes, return_exceptions=True)
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _receive(self, slot_key: str, message: Message) -> NotNow | None:
        """Settle one head; None once it is done with (see the module docstring)."""
        from kiro_crew.channel_host.deliver import _holds_delivery
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key
        from kiro_crew.dashboard.slot_close_handoff import (
            bell_holds,
            close_at_work,
            tell_closed_chat,
        )

        event = message.event
        data, delivery_id = event["data"], event["id"]
        state: DashboardState | None = getattr(self._orch, "dashboard_state", None)
        if state is None:
            return NotNow("the dashboard is not ready")
        slot = state.get_slot(slot_key)
        if slot is not None and getattr(slot, "window_pending", False) is True:
            from kiro_crew.dashboard.state import load_window_off_loop

            await load_window_off_loop(slot)
            slot = state.get_slot(slot_key)
        if slot is not None and queued(slot, delivery_id):
            self._waiting.add(slot_key)
            return NotNow("waiting in the chat's queue")
        if slot is not None and _holds_delivery(slot.messages, delivery_id):
            # Its turn started: acked once the row that says so is on disk.
            if not await _flushed(state, slot):
                return NotNow("its row is not saved yet")
            self._handed.discard(delivery_id)
            return None
        admitted_at = float(data.get("due") or 0.0)
        try:
            dropped = self._dropped_here(slot_key, delivery_id, admitted_at) or (
                await asyncio.to_thread(self._drops.holds, slot_key, delivery_id, admitted_at)
            )
        except (OSError, sqlite3.Error):
            # Not known yet: it waits, and this is no failed delivery.
            return NotNow("the drop records cannot be read")
        if dropped:
            # A person cancelled it, or a hard Stop emptied the chat after it came in.
            self._handed.discard(delivery_id)
            return None
        if delivery_id in self._handed and close_at_work(slot_key):
            # Its chat is closing: acked before the bell holds it, a stop would lose it.
            self._waiting.add(slot_key)
            return NotNow("its chat is closing")
        told = await bell_holds(state, delivery_id, _text(data), str(data.get("label") or ""))
        if told is False:
            return NotNow("the bell cannot be written")
        if told or delivery_id in self._handed:
            # A closed chat put it in the bell, or this process put it in the chat and it
            # left with no turn.
            self._handed.discard(delivery_id)
            return None
        connection = str(data.get("source") or "").removeprefix("webhook:")
        try:
            entry = await asyncio.to_thread(_live_entry, connection, data)
        except webhooks.WebhookStoreUnreadable:
            return NotNow("the webhook store cannot be read")
        if entry is None:
            logger.info("webhook inbox: %s dropped: its connection ended", delivery_id)
            return None
        app = delivery.app_of(str(entry.get("created_by") or ""))
        target = dict(data.get("target") or {})
        if app and (refusal := await asyncio.to_thread(delivery._app_refusal, app, target)):
            raise _Retry(refusal)
        slot, refusal = await delivery._load_chat(state, slot_key)
        if slot is None and refusal == delivery.NOT_NOW:
            return NotNow(delivery.REASONS[refusal])
        history = str(data.get("history") or "")
        if (
            slot is None
            or (app and target.get("kind") == delivery.TARGET_CHAT and slot._app != app)
            # Another chat has the key now: the message is not for it.
            or (history and _history_key(slot) != history)
        ):
            held = state.get_slot(slot_key)
            if close_at_work(slot_key) or (held is not None and held.is_closing):
                # The close is not over: it can still fail and leave the chat open.
                self._waiting.add(slot_key)
                return NotNow("its chat is closing")
            try:
                # The chat took it before it closed.
                if history and await _row_saved(state, history, delivery_id):
                    return None
            except OSError:
                return NotNow("the chat's file cannot be read")
            told = await tell_closed_chat(
                state,
                slot_key,
                history,
                delivery_id=delivery_id,
                text=_text(data),
                label=str(data.get("label") or ""),
            )
            if told is None:
                raise _Retry(refusal or delivery.CHAT_UNAVAILABLE)
            if not told:
                return NotNow("the bell or the chat's file cannot be used")
            logger.info("webhook inbox: %s is in the bell: its chat is closed", delivery_id)
            return None
        if _holds_delivery(slot.messages, delivery_id):
            # The load put its row back from the turn-in-flight marker.
            return None if await _flushed(state, slot) else NotNow("its row is not saved yet")
        key = slot_history_key(slot)
        try:
            if await _row_saved(state, key, delivery_id):
                return None
        except OSError:
            return NotNow("the chat's file cannot be read")
        admitted = delivery.Admitted(
            slot,
            str(data.get("label") or ""),
            _text(data),
            bool(data.get("untrusted")),
            dict(data.get("admission") or {}),
        )
        result = await delivery.deliver_admitted(
            state,
            admitted,
            connection=connection,
            cut_mark=entry["cut_mark"],
            delivery_id=delivery_id,
            # Read again at the insert itself: a Stop or cancel since the check above wins.
            admit=lambda: not self._dropped_here(slot_key, delivery_id, admitted_at),
        )
        if result.status == delivery.STARTED:
            if not await _flushed(state, slot):
                return NotNow("its row is not saved yet")
            return None
        if result.status:
            self._handed.add(delivery_id)
            self._waiting.add(slot_key)
            # Acked on a later pass, once its row is saved or it left the queue.
            return NotNow("waiting in the chat's queue")
        if self._dropped_here(slot_key, delivery_id, admitted_at):
            self._handed.discard(delivery_id)
            return None
        if result.refused == delivery.NOT_NOW and _swept(state, slot):
            # The drain dropped it before its turn (access changed since it came in).
            logger.info("webhook inbox: %s dropped by the queue drain", delivery_id)
            return None
        return NotNow(delivery.REASONS[result.refused])


class _Drops:
    """What a person dropped: one row per cancelled message, one cutoff per chat a hard
    Stop emptied. Its own small file beside the inbox, written in one short transaction
    that needs no lease of the inbox and no lock of the chat."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS dropped (id TEXT PRIMARY KEY, chat TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS cutoff (chat TEXT PRIMARY KEY, at REAL)")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=3)

    def drop(self, chat: str, delivery_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO dropped VALUES (?, ?)", (delivery_id, chat))

    def cut(self, chat: str, at: float) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO cutoff VALUES (?, ?) ON CONFLICT(chat) DO UPDATE SET at=max(at, ?)",
                (chat, at, at),
            )

    def holds(self, chat: str, delivery_id: str, due: float) -> bool:
        """Whether *delivery_id*, which came in at *due*, was dropped."""
        with closing(self._connect()) as db:
            if db.execute("SELECT 1 FROM dropped WHERE id=?", (delivery_id,)).fetchone():
                return True
            row = db.execute("SELECT at FROM cutoff WHERE chat=?", (chat,)).fetchone()
        return row is not None and due <= row[0]

    def keep_only(self, chats: set[str]) -> None:
        """Forget what was dropped in every chat but *chats*, the ones with rows waiting."""
        with closing(self._connect()) as db, db:
            for table in ("dropped", "cutoff"):
                known = {row[0] for row in db.execute(f"SELECT DISTINCT chat FROM {table}")}
                gone = [(chat,) for chat in known - chats]
                db.executemany(f"DELETE FROM {table} WHERE chat=?", gone)


async def drop_card(chat: str, delivery_id: str) -> bool:
    """Record that a person cancelled the waiting message *delivery_id*, before that is
    confirmed. False when it could not be written: keep the card."""
    inbox = _running
    if inbox is None:
        return True  # switched off: nothing is kept, so there is nothing to record
    if not isinstance(inbox, WebhookInbox):
        return False  # on but not open (starting, failed or stopped): not saved
    try:
        await asyncio.to_thread(inbox._drops.drop, chat, delivery_id)
    except (OSError, sqlite3.Error):
        logger.warning("webhook inbox %s: the cancel of %s was not written", chat, delivery_id)
        return False
    inbox._dropped.add(delivery_id)
    inbox._handed.discard(delivery_id)
    return True


def _ids(entries: list[dict[str, Any]]) -> list[str]:
    return [
        str((e.get("meta") or {}).get(DELIVERY_ID_META_KEY))
        for e in entries
        if (e.get("meta") or {}).get(DELIVERY_ID_META_KEY)
    ]


def note_dropped(chat: str, entries: list[dict[str, Any]]) -> None:
    """The chat discarded these queue entries (a rewind, from code that cannot wait): none
    of their webhook messages is delivered by this process again, and the drops are
    written to disk by a task started now."""
    inbox = _running
    ids = _ids(entries)
    if not isinstance(inbox, WebhookInbox) or not ids:
        return
    inbox._dropped.update(ids)

    async def write() -> None:
        for delivery_id in ids:
            try:
                await asyncio.to_thread(inbox._drops.drop, chat, delivery_id)
            except (OSError, sqlite3.Error):
                logger.warning(
                    "webhook inbox %s: the drop of %s was not written", chat, delivery_id
                )

    task = asyncio.get_running_loop().create_task(write(), name=f"webhook-inbox-drop-{chat}")
    inbox._writes.add(task)
    task.add_done_callback(inbox._writes.discard)


def note_hard_stop(chat: str, at: float) -> None:
    """A hard Stop emptied *chat*'s queue at *at*: nothing of its that came in by then is
    delivered by this process from now on. :func:`on_hard_stop` writes it down."""
    inbox = _running
    if isinstance(inbox, WebhookInbox):
        inbox._cut[chat] = max(at, inbox._cut.get(chat, 0.0))


async def on_hard_stop(chat: str, at: float) -> bool:
    """Write the cutoff :func:`note_hard_stop` noted. False when it could not be written:
    the messages that wait here may run after a restart."""
    inbox = _running
    if inbox is None:
        return True  # switched off: nothing is kept, so there is nothing to record
    if not isinstance(inbox, WebhookInbox):
        return False  # on but not open (starting, failed or stopped): not saved
    try:
        await asyncio.to_thread(inbox._drops.cut, chat, at)
    except (OSError, sqlite3.Error):
        logger.warning("webhook inbox %s: the Stop cutoff was not written", chat)
        return False
    return True


def mark_starting() -> None:
    """The gateway will start the inbox: until it does, a message is refused, never held
    in memory only. The caller checks the edition first: an LTS build never starts it."""
    global _running
    _running = UNAVAILABLE


def running() -> WebhookInbox | str | None:
    """This gateway's inbox, :data:`UNAVAILABLE`, or None while the setting is off."""
    return _running


def _open() -> tuple[SqliteStore, _Drops]:
    """The store and the drop records, in the folder the sandbox hides with the tokens.
    Blocking."""
    from kiro_crew.portable_events.store import SqliteStore

    folder = Path(webhooks.config_dir()) / webhooks.SECRETS_DIRNAME
    return SqliteStore(folder / FILENAME), _Drops(folder / DROPS_FILENAME)


async def start_webhook_inbox(orch: Any) -> None:
    """Open the store and settle what an earlier gateway life left. Not in an LTS build.

    A store that cannot be opened leaves the inbox :data:`UNAVAILABLE`: a message that
    has to wait is then refused, never answered ``queued`` from memory.
    """
    global _running
    from kiro_crew.edition_locks import locked_off

    if locked_off():
        logger.warning("channel_servers.webhook_inbox is ignored in this build")
        return
    _running = UNAVAILABLE
    try:
        store, drops = await asyncio.to_thread(_open)
        inbox = WebhookInbox(store, orch, drops)
        await inbox.start()
    except STORE_ERRORS as exc:
        logger.warning("webhook inbox not started: %s", exc)
        return
    _running = inbox


async def stop_webhook_inbox() -> None:
    """Stop settling. Until the process ends, a message is refused, never held in memory."""
    global _running
    inbox = _running
    if inbox is not None:
        _running = UNAVAILABLE
    if isinstance(inbox, WebhookInbox):
        await inbox.stop()
