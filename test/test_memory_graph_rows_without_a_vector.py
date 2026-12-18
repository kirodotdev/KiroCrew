"""Rows with no usable vector in the memory graph's layout.

A stored vector with a NaN or an infinity has no direction: the build reads it as no vector, as
the store index does (``store_index._unit``), so it cannot leave the store's graph unbuilt."""

from __future__ import annotations

import math
import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout import _episode, _fact, _make_store, _topic
from test_memory_graph_layout_api import _db, _ready, _seed, _tier
from test_memory_graph_unusable_build import NAME, _in_process_child, _statuses

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_service
from kiro_crew.memory_graph_sidecar import LayoutSidecar

env = _member_env

#: Spoiled rows, by index and value set: one NaN, +inf or -inf, or all NaN (and a fact).
SPOILED: dict[str, tuple[int | slice, float]] = {
    "a7": (3, math.nan),
    "a30": (3, math.inf),
    "b12": (3, -math.inf),
    "b40": (slice(None), math.nan),
    "notes.alpha.k3": (3, math.nan),
}


def _store(path: Path, spoiled: bool) -> tuple[Path, LayoutSidecar, dict]:
    """60 experiences about topic A (``alpha*``), 60 about B (``beta*``), 8 facts about A
    (``notes.alpha.k<i>``), and its layout built; a3's vector is zero and a9's has a 3e38. A
    :data:`SPOILED` row has its spoiled vector if *spoiled*, else none."""
    rng = np.random.default_rng(11)
    path.mkdir()
    store = path / "memory.db"

    def vec(rid: str, v: np.ndarray) -> np.ndarray | None:
        if rid not in SPOILED:
            return v
        bad = v.copy()
        bad[SPOILED[rid][0]] = SPOILED[rid][1]
        return bad if spoiled else None

    a = _topic(rng, 0, 60)
    a[3], a[9, 2] = 0.0, 3e38
    with closing(_make_store(store)) as db, db:
        for i, v in enumerate(a):
            _episode(db, f"a{i}", vec(f"a{i}", v), tags=[f"alpha{i % 12}"])
        for i, v in enumerate(_topic(rng, 1, 60)):
            _episode(db, f"b{i}", vec(f"b{i}", v), tags=[f"beta{i % 12}"])
        for i, v in enumerate(_topic(rng, 0, 8)):
            _fact(db, f"notes.alpha.k{i}", vec(f"notes.alpha.k{i}", v))
    side = LayoutSidecar(gl.sidecar_path(store))
    return store, side, gl.build_sidecar(store, side.path)


def _nodes(side: LayoutSidecar) -> dict[str, tuple]:
    with closing(sqlite3.connect(side.path)) as db:
        rows = db.execute("SELECT id, x, y, cluster, placed_by, fp FROM nodes")
        return {str(r[0]): tuple(r[1:]) for r in rows}


def test_a_non_finite_vector_is_read_as_no_vector(tmp_path: Path) -> None:
    store, side, report = _store(tmp_path / "spoiled", spoiled=True)
    _bare, twin, _report = _store(tmp_path / "bare", spoiled=False)
    assert report["n"] == 128
    # A zero vector and a 3e38 still count as vectors: only the spoiled ones do not.
    assert report["placed_by"][gl.PLACED_VECTOR] == 128 - len(SPOILED)
    got, bare = _nodes(side), _nodes(twin)
    assert all(math.isfinite(x) and math.isfinite(y) for x, y, *_rest in got.values())
    # Every row is placed by the same means, to the same place, as where those have no vector.
    assert {i: r[:4] for i, r in got.items()} == {i: r[:4] for i, r in bare.items()}
    # The spoiled vector is filed, so the catch-up does not place the row again.
    assert all(got[i][4] and not bare[i][4] for i in SPOILED)
    assert side.catch_up_plan(store)[2] == []


def _set_vector(tier, vec: tuple[float, ...], key: str = "%") -> None:
    """Every fact's vector, or *key*'s alone, set to *vec*."""
    with tier._db_lock:
        sql = f"UPDATE {tier._sem_rel} SET embedding = ? WHERE key LIKE ?"
        tier.db.execute(sql, (struct.pack("4f", *vec), key))
        tier.db.commit()


@pytest.mark.asyncio
@pytest.mark.xdist_group("member_memory_api")
async def test_an_all_nan_store_builds_once_and_again_at_its_first_vector(env, monkeypatch) -> None:
    tier = _tier(env, NAME)
    _seed(tier, 30)
    _set_vector(tier, (math.nan, 1.0, 0.0, 0.0))
    started = _in_process_child(monkeypatch, newer=False)
    await _ready(env, NAME)
    # Each read and Refresh compares the store's width with the one the build read.
    await _statuses(env, 4, reconcile="1")
    assert len(started) == 1, f"builds of a store with no usable vector: {len(started)}"
    _set_vector(tier, (1.0, 0.0, 0.0, 0.0), "user.n0")
    await _statuses(env, 5, reconcile="1")
    assert len(started) == 2, f"builds once its first usable vector is placed: {len(started)}"
    meta = memory_graph_service.graph_for(_db(env, NAME)).sidecar.meta()
    assert meta is not None and meta["embed_dim"] == 4
