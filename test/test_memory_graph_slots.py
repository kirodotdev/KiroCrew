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
from kiro_crew.memory_graph_sidecar import (
    SLOTS_CHECKED,
    SLOTS_ON_SLOT,
    LayoutSidecar,
    PlaceItem,
    derived_slots,
)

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


def test_a_file_checked_by_the_older_rule_is_checked_once_more(two_topics) -> None:
    """A file whose build only ``slots_checked`` names (an older package checked
    it, keeping each dot within half a spacing of a slot) is checked once more:
    a dot between slots and a dot on another's dot go onto slots."""
    side, *_ = two_topics
    built = side.meta()["built_at"]
    side.apply_moves([], {}, built)
    assert not side.correction_due()
    before = _places(side)
    cid = before["a0"][2]
    members = sorted(i for i, (_, _, k) in before.items() if k == cid)
    xy = _slots_of(side, cid)
    near = int(((xy - before[members[2]][:2]) ** 2).sum(1).argmin())
    # Within reach of its slot (the older rule kept it), but off it.
    off = xy[near] + (0.3 * _half_spacing(side, cid), 0.0)
    _move(side, members[2], float(off[0]), float(off[1]))
    _move(side, members[1], before[members[0]][0], before[members[0]][1])
    # The file as the older package leaves it: its key names the build, the new one is absent.
    _meta(side, **{SLOTS_ON_SLOT: None})
    assert side.meta()[SLOTS_CHECKED] == built
    assert side.correction_due()

    moves, grown = side.misplaced_plan()
    assert sorted(m[0] for m in moves) == sorted([members[1], members[2]])
    side.apply_moves(moves, grown, built)

    assert _off_slot(side, cid) < 1e-5 and _shared(side, cid) == 0
    after = _places(side)
    assert all(after[i] == p for i, p in before.items() if i not in (members[1], members[2]))
    # Both marks name the build: neither package checks it again.
    assert side.meta()[SLOTS_CHECKED] == built and side.meta()[SLOTS_ON_SLOT] == built
    assert not side.correction_due()
    assert side.misplaced_plan() == ([], {})


def _half_spacing(side: LayoutSidecar, cid: int) -> float:
    c = next(c for c in side.clusters() if c["id"] == cid)
    return 0.5 * math.sqrt(math.pi) * c["r"] / math.sqrt(side.meta()["slots"][str(cid)])


def _nearest_other(places: dict, rid: str) -> float:
    x, y, _k = places[rid]
    return min(math.hypot(x - u, y - v) for i, (u, v, _c) in places.items() if i != rid)


def _off_slot(side: LayoutSidecar, cid: int) -> float:
    """How far the dot of *cid* furthest from a slot of its sunflower sits."""
    xy = _slots_of(side, cid)
    pts = np.array([(x, y) for x, y, k in _places(side).values() if k == cid])
    return float(np.sqrt(((pts[:, None, :] - xy[None, :, :]) ** 2).sum(-1).min(1)).max())


def test_rows_for_a_full_topic_take_its_next_real_slots(two_topics) -> None:
    side, _rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    n = side.meta()["slots"][str(cid)]
    c = next(c for c in side.clusters() if c["id"] == cid)
    assert _empty_slots(side, cid) == 0

    placed = side.place([PlaceItem(f"new-a{i}", "episode", _blob(store, "a0")) for i in range(3)])

    # Each takes the next slot of the topic's own sunflower, one past its last;
    # the radius grows so that every slot it had stays where it was.
    r = c["r"] * math.sqrt((n + 3) / n)
    want = gl.sunflower_disc(n + 3, r)[n:] + np.array([c["x"], c["y"]])
    got = np.array([placed[f"new-a{i}"] for i in range(3)])
    assert sorted(map(tuple, np.round(got, 4))) == sorted(map(tuple, np.round(want, 4)))
    assert side.meta()["slots"][str(cid)] == n + 3
    assert next(k for k in side.clusters() if k["id"] == cid)["r"] == pytest.approx(r)
    # No other dot moved, no slot is empty, and every dot sits on a slot.
    after = _places(side)
    assert all(after[i] == p for i, p in before.items())
    assert _empty_slots(side, cid) == 0
    assert _off_slot(side, cid) < 1e-5


def test_a_dot_of_another_disc_does_not_take_a_slot(two_topics) -> None:
    """A grown disc overlaps its neighbour in the build's frame: a rim slot that
    a neighbour's dot covers there is still free for the disc's own row."""
    side, _rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    xy = _slots_of(side, cid)
    on = {
        int(((xy - (x, y)) ** 2).sum(1).argmin()): i for i, (x, y, k) in before.items() if k == cid
    }
    edge = len(xy) - 1
    side.remove([on[edge]])
    other = next(i for i, (_x, _y, k) in sorted(before.items()) if k != cid)
    _move(side, other, float(xy[edge, 0]), float(xy[edge, 1]))

    placed = side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])

    assert np.allclose(placed["new-a"], xy[edge], atol=1e-5)
    assert side.meta()["slots"][str(cid)] == len(xy)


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
    _meta(side, **{SLOTS_ON_SLOT: None})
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
    _meta(side, **{SLOTS_ON_SLOT: None})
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


def test_a_misplaced_dot_does_not_block_the_slot_an_earlier_one_needs(two_topics) -> None:
    """Every misplaced dot of a disc leaves its place before any of them takes a
    slot: a later one, near a free slot, would otherwise make an earlier one
    pass it by, and the disc would grow and keep a hole."""
    side, *_ = two_topics
    built = side.meta()["built_at"]
    side.apply_moves([], {}, built)
    before = _places(side)
    cid = before["a0"][2]
    xy = _slots_of(side, cid)
    n = len(xy)
    slot_of = {
        i: int(((xy - (x, y)) ** 2).sum(1).argmin()) for i, (x, y, k) in before.items() if k == cid
    }
    tol = _half_spacing(side, cid)
    # The later dot (largest id) sits a little off its own slot j; the earlier dot
    # (smallest id) leaves its slot and sits nearer j than any other slot.
    late, early = max(slot_of), min(slot_of)
    j = slot_of[late]
    _move(side, late, float(xy[j, 0] + 0.3 * tol), float(xy[j, 1]))
    _move(side, early, float(xy[j, 0] - 0.6 * tol), float(xy[j, 1]))
    _meta(side, **{SLOTS_ON_SLOT: None})

    moves, grown = side.misplaced_plan()
    assert sorted(m[0] for m in moves) == sorted([early, late])
    assert not grown
    side.apply_moves(moves, grown, built)
    assert side.meta()["slots"][str(cid)] == n
    assert _empty_slots(side, cid) == 0 and _off_slot(side, cid) < 1e-5


def test_a_row_placed_again_frees_its_slot_for_an_earlier_row_of_its_batch(two_topics) -> None:
    """A batch's rows that are placed again all leave their places first: a new
    row placed before them takes the slot one of them leaves, so the disc does
    not grow and keep a hole."""
    side, rng, store = two_topics
    before = _places(side)
    cid = before["a0"][2]
    n = side.meta()["slots"][str(cid)]
    assert _empty_slots(side, cid) == 0
    leaver = max(i for i, (_x, _y, k) in before.items() if k == cid)

    side.place(
        [
            PlaceItem("new-a", "episode", _blob(store, "a0")),
            PlaceItem(leaver, "episode", _topic(rng, 1, 1)[0].tobytes()),
        ]
    )

    assert side.placed([leaver])[leaver][2] != cid
    assert side.placed(["new-a"])["new-a"][2] == cid
    assert side.meta()["slots"][str(cid)] == n
    assert _empty_slots(side, cid) == 0


def _older_writer_places_between_slots(side: LayoutSidecar, rid: str, cid: int) -> None:
    """What package h's ``place`` does on a full disc: insert the row between two
    of its slots and add one to the positions counter, leaving every slot mark
    as it found it (h knows only ``slots_checked``, and its place writes none)."""
    xy = _slots_of(side, cid)
    mid = xy[0] + (xy[1] - xy[0]) * 0.5
    db = sqlite3.connect(side.path)
    db.execute(
        "INSERT INTO nodes (id, kind, x, y, cluster, placed_by, placed_incr, tokens, fp) "
        "VALUES (?, 'episode', ?, ?, ?, 'vector', 1, '[]', '')",
        (rid, float(mid[0]), float(mid[1]), cid),
    )
    db.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'positions'")
    db.commit()
    db.close()


def test_a_file_the_older_writer_placed_into_after_a_check_is_checked_again(two_topics) -> None:
    """h writes, this package checks it, h places between slots again (a
    rollback), this package reads it again: the check is due once more and
    puts that row on a slot. This package's own writes never make it due."""
    side, rng, store = two_topics
    built = side.meta()["built_at"]
    cid = side.placed(["a0"])["a0"][2]
    # The file as the older package leaves it: its own mark only.
    _meta(side, **{SLOTS_ON_SLOT: None, SLOTS_CHECKED: built})
    assert side.correction_due()
    moves, grown = side.misplaced_plan()
    side.apply_moves(moves, grown, built)
    assert not side.correction_due()

    # Rolled back: the older writer places a row between two slots.
    _older_writer_places_between_slots(side, "between", cid)
    assert side.meta()[SLOTS_CHECKED] == built and side.meta()[SLOTS_ON_SLOT] == built
    assert side.correction_due()
    moves, grown = side.misplaced_plan()
    assert [m[0] for m in moves] == ["between"]
    side.apply_moves(moves, grown, built)
    assert not side.correction_due()
    assert _off_slot(side, cid) < 1e-5

    # This package's own writes: placing (a free slot, a grown one, a re-placed
    # row), a forget, and a repair batch with no mark.
    side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])
    side.place([PlaceItem("a1", "episode", _topic(rng, 1, 1)[0].tobytes())])
    side.remove(["a2"])
    side.apply_moves([], {}, None)
    side.apply_moves([("a3", *side.placed(["a3"])["a3"][:2])], {}, None)
    assert not side.correction_due()


def test_a_box_select_by_disc_holds_only_the_dots_of_its_discs(two_topics) -> None:
    side, *_ = two_topics
    every = _places(side)
    a, b = every["a0"][2], every["b0"][2]
    huge = (-1e9, -1e9, 1e9, 1e9)
    assert sorted(side.ids_in_discs([(a, *huge)])) == sorted(
        i for i, p in every.items() if p[2] == a
    )
    both = side.ids_in_discs([(a, *huge), (b, *huge)])
    assert sorted(both) == sorted(i for i, p in every.items() if p[2] in (a, b))
    # A box that holds b0's place, named for disc a, holds none of b's dots.
    x, y, _k = every["b0"]
    at_b0 = (x - 1e-6, y - 1e-6, x + 1e-6, y + 1e-6)
    assert side.ids_in_discs([(b, *at_b0)]) == ["b0"]
    assert side.ids_in_discs([(a, *at_b0)]) == []
    # Corners in either order; the layout revision guards the hand-off's read.
    assert side.ids_in_discs([(b, at_b0[2], at_b0[3], at_b0[0], at_b0[1])]) == ["b0"]
    assert side.ids_at_revision(side.revision(), [(b, *at_b0)]) == ["b0"]
    assert side.ids_at_revision("another", [(b, *at_b0)]) is None
    # More boxes than the file has discs, or one disc twice, is refused.
    discs = [c["id"] for c in side.clusters()]
    with pytest.raises(sidecar_module.TooManyDiscs):
        side.ids_in_discs([(c, *huge) for c in [*discs, max(discs) + 1]])
    with pytest.raises(sidecar_module.TooManyDiscs):
        side.ids_at_revision(side.revision(), [(a, *huge), (a, *at_b0)])


def test_a_file_built_without_the_disc_index_gets_it_once(two_topics) -> None:
    side, *_ = two_topics
    db = sqlite3.connect(side.path)
    query = "SELECT name FROM sqlite_schema WHERE type = 'index' AND name = 'idx_nodes_cluster_x'"
    assert db.execute(query).fetchall(), "a build makes it"
    db.execute("DROP INDEX idx_nodes_cluster_x")
    db.commit()
    side.ensure_disc_index()
    assert db.execute(query).fetchall()
    sql, args = LayoutSidecar._discs_sql([(0, 0.0, 0.0, 1.0, 1.0)], None)
    plan = " ".join(str(r) for r in db.execute(f"EXPLAIN QUERY PLAN {sql}", args))
    assert "idx_nodes_cluster_x" in plan
    db.close()
    with pytest.raises(sidecar_module.LayoutReplaced):
        db = sqlite3.connect(side.path)
        db.execute("DROP INDEX idx_nodes_cluster_x")
        db.commit()
        db.close()
        side.ensure_disc_index(built_at="the planned build")
