"""Edits of a dashboard chat a rotation can reach: headerless files and rebound tabs.

A rotation of a transcript with no metadata line writes one carrying the advanced
``rotation_generation``, so a truncating save pinned at generation 0 sees it and the
edit does not refuse such a file up front. A refused save whose tab now points at
another transcript answers the route's rebound code, whatever that transcript holds.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_rotated_chat_reads import _corpus, _edit_resend_app, _open_chat_at_the_cap


@pytest.fixture(autouse=True)
def _no_agent_run(_floor_monkeypatch):
    """An edit starts no agent."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None)
    )


def _strip_header(log, key) -> None:
    """Make *key*'s transcript a legacy one: its rows with no metadata line."""
    path = log._path(key)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert '"_type"' in lines[0]
    path.write_text("".join(lines[1:]), encoding="utf-8")
    log._invalidate_cache(key)
    assert log.get_metadata(key) == {}


def test_a_rotation_of_a_headerless_file_advances_its_generation(tmp_path, monkeypatch):
    """The rotation writes a metadata line: generation 1, marker 0, the kept rows after it."""
    import kiro_crew.history as history
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    key = "dashboard:legacy"
    path = log._path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        json.dumps({"role": "user", "content": f"row {i}", "ts": f"2026-05-21T16:00:{i % 60:02d}Z"})
        for i in range(300)
    ]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert log.get_metadata(key) == {}
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size + 50)
    log.append(key, "assistant", "a channel reply " * 20)
    first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert first["_type"] == "metadata"
    assert (first["rotation_generation"], first["last_consolidated"]) == (1, 0)
    assert log.rotation_generation(key) == 1
    assert len(log.read_messages(key)) == 200


@pytest.mark.asyncio
async def test_a_rewind_that_keeps_sub_agents_swaps_on_a_headerless_transcript(
    tmp_path, monkeypatch
):
    """A file with no metadata line far from its budget is edited on the live process."""
    import kiro_crew.history as history

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    log = state.conversation_log
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size * 100)
    _strip_header(log, key)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async",
        AsyncMock(return_value=True),
    )
    state.sessions.swap_conversation = AsyncMock(return_value="swapped")
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.aflush = AsyncMock()
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 200, body
    state.sessions.swap_conversation.assert_awaited_once()
    state.sessions.discard_conversation.assert_not_awaited()
    assert "edited" in _corpus(state, key)
    assert "question 149" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_save_refused_after_the_tab_was_rebound_answers_rebound(
    tmp_path, monkeypatch, route
):
    """The tab now points at a rotated transcript: 503 rebound, not 409 rotated; nothing written."""
    from kiro_crew.dashboard import chat_rewind

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    other = "cron:nightly"
    real_rotated = chat_rewind._rotated
    # The transcript the tab moves to has archived rows; the edit's own has none.
    monkeypatch.setattr(chat_rewind, "_rotated", lambda log, k: k == other or real_rotated(log, k))

    async def teardown_then_rebind(*_args, **_kwargs):
        slot.linked_session_key = other  # a cron injection re-links the tab
        return True

    state.sessions.discard_conversation = teardown_then_rebind
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 503, body
    assert body["code"] == route.replace("-", "_") + "_slot_rebound"
    assert "edited" not in _corpus(state, key)
    assert "edited" not in _corpus(state, other)
