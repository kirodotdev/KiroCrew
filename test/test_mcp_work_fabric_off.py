"""``mcp_work``'s runtime-fabric seams: off, main's read filters and main's trim."""

from __future__ import annotations

import pytest

from kiro_crew import mcp_work


def _skips_only(count: int) -> dict:
    return {
        "results": [],
        "skipped": [{"id": f"it_{i:08x}", "why": "x" * 200} for i in range(count)],
    }


def test_off_the_read_forwards_mains_five_filters_only(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    query = mcp_work._read_query({"events": 2, "summary": True, "limit": 5, "after": "a"})
    assert query == {"events": 2}


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_read_forwards_the_fabrics_three_filters_too():
    query = mcp_work._read_query({"events": 2, "summary": True, "limit": 5, "after": "a"})
    assert query == {"events": 2, "summary": "true", "limit": 5, "after": "a"}


def test_off_skip_reasons_are_never_trimmed(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    doc = _skips_only(50)
    mcp_work._fit_answers(doc, budget=2_000)
    assert len(doc["skipped"]) == 50 and "skipped_omitted" not in doc


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_skip_reasons_past_the_budget_go_from_the_end():
    doc = _skips_only(50)
    text = mcp_work._fit_answers(doc, budget=2_000)
    assert len(text) <= 2_000 and doc.get("skipped_omitted")
