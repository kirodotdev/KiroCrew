"""Where the Event side's conductor patrol keeps a wake until its turn has it.

One small SQLite file, ``<data home>/events/patrol-outbox.db``, in the gateway's hidden
``events`` folder. An older build never opens it, so a wake kept here can never reach a
conductor through a build that cannot check it. One row per patrol loop: the wake owed
to its next turn, with the loop's board, the item briefs (the kernel's structural
``wake_brief`` lines, never a worker's text), when its first charge landed, and the
row's fingerprint at that charge (:class:`kiro_crew.events.patrol_wake_record.Fingerprint`).

The loop row's own ``monitor.poll_in_flight`` stays the one truth about an owed wake. This
file only carries its briefs across a restart:

* :meth:`PatrolOutbox.put` is called after the charge and before the hand-over. A second
  charge while a wake waits on the same fingerprint joins it; a wake whose fingerprint no
  longer holds is replaced.
* :meth:`PatrolOutbox.at_start` runs for each claimed loop before anything consumes its
  marker. It answers the wake to re-send when the marker is set and the row still matches
  the fingerprint. Otherwise it drops the row, and the marker gives today's one fallback.
* :meth:`PatrolOutbox.settle` drops the row once its wake was delivered, ran already,
  went stale, was refused, or its loop ended.
* :meth:`PatrolOutbox.mark` records, at the turn's last gate before the model, that the
  wake was sent (the hand-over's sent mark); :meth:`PatrolOutbox.unmark` takes it back for
  a turn that never reached the model, and :meth:`PatrolOutbox.marked` reads it. A mark
  names the wake's charge (loop and fingerprint), so it never covers a later wake.

Every call blocks and opens its own connection.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path

from kiro_crew.events.patrol_wake_record import Fingerprint, PatrolWake

#: The file, beside ``patrol-shadow.db`` in the gateway's hidden ``events`` folder.
STORE_DIRNAME = "events"
STORE_FILENAME = "patrol-outbox.db"
#: Rows kept: one per patrol loop, and a gateway holds one per conductor board. A new
#: loop's wake past it is refused (:class:`OutboxFull`), never evicting a wake still owed.
MAX_ROWS = 256
#: The longest briefs kept. ``ledger_wake.wake_turn_text`` cuts the list it is given at
#: its own bound, so this only keeps a damaged row from growing the file.
BRIEFS_MAX = 64 * 1024

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wake(
  loop_id TEXT PRIMARY KEY,
  board TEXT NOT NULL,
  briefs TEXT NOT NULL DEFAULT '',
  charged_at REAL NOT NULL,
  cycle_count INTEGER NOT NULL,
  last_fire_ts REAL NOT NULL,
  gate_fallbacks INTEGER NOT NULL,
  sent_at REAL NOT NULL DEFAULT 0
);
"""


def _charge(wake: PatrolWake) -> tuple[str, str, int, float, int]:
    """The columns that name *wake*'s charge."""
    fp = wake.fingerprint
    return (wake.loop_id, wake.board, fp.cycle_count, fp.last_fire_ts, fp.gate_fallbacks)


def store_path(home: Path) -> Path:
    return Path(home) / STORE_DIRNAME / STORE_FILENAME


def _joined(old: str, new: str) -> str:
    """*new*'s brief lines added to *old*'s, each line once, in order."""
    lines = [line for line in old.splitlines() if line.strip()]
    for line in new.splitlines():
        if line.strip() and line not in lines:
            lines.append(line)
    return "\n".join(lines)[:BRIEFS_MAX]


class OutboxFull(RuntimeError):
    """The outbox holds :data:`MAX_ROWS` owed wakes and this one is a new loop's."""


class PatrolOutbox:
    """The outbox at *path*. Nothing is created until the first write."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        from kiro_crew.owner_only_files import prepare_owner_only_sqlite

        self.path.parent.mkdir(parents=True, exist_ok=True)
        prepare_owner_only_sqlite(self.path)
        with closing(sqlite3.connect(str(self.path), timeout=5.0)) as db:
            db.executescript(_SCHEMA)
            with db:
                yield db

    def get(self, loop_id: str) -> PatrolWake | None:
        """The wake owed to *loop_id*, or None."""
        if not self.path.exists():
            return None
        with self._open() as db:
            row = db.execute(
                "SELECT board, briefs, charged_at, cycle_count, last_fire_ts, gate_fallbacks"
                " FROM wake WHERE loop_id = ?",
                (loop_id,),
            ).fetchone()
        if row is None:
            return None
        board, briefs, charged_at, cycle_count, last_fire_ts, gate_fallbacks = row
        return PatrolWake(
            board=str(board),
            loop_id=loop_id,
            briefs=str(briefs),
            charged_at=float(charged_at),
            fingerprint=Fingerprint(int(cycle_count), float(last_fire_ts), int(gate_fallbacks)),
        )

    def put(self, wake: PatrolWake) -> PatrolWake:
        """Keep *wake* for its loop; the wake now owed.

        A wake already waiting on the same board and fingerprint is the same owed turn: it
        keeps its first charge time and gains *wake*'s brief lines. Any other row for the
        loop is replaced. A new loop's wake while :data:`MAX_ROWS` are owed raises
        :class:`OutboxFull`: the sender then fires it as before.
        """
        with self._open() as db:
            row = db.execute(
                "SELECT board, briefs, charged_at, cycle_count, last_fire_ts, gate_fallbacks"
                " FROM wake WHERE loop_id = ?",
                (wake.loop_id,),
            ).fetchone()
            kept = replace(wake, briefs=wake.briefs[:BRIEFS_MAX])
            sent_at = 0.0
            if row is None and db.execute("SELECT COUNT(*) FROM wake").fetchone()[0] >= MAX_ROWS:
                raise OutboxFull(f"{MAX_ROWS} patrol wakes are owed already")
            if row is not None:
                board, briefs, charged_at, cycle_count, last_fire_ts, gate_fallbacks = row
                held = Fingerprint(int(cycle_count), float(last_fire_ts), int(gate_fallbacks))
                if board == wake.board and held == wake.fingerprint:
                    # The same charge: a mark it carries stays, so a joined wake is
                    # never sent a second time.
                    sent_at = self._sent_at(db, wake)
                    kept = PatrolWake(
                        board=wake.board,
                        loop_id=wake.loop_id,
                        briefs=_joined(str(briefs), wake.briefs),
                        charged_at=min(float(charged_at), wake.charged_at),
                        fingerprint=wake.fingerprint,
                    )
            db.execute(
                "INSERT OR REPLACE INTO wake(loop_id, board, briefs, charged_at, cycle_count,"
                " last_fire_ts, gate_fallbacks, sent_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    kept.loop_id,
                    kept.board,
                    kept.briefs,
                    kept.charged_at,
                    kept.fingerprint.cycle_count,
                    kept.fingerprint.last_fire_ts,
                    kept.fingerprint.gate_fallbacks,
                    sent_at,
                ),
            )
        return kept

    def settle(self, loop_id: str) -> None:
        """Drop the wake owed to *loop_id*, if any."""
        if not self.path.exists():
            return
        with self._open() as db:
            db.execute("DELETE FROM wake WHERE loop_id = ?", (loop_id,))

    @staticmethod
    def _sent_at(db: sqlite3.Connection, wake: PatrolWake) -> float:
        row = db.execute(
            "SELECT sent_at FROM wake WHERE loop_id = ? AND board = ? AND cycle_count = ?"
            " AND last_fire_ts = ? AND gate_fallbacks = ?",
            _charge(wake),
        ).fetchone()
        return float(row[0]) if row is not None else 0.0

    def mark(self, wake: PatrolWake, now: float) -> bool:
        """Mark *wake*'s charge sent at *now*; False when its row is not the one kept."""
        with self._open() as db:
            done = db.execute(
                "UPDATE wake SET sent_at = ? WHERE loop_id = ? AND board = ? AND cycle_count = ?"
                " AND last_fire_ts = ? AND gate_fallbacks = ?",
                (now, *_charge(wake)),
            )
            return done.rowcount == 1

    def unmark(self, wake: PatrolWake) -> None:
        """Take *wake*'s mark back: its turn never reached the model."""
        if not self.path.exists():
            return
        with self._open() as db:
            db.execute(
                "UPDATE wake SET sent_at = 0 WHERE loop_id = ? AND board = ? AND cycle_count = ?"
                " AND last_fire_ts = ? AND gate_fallbacks = ?",
                _charge(wake),
            )

    def marked(self, wake: PatrolWake) -> bool:
        """Whether *wake*'s charge carries a mark."""
        if not self.path.exists():
            return False
        with self._open() as db:
            return self._sent_at(db, wake) > 0

    def at_start(self, loop_id: str, *, marker: bool, now: Fingerprint) -> PatrolWake | None:
        """At a start with the switch on, before anything consumes *loop_id*'s marker.

        *marker* is the loop row's ``monitor.poll_in_flight``; *now* is its fingerprint
        as loaded. The wake is re-sent, with the marker left for its delivery to clear,
        only when the marker is set and the row still matches the wake's charge. An
        older build or the old engine that answered the marker in between moved the row,
        so its wake is dropped, and the marker, when set again, gives its one fallback.
        """
        wake = self.get(loop_id)
        if wake is None:
            return None
        if marker and wake.fingerprint == now:
            return wake
        self.settle(loop_id)
        return None
