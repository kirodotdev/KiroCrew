"""Embeds: a live view of an artifact or a Bot's Dashboard on a canvas, by pointer."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.handlers import surface_agent
from kiro_crew.surfaces import briefs
from kiro_crew.surfaces import canvas_embeds as E
from kiro_crew.surfaces import canvas_ops as ops


def _apply(steps: list[dict]) -> dict:
    doc, _ = ops.apply({"nodes": [], "edges": [], "mode": "diagram"}, steps)
    return doc


def test_an_embed_is_a_file_node_holding_a_pointer() -> None:
    doc = _apply([{"op": "embed", "id": "d1", "artifact": "launch-plan"}])
    (n,) = doc["nodes"]
    assert n["type"] == "file" and n["shape"] == "embed" and n["file"] == "artifact:launch-plan"
    assert (n["width"], n["height"]) == (E.DEFAULT_W, E.DEFAULT_H)
    doc = _apply([{"op": "embed", "id": "d2", "dashboard": "release-bot", "w": 800, "h": 500}])
    (n,) = doc["nodes"]
    assert n["file"] == "dashboard:release-bot" and (n["width"], n["height"]) == (800, 500)


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ({"op": "embed"}, "names one target"),
        ({"op": "embed", "artifact": "a", "dashboard": "b"}, "names one target"),
        ({"op": "embed", "artifact": "../etc"}, "artifact's slug"),
        ({"op": "embed", "dashboard": "Not A Slug"}, "Bot's slug"),
    ],
)
def test_an_embed_step_names_exactly_one_well_formed_target(step: dict, reason: str) -> None:
    with pytest.raises(ops.CanvasOpError, match=reason):
        _apply([step])


def test_an_embed_is_placed_by_arrange_like_any_panel() -> None:
    doc = _apply(
        [
            {"op": "add", "id": "p", "type": "page", "text": "## Why\n- it is red"},
            {"op": "embed", "id": "d", "dashboard": "release-bot"},
            {"op": "arrange", "rows": [["d", "p"]]},
        ]
    )
    by = {n["id"]: n for n in doc["nodes"]}
    assert by["d"]["y"] == by["p"]["y"]
    assert by["p"]["x"] >= by["d"]["x"] + by["d"]["width"]


def test_only_a_marked_file_node_with_a_pointer_is_an_embed() -> None:
    assert E.is_embed({"type": "file", "shape": "embed", "file": "artifact:x"})
    assert not E.is_embed({"type": "file", "shape": "image", "file": "a.png"})
    assert not E.is_embed({"type": "file", "shape": "embed", "file": "/etc/passwd"})
    assert E.split("dashboard:release-bot") == ("dashboard", "release-bot")
    assert E.split("web:https://x") is None


def test_a_batch_naming_a_missing_target_is_refused_whole(monkeypatch) -> None:
    monkeypatch.setattr(E, "exists", lambda pointer: pointer != "artifact:gone")
    surface_agent._check_embed_targets([{"op": "embed", "artifact": "here"}])
    with pytest.raises(surface_agent._Refused) as caught:
        surface_agent._check_embed_targets(
            [{"op": "add", "kind": "sticky"}, {"op": "embed", "artifact": "gone"}]
        )
    assert "step 1" in str(caught.value.response.text)


def test_the_summary_says_what_each_embed_shows_now(monkeypatch) -> None:
    monkeypatch.setattr(E, "describe", lambda pointer: f"described {pointer}")
    doc = _apply(
        [
            {"op": "embed", "id": "d1", "dashboard": "release-bot"},
            {"op": "add", "id": "s", "kind": "sticky", "text": "hi"},
        ]
    )
    text = surface_agent._embeds_now(doc)
    assert "EMBEDS" in text and "d1: described dashboard:release-bot" in text
    assert surface_agent._embeds_now(_apply([{"op": "add", "kind": "sticky"}])) == ""


def test_both_briefs_offer_embeds() -> None:
    for mode in ("thinking", "diagram", ""):
        text = briefs.brief_for("canvas", "s", mode)
        assert '"op":"embed"' in text and "EMBEDS" in text
