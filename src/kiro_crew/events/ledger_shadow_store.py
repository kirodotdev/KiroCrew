"""Where the patrol shadow keeps its records: one small SQLite file, bounded.

Two tables. ``wake`` holds one row per wake either side gave, or a change in the old
patrol's state: when, which board, which side, which item, why, and the charge token
that names it (an event id, a stall episode, a stamp). Ids and short reason words only,
never a message's text. ``board`` holds what the shadow needs to carry a board's patrol
across a restart: its quiet streak, its last wake, the revision and the person-wait
fingerprint that wake was given at, the old patrol it follows, and when its next tick
is due.

Every row and board carries the clock it was made under (:data:`CLOCK`). Records made
under the first clock (:data:`CLOCK_GRID`: one fixed grid for every board) and the
current one (:data:`CLOCK_TURN_END`: each board counted from its conductor's turn end)
are not comparable, so the report pairs each clock's rows on their own. A file written
by the first clock gains the new columns on its first open, its rows read as that clock.

Every call blocks and opens its own connection; the shadow calls it from one worker
thread (:mod:`kiro_crew.dashboard.patrol_shadow`).
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from kiro_crew.sqlite_uri import read_only_uri

#: The records file, under ``<data home>/events`` beside ``events.db``: the gateway's own
#: folder, hidden from an agent's sandbox.
STORE_DIRNAME = "events"
STORE_FILENAME = "patrol-shadow.db"

#: The two sides a wake row names.
SIDE_OLD = "old"
SIDE_SHADOW = "shadow"
#: A ``wake`` row whose reason starts with this records a state, not a wake.
STATE_PREFIX = "state:"
#: A row recording one old patrol tick that gave no turn (``tick:quiet``,
#: ``tick:refused``), not a wake.
TICK_PREFIX = "tick:"
#: A shadow row saying an old-only stale or recheck wake was already answered when the
#: shadow next looked (``fixed:stale``, ``fixed:recheck``), not a wake.
FIXED_PREFIX = "fixed:"

#: The clock a row or board was made under. The grid: every board ticked on one fixed
#: 5-minute grid, its quiet count started at the wake.
CLOCK_GRID = 1
#: The turn end: each board's next tick counted from its conductor's turn end after a
#: wake, and a tick waits while the conductor is mid-turn.
CLOCK_TURN_END = 2
#: This build's clock.
CLOCK = CLOCK_TURN_END
CLOCK_NAMES = {CLOCK_GRID: "grid", CLOCK_TURN_END: "turn-end"}

#: Wake rows kept, newest kept first. About two weeks of a busy board at one wake a tick.
#: Each board's newest old-state row is kept past both bounds, so a report always
#: knows where every board's old patrol stands.
MAX_WAKE_ROWS = 20_000
#: Wake rows older than this are dropped.
MAX_AGE_SECS = 30 * 24 * 3600.0
#: Boards kept; the least recently ticked go first.
MAX_BOARDS = 256
#: The longest item, reason and token text kept. A board key is kept whole: it is the
#: join key with the loop table.
TEXT_MAX = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wake(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  board TEXT NOT NULL,
  side TEXT NOT NULL,
  item TEXT NOT NULL,
  reason TEXT NOT NULL,
  token TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS wake_ts ON wake(ts);
CREATE INDEX IF NOT EXISTS wake_token ON wake(board, side, item, token);
CREATE TABLE IF NOT EXISTS board(
  board TEXT PRIMARY KEY,
  created REAL NOT NULL,
  streak INTEGER NOT NULL DEFAULT 0,
  last_wake REAL,
  delivered_rev TEXT NOT NULL DEFAULT '',
  seen_fp TEXT NOT NULL DEFAULT '',
  last_tick REAL,
  old_state TEXT NOT NULL DEFAULT '',
  old_loop TEXT NOT NULL DEFAULT '',
  ended INTEGER NOT NULL DEFAULT 0
);
"""

#: Columns the turn-end clock added, as ``(table, column, declaration)``. A file from the
#: first clock lacks them; its rows and boards read as :data:`CLOCK_GRID`.
_ADDED_COLUMNS = (
    ("wake", "clock", f"INTEGER NOT NULL DEFAULT {CLOCK_GRID}"),
    ("board", "next_due", "REAL"),
    ("board", "await_end", "INTEGER NOT NULL DEFAULT 0"),
    ("board", "clock", f"INTEGER NOT NULL DEFAULT {CLOCK_GRID}"),
)

#: Each board's newest old-state row, which no bound removes.
_KEEP_STATES = (
    "SELECT MAX(seq) FROM wake WHERE side = 'old' AND reason LIKE 'state:%' GROUP BY board"
)


@dataclass
class Board:
    """One board's shadow patrol state."""

    board: str
    created: float
    streak: int = 0
    last_wake: float | None = None
    delivered_rev: str = ""
    seen_fp: str = ""
    last_tick: float | None = None
    old_state: str = ""
    old_loop: str = ""
    ended: bool = False
    #: When the next tick is due; ``None`` on a board of the first clock.
    next_due: float | None = None
    #: The board woke and waits for its conductor's turn end to count the next tick.
    await_end: bool = False
    clock: int = CLOCK


@dataclass(frozen=True)
class Wake:
    """One row of ``wake``."""

    ts: float
    board: str
    side: str
    item: str
    reason: str
    token: str = ""
    clock: int = CLOCK


def _cut(value: object) -> str:
    return str(value or "")[:TEXT_MAX]


def _row(w: Wake) -> tuple[float, str, str, str, str, str, int]:
    return (w.ts, w.board, _cut(w.side), _cut(w.item), _cut(w.reason), _cut(w.token), w.clock)


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})")}


def _add_columns(db: sqlite3.Connection) -> None:
    """Give a file of the first clock the columns the turn-end clock added."""
    have = {table: _columns(db, table) for table in ("wake", "board")}
    for table, column, declaration in _ADDED_COLUMNS:
        if column not in have[table]:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


class ShadowStore:
    """The records at *path*. Nothing is created until the first write."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=5.0)
        db.executescript(_SCHEMA)
        _add_columns(db)
        return db

    def boards(self) -> dict[str, Board]:
        if not self.path.exists():
            return {}
        with closing(self._open()) as db:
            rows = db.execute(
                "SELECT board, created, streak, last_wake, delivered_rev, seen_fp,"
                " last_tick, old_state, old_loop, ended, next_due, await_end, clock FROM board"
            ).fetchall()
        return {
            row[0]: Board(
                board=row[0],
                created=row[1],
                streak=row[2],
                last_wake=row[3],
                delivered_rev=row[4],
                seen_fp=row[5],
                last_tick=row[6],
                old_state=row[7],
                old_loop=row[8],
                ended=bool(row[9]),
                next_due=row[10],
                await_end=bool(row[11]),
                clock=int(row[12]),
            )
            for row in rows
        }

    def add_charge(self, wake: Wake, *, after: float) -> bool:
        """Record one charge's wake; whether it was new.

        The same token on the same board and item recorded after *after* (the board's
        last committed tick) is the same charge again: a tick that wrote its row and
        died before its budget write landed, re-charged by the next one.
        """
        with closing(self._open()) as db, db:
            seen = db.execute(
                "SELECT 1 FROM wake WHERE board = ? AND side = ? AND item = ? AND token = ?"
                " AND ts > ? LIMIT 1",
                (wake.board, wake.side, _cut(wake.item), _cut(wake.token), after),
            ).fetchone()
            if seen:
                return False
            db.execute(
                "INSERT INTO wake(ts, board, side, item, reason, token, clock) VALUES (?,?,?,?,?,?,?)",
                _row(wake),
            )
        return True

    def drop_charge(self, wake: Wake) -> None:
        """Take back the row of a charge whose budget write did not land."""
        with closing(self._open()) as db, db:
            db.execute(
                "DELETE FROM wake WHERE board = ? AND side = ? AND item = ? AND token = ?"
                " AND ts = ?",
                (wake.board, wake.side, _cut(wake.item), _cut(wake.token), wake.ts),
            )

    def save(self, boards: list[Board], wakes: list[Wake], *, now: float | None = None) -> None:
        """Write *boards* and append *wakes* in one transaction, then trim to the bounds."""
        moment = time.time() if now is None else now
        with closing(self._open()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO board(board, created, streak, last_wake, delivered_rev,"
                " seen_fp, last_tick, old_state, old_loop, ended, next_due, await_end, clock)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        b.board,
                        b.created,
                        b.streak,
                        b.last_wake,
                        b.delivered_rev[:TEXT_MAX],
                        b.seen_fp[:TEXT_MAX],
                        b.last_tick,
                        _cut(b.old_state),
                        _cut(b.old_loop),
                        int(b.ended),
                        b.next_due,
                        int(b.await_end),
                        int(b.clock),
                    )
                    for b in boards
                ],
            )
            db.executemany(
                "INSERT INTO wake(ts, board, side, item, reason, token, clock) VALUES (?,?,?,?,?,?,?)",
                [_row(w) for w in wakes],
            )
            db.execute(
                f"DELETE FROM wake WHERE ts < ? AND seq NOT IN ({_KEEP_STATES})",
                (moment - MAX_AGE_SECS,),
            )
            db.execute(
                "DELETE FROM wake WHERE seq <= (SELECT seq FROM wake ORDER BY seq DESC"
                f" LIMIT 1 OFFSET ?) AND seq NOT IN ({_KEEP_STATES})",
                (MAX_WAKE_ROWS,),
            )
            db.execute(
                "DELETE FROM board WHERE board NOT IN (SELECT board FROM board"
                " ORDER BY COALESCE(last_tick, created) DESC LIMIT ?)",
                (MAX_BOARDS,),
            )


def store_path(home: Path) -> Path:
    return Path(home) / STORE_DIRNAME / STORE_FILENAME


def read_wakes(path: Path, *, since: float = 0.0) -> list[Wake]:
    """Every row at or after *since*, plus each board's last old-state row before it,
    oldest first. Opens the file read-only."""
    path = Path(path)
    if not path.exists():
        return []
    with closing(sqlite3.connect(read_only_uri(path.resolve()), uri=True)) as db:
        # A file no build of the turn-end clock has opened yet has no clock column.
        clock = "clock" if "clock" in _columns(db, "wake") else str(CLOCK_GRID)
        rows = db.execute(
            f"SELECT ts, board, side, item, reason, token, {clock} FROM wake WHERE ts >= ? OR seq IN"
            " (SELECT MAX(seq) FROM wake WHERE ts < ? AND side = 'old' AND reason LIKE"
            " 'state:%' GROUP BY board) ORDER BY ts, seq",
            (since, since),
        ).fetchall()
    return [Wake(*row) for row in rows]
