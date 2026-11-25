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


def test_sibling_groups_without_a_colour_each_take_their_own_hue() -> None:
    step = {
        "op": "container",
        "id": "board",
        "arrange": "grid",
        "title": "Board",
        "children": [
            {"id": "a", "title": "A", "children": ["one", {"title": "Inner", "children": ["x"]}]},
            {"id": "b", "title": "B", "children": ["two"]},
            {"id": "c", "title": "C", "color": "rose", "children": ["three"]},
        ],
    }
    nodes = _nodes(ops.apply(ops.parse(""), [step])[0])
    assert nodes["board"]["swatch"] == "smoke"
    assert (nodes["a"]["swatch"], nodes["a-1"]["swatch"]) == L.PALETTE[0]
    assert (nodes["b"]["swatch"], nodes["b-1"]["swatch"]) == L.PALETTE[1]
    # A colour the step sets wins, and a section inside a hued group stays white.
    assert nodes["c"]["swatch"] == "rose"
    assert nodes["a-2"]["swatch"] == "white"
    assert nodes["a-2-1"]["swatch"] == L.PALETTE[0][1]


def test_a_mind_maps_branches_each_take_their_own_hue() -> None:
    step = {
        "op": "container",
        "id": "m",
        "arrange": "tree",
        "direction": "radial",
        "children": [
            {
                "id": "hub",
                "text": "Hub",
                "children": [
                    {"id": "p", "text": "P", "children": [{"id": "p1", "text": "p1"}]},
                    {"id": "q", "text": "Q"},
                    {"id": "r", "text": "R", "color": "black"},
                ],
            },
        ],
    }
    nodes = _nodes(ops.apply(ops.parse(""), [step])[0])
    assert nodes["p"]["swatch"] == nodes["p1"]["swatch"] == L.PALETTE[0][1]
    assert nodes["q"]["swatch"] == L.PALETTE[1][1]
    assert nodes["r"]["swatch"] == "black"
    assert nodes["hub"]["swatch"] == L.DEFAULT_CARD


def test_roles_set_kind_size_and_weight() -> None:
    step = {
        "op": "container",
        "id": "s",
        "arrange": "sequence",
        "direction": "down",
        "arrows": False,
        "children": [
            {"id": "h", "role": "heading", "text": "My ten GitHub issues"},
            {"id": "k", "role": "callout", "text": "Ship the toolbar fix first"},
            {"id": "n", "role": "note", "text": "Sorted by last update"},
        ],
    }
    out, _ = ops.apply(ops.parse(""), [step])
    nodes = _nodes(out)
    assert (nodes["h"]["shape"], nodes["h"]["fontSize"], nodes["h"]["bold"]) == ("text", 28, True)
    assert nodes["h"]["swatch"] == "black"
    assert (nodes["k"]["shape"], nodes["k"]["fontSize"], nodes["k"]["bold"]) == ("rect", 28, True)
    assert nodes["n"]["shape"] == "text" and "bold" not in nodes["n"]
    assert not out["edges"]
    added, _ = ops.apply(
        out, [{"op": "add", "id": "t", "role": "heading", "text": "Hi", "place": "below s"}]
    )
    assert _nodes(added)["t"]["fontSize"] == 28


def test_style_changes_kind_size_and_weight_and_refuses_what_it_does_not_take() -> None:
    out, _ = ops.apply(ops.parse(""), [{"op": "add", "id": "a", "x": 0, "y": 0, "text": "x"}])
    out, _ = ops.apply(
        out, [{"op": "style", "id": "a", "kind": "rect", "size": "large", "bold": True}]
    )
    a = _nodes(out)["a"]
    assert (a["shape"], a["fontSize"], a["bold"]) == ("rect", 28, True)
    out, _ = ops.apply(out, [{"op": "style", "id": "a", "bold": False}])
    assert "bold" not in _nodes(out)["a"]
    with pytest.raises(ops.CanvasOpError, match="does not take"):
        ops.apply(out, [{"op": "move", "id": "a", "kind": "rect"}])
    with pytest.raises(ops.CanvasOpError, match="a section stays a section"):
        ops.apply(out, [{"op": "style", "id": "a", "kind": "section"}])


REAL_WORK = {
    "op": "container",
    "id": "page",
    "arrange": "sequence",
    "direction": "down",
    "arrows": False,
    "children": [
        {"id": "t", "role": "title", "text": "My GitHub issues"},
        {"id": "sub", "role": "subtitle", "text": "20 open, newest first"},
        {"id": "hr", "role": "rule"},
        {
            "id": "areas",
            "arrange": "grid",
            "children": [
                {
                    "id": "win",
                    "heading": "Windows",
                    "badge": "1",
                    "note": "Launchers and PowerShell",
                    "children": [
                        {"id": "w1", "text": "#42416 venv rebuild", "stamp": "🔥"},
                        "#42571",
                    ],
                },
                {"id": "chat", "heading": "Chat", "badge": "2", "children": ["#42546", "#42636"]},
            ],
        },
        {"id": "next", "heading": "Fix this week", "pill": True, "children": ["#42416 first"]},
    ],
}


def test_a_real_work_board_reads_top_down_through_its_levels() -> None:
    out, _ = ops.apply(ops.parse(""), [copy.deepcopy(REAL_WORK)])
    nodes = _nodes(out)
    title, sub, hr = nodes["t"], nodes["sub"], nodes["hr"]
    assert (title["fontSize"], sub["ink"]) == (64, "dark")
    assert "ink" not in title  # black is left to the theme's own ink
    # The subtitle hugs the title, and the rule runs the whole width of the board.
    assert sub["y"] == title["y"] + title["height"]
    assert hr["height"] == 8 and hr["width"] == ops._container_box(out["nodes"], "page")[2]
    # A heading group has a header row and no box; its cards are pale by default.
    assert not any(n.get("shape") == "section" for n in out["nodes"])
    assert nodes["win-badge"]["text"] == "1" and nodes["win-head"]["text"] == "Windows"
    assert nodes["win-head"]["x"] > nodes["win-badge"]["x"]
    assert nodes["win-note"]["y"] > nodes["win-head"]["y"]
    assert nodes["w1"]["y"] > nodes["win-note"]["y"] and nodes["w1"]["swatch"] == "cream"
    assert nodes["next-head"]["shape"] == "rect" and nodes["next-head"]["swatch"] == "red"
    # A stamp sits on its card's corner.
    stamp = nodes["w1-stamp"]
    w1 = nodes["w1"]
    assert stamp["x"] + stamp["width"] == w1["x"] + w1["width"]
    assert stamp["y"] + stamp["height"] == w1["y"] + w1["height"]
    text = cs.summarize(out)
    assert 'group win heading "Windows"' in text and "stamped 🔥" in text
    assert "edited" not in text


def test_a_stamp_can_be_added_on_an_existing_card() -> None:
    out, _ = ops.apply(ops.parse(""), [{"op": "add", "id": "a", "x": 0, "y": 0, "text": "x"}])
    out, _ = ops.apply(out, [{"op": "add", "id": "s", "role": "stamp", "text": "👍", "on": "a"}])
    a, s = _nodes(out)["a"], _nodes(out)["s"]
    assert (s["x"] + s["width"], s["y"] + s["height"]) == (a["width"], a["height"])
    assert s["fontSize"] == 40


def test_a_text_colour_is_written_as_its_ink() -> None:
    out, _ = ops.apply(
        ops.parse(""), [{"op": "add", "id": "n", "kind": "text", "x": 0, "y": 0, "color": "violet"}]
    )
    assert _nodes(out)["n"]["ink"] == "violet"
    out, _ = ops.apply(out, [{"op": "style", "id": "n", "color": "black"}])
    assert "ink" not in _nodes(out)["n"]


def test_a_container_has_a_title_or_a_heading_not_both() -> None:
    step = {"op": "container", "title": "Box", "heading": "Row", "children": ["x"]}
    with pytest.raises(ops.CanvasOpError, match="not both"):
        ops.apply(ops.parse(""), [step])
