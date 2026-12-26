"""The free slots of each topic's disc in a memory graph layout file.

:class:`_Slots` is what :meth:`kiro_crew.memory_graph_sidecar.LayoutSidecar.place`
puts a row on: the sunflower slot of its topic's disc nearest where a full build
would put it, or one past the disc's last slot. :func:`_one` and :func:`_real`
are the file's aggregated reads, shared with the sidecar.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from kiro_crew import memory_graph_layout as gl
from kiro_crew._sqlite_compat import sqlite3


def _one(db: sqlite3.Connection, sql: str, args: Sequence = ()) -> Any:
    """The one value *sql* answers.

    Each row a statement hands back is one ``sqlite3_step``, and the sqlite3
    module gives up the interpreter lock around every step. Getting it back can
    cost the 5 ms switch interval for each busy thread in the process, so the
    catch-up asks for whole sets as one aggregated value (``json_group_array``)
    and writes whole sets from one JSON argument (``json_each``)."""
    return db.execute(sql, args).fetchone()[0]


def _real(column: str) -> str:
    """*column* as text that reads back as the same double (17 digits), for a
    value aggregated into JSON, which would otherwise keep only 15."""
    return f"printf('%!.17g', {column})"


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
