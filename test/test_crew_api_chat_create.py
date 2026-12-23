"""``POST /v1/crew/chats``: the owner's client creates a dashboard chat.

A real dashboard state, conversation log, chat list and dashboard create; only the
engine is a double, and no chat here sends a message. The relay tests run the gateway's
own relay ingress and token auth in front.
"""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from jsonschema import Draft202012Validator

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_handlers, crew_api_auth
from kiro_crew.dashboard import crew_api_chat_create as create
from kiro_crew.dashboard import crew_api_chat_items
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_stream_route
from kiro_crew.dashboard import crew_api_chats as chats
from kiro_crew.dashboard import crew_api_conversations, crew_api_events
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import crew_api_instance, route_access, server
from kiro_crew.dashboard.chat import restore_open_slots, restore_open_slots_async
from kiro_crew.dashboard.chat_folders import api_chat_folders
from kiro_crew.dashboard.crew_api_contract_refusals import contract_refusals_middleware
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, ConversationStore
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers import sessions
from kiro_crew.dashboard.kiro_relay import ingress as relay_ingress
from kiro_crew.dashboard.kiro_relay.caller import RELAY_REMOTE, CrewKind, HostBinding
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.server_runtime.crewmate_prune import _register_crewmate_prune_gate
from kiro_crew.dashboard.slot_persistence import restore_inputs
from kiro_crew.dashboard.slowloris import reject_compressed_body_middleware
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.history import ConversationLog
from kiro_crew.relay_client import lease
from kiro_crew.sel import SecurityEventLog
from kiro_crew.shared_crew import owner as shared_owner
from kiro_crew.shared_crew import people, preview, teammate_access
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, Provenance
from kiro_crew.shared_crew.identity import publish_actor, tailnet_principal
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

OWNER = "U_HOST_OWNER"
KEY = {"Idempotency-Key": "one-chat"}
ROOT = Path(__file__).resolve().parents[1]
_SPEC = ROOT / "docs/request-for-change/assets/crew-api"


class _Crew:
    #: The frames read so far (:func:`_frames`).
    sent: list[str]

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.starts = 0
        self.state = self.start()
        self.http: Any = None

    def start(self) -> Any:
        """A dashboard state over this test's data home, as a gateway start makes one."""
        state = _make_state(self.tmp_path)
        state.owner_id = OWNER
        state.context_builder = state.consolidator = state._hook_store = state.slack_client = None
        state.broadcast_ws = MagicMock()
        state.open_slots_restored = True
        # A chat's key holds its second, and a real start takes longer than one. Starts in
        # one second here would give two chats one key.
        self.starts += 1
        state._slot_counter = 100 * self.starts
        # Where a gateway keeps it, beside what the create's agent pick writes.
        state.conversation_log = ConversationLog()
        # A gateway has its id from its start.
        crew_api_instance._instance_id()
        return state

    async def post(
        self, body: Any = None, *, status: int = 201, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        sent = {} if body is None else body
        raw = sent if isinstance(sent, (bytes, str)) else json.dumps(sent)
        typed = {"Content-Type": "application/json", **(headers or {})}
        resp = await self.http.post(names.PATH, data=raw, headers=typed)
        answer = await resp.json()
        assert resp.status == status, answer
        return answer

    async def refused(self, body: Any, status: int, code: str, **sent: Any) -> None:
        """*body* is refused with *code*, and no chat is there after it."""
        answer = await self.post(body, status=status, **sent)
        assert answer["error"]["code"] == code
        assert self.state._slots == {} and self.lines() == []

    def restart(self) -> None:
        """A fresh gateway process over the same data home: no periodic save ran."""
        self.state = self.http.app._state["state"] = self.start()
        self.http.app._state[idem.STORE_KEY] = idem.IdempotencyStore(
            directory=self.tmp_path / "idem"
        )
        restore_open_slots(self.state)

    def nothing_kept(self) -> bool:
        """No answer is kept for any key, on disk or in memory, and no request holds one."""
        store = self.http.app[idem.STORE_KEY]
        kept = [path for path in (self.tmp_path / "idem").rglob("*") if path.is_file()]
        return not (kept or store.unwritten or store.claims)

    async def listed(self) -> list[dict[str, Any]]:
        resp = await self.http.get(names.PATH)
        return (await resp.json())["data"]

    def lines(self) -> list[dict[str, Any]]:
        """The saved metadata of every chat on disk."""
        rows = [
            json.loads(line)
            for path in self.tmp_path.rglob("*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        return [row for row in rows if row.get("_type") == "metadata"]


@web.middleware
async def _identity(request: web.Request, handler):
    request["app"] = request.headers.get("X-Test-App", "")
    request["user"] = request.headers.get("X-Test-User", OWNER)
    request["is_dashboard_user"] = True
    if request.headers.get("X-Test-Grant"):
        request["app"] = "local-grant:g1"
        request[CREDENTIAL_KEY] = SimpleNamespace(grant_id="g1")
    return await handler(request)


def _app(crew: _Crew, *chain: Any) -> web.Application:
    """The routes behind *chain*, or behind :func:`_identity` when none is given."""
    app = web.Application(middlewares=chain or [_identity])
    app["state"] = crew.state
    app["allowed_origins"] = set()
    app[idem.STORE_KEY] = idem.IdempotencyStore(directory=crew.tmp_path / "idem")
    app.router.add_post(names.PATH, create.api_chat_create)
    app.router.add_get(names.PATH, chats.api_chats)
    app[CONVERSATIONS_KEY] = ConversationStore(directory=crew.tmp_path / "conversations")
    app.router.add_get(names.ITEMS_PATH, crew_api_chat_items.api_chat_items)
    app.router.add_get(crew_api_chat_stream_route.PATH, crew_api_chat_stream_route.api_chat_stream)
    app.router.add_get("/v1/crew/events", crew_api_events.api_events)
    app.router.add_get("/api/chat/slots", chat_handlers.api_chat_slots)
    app.router.add_get("/api/chat/slots/{slot}", chat_handlers.api_chat_slot_detail)
    app.router.add_delete("/api/chat/slots/{slot}", chat_handlers.api_chat_slot_delete)
    app.router.add_post("/api/chat/slots/{slot}/resume", chat_handlers.api_chat_slot_resume)
    app.router.add_post("/api/chat/slots/{slot}/stop", chat_handlers.api_chat_slot_stop)
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    app.router.add_get("/api/chat/folders", api_chat_folders)
    app.router.add_get("/api/sessions", sessions.api_sessions)
    app.router.add_get("/api/sessions/search", sessions.api_sessions_search)
    return app


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *a, **k: None)
    crew = _Crew(tmp_path)
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        yield crew
    people.reset_for_tests()


@pytest.fixture
def seen(monkeypatch) -> list[web.Request]:
    """The requests this route hands to the dashboard's own create."""
    requests: list[web.Request] = []
    real = chat_handlers.api_chat_slot_create

    async def _create(request: web.Request) -> web.StreamResponse:
        requests.append(request)
        return await real(request)

    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", _create)
    return requests


async def _reached(event: asyncio.Event, request: asyncio.Future[Any]) -> None:
    """Wait until *request* sets *event*; one that ends without it fails with its answer."""
    waiting = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait(
            {waiting, request}, timeout=default_timeout(), return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        waiting.cancel()
    if event.is_set():
        return
    assert request.done(), "the request neither reached the event nor ended"
    answer = request.result()
    if not isinstance(answer, bytes):
        answer = f"{answer.status} {await answer.text()}"
    pytest.fail(f"the request ended before the event: {answer!r}")


# ── what is made ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["", "{}", " {} "])
async def test_an_empty_body_makes_a_plain_empty_chat(crew, body) -> None:
    made = await crew.post(body)
    assert await crew.listed() == [made]
    assert made["title"] is None and made["status"] == "idle" and made["last_speaker"] is None
    assert made["id"].startswith(names.ID_PREFIX)
    [slot] = crew.state._slots.values()
    assert slot.folder_id == "" and slot.agent_kind == "template" and slot.messages == []
    assert len(crew.lines()) == 1


@pytest.mark.asyncio
async def test_the_chat_is_persistent_when_the_owner_defaults_to_temporary(crew) -> None:
    (crew.tmp_path / "config.json").write_text(
        json.dumps({"dashboard": {"default_memory_mode": "temporary"}}), encoding="utf-8"
    )
    assert KiroCrewConfig.load().dashboard.default_memory_mode == "temporary"
    made = await crew.post()
    [slot] = crew.state._slots.values()
    assert slot.memory_mode == "persistent" and await crew.listed() == [made]


@pytest.mark.asyncio
async def test_the_id_works_at_once(crew) -> None:
    made = await crew.post()
    items = await crew.http.get(names.ITEMS_PATH.replace("{chat_id}", made["id"]))
    assert items.status == 200 and (await items.json())["data"] == []
    # The chat is found: it is only that no turn runs yet.
    stream = await crew.http.get(crew_api_chat_stream_route.PATH.replace("{chat_id}", made["id"]))
    assert (await stream.json())["error"]["code"] == "turn_not_running"


# ── what is refused, before anything is made ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "not json",
        b"\xff\xfe",
        "[" * 50_000,
        [],
        "null",
        "0",
        {"title": "x"},
        {"model": "auto"},
        {"agent": "kirocrew"},
        {"folder": "f1"},
        {"folder_id": "f1"},
        {"name": "c1"},
        {"key": "c1"},
        {"project": "/tmp"},
        {"workspace": "default"},
        {"memory_mode": "incognito"},
    ],
    ids=lambda body: repr(body)[:30],
)
async def test_any_other_body_is_400(crew, seen, body) -> None:
    await crew.refused(body, 400, "invalid_request")
    assert seen == []


@pytest.mark.asyncio
async def test_a_body_past_its_bound_is_413(crew, seen, monkeypatch) -> None:
    monkeypatch.setattr(create, "BODY_MAX", 20)
    await crew.refused({"title": "x" * 40}, 413, "payload_too_large")
    assert seen == []


#: What a request with a body can say it is, and whether it is taken for JSON.
TYPES = {
    "application/json": True,
    "application/json; charset=utf-8": True,
    "application/merge-patch+json": True,
    "text/plain": False,
    None: False,
    "application/x-www-form-urlencoded": False,
    "multipart/form-data; boundary=b": False,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [names.PATH, "/api/chat/slots"])
@pytest.mark.parametrize(("kind", "taken"), TYPES.items())
async def test_a_body_not_declared_json_is_415_as_in_the_dashboard(
    crew, seen, path, kind, taken
) -> None:
    crew.http.app.router._frozen = False
    crew.http.app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    sent = {"headers": {"Content-Type": kind}} if kind else {}
    resp = await crew.http.post(path, data=b"{}", skip_auto_headers=["Content-Type"], **sent)
    answer = await resp.json()
    if taken:
        assert resp.status < 300, answer
        return
    assert resp.status == 415 and crew.state._slots == {}
    if path == names.PATH:
        assert answer["error"]["code"] == "unsupported_media_type"
        assert answer["error"]["type"] == "invalid_request_error"
        assert resp.headers["X-Request-Id"] == answer["error"]["request_id"]
        assert seen == []


@pytest.mark.asyncio
async def test_a_request_with_no_body_needs_no_content_type(crew) -> None:
    resp = await crew.http.post(names.PATH, skip_auto_headers=["Content-Type"])
    assert resp.status == 201


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["", "Content-Type: application/json\r\n"])
@pytest.mark.parametrize(
    ("chunks", "json_status", "status"),
    [
        (b"0\r\n\r\n", 201, 201),
        (b"2\r\n{}\r\n0\r\n\r\n", 201, 415),
        (b"1\r\nx\r\n0\r\n\r\n", 400, 415),
        (b"15\r\n" + b" " * 21 + b"\r\n0\r\n\r\n", 413, 413),
    ],
)
async def test_a_chunked_body_is_judged_by_what_it_holds(
    crew, monkeypatch, kind, chunks, json_status, status
) -> None:
    """Its bytes arrive after the route has begun, as from a client that streams."""
    monkeypatch.setattr(create, "BODY_MAX", 20)
    begun = asyncio.Event()
    real = create._would_be_listed
    monkeypatch.setattr(create, "_would_be_listed", lambda *a, **k: begun.set() or real(*a, **k))
    server = crew.http.server
    reader, writer = await asyncio.open_connection(server.host, server.port)
    head = f"POST {names.PATH} HTTP/1.1\r\nHost: {server.host}:{server.port}\r\n{kind}"
    writer.write(f"{head}Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n".encode())
    reading = asyncio.ensure_future(reader.read())
    try:
        await _reached(begun, reading)
        writer.write(chunks)
        answer = await await_until(reading, what="the answer")
    finally:
        writer.close()
    assert int(answer.split(b" ", 2)[1]) == (json_status if kind else status), answer


@pytest.mark.asyncio
async def test_the_callers_content_type_does_not_reach_the_dashboards_create(crew, seen) -> None:
    kind = "application/json; charset=utf-16"
    await crew.post("{}".encode("utf-16"), headers={"content-type": kind})
    [request] = seen
    assert request.headers.getall("Content-Type") == ["application/json"]
    assert request.charset is None


@pytest.mark.asyncio
async def test_a_create_while_the_saved_chats_are_opened_makes_nothing(crew, seen) -> None:
    crew.state.restoring_open_slots = True
    await crew.refused({}, 503, "instance_unavailable", headers=KEY)
    assert seen == []
    crew.state.restoring_open_slots = False
    await crew.post({}, headers=KEY)


# ── a create around the start-up restore ─────────────────────────────────────


def _locked_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another program holds the list of open chats: no read of it, old or new, works."""
    real = Path.read_text

    def _read(self: Path, *args: Any, **kw: Any) -> str:
        if self.name.startswith(restore_inputs.OPEN_SLOTS_FILE):
            raise PermissionError(errno.EACCES, "in use")
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "read_text", _read)


@pytest.mark.asyncio
async def test_a_start_that_could_not_read_the_list_does_not_stop_a_create(
    crew, monkeypatch
) -> None:
    old = await crew.post()
    with monkeypatch.context() as locked:
        _locked_list(locked)
        crew.restart()
    assert crew.state.open_slots_restored is False and await crew.listed() == []
    made = await crew.post({}, headers=KEY)
    crew.restart()
    assert {row["id"] for row in await crew.listed()} == {old["id"], made["id"]}


@pytest.mark.asyncio
async def test_a_list_that_stays_unreadable_is_503_and_is_not_changed(crew, monkeypatch) -> None:
    old = await crew.post()
    saved = (crew.tmp_path / restore_inputs.OPEN_SLOTS_FILE).read_bytes()
    with monkeypatch.context() as locked:
        _locked_list(locked)
        crew.restart()
        for _ in range(2):
            answer = await crew.post({}, status=503, headers=KEY)
            assert answer["error"]["code"] == "instance_unavailable" and crew.nothing_kept()
        assert (crew.tmp_path / restore_inputs.OPEN_SLOTS_FILE).read_bytes() == saved
    made = await crew.post({}, headers=KEY)
    crew.restart()
    assert {old["id"], made["id"]} <= {row["id"] for row in await crew.listed()}


@pytest.mark.asyncio
async def test_a_create_before_the_restore_starts_keeps_the_saved_chats(crew) -> None:
    old = await crew.post()
    crew.state = crew.http.app._state["state"] = crew.start()
    crew.state.open_slots_restored = False
    made = await crew.post({}, headers=KEY)
    saved = json.loads((crew.tmp_path / restore_inputs.OPEN_SLOTS_FILE).read_text("utf-8"))
    assert len(saved["keys"]) == 2
    await restore_open_slots_async(crew.state)
    assert {row["id"] for row in await crew.listed()} == {old["id"], made["id"]}
    crew.restart()
    assert {row["id"] for row in await crew.listed()} == {old["id"], made["id"]}


@pytest.mark.asyncio
async def test_a_restore_that_starts_during_a_create_is_503(crew, monkeypatch) -> None:
    real = create._through_the_dashboard

    async def _then_the_restore(template: web.Request) -> Any:
        response = await real(template)
        crew.state.restoring_open_slots = True
        return response

    with monkeypatch.context() as starting:
        starting.setattr(create, "_through_the_dashboard", _then_the_restore)
        first = await _not_saved(crew)
    crew.state.restoring_open_slots = False
    assert (await crew.post({}, headers=KEY))["id"] != first["id"]


# ── one key, one chat, while the gateway runs ────────────────────────────────


@pytest.mark.asyncio
async def test_a_retry_gets_the_first_chat(crew) -> None:
    first = await crew.post({}, headers=KEY)
    assert await crew.post("", headers=KEY) == first
    assert await crew.listed() == [first]
    # Without the key it is another request.
    assert (await crew.post())["id"] != first["id"]


@pytest.mark.asyncio
async def test_two_at_once_make_one_chat(crew) -> None:
    answers = await asyncio.gather(*(crew.http.post(names.PATH, headers=KEY) for _ in range(4)))
    assert sorted({resp.status for resp in answers}) in ([201], [201, 409])
    assert len(crew.state._slots) == len(crew.lines()) == 1


@pytest.mark.asyncio
async def test_a_client_that_leaves_gets_its_chat_on_a_retry(crew, monkeypatch) -> None:
    entered, go = asyncio.Event(), asyncio.Event()
    real = create._through_the_dashboard

    async def _slow(template: web.Request) -> Any:
        entered.set()
        await go.wait()
        return await real(template)

    monkeypatch.setattr(create, "_through_the_dashboard", _slow)
    # A gateway does not cancel a handler whose client left; aiohttp's test server does.
    crew.http.server.runner.server.handler_cancellation = False
    left = asyncio.ensure_future(crew.http.post(names.PATH, headers=KEY))
    try:
        await _reached(entered, left)
        left.cancel()
        await asyncio.gather(left, return_exceptions=True)
    finally:
        go.set()
    await async_wait_until(lambda: not crew.http.app[idem.STORE_KEY].claims)
    # Made with nobody there to read the answer; the retry gets that chat.
    [first] = await crew.listed()
    assert await crew.post({}, headers=KEY) == first
    assert await crew.listed() == [first]


# ── a create that stops half way: no chat, or one empty chat ─────────────────


def _no_write(monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    """The disk is full for every file whose name ends in *suffix*."""
    real = os.replace

    def _replace(src: Any, dst: Any, **kw: Any) -> None:
        if str(dst).endswith(suffix):
            raise OSError(errno.ENOSPC, "no space")
        real(src, dst, **kw)

    monkeypatch.setattr(os, "replace", _replace)


@pytest.mark.asyncio
async def test_a_write_that_fails_before_the_chat_is_made_leaves_none(crew, monkeypatch) -> None:
    with monkeypatch.context() as full:
        _no_write(full, ".jsonl")
        await crew.refused({}, 503, "instance_unavailable", headers=KEY)
    made = await crew.post({}, headers=KEY)
    assert await crew.listed() == [made] and len(crew.lines()) == 1


@pytest.mark.asyncio
async def test_a_restart_right_after_the_201_opens_the_chat_again(crew) -> None:
    made = await crew.post({}, headers=KEY)
    # A start reads what the create itself wrote.
    crew.restart()
    assert [row["id"] for row in await crew.listed()] == [made["id"]]
    resp = await crew.http.get(names.ITEMS_PATH.replace("{chat_id}", made["id"]))
    assert resp.status == 200
    assert await crew.post({}, headers=KEY) == made


async def _not_saved(crew: _Crew) -> dict[str, Any]:
    """A create whose open chats are not on disk: 503, one chat, nothing kept. The chat."""
    answer = await crew.post({}, status=503, headers=KEY)
    assert answer["error"]["code"] == "instance_unavailable"
    assert crew.nothing_kept()
    [chat] = await crew.listed()
    return chat


@pytest.mark.asyncio
async def test_open_chats_that_cannot_be_saved_are_503_and_a_retry_makes_another(
    crew, monkeypatch
) -> None:
    with monkeypatch.context() as full:
        _no_write(full, "open_slots.json")
        first = await _not_saved(crew)
    made = await crew.post({}, headers=KEY)
    assert made["id"] != first["id"] and not crew.nothing_kept()
    assert {row["id"] for row in await crew.listed()} == {first["id"], made["id"]}


@pytest.mark.asyncio
async def test_a_retry_after_a_failed_save_and_a_restart_gets_a_chat_that_works(
    crew, monkeypatch
) -> None:
    with monkeypatch.context() as full:
        _no_write(full, "open_slots.json")
        await crew.http.post(names.PATH, headers=KEY)
    crew.restart()
    assert await crew.listed() == []
    made = await crew.post({}, headers=KEY)
    assert await crew.listed() == [made]
    items = await crew.http.get(names.ITEMS_PATH.replace("{chat_id}", made["id"]))
    assert items.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read",
    [
        {"side_effect": restore_inputs.OpenSlotsUnreadable("x")},
        {"return_value": None},
        {"return_value": ([], {})},
    ],
    ids=["unreadable", "damaged", "without the chat"],
)
async def test_open_chats_that_cannot_be_read_back_are_503(crew, monkeypatch, read) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(restore_inputs, "open_slot_snapshot_in", MagicMock(**read))
        first = await _not_saved(crew)
    assert (await crew.post({}, headers=KEY))["id"] != first["id"]


@pytest.mark.asyncio
async def test_a_save_that_raises_is_503(crew, monkeypatch) -> None:
    broken = MagicMock(side_effect=RuntimeError("x"))
    monkeypatch.setattr(crew.state, "_persist_open_slots", broken)
    await _not_saved(crew)


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", ["before the write", "after the write"])
async def test_a_chat_closed_while_it_is_saved_is_404(crew, monkeypatch, closed) -> None:
    real = crew.state._persist_open_slots

    def _save() -> None:
        if closed == "after the write":
            real()
        crew.state._slots.clear()
        if closed == "before the write":
            real()

    with monkeypatch.context() as closing:
        closing.setattr(crew.state, "_persist_open_slots", _save)
        gone = await crew.post({}, status=404, headers=KEY)
    assert gone["error"]["code"] == "not_found" and crew.nothing_kept()
    await crew.post({}, headers=KEY)


@pytest.mark.asyncio
async def test_an_answer_that_cannot_be_kept_on_disk_still_answers_the_retry(
    crew, monkeypatch
) -> None:
    monkeypatch.setattr(
        idem.IdempotencyStore, "save", MagicMock(side_effect=OSError(errno.ENOSPC, "no space"))
    )
    made = await crew.post({}, headers=KEY)
    assert await crew.post({}, headers=KEY) == made
    assert len(crew.lines()) == 1


@pytest.mark.asyncio
async def test_a_create_that_fails_after_its_write_leaves_at_most_an_empty_chat(
    crew, monkeypatch
) -> None:
    from kiro_crew import crew_mode

    with monkeypatch.context() as broken:
        broken.setattr(crew_mode, "stamp_for_switch", MagicMock(side_effect=RuntimeError("x")))
        answer = await crew.post({}, status=503, headers=KEY)
    assert answer["error"]["code"] == "instance_unavailable"
    assert crew.state._slots == {} and len(crew.lines()) <= 1
    made = await crew.post({}, headers=KEY)
    assert await crew.listed() == [made] and len(crew.lines()) <= 2


@pytest.mark.asyncio
async def test_a_chat_closed_before_the_answer_is_404(crew, monkeypatch) -> None:
    real = create._through_the_dashboard

    async def _closed(template: web.Request) -> Any:
        response = await real(template)
        crew.state._slots.clear()
        return response

    with monkeypatch.context() as closing:
        closing.setattr(create, "_through_the_dashboard", _closed)
        gone = await crew.post({}, status=404, headers=KEY)
    assert gone["error"]["code"] == "not_found"
    await crew.post({}, headers=KEY)


@pytest.mark.asyncio
async def test_a_chat_that_cannot_be_read_back_stays_in_the_list(crew, monkeypatch) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(create, "_row", AsyncMock(side_effect=OSError("x")))
        answer = await crew.post({}, status=503, headers=KEY)
    assert answer["error"]["code"] == "instance_unavailable"
    assert len(await crew.listed()) == 1


@pytest.mark.asyncio
async def test_an_open_chat_the_list_leaves_out_is_not_called_closed(crew, monkeypatch) -> None:
    """Such as one the owner turned to Incognito since the create."""
    real = chat_handlers.api_chat_slot_create

    async def _then_incognito(request: web.Request) -> web.StreamResponse:
        made = await real(request)
        [slot] = crew.state._slots.values()
        slot._pending_memory_mode = "incognito"
        return made

    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", _then_incognito)
    answer = await crew.post({}, status=503, headers=KEY)
    assert answer["error"]["code"] == "instance_unavailable"
    assert len(crew.state._slots) == 1 and crew.nothing_kept()


@pytest.mark.asyncio
async def test_a_chat_list_that_cannot_be_read_makes_nothing(crew, seen, monkeypatch) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(chats, "_Context", MagicMock(side_effect=OSError("x")))
        await crew.refused({}, 503, "instance_unavailable", headers=KEY)
    assert seen == []
    await crew.post({}, headers=KEY)


# ── the ceiling on live chats ────────────────────────────────────────────────


def _filled(crew: _Crew, count: int) -> None:
    """*count* live chats, counted by the gateway's own count and never listed."""
    for n in range(count):
        crew.state.begin_slot_construction(f"chat-{n}-1")
    assert crew.state.live_slot_count() == count


@pytest.mark.asyncio
@pytest.mark.parametrize(("live", "status"), [(499, 201), (500, 429), (501, 429)])
async def test_a_create_stops_at_the_live_chat_ceiling(crew, seen, live, status) -> None:
    assert MAX_LIVE_SLOTS == 500
    _filled(crew, live)
    resp = await crew.http.post(names.PATH, headers=KEY)
    answer = await resp.json()
    assert resp.status == status, answer
    if status == 201:
        assert crew.state.live_slot_count() == 500
        return
    _contract(resp, answer, 429, "concurrency_limit")
    assert answer["error"]["limit"] == "turns" and answer["error"]["type"] == "rate_limit_error"
    assert resp.headers["Retry-After"] == str(answer["error"]["retry_after"]) == "5"
    assert seen == [] and crew.lines() == [] and crew.nothing_kept()
    assert crew.state._slots == {} and crew.state.live_slot_count() == live


@pytest.mark.asyncio
async def test_two_creates_for_the_last_place_make_one_chat(crew, monkeypatch) -> None:
    """The first is held in the dashboard's create until the second is in it or answered."""
    _filled(crew, MAX_LIVE_SLOTS - 1)
    real = chat_handlers.api_chat_slot_create
    first_in, second_done = asyncio.Event(), asyncio.Event()

    async def _held(request: web.Request) -> web.StreamResponse:
        if first_in.is_set():
            second_done.set()
        first_in.set()
        await second_done.wait()
        return await real(request)

    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", _held)
    first = asyncio.ensure_future(crew.http.post(names.PATH, headers=KEY))
    try:
        await _reached(first_in, first)
        second = await crew.http.post(names.PATH, headers={idem.HEADER: "another-chat"})
        # The place is in the count every other check of the ceiling reads.
        held = crew.state.live_slot_count()
    finally:
        second_done.set()
    made = await await_until(first, what="the first create")
    assert (made.status, second.status, held) == (201, 429, MAX_LIVE_SLOTS)
    assert len(crew.state._slots) == 1 and crew.state.live_slot_count() == MAX_LIVE_SLOTS


@pytest.mark.asyncio
async def test_a_registered_chat_and_its_place_are_not_both_counted(crew, monkeypatch) -> None:
    _filled(crew, MAX_LIVE_SLOTS - 2)
    real = chat_handlers.api_chat_slot_create
    made, go = asyncio.Event(), asyncio.Event()

    async def _slow_end(request: web.Request) -> web.StreamResponse:
        response = await real(request)
        if not made.is_set():
            made.set()
            await go.wait()
        return response

    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", _slow_end)
    first = asyncio.ensure_future(crew.http.post(names.PATH))
    try:
        await _reached(made, first)
        second = await crew.http.post(names.PATH)
    finally:
        go.set()
    ended = await await_until(first, what="the first create")
    assert (ended.status, second.status) == (201, 201)
    assert crew.state.live_slot_count() == MAX_LIVE_SLOTS


@pytest.mark.asyncio
async def test_a_restart_keeps_no_held_place(crew, monkeypatch) -> None:
    """The held create ends with its gateway, so it makes no chat in the next one."""
    _filled(crew, MAX_LIVE_SLOTS - 2)
    saved = await crew.post()
    real = chat_handlers.api_chat_slot_create
    entered, go = asyncio.Event(), asyncio.Event()

    async def _held(request: web.Request) -> web.StreamResponse:
        if entered.is_set():
            return await real(request)
        entered.set()
        await go.wait()
        raise RuntimeError("its gateway is gone")

    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", _held)
    held = asyncio.ensure_future(crew.http.post(names.PATH))
    try:
        await _reached(entered, held)
        assert crew.state.live_slot_count() == MAX_LIVE_SLOTS
        crew.restart()
        assert crew.state.live_slot_count() == 1
        made = await crew.post()
    finally:
        go.set()
    assert (await await_until(held, what="the held create")).status == 503
    assert {row["id"] for row in await crew.listed()} == {saved["id"], made["id"]}
    assert crew.state.live_slot_count() == 2


@pytest.mark.asyncio
async def test_at_the_ceiling_a_retry_gets_its_chat_and_a_close_makes_room(
    crew, monkeypatch
) -> None:
    _filled(crew, MAX_LIVE_SLOTS - 1)
    first = await crew.post({}, headers=KEY)
    assert await crew.post({}, headers=KEY) == first
    other = {idem.HEADER: "another-chat"}
    await crew.post({}, status=429, headers=other)
    assert await crew.post({}, headers=KEY) == first
    assert crew.state.live_slot_count() == MAX_LIVE_SLOTS
    [key] = crew.state._slots
    assert (await crew.http.delete(f"/api/chat/slots/{key}")).status == 200
    # The refusal was not kept for the key.
    second = await crew.post({}, headers=other)
    assert second["id"] != first["id"]
    assert crew.state.live_slot_count() == MAX_LIVE_SLOTS


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["raises", "refused", "after the chat is registered"])
async def test_a_create_that_fails_gives_its_place_back(crew, monkeypatch, fails) -> None:
    from kiro_crew import crew_mode

    _filled(crew, MAX_LIVE_SLOTS - 1)
    held: list[int] = []

    async def _fail(request: web.Request) -> web.StreamResponse:
        held.append(crew.state.live_slot_count())
        if fails == "raises":
            raise RuntimeError("x")
        body = {"error": "no", "code": "agent_choice_unavailable"}
        return web.json_response(body, status=409)

    with monkeypatch.context() as broken:
        if fails == "after the chat is registered":
            failing = MagicMock(side_effect=RuntimeError("x"))
            broken.setattr(crew_mode, "stamp_for_switch", failing)
        else:
            broken.setattr(chat_handlers, "api_chat_slot_create", _fail)
        await crew.post({}, status=409 if fails == "refused" else 503, headers=KEY)
    assert held in ([], [MAX_LIVE_SLOTS])
    assert crew.state._slots == {}
    assert crew.state.live_slot_count() == MAX_LIVE_SLOTS - 1
    await crew.post({}, headers=KEY)


# ── who ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Test-User", "X-Test-Grant", "X-Test-App"])
async def test_anyone_but_the_machine_owner_is_403(crew, seen, header) -> None:
    await crew.refused({}, 403, "owner_only", headers={header: "someone-else"})
    assert seen == []


@pytest.mark.asyncio
async def test_a_teammate_who_passes_the_owner_gate_is_403(crew, seen, monkeypatch) -> None:
    monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda request: True)
    await crew.refused({}, 403, "owner_only", headers={"X-Test-User": "a-teammate"})
    assert seen == []


@pytest.mark.asyncio
async def test_the_create_is_the_callers_own_request(crew, seen) -> None:
    await crew.post({}, headers=KEY)
    [request] = seen
    assert request["user"] == OWNER and request["app"] == ""
    assert request.remote == "127.0.0.1" and idem.HEADER not in request.headers


@web.middleware
async def _tailnet(request: web.Request, handler):
    """Record the Tailscale login the request came from, as token auth does."""
    actor = await publish_actor(request, trust=None, serve_peer=None)
    login = request.headers["X-Test-Tailnet"]
    person = tailnet_principal(login, "node-1", Provenance.TAILSCALE_SERVE)
    request[ACTOR_REQUEST_KEY] = dataclasses.replace(actor, principal=person)
    return await handler(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("login", ["someone@example.com", "owner@example.com"])
async def test_a_login_the_gateway_does_not_know_as_the_owners_is_403(crew, seen, login) -> None:
    """The gateway does not learn the owner's own Tailscale login. That is a known gap, not
    a rule: a fix of it makes the owner's own login a 201.
    """
    async with TestClient(TestServer(_app(crew, _identity, _tailnet))) as client:
        resp = await client.post(names.PATH, headers={**KEY, "X-Test-Tailnet": login})
        assert resp.status == 403, "kirodotdev/KiroCrew#31439 is fixed? Then expect 201 here"
        assert (await resp.json())["error"]["code"] == "owner_only"
    assert seen == [] and crew.state._slots == {}
    await crew.post({}, headers=KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"title": "x"}, "not json"])
async def test_nothing_is_made_while_shared_crew_is_on(crew, seen, monkeypatch, body) -> None:
    with monkeypatch.context() as on:
        on.setattr(preview, "preview_enabled", lambda: True)
        on.setattr(chats, "_Context", MagicMock(side_effect=AssertionError("asked first")))
        for _ in range(2):
            answer = await crew.post(body, status=422, headers=KEY)
            assert answer["error"]["code"] == "capability_unavailable"
            assert "Shared Crew" in answer["error"]["message"]
        assert "capability_unavailable" in _spec_errors()["422"]
        # Who is refused as not the owner is not told about Shared Crew.
        await crew.refused({}, 403, "owner_only", headers={"X-Test-User": "someone-else"})
    assert seen == [] and crew.state._slots == {} and crew.lines() == [] and crew.nothing_kept()
    # The key is free.
    await crew.post({}, headers=KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chain", "sent", "broken", "status"),
    [
        ((), {}, None, 201),
        ((), {}, "shared_crew_on", 422),
        ((_tailnet,), {"X-Test-Tailnet": "someone@example.com"}, None, 403),
        # Known gap: the owner's own Tailscale login is not recognized.
        ((_tailnet,), {"X-Test-Tailnet": "owner@example.com"}, None, 403),
        ((), {}, "owner_ids_unreadable", 503),
        ((), {}, "shared_crew_unreadable", None),
    ],
    ids=["owner", "shared-crew-on", "other-login", "own-login", "no-owner-ids", "no-preview"],
)
async def test_capabilities_say_the_create_is_served_only_to_a_caller_it_serves(
    crew, monkeypatch, chain, sent, broken, status
) -> None:
    """Every refusal by caller or by setting; one that cannot be judged is ``false``."""
    unreadable = MagicMock(side_effect=OSError("denied"))
    if broken == "owner_ids_unreadable":
        monkeypatch.setattr(shared_owner, "owner_principal_ids", unreadable)
    elif broken:
        asked = unreadable if broken == "shared_crew_unreadable" else lambda: True
        monkeypatch.setattr(preview, "preview_enabled", asked)
    monkeypatch.setattr(crew_api_instance, "usable_models_off_loop", AsyncMock(return_value=[]))
    audited = AsyncMock()
    monkeypatch.setattr(crew_api_conversations, "audit", audited)
    # A data home with no id yet: the read must not make one.
    (crew.tmp_path / lease.INSTANCE_ID_FILE).unlink()
    before = sorted(crew.tmp_path.rglob("*"))
    app = _app(crew, _identity, *chain)
    app.router.add_get(crew_api_instance.CAPABILITIES_PATH, crew_api_instance.api_capabilities)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(crew_api_instance.CAPABILITIES_PATH, headers=sent)
        assert resp.status == 200, await resp.text()
        features = (await resp.json())["features"]
        assert features["chat_create"] is (status == 201)
        assert features["background"] and features["file_uploads"]
        # The read left nothing: no file, no chat, no key and no audit row of the create.
        assert sorted(crew.tmp_path.rglob("*")) == before
        assert crew.state._slots == {} and crew.nothing_kept() and not audited.await_count
        if status is not None:
            assert (await client.post(names.PATH, headers=sent)).status == status


async def _relayed(
    crew: _Crew, kind: CrewKind, user: str, *, capabilities: bool = False
) -> tuple[int, Any]:
    ingress = relay_ingress.RelayIngress(enabled=True)
    owner = {"owner_user_id": OWNER} if kind is CrewKind.PERSONAL else {}
    ingress.bind_host(HostBinding(crew_kind=kind, **owner))
    app = _app(
        crew,
        relay_ingress.relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
        token_auth_middleware(port=5476),
    )
    app[relay_ingress.RELAY_INGRESS_APP_KEY] = ingress
    path = crew_api_instance.CAPABILITIES_PATH
    app.router.add_get(path, crew_api_instance.api_capabilities)
    async with TestClient(TestServer(app)) as client:
        sent = ingress.stamp_headers([], relay_user=user)
        ask = client.get(path, headers=sent) if capabilities else None
        resp = await (ask or client.post(names.PATH, headers=sent))
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_personal_crews_owner_creates_through_the_relay_and_stays_remote(
    crew, seen
) -> None:
    status, made = await _relayed(crew, CrewKind.PERSONAL, OWNER)
    assert (status, made.get("status")) == (201, "idle"), made
    [request] = seen
    assert request.remote == RELAY_REMOTE and not is_direct_local_request(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["kiro-user.teammate-0002", OWNER])
async def test_a_team_crews_caller_is_403_through_the_relay(crew, seen, user) -> None:
    status, refused = await _relayed(crew, CrewKind.TEAM, user)
    assert (status, refused["error"]["code"]) == (403, "owner_only")
    assert seen == [] and crew.state._slots == {}


@pytest.mark.asyncio
async def test_capabilities_through_the_relay_say_what_the_create_answers(crew) -> None:
    status, body = await _relayed(crew, CrewKind.PERSONAL, OWNER, capabilities=True)
    assert status == 200 and body["features"]["chat_create"] is True
    status, body = await _relayed(crew, CrewKind.TEAM, OWNER, capabilities=True)
    assert (status, body["error"]["code"]) == (403, "owner_only")


# ── the layers in front of the route ─────────────────────────────────────────


def _contract(resp: Any, answer: dict[str, Any], status: int, code: str) -> None:
    assert resp.status == status, answer
    assert answer["error"]["code"] == code, answer
    assert answer["error"]["request_id"] == resp.headers["X-Request-Id"]
    assert resp.headers["Crew-API-Version"]
    parts = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
    Draft202012Validator({"$ref": "#/components/schemas/Error", "components": parts}).validate(
        answer
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "status", "code"),
    [
        ({"Host": "evil.example"}, 403, "origin_not_allowed"),
        ({"Origin": "https://evil.example"}, 403, "origin_not_allowed"),
        ({"Content-Encoding": "gzip"}, 415, "unsupported_content_encoding"),
    ],
)
async def test_the_gateways_own_barriers_answer_in_the_contract_shape(
    crew, seen, monkeypatch, headers, status, code
) -> None:
    denied: list[str] = []
    monkeypatch.setattr(
        SecurityEventLog,
        "log_api_access",
        lambda self, **row: denied.append(row["outcome"]),
    )
    app = _app(
        crew,
        contract_refusals_middleware,
        server._make_deny_audit_middleware("dashboard_user"),
        server._make_host_validation_middleware("dashboard_user"),
        reject_compressed_body_middleware,
        server._make_csrf_middleware("dashboard_user"),
        _identity,
    )
    async with TestClient(TestServer(app)) as client:
        own = f"http://127.0.0.1:{client.port}"
        app["allowed_origins"].add(own)
        sent = {"Origin": own, "Content-Type": "application/json", **headers}
        raw = gzip.compress(b"{}") if "Content-Encoding" in headers else b"{}"
        resp = await client.post(names.PATH, data=raw, headers=sent)
        _contract(resp, await resp.json(), status, code)
        assert seen == [] and code in _spec_errors()[str(status)]
        # A refused Host or Origin keeps its audit row; a compressed body has none.
        assert denied == (["denied"] if status == 403 else [])
        ok = await client.post(names.PATH, headers={"Origin": own})
        assert ok.status == 201, await ok.text()


@pytest.mark.asyncio
async def test_a_create_held_past_the_prune_budget_says_so_and_then_works(
    crew, monkeypatch
) -> None:
    monkeypatch.setattr(
        server,
        "_CREWMATE_PRUNE_GATE_TIMEOUT_S",
        0.01,  # flake-ok: the prune never settles before set(), so the budget always expires
    )
    crew.state.crewmate_prune_settled = asyncio.Event()
    app = _app(crew)
    _register_crewmate_prune_gate(app, crew.state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(names.PATH, headers=KEY)
        _contract(resp, await resp.json(), 503, "prune_in_progress")
        assert crew.state._slots == {}
        crew.state.crewmate_prune_settled.set()
        assert (await client.post(names.PATH, headers=KEY)).status == 201


# ── the tables and the contract ──────────────────────────────────────────────


def test_the_route_is_one_row_in_every_table() -> None:
    key = ("POST", names.PATH)
    assert key not in crew_api_auth.APP_SERVED_ROUTES
    assert route_access.ROUTES[key].action == create.OPERATION
    assert route_access.ROUTES[key].tier == route_access.PREVIEW
    assert "chat_create" in crew_api_instance.SERVED_FEATURES
    public = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
    op = public["paths"][names.PATH]["post"]
    assert op["operationId"] == names.CREATE_OPERATION_ID
    assert op["x-crew-available-to"] in ("owner", ["owner"])
    assert "requestBody" not in op


#: Every error the route answers. 401 is token auth's and the owner gate's, before the route.
ERRORS = {
    "400": {"invalid_request"},
    "401": {"invalid_token", "token_revoked", "stale_session_reauth"},
    "403": {"owner_only", "lts_gate_closed", "origin_not_allowed"},
    "404": {"not_found", "slot_not_found"},
    "409": {"idempotency_key_in_use", "agent_choice_unavailable", "session_rebound"},
    "413": {"payload_too_large"},
    "415": {"unsupported_media_type", "unsupported_content_encoding"},
    "422": {"idempotency_key_reused", "capability_unavailable"},
    "429": {"rate_limited", "concurrency_limit"},
    "500": {"internal_error"},
    "503": {"instance_unavailable", "prune_in_progress"},
}


def _spec_errors() -> dict[str, set[str]]:
    """The codes the spec's examples give for each error status of the route."""
    parts = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
    public = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
    found = {}
    for status, answer in public["paths"][names.PATH]["post"]["responses"].items():
        if "$ref" in answer:
            answer = parts["responses"][answer["$ref"].rsplit("/", 1)[1]]
        if status >= "400":
            examples = answer["content"]["application/json"]["examples"].values()
            found[status] = {example["value"]["error"]["code"] for example in examples}
    return found


def test_the_spec_names_the_routes_errors_and_no_other() -> None:
    assert _spec_errors() == ERRORS


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Test-User", "X-Test-Grant", "X-Test-App"])
async def test_the_403_of_the_spec_is_the_403_of_the_route(crew, header) -> None:
    answer = await crew.post({}, status=403, headers={header: "someone-else"})
    assert answer["error"]["code"] == "owner_only" and "owner_only" in _spec_errors()["403"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "slot_not_found"),
        (409, "agent_choice_unavailable"),
        (409, "session_rebound"),
    ],
)
async def test_a_refusal_of_the_dashboards_create_keeps_its_code(
    crew, monkeypatch, status, code
) -> None:
    refusal = web.json_response({"error": "no", "code": code}, status=status)
    monkeypatch.setattr(chat_handlers, "api_chat_slot_create", AsyncMock(return_value=refusal))
    answer = await crew.post({}, status=status, headers=KEY)
    assert answer["error"]["code"] == code and code in _spec_errors()[str(status)]
    assert crew.nothing_kept()


@pytest.mark.asyncio
async def test_a_key_sent_to_another_route_is_422(crew, monkeypatch) -> None:
    await crew.post({}, headers=KEY)
    monkeypatch.setattr(idem, "_route", lambda request: "/v1/files")
    answer = await crew.post({}, status=422, headers=KEY)
    assert answer["error"]["code"] == "idempotency_key_reused"
    assert "idempotency_key_reused" in _spec_errors()["422"]


@pytest.mark.asyncio
async def test_the_answer_fits_the_contract(crew) -> None:
    parts = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
    row = {"$ref": f"#/components/schemas/{names.SCHEMA}", "components": parts}
    Draft202012Validator(row).validate(await crew.post())
