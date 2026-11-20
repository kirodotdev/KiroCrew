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
