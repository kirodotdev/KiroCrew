"""Diagram mode: typed nodes, frames round their nodes and an explicit grid."""

from __future__ import annotations

import pytest

from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_layout as L
from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_summary as cs
from kiro_crew.surfaces import canvas_work as W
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
    assert nodes["api"]["fontSize"] == W.NODE_TEXT and nodes["api"]["nodeType"] == "api"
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
    assert "WORK MODE" in briefs.brief_for("canvas", "b", "diagram")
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
    # A Work board's own scale.
    assert by["a"]["fontSize"] == W.NODE_TEXT
    assert by["t"]["fontSize"] == W.TYPE_SCALE["title"][0] and by["t"]["bold"] is True
    assert by["b"]["fontSize"] != W.NODE_TEXT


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
    # Its section widens it to the figure above it.
    assert nodes["src"]["width"] == nodes["fig1"]["width"] >= D.PAGE_W
    assert nodes["src"]["height"] >= 80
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

    # A thinking board's sections are read one by one; a diagram board's map draws
    # lines across its frames, so only a thinking board is told about them.
    thinking = [{"op": "mode", "mode": "thinking"}, *_research()[1:]]
    out, _ = ops.apply(
        ops.parse(""),
        [*thinking, {"op": "connect", "id": "across", "from": "sub", "to": "gpu"}],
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

    # On a thinking board; a diagram board's page routes its lines round the node.
    out, _ = ops.apply(
        ops.parse(""),
        [
            {"op": "mode", "mode": "thinking"},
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
            {
                "op": "add",
                "id": f"p{k}",
                "type": "page",
                "w": D.PAGE_W,
                "text": f"## Part {k}\n- a point",
            },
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


def _sections_doc(n: int, rows: list) -> dict:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [*_sections(n), {"op": "arrange", "rows": rows}],
    )
    return doc


def test_review_flags_a_strip_and_a_tower_but_not_a_board_that_fits() -> None:
    from kiro_crew.surfaces import canvas_review as R

    strip = _sections_doc(8, [[f"s{k}" for k in range(8)]])
    assert any("wider than tall" in w for w in R.review(strip))
    tower = _sections_doc(12, [[f"s{k}"] for k in range(12)])
    assert any("taller than wide" in w for w in R.review(tower))
    fits = _sections_doc(4, [["s0", "s1"], ["s2", "s3"]])
    assert not any("than" in w and "wide" in w for w in R.review(fits))


def test_review_flags_a_node_nothing_is_connected_to_in_a_figure_that_has_lines() -> None:
    from kiro_crew.surfaces import canvas_review as R

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "add", "id": "b", "type": "step", "text": "B"},
            {"op": "add", "id": "c", "type": "step", "text": "C"},
            {"op": "add", "id": "n", "type": "note", "text": "A word"},
            {"op": "connect", "from": "a", "to": "b"},
            {"op": "frame", "id": "fig", "label": "Fig 1", "rows": [["a", "b", "c", "n"]]},
        ],
    )
    warnings = R.review(doc)
    assert any("'c' in 'fig' has no line" in w for w in warnings)
    assert not any("'a' in" in w or "'n' in" in w for w in warnings)


def test_review_flags_an_unlabelled_frame_and_a_text_standing_in_for_its_heading() -> None:
    from kiro_crew.surfaces import canvas_review as R

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "frame", "id": "f", "rows": [["a"]]},
            {"op": "add", "id": "t", "role": "heading", "text": "Power"},
        ],
    )
    by = {n["id"]: n for n in doc["nodes"]}
    by["t"]["x"] = by["f"]["x"]
    by["t"]["y"] = by["f"]["y"] - by["t"]["height"] - 8
    warnings = R.review(doc)
    assert any("frame 'f' has no label" in w for w in warnings)
    assert any("text 't' stands in as the heading of frame 'f'" in w for w in warnings)


def test_review_flags_a_page_that_is_a_wall_of_paragraphs() -> None:
    from kiro_crew.surfaces import canvas_review as R

    wall = "\n".join(f"**Point {k}:** a sentence about it." for k in range(5))
    split = "## One\nfirst\nsecond\n## Two\nthird\nfourth\n- a list\n- of things"
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "w", "type": "page", "text": wall},
            {"op": "add", "id": "s", "type": "page", "text": split},
        ],
    )
    warnings = R.review(doc)
    assert any(
        "page 'w' runs 5 paragraphs without a heading" in w and "### heading" in w for w in warnings
    )
    assert not any("page 's'" in w for w in warnings)


def test_review_flags_text_off_the_type_scale_and_names_the_nearest_role() -> None:
    from kiro_crew.surfaces import canvas_review as R

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "ok", "role": "title", "text": "A title"},
            {"op": "add", "id": "big", "kind": "text", "text": "Loose", "size": "large"},
        ],
    )
    warnings = R.review(doc)
    assert any("text 'big' is set at 28" in w and "'title'" not in w for w in warnings)
    assert not any("'ok'" in w for w in warnings)


def test_a_kind_that_fires_often_is_described_for_a_few_and_listed_after_that() -> None:
    from kiro_crew.surfaces import canvas_review as R

    found = [R.Finding("text-size", 8, f"text {k} off", (f"t{k}",)) for k in range(5)]
    found.append(R.Finding("frames-overlap", 0, "frames overlap", ("a", "b")))
    out = R._report(found)
    assert out[0] == "frames overlap"
    assert out[1:4] == ["text 0 off", "text 1 off", "text 2 off"]
    assert out[4].startswith("2 more of the same kind") and "'t3'" in out[4] and "'t4'" in out[4]
    assert len(R._report(found * 6)) <= R.MAX_WARNINGS


def test_text_is_measured_with_the_editors_font_not_counted_in_characters() -> None:
    from kiro_crew.surfaces import canvas_metrics as M

    # Narrow letters take less room than wide ones, and bold more than regular.
    assert M.text_width("iiiiiiii", 13) < M.text_width("MMMMMMMM", 13)
    assert M.text_width("Substation", 13, bold=True) > M.text_width("Substation", 13)
    # Inline code is set wider than the text round it.
    assert M.text_width(M.mono("helm install"), 12) > M.text_width("helm install", 12)
    # Words stay whole, a word longer than the line is broken, a newline is a new line.
    assert M.wrap_count("a b c", 13, 400) == 1
    assert M.wrap_count("a\nb\nc", 13, 400) == 3
    assert M.wrap_count("word " * 40, 13, 200) > 3
    assert M.wrap_count("x" * 200, 13, 100) > 5


def test_a_pages_height_matches_what_the_editor_needs_for_its_text() -> None:
    # Heights the editor needed for these pages, measured in Chrome with the box set to
    # auto. A page may be a little taller than that but never shorter, or its last line
    # is cut off; "a little" is under 24 units.
    questions = (
        "## Open questions\n"
        "- Did the first EKS install confirm no Pod Identity mount in crew-hub?\n"
        "- Is `charts/kiro-crew` set to Public on ghcr yet?\n"
        "- Who bumps the chart when Kiro Crew moves past 0.14.0?"
    )
    short_version = (
        "## The short version\n"
        "- **Helm chart** = a recipe box for installing an app on Kubernetes.\n"
        "- This PR adds that recipe for Kiro Crew, plus a job that publishes it.\n"
        "- The Kiro console runs `helm install ... kiro-crew --version 0.1.0`. Without this "
        "chart, that fails.\n"
        "- One pod: a helper fetches the Crew's ID token; crew-hub uses it.\n"
        "- It is locked down: no outside door, token hidden from agent commands."
    )
    for text, width, measured in ((questions, 320, 157), (short_version, 320, 245)):
        height = D.page_size(text, width)[1]
        assert measured <= height < measured + 24, (height, measured)


def _page_at(pid: str, x: int, y: int) -> dict:
    return {
        "op": "add",
        "id": pid,
        "type": "page",
        "w": D.PAGE_W,
        "text": f"## {pid}\n- a point",
        "x": x,
        "y": y,
    }


def _clear(doc: dict) -> bool:
    boxes = [(n["x"], n["y"], n["width"], n["height"]) for n in doc["nodes"]]

    def holds(a: tuple, b: tuple) -> bool:
        return (
            a[0] <= b[0]
            and a[1] <= b[1]
            and a[0] + a[2] >= b[0] + b[2]
            and a[1] + a[3] >= b[1] + b[3]
        )

    return not any(
        a[0] < b[0] + b[2]
        and b[0] < a[0] + a[2]
        and a[1] < b[1] + b[3]
        and b[1] < a[1] + a[3]
        and not holds(a, b)
        and not holds(b, a)
        for i, a in enumerate(boxes)
        for b in boxes[i + 1 :]
    )


def test_a_shape_placed_on_another_is_pushed_clear_and_the_board_says_so() -> None:
    from kiro_crew.surfaces import canvas_settle as S

    base, _ = ops.apply(
        {"nodes": [], "edges": []}, [{"op": "mode", "mode": "diagram"}, _page_at("old", 0, 0)]
    )
    out, made = ops.apply(base, [_page_at("new", 40, 24)])
    before = {n["id"]: (n["x"], n["y"]) for n in out["nodes"]}
    fixed = S.settle(out, set(made))
    by = {n["id"]: n for n in out["nodes"]}
    assert (
        _clear(out)
        and len(fixed) == 1
        and "moved 'new'" in fixed[0]
        and "to clear 'old'" in fixed[0]
    )
    # Earlier work stays where it was; the new shape moved on the grid, past the gutter.
    assert (by["old"]["x"], by["old"]["y"]) == before["old"]
    assert (by["new"]["x"], by["new"]["y"]) != before["new"]
    assert by["new"]["x"] % 8 == 0 and by["new"]["y"] % 8 == 0


def test_a_push_that_would_shove_earlier_work_is_not_made() -> None:
    from kiro_crew.surfaces import canvas_settle as S

    base, _ = ops.apply(
        {"nodes": [], "edges": []},
        [{"op": "mode", "mode": "diagram"}, _page_at("a", 0, 0), _page_at("b", 360, 0)],
    )
    out, made = ops.apply(base, [_page_at("new", 40, 10)])
    # Clearing 'a' to the right runs into 'b', which was there first.
    positions = {n["id"]: (n["x"], n["y"]) for n in out["nodes"]}
    fixed = S.settle(out, set(made))
    after = {n["id"]: (n["x"], n["y"]) for n in out["nodes"]}
    # So the new shape goes another way, and the shapes that were there stay put.
    assert after["a"] == positions["a"] and after["b"] == positions["b"]
    assert len(fixed) == 1 and after["new"] != positions["new"] and _clear(out)


def test_overlaps_between_earlier_shapes_are_left_alone() -> None:
    from kiro_crew.surfaces import canvas_settle as S

    base, _ = ops.apply(
        {"nodes": [], "edges": []},
        [{"op": "mode", "mode": "diagram"}, _page_at("a", 0, 0), _page_at("b", 40, 20)],
    )
    out, made = ops.apply(base, [_page_at("far", 2000, 2000)])
    assert S.settle(out, set(made)) == []
    assert not _clear(out)


def test_a_frame_moves_with_what_it_holds_and_a_board_with_no_overlaps_is_untouched() -> None:
    from kiro_crew.surfaces import canvas_settle as S

    base, _ = ops.apply(
        {"nodes": [], "edges": []}, [{"op": "mode", "mode": "diagram"}, _page_at("old", 0, 0)]
    )
    out, made = ops.apply(
        base,
        [
            {"op": "add", "id": "n1", "type": "step", "text": "One", "x": 50, "y": 30},
            {"op": "frame", "id": "fig", "label": "Fig 1", "rows": [["n1"]], "place": "free"},
        ],
    )
    # Put the new frame over the old page's right half, then settle.
    by = {n["id"]: n for n in out["nodes"]}
    dx, dy = 200 - by["fig"]["x"], 30 - by["fig"]["y"]
    for nid in ("fig", "n1"):
        by[nid]["x"] += dx
        by[nid]["y"] += dy
    offset = by["n1"]["x"] - by["fig"]["x"], by["n1"]["y"] - by["fig"]["y"]
    fixed = S.settle(out, set(made))
    assert fixed and _clear(out)
    assert (by["n1"]["x"] - by["fig"]["x"], by["n1"]["y"] - by["fig"]["y"]) == offset
    assert S.settle(out, set(made)) == []


def test_a_new_section_placed_below_another_sits_at_the_board_gap() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []}, [*_sections(2), {"op": "arrange", "rows": [["s0", "s1"]]}]
    )
    before = {n["id"]: (n["x"], n["y"]) for n in doc["nodes"] if n["id"] in ("s0", "s1")}
    more = [
        {"op": "add", "id": "p9", "type": "page", "text": "## Later\n- a point"},
        {"op": "frame", "id": "s9", "label": "9 · Later", "rows": [["p9"]]},
        {"op": "arrange", "rows": [["s9"]], "place": "below s0"},
    ]
    out, _ = ops.apply(doc, more)
    by = {n["id"]: n for n in out["nodes"]}
    # The sections already there stay where they were.
    assert {i: (by[i]["x"], by[i]["y"]) for i in before} == before
    assert by["s9"]["x"] == by["s0"]["x"]
    assert by["s9"]["y"] - (by["s0"]["y"] + by["s0"]["height"]) <= 2 * D.BOARD_GAP


def test_a_table_frame_lines_each_row_up_across_its_columns() -> None:
    long_what = "## B · Functions\n" + "\n".join(f"- point {k}" for k in range(6))
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "aw", "type": "page", "text": "## A · Dashboard\n- one"},
            {"op": "add", "id": "bw", "type": "page", "text": long_what},
            {"op": "add", "id": "ag", "type": "page", "text": "### Good\n- quick"},
            {"op": "add", "id": "bg", "type": "page", "text": "### Good\n- native\n- scales"},
            {
                "op": "frame",
                "id": "opts",
                "label": "Options",
                "table": True,
                "rows": [["aw", "bw"], ["ag", "bg"]],
            },
        ],
    )
    by = _nodes(doc)
    # Each row shares its top and its height, so the cells read as one table.
    assert by["aw"]["y"] == by["bw"]["y"] and by["ag"]["y"] == by["bg"]["y"]
    assert by["aw"]["height"] == by["bw"]["height"]
    assert by["ag"]["height"] == by["bg"]["height"]
    # The second row starts under the first row's tallest cell, in both columns.
    assert by["ag"]["y"] >= by["bw"]["y"] + by["bw"]["height"]
    # Columns line up on the left.
    assert by["aw"]["x"] == by["ag"]["x"] and by["bw"]["x"] == by["bg"]["x"]


def test_a_frame_of_pages_widened_by_its_section_fills_with_its_pages() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "p1", "type": "page", "text": "## What\n- one"},
            {"op": "add", "id": "p2", "type": "page", "text": "## Risks\n- two"},
            {"op": "frame", "id": "opt", "label": "A · Dashboard", "rows": [["p1"], ["p2"]]},
            {"op": "add", "id": "wide", "type": "page", "w": 480 * 2, "text": "## Gap\n- x"},
            {"op": "frame", "id": "sec", "label": "Vercel", "rows": [["wide"], ["opt"]]},
        ],
    )
    by = _nodes(doc)
    opt = by["opt"]
    # The option frame took the section's column width, and its pages grew with it
    # instead of sitting centred in an empty band.
    for i in ("p1", "p2"):
        assert by[i]["x"] - opt["x"] <= D.FRAME_PAD + 1
        assert (opt["x"] + opt["width"]) - (by[i]["x"] + by[i]["width"]) <= D.FRAME_PAD + 1


def test_rows_of_panels_pack_from_the_left_instead_of_sharing_columns() -> None:
    week = "## This week · Dec 8-12\n- [ ] Pick a budget (me)"
    wide = "## Budget\n| Item | Planned | Spent |\n|---|---|---|\n| Gifts | $500 | $0 |"
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            *[{"op": "add", "id": f"w{k}", "type": "page", "text": week} for k in range(4)],
            {"op": "add", "id": "track", "type": "page", "w": 1500, "text": wide},
            {
                "op": "arrange",
                "rows": [["w0", "w1"], ["w2", "w3"], ["track"]],
            },
        ],
    )
    by = _nodes(doc)
    # Every row starts at the same left edge, and a row's panels sit one gap apart,
    # rather than each being centred in a column as wide as the wide page under it.
    assert by["w0"]["x"] == by["w2"]["x"] == by["track"]["x"]
    gap = by["w1"]["x"] - (by["w0"]["x"] + by["w0"]["width"])
    assert 0 < gap <= D.BOARD_GAP
    assert by["w0"]["y"] == by["w1"]["y"]
    assert by["w2"]["y"] >= by["w0"]["y"] + by["w0"]["height"]


def test_a_grid_of_nodes_keeps_one_width_per_column() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "step", "text": "A"},
            {"op": "add", "id": "b", "type": "step", "text": "A much longer step name"},
            {"op": "add", "id": "c", "type": "step", "text": "C"},
            {"op": "arrange", "rows": [["a"], ["b"], ["c"]]},
        ],
    )
    by = _nodes(doc)
    # Nodes stay centred in their column, so a line from one to the next runs straight.
    centres = {by[i]["x"] + by[i]["width"] / 2 for i in ("a", "b", "c")}
    assert max(centres) - min(centres) <= D.STEP


def test_a_row_of_option_cards_shares_one_height() -> None:
    short = "## A · SVG\nOne element per shape.\n### Good\n- Easy\n### Risks\n- Slow"
    long = (
        "## B · Canvas 2D\nOne bitmap.\n### Good\n- Fast\n- Full control\n- Sharp\n"
        "### Risks\n- You build clicks\n- You build focus"
    )
    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "mode", "mode": "diagram"},
            {"op": "add", "id": "a", "type": "page", "text": short},
            {"op": "add", "id": "b", "type": "page", "text": long},
            {"op": "add", "id": "n", "type": "step", "text": "A step"},
            {"op": "add", "id": "m", "type": "step", "text": "Another"},
            {"op": "arrange", "rows": [["a", "b"]]},
            {"op": "arrange", "rows": [["n", "m"]], "place": "below a"},
        ],
    )
    by = _nodes(doc)
    assert by["a"]["height"] == by["b"]["height"] and by["a"]["y"] == by["b"]["y"]
    # Nodes keep their own sizes: a diagram board's node size.
    assert by["n"]["height"] == by["m"]["height"] == D.board_node_size("A step")[1]
