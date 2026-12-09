"""A Diagram-mode figure written as a Mermaid flowchart."""

from __future__ import annotations

import pytest

from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_mermaid as M
from kiro_crew.surfaces import canvas_ops as ops

TYPES = frozenset(D.NODE_TYPES)


def _nodes(doc: dict) -> dict:
    return {n["id"]: n for n in doc["nodes"]}


def _inside(a: dict, b: dict) -> bool:
    return (
        b["x"] <= a["x"]
        and b["y"] <= a["y"]
        and a["x"] + a["width"] <= b["x"] + b["width"]
        and a["y"] + a["height"] <= b["y"] + b["height"]
    )


def test_parse_reads_shapes_chains_groups_and_classes() -> None:
    flow = M.parse(
        "flowchart LR\n"
        "  a[Editor] --> b{Checks pass?} -->|yes| c[(Store)]\n"
        "  b -. no .-> d((Stop))\n"
        "  e & f --> a\n"
        "  q[Jobs]:::queue\n"
        "  subgraph srv [Server]\n    b\n    c\n  end\n"
        "  %% a comment\n  classDef x fill:#fff\n",
        TYPES,
    )
    assert flow.direction == "LR"
    assert {n.id: n.type for n in flow.nodes.values()} == {
        "a": "step",
        "b": "decision",
        "c": "database",
        "d": "start",
        "e": "step",
        "f": "step",
        "q": "queue",
    }
    assert flow.nodes["a"].text == "Editor" and flow.nodes["b"].text == "Checks pass?"
    pairs = {(ln.source, ln.target, ln.dashed, ln.text) for ln in flow.lines}
    assert ("b", "c", False, "yes") in pairs and ("b", "d", True, "no") in pairs
    assert ("e", "a", False, "") in pairs and ("f", "a", False, "") in pairs
    assert flow.groups["srv"].label == "Server"
    assert flow.nodes["b"].group == "srv" and flow.nodes["a"].group is None


@pytest.mark.parametrize(
    "source, reason",
    [
        ("sequenceDiagram\n A->>B: hi", "only flowcharts"),
        ("flowchart LR\n subgraph s\n a --> b", "has no 'end'"),
        ("flowchart LR\n a[open", "no closing"),
        ("flowchart XY\n a --> b", "direction"),
    ],
)
def test_parse_refuses_what_it_cannot_draw(source: str, reason: str) -> None:
    with pytest.raises(M.MermaidError, match=reason):
        M.parse(source, TYPES)


def test_a_mermaid_figure_is_drawn_as_nodes_lines_and_a_frame() -> None:
    source = "flowchart LR\n a[Editor] --> b[POST /assets] --> c{Valid?}\n c --> d[(Store)]"
    doc, made = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "fig1", "label": "Fig 1 · Upload", "source": source}],
    )
    by = _nodes(doc)
    fig = by["fig1"]
    assert fig["shape"] == "section" and fig["titleInside"] is True
    ids = ["fig1-a", "fig1-b", "fig1-c", "fig1-d"]
    for i in ids:
        assert by[i]["nodeType"] and _inside(by[i], fig)
    assert by["fig1-c"]["nodeType"] == "decision" and by["fig1-d"]["nodeType"] == "database"
    # A left-to-right chain runs left to right.
    xs = [by[i]["x"] for i in ids]
    assert xs == sorted(xs)
    assert {(e["fromNode"], e["toNode"]) for e in doc["edges"]} == {
        ("fig1-a", "fig1-b"),
        ("fig1-b", "fig1-c"),
        ("fig1-c", "fig1-d"),
    }
    # Shapes do not overlap.
    boxes = [by[i] for i in ids]
    for k, a in enumerate(boxes):
        for b in boxes[k + 1 :]:
            assert (
                a["x"] + a["width"] <= b["x"]
                or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"]
                or b["y"] + b["height"] <= a["y"]
            )


def test_a_subgraph_is_a_frame_inside_the_figure() -> None:
    source = "flowchart TB\n u[User] --> w\n subgraph srv [Server]\n  w[Web] --> db[(DB)]\n end"
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": source}],
    )
    by = _nodes(doc)
    srv = by["f-srv"]
    assert srv["shape"] == "section" and _inside(srv, by["f"])
    assert _inside(by["f-w"], srv) and _inside(by["f-db"], srv)
    assert not _inside(by["f-u"], srv)


def test_a_mermaid_figure_can_go_in_a_section_and_be_arranged() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [
            {"op": "mermaid", "id": "fig", "label": "Fig 1", "source": "flowchart LR\n a --> b"},
            {"op": "add", "id": "why", "type": "page", "text": "## Why\n- a point"},
            {"op": "frame", "id": "s1", "label": "1 · Part", "rows": [["fig", "why"]]},
            {"op": "arrange", "rows": [["s1"]]},
        ],
    )
    by = _nodes(doc)
    assert _inside(by["fig"], by["s1"]) and _inside(by["fig-a"], by["fig"])


def test_mermaid_is_only_in_diagram_mode_and_errors_name_the_problem() -> None:
    with pytest.raises(ops.CanvasOpError, match="diagram mode"):
        ops.apply(
            {"nodes": [], "edges": []},
            [{"op": "mermaid", "id": "f", "source": "flowchart LR\n a --> b"}],
        )
    with pytest.raises(ops.CanvasOpError, match="mermaid: the board draws flowchart"):
        ops.apply(
            {"nodes": [], "edges": [], "mode": "diagram"},
            [{"op": "mermaid", "id": "f", "source": "pie\n 'a': 1"}],
        )


def test_the_diagram_briefs_offer_mermaid_figures() -> None:
    for mode in ("thinking", "diagram"):
        text = briefs.brief_for("canvas", "s", mode)
        assert '"op":"mermaid"' in text and "flowchart TB" in text
        # A plain chain is drawn from nodes: the brief never shows one as Mermaid.
        assert "flowchart LR" not in text and "draw it from nodes" in text


def test_sending_a_figure_again_redraws_it_in_place() -> None:
    first = "flowchart LR\n a[One] --> b[Two] --> c[Three]"
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": first}],
    )
    spot = (_nodes(doc)["f"]["x"], _nodes(doc)["f"]["y"])
    second = "flowchart LR\n a[One] --> b[Two]\n a --> d[Four]"
    out, _ = ops.apply(doc, [{"op": "mermaid", "id": "f", "label": "Fig", "source": second}])
    by = _nodes(out)
    assert (by["f"]["x"], by["f"]["y"]) == spot and by["f"]["mermaid"] == second
    assert "f-c" not in by and "f-d" in by
    assert {(e["fromNode"], e["toNode"]) for e in out["edges"]} == {("f-a", "f-b"), ("f-a", "f-d")}


def test_an_id_used_by_something_else_is_still_refused() -> None:
    with pytest.raises(ops.CanvasOpError, match="already used"):
        ops.apply(
            {"nodes": [], "edges": [], "mode": "diagram"},
            [
                {"op": "add", "id": "f", "type": "step", "text": "x"},
                {"op": "mermaid", "id": "f", "source": "flowchart LR\n a --> b"},
            ],
        )


def test_the_review_trusts_a_mermaid_figures_lines() -> None:
    from kiro_crew.surfaces import canvas_review as R

    source = (
        "flowchart LR\n w[Worker] --> pg[(Postgres)]\n w --> s3[S3]:::storage\n"
        " subgraph data [Data]\n  pg\n  s3\n end"
    )
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": source}],
    )
    assert not any("runs through" in w for w in R.review(doc))


def test_a_line_carries_a_label_that_text_can_change() -> None:
    doc, made = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [
            {"op": "add", "id": "a", "type": "decision", "text": "Ok?"},
            {"op": "add", "id": "b", "type": "step", "text": "Go"},
            {"op": "connect", "id": "l1", "from": "a", "to": "b", "label": " yes "},
        ],
    )
    assert doc["edges"][0]["label"] == "yes"
    out, _ = ops.apply(doc, [{"op": "text", "id": "l1", "text": "no"}])
    assert out["edges"][0]["label"] == "no"
    out, _ = ops.apply(out, [{"op": "text", "id": "l1", "text": ""}])
    assert "label" not in out["edges"][0]
    with pytest.raises(ops.CanvasOpError, match="at most 120"):
        ops.apply(doc, [{"op": "connect", "from": "a", "to": "b", "label": "x" * 121}])


def test_mermaid_line_text_becomes_labels_with_room_for_them() -> None:
    source = "flowchart LR\n c{Valid?} -->|yes, store it now| s[(Store)]\n c -- no --> r[Refuse]"
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": source}],
    )
    labels = {(e["fromNode"], e["toNode"]): e.get("label") for e in doc["edges"]}
    assert labels == {("f-c", "f-s"): "yes, store it now", ("f-c", "f-r"): "no"}
    by = _nodes(doc)
    gap = min(by["f-s"]["x"], by["f-r"]["x"]) - (by["f-c"]["x"] + by["f-c"]["width"])
    assert gap >= len("yes, store it now") * 11 * 0.6 + 12


def test_the_summary_names_each_line_and_its_label() -> None:
    from kiro_crew.surfaces import canvas_summary as cs

    doc, _ = ops.apply(
        {"nodes": [], "edges": []},
        [
            {"op": "add", "id": "a", "x": 0, "y": 0, "text": "A"},
            {"op": "add", "id": "b", "x": 400, "y": 0, "text": "B"},
            {"op": "connect", "id": "l1", "from": "a", "to": "b", "label": "calls"},
        ],
    )
    assert 'l1:a->b "calls"' in cs.summarize(doc)


def test_a_line_that_would_cross_a_node_goes_round_the_flow() -> None:
    source = (
        "flowchart LR\n api[API] -->|on miss| db[(Database)] -->|write back| c[Cache]\n"
        " api -->|read| c"
    )
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": source}],
    )
    by = _nodes(doc)
    skip = next(e for e in doc["edges"] if e.get("label") == "read")
    assert (skip["fromSide"], skip["toSide"]) == ("top", "top")
    # Room is left above the row for it, inside the figure.
    assert by["f-api"]["y"] - by["f"]["y"] >= 40 + 40
    near = [e for e in doc["edges"] if e.get("label") != "read"]
    assert all(e.get("fromSide") != "top" for e in near)


def test_a_frame_leaves_room_for_the_labels_of_its_lines() -> None:
    doc, _ = ops.apply(
        {"nodes": [], "edges": [], "mode": "diagram"},
        [
            {"op": "add", "id": "a", "type": "client", "text": "Client"},
            {"op": "add", "id": "b", "type": "service", "text": "Server"},
            {"op": "connect", "from": "a", "to": "b", "label": "HTTPS and a token"},
            {"op": "frame", "id": "f", "label": "Fig", "rows": [["a", "b"]]},
        ],
    )
    by = _nodes(doc)
    gap = by["b"]["x"] - (by["a"]["x"] + by["a"]["width"])
    assert gap >= len("HTTPS and a token") * 11 * 0.6 + 12
