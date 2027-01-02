"""The Event service on this computer: rows in one SQLite file, sends to a :class:`Sender`.

A send is written ahead: the event is stored on its row before it goes to the inbox, and
cleared only after the inbox answered. A crash in between sends the same bytes again at
the next start, which the inbox takes as the same delivery. So the row's cursor moves
only after the inbox stored the event, and a restart loses nothing.

Every call blocks; an async caller runs it in a thread.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from kiro_crew.events.api import (
    DATA_VERSION,
    HEALTH_OK,
    HEALTH_RETRYING,
    HEALTHS,
    HEALTHS_ENDED,
    NOTE_MAX,
    PAGE_ROWS,
    ROWS_PER_MAKER,
    SOURCE_KINDS,
    TYPE_MATCH,
    Refused,
    Sender,
)
from kiro_crew.events.bot_bindings import PAUSED
from kiro_crew.sqlite_uri import read_only_uri

logger = logging.getLogger(__name__)

#: Inbox answers that no resend can change: this event can never be stored there. The send
#: is dropped and said on the row, so one bad event never holds every later one.
_NEVER_STORED = frozenset({"forbidden", "invalid", "too_large"})
#: The file's schema. A later build that adds the judge's or the alarms' columns raises it.
_VERSION = 1
_SCHEMA = """
CREATE TABLE IF NOT EXISTS subscription(
  id TEXT PRIMARY KEY,
  made_by TEXT NOT NULL,
  to_address TEXT NOT NULL,
  grant_text TEXT NOT NULL,
  source TEXT NOT NULL,
  source_key TEXT NOT NULL,
  cursor TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT '{}',
  health TEXT NOT NULL DEFAULT 'ok',
  reason TEXT NOT NULL DEFAULT '',
  seq INTEGER NOT NULL DEFAULT 0,
  pending TEXT,
  last_match REAL,
  generation INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS subscription_source ON subscription(source_key);
CREATE INDEX IF NOT EXISTS subscription_owner ON subscription(made_by, created, id);
CREATE TABLE IF NOT EXISTS outbox(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  row_id TEXT NOT NULL,
  key TEXT NOT NULL,
  body TEXT NOT NULL,
  UNIQUE(row_id, key)
);
CREATE TABLE IF NOT EXISTS wakes(
  key TEXT PRIMARY KEY,
  day TEXT NOT NULL,
  count INTEGER NOT NULL
);
"""


def source_key(kind: str, server: str) -> str:
    """The name the index and the sent ``data.source`` know a source by."""
    return f"{kind}:{server}"


def _row(raw: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "made_by": raw["made_by"],
        "to": raw["to_address"],
        "grant": raw["grant_text"],
        "source": json.loads(raw["source"]),
        "cursor": raw["cursor"],
        "state": json.loads(raw["state"]),
        "health": raw["health"],
        "reason": raw["reason"],
        "seq": raw["seq"],
        "pending": raw["pending"] is not None,
        "last_match": raw["last_match"],
        "generation": raw["generation"],
        "created": raw["created"],
    }


def revision_of(row: dict[str, Any]) -> str:
    """The revision an update names: the row's ``generation``, which every save of its
    subscription raises, and its ``created``, which a row ended and made again under the
    same id does not share, so an old revision never names the new row."""
    return f"{row['generation']}:{row['created']!r}"


def _revision_read(revision: str) -> tuple[int, float] | None:
    generation, _, created = revision.partition(":")
    try:
        read = (int(generation), float(created))
    except ValueError:
        return None
    # SQLite's INTEGER is signed 64-bit: a larger number names no row.
    return read if 0 <= read[0] < 2**63 else None


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Refused("bad_arguments", f"{name} must be text")
    return value


def match_event(
    row: dict[str, Any], occurrence: str, *, text: str, payload: dict[str, Any], due: float
) -> dict[str, Any]:
    """The inbox event one match of *row* sends: a pure function of its arguments."""
    source = row["source"]
    data: dict[str, Any] = {
        "v": DATA_VERSION,
        "source": source_key(source["kind"], source["server"]),
        "subject": f"sub:{row['id']}",
        "due": int(due),
        "text": text,
        "payload": payload,
        "grant": row["grant"],
        "coalesce": f"sub:{row['id']}",
    }
    return {"id": f"evt_{row['id']}_{occurrence}", "type": TYPE_MATCH, "data": data}


def addresses_in(path: Path) -> set[str]:
    """Every address a row of the store at *path* sends to: its own, and the one a send
    written ahead names. Read with no source running; empty when there is no store yet.
    Raises ``sqlite3.Error`` or ``OSError`` when it cannot be read."""
    if not path.exists():
        return set()
    db = sqlite3.connect(read_only_uri(path), uri=True, timeout=10.0)
    try:
        made = db.execute("PRAGMA table_info(subscription)").fetchall()
        raws = db.execute("SELECT to_address, pending FROM subscription").fetchall() if made else []
    finally:
        db.close()
    found = {raw[0] for raw in raws}
    found.update(json.loads(raw[1])["to"] for raw in raws if raw[1])
    return found


def rows_in(path: Path) -> list[dict[str, Any]]:
    """Every row of the store at *path*, read with no source running; none only when there
    is no store file. Raises ``sqlite3.Error`` or ``OSError`` when it cannot be read, and
    :class:`Refused` (``store_newer``) for a newer build's file, as :class:`LocalEvents`
    refuses it: its rows may mean more than this build can tell."""
    try:
        path.stat()
    except FileNotFoundError:
        return []
    db = sqlite3.connect(read_only_uri(path), uri=True, timeout=10.0)
    db.row_factory = sqlite3.Row
    try:
        found = db.execute("PRAGMA user_version").fetchone()[0]
        if found > _VERSION:
            raise Refused("store_newer", f"events store version {found}")
        made = db.execute("PRAGMA table_info(subscription)").fetchall()
        raws = db.execute("SELECT * FROM subscription").fetchall() if made else []
    finally:
        db.close()
    return [_row(raw) for raw in raws]


#: While a row's state holds a Bot's pin pause (``bot_bindings.PAUSED``), a write that
#: does not itself carry the pause keeps the row's health and reason, so the pause and its
#: words stay what the owner reads; only an end (gone, denied) or the pause's own writers
#: change them.
_PAUSE_HELD = f"json_extract(state, '$.{PAUSED}') IS NOT NULL"


def _keeps_pause(health: str, state: dict[str, Any] | None = None) -> int:
    """1 when a write of *health* (with *state*, when it writes one) leaves a stored pin
    pause's health and reason as they are: it ends nothing, and its state, if any,
    still carries the pause (a copy of the row's own state)."""
    if health in HEALTHS_ENDED:
        return 0
    return int(state is None or PAUSED in state)


def _kept(column: str) -> str:
    """``<column>`` kept while ``?`` (from :func:`_keeps_pause`) and a pause is stored,
    else the next ``?``."""
    return f"{column}=CASE WHEN ? AND {_PAUSE_HELD} THEN {column} ELSE ? END"


class LocalEvents:
    """The rows of one data home, and the sends they owe."""

    def __init__(self, path: Path, sender: Sender, *, clock: Callable[[], float] = time.time):
        self._path = path
        self._sender = sender
        self._clock = clock
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10.0)
        try:
            found = db.execute("PRAGMA user_version").fetchone()[0]
            if found > _VERSION:
                # A newer build's file: its rows may mean more than this build can keep.
                raise Refused("store_newer", f"events store version {found}")
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={_VERSION}")
            db.commit()
        finally:
            db.close()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = sqlite3.connect(self._path, timeout=10.0, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                db.close()

    # -- rows -------------------------------------------------------------

    def put(self, *, subscription: dict[str, Any], replace: bool = True) -> dict[str, Any]:
        """Store one row. With *replace* false, a row that exists stays as it is."""
        sub = subscription
        row_id = _text(sub.get("id"), "id")
        made_by = _text(sub.get("made_by"), "made_by")
        to = _text(sub.get("to"), "to")
        source = sub.get("source")
        if not isinstance(source, dict) or source.get("kind") not in SOURCE_KINDS:
            raise Refused("bad_arguments", f"source.kind must be one of {', '.join(SOURCE_KINDS)}")
        server = _text(source.get("server"), "source.server")
        grant = sub.get("grant", "")
        if not isinstance(grant, str):
            raise Refused("bad_arguments", "grant must be text")
        kind = source["kind"]
        with self._db() as db:
            # An ended row reads nothing, so it holds no place.
            held = db.execute(
                f"""SELECT count(*) FROM subscription WHERE made_by=? AND source_key LIKE ?
                    AND id!=? AND health NOT IN ({",".join("?" * len(HEALTHS_ENDED))})""",
                (made_by, f"{kind}:%", row_id, *HEALTHS_ENDED),
            ).fetchone()[0]
            if held >= ROWS_PER_MAKER[kind]:
                raise Refused("limit", f"{made_by} already holds {held} {kind} subscriptions")
            db.execute(
                """INSERT INTO subscription(id, made_by, to_address, grant_text, source,
                     source_key, created) VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET made_by=excluded.made_by,
                     to_address=excluded.to_address, grant_text=excluded.grant_text,
                     source=excluded.source, source_key=excluded.source_key,
                     generation=generation+1
                   WHERE ?""",
                (
                    row_id,
                    made_by,
                    to,
                    grant,
                    json.dumps(source, sort_keys=True),
                    source_key(kind, server),
                    self._clock(),
                    replace,
                ),
            )
            raw = db.execute("SELECT * FROM subscription WHERE id=?", (row_id,)).fetchone()
        return _row(raw)

    def revise(self, id: str, *, revision: str, instruction: str) -> dict[str, Any] | None:
        """Set live row *id*'s ``source.instruction`` only while :func:`revision_of` it is
        still *revision*, read and written in the one write transaction: the row after, or
        None when it is gone, ended, made again or changed since *revision* was read, or
        *revision* is not one :func:`revision_of` gives."""
        read = _revision_read(revision)
        if read is None:
            return None
        with self._db() as db:
            raw = db.execute(
                f"""SELECT * FROM subscription WHERE id=? AND generation=? AND created=?
                    AND health NOT IN ({",".join("?" * len(HEALTHS_ENDED))})""",
                (id, *read, *HEALTHS_ENDED),
            ).fetchone()
            if raw is None:
                return None
            source = {**json.loads(raw["source"]), "instruction": instruction}
            db.execute(
                "UPDATE subscription SET source=?, generation=generation+1 WHERE id=?",
                (json.dumps(source, sort_keys=True), id),
            )
            raw = db.execute("SELECT * FROM subscription WHERE id=?", (id,)).fetchone()
        return _row(raw)

    def delete(self, *, id: str) -> None:
        """Delete row *id* and every send its outbox still holds."""
        with self._db() as db:
            db.execute("DELETE FROM subscription WHERE id=?", (id,))
            db.execute("DELETE FROM outbox WHERE row_id=?", (id,))

    # -- the outbox: what a row still sends, in order ---------------------

    def take(
        self,
        id: str,
        *,
        state: dict[str, Any],
        entries: list[tuple[str, dict[str, Any]]] | None = None,
        health: str | None = None,
        reason: str = "",
        clear: bool = False,
    ) -> bool:
        """In ONE transaction: store row *id*'s *state* (and *health*), and add each
        ``(key, body)`` of *entries* to its outbox in order, a key it already holds
        once; *clear* empties the outbox first. False when the row is gone (nothing is
        written)."""
        if health is not None and health not in HEALTHS:
            raise ValueError(health)
        with self._db() as db:
            if health is None:
                done = db.execute(
                    "UPDATE subscription SET state=? WHERE id=?",
                    (json.dumps(state, sort_keys=True), id),
                ).rowcount
            else:
                keep = _keeps_pause(health, state)
                done = db.execute(
                    f"UPDATE subscription SET state=?, {_kept('health')}, {_kept('reason')} "
                    "WHERE id=?",
                    (json.dumps(state, sort_keys=True), keep, health, keep, reason[:NOTE_MAX], id),
                ).rowcount
            if not done:
                return False
            if clear:
                db.execute("DELETE FROM outbox WHERE row_id=?", (id,))
            db.executemany(
                "INSERT OR IGNORE INTO outbox(row_id, key, body) VALUES(?,?,?)",
                [(id, key, json.dumps(body, sort_keys=True)) for key, body in entries or ()],
            )
        return True

    def outbox_head(self, id: str) -> tuple[int, dict[str, Any]] | None:
        """The first send row *id*'s outbox holds: ``(seq, body)``, or None."""
        with self._db() as db:
            raw = db.execute(
                "SELECT seq, body FROM outbox WHERE row_id=? ORDER BY seq LIMIT 1", (id,)
            ).fetchone()
        return (raw["seq"], json.loads(raw["body"])) if raw else None

    def outbox_done(
        self,
        id: str,
        seq: int,
        *,
        wake: tuple[str, str] | None = None,
        state: dict[str, Any] | None = None,
    ) -> None:
        """Remove send *seq* of row *id*; with *wake* ``(key, day)``, count one wake of
        that key on that UTC day, and with *state* store the row's state, in the same
        step."""
        with self._db() as db:
            db.execute("DELETE FROM outbox WHERE row_id=? AND seq=?", (id, seq))
            if state is not None:
                db.execute(
                    "UPDATE subscription SET state=? WHERE id=?",
                    (json.dumps(state, sort_keys=True), id),
                )
            if wake is not None:
                db.execute(
                    """INSERT INTO wakes(key, day, count) VALUES(?,?,1) ON CONFLICT(key)
                       DO UPDATE SET count=CASE WHEN day=excluded.day THEN count+1 ELSE 1 END,
                         day=excluded.day""",
                    wake,
                )

    def wakes(self, keys: list[str], day: str) -> dict[str, int]:
        """How many wakes each of *keys* sent on UTC *day*. A key outlives its row, so
        a cancel does not reset its count."""
        with self._db() as db:
            raws = db.execute(
                f"SELECT key, count FROM wakes WHERE day=? AND key IN ({','.join('?' * len(keys))})",
                (day, *keys),
            ).fetchall()
        return {raw["key"]: raw["count"] for raw in raws}

    def drop_old_wakes(self, day: str) -> None:
        """Forget the wake counts of every day but UTC *day*."""
        with self._db() as db:
            db.execute("DELETE FROM wakes WHERE day!=?", (day,))

    def outbox_size(self, id: str) -> int:
        with self._db() as db:
            return int(
                db.execute("SELECT count(*) FROM outbox WHERE row_id=?", (id,)).fetchone()[0]
            )

    def outbox_rows(self) -> list[str]:
        """The rows whose outbox holds a send."""
        with self._db() as db:
            raws = db.execute("SELECT DISTINCT row_id FROM outbox ORDER BY row_id").fetchall()
        return [raw["row_id"] for raw in raws]

    def get(self, id: str) -> dict[str, Any] | None:
        with self._db() as db:
            raw = db.execute("SELECT * FROM subscription WHERE id=?", (id,)).fetchone()
        return _row(raw) if raw else None

    def page(
        self,
        *,
        owner: str,
        after: str | None = None,
        to: str | None = None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """``{rows, next}``: *owner*'s rows by id, only those sending to *to* and of
        source *kind* when given; pass ``next`` as *after*."""
        with self._db() as db:
            raws = db.execute(
                """SELECT * FROM subscription WHERE made_by=? AND (? IS NULL OR id>?)
                   AND (? IS NULL OR to_address=?) AND (? IS NULL OR source_key LIKE ?)
                   ORDER BY id LIMIT ?""",
                (owner, after, after, to, to, kind, f"{kind}:%", PAGE_ROWS + 1),
            ).fetchall()
        rows = [_row(raw) for raw in raws[:PAGE_ROWS]]
        return {"rows": rows, "next": rows[-1]["id"] if len(raws) > PAGE_ROWS else None}

    def page_to(
        self, *, to: str, keep: Callable[[dict[str, Any]], bool], after: str | None = None
    ) -> dict[str, Any]:
        """:meth:`page` of the rows sending to *to* that *keep* takes, whoever made them."""
        # shortcut: reads every row of one address, which the per-maker limits keep to a
        # few dozen; an index on the owner is the upgrade once one address holds hundreds.
        with self._db() as db:
            raws = db.execute(
                "SELECT * FROM subscription WHERE to_address=? AND (? IS NULL OR id>?) ORDER BY id",
                (to, after, after),
            ).fetchall()
        rows = [row for row in map(_row, raws) if keep(row)]
        kept = rows[:PAGE_ROWS]
        return {"rows": kept, "next": kept[-1]["id"] if len(rows) > PAGE_ROWS else None}

    def live(self, *, owner: str, to: str, kind: str) -> list[dict[str, Any]]:
        """*owner*'s rows of source *kind* sending to *to* that have not ended."""
        with self._db() as db:
            raws = db.execute(
                f"""SELECT * FROM subscription WHERE made_by=? AND to_address=?
                    AND source_key LIKE ? AND health NOT IN ({",".join("?" * len(HEALTHS_ENDED))})
                    ORDER BY id""",
                (owner, to, f"{kind}:%", *HEALTHS_ENDED),
            ).fetchall()
        return [_row(raw) for raw in raws]

    def rows(self, source: str) -> list[dict[str, Any]]:
        """Every row of *source* (``kind:server``), oldest first."""
        with self._db() as db:
            raws = db.execute(
                "SELECT * FROM subscription WHERE source_key=? ORDER BY created, id", (source,)
            ).fetchall()
        return [_row(raw) for raw in raws]

    def all_rows(self) -> list[dict[str, Any]]:
        """Every row, oldest first."""
        with self._db() as db:
            raws = db.execute("SELECT * FROM subscription ORDER BY created, id").fetchall()
        return [_row(raw) for raw in raws]

    def rows_of_kind(self, kind: str) -> list[dict[str, Any]]:
        """Every row whose source is of *kind*, oldest first."""
        with self._db() as db:
            raws = db.execute(
                "SELECT * FROM subscription WHERE source_key LIKE ? ORDER BY created, id",
                (f"{kind}:%",),
            ).fetchall()
        return [_row(raw) for raw in raws]

    def owing(self) -> list[dict[str, Any]]:
        """Rows with a send written ahead and not yet answered, or a state that owes one."""
        with self._db() as db:
            raws = db.execute(
                "SELECT * FROM subscription WHERE pending IS NOT NULL OR state!='{}' ORDER BY id"
            ).fetchall()
        return [_row(raw) for raw in raws]

    def set_state(
        self, id: str, state: dict[str, Any], *, health: str | None = None, reason: str = ""
    ) -> bool:
        """Store the source's own state for *id*; False when the row is gone."""
        if health is not None and health not in HEALTHS:
            raise ValueError(health)
        with self._db() as db:
            if health is None:
                done = db.execute(
                    "UPDATE subscription SET state=? WHERE id=?",
                    (json.dumps(state, sort_keys=True), id),
                ).rowcount
            else:
                keep = _keeps_pause(health, state)
                done = db.execute(
                    f"UPDATE subscription SET state=?, {_kept('health')}, {_kept('reason')} "
                    "WHERE id=?",
                    (json.dumps(state, sort_keys=True), keep, health, keep, reason[:NOTE_MAX], id),
                ).rowcount
        return bool(done)

    def mark_owed(self, ids: list[str], due: float) -> None:
        """Mark each row of *ids* as owing a "may have changed" wake, due at *due*, in one
        write: what a stop still held, kept for the next start."""
        with self._db() as db:
            for id in ids:
                raw = db.execute("SELECT state FROM subscription WHERE id=?", (id,)).fetchone()
                if raw is None:
                    continue
                state = json.loads(raw["state"])
                state.update(owed=True, may_have_changed=True)
                state.setdefault("due", due)
                db.execute(
                    "UPDATE subscription SET state=? WHERE id=?",
                    (json.dumps(state, sort_keys=True), id),
                )

    def set_health(self, id: str, health: str, reason: str = "") -> bool:
        if health not in HEALTHS:
            raise ValueError(health)
        with self._db() as db:
            keep = _keeps_pause(health)
            done = db.execute(
                f"UPDATE subscription SET {_kept('health')}, {_kept('reason')} WHERE id=?",
                (keep, health, keep, reason[:NOTE_MAX], id),
            ).rowcount
        return bool(done)

    # -- sends ------------------------------------------------------------

    def prepare(
        self,
        id: str,
        build: Callable[[dict[str, Any], int], dict[str, Any]],
        *,
        state: dict[str, Any] | None = None,
        to: str | None = None,
    ) -> str | None:
        """Write the next send of row *id* ahead, and answer it: ``{"to", "event"}`` as
        stored text. None when the row is gone. *to* sends it to that address instead of
        the row's own: where a window was bound when it opened.

        *build* makes the event from the row and its occurrence number. When a send of
        this row is already written ahead, that one is answered instead, byte for byte.
        *state*, when given, is stored in the same step, so the source's own bookkeeping
        and the owed send move together.
        """
        with self._db() as db:
            raw = db.execute("SELECT * FROM subscription WHERE id=?", (id,)).fetchone()
            if raw is None:
                return None
            pending = raw["pending"]
            if pending is None:
                # The address goes with the bytes: a row put again later sends this one
                # where it was meant to go.
                owed = {
                    "to": to or raw["to_address"],
                    "event": build(_row(raw), raw["seq"] + 1),
                }
                pending = json.dumps(owed, sort_keys=True, separators=(",", ":"))
                db.execute("UPDATE subscription SET pending=?, seq=seq+1 WHERE id=?", (pending, id))
            if state is not None:
                db.execute(
                    "UPDATE subscription SET state=? WHERE id=?",
                    (json.dumps(state, sort_keys=True), id),
                )
        return pending

    def send(
        self,
        id: str,
        build: Callable[[dict[str, Any], int], dict[str, Any]],
        *,
        state: dict[str, Any] | None = None,
    ) -> str | None:
        """:meth:`prepare`, then the send through this store's own sender: its delivery
        id, or None when the row is gone. A failure leaves the send owed, marks only this
        row ``retrying``, and raises."""
        pending = self.prepare(id, build, state=state)
        if pending is None:
            return None
        return self._deliver(id, pending)

    def pending_of(self, id: str) -> str | None:
        """The written-ahead send row *id* owes, or None."""
        with self._db() as db:
            raw = db.execute("SELECT pending FROM subscription WHERE id=?", (id,)).fetchone()
        return raw["pending"] if raw else None

    def pending_ids(self, kind: str) -> list[str]:
        """The rows of source *kind* that owe a written-ahead send. Each source recovers
        its own rows alone, so a source that is off sends nothing."""
        with self._db() as db:
            raws = db.execute(
                """SELECT id FROM subscription WHERE pending IS NOT NULL AND source_key LIKE ?
                   ORDER BY id""",
                (f"{kind}:%",),
            ).fetchall()
        return [raw["id"] for raw in raws]

    def pendings(self) -> list[tuple[str, str]]:
        """``(row id, written-ahead send)`` of every send not yet answered."""
        with self._db() as db:
            raws = db.execute(
                "SELECT id, pending FROM subscription WHERE pending IS NOT NULL ORDER BY id"
            ).fetchall()
        return [(raw["id"], raw["pending"]) for raw in raws]

    def _mark(self, id: str, pending: str, reason: str) -> None:
        """Mark *id* retrying while *pending* is still the send it owes. A row its source
        holds (``state.held``, a holder's pause) keeps the reason it was held for."""
        with self._db() as db:
            db.execute(
                f"""UPDATE subscription SET health=?, reason=? WHERE id=? AND pending=?
                     AND json_extract(state, '$.held') IS NOT 1 AND NOT ({_PAUSE_HELD})""",
                (HEALTH_RETRYING, reason[:NOTE_MAX], id, pending),
            )

    def _deliver(self, id: str, pending: str) -> str:
        owed = json.loads(pending)
        try:
            answer = self._sender.send(address=owed["to"], event=owed["event"])
        except Exception as exc:  # noqa: BLE001 - settled below, and raised again there
            return self.settle(id, pending, error=exc)
        return self.settle(id, pending, answer=answer)

    def settle(
        self,
        id: str,
        pending: str,
        *,
        answer: dict[str, Any] | None = None,
        error: BaseException | None = None,
    ) -> str:
        """Settle the written-ahead *pending* of row *id* by the inbox's *answer* or
        *error*: that send only, never a later one the row wrote ahead meanwhile. The
        delivery id; raises *error* again when the send stays owed."""
        from kiro_crew.portable_events.api import Fault

        event = json.loads(pending)["event"]
        delivery_id = str((answer or {}).get("delivery_id", ""))
        if isinstance(error, Fault):
            if error.code in _NEVER_STORED:
                logger.warning(
                    "events: the inbox refused %s for %s; it is dropped", event["id"], id
                )
                with self._db() as db:
                    # Dropped; a held row keeps the reason it is held for.
                    db.execute(
                        f"""UPDATE subscription SET pending=NULL,
                             health=CASE WHEN json_extract(state, '$.held') IS 1
                               OR {_PAUSE_HELD} THEN health ELSE ? END,
                             reason=CASE WHEN json_extract(state, '$.held') IS 1
                               OR {_PAUSE_HELD} THEN reason ELSE ? END
                           WHERE id=? AND pending=?""",
                        (
                            HEALTH_RETRYING,
                            f"a wake was dropped: the inbox answered {error.code}",
                            id,
                            pending,
                        ),
                    )
                return ""
            if error.code != "conflict":
                self._mark(id, pending, f"the inbox answered {error.code}")
                raise error
            # A pure body cannot differ on a resend; a stuck row would be worse than a log.
            logger.warning("events: the inbox has another body for %s; taken as stored", id)
        elif error is not None:
            self._mark(id, pending, f"the inbox could not be reached: {type(error).__name__}")
            raise error
        # An older send answered while the source holds the row (``state.held``) keeps the
        # row's health and reason: the hold is still the truth.
        with self._db() as db:
            db.execute(
                f"""UPDATE subscription SET pending=NULL, cursor=?, last_match=?,
                     health=CASE WHEN json_extract(state, '$.held') IS 1 OR {_PAUSE_HELD}
                       THEN health ELSE ? END,
                     reason=CASE WHEN json_extract(state, '$.held') IS 1 OR {_PAUSE_HELD}
                       THEN reason ELSE '' END
                   WHERE id=? AND pending=?""",
                (event["id"], self._clock(), HEALTH_OK, id, pending),
            )
        return delivery_id

    def flush(self) -> list[str]:
        """Send again every event written ahead and not yet answered; the rows that went."""
        sent = []
        for id, pending in self.pendings():
            try:
                self._deliver(id, pending)
            except Exception:  # noqa: BLE001 - one row's inbox must not hold the others
                logger.warning("events: %s still owes a send", id, exc_info=True)
                continue
            sent.append(id)
        return sent
