"""What restarts or rewinds a chat waits while a background job of that chat runs.

A folder change (the project and workspace routes, the ``set_project`` directive) and an
edited message (rewind, edit-resend) end the chat's agent session, which stops the job, so
its result never arrives. Each refuses before it changes anything, as the agent switch
does (``test_agent_switch_background_jobs.py``).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_slot_switch_atomicity_helpers import _make_app as _make_switch_app
from chat_slot_switch_atomicity_helpers import _mock_state
from chat_test_helpers import _make_state

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_regenerate, chat_rewind
from kiro_crew.dashboard.session_directive_apply_slot import _set_project
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.providers.acp import AcpProvider

_CODE = "background_jobs_running"
_SID = "sid-a"


def _job(status: str = bt.STATUS_RUNNING) -> None:
    """One KAS job of the chat's live session."""
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "job-1", status=status)
    bt.STORE.bind(_SID, "dashboard:test", None)


def _provider() -> MagicMock:
    provider = MagicMock(spec=AcpProvider)
    provider.session_id = _SID
    provider.has_active_turn.return_value = False
    return provider


def _switch_state(project: str = "") -> tuple[_ChatSlot, MagicMock]:
    slot = _ChatSlot("test")
    slot.project = project
    state = _mock_state(slot, provider=_provider())
    state.conversation_log = MagicMock()
    state.sessions.aprepare_cwd_clear = AsyncMock()
    return slot, state


async def _post(app: web.Application, path: str, body: dict) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/chat/slots/test/{path}", json=body)
        return resp.status, await resp.json()


def _is_refused(status: int, data: dict, then: str) -> None:
    assert (status, data.get("code"), data.get("jobs")) == (409, _CODE, 1)
    assert data["error"].endswith(f"stop it or wait for it to end, then {then}")


@pytest.mark.asyncio
async def test_the_project_route_refuses_while_a_job_runs(tmp_path):
    slot, state = _switch_state()
    _job()
    status, data = await _post(_make_switch_app(state), "project", {"project": str(tmp_path)})
    _is_refused(status, data, "change the folder")
    assert slot.project == ""


@pytest.mark.asyncio
async def test_clearing_the_project_refuses_before_the_clear_is_prepared(tmp_path):
    slot, state = _switch_state(str(tmp_path))
    _job()
    status, data = await _post(_make_switch_app(state), "project", {"project": ""})
    _is_refused(status, data, "change the folder")
    assert slot.project == str(tmp_path)
    state.sessions.aprepare_cwd_clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_project_changes_once_the_job_ended(tmp_path):
    slot, state = _switch_state()
    _job(bt.STATUS_COMPLETED)
    status, _data = await _post(_make_switch_app(state), "project", {"project": str(tmp_path)})
    assert status == 200
    assert slot.project


@pytest.mark.asyncio
async def test_the_workspace_route_refuses_before_the_reset():
    slot, state = _switch_state()
    slot.workspace = "old-ws"
    _job()
    status, data = await _post(_make_switch_app(state), "workspace", {"workspace": "new-ws"})
    _is_refused(status, data, "change the workspace")
    assert slot.workspace == "old-ws"
    state.sessions.reset.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("clear", [False, True])
async def test_the_set_project_tool_changes_nothing_while_a_job_runs(tmp_path, clear):
    old = tmp_path / "old"
    new = tmp_path / "new"
    old.mkdir()
    new.mkdir()
    slot, state = _switch_state(str(old))
    _job()
    said = await _set_project(state, slot, {"clear": True} if clear else {"project": str(new)})
    assert said.startswith("Error: 1 background job(s) run in this chat")
    assert slot.project == str(old)
    state.sessions.aprepare_cwd_clear.assert_not_awaited()


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat with one answered message, its live provider, and no real turn."""
    for module in (chat_regenerate, chat_rewind):
        monkeypatch.setattr(module, "_run_chat", AsyncMock(return_value=None))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("test")
    slot.append("user", "first question", "msg msg-u", ts="2026-05-21T16:00:00Z")
    slot.append("assistant", "first answer", "msg msg-a", ts="2026-05-21T16:00:01Z")
    slot.drain()
    state.sessions._session_map.get = MagicMock(return_value="")
    state.sessions.get_provider = MagicMock(return_value=_provider())
    app = _make_switch_app(state)
    app.router.add_post("/api/chat/slots/{slot}/rewind", chat_rewind.api_chat_slot_rewind)
    app.router.add_post(
        "/api/chat/slots/{slot}/edit-resend", chat_regenerate.api_chat_slot_edit_resend
    )
    return slot, app


_EDITS = [
    pytest.param("rewind", {"at_message_index": 0, "content": "edited"}, id="rewind"),
    pytest.param("edit-resend", {"index": 0, "content": "edited"}, id="edit-resend"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path, body", _EDITS)
async def test_an_edited_message_waits_for_the_job(chat, path, body):
    slot, app = chat
    _job()
    status, data = await _post(app, path, body)
    _is_refused(status, data, "edit the message")
    assert [row["content"] for row in slot.messages] == ["first question", "first answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path, body", _EDITS)
async def test_an_edited_message_goes_once_the_job_ended(chat, path, body):
    slot, app = chat
    _job(bt.STATUS_COMPLETED)
    status, _data = await _post(app, path, body)
    assert status == 200
    assert slot.messages[0]["content"] == "edited"


@pytest.mark.asyncio
@pytest.mark.parametrize("opened_again", [False, True], ids=["open", "opened-again"])
@pytest.mark.parametrize("path, body", _EDITS)
async def test_an_edited_message_is_not_told_a_result_the_cut_part_left_unread(
    chat, path, body, opened_again
):
    """The job was started for what the edit cut, so its result does not open the edited turn."""
    slot, app = chat
    state = app["state"]
    provider = state.sessions.get_provider("")
    _job(bt.STATUS_COMPLETED)
    dash_bt.watch(state, slot, provider)
    held_job_notices.note_wake(_SID, "n1", "<job>42</job>", job_id="job-1")
    if opened_again:
        # Another chat's turn forgot the closed tab, and no turn ran here since.
        dash_bt._registry(state)["sid_by_slot"].clear()
    status, _data = await _post(app, path, body)
    assert status == 200
    provider.session_id = "sid-edited"
    dash_bt.watch(state, slot, provider)
    assert held_job_notices.carry_owed("sid-edited") == []
