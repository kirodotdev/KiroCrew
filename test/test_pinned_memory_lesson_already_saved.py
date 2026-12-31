"""remember_and_pin of a directive the lesson store already holds pins that lesson.

``pinned_memory`` ``remember_and_pin`` with ``kind=directive`` saves the content
through ``POST /api/lessons`` and pins the ``key`` the answer names. On an exact
repeat the vector store answers ``unchanged`` and names the row that already holds
the rule (``LessonWriteResult.match_key``, "so a caller can act on the lesson as
stored (pinned memory pins it)"). The route must hand that row's key back, or the
tool tells the Bot the lesson lives "in a file with no id to pin" and pins nothing.

Drives the real lessons route over a real V1 vector store; only the pinned-memory
route is stood in for.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from body_stream_helpers import attach_body
from lesson_write_outcome_helpers import _store

from kiro_crew.history import ConversationLog

_KEY = "dashboard:tab-1"
_RULE = "Reply in Chinese"


def _lessons_route(store, body: dict) -> dict:
    """``POST /api/lessons`` with *body*, answered by the real handler over *store*."""
    from kiro_crew.dashboard.handlers import cron

    request = MagicMock()
    state = MagicMock()
    state.conversation_log = ConversationLog()
    state._background_tasks = set()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    attach_body(request, body)
    with (
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=store)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
        patch.object(cron, "_resolve_and_supersede", new=AsyncMock()),
    ):
        resp = asyncio.run(cron.api_lessons_create(request))
    return json.loads(resp.text)


def _remember_and_pin(store, monkeypatch, pin_reply):
    """Run ``remember_and_pin`` of ``_RULE``; returns the answer and the pin requests."""
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn

    pin_requests: list[dict] = []

    def _post(path, body, *, session_key=None, **_kw):
        if path == "/api/lessons":
            return _lessons_route(store, body)
        if body["op"] == "remember_and_pin":
            return {"ok": True, "outcome": "ready"}
        pin_requests.append(body)
        return pin_reply(body)

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (_KEY, ""))
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *a: None)
    monkeypatch.setattr(mcp_core, "_post", _post)
    args = {"op": "remember_and_pin", "kind": "directive", "content": _RULE}
    return learn.pinned_memory("pinned_memory", args), pin_requests


# The bare rule stored, and the rule stored with a NOT-clause the bare repeat keeps
# (``kept_stored_clause``): both answer ``unchanged`` for the row that holds them.
@pytest.mark.parametrize(
    "first_body",
    [
        {"rule": _RULE, "category": "preference"},
        {"rule": _RULE, "category": "preference", "negative": "not in English"},
    ],
    ids=["bare", "with_clause"],
)
def test_an_already_saved_lesson_is_pinned_by_its_stored_key(tmp_path, monkeypatch, first_body):
    store = _store(tmp_path)
    try:
        first = _lessons_route(store, first_body)
        assert first["outcome"] == "inserted" and first["key"]
        stored_key = first["key"]

        answer, pin_requests = _remember_and_pin(
            store,
            monkeypatch,
            lambda body: {"ok": True, "outcome": "pinned", "kind": "directive", "id": body["id"]},
        )

        # One pin request, for the row that already holds the rule.
        assert pin_requests == [{"op": "pin", "kind": "directive", "id": stored_key}], answer
        # The reply is true: nothing new was saved, and the stored lesson is pinned.
        assert answer == (
            f"Already saved, so nothing new was saved. Pinned directive {stored_key}."
        )
        # Still one lesson row: the repeat wrote nothing.
        assert len(store.get_lessons()) == 1
    finally:
        store.close()


# An already-pinned lesson and a pin the store cannot take: either is told as the pin
# route answered it, after saying nothing new was saved.
@pytest.mark.parametrize("reason", ["already_pinned", "store_unavailable"])
def test_a_refused_pin_of_an_already_saved_lesson_does_not_offer_to_remove_it(
    tmp_path, monkeypatch, reason
):
    from kiro_crew.mcp_tools import learn

    store = _store(tmp_path)
    try:
        stored_key = _lessons_route(store, {"rule": _RULE, "category": "preference"})["key"]

        answer, _ = _remember_and_pin(
            store, monkeypatch, lambda body: {"ok": False, "reason": reason}
        )

        # The lesson was there before this call, so the answer never says it was saved
        # now or suggests removing it.
        assert answer == (
            f"Already saved as directive {stored_key}, so nothing new was saved. "
            + learn._PIN_REFUSALS[reason]
        )
        assert len(store.get_lessons()) == 1
    finally:
        store.close()


def test_remember_and_pin_reports_deduped_provider_lesson_without_claiming_save(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn

    pin_requests: list[dict] = []
    covering_lesson = "Run the unit tests with uv run pytest."

    def _post(path, body, *, session_key=None, **_kw):
        if path == "/api/lessons":
            return {
                "ok": True,
                "outcome": "deduped",
                "reason": "covered_by_existing",
                "superseded": [],
                "provider": "mem-app",
                "winner": covering_lesson,
                "winner_repo_scope": None,
            }
        if body["op"] == "remember_and_pin":
            return {"ok": True, "outcome": "ready"}
        pin_requests.append(body)
        return {"ok": True}

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (_KEY, ""))
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *a: None)
    monkeypatch.setattr(mcp_core, "_post", _post)

    answer = learn.pinned_memory(
        "pinned_memory",
        {"op": "remember_and_pin", "kind": "directive", "content": covering_lesson},
    )

    assert pin_requests == []
    assert answer.startswith("Nothing pinned")
    assert "nothing was saved" in answer
    assert covering_lesson in answer
    # Text dedup can keep an opposite directive: never claim it covers the submission.
    assert "covers it" not in answer
    assert "Saved as a lesson" not in answer
