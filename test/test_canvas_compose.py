"""Membership, frame fitting, after-write composition and tidy on small hand-built boards."""

from __future__ import annotations

from typing import Any

from kiro_crew.surfaces import canvas_compose as C


def node(i: str, x: float, y: float, w: float = 80, h: float = 40, **extra: Any) -> dict[str, Any]:
    return {
        "id": i,
        "type": "text",
        "shape": "rect",
        "text": i,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        **extra,
    }


def frame(i: str, x: float, y: float, w: float, h: float, **extra: Any) -> dict[str, Any]:
    return {
        "id": i,
        "type": "group",
        "shape": "section",
        # A one-letter title, so the frame's width comes from what it holds.
        "label": "F",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        **extra,
    }


def board(*nodes: dict[str, Any], edges: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"mode": "diagram", "nodes": list(nodes), "edges": edges or []}


def at(doc: dict[str, Any], i: str) -> tuple[float, float, float, float]:
    n = next(n for n in doc["nodes"] if n["id"] == i)
    return n["x"], n["y"], n["width"], n["height"]


# -------------------------------------------------------------------- membership


def test_membership_is_the_smallest_frame_holding_the_centre() -> None:
    doc = board(
        frame("outer", 0, 0, 600, 400),
        frame("inner", 40, 80, 300, 200),
        node("a", 60, 120),
        node("b", 400, 100),
        node("c", 900, 900),
    )
    assert C.parent_of(doc) == {
        "outer": None,
        "inner": "outer",
        "a": "inner",
        "b": "outer",
        "c": None,
    }
    members = C.frame_members(doc)
    assert members["outer"] == ["inner", "b"]
    assert members["inner"] == ["a"]


def test_a_frame_with_nothing_in_it_has_no_members() -> None:
    assert C.frame_members(board(frame("f", 0, 0, 100, 100))) == {"f": []}


# ------------------------------------------------------------------------- hug


def test_hug_pads_round_the_members_and_keeps_the_heading_band_above() -> None:
    doc = board(frame("f", 0, 0, 1000, 1000), node("a", 104, 200), node("b", 304, 200))
    notes = C.hug(doc, ["f"])
    # left 104-24, top 200-72 (a Work frame's heading band), right 384+24, bottom 240+24
    assert C.PAD == 24
    assert at(doc, "f") == (80, 128, 328, 136)
    assert notes


def test_hug_heading_band_grows_with_a_subtitle_and_vanishes_without_a_title() -> None:
    sub = board(frame("f", 0, 0, 1000, 1000, _heading={"subtitle": "s"}), node("a", 104, 200))
    C.hug(sub, ["f"])
    assert at(sub, "f")[1] == 200 - 96
    bare = board(frame("f", 0, 0, 1000, 1000, label=""), node("a", 104, 200))
    C.hug(bare, ["f"])
    assert at(bare, "f")[1] == 200 - C.PAD


def test_hug_is_never_narrower_than_its_title() -> None:
    doc = board(frame("f", 0, 0, 1000, 1000, label="x" * 60), node("a", 104, 200, w=40))
    C.hug(doc, ["f"])
    assert at(doc, "f")[2] >= 60 * 14 * 0.62


def test_hug_goes_innermost_first() -> None:
    doc = board(
        frame("outer", 0, 0, 600, 600),
        frame("inner", 0, 0, 300, 300),
        node("a", 104, 104, w=40, h=40),
    )
    C.hug(doc, ["outer", "inner"])
    # The inner frame takes the smaller band of a frame inside another: 56.
    assert at(doc, "inner") == (80, 48, 88, 120)
    # And the outer one the full 72 above the inner one.
    assert at(doc, "outer") == (56, -24, 136, 216)


def test_hug_leaves_room_for_a_loop_on_the_named_side() -> None:
    nodes = [frame("f", 0, 0, 600, 600), node("a", 104, 104), node("b", 104, 304)]
    loop = {"id": "e", "fromNode": "b", "toNode": "a", "fromSide": "right"}
    doc = board(*nodes, edges=[loop])
    C.hug(doc, ["f"])
    assert at(doc, "f")[0] == 80
    plain = board(*[dict(n) for n in nodes], edges=[])
    C.hug(plain, ["f"])
    assert at(plain, "f")[2] == 128
    both = board(*[dict(n) for n in nodes], edges=[{"id": "e", "fromNode": "b", "toNode": "a"}])
    C.hug(both, ["f"])
    assert at(both, "f")[2] == 128 + 96
    assert at(both, "f")[0] == 80 - 48


def test_hug_skips_a_locked_frame() -> None:
    doc = board(frame("f", 0, 0, 600, 600, locked=True), node("a", 104, 104))
    assert C.hug(doc, ["f"]) == []
    assert at(doc, "f") == (0, 0, 600, 600)


# --------------------------------------------------------------------- compose


def test_compose_levels_a_row_on_its_median_centre() -> None:
    doc = board(
        frame("f", 0, 0, 800, 300),
        node("a", 80, 120),
        node("b", 240, 126),
        node("c", 400, 120),
    )
    C.compose(doc, {"b"}, set())
    assert at(doc, "b")[1] == 120
    assert at(doc, "a")[1] == 120 and at(doc, "c")[1] == 120


def test_compose_leaves_a_row_that_is_clearly_on_another_line() -> None:
    doc = board(frame("f", 0, 0, 800, 400), node("a", 80, 120), node("b", 240, 240))
    C.compose(doc, {"a", "b"}, set())
    assert at(doc, "a")[1] == 120 and at(doc, "b")[1] == 240


def test_compose_pushes_a_close_neighbour_and_what_follows() -> None:
    doc = board(
        frame("f", 0, 0, 900, 300),
        node("a", 80, 120),
        node("b", 168, 120),
        node("c", 270, 120),
    )
    C.compose(doc, {"b"}, {"b"})
    # a ends at 160 and b was 8 away: b goes to the row's usual gap of 32, c is carried along.
    assert at(doc, "b")[0] == 192
    assert at(doc, "c")[0] == 304


def test_compose_gives_a_row_of_three_even_gaps() -> None:
    doc = board(
        frame("f", 0, 0, 900, 300),
        node("a", 80, 120),
        node("b", 208, 120),
        node("c", 344, 120),
    )
    C.compose(doc, {"a"}, set())
    assert at(doc, "b")[0] == 216 and at(doc, "c")[0] == 352


def test_compose_keeps_a_deliberate_break_between_groups() -> None:
    doc = board(
        frame("f", 0, 0, 1200, 300),
        node("a", 80, 120),
        node("b", 208, 120),
        node("c", 720, 120),
    )
    C.compose(doc, {"a"}, set())
    assert at(doc, "b")[0] == 208 and at(doc, "c")[0] == 720


def test_compose_snaps_only_what_was_touched() -> None:
    doc = board(node("a", 13, 21), node("b", 133, 19))
    notes = C.compose(doc, {"a"}, set())
    assert at(doc, "a")[:2] == (16, 24)
    assert at(doc, "b")[:2] == (133, 19)
    assert len(notes) == 1


def test_compose_does_not_move_locked_shapes_or_those_in_locked_frames() -> None:
    doc = board(
        frame("f", 0, 0, 800, 300, locked=True),
        node("a", 83, 126),
        node("b", 240, 120),
        node("free", 1000, 13, locked=True),
    )
    C.compose(doc, {"a", "b", "free"}, set())
    assert at(doc, "a")[:2] == (83, 126)
    assert at(doc, "b")[:2] == (240, 120)
    assert at(doc, "free")[:2] == (1000, 13)
    assert at(doc, "f") == (0, 0, 800, 300)


def test_compose_fits_the_frame_around_a_created_shape() -> None:
    doc = board(frame("f", 0, 0, 400, 300), node("a", 80, 120), node("new", 320, 200, w=64))
    C.compose(doc, {"new"}, {"new"})
    fx, fy, fw, fh = at(doc, "f")
    assert fx <= 80 - C.PAD and fx + fw >= 384 + C.PAD
    assert fy + fh == 240 + C.PAD


def test_a_title_inside_a_frame_does_not_join_it() -> None:
    doc = board(
        frame("f", 0, 0, 400, 300), node("a", 80, 120), node("t", 80, 40, shape="text", fontSize=34)
    )
    C.compose(doc, {"t"}, {"t"})
    assert at(doc, "f") == (0, 0, 400, 300)
    # Touching a title alone does not refit the frames around it either.
    C.hug(doc, ["f"])
    assert at(doc, "f")[1] == 120 - 72


def test_compose_keeps_the_gap_below_a_frame_that_grew() -> None:
    doc = board(
        frame("f", 40, 40, 400, 200),
        node("a", 80, 120),
        node("b", 80, 200, h=64),
        node("below", 40, 280, w=300),
        node("aside", 600, 280),
    )
    C.compose(doc, {"b"}, set())
    assert at(doc, "f") == (56, 48, 128, 240)
    # The frame's bottom moved from 240 to 288: the block under it keeps its gap of 40.
    assert at(doc, "below")[:2] == (40, 328)
    assert at(doc, "aside")[:2] == (600, 280)


def test_compose_carries_a_nested_frames_contents() -> None:
    doc = board(
        frame("outer", 0, 0, 700, 400),
        frame("inner", 40, 80, 240, 160),
        node("a", 80, 130),
        node("b", 400, 120),
        node("c", 500, 120),
    )
    C.compose(doc, {"b"}, set())
    assert at(doc, "inner")[1] == 60
    assert at(doc, "a")[:2] == (80, 110)
    assert at(doc, "b")[1] == 120


def test_compose_with_nothing_touched_does_nothing() -> None:
    doc = board(node("a", 13, 19))
    assert C.compose(doc, set(), set()) == []
    assert C.compose(doc, {"ghost"}, set()) == []
    assert at(doc, "a")[:2] == (13, 19)


def test_compose_is_quiet_on_a_board_that_already_holds_the_rules() -> None:
    doc = board(frame("f", 40, 40, 400, 200), node("a", 80, 120))
    C.hug(doc, ["f"])
    assert C.compose(doc, {"a", "f"}, set()) == []


# ------------------------------------------------------------------------ tidy


def test_tidy_levels_rows_and_sets_one_gutter() -> None:
    doc = board(
        node("a", 0, 0, w=100, h=40),
        node("b", 160, 10, w=100, h=40),
        node("c", 330, 0, w=100, h=40),
        node("d", 5, 200, w=100, h=40),
        node("e", 170, 200, w=100, h=40),
    )
    C.tidy(doc)
    # gaps 60, 70, 65: median 65 -> 64, clamped to 48..160
    assert at(doc, "b")[0] == 164 and at(doc, "c")[0] == 328
    assert at(doc, "a")[1] == at(doc, "b")[1] == at(doc, "c")[1]
    # the second row lines up with the column above it, and sits a gutter below
    assert at(doc, "d")[0] == 0
    assert at(doc, "e")[0] == 164


def test_tidy_centres_a_row_of_plain_shapes_on_the_tallest() -> None:
    doc = board(node("a", 0, 0, h=40), node("b", 200, 0, h=100))
    C.tidy(doc)
    assert at(doc, "a")[1] == 30 and at(doc, "b")[1] == 0


def test_tidy_keeps_frames_top_aligned_and_carries_their_contents() -> None:
    doc = board(
        frame("f", 0, 0, 200, 200),
        node("in", 40, 100),
        node("g", 400, 20, w=100, h=100),
        node("p", 700, 0, w=100, h=100, format="md"),
    )
    C.tidy(doc, gap=64)
    assert at(doc, "f")[:2] == (0, 0)
    assert at(doc, "in")[:2] == (40, 100)
    assert at(doc, "g")[:2] == (264, 0)
    assert at(doc, "p")[0] == 264 + 100 + 64


def test_tidy_moves_a_frame_with_what_is_inside() -> None:
    doc = board(
        node("a", 0, 0, w=100, h=100),
        frame("f", 300, 0, 200, 200),
        node("in", 340, 100),
    )
    C.tidy(doc, gap=100)
    assert at(doc, "f")[0] == 200
    assert at(doc, "in")[0] == 240


def test_tidy_is_idempotent() -> None:
    doc = board(
        node("a", 0, 0, w=100, h=40),
        node("b", 160, 10, w=100, h=40),
        node("c", 330, 0, w=100, h=40),
        node("d", 5, 200, w=100, h=40),
        node("t", 3, 100, w=120, h=40, shape="text", fontSize=34),
    )
    assert C.tidy(doc)
    assert C.tidy(doc) == []


def test_tidy_does_nothing_to_fewer_than_two_blocks() -> None:
    doc = board(node("a", 13, 17))
    assert C.tidy(doc) == []


def test_tidy_leaves_locked_blocks_and_respects_ids() -> None:
    doc = board(
        node("a", 0, 0, w=100),
        node("b", 160, 10, w=100, locked=True),
        node("c", 330, 0, w=100),
        node("d", 700, 8, w=100),
    )
    C.tidy(doc, ids=["a", "b", "c"])
    assert at(doc, "b")[:2] == (160, 10)
    assert at(doc, "d")[:2] == (700, 8)


def test_tidy_puts_a_title_flush_left_above_the_block_under_it() -> None:
    doc = board(
        node("title", 300, 0, w=200, h=48, shape="text", fontSize=34),
        node("a", 0, 200, w=400, h=80),
        node("b", 560, 200, w=100, h=80),
    )
    C.tidy(doc, gap=96)
    assert at(doc, "b")[0] == 496
    assert at(doc, "title")[:2] == (0, 114)


# ------------------------------------------------------------------------ push below


def test_push_below_moves_what_sits_under_a_grown_shape_and_up_through_its_frames() -> None:
    doc = board(
        frame("outer", 0, 0, 400, 560),
        frame("inner", 40, 80, 208, 232),
        node("a", 64, 120, w=160, h=64),
        node("b", 64, 216, w=160, h=64),
        node("beside", 300, 216, w=80, h=40),
        node("under", 40, 400, w=200, h=64),
        node("next", 0, 640, w=200, h=64),
    )
    old = at(doc, "a")
    next(n for n in doc["nodes"] if n["id"] == "a")["height"] = 120
    C.push_below(doc, {"a": old})
    # In a's frame: 'b' moves down by the growth.
    assert at(doc, "b")[1] == 216 + 56
    # The inner frame fits round them, and what sits under it in the outer frame moves.
    inner = at(doc, "inner")
    assert inner[1] + inner[3] >= at(doc, "b")[1] + 64
    assert at(doc, "under")[1] > 400
    # Not beside it, and the block under the outer frame keeps its gap.
    assert at(doc, "beside")[1] == 216
    outer = at(doc, "outer")
    assert at(doc, "next")[1] - (outer[1] + outer[3]) >= 640 - 560


def test_push_below_leaves_a_locked_shape_where_it_is() -> None:
    doc = board(node("a", 0, 0), node("b", 0, 80, locked=True))
    old = at(doc, "a")
    doc["nodes"][0]["height"] = 100
    C.push_below(doc, {"a": old})
    assert at(doc, "b")[1] == 80


# ---------------------------------------------------------------------- clear collision


def _apart(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]


def test_clear_collision_moves_the_mover_the_shortest_way_with_a_gutter() -> None:
    doc = board(node("a", 0, 0, w=160, h=64), node("b", 120, 16, w=160, h=64))
    notes = C.clear_collision(doc, "b", "a")
    assert notes
    # Out to the right is shortest: 160 + 24 - 120, on the grid.
    assert at(doc, "b") == (184, 16, 160, 64)
    assert at(doc, "a") == (0, 0, 160, 64)


def test_clear_collision_moves_a_whole_frame_when_the_two_sit_in_different_frames() -> None:
    doc = board(
        frame("left", 0, 0, 240, 160),
        node("a", 40, 56, w=160, h=64),
        frame("right", 200, 0, 240, 160),
        node("b", 240, 56, w=160, h=64),
    )
    C.clear_collision(doc, "b", "a")
    left, right = at(doc, "left"), at(doc, "right")
    assert _apart(left, right) and right[0] - (left[0] + left[2]) >= 48
    # 'b' kept its place in its frame.
    assert at(doc, "b")[0] - right[0] == 40


def test_clear_collision_pushes_along_what_the_mover_runs_into() -> None:
    doc = board(
        node("a", 0, 0, w=160, h=64),
        node("b", 120, 0, w=160, h=64),
        node("c", 300, 0, w=160, h=64),
    )
    C.clear_collision(doc, "b", "a")
    assert _apart(at(doc, "a"), at(doc, "b")) and _apart(at(doc, "b"), at(doc, "c"))
    assert at(doc, "c")[0] >= at(doc, "b")[0] + 160 + 24


def test_clear_collision_gives_up_rather_than_push_something_locked() -> None:
    doc = board(
        node("a", 0, 0, w=160, h=64),
        node("b", 120, 0, w=160, h=64),
        node("c", 300, 0, w=160, h=64, locked=True),
    )
    before = [dict(n) for n in doc["nodes"]]
    assert C.clear_collision(doc, "b", "a") == []
    assert doc["nodes"] == before


def test_clear_collision_moves_the_other_one_when_the_mover_is_locked() -> None:
    doc = board(node("a", 0, 0, w=160, h=64), node("b", 120, 16, w=160, h=64, locked=True))
    C.clear_collision(doc, "b", "a")
    assert at(doc, "b")[:2] == (120, 16) and _apart(at(doc, "a"), at(doc, "b"))


def test_clear_collision_leaves_a_shape_in_its_own_frame_alone() -> None:
    doc = board(frame("f", 0, 0, 400, 300), node("a", 40, 56))
    assert C.clear_collision(doc, "a", "f") == []
