"""The text of a remote MCP row's events, kept hidden until the inbox lets go of it.

A remote server's event comes through one chat's sign-in. The chat inbox file is readable
inside the sandbox (``channel-host/``), so the row's sender keeps the wake's text here,
in ``events/`` (HIDDEN), and sends the inbox a fixed line and a reference
(:mod:`kiro_crew.channel_host.held_text`). The Receiver reads the text back at hand-over
and tells :meth:`EventHeldTexts.let_go` once the inbox let go of the row.

What is kept: the reference (the inbox event's own id, a pure function of the row and the
``eventId``), the row and the address it is for, the text, and when it was kept. No log
line names the text.

A missed ``let_go`` (a crash between the inbox's ack and the delete) leaves a text behind:
every text older than :data:`KEEP_SECS` goes at start and at each ``let_go``.
shortcut: such a text stays up to :data:`KEEP_SECS`; upgrade when the inbox can answer
whether one delivery still waits.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The kind these references are registered under.
KIND = "mcp-event"
#: The file beside ``events.db``.
FILENAME = "held-texts.db"
#: As long as the inbox keeps a finished row's id (``portable_events.store``).
KEEP_SECS = 14 * 86400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS held (
  ref TEXT PRIMARY KEY, row_id TEXT NOT NULL, address TEXT NOT NULL,
  text TEXT NOT NULL, kept REAL NOT NULL);
CREATE INDEX IF NOT EXISTS held_row ON held(row_id);
"""


class EventHeldTexts:
    """The held texts of one data home's remote rows. Blocking."""

    def __init__(
        self,
        path: Path,
        *,
        on_lost: Optional[Callable[[str], None]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._on_lost = on_lost
        self._clock = clock
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)
        self.sweep()

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            db = self._db()
            try:
                return db.execute(sql, args).fetchall()
            finally:
                db.close()

    # -- the sender's side --------------------------------------------------------

    def put(self, ref: str, row_id: str, address: str, text: str) -> None:
        """Keep *text* under *ref* for *address*; the same *ref* again keeps the first."""
        self._run(
            "INSERT OR IGNORE INTO held(ref, row_id, address, text, kept) VALUES(?,?,?,?,?)",
            (ref, row_id, address, text, self._clock()),
        )

    def count(self, row_id: str) -> int:
        """How many texts of *row_id* the inbox still holds a reference to."""
        found = self._run("SELECT count(*) AS n FROM held WHERE row_id=?", (row_id,))
        return int(found[0]["n"]) if found else 0

    def sweep(self) -> None:
        """Remove every text older than :data:`KEEP_SECS`."""
        self._run("DELETE FROM held WHERE kept < ?", (self._clock() - KEEP_SECS,))

    # -- ``held_text.HeldTexts`` ---------------------------------------------------

    def text(self, ref: str, address: str) -> Optional[str]:
        found = self._run("SELECT text FROM held WHERE ref=? AND address=?", (ref, address))
        return str(found[0]["text"]) if found else None

    def let_go(self, ref: str) -> None:
        self._run("DELETE FROM held WHERE ref=?", (ref,))
        self.sweep()

    def lost(self, ref: str, address: str) -> None:
        """Logged, and *on_lost* told with the ref (:func:`row_of` names its row)."""
        logger.warning("events: the text of %s was gone when its chat took it", ref)
        if self._on_lost is not None:
            self._on_lost(ref)


def existing_store() -> Optional[EventHeldTexts]:
    """This data home's held texts when the file exists, else None: opened by
    :mod:`kiro_crew.channel_host.held_text` on the first read of :data:`KIND` while the MCP
    source has not registered its own (it is off, or not started yet)."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.resource_event_sink import store_path

    path = store_path(data_home()).parent / FILENAME
    return EventHeldTexts(path) if path.exists() else None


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


def holding_builder(
    build: Callable[..., dict[str, Any]],
    is_remote: Callable[[dict[str, Any]], bool],
    texts: EventHeldTexts,
) -> Callable[..., dict[str, Any]]:
    """*build* (``McpSource``'s ``build_event``), with a remote row's event wake held: its
    text kept in *texts* and the inbox event carrying the fixed line and a reference. Every
    other entry (a local row's, a notice) is built as before."""
    from kiro_crew.channel_host import held_text

    def build_event(
        row: dict[str, Any], occurrence: str, text: str, payload: dict[str, Any], due: float
    ) -> dict[str, Any]:
        if "eventId" not in payload or not is_remote(row):
            return build(row, occurrence, text, payload, due)
        quiet = {**payload, "eventId": id_digest(str(payload["eventId"]))}
        sent = build(row, occurrence, fixed_line(row), quiet, due)
        # The event's own id, a pure function of the row and the eventId: kept before the
        # reference is sent, so a send that fails sends the same ref again.
        ref = str(sent["id"])
        texts.put(ref, row["id"], row["to"], text)
        sent["data"][held_text.HELD_KEY] = held_text.reference(KIND, ref)
        return sent

    return build_event
