"""``GET /api/chat/slots/{slot}?crew_chat_id=1``: the slot's Crew API chat id.

The owner's own dashboard asks for the ``chat_`` id ``GET /v1/crew/chats`` lists for
the slot it shows; the answer carries it, or ``null`` when the list leaves the chat
out. Without the parameter, and for any caller that is not the machine owner's own
dashboard, the answer has no such key. The real handler runs on a real state; the
chat list's own row builder (``crew_api_chats._rows``) gives the id to compare with.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)
from chat_test_helpers import _make_app

from kiro_crew.dashboard import crew_api_chat_rows, crew_api_chats, crew_api_slot_chat_id
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

FIELD = "crew_chat_id"


@pytest.fixture(autouse=True)
def _gateway(_floor_monkeypatch) -> SimpleNamespace:
    """A fixed gateway secret, no Shared Crew, and a record of the threads the
    blocking reads ran on."""
    seen = SimpleNamespace(threads=[])

    def _secret() -> bytes:
        seen.threads.append(threading.current_thread())
        return b"s" * 32

    def _owner_ids(owner_id: str) -> frozenset[str]:
        seen.threads.append(threading.current_thread())
        return frozenset({owner_id} if owner_id else set())

    _floor_monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", _secret)
    _floor_monkeypatch.setattr("kiro_crew.shared_crew.owner.owner_principal_ids", _owner_ids)
    _floor_monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.crew_api_instance._instance_id", lambda: "crew-1"
    )
    _floor_monkeypatch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", lambda: [])
    return seen


def _as(user: str):
    @web.middleware
    async def _caller(request: web.Request, handler):
        request["app"] = ""
        request["user"] = user
        return await handler(request)

    return _caller


def _client(state, user: str | None = None) -> TestClient:
    app = _make_app(state)
    if user is not None:
        app.middlewares.insert(0, _as(user))
    return TestClient(TestServer(app))


async def _listed_ids(state) -> dict[str, str]:
    """Slot key -> id, as ``GET /v1/crew/chats`` lists them to the owner."""
    from kiro_crew.dashboard.slot_list_pass import shared_slot_list

    ctx = await asyncio.to_thread(crew_api_chats._Context, None, state.owner_id)
    listed = {row["id"] for row in await crew_api_chats._rows(state, ctx, titles=False)}
    source = await shared_slot_list(state, include_check_status=False, dashboard_user=False)
    ids = {
        row["key"]: crew_api_chat_rows.chat_id(ctx.key, row["history_key"])
        for row in source
        if row.get("history_key")
    }
    return {key: value for key, value in ids.items() if value in listed}


async def _read(client: TestClient, key: str, query: str = "", **kw) -> dict:
    resp = await client.get(f"/api/chat/slots/{key}{query}", **kw)
    assert resp.status == 200, await resp.text()
    return await resp.json()


@pytest.mark.asyncio
async def test_owner_gets_the_id_the_chat_list_gives(state, _gateway) -> None:
    slot = state.get_or_create_slot("plan")
    expected = (await _listed_ids(state)).get("plan")
    assert expected and expected.startswith("chat_"), (expected, slot.key)
    async with _client(state) as client:
        body = await _read(client, "plan", "?crew_chat_id=1")
        paged = await _read(client, "plan", "?limit=50&cursor=1&crew_chat_id=1")
    assert body[FIELD] == expected
    assert paged[FIELD] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_an_unlisted_chat_answers_null(state, memory_mode: str) -> None:
    state.get_or_create_slot("hidden", memory_mode=memory_mode)
    assert "hidden" not in await _listed_ids(state)
    async with _client(state) as client:
        body = await _read(client, "hidden", "?crew_chat_id=1")
    assert FIELD in body and body[FIELD] is None


@pytest.mark.asyncio
async def test_no_parameter_leaves_the_answer_as_it_was(state, monkeypatch) -> None:
    state.get_or_create_slot("plan")
    async with _client(state) as client:
        asked = await _read(client, "plan", "?crew_chat_id=1")

        async def _never(*_a, **_k):
            raise AssertionError("the chat id is read only when asked for")

        monkeypatch.setattr(crew_api_slot_chat_id, "owner_chat_id", _never)
        plain = await _read(client, "plan")
        other_value = await _read(client, "plan", "?crew_chat_id=0")
    assert FIELD not in plain and FIELD not in other_value
    assert set(asked) - set(plain) == {FIELD}
    assert {k: v for k, v in asked.items() if k != FIELD} == plain


@pytest.mark.asyncio
async def test_a_shared_crew_teammate_gets_no_key(state, monkeypatch) -> None:
    """A teammate passes the dashboard's owner gate and reads the chat; the field
    still goes to the machine owner alone."""
    monkeypatch.setattr(
        "kiro_crew.shared_crew.teammate_access.teammate_passes_owner_gate", lambda _r: True
    )
    state.get_or_create_slot("plan")
    async with _client(state, "U_TEAMMATE") as client:
        body = await _read(client, "plan", "?crew_chat_id=1")
    assert FIELD not in body


@pytest.mark.asyncio
async def test_a_pane_relayed_request_gets_no_key(state) -> None:
    state.get_or_create_slot("plan")
    async with _client(state) as client:
        body = await _read(client, "plan", "?crew_chat_id=1", headers={PANE_RELAY_MARKER: "1"})
    assert FIELD not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(("app_id", "user"), [("board", "app:grant-1"), ("", "")])
async def test_an_app_or_anonymous_caller_gets_no_field(state, app_id: str, user: str) -> None:
    state.get_or_create_slot("plan")
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", "/api/chat/slots/plan?crew_chat_id=1", app=app)
    request["app"], request["user"] = app_id, user
    assert await crew_api_slot_chat_id.slot_detail_field(request, state, "plan") == {}


@pytest.mark.asyncio
async def test_the_blocking_reads_run_off_the_loop(state, _gateway) -> None:
    state.get_or_create_slot("plan")
    _gateway.threads.clear()
    async with _client(state) as client:
        body = await _read(client, "plan", "?crew_chat_id=1")
    assert body[FIELD]
    assert _gateway.threads, "the secret and the owner ids were read"
    assert threading.main_thread() not in _gateway.threads


@pytest.mark.asyncio
async def test_a_failed_read_answers_null_and_logs_no_key(state, monkeypatch, caplog) -> None:
    state.get_or_create_slot("plan")

    async def _broken(*_a, **_k):
        raise RuntimeError("chat_deadbeef dashboard:plan")

    monkeypatch.setattr(crew_api_slot_chat_id, "owner_chat_id", _broken)
    async with _client(state) as client:
        body = await _read(client, "plan", "?crew_chat_id=1")
    assert body[FIELD] is None
    assert "RuntimeError" in caplog.text
    assert "dashboard:plan" not in caplog.text and "chat_deadbeef" not in caplog.text
