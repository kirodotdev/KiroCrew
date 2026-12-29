"""Rows with no usable vector in the memory graph's layout.

A stored vector with a NaN or an infinity has no direction: the build reads it as no vector, as
the store index does (``store_index._unit``), so it cannot leave the store's graph unbuilt.
Between builds, the token sums a row with no vector is placed by follow the file's rows as a
build counts them: ``LayoutSidecar.place`` and ``remove`` keep them so."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout import DIM, EVERYWHERE, _episode, _fact, _make_store, _topic
from test_memory_graph_layout_api import _db, _ready, _seed, _tier
from test_memory_graph_unusable_build import NAME, _in_process_child, _statuses

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_service
from kiro_crew.memory_graph_sidecar import LayoutSidecar, PlaceItem

env = _member_env

#: Spoiled rows, by index and value set: one NaN, +inf or -inf, or all NaN (and a fact).
SPOILED: dict[str, tuple[int | slice, float]] = {
    "a7": (3, math.nan),
    "a30": (3, math.inf),
    "b12": (3, -math.inf),
    "b40": (slice(None), math.nan),
    "notes.alpha.k3": (3, math.nan),
}
#: The most rows a token may carry and still place one in :func:`tagged`'s 120 rows.
CAP = int(gl.token_cap(120))
FROM_ROWS = "SELECT t.value, COUNT(*), SUM(x), SUM(y) FROM nodes, json_each(tokens) AS t GROUP BY 1"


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


@pytest.fixture
def tagged(tmp_path: Path):
    """60 experiences about topic A (``alpha*``) and 60 about B (``beta*``), all tagged
    ``project`` (far over ``TOKEN_MAX_SHARE``). ``shared`` is on a0..a5 and b0, b1;
    ``wide`` is on :data:`CAP` rows of A and ``wider`` on one more than that of B."""
    assert gl.token_cap(120) == gl.TOKEN_MIN_CAP
    rng = np.random.default_rng(3)
    store = tmp_path / "memory.db"
    with closing(_make_store(store)) as db, db:
        for i, v in enumerate(_topic(rng, 0, 60)):
            extra = ["shared"] * (i < 6) + ["wide"] * (i < CAP)
            _episode(db, f"a{i}", v, tags=[f"alpha{i % 12}", "project", *extra])
        for i, v in enumerate(_topic(rng, 1, 60)):
            extra = ["shared"] * (i < 2) + ["wider"] * (i <= CAP)
            _episode(db, f"b{i}", v, tags=[f"beta{i % 12}", "project", *extra])
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    return side, rng


def _sums(side: LayoutSidecar, check: bool = True) -> dict[str, tuple]:
    """The file's token sums; with *check*, each also its rows' count and sums."""
    with closing(sqlite3.connect(side.path)) as db:
        got = {t: (n, sx, sy) for t, n, sx, sy in db.execute("SELECT * FROM tokens")}
        rows = {t: (n, sx, sy) for t, n, sx, sy in db.execute(FROM_ROWS)}
    for t, (n, *xy) in got.items() if check else ():
        want = rows.get(t, (0, 0.0, 0.0))
        assert want[0] == n and np.allclose(want[1:], xy, rtol=0, atol=1e-6), (t, n, *xy, want)
    return got


def _topic_of(side: LayoutSidecar, prefix: str) -> set[int]:
    at = side.placed(side.ids_in_box(EVERYWHERE))
    return {c for rid, (_x, _y, c) in at.items() if rid[0] == prefix}


def _item(rid: str, vec: np.ndarray | None, tags: list[str]) -> PlaceItem:
    return PlaceItem(rid, "episode", None if vec is None else vec.tobytes(), json.dumps(tags))


@pytest.mark.parametrize("tag, rows", [("wide", CAP), ("wider", CAP + 1), ("project", 120)])
def test_a_tag_at_the_cap_or_over_it_is_counted_over_all_its_rows(tagged, tag, rows) -> None:
    side, rng = tagged
    # The build keeps a tag on CAP rows and leaves out one on more, as `project` on every row.
    assert (tag in _sums(side)) is (rows == CAP)
    # A new memory of topic B carries it, then one with no vector yet tagged like A's rows.
    side.place([_item("new-b", _topic(rng, 1, 1)[0], ["beta1", tag])])
    side.place([_item("no-vector", None, ["alpha3", tag])])
    # Counted over every row that carries it, never from 0, so too common to place by.
    assert _sums(side)[tag][0] == rows + 2
    assert side.placed(["no-vector"])["no-vector"][2] in _topic_of(side, "a")


def test_forgotten_rows_leave_their_tags_sums(tagged) -> None:
    side, _rng = tagged
    assert _sums(side)["shared"][0] == 8
    side.remove([f"a{i}" for i in range(6)])
    side.place([_item("no-vector", None, ["shared"])])
    # b0 and b1 are the only rows left with the tag (and now the new one).
    assert _sums(side)["shared"][0] == 3
    assert side.placed(["no-vector"])["no-vector"][2] in _topic_of(side, "b")
    # With no row left to carry it, the tag places nothing.
    side.remove(["b0", "b1", "no-vector"])
    assert "shared" not in _sums(side)


def test_each_forgotten_token_is_found_in_the_batch_sums_by_index(tagged, monkeypatch) -> None:
    # A scan of tg per tokens row took seconds, under the lock, to forget 16,000 rows (8,000 tags).
    side, _rng = tagged
    sql, connect = [], LayoutSidecar._connect
    monkeypatch.setattr(
        LayoutSidecar, "_connect", lambda s: (c := connect(s)).set_trace_callback(sql.append) or c
    )
    side.remove(["a0"])
    with closing(sqlite3.connect(side.path)) as db:
        db.executescript(";".join(s for s in sql if s.startswith("CREATE") and " tg" in s))
        update = next(s for s in sql if s.startswith("UPDATE tokens"))
        plan = [row[-1] for row in db.execute(f"EXPLAIN QUERY PLAN {update}")]
    searches = [p for p in plan if re.search(r"SEARCH (TABLE )?(temp\.)?tg USING .*(INDEX|KEY)", p)]
    assert len(searches) == 3, plan


def test_a_row_placed_again_takes_its_old_place_out_of_its_tags_sums(tagged) -> None:
    side, rng = tagged
    # a0..a5 are rewritten about topic B: each gets a new vector and moves there.
    tags = [[f"alpha{i % 12}", "project", "shared", "wide"] for i in range(6)]
    side.place([_item(f"a{i}", v, tags[i]) for i, v in enumerate(_topic(rng, 1, 6))])
    assert _sums(side)["shared"][0] == 8
    # Forgotten after the move, they leave nothing behind at either place.
    side.remove([f"a{i}" for i in range(6)])
    assert _sums(side)["shared"][0] == 2


def test_a_tag_its_one_row_drops_places_nothing_later_in_the_batch(tagged) -> None:
    side, rng = tagged
    side.place([_item("solo", _topic(rng, 0, 1)[0], ["only-mine"])])
    # Its one row is embedded again without it; a row with no vector carrying it comes next.
    again = _item("solo", _topic(rng, 1, 1)[0], ["beta1"])
    side.place([again, _item("tagless-yet", None, ["only-mine"])])
    assert _sums(side)["only-mine"][0] == 1


def test_a_row_placed_again_still_counts_for_its_tags(tagged) -> None:
    side, _rng = tagged
    # b0, one of the CAP + 1 rows with `wider`, is embedded again by a model of another width:
    # placed by its tags until the next build, it still counts for `wider`, as a build counts it.
    side.place([_item("b0", np.ones(2 * DIM, np.float32) / np.sqrt(2 * DIM), ["wider"])])
    assert _nodes(side)["b0"][3] == gl.PLACED_BAND
    assert _sums(side)["wider"][0] == CAP + 1


def test_a_file_from_before_the_sums_followed_the_rows_is_built_again(tagged, tmp_path) -> None:
    # Version 16's sums: `shared` counts a0 and a1 only, never b0 (forgotten below).
    side, _rng = tagged
    a = np.array([xyc[:2] for xyc in side.placed(["a0", "a1"]).values()]).sum(axis=0)
    with closing(sqlite3.connect(side.path)) as db, db:
        db.execute("UPDATE tokens SET n = 2, sx = ?, sy = ? WHERE token = 'shared'", tuple(a))
        db.execute("UPDATE meta SET value = '16' WHERE key = 'version'")
    with closing(sqlite3.connect(tmp_path / "memory.db")) as db, db:
        db.execute("UPDATE episodic_memories SET is_deleted = 1 WHERE id = 'b0'")
    side.remove(["b0"])
    assert _sums(side, check=False)["shared"][0] == 2, "such a file is left alone until a build"
    assert side.needs_rebuild(), "the next open builds such a file again instead of reading it"
    gl.build_sidecar(tmp_path / "memory.db", side.path)
    side.place([_item("no-vector", None, ["shared"])])
    assert _sums(side)["shared"][0] == 8
    assert side.placed(["no-vector"])["no-vector"][2] in _topic_of(side, "a")


def test_a_fact_waiting_for_its_new_vector_keeps_its_place_then_moves_once(tmp_path: Path) -> None:
    # A changed fact has no vector until it is embedded again (``semantic_insert``): it keeps
    # its place, then its new vector moves it, out of its namespaces' sums.
    store, side, _report = _store(tmp_path / "store", spoiled=False)
    db = sqlite3.connect(store, isolation_level=None)
    set_vector = "UPDATE semantic_memory SET embedding = ? WHERE key = 'notes.alpha.k1'"
    db.execute(set_vector, (None,))
    assert side.catch_up_plan(store)[2] == []
    db.execute(set_vector, (_topic(np.random.default_rng(5), 1, 1)[0].tobytes(),))
    db.close()
    todo = side.catch_up_plan(store)[2]
    assert todo == [("notes.alpha.k1", "fact")]
    side.place(side.items_for(store, todo))
    assert _sums(side)["alpha"][0] == 8
