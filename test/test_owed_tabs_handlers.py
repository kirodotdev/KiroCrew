"""What a request does to saved tabs that are not back yet, where no route names them.

A handler that finds its chat in the body waits for it, and one that changes every open
chat waits for the restore to end; both answer ``409 session_loading``, with nothing done,
when that takes too long. The two order routes take a chat that is still coming as it is.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import owed_tabs
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    until_parked,
)

COMING = ("chat-2-b", "chat-3-c")
LOADING = (409, "session_loading")
MID = "m-" + "0" * 16


@pytest.fixture
def state(tmp_path, monkeypatch):
    """A start that still owes :data:`COMING`, with chat-1-a back already."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    st = _make_state(tmp_path / "sessions")
    st.get_or_create_slot("chat-1-a")
    st.begin_slot_list_rebuild()
    st.restoring_open_slot_keys = frozenset(COMING)
    st.owed_slot_keys_known.set()
    return st


@pytest.fixture
def _no_wait(monkeypatch):
    """Nothing brings the tabs back, and a request learns that at once."""
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)


def _build(state, key: str):
    """The restore puts tab *key* in the slot table."""
    with owed_tabs.building(state, key):
        return state.get_or_create_slot(key)


def _client(state, method: str, path: str, handler) -> TestClient:
    @web.middleware
    async def _as_the_owner(request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        request["is_dashboard_user"] = True
        request["internal_auth"] = False
        return await handler(request)

    app = web.Application(middlewares=[_as_the_owner])
    app["state"] = state
    app.router.add_route(method, path, handler)
    return TestClient(TestServer(app))


async def _send(state, method, route, handler, url=None, body=None) -> tuple[int, dict]:
    async with _client(state, method, route, handler) as client:
        response = await client.request(method, url or route, json=body)
        return response.status, await response.json()


# ── One chat, named in the body ──


def _mode():
    from kiro_crew.dashboard.chat import api_chat_mode

    return api_chat_mode, {"mode": "trust", "slot": "chat-2-b"}


def _thread_reply():
    from kiro_crew.dashboard.chat_threads import api_chat_thread_reply

    return api_chat_thread_reply, {"slot_key": "chat-2-b", "text": "hello"}


def _workflow_run():
    from kiro_crew.dashboard.handlers.kas_workflows import api_kas_run_start

    return api_kas_run_start, {"slot": "chat-2-b", "source": "x"}


def _allow_host():
    from kiro_crew.dashboard.handlers.redaction import api_redaction_allow_host

    return api_redaction_allow_host, {"slot": "chat-2-b", "host": "example.com"}


def _stop_all():
    from kiro_crew.dashboard.messaging_api.run_control import api_spawn_stop_all

    return api_spawn_stop_all, {"slot": "chat-2-b"}


def _goal():
    from kiro_crew.dashboard.handlers.autonudge import api_autonudge_start

    return api_autonudge_start, {"slot_key": "chat-2-b", "message": "go on"}


def _nested_chat():
    from kiro_crew.dashboard.chat import api_chat_slot_create

    return api_chat_slot_create, {"parent": "chat-2-b"}


def _recreated_chat():
    from kiro_crew.dashboard.chat import api_chat_slot_create

    return api_chat_slot_create, {"project_from_slot": "chat-2-b"}


@pytest.fixture
def _open_gates(monkeypatch, state):
    """What each handler asks before it looks its chat up, answered yes."""
    from kiro_crew.dashboard import chat_threads
    from kiro_crew.dashboard.handlers import autonudge, kas_workflows

    async def _yes(*_args, **_kwargs):
        return True

    async def _none(*_args, **_kwargs):
        return None

    monkeypatch.setattr(chat_threads, "threads_enabled", _yes)
    monkeypatch.setattr(kas_workflows, "_refusal", _none)
    monkeypatch.setattr(autonudge, "_autonudge_get", MagicMock())
    state.subagents = MagicMock()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_wait", "_open_gates")
@pytest.mark.parametrize(
    "named",
    [
        _mode,
        _thread_reply,
        _workflow_run,
        _allow_host,
        _stop_all,
        _goal,
        _nested_chat,
        _recreated_chat,
    ],
)
async def test_a_chat_named_in_the_body_is_loading_not_unknown(state, named):
    handler, body = named()
    status, answer = await _send(state, "POST", "/x/{mid}", handler, f"/x/{MID}", body)
    assert (status, answer.get("code")) == LOADING, answer
    assert set(state._slots) == {"chat-1-a"}


@pytest.mark.asyncio
async def test_an_approval_mode_picked_on_a_saved_row_lands_on_the_chat(state, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", FALLBACK_TIMEOUT_SECS)
    handler, body = _mode()
    pick = asyncio.create_task(_send(state, "POST", "/x", handler, None, body))
    await async_wait_until(
        lambda: owed_tabs.asked_for(state, "chat-2-b"), describe=lambda: "not asked for"
    )
    slot = _build(state, "chat-2-b")
    owed_tabs.settle(state, "chat-2-b")
    status, answer = await await_until(pick, what="the pick")
    assert (status, slot._trust) == (200, True), answer


@pytest.mark.asyncio
async def test_a_new_chat_takes_the_directory_of_a_chat_still_coming_back(state, monkeypatch):
    """The setting names the chat the person last had open; a start may still bring it back."""
    from kiro_crew.dashboard.chat_api import slot_birth_project
    from kiro_crew.dashboard.state import SlotOrigin

    asked: list[str] = []

    async def _back(st, key, _timeout):
        asked.append(key)
        _build(st, key)._origin = SlotOrigin.USER
        return owed_tabs.BUILT

    monkeypatch.setattr(owed_tabs, "wait_for_tab", _back)
    facade = "kiro_crew.dashboard.chat_handlers"
    config = SimpleNamespace(dashboard=SimpleNamespace(new_chat_previous_project=True))
    monkeypatch.setattr(f"{facade}.KiroCrewConfig", SimpleNamespace(load=lambda: config))
    monkeypatch.setattr(f"{facade}.is_owner_dashboard_request", lambda _request: True)
    monkeypatch.setattr(
        "kiro_crew.config.loader.resolve_agent_identity", lambda *_a, **_k: ("", "")
    )
    request = {"app": ""}
    source = await slot_birth_project._previous_chat_source(
        request, state, {"previous_slot": "chat-2-b"}, "", "", ""
    )
    assert asked == ["chat-2-b"]
    assert source is state._slots["chat-2-b"]


# ── Every chat ──


async def _folder(state):
    from kiro_crew.dashboard.chat_folders import api_chat_folder_delete

    state._folders = [{"id": "f1", "name": "Work"}]
    return "DELETE", "/f/{id}", api_chat_folder_delete, "/f/f1"


async def _tag(state):
    from kiro_crew.dashboard.chat_tags import api_chat_tag_delete

    state._tags = [{"id": "t1", "name": "Later"}]
    return "DELETE", "/t/{id}", api_chat_tag_delete, "/t/t1"


async def _bot_update(_state):
    from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_update

    return "PUT", "/a/{name}", api_kirocrew_agent_update, "/a/ada"


async def _bot_delete(_state):
    from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete

    return "DELETE", "/a/{name}", api_kirocrew_agent_delete, "/a/ada"


async def _disconnect(_state):
    from kiro_crew.dashboard.handlers.connections import api_connections_disconnect

    return "POST", "/c", api_connections_disconnect, "/c"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_no_wait")
@pytest.mark.parametrize("every", [_folder, _tag, _bot_update, _bot_delete, _disconnect])
async def test_a_change_to_every_chat_waits_for_the_ones_still_coming(state, every):
    method, route, handler, url = await every(state)
    status, answer = await _send(state, method, route, handler, url, {"display_name": "Ada"})
    assert (status, answer.get("code")) == LOADING, answer
    assert [f["id"] for f in state._folders] in ([], ["f1"])
    assert every is not _folder or state._folders
    assert every is not _tag or [t["id"] for t in state._tags] == ["t1"]


@pytest.mark.asyncio
async def test_a_deleted_folder_leaves_no_chat_that_comes_back_in_it(state, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", FALLBACK_TIMEOUT_SECS)
    method, route, handler, url = await _folder(state)
    delete = asyncio.create_task(_send(state, method, route, handler, url))
    await until_parked(owed_tabs._owed_of(state).ended)
    slot = _build(state, "chat-2-b")
    slot.folder_id = "f1"
    owed_tabs.end(state)
    status, answer = await await_until(delete, what="the delete")
    assert (status, slot.folder_id) == (200, ""), answer


# ── The two orders ──


def _order_files(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.chat_manual_order.config_dir", lambda: tmp_path)


@pytest.mark.asyncio
async def test_a_saved_row_can_be_dragged_and_dragged_past(state, monkeypatch, tmp_path):
    from kiro_crew.dashboard.chat_manual_order import api_chat_manual_order

    _order_files(monkeypatch, tmp_path)
    move = {"op": "move", "key": "chat-2-b", "after": "chat-3-c", "seat": ["chat-3-c", "chat-1-a"]}
    status, answer = await _send(state, "POST", "/o", api_chat_manual_order, None, move)
    assert (status, answer.get("order")) == (200, ["chat-3-c", "chat-2-b", "chat-1-a"]), answer
    gone = {"op": "move", "key": "chat-0-none", "after": None}
    status, answer = await _send(state, "POST", "/o", api_chat_manual_order, None, gone)
    assert (status, answer["code"]) == (409, "session_gone")


@pytest.mark.asyncio
async def test_pinned_rows_still_coming_back_can_be_reordered(state):
    from kiro_crew.dashboard.chat_folders import api_chat_pinned_order

    state._slots["chat-1-a"].pinned = True
    keys = ["chat-3-c", "chat-1-a", "chat-2-b"]
    status, answer = await _send(state, "POST", "/p", api_chat_pinned_order, None, {"keys": keys})
    assert (status, answer.get("order")) == (200, keys), answer
    status, answer = await _send(
        state, "POST", "/p", api_chat_pinned_order, None, {"keys": ["chat-0-none"]}
    )
    assert (status, answer["code"]) == (409, "slot_not_pinned")
    assert json.dumps(state._pinned_session_order) == json.dumps(keys)
