"""Diagram mode: typed nodes, frames round their nodes and an explicit grid."""

from __future__ import annotations

import pytest

from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_layout as L
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_summary as cs
from kiro_crew.surfaces import turn_context

AUTH_FLOW = [
    {"op": "mode", "mode": "diagram"},
    {"op": "add", "role": "title", "text": "How sign-in works", "id": "title"},
    {"op": "add", "type": "client", "text": "Browser", "id": "web"},
    {"op": "add", "type": "api", "text": "Auth API", "id": "api"},
    {"op": "add", "type": "service", "text": "Token service", "id": "tok"},
    {"op": "add", "type": "database", "text": "Users", "id": "db"},
    {"op": "add", "type": "cache", "text": "Sessions", "id": "cache"},
    {"op": "frame", "id": "core", "label": "Auth", "rows": [["api", "tok"], ["db", "cache"]]},
    {"op": "connect", "from": "web", "to": "api"},
    {"op": "connect", "from": "api", "to": "db"},
    {"op": "connect", "from": "tok", "to": "cache", "dash": True},
    {"op": "add", "type": "note", "text": "Tokens\nLast 15 minutes.", "id": "n1"},
    {"op": "arrange", "rows": [["web", "core"]], "above": ["title"], "below": ["n1"]},
]


def _nodes(doc: dict) -> dict[str, dict]:
    return {n["id"]: n for n in doc["nodes"]}


def _inside(a: dict, b: dict) -> bool:
    return (
        a["x"] >= b["x"]
        and a["y"] >= b["y"]
        and a["x"] + a["width"] <= b["x"] + b["width"]
        and a["y"] + a["height"] <= b["y"] + b["height"]
    )


def _overlap(a: dict, b: dict) -> bool:
    return L._overlap(
        (a["x"], a["y"], a["width"], a["height"]), (b["x"], b["y"], b["width"], b["height"])
    )


def test_a_diagram_draws_from_types_frames_and_one_grid() -> None:
    out, _ = ops.apply(ops.parse(""), AUTH_FLOW)
    nodes = _nodes(out)
    assert out["mode"] == "diagram"
    # Types give the shape, tint and a readable text size; no size was asked for.
    assert (nodes["web"]["shape"], nodes["web"]["swatch"]) == ("rect", "cream")
    assert (nodes["db"]["shape"], nodes["db"]["swatch"]) == ("rect", "mint")
    assert nodes["api"]["fontSize"] == D.NODE_TEXT and nodes["api"]["nodeType"] == "api"
    # The frame holds its nodes in their grid: api left of tok, db under api.
    core = nodes["core"]
    for i in ("api", "tok", "db", "cache"):
        assert _inside(nodes[i], core), i
    assert nodes["api"]["x"] < nodes["tok"]["x"] and nodes["db"]["y"] > nodes["api"]["y"]
    # The board's grid: the browser left of the frame, the title above, the note below.
    assert nodes["web"]["x"] + nodes["web"]["width"] <= core["x"]
    assert nodes["title"]["y"] + nodes["title"]["height"] <= core["y"]
    assert nodes["n1"]["y"] >= core["y"] + core["height"]
    # Nothing outside the frame overlaps anything else, and lines are dashed only when asked.
    loose = [n for n in out["nodes"] if n["id"] not in ("core", "api", "tok", "db", "cache")]
    for i, a in enumerate(loose):
        for b in loose[i + 1 :]:
            assert not _overlap(a, b), (a["id"], b["id"])
    assert [e.get("dashed") for e in out["edges"]] == [None, None, True]
    text = cs.summarize(out)
    assert "(diagram mode)" in text and 'api "Auth API"' in text


def test_arrange_again_moves_a_frame_with_its_nodes() -> None:
    out, _ = ops.apply(ops.parse(""), AUTH_FLOW)
    before = _nodes(out)
    moved, _ = ops.apply(out, [{"op": "arrange", "rows": [["core"], ["web"]]}])
    after = _nodes(moved)
    dx = after["core"]["x"] - before["core"]["x"]
    dy = after["core"]["y"] - before["core"]["y"]
    for i in ("api", "tok", "db", "cache"):
        assert (after[i]["x"] - before[i]["x"], after[i]["y"] - before[i]["y"]) == (dx, dy)
    assert after["web"]["y"] > after["core"]["y"] + after["core"]["height"]


@pytest.mark.parametrize(
    "steps, match",
    [
        ([{"op": "add", "type": "robot", "text": "x"}], "type must be one of"),
        ([{"op": "arrange", "rows": [["nope"]]}], "no shape 'nope'"),
        ([{"op": "frame", "label": "Empty", "rows": [[None]]}], "a frame needs"),
        ([{"op": "mode", "mode": "slides"}], "mode must be one of"),
    ],
)
def test_bad_diagram_steps_are_refused(steps: list, match: str) -> None:
    with pytest.raises(ops.CanvasOpError, match=match):
        ops.apply(ops.parse(""), steps)


def test_arrange_refuses_a_frame_and_its_contents_together() -> None:
    out, _ = ops.apply(ops.parse(""), AUTH_FLOW)
    with pytest.raises(ops.CanvasOpError, match="not both"):
        ops.apply(out, [{"op": "arrange", "rows": [["core", "api"]]}])


def test_the_diagram_brief_goes_to_a_diagram_board_only() -> None:
    assert "DIAGRAM MODE" in briefs.brief_for("canvas", "b", "diagram")
    assert "DIAGRAM MODE" not in briefs.brief_for("canvas", "b")
    assert "DIAGRAM MODE" not in briefs.brief_for("md", "b", "diagram")
    assert turn_context._mode('{"mode": "diagram", "nodes": []}') == "diagram"
    assert turn_context._mode("not json") == ""


def test_a_long_label_wraps_onto_a_taller_node() -> None:
    short = D.node("service", "API")
    long = D.node("service", "The service that signs every outgoing request for partners")
    assert short["h"] == 48 and long["h"] > 48 and long["w"] <= D.NODE_MAX_W
    assert short["_px"] == D.NODE_TEXT
    assert all(v % D.STEP == 0 for v in (short["w"], short["h"], long["w"], long["h"]))


def test_a_diagram_sets_node_and_role_text_on_its_own_scale() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "service", "text": "API", "x": 0, "y": 0},
            {"op": "add", "id": "t", "role": "title", "text": "Energy", "x": 0, "y": 100},
            {
                "op": "add",
                "id": "b",
                "type": "service",
                "text": "Big",
                "size": "large",
                "x": 0,
                "y": 200,
            },
        ],
    )
    by = {n["id"]: n for n in doc["nodes"]}
    assert by["a"]["fontSize"] == D.NODE_TEXT
    assert by["t"]["fontSize"] == D.ROLE_PX["title"][0] and by["t"]["bold"] is True
    assert by["b"]["fontSize"] != D.NODE_TEXT


def test_a_whiteboard_keeps_its_own_role_scale() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [{"op": "add", "id": "t", "role": "title", "text": "Energy", "x": 0, "y": 0}],
    )
    assert doc["nodes"][0]["fontSize"] != D.ROLE_PX["title"][0]


def _research() -> list:
    """A small 'whole picture' board: stats, a short version, two sections of figures."""
    return [
        {"op": "mode", "mode": "diagram"},
        {"op": "add", "role": "title", "text": "From gigawatts to tokens", "id": "title"},
        {"op": "add", "role": "eyebrow", "text": "CAMPUS", "id": "e1"},
        {"op": "add", "role": "number", "text": "1-2 GW", "id": "n1"},
        {"op": "add", "role": "caption", "text": "a frontier training site", "id": "c1"},
        {"op": "add", "role": "eyebrow", "text": "ONE PROMPT", "id": "e2"},
        {"op": "add", "role": "number", "text": "0.24 Wh", "id": "n2"},
        {"op": "add", "role": "caption", "text": "median text prompt", "id": "c2"},
        {
            "op": "frame",
            "id": "stats",
            "label": "In numbers",
            "align": "left",
            "row_gap": 8,
            "rows": [["e1", "e2"], ["n1", "n2"], ["c1", "c2"]],
        },
        {
            "op": "add",
            "type": "page",
            "text": "## The short version\n- Power\n- Chips",
            "id": "tldr",
        },
        {"op": "add", "type": "service", "text": "Grid", "id": "grid"},
        {"op": "add", "type": "service", "text": "Substation", "id": "sub"},
        {"op": "connect", "from": "grid", "to": "sub"},
        {
            "op": "frame",
            "id": "fig1",
            "label": "Fig 1 · Grid to site",
            "subtitle": "Where it comes from",
            "rows": [["grid", "sub"]],
        },
        {
            "op": "add",
            "type": "page",
            "text": "## Sources\n| Claim | Source |\n|---|---|\n| 415 TWh | [IEA](https://www.iea.org) |",
            "id": "src",
        },
        {"op": "frame", "id": "s1", "label": "1 · Power", "rows": [["fig1"], ["src"]]},
        {"op": "add", "type": "worker", "text": "GPU", "id": "gpu"},
        {"op": "frame", "id": "s2", "label": "2 · Chips", "rows": [["gpu"]]},
        {"op": "arrange", "rows": [["s1", "s2"]], "above": ["title", "stats", "tldr"]},
    ]


def test_a_whole_picture_board_nests_figures_in_sections_with_pages() -> None:
    out, _ = ops.apply(ops.parse(""), _research())
    nodes = _nodes(out)
    # A page is a white card sized to its markdown, kept as markdown.
    assert (nodes["tldr"]["shape"], nodes["tldr"]["format"]) == ("rect", "md")
    assert nodes["src"]["width"] == D.PAGE_W and nodes["src"]["height"] >= 120
    # Frames carry their heading inside, and a frame of frames holds its figures' nodes.
    assert (
        nodes["fig1"]["titleInside"] is True and nodes["fig1"]["subtitle"] == "Where it comes from"
    )
    for i in ("fig1", "grid", "sub", "src"):
        assert _inside(nodes[i], nodes["s1"]), i
    assert nodes["grid"]["y"] >= nodes["fig1"]["y"] + D.FRAME_BAND_SUBTITLE
    # The stats line up on their left edges; sections sit side by side under the top.
    assert nodes["e1"]["x"] == nodes["n1"]["x"] == nodes["c1"]["x"]
    assert nodes["s1"]["y"] == nodes["s2"]["y"] and nodes["s1"]["x"] < nodes["s2"]["x"]
    assert nodes["s1"]["y"] >= nodes["tldr"]["y"] + nodes["tldr"]["height"]
    from kiro_crew.surfaces import canvas_review

    assert canvas_review.review(out) == []


def test_the_review_names_lines_between_sections_and_overlapping_frames() -> None:
    from kiro_crew.surfaces import canvas_review

    out, _ = ops.apply(
        ops.parse(""),
        [*_research(), {"op": "connect", "id": "across", "from": "sub", "to": "gpu"}],
    )
    warnings = canvas_review.review(out)
    assert any("'across' runs from frame 's1' to frame 's2'" in w for w in warnings)
    s1 = _nodes(out)["s1"]
    _nodes(out)["s2"]["x"] = s1["x"] + s1["width"] - 24
    assert any("frames 's1' and 's2' overlap" in w for w in canvas_review.review(out))


def test_a_page_grows_with_its_text() -> None:
    short = D.page_size("## A\n- one")
    long = D.page_size(
        "## A\n" + "\n".join(f"- point number {i} with some words" for i in range(12))
    )
    assert long[1] > short[1] and short[0] == D.PAGE_W


def test_above_can_hold_a_row_beside_each_other() -> None:
    steps = [s for s in _research() if s.get("op") != "arrange"]
    steps.append({"op": "arrange", "rows": [["s1", "s2"]], "above": ["title", ["stats", "tldr"]]})
    out, _ = ops.apply(ops.parse(""), steps)
    nodes = _nodes(out)
    assert nodes["stats"]["y"] == nodes["tldr"]["y"]
    assert nodes["tldr"]["x"] >= nodes["stats"]["x"] + nodes["stats"]["width"]


def test_the_review_names_a_line_through_a_node() -> None:
    from kiro_crew.surfaces import canvas_review

    out, _ = ops.apply(
        ops.parse(""),
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "type": "service", "text": "Gas", "id": "gas"},
            {"op": "add", "type": "service", "text": "Wind", "id": "wind"},
            {"op": "add", "type": "service", "text": "Grid", "id": "grid"},
            {"op": "frame", "id": "f", "label": "Fig", "rows": [["gas"], ["wind"], ["grid"]]},
            {"op": "connect", "id": "l", "from": "gas", "to": "grid"},
        ],
    )
    assert any(
        "'l' from 'gas' to 'grid' runs through 'wind'" in w for w in canvas_review.review(out)
    )


def test_a_call_may_hold_a_whole_research_board() -> None:
    assert ops.MAX_STEPS >= 200


def test_a_section_widens_its_figures_and_pages_to_one_width() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "frame", "id": "narrow", "label": "Fig 1", "rows": [["a"]]},
            {"op": "add", "id": "b", "type": "step", "text": "B"},
            {"op": "add", "id": "c", "type": "step", "text": "C"},
            {"op": "add", "id": "d", "type": "step", "text": "D"},
            {"op": "frame", "id": "wide", "label": "Fig 2", "rows": [["b", "c", "d"]]},
            {"op": "add", "id": "p", "type": "page", "text": "## Facts\n- one"},
            {
                "op": "frame",
                "id": "sec",
                "label": "1 · Power",
                "rows": [["narrow"], ["wide"], ["p"]],
            },
        ],
    )
    by = {n["id"]: n for n in doc["nodes"]}
    widths = {by[i]["width"] for i in ("narrow", "wide", "p")}
    assert len(widths) == 1
    assert len({by[i]["x"] for i in ("narrow", "wide", "p")}) == 1
    # The narrow figure's node stays centred in its widened frame.
    fig, a = by["narrow"], by["a"]
    assert abs((a["x"] + a["width"] / 2) - (fig["x"] + fig["width"] / 2)) <= D.STEP


def test_a_section_stacks_each_column_from_the_top() -> None:
    tall = "## Findings\n" + "\n".join(f"- finding number {k}" for k in range(30))
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "frame", "id": "fig", "label": "Fig 1", "rows": [["a"]]},
            {"op": "add", "id": "v", "type": "page", "text": "## Verdict\n- good"},
            {"op": "add", "id": "s", "type": "page", "text": "## Steps\n- one"},
            {"op": "add", "id": "f", "type": "page", "text": tall},
            {"op": "add", "id": "c", "type": "page", "text": "## Checked\n- all"},
            {
                "op": "frame",
                "id": "sec",
                "label": "Review",
                "rows": [["v", "fig"], ["s", "f"], ["c", None]],
            },
        ],
    )
    by = {n["id"]: n for n in doc["nodes"]}
    # The left column follows on from its own pieces, not from the tall findings page.
    assert by["s"]["y"] == by["v"]["y"] + by["v"]["height"] + D.GAP
    assert by["c"]["y"] == by["s"]["y"] + by["s"]["height"] + D.GAP
    assert by["f"]["y"] == by["fig"]["y"] + by["fig"]["height"] + D.GAP


def _sections(n: int) -> list:
    steps: list = [{"op": "mode", "mode": "diagram"}]
    for k in range(n):
        steps += [
            {"op": "add", "id": f"p{k}", "type": "page", "text": f"## Part {k}\n- a point"},
            {"op": "frame", "id": f"s{k}", "label": f"{k} · Part", "rows": [[f"p{k}"]]},
        ]
    return steps


def test_a_row_of_sections_stays_the_row_it_was_sent_as() -> None:
    ids = [f"s{k}" for k in range(8)]
    doc, _ = ops.apply(
        {"nodes": [], "edges": []}, [*_sections(8), {"op": "arrange", "rows": [ids]}]
    )
    by = {n["id"]: n for n in doc["nodes"]}
    assert len({by[i]["y"] for i in ids}) == 1
    assert [by[i]["x"] for i in ids] == sorted(by[i]["x"] for i in ids)


def test_review_flags_a_section_left_out_of_the_arrange() -> None:
    from kiro_crew.surfaces import canvas_review

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [*_sections(3), {"op": "arrange", "rows": [["s0", "s1"]]}],
    )
    by = {n["id"]: n for n in doc["nodes"]}
    by["s2"]["y"] = by["s0"]["y"] + 2000
    by["p2"]["y"] = by["s2"]["y"] + 60
    warnings = canvas_review.review(doc)
    assert any("'s2' sits apart" in w for w in warnings)
    assert not any("'s0' sits apart" in w for w in warnings)


def test_a_section_whose_centre_falls_in_its_own_figure_is_not_stray() -> None:
    from kiro_crew.surfaces import canvas_review

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "frame", "id": "fig", "label": "Fig 1", "rows": [["a"]]},
            {"op": "frame", "id": "sec", "label": "1 · One", "rows": [["fig"]]},
            {"op": "add", "id": "p", "type": "page", "text": "## Two\n- b"},
            {"op": "frame", "id": "sec2", "label": "2 · Two", "rows": [["p"]]},
            {"op": "arrange", "rows": [["sec", "sec2"]]},
        ],
    )
    assert not any("sits apart" in w for w in canvas_review.review(doc))
