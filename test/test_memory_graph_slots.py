"""Free slots on files the slot rule did not write, dots already in a wrong place,
full topics and the no-topic disc.

The rule itself (a row placed later or again takes its topic's free slot) is
tested with the layout in ``test_memory_graph_layout.py``; these are the cases it
leaves to the background pass and to ``_Slots.grow``.
"""

from __future__ import annotations

import json
import math
import sqlite3
import types
from pathlib import Path

import numpy as np
import pytest
from test_memory_graph_layout import (
    EVERYWHERE,
    _blob,
    _empty_slots,
    _episode,
    _fact,
    _make_store,
    _topic,
    two_topics,
)

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_service
from kiro_crew import memory_graph_sidecar as sidecar_module
from kiro_crew._sqlite_compat import sqlite3 as product_sqlite
from kiro_crew.memory_graph_sidecar import SLOTS_CHECKED, LayoutSidecar, PlaceItem, derived_slots

__all__ = ["two_topics"]


def _meta(side: LayoutSidecar, **set_) -> None:
    db = sqlite3.connect(side.path)
    for key, value in set_.items():
        if value is None:
            db.execute("DELETE FROM meta WHERE key = ?", (key,))
        else:
            db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
    db.commit()
    db.close()


def _move(side: LayoutSidecar, rid: str, x: float, y: float) -> None:
    db = sqlite3.connect(side.path)
    db.execute("UPDATE nodes SET x = ?, y = ? WHERE id = ?", (x, y, rid))
    db.commit()
    db.close()


def _places(side: LayoutSidecar) -> dict[str, tuple[float, float, int]]:
    return side.placed(side.ids_in_box(EVERYWHERE))


def _slots_of(side: LayoutSidecar, cid: int) -> np.ndarray:
    c = next(c for c in side.clusters() if c["id"] == cid)
    n = side.meta()["slots"][str(cid)]
    return gl.sunflower_disc(n, c["r"]) + np.array([c["x"], c["y"]])


def _shared(side: LayoutSidecar, cid: int) -> int:
    """Dots of *cid* that sit on a slot another dot of it holds."""
    xy = _slots_of(side, cid)
    pts = np.array([(x, y) for x, y, k in _places(side).values() if k == cid])
    j = ((pts[:, None, :] - xy[None, :, :]) ** 2).sum(-1).argmin(1)
    return len(j) - len(set(j.tolist()))


@pytest.fixture
def with_band(tmp_path: Path):
    """Two topics of vector rows and 20 facts nothing places: the no-topic disc."""
    rng = np.random.default_rng(5)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for axis in range(2):
        for i, v in enumerate(_topic(rng, axis, 30)):
            _episode(db, f"t{axis}_{i}", v)
    for i in range(20):
        _fact(db, f"pending{i}.k", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    return side, rng, store


def test_slot_counts_worked_out_from_a_file_equal_the_ones_its_build_kept(with_band) -> None:
    side, *_ = with_band
    kept = side.meta()["slots"]
    db = sqlite3.connect(side.path)
    model = side._load_model(db)
    db.close()
    assert -1 in {c.id for c in model.clusters}
    assert derived_slots(model) == {k: v for k, v in kept.items() if v}

    # A file from before the counts were kept gets the same counts, once.
    _meta(side, slots=None)
    assert side.ensure_slots() is True
    assert side.meta()["slots"] == derived_slots(model)
    assert side.ensure_slots() is False


def test_a_file_without_slot_counts_places_on_free_slots_once_they_are_worked_out(
    two_topics,
) -> None:
    side, rng, store = two_topics
    cid = side.placed(["a0"])["a0"][2]
    _meta(side, slots=None)
    side.ensure_slots()
    side.place([PlaceItem("a0", "episode", _topic(rng, 1, 1)[0].tobytes())])
    assert _empty_slots(side, cid) == 1
    side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])
    assert _empty_slots(side, cid) == 0


def test_misplaced_dots_take_free_slots_of_their_topic_and_no_other_dot_moves(
    two_topics,
) -> None:
    side, _rng, _store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    members = sorted(i for i, (_, _, k) in before.items() if k == cid)
    a, b, c = members[0], members[1], members[2]
    # b sits on a's slot (the same place); c sits between slots, off any of them.
    _move(side, b, before[a][0], before[a][1])
    xy = _slots_of(side, cid)
    between = xy[0] + (xy[1] - xy[0]) * 0.5
    _move(side, c, float(between[0]), float(between[1]))
    side.remove([members[3]])  # a hole: an empty slot, not a misplaced dot
    wrong = _places(side)

    moves, grown = side.misplaced_plan()
    assert sorted(m[0] for m in moves) == sorted([b, c]) and not grown
    side.apply_moves(moves, grown, side.meta()["built_at"])

    after = _places(side)
    for rid, place in wrong.items():
        if rid not in (b, c):
            assert after[rid] == place
    assert after[a] == before[a]
    # Three slots were free (b's, c's and the forgotten row's), two dots came:
    # one stays empty, since no right dot is moved to fill it.
    assert _shared(side, cid) == 0 and _empty_slots(side, cid) == 1
    # The check ran for this build, and finds nothing again.
    assert not side.correction_due()
    assert side.misplaced_plan() == ([], {})


def test_a_dot_off_every_slot_moves_even_when_its_nearest_slot_is_free(two_topics) -> None:
    side, *_ = two_topics
    before = _places(side)
    cid = before["a0"][2]
    xy = _slots_of(side, cid)
    centre = xy.mean(0)
    # The outermost slot is emptied, and a dot of the topic sits well past it.
    edge = xy[-1]
    on_edge = next(i for i, (x, y, k) in before.items() if k == cid and np.allclose((x, y), edge))
    side.remove([on_edge])
    out = edge + (edge - centre) / np.linalg.norm(edge - centre) * 1.5 * gl.SLOT_SPACING
    other = next(i for i, (_, _, k) in sorted(before.items()) if k == cid and i != on_edge)
    _move(side, other, float(out[0]), float(out[1]))
    moves, _grown = side.misplaced_plan()
    assert [m[0] for m in moves] == [other]


def test_of_two_dots_on_one_slot_the_one_with_the_smaller_id_stays(two_topics) -> None:
    side, *_ = two_topics
    before = _places(side)
    cid = before["a0"][2]
    members = sorted(i for i, (_, _, k) in before.items() if k == cid)
    low, high = members[0], members[-1]
    _move(side, high, before[low][0], before[low][1])
    moves, _grown = side.misplaced_plan()
    assert [m[0] for m in moves] == [high]


def _half_spacing(side: LayoutSidecar, cid: int) -> float:
    c = next(c for c in side.clusters() if c["id"] == cid)
    return 0.5 * math.sqrt(math.pi) * c["r"] / math.sqrt(side.meta()["slots"][str(cid)])


def _nearest_other(places: dict, rid: str) -> float:
    x, y, _k = places[rid]
    return min(math.hypot(x - u, y - v) for i, (u, v, _c) in places.items() if i != rid)


def test_a_row_for_a_full_topic_stays_inside_its_disc_on_no_dot(two_topics) -> None:
    side, _rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    n = side.meta()["slots"][str(cid)]
    c = next(c for c in side.clusters() if c["id"] == cid)
    assert _empty_slots(side, cid) == 0

    placed = side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])

    # Between its slots, inside its own disc: the disc does not grow into a
    # neighbour, and the dot is at least half a spacing from every dot.
    x, y = placed["new-a"]
    assert math.hypot(x - c["x"], y - c["y"]) <= c["r"]
    after = _places(side)
    assert _nearest_other(after, "new-a") >= _half_spacing(side, cid)
    assert side.meta()["slots"][str(cid)] == n
    assert next(k for k in side.clusters() if k["id"] == cid)["r"] == c["r"]
    # No other dot moved and no slot is empty.
    assert all(after[i] == p for i, p in before.items())
    assert _empty_slots(side, cid) == 0


def test_a_free_slot_with_a_dot_within_reach_is_not_taken(two_topics) -> None:
    """A dot is counted on its nearest slot when within half a spacing of it, so
    it can also be within reach of a neighbouring slot that counts as free."""
    side, _rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    xy = _slots_of(side, cid)
    tol = _half_spacing(side, cid)
    d = np.hypot(*(xy[:, None, :] - xy[None, :, :]).transpose(2, 0, 1))
    np.fill_diagonal(d, np.inf)
    k, j = np.unravel_index(int(d.argmin()), d.shape)
    assert d[k, j] < 1.9 * tol, "two slots close enough for one dot to reach both"
    on = {
        int(((xy - (x, y)) ** 2).sum(1).argmin()): i for i, (x, y, c) in before.items() if c == cid
    }
    # Slot j is freed; the dot of slot k sits off-centre toward it, nearer k.
    side.remove([on[int(j)]])
    at = xy[k] + 0.49 * (xy[j] - xy[k])
    _move(side, on[int(k)], float(at[0]), float(at[1]))

    side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])

    assert _nearest_other(_places(side), "new-a") >= tol


def _sums_from_nodes(side: LayoutSidecar) -> dict[str, tuple[float, float]]:
    db = sqlite3.connect(side.path)
    try:
        rows = db.execute(
            "SELECT t.value, SUM(n.x), SUM(n.y) FROM nodes AS n, json_each(n.tokens) AS t "
            "WHERE t.value IN (SELECT token FROM tokens) GROUP BY t.value"
        ).fetchall()
    finally:
        db.close()
    return {t: (sx, sy) for t, sx, sy in rows}


def _token_sums(side: LayoutSidecar) -> dict[str, tuple[float, float]]:
    db = sqlite3.connect(side.path)
    try:
        return {t: (sx, sy) for t, sx, sy in db.execute("SELECT token, sx, sy FROM tokens")}
    finally:
        db.close()


def test_the_correction_moves_the_token_sums_with_the_dots(two_topics) -> None:
    side, _rng, _store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    members = sorted(i for i, (_, _, k) in before.items() if k == cid)
    _move(side, members[1], before[members[0]][0], before[members[0]][1])
    # The file as a build leaves it: each token's sums from where its rows are.
    db = sqlite3.connect(side.path)
    for t, (sx, sy) in _sums_from_nodes(side).items():
        db.execute("UPDATE tokens SET sx = ?, sy = ? WHERE token = ?", (sx, sy, t))
    db.commit()
    db.close()
    _meta(side, **{SLOTS_CHECKED: None})
    moves, grown = side.misplaced_plan()
    assert moves
    side.apply_moves(moves, grown, side.meta()["built_at"])

    want, got = _sums_from_nodes(side), _token_sums(side)
    assert want and all(got[t] == pytest.approx(want[t], abs=1e-6) for t in want)


def test_an_upkeep_write_holds_the_file_from_its_check_to_its_commit(two_topics, monkeypatch):
    side, _rng, _store = two_topics
    built = side.meta()["built_at"]
    refused: list[str] = []
    real = sidecar_module.same_build

    def checked(db, built_at):
        real(db, built_at)
        # Another build trying to take the file between the check and the writes.
        # The product's own SQLite: two copies of the library in one process do
        # not see each other's locks.
        other = product_sqlite.connect(side.path, timeout=0)
        try:
            other.execute("UPDATE meta SET value = '\"another build\"' WHERE key = 'built_at'")
            other.commit()
        except product_sqlite.OperationalError as e:
            refused.append(str(e))
        finally:
            other.close()

    monkeypatch.setattr(sidecar_module, "same_build", checked)
    gone = sorted(_places(side))[:1]
    side.remove(gone, built_at=built)
    assert refused and "locked" in refused[0]
    assert side.meta()["built_at"] == built and not side.placed(gone)
    monkeypatch.setattr(sidecar_module, "same_build", real)
    # The two meta writes of a pass check the planned build too.
    _meta(side, slots=None)
    with pytest.raises(sidecar_module.LayoutReplaced):
        side.ensure_slots(built_at="the planned build")
    with pytest.raises(sidecar_module.LayoutReplaced):
        side.note_content("7", built_at="the planned build")
    assert "slots" not in side.meta()


def test_the_no_topic_disc_has_slots_like_a_topic(with_band) -> None:
    side, *_ = with_band
    before = _places(side)
    n = side.meta()["slots"]["-1"]
    side.remove(["pending3.k"])
    assert _empty_slots(side, -1) == 1
    placed = side.place([PlaceItem("pending99.k", "fact", None)])
    assert side.placed(["pending99.k"])["pending99.k"][2] == -1
    assert np.allclose(placed["pending99.k"], before["pending3.k"][:2], atol=1e-5)
    assert _empty_slots(side, -1) == 0 and side.meta()["slots"]["-1"] == n


def test_the_background_pass_corrects_once_and_reports_its_counts(two_topics) -> None:
    side, _rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    members = sorted(i for i, (_, _, k) in before.items() if k == cid)
    _move(side, members[1], before[members[0]][0], before[members[0]][1])
    _meta(side, **{SLOTS_CHECKED: None})
    graph = memory_graph_service.StoreGraph(store)
    counts: list[tuple[int, int | None]] = []
    graph._counted = lambda done, total: counts.append((done, total))  # type: ignore[method-assign]
    tier = types.SimpleNamespace(
        algorithm_version="v2",
        _decay_default=0.01,
        _decay_by_tag={},
        _decay_rate_for=lambda t: 0.01,
    )
    graph.refresh(tier)
    assert (1, 1) in counts
    assert _shared(side, cid) == 0
    assert not side.correction_due()
    moved = _places(side)
    graph.refresh(tier, force=True)
    assert _places(side) == moved
