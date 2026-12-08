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
from typing import Iterable, Sequence

import numpy as np

from kiro_crew import memory_graph_layout as gl
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.memory_graph_files import PAGE_CAP
from kiro_crew.sqlite_uri import read_write_uri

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
        pts = np.array(
            self._db.execute("SELECT x, y FROM nodes WHERE cluster = ?", (cid,)).fetchall(),
            np.float64,
        ).reshape(-1, 2)
        for s in range(0, len(pts), 256):
            d = ((pts[s : s + 256, None, :] - xy[None, :, :]) ** 2).sum(-1)
            j = d.argmin(1)
            near = d[np.arange(len(j)), j] <= tol * tol
            np.add.at(rows, j[near], 1)
        self._discs[cid] = (xy, rows, tol)
        return self._discs[cid]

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

    def take(self, cid: int, x: float, y: float) -> tuple[float, float]:
        """The free slot of *cid* nearest (*x*, *y*), now taken; (*x*, *y*) itself
        when the disc has no free slot (or the file records no slots)."""
        disc = self._disc(cid)
        if disc is None:
            return x, y
        xy, rows, _tol = disc
        if rows.all():
            # An overflow row: it still counts on the slot it sits on, if any.
            j_at = self._slot_at(cid, x, y)
            if j_at is not None:
                rows[j_at] += 1
            return x, y
        d = ((xy - (x, y)) ** 2).sum(1)
        d[rows > 0] = np.inf
        j = int(d.argmin())
        rows[j] += 1
        return float(xy[j, 0]), float(xy[j, 1])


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

    # --- file state -----------------------------------------------------

    def meta(self) -> dict | None:
        """The file's meta row, or None when it is missing, corrupt or stale."""
        if not self.path.exists():
            return None
        try:
            with self._lock:
                db = self._connect()
                try:
                    rows = db.execute("SELECT key, value FROM meta").fetchall()
                finally:
                    db.close()
        except sqlite3.DatabaseError:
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

    def note_content(self, mark: str | None) -> None:
        """Bump the content counter when the store's content *mark* moved since
        the last call, or is unknown (None). A file with no mark yet (a fresh
        build, already under a new ``built_at``) only records it."""
        meta = self.meta()
        if meta is None:
            return
        last = meta.get("content_mark")
        with self._lock:
            db = self._connect()
            try:
                if mark is None or (last is not None and last != mark):
                    _bump(db, "content")
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('content_mark', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (json.dumps(mark),),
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
        rows = self._read(
            "SELECT id, x, y, r, count, CASE WHEN id < 0 OR EXISTS "
            "(SELECT 1 FROM meta WHERE key = ?) THEN label END FROM clusters ORDER BY id",
            (gl.FORGET_CLEARS_NAMES,),
        )
        return [
            {"id": i, "x": x, "y": y, "r": r, "count": c, "label": label}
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
                where += " AND (weight < ? OR (weight = ? AND rowid > ?))"
                args += [w, w, rowid]
        rows = self._read(
            "SELECT rowid, id, kind, x, y, cluster, weight FROM nodes WHERE "
            f"{where} ORDER BY weight DESC, rowid LIMIT ?",
            [*args, limit + 1],
        )
        more = len(rows) > limit
        rows = rows[:limit]
        nodes = [
            {"id": i, "kind": k, "x": x, "y": y, "cluster": c, "weight": w}
            for _, i, k, x, y, c, w in rows
        ]
        nxt = f"{gen}:{rows[-1][6]!r}:{rows[-1][0]}" if more and rows else None
        return nodes, nxt

    def ids_in_box(self, box: Box, kinds: Iterable[str] | None = None) -> list[str]:
        """Every id inside *box*, loaded on the client or not (box select)."""
        where, args = self._box_where(box, kinds)
        return [r[0] for r in self._read(f"SELECT id FROM nodes WHERE {where}", args)]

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
            q = f"SELECT id, x, y, cluster FROM nodes WHERE id IN ({','.join('?' * len(part))}){kind_sql}"
            for i, x, y, cluster in self._read(q, [*part, *kinds]):
                out[i] = (x, y, cluster)
        return out

    def links(self, ids: Sequence[str]) -> dict[str, list[tuple[str, float]]]:
        """``id -> [(other id, cosine), ...]`` for each of *ids*: its links to
        other memories, in both directions (see ``memory_graph_layout.memory_links``)."""
        out: dict[str, list[tuple[str, float]]] = {}
        seen: set[tuple[str, str]] = set()
        for s in range(0, len(ids), _IN_CHUNK):
            part = list(ids[s : s + _IN_CHUNK])
            marks = ",".join("?" * len(part))
            q = f"SELECT a, b, sim FROM links WHERE a IN ({marks}) UNION SELECT a, b, sim FROM links WHERE b IN ({marks})"
            for a, b, sim in self._read(q, [*part, *part]):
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

    def missing(self, ids: Iterable[str]) -> list[str]:
        """Those of *ids* the file has no row for (written during a rebuild)."""
        want = list(ids)
        return [i for i in want if i not in self.positions(want)]

    # --- writes ---------------------------------------------------------

    def set_weights(self, weights: dict[str, float]) -> None:
        """Store each row's recall weight. The caller computes it with recall's
        own scoring helper, so no formula lives here."""
        if self.meta() is None:
            return
        with self._lock:
            db = self._connect()
            try:
                before = db.total_changes
                # Only rows whose weight differs are written: the same inputs give
                # the same float, so an unchanged store writes none.
                db.executemany(
                    "UPDATE nodes SET weight = ? WHERE id = ? AND weight IS NOT ?",
                    ((float(w), i, float(w)) for i, w in weights.items()),
                )
                # The counter names the order node pages were paged under, and
                # moves the overview's revision: only when a weight changed.
                if db.total_changes != before:
                    _bump(db, "weights")
                db.commit()
            finally:
                db.close()

    def remove(self, ids: Sequence[str]) -> None:
        if self.meta() is None:
            return
        with self._lock:
            db = self._connect()
            try:
                removed = 0
                for rid in ids:
                    row = db.execute("SELECT cluster FROM nodes WHERE id = ?", (rid,)).fetchone()
                    if row is None:
                        continue
                    db.execute("DELETE FROM nodes WHERE id = ?", (rid,))
                    db.execute("DELETE FROM links WHERE a = ? OR b = ?", (rid, rid))
                    # A forgotten memory's redacted id and label leave with it.
                    db.execute("DELETE FROM redacted WHERE node = ?", (rid,))
                    db.execute("UPDATE clusters SET count = MAX(count - 1, 0) WHERE id = ?", row)
                    # A topic's name can be the forgotten memory's own title, or words of
                    # its text: the topic goes unnamed until the next build names it from
                    # the rows that are left. A band's name (id < 0) is fixed text.
                    db.execute("UPDATE clusters SET label = NULL WHERE id = ? AND id >= 0", row)
                    # The page drops the row at once when it next asks what left
                    # (removed_since), however its own tile reads are going.
                    db.execute(_REMOVED_TABLE)
                    _bump(db, "removals")
                    db.execute(
                        "INSERT INTO removed (seq, id) "
                        "SELECT CAST(value AS INTEGER), ? FROM meta WHERE key = 'removals'",
                        (rid,),
                    )
                    removed += 1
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
        for cid, x, y, r, count, label, centre, axes, scale in db.execute(
            "SELECT id, x, y, r, count, label, centre, axes, scale FROM clusters"
        ):
            c = gl.Cluster(cid, x, y, r, count, label)
            if centre is not None and axes is not None:
                c.centre = np.frombuffer(centre, np.float32)
                c.axes = np.frombuffer(axes, np.float32).reshape(2, gl.PROJ_DIM)
                c.scale = float(scale or 0.0)
            if cid < 0 and label:
                band[label] = c
            clusters.append(c)
        self._model = _Model(stamp, proj, clusters, band)
        return self._model

    def place(self, items: Sequence[PlaceItem]) -> dict[str, tuple[float, float]]:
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
        placed: dict[str, tuple[float, float]] = {}
        with self._lock:
            db = self._connect()
            try:
                model = self._load_model(db)
                n_rows = max(int(meta.get("n") or 0), 1)
                token_rows = dict(
                    (t, (n, sx, sy))
                    for t, n, sx, sy in db.execute("SELECT token, n, sx, sy FROM tokens")
                )
                slots = _Slots(db, model, meta.get("slots") or {})
                for item in items:
                    row = db.execute(
                        "SELECT cluster, x, y FROM nodes WHERE id = ?", (item.id,)
                    ).fetchone()
                    old = None if row is None else (row[0],)
                    if row is not None:
                        db.execute("DELETE FROM nodes WHERE id = ?", (item.id,))
                        db.execute("DELETE FROM links WHERE a = ? OR b = ?", (item.id, item.id))
                        db.execute(
                            "UPDATE clusters SET count = MAX(count - 1, 0) WHERE id = ?",
                            (row[0],),
                        )
                        slots.release(row[0], row[1], row[2])
                    toks = gl.row_tokens(item.id, item.kind, item.tags)
                    x, y, cid, how = self._where(item, toks, model, token_rows, n_rows)
                    # Onto the topic's free slot nearest that place, the one it left
                    # included, so a moved row leaves no hole in the disc.
                    x, y = slots.take(cid, x, y)
                    if old is not None and old[0] != cid:
                        # The topic it left may be named after it: a later forget only
                        # reaches the topic it moved to (remove clears that one).
                        db.execute("UPDATE clusters SET label = NULL WHERE id = ? AND id >= 0", old)
                    # Any vector, placed by it or not: the reconcile compares it with the live one.
                    fp = gl.vector_fingerprint(item.embedding) if item.embedding else ""
                    db.execute(
                        "INSERT INTO nodes (id, kind, x, y, cluster, placed_by, placed_incr, tokens, fp) "
                        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
                        (item.id, item.kind, x, y, cid, how, json.dumps(toks), fp),
                    )
                    db.execute("UPDATE clusters SET count = count + 1 WHERE id = ?", (cid,))
                    for t in toks:
                        n, sx, sy = token_rows.get(t, (0, 0.0, 0.0))
                        token_rows[t] = (n + 1, sx + x, sy + y)
                        db.execute(
                            "INSERT INTO tokens VALUES (?, ?, ?, ?) ON CONFLICT(token) DO UPDATE "
                            "SET n = excluded.n, sx = excluded.sx, sy = excluded.sy",
                            (t, *token_rows[t]),
                        )
                    placed[item.id] = (x, y)
                incr = int(meta.get("incr_count") or 0) + len(placed)
                db.execute(
                    "UPDATE meta SET value = ? WHERE key = 'incr_count'", (json.dumps(incr),)
                )
                db.execute(
                    "INSERT INTO meta (key, value) VALUES ('positions', '1') "
                    "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
                )
                db.commit()
            finally:
                db.close()
            # This process's own write changed the file's stamp; the cached
            # maps are still those the file holds.
            if self._model is not None:
                st = self.path.stat()
                self._model.stamp = (st.st_mtime_ns, st.st_ino)
        return placed

    @staticmethod
    def _where(
        item: PlaceItem,
        toks: list[str],
        model: _Model,
        token_rows: dict[str, tuple[int, float, float]],
        n_rows: int,
    ) -> tuple[float, float, int, str]:
        proj = model.proj
        if proj is not None and item.embedding and len(item.embedding) == proj.dim * 4:
            vec = proj.project(np.frombuffer(item.embedding, np.float32).reshape(1, -1))[0]
            cluster = gl.nearest_cluster(model.clusters, vec)
            if cluster is not None:
                x, y = gl.local_position(cluster, vec)
                return x, y, cluster.id, gl.PLACED_VECTOR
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
