"""Container steps lay out on the grid, clear of the board, and the summary reads them back."""

from __future__ import annotations

import copy

import pytest

from kiro_crew.surfaces import canvas_layout as L
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_summary as cs


def _retro(cid: str = "retro", place: str | None = None) -> dict:
    step = {
        "op": "container",
        "id": cid,
        "arrange": "grid",
        "title": "Retro",
        "children": [
            {
                "id": f"{cid}-well",
                "title": "Went well",
                "color": "mint",
                "children": ["Shipped search", "Fewer pages"],
            },
            {
                "id": f"{cid}-bad",
                "title": "To improve",
                "color": "rose",
                "children": ["Late reviews"],
            },
            {
                "id": f"{cid}-act",
                "title": "Actions",
                "color": "sky",
                "children": ["Review within a day"],
            },
        ],
    }
    if place:
        step["place"] = place
    return step


MINDMAP = {
    "op": "container",
    "id": "book",
    "arrange": "tree",
    "direction": "radial",
    "children": [
        {
            "id": "center",
            "text": "A Dragon Living His Best Life",
            "kind": "ellipse",
            "children": [
                {"title": "The Dragon", "children": ["His name?", "How old is he?"]},
                {"title": "His Best Life", "children": ["Naps in the sun"]},
                {"title": "Friends", "children": ["A grumpy knight", "A tiny goat"]},
                {"title": "Setting", "children": ["A mountain village"]},
                {"title": "Problems", "children": ["A storm"]},
            ],
        }
    ],
}

BOARDS = {
    "retro": _retro(),
    "mindmap": MINDMAP,
    "org": {
        "op": "container",
        "id": "org",
        "arrange": "tree",
        "direction": "down",
        "children": [
            {
                "text": "CEO",
                "kind": "rect",
                "children": [
                    {"text": "CTO", "kind": "rect", "children": ["Platform", "Apps"]},
                    {"text": "CFO", "kind": "rect"},
                ],
            }
        ],
    },
    "journey": {
        "op": "container",
        "id": "journey",
        "arrange": "sequence",
        "title": "Signup journey",
        "children": [
            {"title": "Discover", "children": ["Sees an ad", "Unsure what it does"]},
            {"title": "Sign up", "children": ["Form is long"]},
            {"title": "First use", "children": ["Gets value fast"]},
        ],
    },
    "swot": {
        "op": "container",
        "id": "swot",
        "arrange": "grid",
        "columns": 2,
        "title": "SWOT",
        "children": [
            {"title": t, "children": ["One", "Two"]}
            for t in ("Strengths", "Weaknesses", "Opportunities", "Threats")
        ],
    },
    "affinity": {
        "op": "container",
        "id": "aff",
        "arrange": "cluster",
        "children": [
            {"title": f"Theme {i}", "children": ["a" * (i * 15), "b"]} for i in range(1, 6)
        ],
    },
    "table": {
        "op": "container",
        "id": "cmp",
        "arrange": "grid",
        "columns": 2,
        "column_titles": ["Us", "Them"],
        "row_titles": ["Price", "Speed"],
        "children": ["Cheap", "Pricey", "Fast", "Slow"],
    },
}


def _nodes(doc: dict) -> dict[str, dict]:
    return {n["id"]: n for n in doc["nodes"]}


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_every_reference_board_lays_out_on_the_grid_without_overlap(name: str) -> None:
    out, made = ops.apply(ops.parse(""), [copy.deepcopy(BOARDS[name])])
    assert made
    for n in out["nodes"]:
        assert n["x"] % L.GRID == 0 and n["y"] % L.GRID == 0, n["id"]
        assert isinstance(n.get("layout"), dict), n["id"]
    assert "fits layout" in cs.summarize(out)
    assert "edited" not in cs.summarize(out)


def test_a_container_placed_next_to_another_clears_all_of_it() -> None:
    out, _ = ops.apply(ops.parse(""), [copy.deepcopy(MINDMAP), _retro(place="below book")])
    book = ops._container_box(out["nodes"], "book")
    retro = _nodes(out)["retro"]
    assert book is not None and retro["y"] >= book[1] + book[3]
    assert "below book" in cs.summarize(out)


def test_placement_never_lands_on_existing_shapes() -> None:
    doc = ops.parse("")
    doc["nodes"] = [
        {
            "id": f"n{i}",
            "type": "text",
            "shape": "sticky",
            "x": i * 240,
            "y": 0,
            "width": 200,
            "height": 200,
            "text": "",
        }
        for i in range(4)
    ]
    out, _ = ops.apply(
        doc,
        [_retro(place="below n1"), {"op": "add", "id": "x", "text": "Idea", "place": "near n0"}],
    )
    boxes = [ops._box(n) for n in out["nodes"] if n.get("shape") != "section"]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert not L._overlap(a, b)


def test_the_layout_field_names_container_place_and_arrangement() -> None:
    out, _ = ops.apply(ops.parse(""), [_retro()])
    n = _nodes(out)
    assert n["retro"]["layout"] == {
        "in": "retro",
        "frame": True,
        "arrange": "grid",
        "columns": 3,
        "parent": None,
    }
    assert (
        n["retro-well"]["layout"]["parent"] == "retro"
        and n["retro-well"]["layout"]["parent_at"] == 0
    )
    assert n["retro-well-1"]["layout"] == {"in": "retro-well", "at": 0}


def test_dragging_a_card_makes_only_its_own_container_edited() -> None:
    out, _ = ops.apply(ops.parse(""), [_retro()])
    _nodes(out)["retro-well-2"]["x"] += 120
    text = cs.summarize(out)
    assert 'group retro-well "Went well" (mint) grid' in text
    lines = {
        line.strip().split(" ")[1]: line
        for line in text.splitlines()
        if line.strip().startswith("group ")
    }
    assert lines["retro-well"].endswith("edited")
    assert lines["retro-bad"].endswith("fits layout")


def test_a_pasted_copy_is_loose_and_a_hand_added_card_is_marked() -> None:
    out, _ = ops.apply(ops.parse(""), [_retro()])
    card = copy.deepcopy(_nodes(out)["retro-well-1"])
    card["id"], card["x"] = "copy1", card["x"] + 2000
    out["nodes"].append(card)
    sec = _nodes(out)["retro-act"]
    out["nodes"].append(
        {
            "id": "hand",
            "type": "text",
            "shape": "sticky",
            "x": sec["x"] + 30,
            "y": sec["y"] + sec["height"] - 60,
            "width": 40,
            "height": 40,
            "text": "mine",
        }
    )
    text = cs.summarize(out)
    assert "loose" in text and 'copy1 "Shipped search"' in text
    assert 'hand "mine" (white) (added by hand)' in text


def test_a_container_id_already_on_the_board_is_refused() -> None:
    out, _ = ops.apply(ops.parse(""), [_retro()])
    with pytest.raises(ops.CanvasOpError, match="already on the canvas"):
        ops.apply(out, [_retro()])


def test_a_step_from_outside_cannot_set_the_layout_field() -> None:
    out, _ = ops.apply(
        ops.parse(""), [{"op": "add", "id": "a", "x": 0, "y": 0, "_layout": {"in": "forged"}}]
    )
    assert "layout" not in _nodes(out)["a"]


@pytest.mark.parametrize(
    ("step", "match"),
    [
        ({"op": "container", "arrange": "spiral", "children": ["a"]}, "arrange"),
        ({"op": "container", "children": []}, "non-empty"),
        ({"op": "container", "arrange": "tree", "children": ["a", "b"]}, "one child"),
        ({"op": "container", "children": ["a"], "place": "beside x"}, "place is"),
        ({"op": "container", "children": ["a"], "place": "below nowhere"}, "not on the canvas"),
        ({"op": "container", "children": [{"text": "a", "color": "plaid"}]}, "color"),
    ],
)
def test_a_bad_container_is_refused_with_its_reason(step: dict, match: str) -> None:
    with pytest.raises(ops.CanvasOpError, match=match):
        ops.apply(ops.parse(""), [step])


def test_a_container_cannot_land_in_a_protected_section() -> None:
    doc = ops.parse("")
    doc["nodes"] = [
        {
            "id": "keep",
            "type": "group",
            "shape": "section",
            "x": 0,
            "y": 0,
            "width": 2000,
            "height": 2000,
            "label": "Keep",
        }
    ]
    out, _ = ops.apply(
        doc, [_retro()], access_rules=[{"anchor": {"section": "keep"}, "rule": "deny"}]
    )
    retro = _nodes(out)["retro"]
    assert retro["x"] >= 2000 or retro["y"] >= 2000
    assert "(protected)" in cs.summarize(
        out, access_rules=[{"anchor": {"section": "keep"}, "rule": "deny"}]
    )


def test_the_summary_cuts_long_text_and_returns_shapes_in_full() -> None:
    long = "word " * 60
    out, _ = ops.apply(ops.parse(""), [{"op": "add", "id": "a", "x": 0, "y": 0, "text": long}])
    assert "…" in cs.summarize(out)
    full = cs.shapes_in_full(out, ["a"])
    assert full[0]["text"] == long and full[0]["x"] == 0


def test_an_untitled_container_keeps_its_layout_in_the_top_level_map() -> None:
    out, _ = ops.apply(ops.parse(""), [copy.deepcopy(BOARDS["affinity"])])
    assert out["layouts"]["aff"] == {"arrange": "cluster", "parent": None}
    assert _nodes(out)["aff-1"]["layout"]["arrange"] == "grid"
    assert "container aff cluster, fits layout" in cs.summarize(out)
    steps = [{"op": "delete", "id": n["id"]} for n in out["nodes"]]
    gone, _ = ops.apply(out, steps)
    assert "layouts" not in gone


def test_a_radial_trees_spokes_are_aimed_at_the_centres() -> None:
    out, _ = ops.apply(ops.parse(""), [copy.deepcopy(MINDMAP)])
    spokes = [e for e in out["edges"] if e.get("fromNode") == "center"]
    assert len(spokes) == 5
    assert all(e["aim"] == "center" and e["line"] == "straight" for e in spokes)
    assert all("fromSide" not in e for e in spokes)
    org, _ = ops.apply(ops.parse(""), [copy.deepcopy(BOARDS["org"])])
    assert all("aim" not in e and e["fromSide"] == "bottom" for e in org["edges"])
