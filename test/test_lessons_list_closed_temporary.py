"""``GET /api/lessons`` withholds lessons from a closed temporary tab's key.

Closing a tab drops its slot, but a tool process can still hold the session key.
The transcript on disk keeps the session's ``memory_mode``, so the list route
reads it (off the event loop) when the slot is gone. A live temporary tab, and a
closed persistent or incognito one, keep their answers.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard.handlers import cron

_WITHHELD = "memory_reads_disabled"


def _write_transcript(sessions_dir, slot: str, memory_mode: str) -> None:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, str] = {"_type": "metadata", "created_at": "2026-01-01T00:00:00"}
    if memory_mode != "persistent":
        meta["memory_mode"] = memory_mode
    (sessions_dir / f"dashboard_{slot}.jsonl").write_text(json.dumps(meta) + "\n")


async def _list(state, session_key: str):
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": session_key}
    request.query = {}
    vector_store = MagicMock()
    vector_store.count_lessons.return_value = 0
    with (
        patch.object(cron, "require_owner_for_dashboard_caller", new=AsyncMock(return_value=None)),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=(None, None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=None)),
        patch.object(cron, "_get_lessons", return_value=MagicMock(list_lessons=lambda **_: [])),
        patch.object(cron, "_get_active_workspace", return_value="default"),
        patch.object(cron, "_sel", return_value=MagicMock()),
    ):
        resp = await cron.api_lessons(request)
    return resp.status, json.loads(resp.text)


def _state(slots: dict | None = None) -> MagicMock:
    state = MagicMock()
    state._slots = slots or {}
    state._restricted_keys = set()
    state._inherited_memory_modes = {}
    return state


@pytest.fixture
def sessions_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared_session_memory.config_dir", lambda: tmp_path
    )
    return tmp_path / "sessions"


@pytest.mark.asyncio
async def test_a_closed_temporary_tab_gets_the_withheld_page(sessions_dir) -> None:
    _write_transcript(sessions_dir, "gone", "temporary")
    status, body = await _list(_state(), "dashboard:gone")
    assert status == 200
    assert body["lessons"] == [] and body["total"] == 0
    assert body.get("lessons_withheld") == _WITHHELD


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ("persistent", "incognito"))
async def test_a_closed_readable_tab_still_gets_the_list(sessions_dir, mode) -> None:
    _write_transcript(sessions_dir, "gone", mode)
    status, body = await _list(_state(), "dashboard:gone")
    assert status == 200
    assert "lessons_withheld" not in body


@pytest.mark.asyncio
async def test_an_unreadable_transcript_header_withholds(sessions_dir) -> None:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (sessions_dir / "dashboard_gone.jsonl").write_text("not json\n")
    status, body = await _list(_state(), "dashboard:gone")
    assert status == 200
    assert body.get("lessons_withheld") == _WITHHELD


@pytest.mark.asyncio
async def test_a_key_with_no_transcript_keeps_todays_answer(sessions_dir) -> None:
    status, body = await _list(_state(), "dashboard:never-existed")
    assert status == 200
    assert "lessons_withheld" not in body


@pytest.mark.asyncio
async def test_a_live_temporary_tab_still_gets_the_withheld_page(sessions_dir) -> None:
    slot = MagicMock(blocks_reads=True)
    status, body = await _list(_state({"live": slot}), "dashboard:live")
    assert status == 200
    assert body.get("lessons_withheld") == _WITHHELD
