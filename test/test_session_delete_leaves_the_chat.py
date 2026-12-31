"""``DELETE /api/sessions/{key}`` never answers 200 over a chat that is still there."""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_projection
from kiro_crew.dashboard.handlers.sessions import api_session_delete
from kiro_crew.history import HistoryLockTimeout

KEY = "dashboard:kept1"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


async def _delete(state) -> tuple[int, dict]:
    app = _make_app(state)
    app.router.add_delete("/api/sessions/{key}", api_session_delete)
    async with TestClient(TestServer(app)) as client:
        resp = await client.delete(f"/api/sessions/{KEY}")
        return resp.status, await resp.json()


def _raise(exc: Exception):
    def raiser(*_args, **_kwargs):
        raise exc

    return raiser


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["its lock stayed held", "its attachments could not be moved"])
async def test_a_chat_that_could_not_be_deleted_is_a_refusal(state, monkeypatch, cause):
    log = state.conversation_log
    log.append(KEY, "user", "remember the blue door")
    with monkeypatch.context() as broken:
        if cause == "its lock stayed held":
            broken.setattr(log, "locked_stems", _raise(HistoryLockTimeout("held")))
        else:
            broken.setattr(history_projection, "stage_attachments_removal", _raise(OSError("busy")))
        status, body = await _delete(state)
    assert (status, body["ok"], body["code"]) == (409, False, "session_files_not_removed")
    assert [m["content"] for m in log.read_messages(KEY)] == ["remember the blue door"]


@pytest.mark.asyncio
async def test_a_chat_that_never_was_is_not_a_refusal(state):
    assert await _delete(state) == (200, {"ok": False})
