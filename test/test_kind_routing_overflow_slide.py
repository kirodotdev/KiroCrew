"""An item past the label call's window never reaches a writer unlabelled.

Kind routing's label call (``label_enforce_kinds``) labels the ``project.*`` items
of the first ``_MAX_SEMANTIC_PER_CONSOLIDATION`` of the fenced answer. A later
stage that drops an item from that window (the fact origin gate under
``enforce``, in a span with no human turn) must not move an item the label call
never saw into the window, where it would be written as a fact on no label.
"""

from __future__ import annotations

import pytest
from test_memory_kind_routing import _events, _facts, _run_pass

from kiro_crew import memory_fact_origin_gate as mfg
from kiro_crew.vector_memory_constants import _MAX_SEMANTIC_PER_CONSOLIDATION as CAP

_UNSEEN = "project.app.pr_4411_status"


def _overflowing() -> dict:
    # One person fact opens the window, routed project facts fill it, and one work
    # status sits just past it, where the label call never reads it.
    semantic = [{"key": "pref.editor", "value": "vim", "confidence": 0.9}]
    semantic += [
        {"key": f"project.app.fact_{n}", "value": f"lasting fact {n}", "confidence": 0.9}
        for n in range(CAP - 1)
    ]
    semantic.append({"key": _UNSEEN, "value": "PR 4411 under review", "confidence": 0.9})
    return {"semantic": semantic, "episodic": []}


@pytest.mark.asyncio
async def test_an_item_the_label_call_never_saw_is_not_written(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(mfg, "configured_mode", lambda: "enforce")
    shown: list[str] = []

    async def label(prompt: str) -> dict:
        shown.append(prompt)
        return {"kinds": {str(n): "fact" for n in range(CAP - 1)}}

    _, store = await _run_pass(tmp_path, monkeypatch, "enforce", label=label, answer=_overflowing)
    try:
        facts = _facts(store)
        assert len(shown) == 1 and _UNSEEN not in shown[0], "the label call never saw it"
        assert "pref.editor" not in facts, "the fact origin gate held the person fact back"
        assert _UNSEEN not in facts, "an unlabelled item moved into the writers' window"
        assert len(facts) == CAP - 1, "every labelled item is written"
        assert _events(store, "work_state") == []
    finally:
        store.close()


def _person_window() -> dict:
    # Only person facts fill the window, so the label call has nothing to label, and a
    # work status sits just past it.
    semantic = [
        {"key": f"pref.setting_{n}", "value": f"choice {n}", "confidence": 0.9} for n in range(CAP)
    ]
    semantic.append({"key": _UNSEEN, "value": "PR 4411 under review", "confidence": 0.9})
    return {"semantic": semantic, "episodic": []}


@pytest.mark.asyncio
async def test_an_item_past_a_window_with_nothing_routed_is_not_written(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(mfg, "configured_mode", lambda: "enforce")
    shown: list[str] = []

    async def label(prompt: str) -> dict:
        shown.append(prompt)
        return {"kinds": {}}

    _, store = await _run_pass(tmp_path, monkeypatch, "enforce", label=label, answer=_person_window)
    try:
        assert shown == [], "nothing in the window was routed, so no label call was made"
        assert _UNSEEN not in _facts(store), "an unlabelled item moved into the writers' window"
    finally:
        store.close()
