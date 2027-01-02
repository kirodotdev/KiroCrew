"""Webhook messages that go through the chat's wake inbox (``channel_servers.wakes``).

Read at gateway start from ``channel_servers.webhook_wake_inbox`` (off by default). Off,
``POST /api/hooks/send`` works as before, with ``channel_servers.webhook_inbox`` as set.
On, a message for a chat or a Bot is stored in two parts before it is answered:

* its text, label, frame and admission in ``webhooks/wake-texts.db`` (this module's
  :class:`_Texts`), in the folder the sandbox hides with the tokens, first;
* a row in the address's wake inbox, the store a chat's schedules and its events wake it
  through, second. The row holds the message's id, its connection's ``wht_`` id, the
  connection's cut mark and :data:`FIXED_LINE`, never the text or the label: that store is
  readable inside the sandbox. It is signed by this gateway with no right of its own
  (``follows=False``, ``own=False``), so a build that does not know the type runs it as an
  untrusted wake-up whose text is :data:`FIXED_LINE`.

A chat's message is then handed into the chat as today (``webhook_delivery``): a turn when
the chat is idle, else its one webhook card behind the turn. A Bot's message is left to
the Bot handler (``channel_host.bot_inbox``), which wakes the Bot's own thread. The wake
inbox's readers give each row to :func:`receive`, which settles it as the webhook inbox
does (``webhook_inbox``): one already in its chat is acked; one a person dropped, whose
connection ended, or that a closed chat put in the bell, is acked and never runs; otherwise
it goes into its chat. Its text goes at the moment the row is let go, and a row whose text
is gone ends once, recorded as lost. One rule decides what runs, as in ``webhook_inbox``:
nothing in :class:`_Texts`'s drop tables says it was dropped, read right before delivery.

The reader side runs whatever the setting says while anything of it waits, so a message
kept with the setting on still comes after it is turned off.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import sqlite3
import time
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import webhooks
from kiro_crew.dashboard import webhook_delivery as delivery
from kiro_crew.dashboard import webhook_inbox as kept
from kiro_crew.dashboard import webhook_wake_inbox_boot
from kiro_crew.dashboard.webhook_wake_inbox_boot import local_entry, texts_path
from kiro_crew.portable_events.api import EVENT_MAX_BYTES, Fault
from kiro_crew.portable_events.worker import Message, NotNow

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

logger = logging.getLogger(__name__)

#: The setting that sends new messages this way, read at gateway start.
SWITCH = "channel_servers.webhook_wake_inbox"
EVENT_TYPE = webhook_wake_inbox_boot.EVENT_TYPE
HELD_KIND = webhook_wake_inbox_boot.HELD_KIND
#: The only text a wake row carries: what a build that does not know the type shows.
FIXED_LINE = (
    "A program sent a webhook message here, but this version of Kiro Crew cannot show "
    "its text. Ask the program to send it again."
)
#: What the Webhooks page's run list says of a row whose text is gone.
LOST = "lost: its text was not found"
STORE_ERRORS = kept.STORE_ERRORS
TOO_LARGE = kept.TOO_LARGE
NOT_KEPT = kept.NOT_KEPT

_running: WakeWebhooks | None = None
#: Set before the dashboard listens with the setting on, cleared once the start decided.
_starting = False
#: Set when the setting is on and the store could not be opened: messages are refused.
_failed = False
#: The wake store whose messages run here, as :func:`store_of` names it: ``""`` when there is none,
#: ``None`` until the start knows, or when the local chat inbox should run and did not start.
_store: str | None = None


def _size(value: object) -> int:
    return len(json.dumps(value, sort_keys=True, ensure_ascii=False).encode())


def _body(
    label: str,
    framed: str,
    untrusted: bool,
    admission: dict,
    history: str,
    target: dict,
    connection: str,
    cut: str,
) -> str | None:
    """The stored text of one message, compressed when plain is over the inbox's cap, as
    ``webhook_inbox`` stores it; None when neither fits. Its connection and cut mark are
    kept here too: the row's copies are unsigned, so they only say what the row is."""
    data: dict[str, Any] = {
        "label": label,
        "framed": framed,
        "untrusted": untrusted,
        "admission": admission,
        "history": history,
        "target": dict(target),
        "connection": connection,
        "cut": cut,
    }
    if _size(data) > EVENT_MAX_BYTES:
        del data["framed"]
        data["framed_z"] = base64.b64encode(zlib.compress(framed.encode(), 9)).decode()
        if _size(data) > EVENT_MAX_BYTES:
            return None
    return json.dumps(data, ensure_ascii=False)


def _framed(data: dict[str, Any]) -> str:
    if isinstance(data.get("framed_z"), str):
        return zlib.decompress(base64.b64decode(data["framed_z"])).decode()
    return str(data.get("framed") or "")


class _Texts(kept._Drops):
    """The hidden half of each message, with the drop records of ``webhook_inbox``: one
    file in the webhooks folder, made 0600 as ``webhooks/inbox.db`` is."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        super().__init__(path)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS texts (id TEXT PRIMARY KEY, chat TEXT,"
                " address TEXT, store TEXT, at REAL, body TEXT)"
            )

    def put(
        self, delivery_id: str, chat: str, address: str, store: str, at: float, body: str
    ) -> None:
        """Keep one message's text for the inbox *address* of the wake *store*, the only
        one it is read for."""
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO texts VALUES (?, ?, ?, ?, ?, ?)",
                (delivery_id, chat, address, store, at, body),
            )

    def get(self, delivery_id: str, address: str) -> dict[str, Any] | None:
        """The kept text of *delivery_id*; None when it is gone or kept for another inbox,
        so a row written into one inbox cannot name another chat's text."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT body FROM texts WHERE id=? AND address=?", (delivery_id, address)
            ).fetchone()
        return json.loads(row[0]) if row is not None else None

    def remove(self, delivery_id: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM texts WHERE id=?", (delivery_id,))

    def remove_for(self, delivery_id: str, address: str) -> None:
        """Remove *delivery_id*'s text only if it was kept for the inbox *address*."""
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM texts WHERE id=? AND address=?", (delivery_id, address))

    def held_for(self, chat: str, store: str) -> dict[str, str]:
        """The messages that wait for *chat* in the wake *store* and may still run: the text of
        each, by its id. With *store* ``""`` those of every store: it can be this one's again."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT id, at, body FROM texts WHERE chat=? AND ? IN (store, '') ORDER BY at",
                (chat, store),
            ).fetchall()
        found = {}
        for one, at, body in rows:
            if not self.holds(chat, one, at):
                data = json.loads(body)
                try:
                    found[one] = _framed(data)
                except (ValueError, zlib.error):
                    found[one] = str(data.get("label") or "")
        return found

    def count(self, chat: str, store: str) -> int:
        """How many of *chat*'s messages wait in the wake *store*: another store's do not
        run here, so they hold no place."""
        with closing(self._connect()) as db:
            found = db.execute(
                "SELECT COUNT(*) FROM texts WHERE chat=? AND store=?", (chat, store)
            ).fetchone()
        return int(found[0])

    def chats(self) -> set[str]:
        with closing(self._connect()) as db:
            return {row[0] for row in db.execute("SELECT DISTINCT chat FROM texts")}

    def sweep(self, before: float, live: set[str], store: str) -> int:
        """Remove the texts of the wake *store* written before *before* whose row is not in
        *live*: a kill between the two writes left them. Never one of this process (its row
        may still be on its way in), nor one of another store, which this start did not read."""
        with closing(self._connect()) as db, db:
            gone = [
                (row[0],)
                for row in db.execute(
                    "SELECT id FROM texts WHERE at < ? AND store=?", (before, store)
                )
                if row[0] not in live
            ]
            db.executemany("DELETE FROM texts WHERE id=?", gone)
        return len(gone)


def _live_ids(wakes: ChatWakes) -> set[str]:
    """The ids of the rows still waiting (or parked) in the local wake store. Only a local
    store is written by this module, so its file is read directly. Blocking."""
    port = wakes._open()
    with port._store.transaction(write=False) as db:  # type: ignore[attr-defined]
        rows = db.execute(
            "SELECT dedupe FROM delivery WHERE done IS NULL AND sender=?",
            (port._account,),  # type: ignore[attr-defined]
        ).fetchall()
    return {row[0] for row in rows}


async def _record_lost(delivery_id: str, connection: str) -> None:
    """Say on the Webhooks page that *delivery_id* ended with no turn: its text is gone."""
    logger.warning("webhook wake inbox: %s ends with no turn: its text is gone", delivery_id)
    await asyncio.to_thread(
        webhooks.run_store().record,
        outcome=webhooks.OUTCOME_UNDELIVERED,
        name="",
        token_id=connection or None,
        delivered=False,
        detail=LOST,
    )


def store_of(entry: dict[str, Any]) -> str:
    """Which local wake store an entry names: its file and account."""
    return f"{entry.get('path')}#{entry.get('account')}"


class WakeWebhooks:
    """This gateway's webhook half of the wake inbox."""

    def __init__(self, orch: Any, texts: _Texts, started_at: float) -> None:
        self._orch = orch
        self._texts = texts
        self._started_at = started_at
        #: Rows this process is handing into a chat right now: a reader leaves them alone.
        self._handing: set[str] = set()
        #: Rows this process put in a chat's queue: acked once they leave it.
        self._handed: set[str] = set()
        self._cut: dict[str, float] = {}
        self._dropped: set[str] = set()
        self._writes: set[asyncio.Task] = set()
        #: Whether new messages are kept here (the setting); the reader side runs anyway.
        self.sending = False
        #: Queue places held by writes under way, per chat (:meth:`reserving`).
        self._reserved: dict[str, int] = {}
        #: The Bot handler this module started, when nothing else had (:meth:`ensure_bot_reader`).
        self._bots: Any = None

    # ── Sending ──

    def wakes(self) -> ChatWakes | None:
        wakes = getattr(self._orch, "_wakes", None)
        return wakes if wakes is not None and local_entry(wakes._entry) else None

    def waiting(self, chat: str) -> int:
        """How many of *chat*'s messages wait in this gateway's wake store. Blocking; raises
        a store error."""
        wakes = self.wakes()
        return self._texts.count(chat, store_of(wakes._entry)) if wakes is not None else 0

    def carded(self, slot: Any) -> int:
        """How many of *slot*'s queue cards are messages this process handed in and keeps."""
        return sum(
            1
            for entry in list(slot._queue)
            if (entry.get("meta") or {}).get(kept.DELIVERY_ID_META_KEY) in self._handed
        )

    def dropped_here(self, chat: str, delivery_id: str, at: float) -> bool:
        return delivery_id in self._dropped or at <= self._cut.get(chat, 0.0)

    @contextlib.asynccontextmanager
    async def reserving(self, chat: str) -> AsyncIterator[int]:
        """Hold one place in *chat*'s queue while a message is written: the places other
        writes hold right now, so two senders cannot both take the last one."""
        held = self._reserved.get(chat, 0)
        self._reserved[chat] = held + 1
        try:
            yield held
        finally:
            left = self._reserved.get(chat, 1) - 1
            if left:
                self._reserved[chat] = left
            else:
                self._reserved.pop(chat, None)

    def ensure_bot_reader(self) -> None:
        """Make sure something reads the Bots' inboxes: the MCP event source starts the Bot
        handler only when its own setting is on, and a webhook to a Bot needs it anyway."""
        from kiro_crew.channel_host.bot_inbox import PREFIX, BotInbox

        wakes = self.wakes()
        if wakes is None or PREFIX in getattr(wakes.reader, "_kinds", {PREFIX: None}):
            return
        if self._bots is None:
            self._bots = BotInbox(self._orch, lambda: getattr(self._orch, "_wakes", None))
        wakes.reader.add_reader(PREFIX, self._bots)

    async def keep(
        self,
        address: Conversation | str,
        chat: str,
        delivery_id: str,
        *,
        label: str,
        framed: str,
        untrusted: bool,
        admission: dict,
        history: str,
        target: dict[str, str],
        connection: str,
        cut_mark: str,
        at: float,
    ) -> str:
        """Store the text, then the row: ``""`` once both are on disk, else why not. A row
        that is not stored takes its text with it."""
        from kiro_crew.channel_host import held_text, wake_rights
        from kiro_crew.scheduling.chat_wakes import Conversation

        wakes = self.wakes()
        if wakes is None:
            return NOT_KEPT
        body = await asyncio.to_thread(
            _body, label, framed, untrusted, admission, history, target, connection, cut_mark
        )
        if body is None:
            return TOO_LARGE
        inbox = address.inbox if isinstance(address, Conversation) else address
        event = await asyncio.to_thread(
            lambda: wake_rights.signed_event(
                inbox,
                delivery_id,
                at,
                FIXED_LINE,
                follows=False,
                kind=EVENT_TYPE,
                own=False,
                extra={
                    "source": f"webhook:{connection}",
                    "cut": cut_mark,
                    # Names the hidden text as ``held_text`` does; this kind hands its rows
                    # over itself (``webhook_wake_inbox_boot.register_held``).
                    held_text.HELD_KEY: held_text.reference(HELD_KIND, delivery_id),
                },
            )
        )
        if "mac" not in event["data"]:
            return NOT_KEPT  # No signing key: nothing could tell it from an outside row.
        try:
            await asyncio.to_thread(
                self._texts.put, delivery_id, chat, inbox, store_of(wakes._entry), at, body
            )
        except (OSError, sqlite3.Error):
            logger.warning("webhook wake inbox: the text of %s was not kept", delivery_id)
            return NOT_KEPT
        try:
            await wakes._engine_for_write()  # The local store reads nothing until it runs.
            await wakes.send(address, event)
        except (ValueError, *STORE_ERRORS) as exc:
            logger.warning("webhook wake inbox: %s not kept: %s", delivery_id, exc)
            try:
                await asyncio.to_thread(self._texts.remove, delivery_id)
            except (OSError, sqlite3.Error):
                logger.warning("webhook wake inbox: the text of %s stays", delivery_id)
            return TOO_LARGE if isinstance(exc, Fault) and exc.code == "too_large" else NOT_KEPT
        return ""

    def handing(self, delivery_id: str) -> None:
        self._handing.add(delivery_id)

    def handed(self, delivery_id: str, status: str) -> None:
        """What the in-process hand of *delivery_id* gave: queued stays this process's
        until it leaves the queue; anything else is the readers' again."""
        self._handing.discard(delivery_id)
        if status == delivery.QUEUED:
            self._handed.add(delivery_id)

    # ── Receiving ──

    async def _let_go(self, delivery_id: str) -> None:
        """The row is let go now, or was acked with no hand-over: its text goes with it. One
        that cannot be removed now is removed by a later start's sweep, as its row is done."""
        self._handed.discard(delivery_id)
        self._handing.discard(delivery_id)
        try:
            await asyncio.to_thread(self._texts.remove, delivery_id)
        except (OSError, sqlite3.Error):
            logger.warning("webhook wake inbox: the text of %s stays until a start", delivery_id)

    async def _lost(self, delivery_id: str, connection: str) -> None:
        await _record_lost(delivery_id, connection)
        await self._let_go(delivery_id)

    async def receive(
        self,
        tab: str,
        address: str,
        message: Message,
        *,
        open_slot: Callable[[DashboardState], Any],
        is_for: Callable[[Any], bool] | None = None,
        history: str = "",
    ) -> NotNow | None:
        """Settle one row of *tab* (a chat's tab, or a Bot's own thread) that came from the
        inbox *address*; None once it is done with. *open_slot* loads or opens the slot it
        goes into; *is_for* says whether that slot is still the conversation the row was
        written for (a new chat can take a deleted one's tab and transcript name).
        *history* is that conversation's transcript, read when no slot is loaded. The
        rules are ``webhook_settle.settle``'s, shared with ``webhook_inbox``."""
        from kiro_crew.channel_host import wake_rights
        from kiro_crew.dashboard import webhook_settle

        event = message.event
        row, delivery_id = event.get("data") or {}, str(event["id"])
        at = float(row.get("due") or 0.0)  # Signed.
        state: DashboardState | None = getattr(self._orch, "dashboard_state", None)
        if state is None:
            return NotNow("the dashboard is not ready")
        if delivery_id in self._handing:
            return NotNow("it is being handed into its chat")
        if await asyncio.to_thread(wake_rights.event_follows, address, event) is None:
            # Only reached while the signing key cannot be read: it waits for one that can.
            return NotNow("its signature cannot be checked now")
        reader = _WakeReader(
            self,
            tab,
            address,
            # Unsigned: what the run list names a lost one by, never what decides a delivery.
            shown=str(row.get("source") or "").removeprefix("webhook:"),
            open_slot=open_slot,
            is_for=is_for,
            history=history,
        )
        return await webhook_settle.settle(reader, state, delivery_id, at)

    # ── Start ──

    async def start(self) -> None:
        """Sweep texts a kill left with no row in this store. Run once, before this process
        keeps any."""
        wakes = self.wakes()
        if wakes is None:
            return
        try:
            live = await asyncio.to_thread(_live_ids, wakes)
            swept = await asyncio.to_thread(
                self._texts.sweep, self._started_at, live, store_of(wakes._entry)
            )
            if not await asyncio.to_thread(self._texts.chats):
                # Nothing waits: what was dropped has nothing left to stop.
                await asyncio.to_thread(self._texts.keep_only, set())
        except (*STORE_ERRORS, ValueError) as exc:
            logger.warning("webhook wake inbox: start sweep not done: %s", exc)
            return
        if swept:
            logger.info("webhook wake inbox: removed %d texts with no row", swept)

    async def stop(self) -> None:
        await asyncio.gather(*self._writes, return_exceptions=True)
        wakes = getattr(self._orch, "_wakes", None)
        if self._bots is not None and wakes is not None:
            from kiro_crew.channel_host.bot_inbox import PREFIX

            if getattr(wakes.reader, "_kinds", {}).get(PREFIX) is self._bots:
                await wakes.reader.remove_reader(PREFIX)


class _WakeReader:
    """What ``webhook_settle.settle`` reads of this store: the row holds the id, the text is
    in :class:`_Texts`, bound to the inbox the row was written into."""

    name = "webhook wake inbox"
    unreadable = "the webhook texts cannot be read"
    read_errors: tuple[type[BaseException], ...] = (OSError, sqlite3.Error, ValueError)

    def __init__(
        self,
        inbox: WakeWebhooks,
        tab: str,
        address: str,
        *,
        shown: str,
        open_slot: Callable[[DashboardState], Any],
        is_for: Callable[[Any], bool] | None,
        history: str,
    ) -> None:
        self._inbox = inbox
        self.key = tab
        self._address = address
        self._shown = shown
        self._open_slot = open_slot
        self._is_for = is_for
        self._history = history

    def waits(self) -> None:
        return None  # The wake reader looks again on its own (``wake_batch``).

    async def done(self, delivery_id: str) -> None:
        await self._inbox._let_go(delivery_id)

    def handed(self, delivery_id: str) -> bool:
        return delivery_id in self._inbox._handed

    def card(self, delivery_id: str) -> None:
        self._inbox._handed.add(delivery_id)

    def dropped_here(self, delivery_id: str, at: float) -> bool:
        return self._inbox.dropped_here(self.key, delivery_id, at)

    async def read(self, delivery_id: str, at: float) -> tuple[bool, Any]:
        from kiro_crew.dashboard.webhook_settle import Held

        texts = self._inbox._texts
        dropped = self.dropped_here(delivery_id, at) or await asyncio.to_thread(
            texts.holds, self.key, delivery_id, at
        )
        data = await asyncio.to_thread(texts.get, delivery_id, self._address)
        if data is None:
            return dropped, None
        return dropped, Held(
            label=str(data.get("label") or ""),
            read_text=lambda: _framed(data),
            untrusted=bool(data.get("untrusted")),
            admission=dict(data.get("admission") or {}),
            history=str(data.get("history") or ""),
            target=dict(data.get("target") or {}),
            # The hidden record's: the row's copies are unsigned.
            connection=str(data.get("connection") or ""),
            live={"cut": str(data.get("cut") or ""), "due": at},
        )

    async def missing(self, state: DashboardState, slot: Any, delivery_id: str) -> NotNow | None:
        """Its text is gone. A kill between the let go and the ack leaves a row whose chat
        holds it: read in the loaded slot's transcript, else the conversation's own. Else it
        ends once, recorded as lost."""
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        saved_in = slot_history_key(slot) if slot is not None else self._history
        try:
            if saved_in and await kept._row_saved(state, saved_in, delivery_id):
                await self._inbox._let_go(delivery_id)
                return None
        except OSError:
            return NotNow("the chat's file cannot be read")
        await self._inbox._lost(delivery_id, self._shown)
        return None

    async def open_slot(self, state: DashboardState) -> Any:
        return await self._open_slot(state)

    def is_for(self, slot: Any, held: Any, app: str) -> bool:
        from kiro_crew.dashboard import webhook_delivery as delivery_api

        if app and held.target.get("kind") == delivery_api.TARGET_CHAT and slot._app != app:
            return False
        return self._is_for is None or self._is_for(slot)


# ── POST /api/hooks/send with the setting on ──


def _conversation(slot: Any) -> Conversation | None:
    """*slot*'s conversation, or None before its transcript has a first saved line.

    shortcut: such a tab has no inbox address. Idle, its message starts at once on the old
    path; busy (its first turn before its first save), the message is refused (503). No
    save path gives the slot its saved identity without a first row
    (``_persist_birth_line`` writes the line but leaves the slot's disk key unset); upgrade
    once one does."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    return conversation_of(slot)


def _full(inbox: WakeWebhooks, slot: Any, waiting: int, held: int) -> bool:
    """Whether *slot*'s queue has no place left: its own entries, the messages waiting
    here and the places writes under way hold, each counted once."""
    from kiro_crew.dashboard.handlers.webhook_connections import _others
    from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES

    return _others(slot) + waiting + held >= MAX_LIVE_QUEUE_ENTRIES


async def send(
    state: DashboardState, target: dict[str, str], entry: dict[str, Any], call: Any, text: str
) -> delivery.Delivery | None:
    """Deliver one admitted call's *text* through the wake inbox; None when it takes the
    old path: the setting is off or not usable here, a new chat, a chat whose transcript
    cannot be saved, or an idle chat's message too large to keep. With the setting on and
    its store not open (starting, or failed), a chat's or Bot's message is refused (503),
    never held in memory only."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    kind = target["kind"]
    if kind not in (delivery.TARGET_CHAT, delivery.TARGET_BOT):
        return None  # A new chat starts at once or not at all: nothing would wait.
    inbox = _running
    if _starting or _failed:
        return delivery.Delivery(refused=delivery.NOT_NOW)
    if inbox is None or not inbox.sending or inbox.wakes() is None:
        return None
    if kind == delivery.TARGET_BOT:
        return await _send_bot(inbox, state, target, entry, call, text)
    admitted = await delivery.admit_message(
        state,
        target,
        label=str(entry.get("label") or ""),
        text=text,
        instruction=str(entry.get("instruction") or ""),
        created_by=str(entry.get("created_by") or ""),
    )
    if isinstance(admitted, delivery.Delivery):
        return admitted
    slot = admitted.slot
    session_key = effective_session_key(slot)
    conv = _conversation(slot)
    if conv is None:
        if slot.running or slot._queue:
            from kiro_crew.dashboard.handlers.webhook_connections import _inbox_on

            if _inbox_on():
                return None  # ``channel_servers.webhook_inbox`` keeps one that waits.
            # Its first turn runs before its first save: nowhere to keep it, so not now.
            return delivery.Delivery(refused=delivery.NOT_NOW, session_key=session_key)
        # Idle: its turn starts at once, or nothing here can keep it.
        return await _start_only(state, admitted, call, delivery.NOT_NOW)
    delivery_id = kept.new_id()
    # Marked before the row exists: a reader the write wakes leaves it to this hand, which
    # gives it back on every way out, an error and a cancel too.
    inbox.handing(delivery_id)
    status = ""
    try:
        async with inbox.reserving(slot.key) as held:
            try:
                waiting = await asyncio.to_thread(inbox.waiting, slot.key)
            except (OSError, sqlite3.Error):
                return delivery.Delivery(refused=delivery.NOT_NOW, session_key=session_key)
            idle = not (slot.running or slot._queue or waiting or held)
            if not idle and _full(inbox, slot, waiting, held):
                return delivery.Delivery(refused=delivery.QUEUE_FULL, session_key=session_key)
            refusal = await inbox.keep(
                conv,
                slot.key,
                delivery_id,
                label=admitted.label,
                framed=admitted.framed,
                untrusted=admitted.untrusted,
                admission=admitted.admission,
                history=_history(slot),
                target=target,
                connection=call.token_id,
                cut_mark=call.cut_mark,
                at=call.admitted_at,
            )
        if refusal:
            if refusal == TOO_LARGE and idle:
                # An idle chat takes it now, as it does today, or nothing here keeps it.
                return await _start_only(state, admitted, call, delivery.TOO_LARGE_TO_KEEP)
            refused = delivery.TOO_LARGE_TO_KEEP if refusal == TOO_LARGE else delivery.NOT_NOW
            return delivery.Delivery(refused=refused, session_key=session_key)
        if waiting > inbox.carded(slot):
            # Older messages wait for this chat with no card yet (kept by an earlier life):
            # the reader hands them over in order. Each one already a card leaves room.
            return delivery.Delivery(status=delivery.QUEUED, session_key=session_key)
        at = call.admitted_at
        result = await delivery.deliver_admitted(
            state,
            admitted,
            connection=call.token_id,
            cut_mark=call.cut_mark,
            delivery_id=delivery_id,
            admit=lambda: not inbox.dropped_here(slot.key, delivery_id, at),
        )
        status = result.status
        if result.status:
            return result
        # Kept: the reader hands it over once the chat can take it.
        return delivery.Delivery(status=delivery.QUEUED, session_key=session_key)
    finally:
        # A card this hand put in the queue stays this process's, whatever ended the hand.
        inbox.handed(delivery_id, delivery.QUEUED if kept.queued(slot, delivery_id) else status)


async def _start_only(
    state: DashboardState, admitted: delivery.Admitted, call: Any, refused: str
) -> delivery.Delivery | None:
    """An idle chat's message the wake inbox cannot keep (no saved first line yet, or too
    large). None when ``channel_servers.webhook_inbox`` runs: its path keeps one that has
    to wait. Else it starts a turn now, or is taken back and refused (*refused*), so a
    ``queued`` answer never rests on memory only (a drain held by memory preparation)."""
    from kiro_crew.dashboard import webhook_queue
    from kiro_crew.dashboard.handlers.webhook_connections import _inbox_on

    if _inbox_on():
        return None
    delivery_id = kept.new_id()
    result = await delivery.deliver_admitted(
        state,
        admitted,
        connection=call.token_id,
        cut_mark=call.cut_mark,
        delivery_id=delivery_id,
    )
    if result.status != delivery.QUEUED:
        return result
    from kiro_crew.channel_host.deliver import _holds_delivery

    async with admitted.slot._lock:
        taken = webhook_queue.drop_delivery(state, delivery_id)
        started = not taken and _holds_delivery(admitted.slot.messages, delivery_id)
    if started:
        # It left the queue meanwhile and its turn holds it.
        return delivery.Delivery(status=delivery.STARTED, session_key=result.session_key)
    # Taken back, or dropped meanwhile with no turn (its connection ended): not kept.
    return delivery.Delivery(refused=refused, session_key=result.session_key)


def _history(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    return slot_history_key(slot)


async def _send_bot(
    inbox: WakeWebhooks,
    state: DashboardState,
    target: dict[str, str],
    entry: dict[str, Any],
    call: Any,
    text: str,
) -> delivery.Delivery:
    """A Bot's message: admitted as today (its own thread opened, the audience taken),
    kept, and left to the Bot handler. A Bot that is deleted or unknown is refused now."""
    from kiro_crew.channel_host.bot_inbox import address_of
    from kiro_crew.dashboard.chat_utils import effective_session_key

    admitted = await delivery.admit_message(
        state,
        target,
        label=str(entry.get("label") or ""),
        text=text,
        instruction=str(entry.get("instruction") or ""),
        created_by=str(entry.get("created_by") or ""),
    )
    if isinstance(admitted, delivery.Delivery):
        return admitted
    slot = admitted.slot
    session_key = effective_session_key(slot)
    inbox.ensure_bot_reader()
    address = address_of(target["id"])
    async with inbox.reserving(slot.key) as held:
        try:
            waiting = await asyncio.to_thread(inbox.waiting, slot.key)
        except (OSError, sqlite3.Error):
            return delivery.Delivery(refused=delivery.NOT_NOW, session_key=session_key)
        if _full(inbox, slot, waiting, held):
            return delivery.Delivery(refused=delivery.QUEUE_FULL, session_key=session_key)
        refusal = await inbox.keep(
            address,
            slot.key,
            kept.new_id(),
            label=admitted.label,
            framed=admitted.framed,
            untrusted=admitted.untrusted,
            admission=admitted.admission,
            history=_history(slot),
            target=target,
            connection=call.token_id,
            cut_mark=call.cut_mark,
            at=call.admitted_at,
        )
    if refusal:
        refused = delivery.TOO_LARGE_TO_KEEP if refusal == TOO_LARGE else delivery.NOT_NOW
        return delivery.Delivery(refused=refused, session_key=session_key)
    return delivery.Delivery(status=delivery.QUEUED, session_key=session_key)


# ── The hooks the wake readers, the cancel and the Stop call ──


async def receive_chat(chat: Conversation, message: Message) -> NotNow | None:
    """A reader's row of a chat (``channel_host.wake_receiver``)."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    inbox = _running
    if inbox is None:
        return await _not_running(chat.inbox, message)

    async def open_slot(state: DashboardState) -> Any:
        return await delivery._load_chat(state, chat.tab)

    return await inbox.receive(
        chat.tab,
        chat.inbox,
        message,
        open_slot=open_slot,
        is_for=lambda slot: conversation_of(slot) == chat,
        history=chat.history,
    )


async def receive_bot(tab: str, slug: str, message: Message, *, history: str = "") -> NotNow | None:
    """A Bot handler's row of the Bot *slug*, whose own thread is *tab* and transcript
    *history* (``channel_host.bot_inbox``)."""
    from kiro_crew.channel_host.bot_inbox import address_of

    inbox = _running
    if inbox is None:
        return await _not_running(address_of(slug), message)

    async def open_slot(state: DashboardState) -> Any:
        return await delivery._open_bot(state, slug)

    return await inbox.receive(tab, address_of(slug), message, open_slot=open_slot, history=history)


async def _not_running(address: str, message: Message) -> NotNow | None:
    """A row of the inbox *address* while this side is not up (an LTS build, a store that
    cannot be opened, or the start not done yet): it waits, holding only the webhook
    messages behind it (``wake_batch.Row.holds_kind``). A row this gateway signed for
    *address* whose texts file is not there at all is gone for good: it ends once,
    recorded as lost. One whose signature cannot be checked now (an unreadable key) is
    never acked, recorded or removed: it waits."""
    from kiro_crew.channel_host import wake_rights

    if await asyncio.to_thread(wake_rights.event_follows, address, message.event) is None:
        return NotNow("its signature cannot be checked now")
    if await asyncio.to_thread(webhook_wake_inbox_boot.has_texts):
        return NotNow("webhook messages are not started")
    row = message.event.get("data") or {}
    await _record_lost(
        str(message.event["id"]), str(row.get("source") or "").removeprefix("webhook:")
    )
    return None


async def texts_gone(event_ids: list[str]) -> None:
    """These rows were acknowledged with no hand-over: remove their texts. One that cannot
    be removed now goes at a later start's sweep, as its row is done."""
    if _running is not None:
        for delivery_id in event_ids:
            await _running._let_go(delivery_id)
        return
    try:
        texts = await asyncio.to_thread(_drops)
        for delivery_id in event_ids if texts is not None else ():
            await asyncio.to_thread(texts.remove, delivery_id)  # type: ignore[union-attr]
    except (OSError, sqlite3.Error):
        logger.warning("webhook wake inbox: texts of dropped rows stay until a start")


def _drops() -> _Texts | None:
    """Where a drop is written: the running store, else the file an earlier life left (its
    reader is not up yet, or failed), else nowhere, as nothing of it can wait. Blocking."""
    if _running is not None:
        return _running._texts
    if not webhook_wake_inbox_boot.has_texts():
        return None
    try:
        return _Texts(texts_path())
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) or _store != "":
            raise
        return None  # no store runs here, and that file is no database: nothing in it can run


async def held_for(chat: str) -> dict[str, str]:
    """:meth:`_Texts.held_for` of this gateway's wake store, also when the reader failed. Raises a
    store error, and while nobody knows which store that is."""
    texts = await asyncio.to_thread(_drops)
    if texts is None:
        return {}
    if _store is None:
        raise OSError("the wake store is not known yet")
    return await asyncio.to_thread(texts.held_for, chat, _store)


async def drop_card(chat: str, delivery_id: str) -> bool:
    """A person cancelled the waiting message *delivery_id*: recorded before that is
    confirmed. False when it could not be written: keep the card."""
    try:
        texts = await asyncio.to_thread(_drops)
        if texts is not None:
            await asyncio.to_thread(texts.drop, chat, delivery_id)
    except (OSError, sqlite3.Error):
        logger.warning("webhook wake inbox %s: the cancel of %s was not written", chat, delivery_id)
        return False
    if _running is not None:
        _running._dropped.add(delivery_id)
        _running._handed.discard(delivery_id)
    return True


#: A rewind's drop writes under way, by chat: :func:`drops_written` awaits them.
_drop_writes: dict[str, asyncio.Task[bool]] = {}


def note_dropped(chat: str, entries: list[dict[str, Any]]) -> None:
    """The chat discarded these queue entries (a rewind, from code that cannot wait): none
    runs from this process from now on, and the drops are written off the loop by a task
    started now, which the rewind awaits before it answers (:func:`drops_written`)."""
    ids = kept._ids(entries)
    if not ids:
        return
    if _running is not None:
        _running._dropped.update(ids)

    def write() -> bool:
        try:
            texts = _drops()
            for delivery_id in ids if texts is not None else ():
                texts.drop(chat, delivery_id)  # type: ignore[union-attr]
        except (OSError, sqlite3.Error):
            logger.warning("webhook wake inbox %s: a rewind's drops were not written", chat)
            return False
        return True

    before = _drop_writes.get(chat)

    async def written() -> bool:
        earlier = await before if before is not None else True
        return await asyncio.to_thread(write) and earlier

    _drop_writes[chat] = asyncio.get_running_loop().create_task(
        written(), name=f"webhook-wake-drop-{chat}"
    )


async def drops_written(chat: str) -> bool:
    """Whether the drops a rewind of *chat* noted are on disk; True when it noted none."""
    task = _drop_writes.get(chat)
    if task is None:
        return True
    done = await asyncio.shield(task)
    if _drop_writes.get(chat) is task:
        del _drop_writes[chat]
    return done


def note_hard_stop(chat: str, at: float) -> None:
    inbox = _running
    if inbox is not None:
        inbox._cut[chat] = max(at, inbox._cut.get(chat, 0.0))


async def on_hard_stop(chat: str, at: float) -> bool:
    """Write the cutoff of a hard Stop, also while the reader is not up: False when it could
    not be written."""
    try:
        texts = await asyncio.to_thread(_drops)
        if texts is not None:
            await asyncio.to_thread(texts.cut, chat, at)
    except (OSError, sqlite3.Error):
        logger.warning("webhook wake inbox %s: the Stop cutoff was not written", chat)
        return False
    return True


def running() -> WakeWebhooks | None:
    return _running


def mark_starting() -> None:
    """The gateway will start this with the setting on: until it does, or finds it cannot,
    a message is refused, never held in memory only."""
    global _starting
    _starting = True


async def start_webhook_wake_inbox(
    orch: Any, *, switched_on: bool, wakes_expected: bool = False
) -> None:
    """Start the reader side (and with *switched_on* the writer side) after the chat wakes
    started. Not in an LTS build; not for a wake inbox that is not a local file: then a
    message takes the old path. With the setting on, a store that cannot be opened refuses
    every chat's and Bot's message until a restart."""
    global _starting
    try:
        await _start(orch, switched_on, wakes_expected)
    finally:
        _starting = False


async def _start(orch: Any, switched_on: bool, wakes_expected: bool) -> None:
    global _running, _failed, _store
    from kiro_crew.edition_locks import locked_off

    _failed, _store = False, None
    if locked_off():
        _store = ""
        if switched_on:
            logger.warning("%s is ignored in this build", SWITCH)
        return
    wakes = getattr(orch, "_wakes", None)
    if wakes is None and wakes_expected:
        # The local chat inbox should run and did not start: refused, never memory only.
        logger.warning("%s: the chat inbox did not start, so messages are refused", SWITCH)
        _failed = switched_on
        return
    if wakes is None or not local_entry(wakes._entry):
        _store = ""
        if switched_on:
            logger.warning("%s: no local chat inbox runs, so messages take the old path", SWITCH)
        return
    _store = store_of(wakes._entry)
    try:
        texts = await asyncio.to_thread(_Texts, texts_path())
        inbox = WakeWebhooks(orch, texts, time.time())
        await inbox.start()
        if switched_on or bool(await asyncio.to_thread(texts.chats)):
            await wakes._engine_for_write()  # Its reader runs while a message waits.
            inbox.ensure_bot_reader()
    except (*STORE_ERRORS, ValueError) as exc:
        logger.warning("webhook wake inbox not started: %s", exc)
        _failed = switched_on
        return
    inbox.sending = switched_on
    _running = inbox


async def stop_webhook_wake_inbox() -> None:
    global _running
    inbox, _running = _running, None
    if inbox is not None:
        await inbox.stop()
