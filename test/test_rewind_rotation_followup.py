"""Edits of a dashboard chat a rotation can reach: headerless files and rebound tabs.

A rotation of a transcript with no metadata line writes one carrying the advanced
``rotation_generation``, so a truncating save pinned at generation 0 sees it. The new
line counts against the rotation's byte budget. A refused save whose tab now points at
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
    # The rows that left, all unread.
    assert (first["rotation_generation"], first["last_consolidated"]) == (1, -101)
    assert log.rotation_generation(key) == 1
    assert len(log.read_messages(key)) == 200


def test_a_headerless_rotation_counts_its_metadata_line_in_the_budget(tmp_path, monkeypatch):
    """Two rows that fill the budget leave room for one once the line is added."""
    import kiro_crew.history as history
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    key = "dashboard:legacy"
    path = log._path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = json.dumps({"role": "user", "content": "x" * 400, "ts": "2026-05-21T16:00:00Z"})
    path.write_text((row + "\n") * 3, encoding="utf-8")
    log.append(key, "assistant", "y" * 400)
    last_two = sum(len(line) for line in path.read_bytes().splitlines(keepends=True)[-2:])
    path.write_text((row + "\n") * 3, encoding="utf-8")
    log._invalidate_cache(key)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", last_two + 1)
    log.append(key, "assistant", "y" * 400)
    assert path.stat().st_size <= last_two + 1
    assert len(log.read_messages(key)) == 1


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
