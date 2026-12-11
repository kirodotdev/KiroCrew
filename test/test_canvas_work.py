"""A Work board's type scale, badges, line weights and default sizes, through apply.

Thinking and whiteboard boards refuse the new fields and keep their sizes.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_ops_diagram as OD
from kiro_crew.surfaces import canvas_review as R
from kiro_crew.surfaces import canvas_work as W


def _draw(mode: str, steps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    doc, _ = ops.apply({"nodes": [], "edges": []}, [{"op": "mode", "mode": mode}, *steps])
    OD.take_notes(doc)
    return {n["id"]: n for n in doc["nodes"]} | {e["id"]: e for e in doc["edges"]}


def test_text_is_measured_as_monospaced_and_wraps_greedily() -> None:
    assert W.text_width("abcd", 11) == pytest.approx(4 * 7)
    assert W.text_width("ab", 32) == pytest.approx(2 * 32 * (7 / 11 + 0.08))
    assert W.lines("one two three", 14, 14 * 7 / 11 * 8) == ["one two", "three"]
    # A word longer than a line is cut after a natural break.
    assert W.lines("api.example.com", 14, 14 * 7 / 11 * 8) == ["api.", "example.", "com"]


@pytest.mark.parametrize(
    ("role", "px", "bold"),
    [
        ("number", 64, True),
        ("display", 48, True),
        ("title", 32, True),
        ("heading", 24, True),
        ("subheading", 18, True),
        ("lead", 16, False),
        ("body", 14, False),
        ("caption", 12, False),
        ("eyebrow", 11, True),
        ("subtitle", 16, False),
    ],
)
def test_every_role_takes_its_place_on_the_nine_step_scale(role: str, px: int, bold: bool) -> None:
    n = _draw("diagram", [{"op": "add", "id": "t", "role": role, "text": "Words here"}])["t"]
    assert (n["shape"], n["fontSize"], bool(n.get("bold"))) == ("text", px, bold)
    assert n["width"] % 8 == 0 and n["height"] % 8 == 0


def test_an_eyebrow_is_spaced_capitals_and_a_caption_muted() -> None:
    by = _draw(
        "diagram",
        [
            {"op": "add", "id": "e", "role": "eyebrow", "text": "guests"},
            {"op": "add", "id": "c", "role": "caption", "text": "as of Friday"},
        ],
    )
    assert by["e"]["caps"] is True and by["e"]["swatch"] == W.MUTED
    assert by["c"]["swatch"] == W.MUTED and "caps" not in by["c"]


def test_a_step_number_badge_is_a_circle_and_a_word_badge_hugs_it() -> None:
    by = _draw(
        "diagram",
        [
            {"op": "add", "id": "one", "role": "body", "text": "1", "badge": "dark"},
            {"op": "add", "id": "live", "role": "caption", "text": "Live", "badge": "green"},
        ],
    )
    assert by["one"]["badge"] == "dark" and by["one"]["width"] == by["one"]["height"]
    assert by["live"]["badge"] == "green" and by["live"]["width"] > by["live"]["height"]


@pytest.mark.parametrize(
    "bad",
    [
        {"op": "add", "id": "b", "role": "body", "text": "1", "badge": "neon"},
        {"op": "add", "id": "b", "kind": "sticky", "text": "1", "badge": "dark"},
    ],
)
def test_a_badge_is_refused_off_the_palette_or_off_a_text(bad: dict[str, Any]) -> None:
    with pytest.raises(ops.CanvasOpError, match="badge"):
        _draw("diagram", [bad])


def test_lines_take_weights_and_dots() -> None:
    by = _draw(
        "diagram",
        [
            {"op": "add", "id": "a", "type": "service", "text": "A"},
            {"op": "add", "id": "b", "type": "service", "text": "B"},
            {"op": "connect", "id": "main", "from": "a", "to": "b", "weight": "thick"},
            {"op": "connect", "id": "hint", "from": "b", "to": "a", "dotted": True},
            {"op": "connect", "id": "plain", "from": "a", "to": "b", "weight": "thin"},
        ],
    )
    assert by["main"]["weight"] == "thick" and "dotted" not in by["main"]
    assert by["hint"]["dotted"] is True
    assert "weight" not in by["plain"]
    with pytest.raises(ops.CanvasOpError, match="weight"):
        _draw(
            "diagram",
            [
                {"op": "add", "id": "a", "type": "service", "text": "A"},
                {"op": "add", "id": "b", "type": "service", "text": "B"},
                {"op": "connect", "from": "a", "to": "b", "weight": "huge"},
            ],
        )


def test_default_sizes_for_nodes_stickies_and_pages() -> None:
    by = _draw(
        "diagram",
        [
            {"op": "add", "id": "n", "type": "service", "text": "Auth service"},
            {"op": "add", "id": "s", "kind": "sticky", "text": "Who signs off?"},
            {"op": "add", "id": "p", "type": "page", "text": "## Notes\n- one"},
        ],
    )
    assert (by["n"]["width"], by["n"]["height"], by["n"]["fontSize"]) == (160, 64, 14)
    assert (by["s"]["width"], by["s"]["height"], by["s"]["fontSize"]) == (224, 112, 13)
    assert by["p"]["width"] == W.PAGE_W


@pytest.mark.parametrize("mode", ["thinking", "whiteboard"])
def test_other_boards_refuse_the_new_fields_and_keep_their_sizes(mode: str) -> None:
    with pytest.raises(ops.CanvasOpError, match="Work mode"):
        _draw(mode, [{"op": "add", "kind": "text", "text": "1", "badge": "dark", "x": 0, "y": 0}])
    with pytest.raises(ops.CanvasOpError, match="Work mode"):
        _draw(
            mode,
            [
                {"op": "add", "id": "a", "kind": "rect", "text": "A", "x": 0, "y": 0},
                {"op": "add", "id": "b", "kind": "rect", "text": "B", "x": 400, "y": 0},
                {"op": "connect", "from": "a", "to": "b", "dotted": True},
            ],
        )
    sticky = _draw(mode, [{"op": "add", "id": "s", "kind": "sticky", "text": "x", "x": 0, "y": 0}])
    assert sticky["s"]["width"] == ops.DEFAULT_SIZE["sticky"][0]
    if mode == "thinking":
        page = _draw(
            mode, [{"op": "add", "id": "p", "type": "page", "text": "## A", "x": 0, "y": 0}]
        )
        assert page["p"]["width"] == D.PAGE_W


def test_the_review_holds_a_work_board_to_its_own_scale() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "ok", "role": "heading", "text": "Fine"},
            {"op": "add", "id": "odd", "kind": "text", "text": "Odd", "x": 0, "y": 300},
        ],
    )
    doc["nodes"][-1]["fontSize"] = 23
    warnings = R.review(doc)
    assert any("'odd' is set at 23" in w and "'heading' (24)" in w for w in warnings)
    assert not any("'ok'" in w for w in warnings)


def test_frame_bands_match_the_pages_heads() -> None:
    # workLook.ts: band 72/96 at 32 and 15, 56/80 at 24 and 13 inside another frame.
    assert (W.frame_band(False), W.frame_band(True)) == (72, 96)
    assert (W.frame_band(False, nested=True), W.frame_band(True, nested=True)) == (56, 80)
    assert W.frame_title_width("Clients") == pytest.approx(7 * 32 * (7 / 11 + 0.08) + 48)


def test_a_work_frame_keeps_the_big_band_and_one_inside_another_the_smaller() -> None:
    by = _draw(
        "diagram",
        [
            {"op": "add", "id": "a", "type": "service", "text": "A"},
            {"op": "frame", "id": "inner", "label": "Inner", "rows": [["a"]]},
            {"op": "add", "id": "b", "type": "service", "text": "B"},
            {"op": "frame", "id": "top", "label": "Top", "rows": [["b"]]},
            {"op": "auto_layout"},
        ],
    )
    # On the board itself: its node sits below the 72 band.
    assert by["b"]["y"] - by["top"]["y"] >= 72
    assert by["top"]["width"] >= W.frame_title_width("Top")


def test_a_nested_frame_is_fitted_to_the_smaller_band_by_the_cleanup() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "service", "text": "A"},
            {"op": "frame", "id": "inner", "label": "Inner", "rows": [["a"]]},
            {"op": "frame", "id": "outer", "label": "Outer", "rows": [["inner"]]},
        ],
    )
    a = next(n for n in doc["nodes"] if n["id"] == "a")
    # A hand move of the node inside its frame: the cleanup refits the frames round it.
    out, _ = ops.apply(doc, [{"op": "move", "id": "a", "x": a["x"] + 8, "y": a["y"]}])
    by = {n["id"]: n for n in out["nodes"]}
    assert by["a"]["y"] - by["inner"]["y"] == W.frame_band(False, nested=True)
    assert by["inner"]["y"] - by["outer"]["y"] == W.frame_band(False)


def test_a_thinking_frame_keeps_its_small_band() -> None:
    by = _draw(
        "thinking",
        [
            {"op": "add", "id": "a", "type": "service", "text": "A"},
            {"op": "frame", "id": "f", "label": "F", "rows": [["a"]]},
        ],
    )
    assert by["a"]["y"] - by["f"]["y"] == D.FRAME_BAND


def test_a_figures_own_frames_keep_the_small_title() -> None:
    by = _draw(
        "diagram",
        [
            {
                "op": "mermaid",
                "id": "fig",
                "label": "Flow",
                "source": "flowchart LR\n  subgraph g [Group]\n    a --> b\n  end\n  b --> c\n  c --> a",
            }
        ],
    )
    parts = [n for n in by.values() if n.get("shape") == "section" and n["id"] != "fig"]
    assert parts and all(p.get("smallTitle") is True for p in parts)
