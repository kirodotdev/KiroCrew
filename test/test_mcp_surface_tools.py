"""The ``kirocrew-core`` surface tools send the strict session key and never name a surface."""

from __future__ import annotations

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools import surfaces as tools
from kiro_crew.validation import ValidationError


@pytest.fixture
def calls(monkeypatch):
    seen: list[tuple] = []
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:t1")

    def _post(path, body=None, *, session_key=None, **_kw):
        seen.append(("POST", path, body, session_key))
        return {"ok": True, "role": "thread", "thread": "t1", "surface": {"id": "srf_x"}}

    def _get(path, session_key=None, **_kw):
        seen.append(("GET", path, None, session_key))
        return {"role": "conductor", "thread": None, "surface": {"id": "srf_x"}}

    monkeypatch.setattr(mcp_core, "_post", _post)
    monkeypatch.setattr(mcp_core, "_get", _get)
    return seen


def test_status_set_posts_only_the_status_under_the_strict_key(calls) -> None:
    out = tools.surface_status_set(
        "surface_status_set", {"anchor": {"section": "intro"}, "state": "running", "label": "go"}
    )
    assert "running" in out
    assert calls == [
        (
            "POST",
            "/api/surface/agent/status",
            {"anchor": {"section": "intro"}, "state": "running", "label": "go"},
            "dashboard:t1",
        )
    ]


def test_clear_and_state_use_the_strict_key(calls) -> None:
    tools.surface_status_clear("surface_status_clear", {"anchor": {"section": "intro"}})
    out = tools.surface_state("surface_state", {})
    assert [c[3] for c in calls] == ["dashboard:t1", "dashboard:t1"]
    assert '"role": "conductor"' in out


def test_an_unknown_state_is_refused_before_any_call(calls) -> None:
    with pytest.raises(ValidationError):
        tools.surface_status_set("surface_status_set", {"anchor": {"a": 1}, "state": "half"})
    assert calls == []


def test_no_verified_identity_sends_nothing(calls, monkeypatch) -> None:
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
    out = tools.surface_status_set("surface_status_set", {"anchor": {"a": 1}, "state": "done"})
    assert out.startswith("Error:") and calls == []


def test_a_refused_write_says_nothing_was_shown(monkeypatch) -> None:
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:x")
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda *_a, **_k: {
            "error": "this conversation is not working on a surface",
            "code": "not_on_surface",
        },
    )
    out = tools.surface_status_set("surface_status_set", {"anchor": {"a": 1}, "state": "done"})
    assert "not working on a surface" in out and "do not say it was" in out


def test_canvas_apply_sends_only_the_steps_under_the_strict_key(calls, monkeypatch) -> None:
    sent = []

    def post(path, body, session_key=None):
        sent.append((path, body, session_key))
        return {"ok": True, "steps": 1, "version": 4, "created": ["c1"]}

    monkeypatch.setattr(mcp_core, "_post", post)
    out = tools.canvas_apply(
        "canvas_apply", {"steps": [{"op": "add", "id": "c1", "kind": "sticky", "x": 0, "y": 0}]}
    )
    assert sent and sent[0][0] == "/api/surface/agent/canvas"
    assert list(sent[0][1]) == ["steps"]
    assert sent[0][2] is not None
    assert "version 4" in out and "c1" in out


def test_canvas_apply_tells_the_agent_what_the_board_put_right_and_what_is_left(
    calls, monkeypatch
) -> None:
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda *a, **k: {
            "version": 5,
            "steps": 2,
            "created": ["p"],
            "fixed": ["moved 'p' right 72 to clear 'q'"],
            "review": ["page 'p' runs 4 paragraphs without a heading."],
        },
    )
    out = tools.canvas_apply(
        "canvas_apply", {"steps": [{"op": "add", "id": "p", "kind": "sticky"}]}
    )
    assert "leave them as they are:\n- moved 'p' right 72 to clear 'q'" in out
    assert "Review, to fix in your next call:\n- page 'p'" in out
    assert out.index("leave them as they are") < out.index("Review, to fix")


def test_canvas_apply_says_why_a_batch_was_refused(calls, monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda *a, **k: {
            "error": "step 1: there is no shape 'x' on the canvas; nothing was applied",
            "code": "bad_step",
        },
    )
    out = tools.canvas_apply("canvas_apply", {"steps": [{"op": "move", "id": "x"}]})
    assert out.startswith("Error: step 1")


def test_canvas_apply_needs_a_list_of_steps(calls) -> None:
    with pytest.raises(ValidationError):
        tools.canvas_apply("canvas_apply", {"steps": "add a sticky"})


def test_canvas_summary_reads_the_summary_or_named_shapes(calls, monkeypatch) -> None:
    seen = []

    def get(path, session_key=None, **_kw):
        seen.append(path)
        return (
            {"summary": "board 1 x 1, 1 shapes\n"}
            if "ids" not in path
            else {"shapes": [{"id": "a"}]}
        )

    monkeypatch.setattr(mcp_core, "_get", get)
    assert tools.canvas_summary("canvas_summary", {}).startswith("board")
    assert '"id": "a"' in tools.canvas_summary("canvas_summary", {"ids": ["a", "b"]})
    assert seen == [
        "/api/surface/agent/canvas/summary",
        "/api/surface/agent/canvas/summary?ids=a,b",
    ]
