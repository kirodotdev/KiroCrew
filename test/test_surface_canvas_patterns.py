"""Patterns: sections marked as examples, read back for the conductor and copied by steps."""

from __future__ import annotations

import copy
import json

import pytest

from kiro_crew.surfaces import canvas_ops as ops
from kiro_crew.surfaces import canvas_patterns as P
from kiro_crew.surfaces import canvas_summary as cs

ISSUES = {
    "op": "container",
    "id": "ex",
    "arrange": "sequence",
    "direction": "down",
    "arrows": False,
    "children": [
        {"role": "title", "text": "Example issues"},
        {"role": "rule"},
        {
            "arrange": "grid",
            "children": [
                {
                    "heading": "Windows",
                    "badge": "1",
                    "note": "Launchers",
                    "children": [{"text": "#1 venv rebuild", "stamp": "🔥"}, "#2 cmd args"],
                },
                {"heading": "Chat", "badge": "2", "children": ["#3 jitter"]},
            ],
        },
    ],
}


def _nodes(doc: dict) -> dict[str, dict]:
    return {n["id"]: n for n in doc["nodes"]}


def _frame(doc: dict, name: str, description: str, ids: list[str] | None = None) -> dict:
    """*doc* with a pattern section round the shapes *ids* (all shapes by default)."""
    inner = [n for n in doc["nodes"] if ids is None or n["id"] in ids]
    x0 = min(n["x"] for n in inner) - 48
    y0 = min(n["y"] for n in inner) - 72
    x1 = max(n["x"] + n["width"] for n in inner) + 48
    y1 = max(n["y"] + n["height"] for n in inner) + 48
    out, _ = ops.apply(
        doc,
        [
            {
                "op": "add",
                "id": "pat",
                "kind": "section",
                "x": x0,
                "y": y0,
                "w": x1 - x0,
                "h": y1 - y0,
            }
        ],
    )
    _nodes(out)["pat"]["pattern"] = {"name": name, "description": description}
    return out


def _laid_out_pattern() -> dict:
    doc, _ = ops.apply(ops.parse(""), [copy.deepcopy(ISSUES)])
    return _frame(doc, "issue-board", "Issues by area, hot ones stamped")


def test_the_summary_lists_patterns_and_leaves_their_contents_out() -> None:
    doc = _laid_out_pattern()
    text = cs.summarize(doc)
    assert (
        "patterns\n  issue-board  Issues by area, hot ones stamped (laid out, follow the thinking)"
        in text
    )
    assert "Example issues" not in text and "container ex" not in text


def test_a_laid_out_pattern_reads_back_as_the_steps_that_draw_it() -> None:
    doc = _laid_out_pattern()
    found = P.detail(doc, "issue-board")
    assert found is not None and len(found["steps"]) == 1
    step = found["steps"][0]
    assert step["arrange"] == "sequence" and step["arrows"] is False
    title, rule, grid = step["children"]
    assert title == {"role": "title", "text": "Example issues"} and rule == {"role": "rule"}
    win, chat = grid["children"]
    assert (win["heading"], win["badge"], win["note"]) == ("Windows", "1", "Launchers")
    assert win["children"] == [{"text": "#1 venv rebuild", "stamp": "🔥"}, "#2 cmd args"]
    assert chat["children"] == ["#3 jitter"]
    # Sent again with new content, the steps draw the same structure elsewhere on the board.
    step["children"][0]["text"] = "My issues"
    out, _ = ops.apply(doc, [{**step, "id": "mine", "place": "below pat"}])
    texts = [n.get("text") for n in out["nodes"]]
    assert "My issues" in texts and texts.count("Windows") == 2
    assert "container mine sequence down, fits layout" in cs.summarize(out)


def test_a_drawn_pattern_is_copied_with_new_text_and_its_lines() -> None:
    doc, _ = ops.apply(
        ops.parse(""),
        [
            {"op": "add", "id": "q", "kind": "diamond", "x": 0, "y": 0, "text": "Ship?"},
            {"op": "add", "id": "y", "kind": "ellipse", "x": 288, "y": 0, "text": "Yes"},
            {"op": "connect", "from": "q", "to": "y"},
        ],
    )
    doc = _frame(doc, "decision", "One question and its answer")
    found = P.detail(doc, "decision")
    assert found is not None and "steps" not in found
    assert {s["id"] for s in found["shapes"]} == {"q", "y"}
    out, made = ops.apply(
        doc, [{"op": "pattern", "name": "decision", "place": "below pat", "text": {"q": "Merge?"}}]
    )
    nodes = _nodes(out)
    copies = [nodes[i] for i in made if i in nodes]
    assert sorted(n["text"] for n in copies) == ["Merge?", "Yes"]
    assert all("layout" not in n and "pattern" not in n for n in copies)
    new_lines = [e for e in out["edges"] if e["id"] in made]
    assert len(new_lines) == 1 and {new_lines[0]["fromNode"], new_lines[0]["toNode"]} == {
        n["id"] for n in copies
    }
    with pytest.raises(ops.CanvasOpError, match="has no shape 'nope'"):
        ops.apply(doc, [{"op": "pattern", "name": "decision", "text": {"nope": "x"}}])
    with pytest.raises(ops.CanvasOpError, match="no pattern 'missing'"):
        ops.apply(doc, [{"op": "pattern", "name": "missing"}])


def test_agents_may_not_change_a_pattern() -> None:
    doc = _laid_out_pattern()
    card = next(n for n in doc["nodes"] if n.get("text") == "#2 cmd args")
    for step in (
        {"op": "text", "id": card["id"], "text": "x"},
        {"op": "move", "id": card["id"], "x": 0},
        {"op": "delete", "id": "pat"},
        {"op": "add", "x": card["x"], "y": card["y"], "text": "inside"},
    ):
        with pytest.raises(ops.CanvasOpError, match="protected section"):
            ops.apply(doc, [step])


def test_a_pattern_needs_a_well_formed_name() -> None:
    doc = _laid_out_pattern()
    _nodes(doc)["pat"]["pattern"] = {"name": "Not A Name"}
    assert P.sections(doc["nodes"]) == []
    assert "patterns" not in cs.summarize(doc)
    json.dumps(P.listing(doc))


def test_a_text_box_reads_back_in_the_colour_it_shows_not_its_swatch() -> None:
    # The editor writes a swatch on a text box, but draws its text in its ink.
    doc, _ = ops.apply(ops.parse(""), [{"op": "add", "id": "t", "kind": "text", "x": 0, "y": 0}])
    _nodes(doc)["t"]["swatch"] = "smoke"
    assert cs.shapes_in_full(doc, ["t"])[0]["color"] == "black"
    assert '"" (black)' in cs.summarize(doc)
    _nodes(doc)["t"]["ink"] = "violet"
    assert cs.shapes_in_full(doc, ["t"])[0]["color"] == "violet"


def test_a_pattern_is_found_by_its_section_title_too() -> None:
    doc = _laid_out_pattern()
    _nodes(doc)["pat"]["label"] = "Pattern A"
    assert P.find(doc, "Pattern A") is P.find(doc, "issue-board") is not None


def test_the_summary_gives_each_pattern_a_style_line() -> None:
    doc = _laid_out_pattern()
    text = cs.summarize(doc)
    line = next(ln for ln in text.splitlines() if ln.strip().startswith("style"))
    # Its groups' cards take their sections' hues, which the style line names.
    assert "fills" in line and "sizes 64" in line and "shapes" in line
    assert "blue" in line and "green" in line


def test_a_drawn_pattern_is_placed_at_x_and_y() -> None:
    doc, _ = ops.apply(
        ops.parse(""), [{"op": "add", "id": "q", "kind": "rect", "x": 0, "y": 0, "text": "Step"}]
    )
    doc = _frame(doc, "step", "A step")
    found = P.detail(doc, "step")
    assert found is not None and found["size"] == {"w": 220, "h": 130}
    out, made = ops.apply(doc, [{"op": "pattern", "name": "step", "x": 2400, "y": 96}])
    copy_ = _nodes(out)[made[0]]
    assert (copy_["x"], copy_["y"]) == (2400, 96)
    with pytest.raises(ops.CanvasOpError, match="both x and y"):
        ops.apply(doc, [{"op": "pattern", "name": "step", "x": 0}])


def _options_pattern(mode: str | None = None) -> dict:
    """A drawn 'thinking of options' pattern: a start, three options, one detail, a note."""
    doc, _ = ops.apply(
        ops.parse(""),
        [
            {
                "op": "add",
                "id": "st",
                "kind": "rect",
                "x": 0,
                "y": 96,
                "w": 240,
                "h": 48,
                "text": "start",
                "color": "black",
            },
            {
                "op": "add",
                "id": "o1",
                "kind": "rect",
                "x": 336,
                "y": 0,
                "w": 240,
                "h": 48,
                "text": "option",
                "color": "dark",
            },
            {
                "op": "add",
                "id": "o2",
                "kind": "rect",
                "x": 336,
                "y": 192,
                "w": 240,
                "h": 48,
                "text": "option",
                "color": "dark",
            },
            {
                "op": "add",
                "id": "o3",
                "kind": "rect",
                "x": 672,
                "y": 192,
                "w": 240,
                "h": 48,
                "text": "option",
                "color": "dark",
            },
            {
                "op": "add",
                "id": "dt",
                "kind": "text",
                "x": 336,
                "y": 264,
                "w": 240,
                "h": 96,
                "text": "Lorem ipsum dolor sit amet, consectetur",
            },
            {
                "op": "add",
                "id": "nt",
                "kind": "sticky",
                "x": 0,
                "y": 336,
                "text": "by the way, here is a note if I have more to say",
            },
            {"op": "connect", "id": "l1", "from": "st", "to": "o1"},
            {"op": "connect", "id": "l2", "from": "st", "to": "o2"},
            {"op": "connect", "id": "l3", "from": "o2", "to": "o3"},
            {"op": "connect", "id": "l4", "from": "nt", "to": "dt", "line": "straight"},
        ],
    )
    _nodes(doc)["st"]["border"] = "none"
    doc = _frame(doc, "options", "Thinking through options")
    if mode:
        _nodes(doc)["pat"]["pattern"]["mode"] = mode
    return doc


def test_a_drawn_pattern_reads_back_as_parts_and_connections() -> None:
    found = P.detail(_options_pattern(), "options")
    assert found is not None and found["mode"] == "follow"
    parts = {p["part"]: p for p in found["parts"]}
    assert set(parts) == {"start", "option", "detail", "note"}
    assert parts["option"]["count"] == 3 and parts["detail"]["under"] == "option"
    assert parts["start"]["like"] == "st" and "no outline" in parts["start"]["look"]
    links = {(c["from"], c["to"]): c for c in found["connections"]}
    assert links[("start", "option")]["count"] == 2 and ("option", "option") in links
    assert "straight" in links[("note", "detail")]["look"]
    assert found["runs"] == "left to right"
    assert "follow the thinking" in cs.summarize(_options_pattern())


def test_cards_drawn_like_a_part_take_its_look_with_any_count() -> None:
    doc = _options_pattern()
    opt = lambda t, **kw: {"text": t, "like": "o1", **kw}  # noqa: E731
    step = {
        "op": "container",
        "id": "go",
        "arrange": "tree",
        "direction": "right",
        "lines_like": "l1",
        "place": "below pat",
        "children": [
            {
                "text": "Go?",
                "like": "st",
                "children": [
                    opt("Not now", caption={"text": "Wait for the fall", "like": "dt"}),
                    opt("Day trip"),
                    opt("Weekend", children=[opt("Canmore"), opt("Banff")]),
                ],
            }
        ],
    }
    out, _ = ops.apply(doc, [step])
    nodes = _nodes(out)
    root = nodes["go-1"]
    assert (root["shape"], root["swatch"], root["border"]) == ("rect", "black", "none")
    options = [n for n in out["nodes"] if n.get("layout", {}).get("like") == "o1"]
    assert len(options) == 5 and all(n["swatch"] == "dark" for n in options)
    cap = next(n for n in out["nodes"] if n.get("layout", {}).get("label") == "caption")
    host = nodes[cap["layout"]["on"]]
    assert cap["text"] == "Wait for the fall" and cap["y"] > host["y"] + host["height"] - 1
    lines = [e for e in out["edges"] if e.get("layout", {}).get("in") == "go"]
    assert lines and all((e["fromSide"], e["toSide"]) == ("right", "left") for e in lines)
    assert "container go tree right, fits layout" in cs.summarize(out)


def test_add_and_connect_take_like() -> None:
    doc = _options_pattern()
    out, _ = ops.apply(
        doc,
        [
            {"op": "add", "id": "n2", "like": "nt", "text": "aside", "place": "below pat"},
            {"op": "add", "id": "d2", "like": "dt", "text": "more", "place": "under n2"},
            {"op": "connect", "from": "n2", "to": "d2", "like": "l4"},
        ],
    )
    nodes = _nodes(out)
    assert nodes["n2"]["shape"] == "sticky" and nodes["d2"]["shape"] == "text"
    assert nodes["d2"]["y"] - (nodes["n2"]["y"] + nodes["n2"]["height"]) <= 48
    assert out["edges"][-1]["line"] == "straight"


def test_a_copy_exactly_pattern_comes_back_as_its_shapes() -> None:
    found = P.detail(_options_pattern("copy"), "options")
    assert found is not None and found["mode"] == "copy"
    assert "parts" not in found and {s["id"] for s in found["shapes"]} >= {"st", "o1"}
    assert "copy exactly" in cs.summarize(_options_pattern("copy"))
