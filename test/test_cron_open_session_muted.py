"""A script cron can ask ``POST /api/chat/slots`` to open its new session muted.

``ctx.open_session(name, muted=True)`` sends ``muted: true``. The gateway sets the
row mute on a session the cron mints, before the first frame, so the tab raises no
chime, toast or unread badge from its first turn. Any other caller is refused: the
person mutes every other tab from its own menu. A session the cron did not mint
now (an open one it names again, or a closed one it reopens) keeps the mute it has,
so a person's unmute is never undone by the next run.

Driven through the real create route, the real save on a real ``ConversationLog``
and the server's own mute rule.
"""

from __future__ import annotations

import pytest

_CRON_KEY = "cron:nightly-dispatcher"


def _make_route(tmp_path, monkeypatch, *, creator: str = _CRON_KEY):
    from unittest.mock import AsyncMock, MagicMock

    from aiohttp import web
    from chat_test_helpers import _make_ready_kiro_prerequisite

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat import api_chat_slot_create
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.recycle_background = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()

    async def _cron_creator(_request):
        return creator

    monkeypatch.setattr(chat_handlers, "cron_slot_creator", _cron_creator)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    return state, app


async def _saved_mute(state, key: str):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    slot = state._slots[key]
    slot.append("user", "run report")
    await save_slot_off_loop(state, slot)
    return bool(state.conversation_log.get_metadata(f"dashboard:{key}").get("muted"))


@pytest.mark.asyncio
@pytest.mark.parametrize("body, muted", [({"muted": True}, True), ({}, False)])
async def test_a_cron_session_opens_muted_only_when_asked(tmp_path, monkeypatch, body, muted):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.notification_coordinator import session_is_muted

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "nightly", **body})
        assert response.status == 200, await response.text()
        row = await response.json()
        on_disk = await _saved_mute(state, "nightly")

    assert {
        "reply row": bool(row.get("muted")),
        "server mute rule": session_is_muted(state, "dashboard:nightly"),
        "saved line": on_disk,
    } == {"reply row": muted, "server mute rule": muted, "saved line": muted}


@pytest.mark.asyncio
async def test_a_caller_that_is_not_a_cron_is_refused_and_nothing_is_minted(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch, creator="")
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "mine", "muted": True})
        payload = await response.json()

    assert (response.status, payload.get("code")) == (403, "muted_not_allowed")
    assert "mine" not in state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", 1, None])
async def test_a_muted_value_that_is_not_a_boolean_is_refused(tmp_path, monkeypatch, value):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "nightly", "muted": value})
        payload = await response.json()

    assert (response.status, payload.get("code")) == (400, "invalid_muted")
    assert "nightly" not in state._slots


@pytest.mark.asyncio
async def test_naming_an_open_session_again_keeps_the_person_s_unmute(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        first = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        assert first.status == 200, await first.text()
        state._slots["nightly"].muted = False
        again = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        assert again.status == 200, await again.text()

    assert state._slots["nightly"].muted is False


@pytest.mark.asyncio
async def test_reopening_a_closed_session_keeps_the_mute_its_line_holds(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        first = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        assert first.status == 200, await first.text()
        slot = state._slots["nightly"]
        slot.append("user", "run 1 report")
        slot.muted = False
        await close_slot(state, slot, slot.key)
        assert not state.conversation_log.get_metadata("dashboard:nightly").get("muted")
        reopened = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        assert reopened.status == 200, await reopened.text()

    assert state._slots["nightly"].muted is False


@pytest.mark.asyncio
@pytest.mark.parametrize("title", [{}, {"title": "Nightly"}])
async def test_the_person_can_unmute_a_new_muted_tab_before_its_first_turn(
    tmp_path, monkeypatch, title
):
    from unittest.mock import patch

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_folders import api_chat_slot_muted

    state, app = _make_route(tmp_path, monkeypatch)

    @web.middleware
    async def _person_on_patch(request: web.Request, handler):
        if request.method == "PATCH":
            request["app"] = ""
            request["user"] = "local-app"
            request["internal_auth"] = False
            request["is_dashboard_user"] = True
        return await handler(request)

    app.middlewares.append(_person_on_patch)
    app.router.add_patch("/api/chat/slots/{slot}/muted", api_chat_slot_muted)
    fences = (
        patch("kiro_crew.dashboard.chat_folders.refuse_unattributable_caller", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.member_slot_write_refused", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.deny_app_slot_access", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.app_owns_transcript", return_value=True),
        patch("kiro_crew.dashboard.chat_folders._effective_request_app", return_value=""),
    )
    with fences[0], fences[1], fences[2], fences[3], fences[4]:
        async with TestClient(TestServer(app)) as client:
            opened = await client.post(
                "/api/chat/slots", json={"name": "nightly", "muted": True, **title}
            )
            assert opened.status == 200, await opened.text()
            assert state.conversation_log.get_metadata("dashboard:nightly").get("muted") is True
            unmuted = await client.patch("/api/chat/slots/nightly/muted", json={"muted": False})
            body = await unmuted.text()

    assert unmuted.status == 200, body
    assert state._slots["nightly"].muted is False
    assert not state.conversation_log.get_metadata("dashboard:nightly").get("muted")


@pytest.mark.asyncio
async def test_a_muted_tab_whose_line_cannot_be_written_is_not_created(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers

    async def _no_write(_state, _slot, **_job):
        return False

    monkeypatch.setattr(chat_handlers, "_persist_birth_line", _no_write)
    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        payload = await response.json()

    assert (response.status, payload.get("code")) == (503, "muted_unpersisted")
    assert "nightly" not in state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("written", [True, False])
async def test_no_lookup_reaches_a_muted_tab_before_its_birth_line_commits(
    tmp_path, monkeypatch, written
):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers

    real_write = chat_handlers._persist_birth_line
    listed_during_write: list[bool] = []

    async def _watched_write(state, slot, **job):
        listed_during_write.append(
            any(s["key"] == slot.key for s in state.serialize_slots())
            or state._slots.get(slot.key) is not None
            or state.get_slot(slot.key) is not None
        )
        return await real_write(state, slot, **job) if written else False

    monkeypatch.setattr(chat_handlers, "_persist_birth_line", _watched_write)
    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "nightly", "muted": True})
        assert response.status == (200 if written else 503), await response.text()

    listed_after = any(s["key"] == "nightly" for s in state.serialize_slots())
    assert {"during the write": listed_during_write, "after": listed_after} == {
        "during the write": [False],
        "after": written,
    }
    assert "nightly" not in state._slots_under_construction


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "creator, body, write_ok, expected",
    [
        ("", {"name": "mine", "muted": True}, True, [("denied", "mine")]),
        (_CRON_KEY, {"name": "nightly", "muted": True}, True, [("allowed", "nightly")]),
        (_CRON_KEY, {"name": "nightly", "muted": True}, False, [("error", "nightly")]),
        (_CRON_KEY, {"name": "nightly"}, True, []),
    ],
)
async def test_each_muted_create_decision_is_audited(
    tmp_path, monkeypatch, creator, body, write_ok, expected
):
    from types import SimpleNamespace

    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import chat_handlers, slot_create_mute

    rows: list[dict] = []
    monkeypatch.setattr(
        slot_create_mute,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw)),
    )
    if not write_ok:

        async def _no_write(_state, _slot, **_job):
            return False

        monkeypatch.setattr(chat_handlers, "_persist_birth_line", _no_write)
    state, app = _make_route(tmp_path, monkeypatch, creator=creator)
    async with TestClient(TestServer(app)) as client:
        await client.post("/api/chat/slots", json=body)

    assert [(r["outcome"], r["resources"]) for r in rows] == expected
    if creator:
        assert {r["caller"] for r in rows} <= {creator}
    assert {r["operation"] for r in rows} <= {"chat.slot_create_muted"}
