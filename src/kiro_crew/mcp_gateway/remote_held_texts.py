"""The text of a remote MCP row's events, kept hidden until the inbox lets go of it.

A remote server's event comes through one chat's sign-in. The chat inbox file is readable
inside the sandbox (``channel-host/``), so the row's send keeps the wake's text here, in
``events/`` (HIDDEN), and sends the inbox a fixed line and a reference
(:mod:`kiro_crew.channel_host.held_text`). The Receiver reads the text back at hand-over
and tells :meth:`EventHeldTexts.let_go` once the inbox let go of the row.

What is kept: the reference (the inbox event's own id, a pure function of the row and the
``eventId``), the row and the address it is for, for a Bot's row its ``bot_id``, the text,
and when it was kept; and for each remote row, for good, that it is remote and the url and
sign-in it was admitted with. No log line names the text.

A text goes only when the inbox let go of its row. shortcut: a ``let_go`` missed (a crash
between the inbox's ack and the delete) keeps that text, and it counts toward its row's
cap; reclaim such texts once the inbox can say whether one delivery still waits.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from kiro_crew._sqlite_compat import sqlite3

logger = logging.getLogger(__name__)

#: The kind these references are registered under.
KIND = "mcp-event"
#: The file beside ``events.db``.
FILENAME = "held-texts.db"
#: Set on every event a remote row stores: its outbox entry is sent held on its own
#: word, whatever the store and its marks say.
HELD_FLAG = "heldRemote"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS held (
  ref TEXT PRIMARY KEY, row_id TEXT NOT NULL, address TEXT NOT NULL,
  text TEXT NOT NULL, kept REAL NOT NULL, settled INTEGER NOT NULL DEFAULT 0,
  owner TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS held_row ON held(row_id);
CREATE TABLE IF NOT EXISTS remote_row (
  row_id TEXT PRIMARY KEY, url TEXT NOT NULL, sign_in TEXT NOT NULL, made REAL NOT NULL,
  kept REAL NOT NULL);
"""


class EventHeldTexts:
    """The held texts of one data home's remote rows. Blocking."""

    def __init__(
        self,
        path: Path,
        *,
        on_lost: Optional[Callable[[str], None]] = None,
        owes: Optional[Callable[[str], bool]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._on_lost = on_lost
        #: Whether the outbox entry a ref was sent for is still there (its send may be
        #: tried again). Blocking. None: never.
        self._owes = owes
        self._clock = clock
        self._lock = threading.Lock()
        #: Whether the file and its tables exist: made by the first write only, so an
        #: install that never had a remote row never gets the file.
        self._ready = False

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def _run(self, sql: str, args: tuple[Any, ...] = (), *, write: bool = False) -> list[Any]:
        with self._lock:
            if not self._ready:
                if not write and not self._path.exists():
                    return []  # no file: no remote row was ever made here
                self._path.parent.mkdir(parents=True, exist_ok=True)
                db = self._db()
                try:
                    db.executescript(_SCHEMA)
                    columns = {str(c["name"]) for c in db.execute("PRAGMA table_info(held)")}
                    if "owner" not in columns:
                        # A file an earlier build made: its texts have no owner.
                        db.execute("ALTER TABLE held ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
                finally:
                    db.close()
                self._ready = True
            db = self._db()
            try:
                return db.execute(sql, args).fetchall()
            finally:
                db.close()

    # -- the sender's side --------------------------------------------------------

    def put(self, ref: str, row_id: str, address: str, text: str, owner: str = "") -> None:
        """Keep *text* under *ref* for *address*, and for a Bot's row its *owner* (the
        row's ``bot_id``); the same *ref* again keeps the first, and one whose wake settled
        while its entry was still owed keeps nothing."""
        self._run(
            "INSERT OR IGNORE INTO held(ref, row_id, address, text, kept, owner) "
            "VALUES(?,?,?,?,?,?)",
            (ref, row_id, address, text, self._clock(), owner),
            write=True,
        )

    def has(self, ref: str) -> bool:
        return bool(self._run("SELECT 1 FROM held WHERE ref=? AND settled=0", (ref,)))

    def prune(self, row_id: str) -> None:
        """Remove *row_id*'s settled refs whose outbox entry is gone (sent and heard, or
        the row ended): none of them can be sent again."""
        for found in self._run("SELECT ref FROM held WHERE row_id=? AND settled=1", (row_id,)):
            ref = str(found["ref"])
            if self._owes is None or not self._owes(ref):
                self._run("DELETE FROM held WHERE ref=? AND settled=1", (ref,), write=True)

    def mark(
        self, row_id: str, url: str, sign_in: str, made: float, *, replace: bool = False
    ) -> None:
        """Record for good that *row_id* is a remote row, admitted for *url* under
        *sign_in* as the subscription made at *made* (the row's ``created``): written
        before the row stores any event, so a later start can tell the server moved or
        the binding is an earlier subscription's. A row id names one (session, address,
        server, event, arguments); the first binding stays unless *replace* (a subscribe
        call)."""
        sql = (
            "INSERT INTO remote_row(row_id, url, sign_in, made, kept) VALUES(?,?,?,?,?) "
            "ON CONFLICT(row_id) DO UPDATE SET url=excluded.url, sign_in=excluded.sign_in, "
            "made=excluded.made"
            if replace
            else "INSERT OR IGNORE INTO remote_row(row_id, url, sign_in, made, kept) "
            "VALUES(?,?,?,?,?)"
        )
        self._run(sql, (row_id, url, sign_in, made, self._clock()), write=True)

    def is_marked(self, row_id: str) -> bool:
        """Whether *row_id* was ever a remote row. Raises when the store cannot be read, so
        its entry stays owed instead of going out plain."""
        return bool(self._run("SELECT 1 FROM remote_row WHERE row_id=?", (row_id,)))

    def binding(self, row_id: str) -> Optional[tuple[str, str, float]]:
        """The (url, sign-in, made) *row_id* is bound to, None before its mark."""
        found = self._run("SELECT url, sign_in, made FROM remote_row WHERE row_id=?", (row_id,))
        if not found:
            return None
        return str(found[0]["url"]), str(found[0]["sign_in"]), float(found[0]["made"])

    def count(self, row_id: str) -> int:
        """How many texts of *row_id* the inbox still holds a reference to."""
        found = self._run("SELECT count(*) AS n FROM held WHERE row_id=? AND settled=0", (row_id,))
        return int(found[0]["n"]) if found else 0

    # -- ``held_text.HeldTexts`` ---------------------------------------------------

    def text(self, ref: str, address: str) -> Optional[str]:
        if not self._path.exists():
            # A reference with no file cannot be told apart from a store not there yet:
            # raised, so its row waits instead of being read as gone.
            raise FileNotFoundError(str(self._path))
        found = self._run(
            "SELECT text, owner FROM held WHERE ref=? AND address=? AND settled=0", (ref, address)
        )
        if not found:
            return None
        if not _owner_is_now(address, str(found[0]["owner"])):
            return None  # another Bot's text: never handed to the Bot at that address now
        return str(found[0]["text"])

    def let_go(self, ref: str, address: str) -> None:
        """The text goes. While its outbox entry is still there (the inbox stored the
        wake, the outbox did not hear), the ref stays settled with no text, so the
        entry's retried send keeps none again; :meth:`prune` removes it after."""
        if self._owes is not None and self._owes(ref):
            self._run(
                "UPDATE held SET settled=1, text='' WHERE ref=? AND address=?",
                (ref, address),
                write=True,
            )
            return
        self._run("DELETE FROM held WHERE ref=? AND address=?", (ref, address), write=True)

    def lost(self, ref: str, address: str) -> None:
        """Logged, and *on_lost* told with the ref (:func:`row_of` names its row)."""
        logger.warning("events: the text of %s was gone when its chat took it", ref)
        if self._on_lost is not None:
            self._on_lost(ref)


def _owner_is_now(address: str, owner: str) -> bool:
    """Whether a text kept for *owner* may go to the inbox *address*: a chat's always; a
    Bot's only while *owner* (kept here at the send, never read from the inbox event) is
    the ``bot_id`` of the Bot at that address now. Raises when that cannot be told, so the
    row waits. Blocking."""
    from kiro_crew.channel_host.bot_id import current_owner
    from kiro_crew.channel_host.bot_inbox import slug_in

    slug = slug_in(address)
    if slug is None:
        return True
    now = current_owner(slug)
    if now is None:
        raise RuntimeError("the bot_id at this address cannot be read now")
    return bool(owner) and owner == now


def existing_store() -> Optional[EventHeldTexts]:
    """This data home's held texts when the file exists, else None (its rows then wait:
    a missing file cannot tell): opened by :mod:`kiro_crew.channel_host.held_text` on the
    first read of :data:`KIND` while the MCP source has not registered its own."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.resource_event_sink import store_path

    path = store_path(data_home()).parent / FILENAME
    return EventHeldTexts(path) if path.exists() else None


def head_event(rows: Any, row_id: str) -> tuple[str, dict[str, Any]]:
    """The inbox id and the event of *row_id*'s outbox head (the sender sends the head
    alone, so only it can be in flight); ``("", {})`` when the head is no event.
    Blocking."""
    from kiro_crew.events.mcp_source import occurrence_of

    head = rows.outbox_head(row_id)
    body = head[1] if head is not None else None
    event = body.get("event") if isinstance(body, dict) else None
    if not isinstance(event, dict) or not isinstance(event.get("eventId"), str):
        return "", {}
    return f"evt_{row_id}_{occurrence_of(event['eventId'])}", event


def _head_is_held(rows: Any, row_id: str, event_id: str) -> bool:
    """Whether the outbox entry *event_id* sends carries :data:`HELD_FLAG`. Blocking."""
    ref, event = head_event(rows, row_id)
    return bool(ref) and ref == event_id and event.get(HELD_FLAG) is True


def row_of(ref: str) -> str:
    """The row id a reference names: ``evt_<row id>_<occurrence>`` (``signed_event``)."""
    if not ref.startswith("evt_"):
        return ""
    row, _, occurrence = ref[len("evt_") :].rpartition("_")
    return row if row and occurrence else ""


def id_digest(event_id: str) -> str:
    """What the inbox payload says of an ``eventId``: a digest, never the id's own text."""
    return "sha256:" + hashlib.sha256(event_id.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def fixed_line(row: dict[str, Any]) -> str:
    """The text an inbox event of a remote row carries: no server text in it, untrusted
    by its frame. An older build shows this line."""
    source = row["source"]
    return (
        f"[Subscription {row['id']}] An untrusted MCP event of {source.get('event', '')!s} "
        f"on {source.get('server', '')!s} came; its text is kept by this gateway and shown "
        "only when this chat takes it."
    )


def holding_sender(
    send: Callable[[str, dict[str, Any]], Awaitable[Any]],
    build: Callable[..., dict[str, Any]],
    texts: EventHeldTexts,
    rows: Any,
) -> Callable[[str, dict[str, Any]], Awaitable[Any]]:
    """*send* (``McpSource``'s ``async_send``, the chat inbox), with a marked row's event
    wake held (:meth:`EventHeldTexts.mark`): its text kept in *texts*, and the inbox
    sent the same event built again by *build* with the fixed line, the eventId as a
    digest and a reference. Every other send (a local row's, a notice) goes as it came.

    Every store call runs off the loop. A store that cannot be read or written raises
    here, before anything is sent, so the entry stays owed in the row and is sent again
    later, never plain. *rows* is the source's ``LocalEvents``."""
    from kiro_crew.channel_host import held_text
    from kiro_crew.events import bot_rows

    async def held_send(address: str, event: dict[str, Any]) -> Any:
        found = event.get("data")
        data: dict[str, Any] = found if isinstance(found, dict) else {}
        found = data.get("payload")
        payload: dict[str, Any] = found if isinstance(found, dict) else {}
        event_id = str(event.get("id") or "")
        row_id = row_of(event_id)
        if "eventId" not in payload or not row_id:
            return await send(address, event)
        await asyncio.to_thread(texts.prune, row_id)
        if not await asyncio.to_thread(texts.is_marked, row_id):
            if not await asyncio.to_thread(_head_is_held, rows, row_id, event_id):
                return await send(address, event)
        row = await asyncio.to_thread(rows.get, row_id)
        if row is None:
            # Ended and gone with this entry still owed: built from what the entry says.
            source = {"kind": "mcp", "server": payload.get("server"), "event": payload.get("event")}
            row = {"id": row_id, "to": address, "grant": "", "source": source}
        occurrence = event_id[len(f"evt_{row_id}_") :]
        quiet = {**payload, "eventId": id_digest(str(payload["eventId"]))}
        due = float(data.get("due") or 0.0)
        sent = await asyncio.to_thread(build, row, occurrence, fixed_line(row), quiet, due)
        if "mac" not in sent.get("data", {}):
            # The Receiver reads a reference only on a signed event: an unsigned one would
            # stand for the text for good. It stays owed until the key can be read.
            raise RuntimeError("the wake cannot be signed now; it is sent once it can")
        # The same id, a pure function of the row and the eventId: committed before the
        # reference is sent, so a send that fails sends the same ref again.
        ref = str(sent["id"])
        owner = bot_rows.owner_of(row)
        await asyncio.to_thread(texts.put, ref, row_id, address, str(data.get("text") or ""), owner)
        sent["data"][held_text.HELD_KEY] = held_text.reference(KIND, ref)
        return await send(address, sent)

    return held_send
