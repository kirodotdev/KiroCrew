"""Mermaid sequence, gantt and event-model figures, and the free lines they use."""

from __future__ import annotations

import pytest

from kiro_crew.surfaces import canvas_ops as ops

BOARD = {"nodes": [], "edges": [], "mode": "diagram"}


def _nodes(doc: dict) -> dict:
    return {n["id"]: n for n in doc["nodes"]}


def _free(doc: dict) -> list[dict]:
    return doc.get("freeLines", [])


def _inside(a: dict, b: dict) -> bool:
    return (
        b["x"] <= a["x"]
        and b["y"] <= a["y"]
        and a["x"] + a["width"] <= b["x"] + b["width"]
        and a["y"] + a["height"] <= b["y"] + b["height"]
    )


def _figure(source: str, fid: str = "f") -> dict:
    doc, _ = ops.apply(BOARD, [{"op": "mermaid", "id": fid, "label": "Fig", "source": source}])
    return doc


def test_a_line_between_two_points_is_a_free_line() -> None:
    doc, made = ops.apply(
        BOARD,
        [
            {
                "op": "connect",
                "id": "g",
                "from_point": {"x": 0, "y": 0},
                "to_point": {"x": 0, "y": 200},
                "arrows": "none",
                "color": "silver",
                "label": "axis",
            }
        ],
    )
    (line,) = _free(doc)
    assert made == ["g"] and line["fromPoint"] == {"x": 0, "y": 0}
    assert (line["fromEnd"], line["toEnd"], line["swatch"], line["label"]) == (
        "none",
        "none",
        "silver",
        "axis",
    )
    with pytest.raises(ops.CanvasOpError, match="two different points"):
        ops.apply(
            BOARD, [{"op": "connect", "from_point": {"x": 1, "y": 1}, "to_point": {"x": 1, "y": 1}}]
        )
    with pytest.raises(ops.CanvasOpError, match="arrows must be one of"):
        ops.apply(
            BOARD,
            [
                {
                    "op": "connect",
                    "from_point": {"x": 1, "y": 1},
                    "to_point": {"x": 2, "y": 1},
                    "arrows": "x",
                }
            ],
        )


def test_a_free_line_moves_with_the_section_round_it() -> None:
    doc = _figure("sequenceDiagram\n A->>B: hi")
    before = [dict(ln["fromPoint"]) for ln in _free(doc)]
    out, _ = ops.apply(
        doc,
        [
            {"op": "add", "id": "p", "type": "page", "text": "## Why\n- a point"},
            {"op": "frame", "id": "s1", "label": "1 · Part", "rows": [["f", "p"]]},
            {"op": "arrange", "rows": [["s1"]], "place": "below p"},
        ],
    )
    fig = _nodes(out)["f"]
    for ln, old in zip(_free(out), before):
        p = ln["fromPoint"]
        assert fig["x"] <= p["x"] <= fig["x"] + fig["width"]
        assert fig["y"] <= p["y"] <= fig["y"] + fig["height"]
    assert any(ln["fromPoint"] != old for ln, old in zip(_free(out), before))


def test_a_sequence_has_participants_lifelines_and_a_row_per_message() -> None:
    doc = _figure(
        "sequenceDiagram\n participant A as Alice\n actor J as John\n"
        " A->>+J: Hello John\n J-->>-A: Hi Alice\n Note right of J: thinks\n"
        " loop Every minute\n  A->>J: Ping\n end"
    )
    by = _nodes(doc)
    alice, john = by["f-p-A"], by["f-p-J"]
    assert alice["text"] == "Alice" and john["nodeType"] == "user" and alice["y"] == john["y"]
    assert alice["x"] < john["x"]
    msgs = [ln for ln in _free(doc) if ln.get("label")]
    assert [m["label"] for m in msgs] == ["Hello John", "Hi Alice", "Ping"]
    ys = [m["fromPoint"]["y"] for m in msgs]
    assert ys == sorted(ys) and len(set(ys)) == 3
    assert msgs[1].get("dashed") is True and "dashed" not in msgs[0]
    # Lifelines run down from each participant, with no arrowheads.
    life = [ln for ln in _free(doc) if ln["fromPoint"]["x"] == ln["toPoint"]["x"]]
    assert life and all(ln["toEnd"] == "none" and ln.get("faint") is True for ln in life)
    # The activation, the note and the loop's frame are there, inside the figure.
    assert any(n["id"].startswith("f-a") for n in doc["nodes"])
    note = next(n for n in doc["nodes"] if n.get("nodeType") == "note")
    loop = next(n for n in doc["nodes"] if n.get("label", "").startswith("loop"))
    assert _inside(note, by["f"]) and _inside(loop, by["f"])


def test_a_gantt_sets_tasks_on_a_time_axis_in_their_lanes() -> None:
    doc = _figure(
        "gantt\n dateFormat YYYY-MM-DD\n section Planning\n"
        " Research :done, r, 2024-03-01, 10d\n Requirements :after r, 7d\n"
        " section Build\n Prototype :active, p, 2024-03-18, 14d\n Release :milestone, 2024-04-08, 0d"
    )
    by = _nodes(doc)
    research = next(n for n in doc["nodes"] if n.get("text") == "Research")
    reqs = next(n for n in doc["nodes"] if n.get("text") == "Requirements")
    proto = next(n for n in doc["nodes"] if n.get("text") == "Prototype")
    # A task after another starts where it ends; a longer task is a longer bar.
    assert reqs["x"] == pytest.approx(research["x"] + research["width"], abs=1)
    assert proto["width"] > reqs["width"]
    assert research["swatch"] == "smoke" and proto["swatch"] == "sky"
    lanes = [n for n in doc["nodes"] if n.get("label") in ("Planning", "Build")]
    assert len(lanes) == 2 and _inside(research, lanes[0]) and _inside(proto, lanes[1])
    assert any(n.get("shape") == "diamond" for n in doc["nodes"])
    assert _inside(lanes[1], by["f"])
    assert any(n.get("text") == "2024-03-01" for n in doc["nodes"])


@pytest.mark.parametrize(
    "source, reason",
    [
        ("gantt\n dateFormat DD-MM-YYYY\n a :2024-01-01, 1d", "only 'dateFormat YYYY-MM-DD'"),
        ("gantt\n a :after x, 2d", "names no task"),
        ("gantt\n a :3d", "first task needs a start"),
        ("sequenceDiagram\n A->>B: x\n end", "'end' with nothing open"),
        ("eventmodeling\n tf 01 zz Thing", "kind is one of"),
    ],
)
def test_figures_refuse_what_they_cannot_read(source: str, reason: str) -> None:
    with pytest.raises(ops.CanvasOpError, match=reason):
        _figure(source)


def test_an_event_model_sets_frames_in_lanes_left_to_right() -> None:
    doc = _figure(
        "eventmodeling\n tf 01 ui ShopUI\n tf 02 cmd AddItemToCart\n tf 03 evt ItemAdded\n"
        " tf 04 rmo CartView ->> 03\n tf 05 ui CheckoutUI"
    )
    by = _nodes(doc)
    ids = ["f-tf01", "f-tf02", "f-tf03", "f-tf04", "f-tf05"]
    xs = [by[i]["x"] for i in ids]
    assert xs == sorted(xs)
    assert by["f-tf01"]["y"] < by["f-tf02"]["y"] < by["f-tf03"]["y"]
    assert by["f-tf04"]["y"] == by["f-tf02"]["y"]
    pairs = {(e["fromNode"], e["toNode"]) for e in doc["edges"]}
    assert ("f-tf03", "f-tf04") in pairs and ("f-tf04", "f-tf05") in pairs
    # One frame per column, the lanes named in the margin and split by faint lines.
    assert all(b - a >= by["f-tf01"]["width"] for a, b in zip(xs, xs[1:]))
    label = next(n for n in doc["nodes"] if n.get("text") == "Events")
    assert label["x"] + label["width"] < xs[0]
    assert not any(n.get("type") == "group" and n.get("label") == "Events" for n in doc["nodes"])
    dividers = [ln for ln in _free(doc) if ln["fromPoint"]["y"] == ln["toPoint"]["y"]]
    assert len(dividers) == 2 and all(ln.get("faint") is True for ln in dividers)
    # Every line leaves its frame on the right.
    assert all(e.get("fromSide") == "right" for e in doc["edges"])


def test_redrawing_a_sequence_takes_its_free_lines_with_it() -> None:
    doc = _figure("sequenceDiagram\n A->>B: one\n B->>A: two")
    count = len(_free(doc))
    out, _ = ops.apply(
        doc,
        [{"op": "mermaid", "id": "f", "label": "Fig", "source": "sequenceDiagram\n A->>B: one"}],
    )
    assert len(_free(out)) < count
    assert [ln.get("label") for ln in _free(out) if ln.get("label")] == ["one"]


def test_a_long_chain_folds_into_rows_of_four_read_left_to_right() -> None:
    doc = _figure(
        "flowchart LR\n a[One] --> b[Two] --> c[Three] --> d[Four] --> e[Five] --> f[Six]"
    )
    by = _nodes(doc)
    row1 = [by[f"f-{k}"] for k in "abcd"]
    row2 = [by[f"f-{k}"] for k in "ef"]
    # Four steps across, then the next row starts again at the left, under the first.
    assert len({n["y"] for n in row1}) == 1 and len({n["y"] for n in row2}) == 1
    assert [n["x"] for n in row1] == sorted(n["x"] for n in row1)
    assert row2[0]["x"] == row1[0]["x"] and row2[1]["x"] == row1[1]["x"]
    assert row2[0]["y"] > row1[0]["y"] + row1[0]["height"]
    # The line from the end of one row to the start of the next goes down between them.
    drop = next(e for e in doc["edges"] if (e["fromNode"], e["toNode"]) == ("f-d", "f-e"))
    assert (drop.get("fromSide"), drop.get("toSide")) == ("bottom", "top")


def test_a_chain_of_four_stays_one_row() -> None:
    doc = _figure("flowchart LR\n a[One] --> b[Two] --> c[Three] --> d[Four]")
    by = _nodes(doc)
    assert len({by[f"f-{k}"]["y"] for k in "abcd"}) == 1


def test_a_loop_reads_from_its_start_node() -> None:
    doc = _figure(
        "flowchart LR\n user((Person)) --> keys[Mouse and keys] --> tools[Tools]\n"
        " tools --> store[(Shapes list)] --> view[Draw on screen]\n"
        " cam[Pan and zoom] --> view\n view --> user"
    )
    by = _nodes(doc)

    # The start node is in the first column (beside the other source, Pan and zoom),
    # ahead of everything the loop leads to.
    def centre(i: str) -> float:
        return by[i]["x"] + by[i]["width"] / 2

    assert abs(centre("f-user") - centre("f-cam")) <= 1
    assert centre("f-user") < centre("f-keys") < centre("f-tools") < centre("f-store")
