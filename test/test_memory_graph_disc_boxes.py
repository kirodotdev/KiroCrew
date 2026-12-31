"""The page and the server count the same box.

``website/src/test/fixtures/discBoxes.json`` holds two discs that grew into each
other in the build's frame, their dots, the shifts the page draws them with
(the build's ``_separate``, as ``test_memory_graph_disc_pack`` pins), boxes on
screen, the disc boxes the page asks the server for, and the dots drawn inside
each box. The page's ``memoryGraphDiscBoxes.test.ts`` checks its own
``discBoxes`` and ``dotsInBox`` against the file; this test writes the same dots
into a layout file and checks that ``LayoutSidecar.ids_in_discs`` answers the
disc boxes with exactly those dots. Write the file again with
``python test/test_memory_graph_disc_boxes.py`` (inputs kept, the rest redone).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from test_memory_graph_disc_pack import shifts

from kiro_crew import memory_graph_layout as gl
from kiro_crew.memory_graph_sidecar import LayoutSidecar

FIXTURE = Path(__file__).resolve().parents[1] / "website/src/test/fixtures/discBoxes.json"
#: ``graphPicture.PLACE_ROUNDING``: the dots route rounds places to 1/100.
PLACE_ROUNDING = 0.01


def _disc_boxes(topics: list[dict], shift: list[float], box: list[float]) -> list[list[float]]:
    """``graphPicture.discBoxes``: per disc whose drawn square meets *box*, the box
    moved back by its shift and cut to its own square widened by
    ``PLACE_ROUNDING`` (every dot is inside its radius here, so ``reach`` is the
    radius)."""
    x0, x1 = min(box[0], box[2]), max(box[0], box[2])
    y0, y1 = min(box[1], box[3]), max(box[1], box[3])
    out = []
    for i, t in enumerate(topics):
        dx, dy, r = shift[2 * i], shift[2 * i + 1], t["r"] + PLACE_ROUNDING
        cx, cy = t["x"] + dx, t["y"] + dy
        if cx + r < x0 or cx - r > x1 or cy + r < y0 or cy - r > y1:
            continue
        out.append(
            [
                t["id"],
                max(x0 - dx, t["x"] - r),
                max(y0 - dy, t["y"] - r),
                min(x1 - dx, t["x"] + r),
                min(y1 - dy, t["y"] + r),
            ]
        )
    return out


def _drawn_inside(data: dict, box: list[float]) -> list[str]:
    at = {t["id"]: i for i, t in enumerate(data["topics"])}
    out = []
    for d in data["dots"]:
        i = at[d["cluster"]]
        x, y = d["x"] + data["shifts"][2 * i], d["y"] + data["shifts"][2 * i + 1]
        if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
            out.append(d["id"])
    return sorted(out)


def _layout(path: Path, data: dict) -> LayoutSidecar:
    db = sqlite3.connect(path)
    db.executescript(gl.SCHEMA)
    db.executemany(
        "INSERT INTO clusters (id, x, y, r, count, label) VALUES (?, ?, ?, ?, ?, NULL)",
        [(t["id"], t["x"], t["y"], t["r"], t["count"]) for t in data["topics"]],
    )
    db.executemany(
        "INSERT INTO nodes (id, kind, x, y, cluster, placed_by) VALUES (?, 'fact', ?, ?, ?, 'vector')",
        [(d["id"], d["x"], d["y"], d["cluster"]) for d in data["dots"]],
    )
    meta = {"version": gl.LAYOUT_VERSION, "built_at": 1.0, "positions": 0, "n": len(data["dots"])}
    db.executemany("INSERT INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
    db.commit()
    db.close()
    return LayoutSidecar(path)


def test_the_server_counts_the_dots_the_page_draws_in_a_box(tmp_path: Path) -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["boxes"], "the fixture names boxes"
    side = _layout(tmp_path / "graph_layout.sqlite", data)
    for case in data["boxes"]:
        asked = [tuple(b) for b in case["asked"]]
        assert sorted(side.ids_in_discs(asked)) == case["inside"], case["screen"]
    # The file's own expectations are what this side works out from its inputs.
    for case in data["boxes"]:
        assert _disc_boxes(data["topics"], data["shifts"], case["screen"]) == case["asked"]
        assert _drawn_inside(data, case["screen"]) == case["inside"]
    assert any(len(c["asked"]) == 2 for c in data["boxes"]), "a box that spans both discs"
    assert any(c["inside"] for c in data["boxes"])


def _write() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    t = data["topics"]
    data["shifts"], _extra = shifts([c["x"] for c in t], [c["y"] for c in t], [c["r"] for c in t])
    for case in data["boxes"]:
        case["asked"] = _disc_boxes(t, data["shifts"], case["screen"])
        case["inside"] = _drawn_inside(data, case["screen"])
    FIXTURE.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def test_a_widened_disc_box_never_takes_a_dot_of_another_disc() -> None:
    """The cut of each disc's box is widened by PLACE_ROUNDING, but every row is
    matched on its own disc id: a dot of the neighbouring disc that lies inside
    the widened square is not taken."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE nodes (id TEXT, kind TEXT, x REAL, y REAL, cluster INTEGER)")
    # Disc 0 reaches 10 from (0, 0); disc 1's dot sits 0.004 past disc 0's rim.
    db.executemany(
        "INSERT INTO nodes VALUES (?, 'fact', ?, ?, ?)",
        [("a", 9.99, 0.0, 0), ("b", 10.004, 0.0, 1)],
    )
    box = [
        [0, -10 - PLACE_ROUNDING, -10 - PLACE_ROUNDING, 10 + PLACE_ROUNDING, 10 + PLACE_ROUNDING]
    ]
    sql, args = LayoutSidecar._discs_sql(box, None)
    (found,) = db.execute(sql, args).fetchone()
    assert json.loads(found) == ["a"]


if __name__ == "__main__":
    _write()
    sys.exit(0)
