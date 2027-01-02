"""``POST /v1/crew/chats/{chat_id}/messages``: a message sent to one dashboard chat.

A real dashboard state, chat list, ``api_chat`` and turn runner; only the engine is a
double, which streams one reply once the test lets it. The relay tests run the gateway's
own relay ingress and token auth in front.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_state
from jsonschema import Draft202012Validator

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import (
    chat_delivery,
    chat_handlers,
    chat_persistence,
    crew_api_auth,
    crew_api_chat_rows,
)
from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as stream_route
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import (
    owed_tabs,
    route_access,
    slot_queue_repository,
)
from kiro_crew.dashboard.chat import restore_open_slots
from kiro_crew.dashboard.chat_turn import steer_queue
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.crew_api_chat_names import MESSAGES_PATH
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.kiro_relay import ingress as relay_ingress
from kiro_crew.dashboard.kiro_relay.caller import RELAY_REMOTE, CrewKind, HostBinding
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

OWNER = "U_HOST_OWNER"
KEY = {"Idempotency-Key": "one-message"}
ROOT = Path(__file__).resolve().parents[1]
_SPEC = ROOT / "docs/request-for-change/assets/crew-api"


class _Engine:
    """The chat's agent: each turn streams ``ok`` and ends once :attr:`go` is set."""

    def __init__(self) -> None:
        self.go = asyncio.Event()
        self.go.set()
        self.prompts: list[str] = []
        self.steers: list[str] = []
        #: Why the next turn to end does, ``""`` for a plain end.
        self.stop_reason = ""
        #: When set, a turn that starts now waits for it instead of :attr:`go`.
        self.held: asyncio.Event | None = None

    async def stream(self, message: Any):
        self.prompts.append(str(message))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        await (self.held or self.go).wait()
        reason, self.stop_reason = self.stop_reason, ""
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=reason)


class _Crew:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.engine = _Engine()
        self.state = self.start()
        self.http: Any = None

    def start(self) -> Any:
        """A dashboard state over this test's data home, as a gateway start makes one."""
        state = _make_state(self.tmp_path)
        state.owner_id = OWNER
        state.context_builder = state.consolidator = state._hook_store = state.slack_client = None
        state.broadcast_ws = MagicMock()
        client = MagicMock()
        client.stream = self.engine.stream
        client.stream_command = self.engine.stream
        client.context_usage_pct = MagicMock(return_value=1.0)
        client.client = None
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        return state

    def leave(self, copy: Path) -> None:
        """Keep in *copy* what a gateway that stops now leaves on disk."""
        shutil.copytree(self.tmp_path, copy, ignore=shutil.ignore_patterns("*.tmp"))

    def restart(self, copy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Start a new gateway state, with a new agent, on what :meth:`leave` kept."""
        self.tmp_path, self.engine = copy, _Engine()
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: copy)
        self.state = self.start()

    def chat(self, key: str = "c1") -> tuple[Any, str]:
        slot = self.state.get_or_create_slot(key)
        slot._titled = True
        slot._auto_tagged = True
        return slot, self.id_of(slot)

    def bots_chat(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        """The chat of a Bot named ``ada``, which the settings and its binding both name."""
        from kiro_crew.members import DM_SLOT_KEY_PREFIX, DM_SLOT_MODE

        key = DM_SLOT_KEY_PREFIX + "ada"
        config = KiroCrewConfig()
        config.agents = {"ada": KiroCrewAgentConfig()}
        monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
        binding = {"member": "ada", "slot_key": key, "memory_store": ""}
        monkeypatch.setattr(
            chat_handlers.members_mod, "read_dm_binding_for_slot", lambda _key: binding
        )
        slot = self.state.get_or_create_slot(key, agent="ada", mode=DM_SLOT_MODE)
        slot._titled = True
        slot._auto_tagged = True
        return slot

    def id_of(self, slot: Any) -> str:
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key
        from kiro_crew.dashboard.token_secret import _get_secret

        return crew_api_chat_rows.chat_id(
            crew_api_chat_rows.id_key(_get_secret()), slot_history_key(slot)
        )

    async def post(
        self,
        chat: str,
        body: Any = None,
        *,
        status: int = 202,
        headers: dict[str, str] | None = None,
        skip_auto_headers: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """POST *body* labelled ``application/json``, unless *headers* name another type
        or *skip_auto_headers* leaves the header out."""
        sent = {"text": "hello"} if body is None else body
        raw = sent if isinstance(sent, (bytes, str)) else json.dumps(sent)
        given = dict(headers or {})
        if not skip_auto_headers and not any(k.lower() == "content-type" for k in given):
            given["Content-Type"] = "application/json"
        resp = await self.http.post(
            MESSAGES_PATH.replace("{chat_id}", chat),
            data=raw,
            headers=given,
            skip_auto_headers=skip_auto_headers,
        )
        answer = await resp.json()
        assert resp.status == status, answer
        return answer

    async def running(self, slot: Any) -> stream._Turn:
        """Start a turn typed in the dashboard and hold it running."""
        self.engine.go.clear()
        slot.append("user", "typed", "msg msg-u", meta={})
        slot.task = asyncio.ensure_future(
            chat_handlers._run_chat(self.state, slot, "typed", _directive_user_origin=True)
        )
        await async_wait_until(lambda: "typed" in "".join(self.engine.prompts))
        record = stream.running(self.state, slot.key)
        assert record is not None
        return record

    def takes_steers(self, slot: Any) -> None:
        client = MagicMock()
        client.supports_steer = True

        async def _steer(text: str) -> bool:
            self.engine.steers.append(text)
            return True

        client.steer = _steer
        slot._acp_client = client

    async def settle(self, *slots: Any) -> None:
        self.engine.go.set()
        for slot in slots:
            await async_wait_until(lambda s=slot: not s.running and not s._queue)


@web.middleware
async def _identity(request: web.Request, handler):
    request["app"] = request.headers.get("X-Test-App", "")
    request["user"] = request.headers.get("X-Test-User", OWNER)
    request["is_dashboard_user"] = True
    if request.headers.get("X-Test-Grant"):
        request["app"] = "local-grant:g1"
        request[CREDENTIAL_KEY] = SimpleNamespace(
            grant_id="g1", scopes=frozenset(), entitlements=frozenset()
        )
    return await handler(request)


def _app(crew: _Crew, *chain: Any, store: str = "idem") -> web.Application:
    """The routes behind *chain*, or behind :func:`_identity` when none is given."""
    app = web.Application(middlewares=chain or [_identity])
    app["state"] = crew.state
    app["allowed_origins"] = set()
    app[idem.STORE_KEY] = idem.IdempotencyStore(directory=crew.tmp_path / store)
    app.router.add_post(MESSAGES_PATH, send.api_chat_message_send)
    app.router.add_get(stream_route.PATH, stream_route.api_chat_stream)
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    return app


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    crew = _Crew(tmp_path)
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        try:
            yield crew
        finally:
            await crew.settle(*crew.state._slots.values())


def _texts(slot: Any) -> list[str]:
    return [m["content"] for m in slot.messages if m["role"] == "user"]


async def _created(crew: _Crew, chat: str) -> dict[str, Any]:
    """The ``response.created`` response of the chat's running turn."""
    resp = await crew.http.get(stream_route.PATH.replace("{chat_id}", chat))
    assert resp.status == 200, await resp.text()
    try:
        while True:
            line = await await_until(
                asyncio.ensure_future(resp.content.readline()), what="the next stream line"
            )
            if line.startswith(b"data: "):
                return json.loads(line[6:])["response"]
    finally:
        resp.close()


# ── what becomes of a message ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_message_to_an_idle_chat_starts_its_turn(crew) -> None:
    slot, chat = crew.chat()
    crew.engine.go.clear()
    sent = await crew.post(chat)
    record = stream.running(crew.state, slot.key)
    assert sent == {
        "object": "chat.message",
        "id": sent["id"],
        "chat": chat,
        "status": "started",
        "response_id": record.response_id,
    }
    assert stream.MESSAGE_ID.fullmatch(sent["id"])
    created = await _created(crew, chat)
    assert created["id"] == sent["response_id"]
    assert created["crew"]["message_ids"] == [sent["id"]]
    assert _texts(slot) == ["hello"]
    await async_wait_until(lambda: crew.engine.prompts)
    assert "hello" in crew.engine.prompts[0]


@pytest.mark.asyncio
async def test_a_turn_that_ends_at_once_is_still_named(crew) -> None:
    _slot, chat = crew.chat()
    sent = await crew.post(chat)
    assert sent["status"] == "started" and sent["response_id"].startswith("resp_")


@pytest.mark.asyncio
async def test_a_message_during_a_turn_joins_it(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    crew.takes_steers(slot)
    sent = await crew.post(chat, {"text": "go left"})
    assert (sent["status"], sent["response_id"]) == ("steered", record.response_id)
    assert crew.engine.steers == ["go left"] and not slot._queue


@pytest.mark.asyncio
async def test_a_message_that_joins_a_turn_still_starting_names_that_turn(crew) -> None:
    slot, chat = crew.chat()
    crew.takes_steers(slot)
    steering, slot._acp_client = slot._acp_client, None
    steering.has_active_turn = lambda: bool(crew.engine.prompts)
    engine = crew.state.sessions.get_or_create.return_value
    engine[0].client = steering
    ready = asyncio.Event()

    async def _starts(*_args: Any, **_kwargs: Any) -> Any:
        await ready.wait()
        return engine

    crew.state.sessions.get_or_create = _starts
    crew.engine.go.clear()
    slot.append("user", "typed", "msg msg-u", meta={})
    slot.task = asyncio.ensure_future(
        chat_handlers._run_chat(crew.state, slot, "typed", _directive_user_origin=True)
    )
    post = asyncio.ensure_future(crew.post(chat, {"text": "go left"}))
    await async_wait_until(lambda: (b := stream.book(crew.state)) is not None and b.expected)
    assert stream.running(crew.state, slot.key) is None
    ready.set()
    sent = await await_until(post)
    record = stream.running(crew.state, slot.key)
    assert record is not None and crew.engine.steers == ["go left"]
    assert (sent["status"], sent["response_id"]) == ("steered", record.response_id)


@pytest.mark.asyncio
async def test_a_message_names_the_turn_it_joined_once_that_turn_has_ended(
    crew, monkeypatch
) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    crew.takes_steers(slot)
    real = send._stored

    async def _ends_first(target: Any, message_id: str) -> bool:
        # The agent read the steer, then the turn ended.
        slot._pending_steers.clear()
        await crew.settle(slot)
        return await real(target, message_id)

    monkeypatch.setattr(send, "_stored", _ends_first)
    sent = await crew.post(chat, {"text": "go left"})
    assert record.result is not None and stream.running(crew.state, slot.key) is None
    assert (sent["status"], sent["response_id"]) == ("steered", record.response_id)
    assert not stream.book(crew.state).joins


@pytest.mark.asyncio
async def test_a_message_that_joins_the_next_turn_names_that_one(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    first = await crew.running(slot)
    crew.takes_steers(slot)
    api_chat = chat_handlers.api_chat

    async def _late(request: Any) -> Any:
        # The send was made during the first turn; the next one runs when it is taken.
        steering = slot._acp_client
        await crew.settle(slot)
        crew.engine.prompts.clear()
        crew.engine.go.clear()
        slot.task = asyncio.ensure_future(
            chat_handlers._run_chat(crew.state, slot, "again", _directive_user_origin=True)
        )
        await async_wait_until(lambda: "again" in "".join(crew.engine.prompts))
        slot._acp_client = steering
        return await api_chat(request)

    monkeypatch.setattr(chat_handlers, "api_chat", _late)
    sent = await crew.post(chat, {"text": "go left"})
    second = stream.running(crew.state, slot.key)
    assert second is not None and second is not first and crew.engine.steers == ["go left"]
    assert (sent["status"], sent["response_id"]) == ("steered", second.response_id)


@pytest.mark.asyncio
async def test_a_turn_that_begins_while_the_steer_is_answered_is_not_named(crew) -> None:
    slot, chat = crew.chat()
    first = await crew.running(slot)
    crew.takes_steers(slot)

    async def _steer(text: str) -> bool:
        # The agent reads it, its turn ends and the next one begins before the answer.
        slot._pending_steers.remove(text)
        await crew.settle(slot)
        crew.engine.go.clear()
        slot.task = asyncio.ensure_future(
            chat_handlers._run_chat(crew.state, slot, "again", _directive_user_origin=True)
        )
        await async_wait_until(lambda: "again" in "".join(crew.engine.prompts))
        return True

    slot._acp_client.steer = _steer
    sent = await crew.post(chat, {"text": "go left"})
    second = stream.running(crew.state, slot.key)
    assert second is not None and second is not first
    assert (sent["status"], sent["response_id"]) == ("steered", first.response_id)


@pytest.mark.asyncio
async def test_messages_that_cannot_join_wait_and_the_turn_that_takes_them_names_them(
    crew, monkeypatch
) -> None:
    slot, chat = crew.chat()
    opened: list[stream._Turn] = []
    real = stream.open_turn

    def _open(state, found, *args) -> None:
        real(state, found, *args)
        opened.append(stream.running(state, found.key))

    first = await crew.running(slot)
    monkeypatch.setattr(stream, "open_turn", _open)
    sent = [await crew.post(chat, {"text": text}) for text in ("one", "two")]
    assert [(s["status"], s["response_id"]) for s in sent] == [("queued", None)] * 2
    assert [entry["content"] for entry in slot._queue] == ["one", "two"]
    await crew.settle(slot)
    assert [i for record in opened for i in record.message_ids] == [s["id"] for s in sent]
    assert first.message_ids == ()


@pytest.mark.asyncio
async def test_a_steer_the_turn_ends_before_taking_is_sent_once(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    client = MagicMock()
    client.supports_steer = True

    async def _steer(_text: str) -> bool:
        # The turn ends while the steer is on its way, and puts it back in the queue.
        crew.engine.go.set()
        await async_wait_until(lambda: not slot._pending_steers)
        return True

    client.steer = _steer
    slot._acp_client = client
    sent = await crew.post(chat, {"text": "late"})
    assert sent["status"] in ("queued", "started")
    await crew.settle(slot)
    assert sum("late" in prompt for prompt in crew.engine.prompts) == 1


@pytest.mark.asyncio
async def test_a_steer_the_engine_never_confirms_is_sent_again_and_a_retry_adds_none(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    crew.takes_steers(slot)
    sent = await crew.post(chat, {"text": "late"}, headers=KEY)
    assert sent["status"] == "steered"
    await crew.settle(slot)
    rows = [m for m in slot.messages if m["content"] == "late"]
    # The answer's id is that of the row of the message as it was sent.
    assert [send._names(row, sent["id"]) for row in rows] == [True, False]
    prompts = list(crew.engine.prompts)
    assert await crew.post(chat, {"text": "late"}, headers=KEY) == sent
    await crew.settle(slot)
    assert _texts(slot).count("late") == 2 and crew.engine.prompts == prompts


@pytest.mark.asyncio
async def test_a_bots_chat_keeps_one_row_of_a_steer_never_confirmed(crew, monkeypatch) -> None:
    slot = crew.bots_chat(monkeypatch)
    await crew.running(slot)
    crew.takes_steers(slot)
    sent = await crew.post(crew.id_of(slot), {"text": "late"})
    named: list[tuple[str, ...]] = []
    real = stream.open_turn

    def _open(*args: Any) -> None:
        named.append(args[4])
        real(*args)

    with patch.object(stream, "open_turn", _open):
        await crew.settle(slot)
    assert [send._names(m, sent["id"]) for m in slot.messages if m["content"] == "late"] == [True]
    assert named == [(sent["id"],)]


@pytest.mark.asyncio
async def test_a_text_already_on_its_way_from_the_dashboard_keeps_its_own_id(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    crew.takes_steers(slot)
    slot._pending_steers.append("same")
    slot._steer_delivery_ids["same"] = "d1"
    slot._steer_send_ids["same"] = "s-dashboard"
    sent = await crew.post(chat, {"text": "same"})
    assert (sent["status"], sent["response_id"]) == ("queued", None)
    assert slot._steer_send_ids == {"same": "s-dashboard"} and crew.engine.steers == []
    assert [send._names(entry, sent["id"]) for entry in slot._queue] == [True]
    slot._pending_steers.clear()
    slot._steer_delivery_ids.clear()
    slot._steer_send_ids.clear()


@pytest.mark.asyncio
async def test_a_turn_that_does_not_open_in_time_is_accepted(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    held = asyncio.Event()
    made = crew.state.sessions.get_or_create.return_value

    async def _slow_start(*_args, **_kwargs):
        await held.wait()
        return made

    crew.state.sessions.get_or_create = _slow_start
    try:
        sent = await crew.post(chat)
        assert (sent["status"], sent["response_id"]) == ("accepted", None)
    finally:
        held.set()
    await crew.settle(slot)
    assert len(crew.engine.prompts) == 1


# ── the same key ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_same_key_sends_once_and_answers_the_same(crew) -> None:
    slot, chat = crew.chat()
    first = await crew.post(chat, headers=KEY)
    assert await crew.post(chat, headers=KEY) == first
    refused = await crew.post(chat, {"text": "other"}, status=422, headers=KEY)
    assert refused["error"]["code"] == "idempotency_key_reused"
    await crew.settle(slot)
    assert _texts(slot) == ["hello"] and len(crew.engine.prompts) == 1


@pytest.mark.asyncio
async def test_no_key_sends_each_time(crew) -> None:
    slot, chat = crew.chat()
    ids = set()
    for _ in range(2):
        ids.add((await crew.post(chat))["id"])
        await crew.settle(slot)
    assert len(ids) == 2 and _texts(slot) == ["hello", "hello"]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["before the send", "after the send", "after a steer"])
async def test_a_retry_after_a_stop_tells_what_the_saved_chat_holds_and_sends_nothing(
    crew, monkeypatch, tmp_path_factory, where
) -> None:
    slot, chat = crew.chat()
    if where == "after a steer":
        await crew.running(slot)
        crew.takes_steers(slot)
    left = tmp_path_factory.mktemp("left") / "data"
    stopped, real_flush = threading.Event(), crew.state.flush_slot_now

    def _flush(saved: Any) -> bool:
        # Unless it is saved below, the gateway stops before the chat's file holds the message.
        assert stopped.wait(30)
        return real_flush(saved)

    class _Taken(list):
        def append(self, text: str) -> None:
            if where == "after the send":
                assert real_flush(slot)
            crew.leave(left)
            stopped.set()
            super().append(text)

    with monkeypatch.context() as during:
        during.setattr(crew.state, "flush_slot_now", _flush)
        if where == "before the send":
            real = send._through_the_dashboard

            async def _through(*args: Any) -> web.StreamResponse:
                crew.leave(left)
                stopped.set()
                return await real(*args)

            during.setattr(send, "_through_the_dashboard", _through)
        elif where == "after the send":
            crew.engine.prompts = _Taken()
        else:
            crew.engine.steers = _Taken()
        sent = await crew.post(chat, headers=KEY)
        await crew.settle(slot)

    crew.restart(left, monkeypatch)
    slot, chat_after = crew.chat()
    assert chat_after == chat
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        for _ in range(2):
            if where == "after the send":
                again = await crew.post(chat, headers=KEY)
                assert (again["id"], again["status"]) == (sent["id"], "accepted")
            else:
                gone = await crew.post(chat, status=404, headers=KEY)
                assert gone["error"]["code"] == "idempotency_result_gone"
        refused = await crew.post(chat, {"text": "other"}, status=422, headers=KEY)
        assert refused["error"]["code"] == "idempotency_key_reused"
        assert crew.engine.prompts == [] and not slot._queue
        # The caller read the chat and chose to send again.
        new = await crew.post(chat, headers={"Idempotency-Key": "another"})
        assert new["status"] == "started"
        await crew.settle(slot)
    assert len(crew.engine.prompts) == 1


@pytest.mark.asyncio
async def test_a_key_that_cannot_be_kept_sends_nothing(crew, monkeypatch) -> None:
    slot, chat = crew.chat()

    def _full(*_args: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(crew.http.app[idem.STORE_KEY], "save", _full)
    refused = await crew.post(chat, status=503, headers=KEY)
    assert refused["error"]["code"] == "instance_unavailable"
    assert _texts(slot) == [] and crew.engine.prompts == []


class _Saves:
    """The saves of one chat, held until :attr:`go` is set; other chats save as usual."""

    def __init__(self, crew: _Crew, slot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked, self.go = threading.Event(), threading.Event()
        real = crew.state.flush_slot_now

        def _flush(saved: Any) -> bool:
            if saved is slot:
                self.asked.set()
                assert self.go.wait(default_timeout())
            return real(saved)

        monkeypatch.setattr(crew.state, "flush_slot_now", _flush)


def _ids(slot: Any) -> list[str]:
    named = [entry.get("meta") for entry in [*slot.messages, *slot._queue]]
    return [i for meta in named for i in stream.meta_message_ids(meta)]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["started", "steered", "queued"])
async def test_an_answer_comes_after_the_message_is_on_disk(crew, monkeypatch, status) -> None:
    slot, chat = crew.chat()
    if status != "started":
        await crew.running(slot)
    if status == "steered":
        crew.takes_steers(slot)
    store = crew.http.app[idem.STORE_KEY]
    path = crew.state.conversation_log._path(slot_history_key(slot))
    real, on_disk = store.save, []

    def _save(caller: str, key: str, record: dict[str, Any]) -> None:
        if record["kind"] != idem.UNFINISHED:
            on_disk.append(path.read_text(encoding="utf-8") if path.exists() else "")
        real(caller, key, record)

    monkeypatch.setattr(store, "save", _save)
    # The dashboard path's own save is started and not awaited: here it never lands.
    monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)
    sent = await crew.post(chat, headers=KEY)
    assert sent["status"] == status and len(on_disk) == 1
    assert sent["id"] in on_disk[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_a_message_saved_after_the_503_is_accepted_on_a_retry(
    crew, monkeypatch, busy
) -> None:
    slot, chat = crew.chat()
    if busy:
        await crew.running(slot)
    saves = _Saves(crew, slot, monkeypatch)
    monkeypatch.setattr(send, "STORE_WAIT_SECS", 0)
    try:
        refused = await crew.post(chat, status=503, headers=KEY)
        assert "it can still wait in the chat" in refused["error"]["message"]
        if busy:
            unsure = await crew.post(chat, status=404, headers=KEY)
            assert unsure["error"]["code"] == "idempotency_result_gone"
        else:
            # The turn itself saves the chat: this route's own save, still held, adds nothing.
            log, key, sent = crew.state.conversation_log, slot_history_key(slot), _ids(slot)[0]

            def _saved() -> bool:
                # Under the chat's lock, as its writers rename over the file under it.
                with log._locked(key):
                    path = log._path(key)
                    return path.exists() and sent in path.read_text("utf-8")

            await async_wait_until(_saved, off_loop=True)
            assert (await crew.post(chat, headers=KEY))["status"] == "accepted"
    finally:
        saves.go.set()
    monkeypatch.setattr(send, "STORE_WAIT_SECS", default_timeout())
    for _ in range(2):
        again = await crew.post(chat, headers=KEY)
        assert (again["status"], [again["id"]]) == ("accepted", _ids(slot))
    await crew.settle(slot)
    assert _texts(slot).count("hello") == 1
    assert sum("hello" in prompt for prompt in crew.engine.prompts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["the save fails", "the save raises", "past the queue's bounds"])
async def test_a_message_never_saved_is_not_known_before_and_after_a_restart(
    crew, monkeypatch, tmp_path_factory, why
) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)

    def _raise(_slot: Any) -> bool:
        raise OSError("disk")

    if why == "past the queue's bounds":
        monkeypatch.setattr(slot_queue_repository, "MAX_DURABLE_QUEUE_BYTES", 1)
    else:
        monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.1)  # flake-ok: no save ever succeeds
        failing = _raise if why == "the save raises" else (lambda _slot: False)
        monkeypatch.setattr(crew.state, "flush_slot_now", failing)
    refused = await crew.post(chat, status=503, headers=KEY)
    assert refused["error"]["code"] == "instance_unavailable"
    unsure = await crew.post(chat, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    # A gateway that stops here leaves the key, and no message.
    left = tmp_path_factory.mktemp("left") / "data"
    crew.leave(left)
    await crew.settle(slot)
    assert _texts(slot).count("hello") == 1
    crew.restart(left, monkeypatch)
    slot, _chat = crew.chat()
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        unsure = await crew.post(chat, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    assert crew.engine.prompts == [] and not slot._queue and _texts(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["waiting", "at rest", "far back"])
async def test_a_message_saved_before_a_restart_is_accepted_on_a_retry(
    crew, monkeypatch, tmp_path_factory, where
) -> None:
    slot, chat = crew.chat()
    busy = where == "waiting"
    if busy:
        await crew.running(slot)
    real = send._until_known
    copy = tmp_path_factory.mktemp("left") / "data"

    async def _stop(*args: Any) -> None:
        # The gateway stops once the message is saved, before its answer is kept: with
        # the message still waiting, or with its turn over.
        if not busy:
            await crew.settle(slot)
        if where == "far back":
            # The restarted gateway has only the newest 500 rows in memory.
            for n in range(501):
                slot.append("assistant", f"row {n}")
        await asyncio.to_thread(crew.state._flush_dirty_slots)
        crew.leave(copy)
        await real(*args)

    monkeypatch.setattr(send, "_until_known", _stop)
    first = await crew.post(chat, headers=KEY)
    await crew.settle(slot)

    crew.restart(copy, monkeypatch)
    monkeypatch.setattr(chat_persistence, "EAGER_WINDOW_RESTORES", 0)
    (config_dir() / "open_slots.json").write_text(json.dumps({"keys": [slot.key], "ts": 0.0}))
    assert await asyncio.to_thread(restore_open_slots, crew.state) == 1
    slot = crew.state._slots[slot.key]
    # A chat with a waiting message is loaded at the start; one at rest is read later.
    assert slot.window_pending is not busy and crew.id_of(slot) == chat
    on_loop: list[bool] = []
    read = chat_persistence._PendingWindow.read
    log = crew.state.conversation_log
    read_back = log.read_newest_first

    def _read(*args: Any) -> Any:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return read(*args)

    def _read_back(*args: Any, **kwargs: Any) -> Any:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return read_back(*args, **kwargs)

    monkeypatch.setattr(chat_persistence._PendingWindow, "read", _read)
    monkeypatch.setattr(log, "read_newest_first", _read_back)
    # The file holds the message already: a chat that cannot be saved now changes nothing.
    monkeypatch.setattr(crew.state, "flush_slot_now", lambda _slot: False)
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        again = await crew.post(chat, headers=KEY)
    assert (again["status"], again["id"]) == ("accepted", first["id"])
    # The file's first line holds a waiting message, so no row is read for it.
    assert on_loop == ([] if busy else [False])
    assert _ids(slot) == ([] if where == "far back" else [first["id"]])
    assert crew.engine.prompts == []
    slot._queue.clear()


@pytest.mark.asyncio
async def test_a_send_and_its_retry_wait_for_a_chat_that_is_still_coming_back(
    crew, monkeypatch, tmp_path_factory
) -> None:
    """A retry is not told that its first answer is gone while its chat has no slot yet."""
    slot, chat = crew.chat()
    copy, real = tmp_path_factory.mktemp("left") / "data", send._until_known

    async def _stop(*args: Any) -> None:
        await crew.settle(slot)
        await asyncio.to_thread(crew.state._flush_dirty_slots)
        crew.leave(copy)
        await real(*args)

    monkeypatch.setattr(send, "_until_known", _stop)
    first = await crew.post(chat, headers=KEY)

    crew.restart(copy, monkeypatch)
    crew.state.begin_slot_list_rebuild()
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    async with TestClient(TestServer(_app(crew))) as client:
        crew.http = client
        for headers in (KEY, {}):
            answer = await crew.post(chat, status=503, headers=headers)
            assert answer["error"]["code"] == "instance_unavailable"
        (config_dir() / "open_slots.json").write_text(json.dumps({"keys": [slot.key], "ts": 0.0}))
        assert await asyncio.to_thread(restore_open_slots, crew.state) == 1
        owed_tabs.end(crew.state)
        again = await crew.post(chat, headers=KEY)
    assert (again["status"], again["id"]) == ("accepted", first["id"])
    assert crew.engine.prompts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_a_chat_whose_file_was_deleted_takes_no_message_for_saved(
    crew, monkeypatch, busy
) -> None:
    slot, chat = crew.chat()
    await crew.post(chat, {"text": "first"})
    await crew.settle(slot)
    await asyncio.to_thread(crew.state._flush_dirty_slots)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    if busy:
        await crew.running(slot)
    path.unlink()
    # The history writer never makes a deleted file again, and owes no save after it refused.
    monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.5)  # flake-ok: no save ever succeeds
    refused = await crew.post(chat, status=503, headers=KEY)
    assert refused["error"]["code"] == "instance_unavailable" and not path.exists()
    unsure = await crew.post(chat, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    await crew.settle(slot)
    assert _texts(slot).count("hello") == 1


def _stalls(crew: _Crew, slot: Any) -> None:
    """The engine takes a steer and never says so: the gateway cannot tell whether it did."""
    crew.takes_steers(slot)

    async def _steer(_text: str) -> bool:
        stall = TimeoutError("stalled")
        stall.ambiguous_delivery = True  # type: ignore[attr-defined]
        raise stall

    slot._acp_client.steer = _steer


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["late", "/late"])
@pytest.mark.parametrize("then", ["the turn ends", "a stop", "the engine confirms"])
async def test_a_steer_that_stalls_is_not_taken_for_saved(crew, monkeypatch, then, text) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    _stalls(crew, slot)
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.3)  # flake-ok: no save ever holds it
    await crew.post(chat, {"text": text}, status=503, headers=KEY)
    assert slot._pending_steers == [text] and not slot._queue
    if then == "a stop":
        # A hard stop throws away what the engine never confirmed.
        slot._pending_steers.clear()
        slot._steer_send_ids.clear()
    elif then == "the engine confirms":
        # The turn has it, and the chat never gets a row of it.
        steer_queue._settle_consumed_steers(slot, text, crew.state)
        assert not slot._pending_steers
    unsure = await crew.post(chat, {"text": text}, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    await crew.settle(slot)
    if then == "the turn ends":
        monkeypatch.setattr(send, "STORE_WAIT_SECS", default_timeout())
        again = await crew.post(chat, {"text": text}, headers=KEY)
        assert (again["status"], _ids(slot).count(again["id"])) == ("accepted", 1)
    assert _texts(slot).count(text) == (1 if then == "the turn ends" else 0)


@pytest.mark.asyncio
async def test_a_steer_the_engine_confirms_is_on_disk(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    crew.takes_steers(slot)

    async def _steer(text: str) -> bool:
        steer_queue._settle_consumed_steers(slot, text, crew.state)
        return True

    slot._acp_client.steer = _steer
    sent = await crew.post(chat, headers=KEY)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    assert sent["status"] == "steered" and sent["id"] in path.read_text(encoding="utf-8")
    assert await crew.post(chat, headers=KEY) == sent
    await crew.settle(slot)
    assert _texts(slot).count("hello") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["in the queue", "on its way into the turn"])
async def test_a_message_thrown_away_during_the_save_is_not_taken_for_saved(
    crew, monkeypatch, where
) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    if where != "in the queue":
        _stalls(crew, slot)
    monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)
    real = crew.state.flush_slot_now

    def _flush(saved: Any) -> bool:
        # What a hard stop empties, before the save reads the chat.
        saved._queue.clear()
        saved._pending_steers.clear()
        saved._steer_send_ids.clear()
        return real(saved)

    monkeypatch.setattr(crew.state, "flush_slot_now", _flush)
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.3)  # flake-ok: no save ever holds it
    await crew.post(chat, status=503, headers=KEY)
    unsure = await crew.post(chat, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    await crew.settle(slot)
    assert "hello" not in _texts(slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["thrown away", "file deleted", "closed"])
async def test_a_message_gone_after_its_first_save_is_not_accepted(crew, monkeypatch, how) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    waits = send._until_known

    async def _until_known(*args: Any) -> None:
        # After the first save, before the last one.
        assert args[1] in path.read_text(encoding="utf-8")
        if how == "thrown away":
            # As a stop does, or the owner who removes the waiting card.
            slot._queue.clear()
        elif how == "file deleted":
            path.unlink()
        else:
            del crew.state._slots[slot.key]
        # Only the last save has the short deadline.
        monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.5)  # flake-ok: no save ever holds it
        await waits(*args)

    # The route's two saves are the chat's only queue writers.
    monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)
    monkeypatch.setattr(send, "_until_known", _until_known)
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    monkeypatch.setattr(send, "STORE_WAIT_SECS", default_timeout())
    refused = await crew.post(chat, status=404 if how == "closed" else 503, headers=KEY)
    code = "not_found" if how == "closed" else "instance_unavailable"
    assert refused["error"]["code"] == code
    # The refusal can come while its last save still runs in its thread, and the retry
    # reads the file: it is asked once the chat owes the file no queue change.
    await async_wait_until(lambda: not slot.queue_persist_pending)
    unsure = await crew.post(chat, status=404, headers=KEY)
    assert unsure["error"]["code"] == "idempotency_result_gone"
    if how == "closed":
        # Opened again, it still has the message, and a retry adds none.
        crew.state._slots[slot.key] = slot
        monkeypatch.setattr(send, "STORE_WAIT_SECS", default_timeout())
        assert (await crew.post(chat, headers=KEY))["status"] == "accepted"
    await crew.settle(slot)
    assert _texts(slot).count("hello") == (0 if how == "thrown away" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("text", ["/clear", "/help", "/compact", "/no-such-command"])
async def test_a_command_is_on_disk_when_it_is_answered(crew, text, busy) -> None:
    slot, chat = crew.chat()
    if busy:
        await crew.running(slot)
    sent = await crew.post(chat, {"text": text}, headers=KEY)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    assert sent["id"] in path.read_text(encoding="utf-8")
    await crew.settle(slot)
    assert await crew.post(chat, {"text": text}, headers=KEY) == sent
    # A ``/clear`` empties what the agent remembers, not the chat's file.
    await crew.post(chat, {"text": "/clear"})
    await crew.settle(slot)
    await asyncio.to_thread(crew.state._flush_dirty_slots)
    assert await asyncio.to_thread(send._in_file, crew.state, slot_history_key(slot), sent["id"])


@pytest.mark.asyncio
async def test_a_message_a_turn_takes_after_the_save_is_saved_again(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)

    async def _until_known(_slot: Any, message_id: str, *_args: Any) -> None:
        # Another save reads the chat between the two steps of the turn that takes it.
        entry = slot._queue.pop()
        await asyncio.to_thread(crew.state.flush_slot_now, slot)
        assert message_id not in path.read_text(encoding="utf-8")
        slot.append("user", "hello", "msg msg-u", meta=entry["meta"])

    monkeypatch.setattr(send, "_until_known", _until_known)
    sent = await crew.post(chat, headers=KEY)
    assert sent["id"] in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_a_message_that_leaves_the_queue_during_the_save_is_saved_again(
    crew, monkeypatch
) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    path = crew.state.conversation_log._path(slot_history_key(slot))
    real, taken, loop = crew.state.flush_slot_now, [], asyncio.get_running_loop()

    def _flush(saved: Any) -> bool:
        # The save reads the chat between the two steps of a turn that takes the message.
        if taken or not slot._queue:
            return real(saved)
        taken.append(slot._queue.pop())
        done = real(saved)
        meta = taken[0]["meta"]
        loop.call_soon_threadsafe(lambda: slot.append("user", "hello", "msg msg-u", meta=meta))
        return done

    monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)
    monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
    monkeypatch.setattr(crew.state, "flush_slot_now", _flush)
    sent = await crew.post(chat, headers=KEY)
    assert taken and sent["id"] in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("cancels", [False, True])
async def test_a_caller_that_leaves_during_the_save_loses_and_doubles_nothing(
    crew, monkeypatch, cancels
) -> None:
    slot, chat = crew.chat()
    other, others_chat = crew.chat("c2")
    await crew.running(slot)
    saves = _Saves(crew, slot, monkeypatch)
    monkeypatch.setattr(send, "STORE_WAIT_SECS", default_timeout())

    class _Server(TestServer):
        # The gateway lets a request whose caller left run on; a cancelled one is safe too.
        async def _make_runner(self, **kwargs: Any) -> web.AppRunner:
            return web.AppRunner(self.app, **{**kwargs, "handler_cancellation": cancels})

    async with TestClient(_Server(_app(crew, store="idem-leaves"))) as client:
        crew.http = client
        left = asyncio.ensure_future(crew.post(chat, headers=KEY))
        try:
            await async_wait_until(saves.asked.is_set)
            # Another request is answered while this one waits for its save.
            crew.engine.go.set()
            assert (await crew.post(others_chat))["status"] == "started"
            left.cancel()
            await asyncio.gather(left, return_exceptions=True)
            if cancels:
                claims = client.app[idem.STORE_KEY].claims
                await async_wait_until(lambda: not claims)
        finally:
            saves.go.set()
        await async_wait_until(lambda: not client.app[idem.STORE_KEY].claims)
        again = await crew.post(chat, headers=KEY)
        assert [again["id"]] == _ids(slot)
        await crew.settle(slot, other)
    assert _texts(slot).count("hello") == 1
    # The other chat's own message is the second.
    assert sum("hello" in prompt for prompt in crew.engine.prompts) == 2


@pytest.mark.asyncio
async def test_a_save_refused_once_is_tried_again(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    real, refusals = crew.state.flush_slot_now, [False]
    monkeypatch.setattr(
        crew.state, "flush_slot_now", lambda s: refusals.pop() if refusals else real(s)
    )
    assert (await crew.post(chat, headers=KEY))["status"] == "started"
    assert refusals == []
    await crew.settle(slot)


@pytest.mark.asyncio
async def test_a_refused_send_keeps_no_key(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    real = send._Target.gone
    monkeypatch.setattr(send._Target, "gone", lambda _self: True)
    await crew.post(chat, status=404, headers=KEY)
    monkeypatch.setattr(send._Target, "gone", real)
    assert (await crew.post(chat, headers=KEY))["status"] == "started"
    await crew.settle(slot)
    assert _texts(slot) == ["hello"]


@pytest.mark.asyncio
async def test_a_chat_closed_once_it_holds_the_message_does_not_take_it_again(
    crew, monkeypatch
) -> None:
    slot, chat = crew.chat()

    async def _close(state: Any, _slot: Any) -> None:
        # The await between the user row and the turn.
        del state._slots[slot.key]

    with monkeypatch.context() as during:
        during.setattr(chat_handlers, "maybe_auto_link_slack", _close)
        closed = await crew.post(chat, status=404, headers=KEY)
    assert closed["error"]["code"] == "not_found"
    assert _texts(slot) == ["hello"]
    # Opened again from the history, with its rows and its id.
    crew.state._slots[slot.key] = slot
    again = await crew.post(chat, headers=KEY)
    assert (again["status"], [again["id"]]) == ("accepted", _ids(slot))
    assert _texts(slot) == ["hello"] and crew.engine.prompts == []


# ── which chats ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_unknown_chat_is_404_and_none_is_made(crew) -> None:
    crew.chat()
    before = set(crew.state._slots)
    for chat in ("chat_" + "0" * 32, "c1", "chat-9"):
        refused = await crew.post(chat, status=404)
        assert refused["error"]["code"] == "not_found"
    assert set(crew.state._slots) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["closed", "replaced", "reset", "unlisted"])
async def test_a_chat_gone_during_the_send_is_404_and_none_is_made(crew, monkeypatch, how) -> None:
    slot, chat = crew.chat()
    real = chat_handlers.load_window_off_loop

    async def _leave(found: Any) -> None:
        # Among the last awaits before the send reads the slot.
        await real(found)
        if how == "reset":
            monkeypatch.setattr(
                "kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda _s: "dashboard:new"
            )
            return
        if how == "unlisted":
            monkeypatch.setattr(crew_api_chat_rows, "listed", lambda *_a, **_k: False)
            return
        del crew.state._slots[slot.key]
        if how == "replaced":
            crew.state.get_or_create_slot(slot.key)

    monkeypatch.setattr(chat_handlers, "load_window_off_loop", _leave)
    refused = await crew.post(chat, status=404)
    assert refused["error"]["code"] == "not_found"
    assert (slot.key in crew.state._slots) is (how != "closed")
    assert crew.engine.prompts == []
    assert all(_texts(s) == [] for s in [slot, *crew.state._slots.values()])


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["never there", "closed during the send"])
async def test_the_dashboards_own_send_still_makes_a_missing_chat(crew, monkeypatch, how) -> None:
    key = "chat-7"
    if how != "never there":
        crew.chat(key)
        real = chat_handlers.load_window_off_loop

        async def _leave(found: Any) -> None:
            await real(found)
            crew.state._slots.pop(key, None)

        monkeypatch.setattr(chat_handlers, "load_window_off_loop", _leave)
    before = crew.state._slots.get(key)
    resp = await crew.http.post("/api/chat?ws=1", json={"message": "hello", "slot": key})
    assert resp.status == 200, await resp.text()
    made = crew.state._slots[key]
    assert made is not before and _texts(made) == ["hello"]


@pytest.mark.asyncio
async def test_a_chat_under_a_name_the_send_would_change_is_404_and_none_is_made(crew) -> None:
    slot, chat = crew.chat()
    del crew.state._slots[slot.key]
    slot.key = "dashboard:c1"
    crew.state._slots[slot.key] = slot
    assert crew.id_of(slot) == chat
    await crew.post(chat, status=404)
    assert list(crew.state._slots) == [slot.key] and _texts(slot) == []


@pytest.mark.asyncio
async def test_a_bots_chat_gone_during_the_send_is_404(crew) -> None:
    from kiro_crew.members import DM_SLOT_KEY_PREFIX, DM_SLOT_MODE

    slot = crew.state.get_or_create_slot(DM_SLOT_KEY_PREFIX + "ada", mode=DM_SLOT_MODE)
    del crew.state._slots[slot.key]
    request = make_mocked_request("POST", "/", app=crew.http.app)
    request["user"], request["app"], request["is_dashboard_user"] = OWNER, "", True
    target = send._Target(crew.state, slot, "dashboard:" + slot.key, None)
    refused = await send._through_the_dashboard(request, target, "hello", "msg_" + "0" * 32)
    assert send._refused(request, refused).status == 404
    assert slot.key not in crew.state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize(("mark", "value"), [("cron_run_read_only", True), ("executor", "remote")])
async def test_a_read_only_chat_takes_no_message(crew, mark, value) -> None:
    slot, chat = crew.chat()
    setattr(slot, mark, value)
    refused = await crew.post(chat, status=409)
    assert refused["error"]["code"] == "chat_read_only"
    assert _texts(slot) == [] and not slot._queue


# ── the body ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "not json",
        b"\xff\xfe",
        "[" * 100_000,
        [],
        {},
        {"text": ""},
        {"text": "  \n"},
        {"text": 3},
        {"text": "hi", "agent": "other"},
        {"text": "hi", "slot": "c2"},
    ],
    ids=lambda body: repr(body)[:20],
)
async def test_a_body_that_is_not_one_text_is_400(crew, body) -> None:
    slot, chat = crew.chat()
    refused = await crew.post(chat, body, status=400)
    assert refused["error"]["code"] == "invalid_request"
    assert _texts(slot) == []


@pytest.mark.asyncio
async def test_a_body_past_its_bound_is_413(crew, monkeypatch) -> None:
    _slot, chat = crew.chat()
    monkeypatch.setattr(send, "BODY_MAX", 100)
    refused = await crew.post(chat, {"text": "x" * 200}, status=413)
    assert refused["error"]["code"] == "payload_too_large"


@pytest.mark.asyncio
async def test_a_chunked_body_past_its_bound_is_413(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    monkeypatch.setattr(send, "BODY_MAX", 100)

    async def _chunks():
        for _ in range(4):
            yield b'{"text": "' + b"x" * 40

    resp = await crew.http.post(
        MESSAGES_PATH.replace("{chat_id}", chat),
        data=_chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert "Content-Length" not in resp.request_info.headers
    assert resp.status == 413
    assert (await resp.json())["error"]["code"] == "payload_too_large"
    assert _texts(slot) == []


@pytest.mark.asyncio
async def test_a_gzip_body_past_its_bound_once_unpacked_is_413(crew, monkeypatch) -> None:
    import gzip

    slot, chat = crew.chat()
    monkeypatch.setattr(send, "BODY_MAX", 100)
    packed = gzip.compress(json.dumps({"text": "x" * 500}).encode())
    assert len(packed) < 100
    refused = await crew.post(
        chat,
        packed,
        status=413,
        headers={"Content-Type": "application/json", "Content-Encoding": "gzip"},
    )
    assert refused["error"]["code"] == "payload_too_large"
    assert _texts(slot) == []


# ── the media type ───────────────────────────────────────────────────────────

_NOT_JSON = [
    pytest.param({"Content-Type": "text/plain"}, (), id="text-plain"),
    pytest.param({}, ("Content-Type",), id="none"),
    pytest.param({"Content-Type": "application/x-www-form-urlencoded"}, (), id="form"),
    pytest.param({"Content-Type": "multipart/form-data; boundary=b"}, (), id="multipart"),
]
_JSON = [
    pytest.param({"Content-Type": "application/json; charset=utf-8"}, (), id="json-utf8"),
    pytest.param({"Content-Type": "application/merge-patch+json"}, (), id="merge-patch"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("headers", "skip"), _NOT_JSON)
async def test_a_body_that_is_not_labelled_json_is_415(crew, seen, headers, skip) -> None:
    slot, chat = crew.chat()
    resp = await crew.http.post(
        MESSAGES_PATH.replace("{chat_id}", chat),
        data=json.dumps({"text": "hello"}).encode(),
        headers={**headers, **KEY},
        skip_auto_headers=skip,
    )
    refused = await resp.json()
    assert resp.status == 415, refused
    assert refused["error"]["code"] == "unsupported_media_type"
    assert refused["error"]["type"] == "invalid_request_error"
    assert resp.headers["X-Request-Id"] == refused["error"]["request_id"]
    assert resp.headers["Crew-API-Version"]
    assert seen == [] and _texts(slot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("headers", "skip"), _JSON)
async def test_a_body_labelled_json_as_the_dashboard_takes_it_is_sent(crew, headers, skip) -> None:
    slot, chat = crew.chat()
    sent = await crew.post(chat, headers=headers, skip_auto_headers=skip)
    assert sent["object"] == "chat.message"
    assert _texts(slot) == ["hello"]


@pytest.mark.asyncio
async def test_a_lower_case_type_with_another_charset_is_sent_once_intact(crew, seen) -> None:
    slot, chat = crew.chat()
    text = "héllo ✓"
    await crew.post(
        chat,
        json.dumps({"text": text}, ensure_ascii=False).encode("utf-16"),
        headers={"content-type": "application/json; charset=utf-16"},
    )
    [request] = seen
    assert request.headers.getall("Content-Type") == ["application/json"]
    assert _texts(slot) == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize(("headers", "skip"), _NOT_JSON + _JSON)
async def test_this_route_takes_the_media_types_the_dashboard_takes(crew, headers, skip) -> None:
    dashboards, _ = crew.chat("c2")
    _slot, chat = crew.chat()
    answers = []
    for path, body in (
        ("/api/chat", {"message": "hello", "slot": dashboards.key}),
        (MESSAGES_PATH.replace("{chat_id}", chat), {"text": "hello"}),
    ):
        resp = await crew.http.post(
            path, data=json.dumps(body).encode(), headers=headers, skip_auto_headers=skip
        )
        answers.append((resp.status, await resp.text()))
    refused = [status == 415 for status, _ in answers]
    assert refused[0] == refused[1], answers
    assert all(status == 415 or status < 300 for status, _ in answers), answers


def _cookie_app(crew: _Crew) -> web.Application:
    """The routes behind the real CSRF barrier and token auth, from another machine."""
    from kiro_crew.dashboard import server as server_mod

    @web.middleware
    async def _from_another_machine(request: web.Request, handler: Any) -> web.StreamResponse:
        return await handler(request.clone(remote="203.0.113.9"))

    app = _app(
        crew,
        _from_another_machine,
        server_mod._make_csrf_middleware("dashboard_user"),
        token_auth_middleware(),
    )
    app["allowed_origins"] = {"http://127.0.0.1:5476"}
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("origin", "content_type", "status"),
    [
        ("http://127.0.0.1:5476", "application/json", 202),
        ("http://127.0.0.1:5476", "text/plain", 415),
        ("https://evil.example", "application/json", 403),
        ("null", "application/json", 403),
        ("", "application/json", 403),
    ],
)
async def test_the_dashboard_cookie_reaches_the_route_behind_the_origin_check(
    crew, seen, monkeypatch, origin, content_type, status
) -> None:
    from token_auth_helpers import _session_token

    from kiro_crew.dashboard import server as server_mod

    async def _no_audit(*_args: Any) -> None:
        return None

    monkeypatch.setattr(server_mod, "_audit_denied", _no_audit)
    slot, chat = crew.chat()
    headers = {"Content-Type": content_type}
    if origin:
        headers["Origin"] = origin
    async with TestClient(TestServer(_cookie_app(crew), host="127.0.0.1")) as client:
        # The cookie is named by the port the request's Host names.
        headers["Cookie"] = f"mc_token_{client.port}={_session_token(OWNER)}"
        resp = await client.post(
            MESSAGES_PATH.replace("{chat_id}", chat),
            data=json.dumps({"text": "hello"}).encode(),
            headers=headers,
        )
        answer = await resp.text()
    assert resp.status == status, answer
    if status == 202:
        assert _texts(slot) == ["hello"]
    else:
        assert seen == [] and _texts(slot) == []


# ── the layers in front of the route ─────────────────────────────────────────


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
    crew, seen, headers, status, code
) -> None:
    import gzip

    from kiro_crew.dashboard import server as server_mod
    from kiro_crew.dashboard.crew_api_contract_refusals import contract_refusals_middleware
    from kiro_crew.dashboard.slowloris import reject_compressed_body_middleware

    slot, chat = crew.chat()
    app = _app(
        crew,
        contract_refusals_middleware,
        server_mod._make_deny_audit_middleware("dashboard_user"),
        server_mod._make_host_validation_middleware("dashboard_user"),
        reject_compressed_body_middleware,
        server_mod._make_csrf_middleware("dashboard_user"),
        _identity,
    )
    path = MESSAGES_PATH.replace("{chat_id}", chat)
    raw = b'{"text": "hello"}'
    async with TestClient(TestServer(app)) as client:
        own = f"http://127.0.0.1:{client.port}"
        app["allowed_origins"].add(own)
        sent = {"Origin": own, "Content-Type": "application/json"}
        body = gzip.compress(raw) if "Content-Encoding" in headers else raw
        resp = await client.post(path, data=body, headers={**sent, **headers})
        answer = await resp.json()
        assert (resp.status, answer["error"]["code"]) == (status, code), answer
        assert answer["error"]["request_id"] == resp.headers["X-Request-Id"]
        assert resp.headers["Crew-API-Version"]
        assert seen == [] and _texts(slot) == []
        ok = await client.post(path, data=raw, headers=sent)
        assert ok.status == 202, await ok.text()
        assert _texts(slot) == ["hello"]
    spec = Path(__file__).parents[1] / "docs/request-for-change/assets/crew-api/crew-public.yaml"
    post = yaml.safe_load(spec.read_text(encoding="utf-8"))["paths"][MESSAGES_PATH]["post"]
    named = post["responses"][str(status)]["content"]["application/json"]["examples"]
    assert code in named


@pytest.mark.asyncio
async def test_a_send_held_past_the_prune_budget_is_503_and_then_works(crew, monkeypatch) -> None:
    from kiro_crew.dashboard import server as server_mod

    monkeypatch.setattr(
        server_mod,
        "_CREWMATE_PRUNE_GATE_TIMEOUT_S",
        0.01,  # flake-ok: the prune never settles before set(), so the budget always expires
    )
    slot, chat = crew.chat()
    crew.state.crewmate_prune_settled = asyncio.Event()
    app = _app(crew)
    server_mod._register_crewmate_prune_gate(app, crew.state)
    path = MESSAGES_PATH.replace("{chat_id}", chat)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json={"text": "hello"}, headers=KEY)
        answer = await resp.json()
        assert (resp.status, answer["error"]["code"]) == (503, "prune_in_progress")
        assert _texts(slot) == []
        crew.state.crewmate_prune_settled.set()
        assert (await client.post(path, json={"text": "hello"}, headers=KEY)).status == 202
        assert _texts(slot) == ["hello"]


# ── who ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Test-User", "X-Test-Grant"])
async def test_anyone_but_the_machine_owner_is_403(crew, header) -> None:
    slot, chat = crew.chat()
    refused = await crew.post(chat, status=403, headers={header: "someone-else"})
    assert refused["error"]["code"] == "owner_only"
    assert _texts(slot) == []


@pytest.fixture
def seen(monkeypatch) -> list[web.Request]:
    """The requests this route hands to the dashboard's own send."""
    requests: list[web.Request] = []
    real = chat_handlers.api_chat

    async def _api_chat(request: web.Request) -> web.StreamResponse:
        requests.append(request)
        return await real(request)

    monkeypatch.setattr(chat_handlers, "api_chat", _api_chat)
    return requests


@pytest.mark.asyncio
async def test_the_send_is_the_callers_own_request(crew, seen) -> None:
    _slot, chat = crew.chat()
    await crew.post(chat)
    [request] = seen
    assert request["user"] == OWNER and request["app"] == ""
    assert request.remote == "127.0.0.1" and request.query["ws"] == "1"


async def _relayed(crew: _Crew, kind: CrewKind, user: str, chat: str) -> tuple[int, Any]:
    ingress = relay_ingress.RelayIngress(enabled=True)
    owner = {"owner_user_id": OWNER} if kind is CrewKind.PERSONAL else {}
    ingress.bind_host(HostBinding(crew_kind=kind, **owner))
    app = _app(
        crew,
        relay_ingress.relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
        token_auth_middleware(port=5476),
    )
    app[relay_ingress.RELAY_INGRESS_APP_KEY] = ingress
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            MESSAGES_PATH.replace("{chat_id}", chat),
            data=json.dumps({"text": "hello"}),
            headers=ingress.stamp_headers([("Content-Type", "application/json")], relay_user=user),
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_personal_crews_owner_sends_through_the_relay_and_stays_remote(crew, seen) -> None:
    slot, chat = crew.chat()
    status, sent = await _relayed(crew, CrewKind.PERSONAL, OWNER, chat)
    assert (status, sent.get("status")) == (202, "started"), sent
    [request] = seen
    # The clone keeps the relay's peer name: read off the socket again it would be this
    # computer's own address.
    assert request.remote == RELAY_REMOTE and not is_direct_local_request(request)
    assert _texts(slot) == ["hello"]


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["kiro-user.teammate-0002", OWNER])
async def test_a_team_crews_caller_is_403_through_the_relay(crew, seen, user) -> None:
    slot, chat = crew.chat()
    status, refused = await _relayed(crew, CrewKind.TEAM, user, chat)
    assert (status, refused["error"]["code"]) == (403, "owner_only")
    assert seen == [] and _texts(slot) == []


# ── the tables and the contract ──────────────────────────────────────────────


def test_the_route_is_one_row_in_every_table() -> None:
    key = ("POST", MESSAGES_PATH)
    # Served to an app on its own chats only (``crew_api_app_chats``).
    assert key in crew_api_auth.APP_SERVED_ROUTES
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[MESSAGES_PATH] == send.OPERATION
    assert route_access.ROUTES[key].action == send.OPERATION
    public = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
    op = public["paths"][MESSAGES_PATH]["post"]
    assert op["x-crew-available-to"] == ["owner", "app"]
    assert op["x-crew-scope"] == "chats:write"


def test_an_id_passes_the_send_ids_own_check() -> None:
    from kiro_crew.dashboard.chat_delivery import normalize_send_id

    for n in range(500):
        made = "msg_" + idem._digest(str(n))[:32]
        assert normalize_send_id(made) == made


@pytest.mark.asyncio
async def test_the_answer_fits_the_contract(crew) -> None:
    _slot, chat = crew.chat()
    components = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))
    schema = {"$ref": "#/components/schemas/ChatMessage", "components": components["components"]}
    Draft202012Validator(schema).validate(await crew.post(chat))


@pytest.mark.parametrize("count", [0, 1, 14, 100])
def test_every_message_id_the_turn_took_is_listed_in_order(count) -> None:
    ids = tuple(f"msg_{n:032x}" for n in range(count))
    record = stream._Turn("c1", "h", 1, "resp_" + "0" * 32, 0, "", message_ids=ids)
    builder = stream._Builder(record, "chat_x")
    responses = [e["response"] for e in [*builder.start(), *builder.end("completed")]]
    assert len(responses) == 3
    for response in responses:
        assert response["crew"]["message_ids"] == list(ids)
        assert response["metadata"] == {"chat": "chat_x", "turn": "1"}


@pytest.mark.asyncio
async def test_a_turn_that_takes_many_queued_messages_lists_them_all(crew, monkeypatch) -> None:
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = True
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    slot, chat = crew.chat()
    first = await crew.running(slot)
    sent = [await crew.post(chat, {"text": f"m{n}"}) for n in range(14)]
    assert {s["status"] for s in sent} == {"queued"}
    # The first turn ends; the merged turn that takes all 14 holds on a new event.
    ended, crew.engine.go = crew.engine.go, asyncio.Event()
    ended.set()
    await async_wait_until(
        lambda: (r := stream.running(crew.state, slot.key)) is not None and r is not first
    )
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.message_ids == tuple(s["id"] for s in sent)
    live = await _created(crew, chat)
    later = await _created(crew, chat)
    assert live["crew"]["message_ids"] == [s["id"] for s in sent]
    assert live["metadata"] == {"chat": chat, "turn": str(record.turn)}
    assert (later["crew"], later["metadata"]) == (live["crew"], live["metadata"])


@pytest.mark.asyncio
@pytest.mark.parametrize(("app", "bot"), [("", False), ("some-app", False), ("", True)])
@pytest.mark.parametrize("busy", ["", "queue", "steer"])
@pytest.mark.parametrize("field", ["sendId", "sendIds"])
async def test_a_client_cannot_give_its_message_an_id_of_this_route(
    crew, monkeypatch, app, bot, busy, field
) -> None:
    slot = crew.bots_chat(monkeypatch) if bot else crew.chat()[0]
    slot._app = app
    theirs = "msg_" + "0" * 32
    waiting = stream.expect(crew.state, slot.key, theirs)
    if busy:
        await crew.running(slot)
        crew.takes_steers(slot)
    resp = await crew.http.post(
        "/api/chat?ws=1",
        json={
            "message": "mine",
            "slot": slot.key,
            "steer": busy == "steer",
            "responsive": bot,
            "meta": {field: theirs if field == "sendId" else [theirs]},
        },
        headers={"X-Test-App": app},
    )
    assert resp.status == 200, await resp.text()
    assert not any(send._names(entry, theirs) for entry in slot._queue)
    await crew.settle(slot)
    assert "mine" in _texts(slot) and "mine" in "".join(crew.engine.prompts)
    assert not any(send._names(row, theirs) for row in slot.messages)
    assert not waiting.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_the_dashboards_own_send_keeps_its_id(crew, busy) -> None:
    slot, _chat = crew.chat()
    if busy:
        await crew.running(slot)
    resp = await crew.http.post(
        "/api/chat?ws=1",
        json={"message": "mine", "slot": slot.key, "meta": {"sendId": "s-abc-123"}},
    )
    assert resp.status == 200, await resp.text()
    await crew.settle(slot)
    assert [m["meta"].get("sendId") for m in slot.messages if m["content"] == "mine"] == [
        "s-abc-123"
    ]


def test_a_clients_other_ids_stay() -> None:
    theirs = "msg_" + "0" * 32
    meta = {"sendId": "s-1", "sendIds": ["s-1", theirs, 3], "files": ["a"]}
    assert stream.without_message_ids(meta) == {**meta, "sendIds": ["s-1", 3]}
    assert stream.without_message_ids({"sendId": theirs, "files": ["a"]}) == {"files": ["a"]}


def test_a_long_list_of_ids_keeps_exactly_what_is_not_ours() -> None:
    ours = [f"msg_{n:032x}" for n in range(5000)]
    others = [f"s-{n}" for n in range(5000)] + [3, None, ["x"], "msg_short", ours[0] + "0"]
    mixed = [value for pair in zip(ours, others) for value in pair] + others[5000:]
    meta = {"sendId": ours[1], "sendIds": mixed, "files": ["a"]}
    assert stream.without_message_ids(meta) == {"sendIds": others, "files": ["a"]}


def test_only_this_routes_ids_are_named() -> None:
    mine = "msg_" + "a" * 32
    row = {"meta": {"sendId": "dashboard-id", "sendIds": ["dashboard-id", mine, 3]}}
    assert stream.sent_ids(SimpleNamespace(_current_message=row, _queued_entries=())) == (mine,)
    assert stream.sent_ids(MagicMock()) == ()
