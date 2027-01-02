"""``GET /api/chat/slots`` keeps a Crew Mode root's crew members, and a mate's
sessions unless its Bot shows them in the list, out of a person's list.

Route-level: the handler is called with the rows ``serialize_slots`` would stamp,
so the one server-side filter (``crew_mode.list_view`` in
``chat_api/slot_detail.py``) is what each test exercises. Returning the rows
unfiltered from ``list_view`` reddens the first test.
"""

from __future__ import annotations

import gzip
import json
import threading
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import crew_mode
from kiro_crew.dashboard import chat_handlers, conditional_get
from kiro_crew.dashboard.handlers import source_providers

ROOT = {"key": "chat-1-1", crew_mode.ROOT_FIELD: True}
WORKER = {"key": "chat-2-2", crew_mode.WORKER_FIELD: "chat-1-1"}
PLAIN = {"key": "chat-3-3"}


@pytest.fixture
def slots_app(monkeypatch: pytest.MonkeyPatch) -> web.Application:
    async def _noop() -> None:
        return None

    monkeypatch.setattr(source_providers, "ensure_gitlab_hosts_loaded", _noop)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: False)
    state = SimpleNamespace(
        _slots={},
        slot_list_held_keys=lambda: [],
        slot_list_hold_channels=lambda: False,
        serialize_slots=lambda **_k: [dict(ROOT), dict(WORKER), dict(PLAIN)],
    )
    app = web.Application()
    app["state"] = state
    return app


async def _keys(req: web.Request) -> set[str]:
    resp = await chat_handlers.api_chat_slots(req)
    return {row["key"] for row in json.loads(resp.text)}


@pytest.mark.asyncio
async def test_a_persons_default_read_drops_crew_members(slots_app: web.Application) -> None:
    req = make_mocked_request("GET", "/api/chat/slots", app=slots_app)
    assert await _keys(req) == {"chat-1-1", "chat-3-3"}


@pytest.mark.asyncio
async def test_crew_all_keeps_the_crew_members(slots_app: web.Application) -> None:
    req = make_mocked_request("GET", "/api/chat/slots?crew=all", app=slots_app)
    assert await _keys(req) == {"chat-1-1", "chat-2-2", "chat-3-3"}


@pytest.mark.asyncio
async def test_a_long_list_is_tagged_and_packed_once_off_the_loop(
    slots_app: web.Application, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [{"key": f"chat-{n}", "title": "a session"} for n in range(200)]
    monkeypatch.setattr(slots_app["state"], "serialize_slots", lambda **_k: rows)
    loop_thread = threading.get_ident()
    work: list[tuple[str, bool]] = []

    def spy(name: str) -> None:
        real = getattr(conditional_get, name)

        def run(body: bytes) -> object:
            work.append((name, threading.get_ident() != loop_thread))
            return real(body)

        monkeypatch.setattr(conditional_get, name, run)

    async def get(**headers: str) -> web.Response:
        named = {name.replace("_", "-"): value for name, value in headers.items()}
        work.clear()
        return await chat_handlers.api_chat_slots(
            make_mocked_request("GET", "/api/chat/slots", named, app=slots_app)
        )

    spy("weak_content_etag")
    spy("gzip_bytes")
    plain = await get()
    assert [row["key"] for row in json.loads(plain.body)] == [row["key"] for row in rows]
    packed = await get(Accept_Encoding="gzip")
    assert packed.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(packed.body) == plain.body
    assert work == [("weak_content_etag", True), ("gzip_bytes", True)]

    held = {"Accept_Encoding": "gzip", "If_None_Match": packed.headers["ETag"]}
    same = await get(**held)
    assert (same.status, same.body) == (304, None)
    assert work == [("weak_content_etag", True)]
    rows[7]["title"] = "another name"
    changed = await get(**held)
    assert changed.status == 200
    assert json.loads(gzip.decompress(changed.body))[7]["title"] == "another name"


@pytest.mark.asyncio
async def test_an_agents_read_keeps_the_crew_members(slots_app: web.Application) -> None:
    req = make_mocked_request("GET", "/api/chat/slots", app=slots_app)
    req["internal_auth"] = True
    assert await _keys(req) == {"chat-1-1", "chat-2-2", "chat-3-3"}


MATE = {"key": "dm-ada", "mode": "member", "agent": "ada"}
MATE_CHILD = {"key": "chat-4-4", crew_mode.MATE_ROOT_FIELD: "dm-ada"}


def _mate_app(monkeypatch: pytest.MonkeyPatch) -> web.Application:
    """The route over a mate thread, its session and a plain row, stamped for real."""

    async def _noop() -> None:
        return None

    monkeypatch.setattr(source_providers, "ensure_gitlab_hosts_loaded", _noop)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: False)
    monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    monkeypatch.setattr(crew_mode, "_known_roots", set())

    def _serialize(**_k: object) -> list[dict[str, object]]:
        rows = [dict(MATE), {"key": "chat-4-4", "created_by": "dm-ada"}, dict(PLAIN)]
        crew_mode.stamp_rows(rows, parents={}, tree_slots=set())
        return rows

    state = SimpleNamespace(
        _slots={},
        slot_list_held_keys=lambda: [],
        slot_list_hold_channels=lambda: False,
        serialize_slots=_serialize,
    )
    app = web.Application()
    app["state"] = state
    return app


@pytest.mark.asyncio
async def test_a_persons_read_drops_a_mates_sessions_and_keeps_the_mate_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _mate_app(monkeypatch)
    req = make_mocked_request("GET", "/api/chat/slots", app=app)
    assert await _keys(req) == {"dm-ada", "chat-3-3"}


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [False, True])
async def test_crew_all_and_an_agents_read_keep_a_mates_sessions(
    monkeypatch: pytest.MonkeyPatch, agent: bool
) -> None:
    app = _mate_app(monkeypatch)
    path = "/api/chat/slots" if agent else "/api/chat/slots?crew=all"
    req = make_mocked_request("GET", path, app=app)
    if agent:
        req["internal_auth"] = True
    assert await _keys(req) == {"dm-ada", "chat-4-4", "chat-3-3"}


def test_a_session_whose_mate_thread_is_closed_stays_in_a_persons_list() -> None:
    rows = [{"key": "chat-4-4", crew_mode.MATE_ROOT_FIELD: "dm-gone"}, dict(PLAIN)]
    assert crew_mode.list_view(rows, "", agent=False) == rows
