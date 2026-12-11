"""The whole-board layered layout and the default spots for shapes with no position."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.surfaces import canvas_autolayout as A
from kiro_crew.surfaces import canvas_diagram as D
from kiro_crew.surfaces import canvas_work as W


def box(nid: str, x: float = 0, y: float = 0, w: float = 160, h: float = 64, **extra: Any) -> dict:
    return {
        "id": nid,
        "type": "text",
        "shape": "rect",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "text": nid,
        **extra,
    }


def sticky(nid: str, x: float = 0, y: float = 0, **extra: Any) -> dict:
    return box(nid, x, y, 192, 112, shape="sticky", **extra)


def section(nid: str, x: float, y: float, w: float, h: float, **extra: Any) -> dict:
    return {
        "id": nid,
        "type": "group",
        "shape": "section",
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "label": nid,
        **extra,
    }


def edge(a: str, b: str, **extra: Any) -> dict:
    return {"id": f"{a}-{b}", "fromNode": a, "toNode": b, **extra}


def by(doc: dict) -> dict[str, dict]:
    return {n["id"]: n for n in doc["nodes"]}


def rect(n: dict) -> tuple[float, float, float, float]:
    return n["x"], n["y"], n["width"], n["height"]


def mid_y(n: dict) -> float:
    return n["y"] + n["height"] / 2


def test_chain_lays_out_left_to_right() -> None:
    doc = {
        "nodes": [box("a", 400, 300), box("b", 0, 0), box("c", 100, 500)],
        "edges": [edge("a", "b"), edge("b", "c")],
    }
    notes = A.auto_layout(doc, direction="LR")
    n = by(doc)
    assert n["a"]["x"] < n["b"]["x"] < n["c"]["x"]
    assert mid_y(n["a"]) == mid_y(n["b"]) == mid_y(n["c"])
    assert notes == ["laid out 3 shapes left to right"]
    assert all(v["x"] % 8 == 0 and v["y"] % 8 == 0 for v in n.values())


def test_top_to_bottom_direction() -> None:
    doc = {"nodes": [box("a"), box("b")], "edges": [edge("a", "b")]}
    A.auto_layout(doc, direction="TB")
    n = by(doc)
    assert n["a"]["y"] < n["b"]["y"]
    assert n["a"]["x"] == n["b"]["x"]


def test_fan_in_spreads_symmetrically() -> None:
    doc = {
        "nodes": [box("s1"), box("s2"), box("s3"), box("t")],
        "edges": [edge("s1", "t"), edge("s2", "t"), edge("s3", "t")],
    }
    A.auto_layout(doc, direction="LR")
    n = by(doc)
    assert n["s1"]["x"] == n["s2"]["x"] == n["s3"]["x"] < n["t"]["x"]
    ys = sorted(mid_y(n[s]) for s in ("s1", "s2", "s3"))
    assert ys[1] - ys[0] == ys[2] - ys[1]
    assert abs(mid_y(n["t"]) - ys[1]) <= 4


def test_frame_holds_members_with_padding_and_band() -> None:
    doc = {
        "nodes": [
            section("f", 0, 0, 600, 600),
            box("a", 100, 100, 120),
            box("b", 300, 300, 200),
            box("c", 900, 100),
        ],
        "edges": [edge("a", "c")],
    }
    A.auto_layout(doc, direction="LR")
    n = by(doc)
    f = n["f"]
    for m in ("a", "b"):
        assert n[m]["x"] - f["x"] >= A.PAD
        assert n[m]["y"] - f["y"] >= A.PAD + D.FRAME_BAND
        assert n[m]["x"] + n[m]["width"] + A.PAD <= f["x"] + f["width"]
        assert n[m]["y"] + n[m]["height"] + A.PAD <= f["y"] + f["height"]
    assert n["a"]["width"] == n["b"]["width"] == 200
    assert f["width"] % 8 == 0 and f["height"] % 8 == 0


def test_frame_with_subtitle_has_taller_band() -> None:
    plain = {"nodes": [section("f", 0, 0, 400, 400), box("a", 50, 100), box("b", 50, 200)]}
    sub = {
        "nodes": [
            section("f", 0, 0, 400, 400, subtitle="what this holds"),
            box("a", 50, 100),
            box("b", 50, 200),
        ]
    }
    plain["edges"] = sub["edges"] = [edge("a", "b")]
    A.auto_layout(plain, direction="LR")
    A.auto_layout(sub, direction="LR")
    gap = by(sub)["a"]["y"] - by(sub)["f"]["y"]
    taller = W.frame_band(True) - W.frame_band(False)
    assert gap == by(plain)["a"]["y"] - by(plain)["f"]["y"] + taller


def _aspect(doc: dict) -> float:
    boxes = [rect(n) for n in doc["nodes"]]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return (x1 - x0) / (y1 - y0)


def _score(a: float) -> float:
    return max(a / 1.4, 1.4 / a)


def test_auto_direction_takes_the_better_aspect() -> None:
    def build() -> dict:
        names = [f"n{i}" for i in range(8)]
        return {
            "nodes": [box(i) for i in names],
            "edges": [edge(a, b) for a, b in zip(names, names[1:])],
        }

    auto, lr, tb = build(), build(), build()
    A.auto_layout(auto)
    A.auto_layout(lr, direction="LR")
    A.auto_layout(tb, direction="TB")
    assert _score(_aspect(auto)) <= min(_score(_aspect(lr)), _score(_aspect(tb)))
    assert _score(_aspect(lr)) != _score(_aspect(tb))


def test_loose_notes_go_below_and_a_title_above() -> None:
    doc = {
        "nodes": [
            box("a", 0, 0),
            box("b", 300, 0),
            sticky("s1", 900, 900),
            sticky("s2", 0, 1200),
            box("t", 500, 500, 300, 48, fontSize=34, shape="text"),
        ],
        "edges": [edge("a", "b")],
    }
    A.auto_layout(doc, direction="LR")
    n = by(doc)
    bottom = max(n[i]["y"] + n[i]["height"] for i in ("a", "b"))
    top = min(n[i]["y"] for i in ("a", "b"))
    for s in ("s1", "s2"):
        assert n[s]["y"] >= bottom
    assert n["t"]["y"] + n["t"]["height"] <= top
    assert n["t"]["x"] == min(n[i]["x"] for i in ("a", "b"))


def test_locked_shapes_and_their_sections_stay_put() -> None:
    doc = {
        "nodes": [
            box("a", 0, 500),
            box("b", 700, 0),
            box("pin", 1234, 56, locked=True),
            section("lock", 2000, 2000, 400, 400, locked=True),
            box("inner", 2050, 2100),
        ],
        "edges": [edge("a", "b"), edge("a", "pin"), edge("inner", "b")],
    }
    before = {k: dict(v) for k, v in by(doc).items()}
    notes = A.auto_layout(doc, direction="LR")
    n = by(doc)
    for k in ("pin", "lock", "inner"):
        assert n[k] == before[k]
    assert n["a"]["x"] < n["b"]["x"]
    assert "left 3 locked shapes where they are" in notes


def test_mermaid_figure_moves_whole_and_keeps_its_insides() -> None:
    doc = {
        "nodes": [
            box("a", 0, 0),
            section("fig", 800, 600, 500, 300, mermaid="flowchart LR\n x-->y"),
            box("x", 840, 700, 120),
            box("y", 1100, 760, 120),
            box("z", 0, 900),
        ],
        "edges": [edge("a", "fig"), edge("x", "y"), edge("fig", "z")],
    }
    A.auto_layout(doc, direction="LR")
    n = by(doc)
    assert (n["x"]["x"] - n["fig"]["x"], n["x"]["y"] - n["fig"]["y"]) == (40, 100)
    assert (n["y"]["x"] - n["fig"]["x"], n["y"]["y"] - n["fig"]["y"]) == (300, 160)
    assert (n["fig"]["width"], n["fig"]["height"]) == (500, 300)
    assert n["a"]["x"] < n["fig"]["x"] < n["z"]["x"]


def test_anchor_is_kept() -> None:
    doc = {
        "nodes": [box("a", 1000, 400), box("b", 2000, 1500)],
        "edges": [edge("a", "b")],
    }
    A.auto_layout(doc, direction="LR")
    n = by(doc)
    assert min(v["x"] for v in n.values()) == 1000
    assert min(v["y"] for v in n.values()) == 400


def test_lines_pick_their_sides_again() -> None:
    doc = {
        "nodes": [box("a"), box("b", 5, 5)],
        "edges": [edge("a", "b", fromSide="top", toSide="bottom", label="go")],
    }
    A.auto_layout(doc, direction="LR")
    assert "fromSide" not in doc["edges"][0] and "toSide" not in doc["edges"][0]
    assert doc["edges"][0]["label"] == "go"


def test_ids_limit_the_layout() -> None:
    doc = {
        "nodes": [box("a", 0, 300), box("b", 0, 0), box("c", 900, 900), box("d", 50, 950)],
        "edges": [edge("a", "b"), edge("c", "d")],
    }
    A.auto_layout(doc, ids=["a", "b"], direction="LR")
    n = by(doc)
    assert n["a"]["x"] < n["b"]["x"]
    assert (n["c"]["x"], n["c"]["y"], n["d"]["x"], n["d"]["y"]) == (900, 900, 50, 950)


def test_bad_direction_is_refused() -> None:
    with pytest.raises(D.DiagramError):
        A.auto_layout({"nodes": [box("a")], "edges": []}, direction="sideways")


def test_nothing_to_lay_out() -> None:
    assert A.auto_layout({"nodes": [], "edges": []}) == []


def test_free_spot_goes_right_of_everything() -> None:
    doc = {"nodes": [box("a", 8, 16, 100, 50), box("b", 300, 40, 100, 50)]}
    assert A.free_spot(doc, 100, 50) == (448, 16)
    assert A.free_spot({"nodes": []}, 100, 50) == (0, 0)


def test_annotation_spot_goes_under_the_main_drawing() -> None:
    doc = {"nodes": [box("a", 0, 0, 400, 200), box("b", 500, 0, 300, 100)]}
    assert A.annotation_spot(doc, 192, 112, "sticky") == (0, 248)


def test_annotation_spot_slides_past_what_is_in_the_row() -> None:
    doc = {
        "nodes": [box("a", 0, 0, 400, 200), sticky("s", 0, 248)],
    }
    x, y = A.annotation_spot(doc, 192, 112, "sticky")
    assert y == 248
    assert x == 192 + 24


def test_page_goes_beside_when_the_board_reads_nearer_its_aspect() -> None:
    doc = {"nodes": [box("a", 0, 0, 400, 400)]}
    assert A.annotation_spot(doc, 560, 400, "page") == (448, 0)
    # A sticky never goes beside.
    assert A.annotation_spot(doc, 560, 400, "sticky") == (0, 448)
    wide = {"nodes": [box("a", 0, 0, 1600, 200)]}
    assert A.annotation_spot(wide, 320, 400, "page") == (0, 248)
