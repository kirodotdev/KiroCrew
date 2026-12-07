"""Serve and incrementally update one store's memory graph layout file.

:mod:`kiro_crew.memory_graph_layout` writes ``graph_layout.sqlite``; this module
reads it for the dashboard and keeps it current between full builds:

* :meth:`LayoutSidecar.clusters`, :meth:`~LayoutSidecar.nodes_in_box` (paged by
  weight), :meth:`~LayoutSidecar.ids_in_box` (box select over every node,
  loaded or not) and :meth:`~LayoutSidecar.positions` (search hits);
* :meth:`~LayoutSidecar.place` puts a new or changed row where a full build
  would: by its cluster's linear map when it has a vector, by its tokens when it
  has none, inside the nearest topic's disc, else on the no-topic disc, on that
  disc's free slot nearest the place. No other row moves.

Every read returns plain ids, kinds, positions and weights, so any renderer can
draw them. Each call opens its own short connection under one lock, so
:meth:`~LayoutSidecar.adopt` can replace the file between calls on every
platform (Windows refuses to replace an open file).
"""

from __future__ import annotations

import json
import math
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from kiro_crew import memory_graph_layout as gl
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.memory_graph_files import PAGE_CAP
from kiro_crew.sqlite_uri import read_only_uri, read_write_uri

#: Ids per ``IN (...)`` lookup, under SQLite's variable limit on every build.
_IN_CHUNK = 500

#: Newest removals the layout file names (:meth:`LayoutSidecar.removed_since`).
#: A page that last asked before the oldest of them reloads its whole picture.
REMOVED_KEEP = 20_000

#: Every row that left the layout (:meth:`LayoutSidecar.remove`), by the
#: ``removals`` counter it moved to. Made by the first removal, so a file
#: written before it gets it then.
_REMOVED_TABLE = "CREATE TABLE IF NOT EXISTS removed (seq INTEGER PRIMARY KEY, id TEXT NOT NULL)"
#: The signed 64-bit range SQLite binds an integer in.
_SQLITE_INT_MIN, _SQLITE_INT_MAX = -(2**63), 2**63 - 1

Box = tuple[float, float, float, float]  # x0, y0, x1, y1
#: One disc's box in the build's frame: disc id, x0, y0, x1, y1.
DiscBox = tuple[int, float, float, float, float]

#: Rows placed per write of the catch-up (:meth:`LayoutSidecar.place`, called
#: from ``memory_graph_service``): one transaction of a few statements each, so
#: a reader waits for at most one of them, and progress moves per batch.
PLACE_BATCH = 512

#: Places and weights are handed to SQLite as integers of these fixed-point
#: units and divided in SQL: a power-of-two division is exact, so the stored
#: double equals the one Python computes (SQLite's own text-to-real conversion
#: is off by one unit in the last place for about 1 in 2,000 values). A place
#: unit is under a millionth of a layout unit, a weight unit under 1e-12.
_PLACE_UNIT = float(1 << 20)
_WEIGHT_UNIT = float(1 << 40)

#: The live rows of the store attached as ``store`` (:meth:`LayoutSidecar.catch_up_plan`):
#: ``(id, kind, vector fingerprint, embedding, tags)``, keyed as the build keys them.
#: Every live row of the store. A legacy row with no id (an older importer could
#: write one; ``TEXT PRIMARY KEY`` takes NULL) is no memory the graph can draw, and
#: is left out, so no comparison against this set meets a NULL.
_LIVE_CTE = (
    "WITH live(id, kind, fp, emb, tags) AS ("
    "SELECT CAST(id AS TEXT), 'episode', COALESCE(hex(substr(embedding, 1, 16)), ''), "
    "embedding, tags FROM store.episodic_memories WHERE is_deleted = 0 AND id IS NOT NULL "
    "UNION ALL "
    "SELECT CAST(key AS TEXT), CASE WHEN key LIKE 'lesson.%' THEN 'lesson' ELSE 'fact' END, "
    "COALESCE(hex(substr(embedding, 1, 16)), ''), embedding, NULL "
    "FROM store.semantic_memory WHERE is_deleted = 0 AND key IS NOT NULL) "
)
#: Live rows the file lacks, or whose vector appeared or changed. A row whose
#: vector went away keeps its place: where it sat is still its best place.
_TODO_WHERE = "n.id IS NULL OR (l.fp != '' AND l.fp != n.fp)"


#: Meta key naming the build (``built_at``) whose dots were last checked for a
#: wrong place by a check that keeps a dot within half a spacing of its slot.
#: Written beside :data:`SLOTS_ON_SLOT`, so a package that reads only this key
#: finds the build checked and leaves its dots where they are.
SLOTS_CHECKED = "slots_checked"
#: Meta key naming the build whose dots were last checked by
#: :meth:`LayoutSidecar.misplaced_plan`, which moves every dot off its slot: a
#: file whose build only :data:`SLOTS_CHECKED` names is checked once more.
SLOTS_ON_SLOT = "slots_on_slot"
#: Meta key holding the positions counter as this package's last write left it,
#: once :data:`SLOTS_ON_SLOT` names the build: a counter that moved without it
#: means another package placed rows (a rollback), so the check is due again.
ON_SLOT_AT = "on_slot_at"
#: How near its slot a dot must sit to count as on it, as a share of half a
#: slot spacing: well above the rounding of a stored place (``_PLACE_UNIT``)
#: and of a disc's slots after it grew, well below any place between slots.
_ON_SLOT = 1e-4

#: The SQLite floor of this module. Everything here runs on SQLite 3.24 (``ON
#: CONFLICT ... DO UPDATE``, which the file's counters already used) with the JSON
#: functions (``json_each``, ``json_group_array``, ``json_extract``), which the
#: task queue already requires (``taskq/store.py``). No ``UPDATE ... FROM``
#: (3.33): set updates go through keyed temp tables.
_FLOOR = (3, 24, 0)
#: Whether this process's SQLite has the JSON functions (None: not asked yet).
_JSON_OK: bool | None = None  # process-cache-ok: the SQLite library cannot change in a process


def json_supported() -> bool:
    """Whether this process's SQLite has the JSON functions the graph needs;
    asked once."""
    global _JSON_OK
    if _JSON_OK is None:
        try:
            db = sqlite3.connect(":memory:")
            try:
                db.execute("SELECT json_group_array(value) FROM json_each('[1]')").fetchone()
            finally:
                db.close()
            _JSON_OK = sqlite3.sqlite_version_info >= _FLOOR
        except sqlite3.Error:
            _JSON_OK = False
    return _JSON_OK


def _one(db: sqlite3.Connection, sql: str, args: Sequence = ()) -> Any:
    """The one value *sql* answers.

    Each row a statement hands back is one ``sqlite3_step``, and the sqlite3
    module gives up the interpreter lock around every step. Getting it back can
    cost the 5 ms switch interval for each busy thread in the process, so the
    catch-up asks for whole sets as one aggregated value (``json_group_array``)
    and writes whole sets from one JSON argument (``json_each``)."""
    return db.execute(sql, args).fetchone()[0]


class LayoutReplaced(RuntimeError):
    """The layout file is another build than the one a batch was planned against."""


class TooManyDiscs(ValueError):
    """A box select named more discs than the layout file has, or one twice."""


class MoreBoxesThanDiscs(TooManyDiscs):
    """More boxes than the layout file has discs: on the current revision this
    is a box drawn on another build (one with more discs)."""


def same_build(db: sqlite3.Connection, built_at: object) -> None:
    """The check every write of the upkeep pass makes (:func:`begin_write`):
    the file is still the build (``built_at``) the batch was planned against. An
    adoption or a second graph that replaced the file makes the write raise
    :class:`LayoutReplaced` and write nothing."""
    row = db.execute("SELECT value FROM meta WHERE key = 'built_at'").fetchone()
    if row is None or json.loads(row[0]) != built_at:
        raise LayoutReplaced(f"layout file is no longer build {built_at!r}")


def begin_write(db: sqlite3.Connection, built_at: object) -> None:
    """The one way an upkeep write starts, under the file's lock: the write
    transaction first (``BEGIN IMMEDIATE``, so no other connection can write
    between the check and the writes), then :func:`same_build`. The caller's
    writes and its commit follow; an exception leaves the file as it was."""
    db.execute("BEGIN IMMEDIATE")
    try:
        same_build(db, built_at)
    except BaseException:
        db.rollback()
        raise


def _write_growth(
    db: sqlite3.Connection, counts: dict, grown: dict[int, tuple[int, float]]
) -> None:
    """Store the slot counts *counts* with the discs that took a slot past their
    last (*grown*: their new count and radius), in the caller's transaction."""
    if not grown:
        return
    counts = {**counts, **{str(cid): n for cid, (n, _r) in grown.items()}}
    db.execute(
        "INSERT INTO meta (key, value) VALUES ('slots', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(counts),),
    )
    db.executemany(
        "UPDATE clusters SET r = ? WHERE id = ?", [(r, cid) for cid, (_n, r) in grown.items()]
    )


def _real(column: str) -> str:
    """*column* as text that reads back as the same double (17 digits), for a
    value aggregated into JSON, which would otherwise keep only 15."""
    return f"printf('%!.17g', {column})"


def _fixed(value: float, unit: float) -> int:
    return int(round(value * unit))


def _follow_positions(db: sqlite3.Connection) -> None:
    """After this package added one to the positions counter: move the
    :data:`ON_SLOT_AT` stamp with it, only when it held the value before (so a
    placement by another package keeps the check due)."""
    db.execute(
        "UPDATE meta SET value = (SELECT value FROM meta WHERE key = 'positions') "
        "WHERE key = ? AND CAST(value AS INTEGER) = "
        "(SELECT CAST(value AS INTEGER) - 1 FROM meta WHERE key = 'positions')",
        (ON_SLOT_AT,),
    )


def _bump(db: sqlite3.Connection, key: str) -> None:
    """Add one to the meta counter *key*, starting it at 1."""
    db.execute(
        "INSERT INTO meta (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1",
        (key,),
    )


@dataclass(frozen=True)
class PlaceItem:
    """One row to place: its vector blob (or None) and its tags as stored."""

    id: str
    kind: str
    embedding: bytes | None = None
    tags: object = None


@dataclass
class _Model:
    """What placement needs from the file, read once per file version."""

    stamp: tuple[int, int]
    proj: gl.Projection | None
    clusters: list[gl.Cluster]
    band: dict[str, gl.Cluster]


#: One slot spacing of a build's disc: ``DISC_UNIT * sqrt(pi)``; the cell of
#: the grid that finds the dots near a point (:meth:`_Slots._dot_near`).
_SPACING = gl.DISC_UNIT * math.sqrt(math.pi)


class _Slots:
    """The free sunflower slots of each topic's disc, for one placement batch.

    A full build puts a topic's rows on the slots of ``sunflower_disc(count, r)``
    (``count`` as the build kept it in meta ``slots``); each slot counts the rows
    of that topic within half a slot spacing of it, and is free at none."""

    def __init__(self, db: sqlite3.Connection, model: _Model, counts: dict) -> None:
        self._db = db
        self._by_id = {c.id: c for c in model.clusters}
        self._counts = counts
        self._discs: dict[int, tuple[np.ndarray, np.ndarray, float] | None] = {}
        #: Topics that took a slot past the last of their sunflower in this
        #: batch: ``id -> (slot count, radius)``, for the batch's writes.
        self.grown: dict[int, tuple[int, float]] = {}
        #: Every dot of the file by grid cell (:meth:`_ground`), read once, and
        #: the places of dots that left before it was read.
        self._grid: dict[tuple[int, int], list[tuple[float, float, int]]] | None = None
        self._left: list[tuple[float, float, int]] = []

    def _disc(self, cid: int) -> tuple[np.ndarray, np.ndarray, float] | None:
        if cid in self._discs:
            return self._discs[cid]
        c = self._by_id.get(cid)
        n = int(self._counts.get(str(cid)) or 0)
        if c is None or n <= 0 or c.r <= 0:
            self._discs[cid] = None
            return None
        xy = gl.sunflower_disc(n, c.r) + np.array([c.x, c.y])
        tol = 0.5 * math.sqrt(math.pi) * c.r / math.sqrt(n)
        rows = np.zeros(n, np.int64)
        # One aggregated value (see _one), the reals exact (_real).
        pts = np.array(
            json.loads(
                _one(
                    self._db,
                    f"SELECT json_group_array(json_array({_real('x')}, {_real('y')})) "
                    "FROM nodes WHERE cluster = ?",
                    (cid,),
                )
            ),
            np.float64,
        ).reshape(-1, 2)
        for s in range(0, len(pts), 256):
            d = ((pts[s : s + 256, None, :] - xy[None, :, :]) ** 2).sum(-1)
            j = d.argmin(1)
            near = d[np.arange(len(j)), j] <= tol * tol
            np.add.at(rows, j[near], 1)
        self._discs[cid] = (xy, rows, tol)
        return self._discs[cid]

    def load(self, cid: int) -> None:
        """Read topic *cid*'s disc now (the batched ``place`` reads it before a
        row of it leaves, so that row is counted on its slot and then released)."""
        self._disc(cid)

    def _slot_at(self, cid: int, x: float, y: float) -> int | None:
        """The slot of a cached disc within half a spacing of (*x*, *y*), if any."""
        disc = self._discs.get(cid)
        if disc is None:
            return None
        xy, _rows, tol = disc
        d = ((xy - (x, y)) ** 2).sum(1)
        j = int(d.argmin())
        return j if d[j] <= tol * tol else None

    def release(self, cid: int, x: float, y: float) -> None:
        """A row of *cid* at (*x*, *y*) left: its slot holds one row fewer."""
        disc = self._discs.get(cid)
        j = self._slot_at(cid, x, y)
        if disc is not None and j is not None:
            disc[1][j] = max(int(disc[1][j]) - 1, 0)
        self.unmark(cid, x, y)

    def unmark(self, cid: int, x: float, y: float) -> None:
        """The dot of *cid* at (*x*, *y*) leaves that place."""
        if self._grid is None:
            self._left.append((x, y, cid))
            return
        cell = self._grid.get((math.floor(x / _SPACING), math.floor(y / _SPACING)), [])
        if (x, y, cid) in cell:
            cell.remove((x, y, cid))

    def take(self, cid: int, x: float, y: float) -> tuple[float, float]:
        """The free slot of *cid* nearest (*x*, *y*), now taken; with every slot
        taken, the next slot of the topic's own sunflower (:meth:`grow`); (*x*,
        *y*) itself when the file records no disc for *cid*."""
        disc = self._disc(cid)
        if disc is None:
            return x, y
        xy, rows, _tol = disc
        d = ((xy - (x, y)) ** 2).sum(1)
        d[rows > 0] = np.inf
        # A slot counted free is tested against the dots of its own disc really
        # there: a dot held by the next slot (it only has to be within half a
        # spacing of it), or one off its slots, can still be within reach of
        # this one. Another disc's dots are not: a grown disc overlaps its
        # neighbours in the build's frame, and the page draws them apart.
        for j in np.argsort(d, kind="stable"):
            if not np.isfinite(d[j]):
                break
            rows[j] += 1
            if not self._dot_near(cid, float(xy[j, 0]), float(xy[j, 1]), _tol):
                self._mark(float(xy[j, 0]), float(xy[j, 1]), cid)
                return float(xy[j, 0]), float(xy[j, 1])
        at = self.grow(cid)
        self._mark(*at, cid)
        return at

    def _ground(self) -> dict[tuple[int, int], list[tuple[float, float, int]]]:
        if self._grid is None:
            self._grid = {}
            pts = json.loads(
                _one(
                    self._db,
                    f"SELECT json_group_array(json_array({_real('x')}, {_real('y')}, cluster)) "
                    "FROM nodes",
                )
            )
            left = list(self._left)
            for px, py, pc in pts:
                dot = (float(px), float(py), int(pc))
                if dot in left:
                    left.remove(dot)
                    continue
                self._mark(*dot)
        return self._grid

    def _mark(self, x: float, y: float, cid: int) -> None:
        if self._grid is None:
            return
        key = (math.floor(x / _SPACING), math.floor(y / _SPACING))
        self._grid.setdefault(key, []).append((x, y, cid))

    def _dot_near(self, cid: int, x: float, y: float, tol: float) -> bool:
        """Whether a dot of disc *cid* sits within *tol* of (*x*, *y*)."""
        grid = self._ground()
        gx, gy = math.floor(x / _SPACING), math.floor(y / _SPACING)
        for i in (gx - 1, gx, gx + 1):
            for j in (gy - 1, gy, gy + 1):
                for px, py, pc in grid.get((i, j), ()):
                    if pc == cid and (px - x) ** 2 + (py - y) ** 2 < tol * tol:
                        return True
        return False

    def grow(self, cid: int) -> tuple[float, float]:
        """Take slot *n* of topic *cid*'s sunflower, one past its last, and return
        it. ``sunflower_disc(n, r)`` puts slot *i* at ``r * sqrt((i + 0.5) / n)``,
        so with the radius raised to ``r * sqrt((n + 1) / n)`` every slot it had
        stays where it is and one more comes after the last: no other dot moves."""
        xy, rows, tol = self._discs[cid]  # type: ignore[misc]
        n = len(xy)
        c = self._by_id[cid]
        r = self.grown.get(cid, (n, c.r))[1] * math.sqrt((n + 1) / n)
        at = gl.sunflower_disc(n + 1, r)[n] + np.array([c.x, c.y])
        self._discs[cid] = (np.vstack([xy, at]), np.append(rows, 1), tol)
        self.grown[cid] = (n + 1, r)
        return float(at[0]), float(at[1])


def derived_slots(model: _Model) -> dict[str, int]:
    """Each disc's slot count worked out from the file alone, for a file built
    before meta ``slots``: a build gives a disc of *count* rows the radius
    ``DISC_UNIT * sqrt(count)`` (``_vector_layout``, ``_settle_discs``, ``_band``)
    and its rows ``sunflower_disc(count, r)``, so ``count = round((r / DISC_UNIT)^2)``."""
    return {str(c.id): int(round((c.r / gl.DISC_UNIT) ** 2)) for c in model.clusters if c.r > 0}


class LayoutSidecar:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._model: _Model | None = None

    def _connect(self) -> sqlite3.Connection:
        # ``mode=rw``: only a build creates the file, never a read or a placement.
        return sqlite3.connect(read_write_uri(self.path.resolve()), uri=True)

    def _read(self, sql: str, args: Sequence = ()) -> list[tuple]:
        """Rows of *sql*; none when there is no usable layout file yet."""
        if self.meta() is None:
            return []
        with self._lock:
            db = self._connect()
            try:
                return db.execute(sql, args).fetchall()
            finally:
                db.close()

    def _read_json(self, sql: str, args: Sequence = (), empty: Any = None) -> Any:
        """The one JSON value *sql* aggregates (see _one), parsed; *empty* when
        there is no usable layout file yet. Each real goes through
        ``printf('%!.17g', ...)`` in *sql* (:func:`_real`), which reads back as
        the same double."""
        if self.meta() is None:
            return empty
        with self._lock:
            db = self._connect()
            try:
                return json.loads(_one(db, sql, args))
            finally:
                db.close()

    # --- file state -----------------------------------------------------

    def meta(self) -> dict | None:
        """The file's meta row, or None when it is missing, corrupt or stale."""
        if not self.path.exists():
            return None
        try:
            with self._lock:
                db = self._connect()
                try:
                    # One row back, not one per key: every read asks for the meta,
                    # and each row a statement returns is a step that gives up the
                    # interpreter lock (see _one). Without the JSON functions, one
                    # row per key, so the file never looks unusable for that.
                    if json_supported():
                        rows = json.loads(
                            _one(db, "SELECT json_group_array(json_array(key, value)) FROM meta")
                        )
                    else:
                        rows = db.execute("SELECT key, value FROM meta").fetchall()
                finally:
                    db.close()
        except (sqlite3.DatabaseError, ValueError):
            return None
        meta = {k: json.loads(v) for k, v in rows}
        return meta if meta.get("version") == gl.LAYOUT_VERSION else None

    def revision(self) -> str:
        """Build time and placement counter, or "" with no usable file.

        Placing new or moved rows changes which memories a drawn box holds.
        """
        meta = self.meta()
        if meta is None:
            return ""
        return f"{meta['built_at']}.{meta.get('positions', 0)}"

    def nodes_revision(self) -> str:
        """:meth:`revision`, the weights counter and the content counter, or ""
        with no usable file.

        A node page differs only when a row is placed (``positions``), a stored
        weight changes (:meth:`set_weights`), a row leaves (:meth:`remove`) or a
        memory's content changes (:meth:`note_content`); each bumps one of them.
        """
        meta = self.meta()
        if meta is None:
            return ""
        return (
            f"{meta['built_at']}.{meta.get('positions', 0)}"
            f".{meta.get('weights', 0)}.{meta.get('content', 0)}"
        )

    def note_content(
        self, mark: str | None, built_at: object = None, forget_marks: dict | None = None
    ) -> None:
        """Bump the content counter when the store's content *mark* moved since
        the last call, or is unknown (None). A file with no mark yet (a fresh
        build, already under a new ``built_at``) only records it. *forget_marks*
        (``memory_graph_forgotten.store_marks``, read when the pass began) go in
        meta ``forget_marks`` in the same write: every forget after them is still
        to remove."""
        meta = self.meta()
        if meta is None:
            return
        last = meta.get("content_mark")
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                if mark is None or (last is not None and last != mark):
                    _bump(db, "content")
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('content_mark', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (json.dumps(mark),),
                )
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('forget_marks', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (json.dumps(forget_marks),),
                )
                db.commit()
            finally:
                db.close()

    def id_salt(self) -> bytes:
        """This file's random key for the graph's node ids, made on first use.

        It stays in the file and never reaches the browser; a rebuilt file gets a
        new one under a new :meth:`revision`, so the browser reads every id again.
        """
        found = self._read("SELECT value FROM meta WHERE key = 'id_salt'")
        if not found:
            with self._lock:
                db = self._connect()
                try:
                    db.execute(
                        "INSERT OR IGNORE INTO meta (key, value) VALUES ('id_salt', ?)",
                        (json.dumps(secrets.token_hex(16)),),
                    )
                    db.commit()
                    found = db.execute("SELECT value FROM meta WHERE key = 'id_salt'").fetchall()
                finally:
                    db.close()
        return bytes.fromhex(json.loads(found[0][0]))

    def drift(self) -> float:
        meta = self.meta() or {}
        n = int(meta.get("n") or 0)
        # A layout built while the store was empty counts each later row as drift.
        return int(meta.get("incr_count") or 0) / max(n, 1)

    def needs_rebuild(self, embed_dim: int | None = None, hold_drift: bool = False) -> bool:
        """True when the file is unusable, was built for another embedding
        width, or more than :data:`~kiro_crew.memory_graph_layout.REBUILD_DRIFT`
        of its rows were placed incrementally, unless *hold_drift* (the store is
        still embedding: each row that gets its vector moves into its topic, and
        one rebuild once embedding stops replaces many in a row)."""
        meta = self.meta()
        if meta is None:
            return True
        if embed_dim and meta.get("embed_dim") != embed_dim:
            return True
        # A file from before a forget cleared its topics' names may still name a topic
        # after a memory forgotten since: rebuilt once, while it keeps serving.
        if not meta.get(gl.FORGET_CLEARS_NAMES):
            return True
        return not hold_drift and self.drift() > gl.REBUILD_DRIFT

    def adopt(self, built: Path) -> None:
        """Replace the served file with the finished build at *built*."""
        with self._lock:
            replace_with_retry(built, self.path)
            self._model = None

    # --- reads ----------------------------------------------------------

    def summary(self) -> dict:
        """Node counts per kind and the box that holds every node."""
        totals = dict(self._read("SELECT kind, COUNT(*) FROM nodes GROUP BY kind"))
        row = self._read("SELECT MIN(x), MIN(y), MAX(x), MAX(y) FROM nodes")
        bounds = list(row[0]) if row and row[0][0] is not None else [0.0, 0.0, 0.0, 0.0]
        return {"totals": totals, "bounds": bounds}

    def clusters(self) -> list[dict]:
        # A file from before a forget cleared its topics' names may name a topic after a
        # memory forgotten since; until its rebuild lands, its topics go unnamed. A
        # band's name (id < 0) is fixed text. One statement, so the names and the mark
        # come from the same file even while a rebuild is adopted.
        rows = self._read_json(
            f"SELECT json_group_array(json_array(id, {_real('x')}, {_real('y')}, {_real('r')}, "
            "count, label)) FROM (SELECT id, x, y, r, count, CASE WHEN id < 0 OR EXISTS "
            "(SELECT 1 FROM meta WHERE key = ?) THEN label END AS label FROM clusters ORDER BY id)",
            (gl.FORGET_CLEARS_NAMES,),
            [],
        )
        return [
            {"id": i, "x": float(x), "y": float(y), "r": float(r), "count": c, "label": label}
            for i, x, y, r, c, label in rows
        ]

    @staticmethod
    def _box_where(box: Box, kinds: Iterable[str] | None) -> tuple[str, list]:
        x0, y0, x1, y1 = box
        sql = "x BETWEEN ? AND ? AND y BETWEEN ? AND ?"
        args: list = [min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)]
        kinds = list(kinds or [])
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += kinds
        return sql, args

    def nodes_in_box(
        self,
        box: Box,
        kinds: Iterable[str] | None = None,
        limit: int = PAGE_CAP,
        cursor: str | None = None,
    ) -> tuple[list[dict], str | None]:
        """Nodes inside *box*, heaviest first, at most *limit* (capped at
        :data:`PAGE_CAP`). The second value is the cursor for the next page, or
        None on the last page. A malformed cursor raises ``ValueError``.

        The cursor names the weights it was paged under: once :meth:`set_weights`
        reorders the rows, the old position skips some of them, so a cursor from
        older weights reads the box again from its first page."""
        limit = max(1, min(int(limit), PAGE_CAP))
        where, args = self._box_where(box, kinds)
        found = self._read("SELECT value FROM meta WHERE key = 'weights'")
        gen = int(json.loads(found[0][0])) if found else 0
        if cursor:
            gen_text, w_text, rowid_text = cursor.split(":", 2)
            w, rowid = float(w_text), int(rowid_text)
            if not _SQLITE_INT_MIN <= rowid <= _SQLITE_INT_MAX:
                # sqlite3 raises OverflowError binding it, which is not the ValueError
                # a malformed cursor promises; no row id this file holds is outside.
                raise ValueError("cursor row id is outside the SQLite integer range")
            if int(gen_text) == gen:
                # The cursor's row's stored weight, compared exactly; the weight
                # the cursor carries only when that row has left the file.
                at = "COALESCE((SELECT weight FROM nodes WHERE rowid = ?), ?)"
                where += f" AND (weight < {at} OR (weight = {at} AND rowid > ?))"
                args += [rowid, w, rowid, w, rowid]
        # One aggregated value for the page (see _one), its reals exact (_real).
        rows = [
            (rowid, i, k, float(x), float(y), c, float(w))
            for rowid, i, k, x, y, c, w in self._read_json(
                f"SELECT json_group_array(json_array(rowid, id, kind, {_real('x')}, {_real('y')}, "
                f"cluster, {_real('weight')})) FROM (SELECT rowid, * FROM nodes WHERE {where} "
                "ORDER BY weight DESC, rowid LIMIT ?)",
                [*args, limit + 1],
                [],
            )
        ]
        # SQLite promises no order inside json_group_array: sorted here.
        rows.sort(key=lambda r: (-r[6], r[0]))
        more = len(rows) > limit
        rows = rows[:limit]
        nodes = [
            {"id": i, "kind": k, "x": x, "y": y, "cluster": c, "weight": w}
            for _, i, k, x, y, c, w in rows
        ]
        nxt = f"{gen}:{rows[-1][6]!r}:{rows[-1][0]}" if more and rows else None
        return nodes, nxt

    @staticmethod
    def _discs_sql(boxes: Sequence[DiscBox], kinds: Iterable[str] | None) -> tuple[str, list]:
        """The statement that aggregates the ids of every row of each disc inside
        that disc's box (``(disc, x0, y0, x1, y1)``, in the build's frame), with
        its arguments: one JSON argument for the boxes, read through
        ``json_each`` and matched on the index ``(cluster, x)``."""
        rows = [
            [int(c), min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            for c, x0, y0, x1, y1 in boxes
        ]
        kinds = list(kinds or [])
        kind_sql = f" AND n.kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        # shortcut: SQLite reads a box edge from JSON text, about 1 in 2,000 of
        # them one unit off in the last place; only a dot exactly on an edge
        # can tell, and fixed-point units (_PLACE_UNIT) would close it.
        sql = (
            "SELECT json_group_array(n.id) FROM json_each(?) AS b JOIN nodes AS n "
            "ON n.cluster = json_extract(b.value, '$[0]') "
            "AND n.x BETWEEN json_extract(b.value, '$[1]') AND json_extract(b.value, '$[3]') "
            f"AND n.y BETWEEN json_extract(b.value, '$[2]') AND json_extract(b.value, '$[4]'){kind_sql}"
        )
        return sql, [json.dumps(rows), *kinds]

    @staticmethod
    def _check_discs(db: sqlite3.Connection, boxes: Sequence[DiscBox]) -> None:
        """Refuse more boxes than the file has discs, or one disc twice."""
        if len({int(b[0]) for b in boxes}) != len(boxes):
            raise TooManyDiscs("each disc has one box")
        if len(boxes) > int(_one(db, "SELECT COUNT(*) FROM clusters")):
            raise MoreBoxesThanDiscs("more boxes than the layout has discs")

    def ids_in_discs(
        self, boxes: Sequence[DiscBox], kinds: Iterable[str] | None = None
    ) -> list[str]:
        """Every id of each disc inside that disc's box, loaded on the client or
        not (box select). Raises :class:`TooManyDiscs` for more boxes than the
        file has discs, or two for one disc."""
        if self.meta() is None:
            return []
        sql, args = self._discs_sql(boxes, kinds)
        with self._lock:
            db = self._connect()
            try:
                db.execute("BEGIN")
                self._check_discs(db, boxes)
                return [str(i) for i in json.loads(_one(db, sql, args))]
            finally:
                db.close()

    def ids_at_revision(
        self, revision: str, boxes: Sequence[DiscBox], kinds: Iterable[str] | None = None
    ) -> list[str] | None:
        """Every id of each disc inside that disc's box (as :meth:`ids_in_discs`)
        when the file is still at *revision* (:meth:`revision`), else None: the
        check and the read in ONE read transaction under this file's lock, which
        every write takes, so no batch of placements can land between them (the
        box hand-off)."""
        sql, args = self._discs_sql(boxes, kinds)
        with self._lock:
            try:
                db = self._connect()
            except sqlite3.DatabaseError:
                return None
            try:
                db.execute("BEGIN")
                meta = {
                    k: json.loads(v)
                    for k, v in db.execute(
                        "SELECT key, value FROM meta WHERE key IN ('version', 'built_at', 'positions')"
                    )
                }
                if meta.get("version") != gl.LAYOUT_VERSION:
                    return None
                if f"{meta['built_at']}.{meta.get('positions', 0)}" != revision:
                    return None
                self._check_discs(db, boxes)
                return [str(i) for i in json.loads(_one(db, sql, args))]
            except sqlite3.DatabaseError:
                return None
            finally:
                db.close()

    def ids_in_box(self, box: Box, kinds: Iterable[str] | None = None) -> list[str]:
        """Every id inside *box*, loaded on the client or not (box select)."""
        where, args = self._box_where(box, kinds)
        found = self._read_json(f"SELECT json_group_array(id) FROM nodes WHERE {where}", args, [])
        return [str(i) for i in found]

    def positions(
        self, ids: Sequence[str], kinds: Iterable[str] | None = None
    ) -> dict[str, tuple[float, float]]:
        """``id -> (x, y)`` for each of *ids* the file holds, only of *kinds* when given."""
        return {i: (x, y) for i, (x, y, _cluster) in self.placed(ids, kinds).items()}

    def placed(
        self, ids: Sequence[str], kinds: Iterable[str] | None = None
    ) -> dict[str, tuple[float, float, int]]:
        """``id -> (x, y, cluster)`` for each of *ids* the file holds (search
        hits), only of *kinds* when given."""
        kinds = list(kinds or [])
        kind_sql = f" AND kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        out: dict[str, tuple[float, float, int]] = {}
        for s in range(0, len(ids), _IN_CHUNK):
            part = list(ids[s : s + _IN_CHUNK])
            q = (
                f"SELECT json_group_array(json_array(id, {_real('x')}, {_real('y')}, cluster)) "
                f"FROM nodes WHERE id IN ({','.join('?' * len(part))}){kind_sql}"
            )
            for i, x, y, cluster in self._read_json(q, [*part, *kinds], []):
                out[i] = (float(x), float(y), cluster)
        return out

    def links(self, ids: Sequence[str]) -> dict[str, list[tuple[str, float]]]:
        """``id -> [(other id, cosine), ...]`` for each of *ids*: its links to
        other memories, in both directions (see ``memory_graph_layout.memory_links``)."""
        out: dict[str, list[tuple[str, float]]] = {}
        seen: set[tuple[str, str]] = set()
        for s in range(0, len(ids), _IN_CHUNK):
            part = list(ids[s : s + _IN_CHUNK])
            marks = ",".join("?" * len(part))
            q = (
                f"SELECT json_group_array(json_array(a, b, {_real('sim')})) FROM (SELECT a, b, sim "
                f"FROM links WHERE a IN ({marks}) UNION SELECT a, b, sim FROM links WHERE b IN ({marks}))"
            )
            for a, b, sim_text in self._read_json(q, [*part, *part], []):
                sim = float(sim_text)
                pair = (min(a, b), max(a, b))
                if pair in seen:
                    continue
                seen.add(pair)
                out.setdefault(a, []).append((b, sim))
                out.setdefault(b, []).append((a, sim))
        wanted = set(ids)
        return {i: sorted(v) for i, v in out.items() if i in wanted}

    def redacted_get(self, keys: Sequence[bytes]) -> dict[bytes, str]:
        """Redacted strings filed under *keys* (:mod:`kiro_crew.memory_graph_redact`)."""
        out: dict[bytes, str] = {}
        for s in range(0, len(keys), _IN_CHUNK):
            part = list(keys[s : s + _IN_CHUNK])
            q = f"SELECT k, v FROM redacted WHERE k IN ({','.join('?' * len(part))})"
            out.update((bytes(k), v) for k, v in self._read(q, part))
        return out

    def redacted_put(self, rows: list[tuple[str, str, bytes, str]]) -> None:
        """File redacted strings ``(node, part, key, text)``, so the next read (or
        gateway) skips the chain; a node's newer answer replaces its older one."""
        if not rows or self.meta() is None:
            return
        with self._lock:
            db = self._connect()
            try:
                # Only for a node the file still holds: a read in flight must not
                # file an answer for a memory a reconcile has just forgotten.
                db.executemany(
                    "INSERT OR REPLACE INTO redacted SELECT ?, ?, ?, ? "
                    "WHERE EXISTS (SELECT 1 FROM nodes WHERE id = ?)",
                    ((node, part, k, v, node) for node, part, k, v in rows),
                )
                db.commit()
            finally:
                db.close()

    @property
    def redaction_store(self):
        """This file as a :data:`kiro_crew.memory_graph_redact.Store`."""
        return (self.redacted_get, self.redacted_put)

    def fingerprints(self) -> dict[str, str]:
        """``id -> vector fingerprint`` of every row (empty when it was not
        placed by its vector): what reconciling compares with the store."""
        return dict(self._read("SELECT id, fp FROM nodes"))

    def _with_store(self, db_path: Path, work):
        """``work(db)`` on this file with the store at *db_path* attached
        read-only as ``store``, in one read transaction. Not under this file's
        lock: only the upkeep pass calls it, and the pass holds the store's
        upkeep lock, which an adoption (the one thing the lock guards against
        between calls) also takes; so a reader never waits for the plan."""
        db = self._connect()
        try:
            db.execute("ATTACH DATABASE ? AS store", (read_only_uri(Path(db_path).resolve()),))
            db.execute("BEGIN")
            try:
                return work(db)
            finally:
                db.rollback()
        finally:
            db.close()

    def catch_up_plan(self, db_path: Path) -> tuple[int, list[str], list[tuple[str, str]]]:
        """What the store at *db_path* asks of this file, compared inside SQLite,
        once per pass: ``(rows with no vector, ids to remove, (id, kind) of the
        rows to place)``. Three aggregated values come back (see _one)."""

        def work(db: sqlite3.Connection) -> tuple[int, list[str], list[tuple[str, str]]]:
            bare = int(_one(db, _LIVE_CTE + "SELECT COUNT(*) FROM live WHERE fp = ''"))
            gone = json.loads(
                _one(
                    db,
                    _LIVE_CTE + "SELECT json_group_array(n.id) FROM main.nodes AS n "
                    "WHERE NOT EXISTS (SELECT 1 FROM live WHERE live.id = n.id)",
                )
            )
            todo = json.loads(
                _one(
                    db,
                    _LIVE_CTE + "SELECT json_group_array(json_array(l.id, l.kind)) FROM live AS l "
                    f"LEFT JOIN main.nodes AS n ON n.id = l.id WHERE {_TODO_WHERE}",
                )
            )
            # A fixed order, so a pass places the same rows in the same batches.
            return bare, sorted(str(i) for i in gone), sorted((str(i), k) for i, k in todo)

        return self._with_store(db_path, work)

    @staticmethod
    def items_for(db_path: Path, rows: Sequence[tuple[str, str]]) -> list[PlaceItem]:
        """The vector and tags of each ``(id, kind)`` of *rows* still live in the
        store at *db_path*, read from the store alone (no lock of this file), as
        one aggregated value per table. A row forgotten since the plan is left out."""
        epi = [rid for rid, kind in rows if kind == "episode"]
        sem = [rid for rid, kind in rows if kind != "episode"]
        found: dict[str, tuple[str | None, object]] = {}
        db = sqlite3.connect(read_only_uri(Path(db_path).resolve()), uri=True)
        try:
            for ids, sql in (
                (
                    epi,
                    "SELECT json_group_array(json_array(CAST(id AS TEXT), hex(embedding), tags)) "
                    "FROM episodic_memories WHERE is_deleted = 0 AND id IN",
                ),
                (
                    sem,
                    "SELECT json_group_array(json_array(CAST(key AS TEXT), hex(embedding), NULL)) "
                    "FROM semantic_memory WHERE is_deleted = 0 AND key IN",
                ),
            ):
                for at in range(0, len(ids), _IN_CHUNK):
                    part = ids[at : at + _IN_CHUNK]
                    q = f"{sql} ({','.join('?' * len(part))})"
                    for rid, blob, tags in json.loads(_one(db, q, part)):
                        found[str(rid)] = (blob, tags)
        finally:
            db.close()
        out: list[PlaceItem] = []
        for rid, kind in rows:
            if rid in found:
                blob, tags = found[rid]
                out.append(PlaceItem(rid, kind, bytes.fromhex(blob) if blob else None, tags))
        return out

    def ensure_disc_index(self, built_at: object = None) -> None:
        """Make the index a box select by disc reads (``gl.DISC_INDEX``) on a
        file built without it; nothing on a file that has it."""
        meta = self.meta()
        if meta is None:
            return
        with self._lock:
            db = self._connect()
            try:
                have = db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = 'idx_nodes_cluster_x'"
                ).fetchone()
                if have:
                    return
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                db.execute(gl.DISC_INDEX)
                db.commit()
            finally:
                db.close()

    def ensure_slots(self, built_at: object = None) -> bool:
        """Store each disc's slot count in meta ``slots`` when the file has none
        (a file built before the count was kept), worked out once from the file
        (:func:`derived_slots`). True when it wrote them."""
        meta = self.meta()
        if meta is None or meta.get("slots"):
            return False
        db = self._connect()
        try:
            counts = derived_slots(self._load_model(db))
        finally:
            db.close()
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('slots', ?) "
                    "ON CONFLICT(key) DO NOTHING",
                    (json.dumps(counts),),
                )
                db.commit()
            finally:
                db.close()
        return True

    def correction_due(self) -> bool:
        """Whether the dots of this build were not yet checked for a wrong place
        (meta :data:`SLOTS_ON_SLOT` names the build it last ran for), or rows were
        placed since by another package (meta :data:`ON_SLOT_AT` is not the
        positions counter)."""
        meta = self.meta()
        if meta is None:
            return False
        if meta.get(SLOTS_ON_SLOT) != meta.get("built_at"):
            return True
        return meta.get(ON_SLOT_AT) != meta.get("positions", 0)

    def misplaced_plan(
        self, built_at: object = None
    ) -> tuple[list[tuple[str, float, float]], dict[int, tuple[int, float]]]:
        """Where each misplaced dot goes: ``([(id, x, y)], grown discs)``.

        Per disc of the file (a topic, or the no-topic disc), with its slots
        ``sunflower_disc(count, r)`` around its centre, a dot of it is misplaced
        when (a) it is not on a slot (within :data:`_ON_SLOT` of half a slot
        spacing), or (b) its nearest slot also holds a dot nearer to it, or one
        as near with a smaller id: of the dots on one slot the nearest stays,
        ties to the smallest id, so the choice depends only on dots that stay.
        Every misplaced dot, in id order, takes the free slot of its own disc
        nearest where it is, or with none free the next slot of that disc's
        sunflower (:meth:`_Slots.grow`). Every other dot stays. Read outside the
        file's lock: only the upkeep pass writes."""
        meta = self.meta()
        if meta is None:
            return [], {}
        self.ensure_slots(built_at=meta["built_at"] if built_at is None else built_at)
        db = self._connect()
        try:
            model = self._load_model(db)
            counts = meta.get("slots") or derived_slots(model)
            nodes = json.loads(
                _one(
                    db,
                    f"SELECT json_group_array(json_array(id, cluster, {_real('x')}, "
                    f"{_real('y')})) FROM nodes",
                )
            )
            slots = _Slots(db, model, counts)
            by_cluster: dict[int, list[tuple[str, float, float]]] = {}
            for rid, cid, x, y in nodes:
                by_cluster.setdefault(int(cid), []).append((str(rid), float(x), float(y)))
            moves: list[tuple[str, float, float]] = []
            for cid in sorted(by_cluster):
                disc = slots._disc(cid)
                if disc is None:
                    continue
                xy, _rows, tol = disc
                dots = sorted(by_cluster[cid])
                pts = np.array([(x, y) for _i, x, y in dots], np.float64)
                near = np.empty(len(dots), np.int64)
                dist = np.empty(len(dots), np.float64)
                for at in range(0, len(dots), 256):
                    d = ((pts[at : at + 256, None, :] - xy[None, :, :]) ** 2).sum(-1)
                    near[at : at + 256] = d.argmin(1)
                    dist[at : at + 256] = d[np.arange(len(d)), near[at : at + 256]]
                kept: dict[int, int] = {}
                on = (tol * _ON_SLOT) ** 2
                for k in range(len(dots)):
                    if dist[k] > on:
                        continue
                    j = int(near[k])
                    # Dots are in id order, so a later one wins a slot only when nearer.
                    if j not in kept or dist[k] < dist[kept[j]]:
                        kept[j] = k
                stays = set(kept.values())
                taken = np.zeros(len(xy), np.int64)
                taken[list(kept)] = 1
                # Rebuild the disc's occupancy from the dots that stay.
                slots._discs[cid] = (xy, taken, tol)
                # Every misplaced dot leaves its place before any takes a slot: a
                # later one near a free slot must not keep an earlier one from it.
                leaving = [(k, rid, x, y) for k, (rid, x, y) in enumerate(dots) if k not in stays]
                for _k, _rid, x, y in leaving:
                    slots.unmark(cid, x, y)
                for _k, rid, x, y in leaving:
                    nx, ny = slots.take(cid, x, y)
                    moves.append((rid, nx, ny))
            return moves, slots.grown
        finally:
            db.close()

    def apply_moves(
        self,
        moves: Sequence[tuple[str, float, float]],
        grown: dict[int, tuple[int, float]],
        mark: object,
        built_at: object = None,
    ) -> None:
        """Write the places of *moves* (dots that keep their topic), the discs
        that *grown*, and, with *mark*, the build the check ran for; a few
        statements in one transaction under the file's lock."""
        meta = self.meta()
        if meta is None:
            return
        rows = [[i, _fixed(x, _PLACE_UNIT), _fixed(y, _PLACE_UNIT)] for i, x, y in moves]
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                if rows:
                    db.execute("CREATE TEMP TABLE m (id TEXT PRIMARY KEY, x REAL, y REAL)")
                    db.execute(
                        "INSERT INTO temp.m SELECT json_extract(value, '$[0]'), "
                        f"json_extract(value, '$[1]') / {_PLACE_UNIT!r}, "
                        f"json_extract(value, '$[2]') / {_PLACE_UNIT!r} FROM json_each(?)",
                        (json.dumps(rows),),
                    )
                    # The token sums a later row is placed by follow the dots, as a
                    # full build makes them from where its rows ended up.
                    db.execute(
                        "CREATE TEMP TABLE td AS SELECT t.value AS token, "
                        "SUM(m.x - n.x) AS dx, SUM(m.y - n.y) AS dy FROM temp.m AS m "
                        "JOIN nodes AS n ON n.id = m.id, json_each(n.tokens) AS t GROUP BY t.value"
                    )
                    db.execute(
                        "UPDATE tokens SET sx = sx + (SELECT dx FROM temp.td WHERE td.token = tokens.token), "
                        "sy = sy + (SELECT dy FROM temp.td WHERE td.token = tokens.token) "
                        "WHERE token IN (SELECT token FROM temp.td)"
                    )
                    db.execute(
                        "UPDATE nodes SET x = (SELECT x FROM temp.m WHERE m.id = nodes.id), "
                        "y = (SELECT y FROM temp.m WHERE m.id = nodes.id) "
                        "WHERE id IN (SELECT id FROM temp.m)"
                    )
                    _bump(db, "positions")
                    _follow_positions(db)
                _write_growth(db, meta.get("slots") or {}, grown)
                if mark is not None:
                    db.executemany(
                        "INSERT INTO meta (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        [(key, json.dumps(mark)) for key in (SLOTS_CHECKED, SLOTS_ON_SLOT)],
                    )
                    # The counter as this check leaves it (see correction_due).
                    db.execute(
                        "INSERT INTO meta (key, value) SELECT ?, COALESCE((SELECT value "
                        "FROM meta WHERE key = 'positions'), '0') WHERE true "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (ON_SLOT_AT,),
                    )
                db.commit()
            finally:
                db.close()
            if grown:
                self._model = None

    def missing(self, ids: Iterable[str]) -> list[str]:
        """Those of *ids* the file has no row for (written during a rebuild)."""
        want = list(ids)
        return [i for i in want if i not in self.positions(want)]

    # --- writes ---------------------------------------------------------

    def set_weights(self, weights: dict[str, float], built_at: object = None) -> None:
        """Store each row's recall weight. The caller computes it with recall's
        own scoring helper, so no formula lives here."""
        meta = self.meta()
        if meta is None:
            return
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                # Only rows whose weight differs are written: the same inputs give
                # the same float, so an unchanged store writes none. One statement
                # for the whole set (see _one), in fixed-point units (_WEIGHT_UNIT).
                # A keyed temp table, not UPDATE ... FROM (SQLite 3.33): see _FLOOR.
                db.execute("CREATE TEMP TABLE w (id TEXT PRIMARY KEY, v REAL NOT NULL)")
                db.execute(
                    "INSERT OR REPLACE INTO temp.w SELECT json_extract(value, '$[0]'), "
                    f"json_extract(value, '$[1]') / {_WEIGHT_UNIT!r} FROM json_each(?)",
                    (
                        json.dumps(
                            [[i, _fixed(float(w), _WEIGHT_UNIT)] for i, w in weights.items()]
                        ),
                    ),
                )
                # Its own row count: the temp table's rows are changes too.
                changed = db.execute(
                    "UPDATE nodes SET weight = (SELECT v FROM temp.w WHERE w.id = nodes.id) "
                    "WHERE id IN (SELECT id FROM temp.w) "
                    "AND weight IS NOT (SELECT v FROM temp.w WHERE w.id = nodes.id)"
                ).rowcount
                # The counter names the order node pages were paged under, and
                # moves the overview's revision: only when a weight changed.
                if changed:
                    _bump(db, "weights")
                db.commit()
            finally:
                db.close()

    def set_uniform_weight(self, kind: str, weight: float, built_at: object = None) -> None:
        """Give every row of *kind* the same *weight* in one statement: a store
        that does not fade (:func:`kiro_crew.memory_decay.applies`) weighs every
        experience 1.0. Bumps the weights counter only when a weight changed."""
        meta = self.meta()
        if meta is None:
            return
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                changed = db.execute(
                    "UPDATE nodes SET weight = ? WHERE kind = ? AND weight IS NOT ?",
                    (float(weight), kind, float(weight)),
                ).rowcount
                if changed:
                    _bump(db, "weights")
                db.commit()
            finally:
                db.close()

    def remove(self, ids: Sequence[str], built_at: object = None) -> None:
        """Drop the rows *ids* (forgotten memories), in one transaction of a few
        statements whatever their number (see _one)."""
        meta = self.meta()
        if meta is None or not ids:
            return
        gone = json.dumps(list(ids))
        in_gone = "IN (SELECT value FROM json_each(?))"
        with self._lock:
            db = self._connect()
            try:
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                # Each topic loses its rows. A topic's name can be a forgotten
                # memory's own title, or words of its text: the topic goes unnamed
                # until the next build names it from the rows that are left. A
                # band's name (id < 0) is fixed text.
                db.execute("CREATE TEMP TABLE d (k INTEGER PRIMARY KEY, c INTEGER NOT NULL)")
                db.execute(
                    f"INSERT INTO temp.d SELECT cluster, COUNT(*) FROM nodes WHERE id {in_gone} "
                    "GROUP BY cluster",
                    (gone,),
                )
                db.execute(
                    "UPDATE clusters SET count = MAX(count - (SELECT c FROM temp.d WHERE k = clusters.id), 0), "
                    "label = CASE WHEN id >= 0 THEN NULL ELSE label END "
                    "WHERE id IN (SELECT k FROM temp.d)"
                )
                db.execute(f"DELETE FROM links WHERE a {in_gone} OR b {in_gone}", (gone, gone))
                # A forgotten memory's redacted id and label leave with it.
                db.execute(f"DELETE FROM redacted WHERE node {in_gone}", (gone,))
                # The page drops each row at once when it next asks what left
                # (removed_since), however its own reads are going.
                db.execute(_REMOVED_TABLE)
                found = db.execute("SELECT value FROM meta WHERE key = 'removals'").fetchone()
                base = int(found[0]) if found else 0
                leaving = [
                    r[0]
                    for r in db.execute(
                        f"SELECT id FROM nodes WHERE id {in_gone} ORDER BY id", (gone,)
                    )
                ]
                db.executemany(
                    "INSERT INTO removed (seq, id) VALUES (?, ?)",
                    [(base + i + 1, rid) for i, rid in enumerate(leaving)],
                )
                if leaving:
                    db.execute(
                        "INSERT INTO meta (key, value) VALUES ('removals', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(base + len(leaving)),),
                    )
                removed = db.execute(f"DELETE FROM nodes WHERE id {in_gone}", (gone,)).rowcount
                if removed:
                    db.execute(
                        "DELETE FROM removed WHERE seq <= "
                        "(SELECT CAST(value AS INTEGER) FROM meta WHERE key = 'removals') - ?",
                        (REMOVED_KEEP,),
                    )
                    # Each forgotten row counts toward the rebuild that names topics again.
                    db.execute(
                        "UPDATE meta SET value = CAST(value AS INTEGER) + ? WHERE key = 'incr_count'",
                        (removed,),
                    )
                    _bump(db, "content")
                db.commit()
            finally:
                db.close()

    def removed_since(self, since: int | None) -> tuple[str, int, list[str] | None]:
        """``(built_at, removals, ids)`` read in one snapshot: the file's build,
        its removals counter, and the ids that left the layout after *since*
        (that counter as an earlier call returned it), oldest first.

        *ids* is None when it cannot be told: *since* is None, ahead of the
        counter, or older than the :data:`REMOVED_KEEP` newest removals the file
        keeps. ``("", 0, None)`` with no usable file.
        """
        if self.meta() is None:
            return "", 0, None
        with self._lock:
            db = self._connect()
            try:
                db.execute("BEGIN")
                meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
                built_at = str(json.loads(meta.get("built_at", '""')))
                removals = int(meta.get("removals", 0))
                if since is None or since > removals or since < removals - REMOVED_KEEP:
                    return built_at, removals, None
                if since == removals:
                    return built_at, removals, []
                rows = db.execute(
                    "SELECT id FROM removed WHERE seq > ? AND seq <= ? ORDER BY seq",
                    (since, removals),
                ).fetchall()
                return built_at, removals, [r[0] for r in rows]
            finally:
                db.close()

    def _load_model(self, db: sqlite3.Connection) -> _Model:
        st = self.path.stat()
        stamp = (st.st_mtime_ns, st.st_ino)
        if self._model is not None and self._model.stamp == stamp:
            return self._model
        proj = None
        row = db.execute("SELECT dim, mean, basis FROM projection").fetchone()
        if row:
            dim, mean, basis = row
            proj = gl.Projection(
                dim=dim,
                mean=np.frombuffer(mean, np.float32),
                basis=np.frombuffer(basis, np.float32).reshape(dim, gl.PROJ_DIM),
            )
        clusters: list[gl.Cluster] = []
        band: dict[str, gl.Cluster] = {}
        # One aggregated value (see _one), blobs as hex and reals exact (_real).
        rows = json.loads(
            _one(
                db,
                f"SELECT json_group_array(json_array(id, {_real('x')}, {_real('y')}, {_real('r')}, "
                f"count, label, hex(centre), hex(axes), {_real('scale')})) FROM clusters",
            )
        )
        for cid, x, y, r, count, label, centre, axes, scale in rows:
            c = gl.Cluster(cid, float(x), float(y), float(r), count, label)
            if centre and axes:
                c.centre = np.frombuffer(bytes.fromhex(centre), np.float32)
                c.axes = np.frombuffer(bytes.fromhex(axes), np.float32).reshape(2, gl.PROJ_DIM)
                c.scale = float(scale) if scale not in (None, "") else 0.0
            if cid < 0 and label:
                band[label] = c
            clusters.append(c)
        self._model = _Model(stamp, proj, clusters, band)
        return self._model

    def place(
        self, items: Sequence[PlaceItem], built_at: object = None
    ) -> dict[str, tuple[float, float]]:
        """Place new or changed rows without moving any other row.

        A row with a vector of the file's width goes where its nearest
        cluster's map puts it. A row without one goes to the rarity-weighted
        mean of its tokens' positions, inside the nearest topic's disc, else onto the
        no-topic disc. Either way it then takes the free sunflower slot of that
        disc nearest the place (:class:`_Slots`), while the disc has one. A
        changed row is moved, never duplicated, and frees the slot it left.
        """
        meta = self.meta()
        if meta is None or not items:
            return {}
        # One row per id: a later item for the same id is the one placed.
        items = list({item.id: item for item in items}.values())
        ids = json.dumps([item.id for item in items])
        in_ids = "IN (SELECT value FROM json_each(?))"
        placed: dict[str, tuple[float, float]] = {}
        # The reads and the placing run on a connection of their own, outside
        # this file's lock, so a reader waits only for the writes below. Only one
        # writer at a time exists (the upkeep pass, under the store's upkeep
        # lock), so what is read here is still what the writes start from.
        db = self._connect()
        try:
            model = self._load_model(db)
            n_rows = max(int(meta.get("n") or 0), 1)
            # The whole batch's reads are three aggregated values (see _one):
            # the rows' current topics and the sums of the tokens they carry.
            # Each row's current place: its topic and (x, y), exact (_real).
            old: dict[str, tuple[int, float, float]] = {
                rid: (int(c), float(x), float(y))
                for rid, (c, x, y) in json.loads(
                    _one(
                        db,
                        f"SELECT json_group_object(id, json_array(cluster, {_real('x')}, "
                        f"{_real('y')})) FROM nodes WHERE id {in_ids}",
                        (ids,),
                    )
                ).items()
            }
            toks_of = {item.id: gl.row_tokens(item.id, item.kind, item.tags) for item in items}
            wanted = sorted({t for toks in toks_of.values() for t in toks})
            token_rows: dict[str, tuple[int, float, float]] = {
                t: (int(n), float(sx), float(sy))
                for t, (n, sx, sy) in json.loads(
                    _one(
                        db,
                        "SELECT json_group_object(token, json_array(n, sx, sy)) FROM tokens "
                        "WHERE token IN (SELECT value FROM json_each(?))",
                        (json.dumps(wanted),),
                    )
                ).items()
            }
            by_vector = self._vector_places(items, model)
            # Occupancy read from this same connection, before any write of the
            # batch: each row placed again is still at its old place here.
            counts = meta.get("slots") or derived_slots(model)
            slots = _Slots(db, model, counts)
            rows: list[list] = []
            delta: dict[int, int] = {}
            unname: set[int] = set()
            touched: set[str] = set()
            # Every row placed again leaves its place before any row takes a slot:
            # the slot it leaves is free from now on, for it too, and a later row
            # of the batch does not keep an earlier one from a slot it is leaving.
            for item in items:
                was = old.get(item.id)
                if was is not None:
                    slots.load(was[0])
                    slots.release(*was)
            for item in items:
                toks = toks_of[item.id]
                was = old.get(item.id)
                x, y, cid, how = self._choose_place(
                    item, toks, was, by_vector.get(item.id), model, token_rows, n_rows
                )
                # Onto the topic's free slot nearest that place, the one it left
                # included, so a moved row leaves no hole in the disc.
                x, y = slots.take(cid, x, y)
                # Stored in fixed-point units, so the double kept is this one.
                x = _fixed(x, _PLACE_UNIT) / _PLACE_UNIT
                y = _fixed(y, _PLACE_UNIT) / _PLACE_UNIT
                if was is not None:
                    delta[was[0]] = delta.get(was[0], 0) - 1
                    if was[0] != cid:
                        # The topic it left may be named after it: a later forget only
                        # reaches the topic it moved to (remove clears that one).
                        unname.add(was[0])
                delta[cid] = delta.get(cid, 0) + 1
                # Any vector, placed by it or not: the reconcile compares it with the live one.
                fp = gl.vector_fingerprint(item.embedding) if item.embedding else ""
                rows.append(
                    [
                        item.id,
                        item.kind,
                        _fixed(x, _PLACE_UNIT),
                        _fixed(y, _PLACE_UNIT),
                        cid,
                        how,
                        json.dumps(toks),
                        fp,
                    ]
                )
                for t in toks:
                    n, sx, sy = token_rows.get(t, (0, 0.0, 0.0))
                    token_rows[t] = (n + 1, sx + x, sy + y)
                    touched.add(t)
                placed[item.id] = (x, y)
        finally:
            db.close()
        with self._lock:
            db = self._connect()
            try:
                # The places were computed from this build: written only into it.
                begin_write(db, meta["built_at"] if built_at is None else built_at)
                # The writes: a few statements for the whole batch, in one transaction.
                db.execute(f"DELETE FROM links WHERE a {in_ids} OR b {in_ids}", (ids, ids))
                db.execute(f"DELETE FROM nodes WHERE id {in_ids}", (ids,))
                db.execute(
                    "INSERT INTO nodes (id, kind, x, y, cluster, placed_by, placed_incr, tokens, fp) "
                    "SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), "
                    f"json_extract(value, '$[2]') / {_PLACE_UNIT!r}, "
                    f"json_extract(value, '$[3]') / {_PLACE_UNIT!r}, json_extract(value, '$[4]'), "
                    "json_extract(value, '$[5]'), 1, json_extract(value, '$[6]'), "
                    "json_extract(value, '$[7]') FROM json_each(?)",
                    (json.dumps(rows),),
                )
                db.execute("CREATE TEMP TABLE d (k INTEGER PRIMARY KEY, v INTEGER NOT NULL)")
                db.execute(
                    "INSERT INTO temp.d SELECT json_extract(value, '$[0]'), "
                    "json_extract(value, '$[1]') FROM json_each(?)",
                    (json.dumps([[k, v] for k, v in delta.items() if v]),),
                )
                db.execute(
                    "UPDATE clusters SET count = MAX(count + (SELECT v FROM temp.d WHERE k = clusters.id), 0) "
                    "WHERE id IN (SELECT k FROM temp.d)"
                )
                if unname:
                    db.execute(
                        "UPDATE clusters SET label = NULL WHERE id >= 0 AND id IN "
                        "(SELECT value FROM json_each(?))",
                        (json.dumps(sorted(unname)),),
                    )
                # Token sums are kept as bound doubles would be: Python's own
                # sums, handed over through json_each (a sum is never compared
                # for equality, only averaged).
                db.execute(
                    "INSERT INTO tokens (token, n, sx, sy) SELECT json_extract(value, '$[0]'), "
                    "json_extract(value, '$[1]'), json_extract(value, '$[2]'), "
                    "json_extract(value, '$[3]') FROM json_each(?) WHERE true "
                    "ON CONFLICT(token) DO UPDATE SET n = excluded.n, sx = excluded.sx, sy = excluded.sy",
                    (json.dumps([[t, *token_rows[t]] for t in sorted(touched)]),),
                )
                incr = int(meta.get("incr_count") or 0) + len(placed)
                db.execute(
                    "UPDATE meta SET value = ? WHERE key = 'incr_count'", (json.dumps(incr),)
                )
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('positions', '1') "
                    "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
                )
                _follow_positions(db)
                _write_growth(db, counts, slots.grown)
                db.commit()
            finally:
                db.close()
            if slots.grown:
                # A disc's radius changed: the cached maps are read again.
                self._model = None
            # This process's own write changed the file's stamp; the cached
            # maps are still those the file holds.
            if self._model is not None:
                st = self.path.stat()
                self._model.stamp = (st.st_mtime_ns, st.st_ino)
        return placed

    @staticmethod
    def _choose_place(
        item: PlaceItem,
        toks: list[str],
        was: tuple[int, float, float] | None,
        by_vector: tuple[float, float, int, str] | None,
        model: _Model,
        token_rows: dict[str, tuple[int, float, float]],
        n_rows: int,
    ) -> tuple[float, float, int, str]:
        """The one step that chooses where a row goes: ``(x, y, topic, how)``.
        Its input is the row (*item*, its tokens), where it sits now (*was*: its
        topic and place, None for a new row), its vector's place when it has one
        (*by_vector*, computed for the whole batch at once), and what the topics
        hold (*model*, and the token sums of *token_rows*). Pure: it reads and
        writes nothing, so it runs outside the file's lock."""
        if by_vector is not None:
            return by_vector
        return LayoutSidecar._where_without_vector(item, toks, model, token_rows, n_rows)

    @staticmethod
    def _where(
        item: PlaceItem,
        toks: list[str],
        model: _Model,
        token_rows: dict[str, tuple[int, float, float]],
        n_rows: int,
    ) -> tuple[float, float, int, str]:
        at = LayoutSidecar._vector_places([item], model).get(item.id)
        if at is not None:
            return at
        return LayoutSidecar._where_without_vector(item, toks, model, token_rows, n_rows)

    @staticmethod
    def _vector_places(
        items: Sequence[PlaceItem], model: _Model
    ) -> dict[str, tuple[float, float, int, str]]:
        """Where each item with a vector of the file's width goes: projected all
        at once, then by its nearest cluster's map. Items without one are left out."""
        proj = model.proj
        if proj is None:
            return {}
        width = proj.dim * 4
        mine = [item for item in items if item.embedding and len(item.embedding) == width]
        mapped = [c for c in model.clusters if c.centre is not None]
        if not mine or not mapped:
            return {}
        raw = np.frombuffer(b"".join(item.embedding for item in mine), np.float32)  # type: ignore[misc]
        vecs = proj.project(raw.reshape(len(mine), proj.dim))
        centres = np.stack([c.centre for c in mapped])  # type: ignore[misc]
        out: dict[str, tuple[float, float, int, str]] = {}
        # The nearest centre of each row, as gl.nearest_cluster finds it (the
        # first of equal distances), for 256 rows at a time.
        axes = np.stack([c.axes for c in mapped])  # type: ignore[misc]
        scale = np.array([c.scale for c in mapped])
        radius = np.array([c.r for c in mapped])
        at = np.array([[c.x, c.y] for c in mapped])
        # gl.local_position for every row at once: a numpy call can give up the
        # interpreter lock, so one call per row would cost a switch per row
        # beside busy threads (see _one).
        for s in range(0, len(mine), 256):
            part = vecs[s : s + 256]
            diff = centres[None, :, :] - part[:, None, :]
            k = np.argmin(np.einsum("mkd,mkd->mk", diff, diff), axis=1)
            raw = np.einsum("mid,md->mi", axes[k], part - centres[k])
            places = at[k] + gl.spread_disc(raw, scale[k], radius[k])  # type: ignore[arg-type]
            for item, kk, (x, y) in zip(mine[s : s + 256], k, places):
                out[item.id] = (float(x), float(y), mapped[int(kk)].id, gl.PLACED_VECTOR)
        return out

    @staticmethod
    def _where_without_vector(
        item: PlaceItem,
        toks: list[str],
        model: _Model,
        token_rows: dict[str, tuple[int, float, float]],
        n_rows: int,
    ) -> tuple[float, float, int, str]:
        cap = gl.token_cap(n_rows)
        idf = {
            t: math.log(n_rows / token_rows[t][0])
            for t in toks
            if t in token_rows and token_rows[t][0] <= cap and token_rows[t][0] < n_rows
        }
        pos = gl.token_position(toks, token_rows, idf)
        if pos is not None:
            vector_clusters = [c for c in model.clusters if c.id >= 0]
            near = min(
                vector_clusters or model.clusters,
                key=lambda c: (c.x - pos[0]) ** 2 + (c.y - pos[1]) ** 2,
            )
            # Inside the nearest topic's own disc, never over a neighbour's.
            jx, jy = gl.jitter(item.id, near.r * 0.9)
            return near.x + jx, near.y + jy, near.id, gl.PLACED_TOKENS
        arc = model.band.get(gl.NO_TOPIC_LABEL) or model.band.get(gl.band_group(item.id, item.kind))
        if arc is not None:
            jx, jy = gl.jitter(item.id, max(arc.r * 0.9, 1.0))
            return arc.x + jx, arc.y + jy, arc.id, gl.PLACED_BAND
        # A file built with no no-topic disc: inside the topic nearest the middle,
        # so the graph keeps one shape until the next build gives the row its disc.
        if model.clusters:
            mid = min(model.clusters, key=lambda c: c.x * c.x + c.y * c.y)
            jx, jy = gl.jitter(item.id, max(mid.r * 0.9, 1.0))
            return mid.x + jx, mid.y + jy, mid.id, gl.PLACED_BAND
        jx, jy = gl.jitter(item.id, 1.0)
        return jx, jy, 0, gl.PLACED_BAND
