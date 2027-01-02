"""An app's own chats on ``/v1/crew/chats`` (``crew_api_app_chats``): what a grant that
holds ``chats:write`` may create, reach, read, send, stop, close and see waiting, and what
the owner's own acts and a revoke leave it.

``crew`` and its engine double are those of ``test_crew_api_chat_send``: a real dashboard
state, chat list, ``api_chat``, queue handlers and turn runner. The grant record is a
stand-in that says which Bots each grant may run and whether it still works; the tests
of the memory setting and of the scope's darkness use the real record.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_chat_send import OWNER, _Crew

from kiro_crew.dashboard import chat_handlers, crew_api_app_chats, crew_api_chat_cancel
from kiro_crew.dashboard import crew_api_chat_close as close
from kiro_crew.dashboard import crew_api_chat_create as create
from kiro_crew.dashboard import crew_api_chat_items as items
from kiro_crew.dashboard import crew_api_chat_queue as queue
from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as stream_route
from kiro_crew.dashboard import crew_api_chats
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import crew_api_unattended
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_turn import app_agent_binding
from kiro_crew.dashboard.crew_api_chat_names import (
    CANCEL_PATH,
    CLOSE_PATH,
    ITEMS_PATH,
    MESSAGES_PATH,
    PATH,
    QUEUE_PATH,
    QUEUED_PATH,
    RUN_QUEUED_PATH,
)
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_QUEUE_KEY,
    durable_queue_entries,
    sanitize_restored_queue,
)
from kiro_crew.testing.wait import async_wait_until, default_timeout

GRANT, OTHER = "grt_aaaaaaaaaaaaaaaa", "grt_bbbbbbbbbbbbbbbb"
#: What the owner reads in a chat of :data:`GRANT` while that grant is paused.
PAUSED_SAID = (
    "This app is paused, so this chat can't run turns now. "
    f"Resume it with kirocrew grants resume {GRANT} to keep going."
)
#: What the owner reads in a chat of an installed App that is off, or whose preview is off.
OFF_SAID = (
    'This app is off. Turn on "Let installed Apps chat with your Bots" in Settings > '
    "Developer > Feature previews and try again. If it is still off, enable the App in Apps, "
    "turning it off first if it is on. Scheduled jobs of the App that you deleted will come back."
)
APP_NAME = "Notely"
#: The dashboard's edit of a queued message (``routes/chat.py``).
QUEUE_EDIT_PATH = "/api/chat/slots/{slot}/queue/{queue_id}"
WRITE = crew_api_app_chats.SCOPE


def _token(grant: str, scopes: str = WRITE) -> dict[str, str]:
    """The header of a stand-in app token: its grant and scopes, read back by ``verify``."""
    return {"Authorization": f"Bearer t.{grant}.{scopes.replace(' ', '+')}"}


def _read_token(token: str) -> tuple[str, frozenset[str]] | None:
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "t":
        return None
    return parts[1], frozenset(parts[2].split("+"))


AS_APP = _token(GRANT)
AS_OTHER = _token(OTHER)


class _Grants:
    """The grant record as the routes and the turn read it: each grant's status and Bots."""

    def __init__(self) -> None:
        self.status = {GRANT: la.ACTIVE, OTHER: la.ACTIVE}
        self.bots = ["ada"]
        # The setting a local grant gets unless the owner picks another.
        self.memory = la.MEMORY_DEFAULT
        self.kind = la.KIND_LOCAL
        # Who paused a paused grant: the owner, or the App's own disable.
        self.paused_by = la.PAUSED_BY_USER

    def bots_a_turn_may_run(self, grant_id: str, _now_is: Any) -> list[str]:
        return list(self.bots) if self.status.get(grant_id) == la.ACTIVE else []

    def chat_list_access(self, _grant_id: str) -> tuple[bool, bool]:
        return False, False

    def works_now(self, grant_id: str) -> bool:
        return self.status.get(grant_id) in (la.ACTIVE, la.PAUSED)

    def memory_setting(self, _grant_id: str) -> str:
        return self.memory

    def active_now(self, grant_id: str) -> bool:
        return self.status.get(grant_id) == la.ACTIVE

    def grant(self, grant_id: str) -> dict[str, Any] | None:
        if not self.works_now(grant_id):
            return None
        paused = self.status.get(grant_id) == la.PAUSED
        return {
            "client_name": APP_NAME,
            "kind": self.kind,
            "pause": {"by": self.paused_by} if paused else None,
        }

    def verify(self, token: str, **_: Any) -> Any:
        read = _read_token(token)
        if read is None or not self.works_now(read[0]):
            return None
        return SimpleNamespace(
            grant_id=read[0],
            scopes=read[1],
            entitlements=frozenset(),
            paused=self.status[read[0]] == la.PAUSED,
            kind=la.KIND_INSTALLED,
        )


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    request["app"] = ""
    request["user"] = OWNER
    request["is_dashboard_user"] = True
    read = _read_token(request.headers.get("Authorization", "").removeprefix("Bearer "))
    if read is not None:
        grant, scopes = read
        request["app"] = f"local-grant:{grant}"
        request["is_dashboard_user"] = False
        request[CREDENTIAL_KEY] = SimpleNamespace(
            grant_id=grant, scopes=scopes, entitlements=frozenset()
        )
    return await handler(request)


def _routes(made: _Crew) -> web.Application:
    app = web.Application(middlewares=[_identity])
    app["state"] = made.state
    app["allowed_origins"] = set()
    app[idem.STORE_KEY] = idem.IdempotencyStore(directory=made.tmp_path / "idem")
    app.router.add_get(PATH, crew_api_chats.api_chats)
    app.router.add_post(PATH, create.api_chat_create)
    app.router.add_get(ITEMS_PATH, items.api_chat_items)
    app.router.add_get(stream_route.PATH, stream_route.api_chat_stream)
    app.router.add_post(MESSAGES_PATH, send.api_chat_message_send)
    app.router.add_post(CANCEL_PATH, crew_api_chat_cancel.api_chat_turn_cancel)
    app.router.add_post(CLOSE_PATH, close.api_chat_close)
    app.router.add_get(QUEUE_PATH, queue.api_chat_queue)
    app.router.add_delete(QUEUED_PATH, queue.api_chat_queue_delete)
    app.router.add_post(RUN_QUEUED_PATH, queue.api_chat_queue_run)
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    app.router.add_patch(QUEUE_EDIT_PATH, chat_handlers.api_chat_slot_queue_edit)
    return app


def _settings() -> Any:
    """The settings of a gateway with one Bot, ``ada``."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.sections import KiroCrewAgentConfig

    config = KiroCrewConfig()
    config.agents = {"ada": KiroCrewAgentConfig()}
    return config


@pytest.fixture
def grants(monkeypatch) -> _Grants:
    made = _Grants()
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: made)
    # ``ada`` has no member id, as its session's record says (``runs_listed_bot``).
    monkeypatch.setattr(la, "bot_identities", lambda _cfg: {"ada": None})
    from kiro_crew.dashboard import crew_api_grant_engine

    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))
    return made


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch, grants):
    from kiro_crew.config import KiroCrewConfig

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: _settings())
    made = _Crew(tmp_path)
    async with TestClient(TestServer(_routes(made))) as client:
        made.http = client
        try:
            yield made
        finally:
            for slot in made.state._slots.values():
                slot._queue.clear()
            await made.settle(*made.state._slots.values())


async def _call(
    made: _Crew, method: str, path: str, body: Any = None, *, status: int, headers: Any = None
) -> dict[str, Any]:
    resp = await made.http.request(
        method,
        path,
        data=None if body is None else json.dumps(body),
        headers={
            **({"Content-Type": "application/json"} if body is not None else {}),
            **(headers or {}),
        },
    )
    text = await resp.text()
    assert resp.status == status, text
    return json.loads(text) if text else {}


async def _made(made: _Crew, title: str = "Plan", headers: Any = None) -> tuple[Any, str]:
    """A chat the app creates: its slot and its id."""
    row = await _call(
        made, "POST", PATH, {"bot": "ada", "title": title}, status=201, headers=headers or AS_APP
    )
    slot = next(s for s in made.state._slots.values() if made.id_of(s) == row["id"])
    return slot, row["id"]


def _at(path: str, chat: str, **more: str) -> str:
    out = path.replace("{chat_id}", chat)
    for key, value in more.items():
        out = out.replace("{" + key + "}", value)
    return out


async def _owner_turn(made: _Crew, slot: Any) -> stream._Turn:
    """A turn the owner typed in *slot*, held running."""
    return await made.running(slot)


def _owner_queues(slot: Any, text: str = "owner waits") -> str:
    """A message the owner queued in the dashboard; its id."""
    message_id = "msg_" + "e" * 32
    slot._queue.append(
        {"id": "q-owner", "content": text, "kind": "", "meta": {"sendId": message_id}}
    )
    return message_id


async def _owner_types(made: _Crew, slot: Any, text: str) -> None:
    """The owner types *text* in the dashboard."""
    resp = await made.http.post("/api/chat", json={"message": text, "slot": slot.key})
    assert resp.status < 300, await resp.text()


async def _app_sends(made: _Crew, chat: str, text: str = "from the app", **more: Any) -> dict:
    return await _call(
        made, "POST", _at(MESSAGES_PATH, chat), {"text": text, **more}, status=202, headers=AS_APP
    )


# ── creating a chat ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_created_chat_belongs_to_the_grant_and_is_filed_in_the_apps_folder(crew) -> None:
    crew.state._folders.append({"id": "f-owner", "name": APP_NAME, "parent_id": ""})
    slot, chat = await _made(crew)
    assert slot._app == f"local-grant:{GRANT}"
    assert slot.key.startswith(crew_api_app_chats.KEY_PREFIX)
    assert not slot.key.startswith("resp-g-")
    assert slot.title == "Plan" and slot.agent == "ada"
    folder = next(f for f in crew.state._folders if f["id"] == slot.folder_id)
    assert folder["name"] == APP_NAME and folder["id"] != "f-owner"
    again, _ = await _made(crew, "Second")
    assert again.folder_id == slot.folder_id
    assert sum(f.get("name") == APP_NAME for f in crew.state._folders) == 2
    listed = await _call(crew, "GET", PATH, status=200, headers=AS_APP)
    assert {row["id"] for row in listed["data"]} == {chat, crew.id_of(again)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [{"bot": "ada"}, {"title": "t"}, {"bot": "ada", "title": "t", "memory_mode": "persistent"}],
)
async def test_a_create_body_is_the_bot_and_the_title_and_nothing_else(crew, body) -> None:
    answer = await _call(crew, "POST", PATH, body, status=400, headers=AS_APP)
    assert answer["error"]["code"] == "invalid_request"
    assert not any(k.startswith(crew_api_app_chats.KEY_PREFIX) for k in crew.state._slots)


@pytest.mark.asyncio
async def test_a_bot_the_grant_may_not_run_is_model_not_found(crew) -> None:
    answer = await _call(
        crew, "POST", PATH, {"bot": "zed", "title": "t"}, status=404, headers=AS_APP
    )
    assert answer["error"]["code"] == "model_not_found"


@pytest.mark.asyncio
async def test_without_the_scope_the_routes_stay_refused(crew) -> None:
    slot, chat = await _made(crew)
    held = _token(GRANT, "chats:list")
    await _call(crew, "POST", PATH, {"bot": "ada", "title": "t"}, status=403, headers=held)
    await _call(crew, "GET", _at(ITEMS_PATH, chat), status=403, headers=held)


# ── which chats ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_every_chat_but_the_grants_own_is_an_unknown_id(crew) -> None:
    own, own_id = await _made(crew)
    theirs, theirs_id = await _made(crew, headers=AS_OTHER)
    one_turn = crew.state.get_or_create_slot("resp-g-" + "a" * 32, app=f"local-grant:{GRANT}")
    kit = crew.state.get_or_create_slot("notely-chat1", app="notely")
    owners, owners_id = crew.chat("mine")
    unknown = "chat_" + "0" * 32
    for slot, chat in [
        (theirs, theirs_id),
        (one_turn, crew.id_of(one_turn)),
        (kit, crew.id_of(kit)),
        (owners, owners_id),
        (None, unknown),
    ]:
        for method, path, body in [
            ("GET", _at(ITEMS_PATH, chat), None),
            ("GET", _at(QUEUE_PATH, chat), None),
            ("POST", _at(MESSAGES_PATH, chat), {"text": "hi"}),
            ("POST", _at(CLOSE_PATH, chat), {}),
        ]:
            answer = await _call(crew, method, path, body, status=404, headers=AS_APP)
            assert answer["error"]["code"] == "not_found", (slot, path)
    listed = await _call(crew, "GET", PATH, status=200, headers=AS_APP)
    assert [row["id"] for row in listed["data"]] == [own_id]


# ── sending ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra", [{"files": ["file_" + "a" * 32]}, {"when_busy": "steer"}, {"meta": {}}]
)
async def test_an_app_sends_text_only_and_never_steers(crew, extra) -> None:
    _slot, chat = await _made(crew)
    body = {"text": "hi", **extra}
    answer = await _call(crew, "POST", _at(MESSAGES_PATH, chat), body, status=400, headers=AS_APP)
    assert answer["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_an_app_message_during_the_owners_turn_waits_and_never_joins_it(crew) -> None:
    slot, chat = await _made(crew)
    record = await _owner_turn(crew, slot)
    crew.takes_steers(slot)
    sent = await _app_sends(crew, chat)
    assert sent["status"] == "queued"
    assert crew.engine.steers == [] and stream.running(crew.state, slot.key) is record
    assert [e["meta"][crew_api_app_chats.GRANT_META_KEY] for e in slot._queue] == [GRANT]


# ── the queue ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_sees_takes_back_and_runs_only_what_it_queued(crew) -> None:
    slot, chat = await _made(crew)
    record = await _owner_turn(crew, slot)
    owners = _owner_queues(slot)
    app = await _app_sends(crew, chat, when_busy="queue")
    listed = await _call(crew, "GET", _at(QUEUE_PATH, chat), status=200, headers=AS_APP)
    assert [row["id"] for row in listed["data"]] == [app["id"]]
    assert listed["other_waiting"] == 1
    gone = await _call(
        crew, "DELETE", _at(QUEUED_PATH, chat, message_id=owners), status=404, headers=AS_APP
    )
    assert gone["error"]["code"] == "message_not_waiting"
    busy = await _call(
        crew,
        "POST",
        _at(RUN_QUEUED_PATH, chat, message_id=app["id"]),
        {},
        status=409,
        headers=AS_APP,
    )
    assert busy["error"]["code"] == "chat_busy"
    assert stream.running(crew.state, slot.key) is record and record.result is None
    await _call(
        crew, "DELETE", _at(QUEUED_PATH, chat, message_id=app["id"]), status=200, headers=AS_APP
    )
    assert len(slot._queue) == 1


@pytest.mark.asyncio
async def test_queued_messages_of_the_app_and_the_owner_never_share_a_turn(crew) -> None:
    slot, chat = await _made(crew)
    owner = await _owner_turn(crew, slot)
    for text in ("app one", "app two"):
        assert (await _app_sends(crew, chat, text, when_busy="queue"))["status"] == "queued"
    await _owner_types(crew, slot, "owner three")
    assert len(slot._queue) == 3
    turns: list[tuple[str, str, int, int]] = []
    record = owner
    while True:
        # The running turn ends; the one its queue starts holds until it is read.
        crew.engine.go.set()
        crew.engine.go.clear()
        await async_wait_until(
            lambda r=record: (not slot.running and not slot._queue)
            or ((now := stream.running(crew.state, slot.key)) is not None and now is not r)
        )
        record = stream.running(crew.state, slot.key)
        if record is None:
            break
        follow = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
        follow.close()
        turns.append(
            (
                record.starter,
                crew.engine.prompts[-1],
                crew.state.background_turn_stats()["running"],
                follow.status,
            )
        )
    app_turns = [t for t in turns if t[0] == GRANT]
    assert [t[0] for t in turns] == [GRANT] * len(app_turns) + [""]
    assert app_turns and all("owner three" not in t[1] for t in app_turns)
    assert "app one" in app_turns[0][1] and "app two" in app_turns[-1][1]
    assert "owner three" in turns[-1][1] and "app" not in turns[-1][1]
    # Each app turn holds a background permit and the app follows it; the owner's does
    # not, and the app is not given it.
    assert [t[2:] for t in turns] == [(1, 200)] * len(app_turns) + [(0, 404)]
    await crew.settle(slot)
    shown = await _call(crew, "GET", _at(ITEMS_PATH, chat), status=200, headers=AS_APP)
    texts = " ".join(
        part.get("text", "")
        for item in shown["data"]
        if item["type"] == "message"
        for part in item["content"]
    )
    assert "app one" in texts and "app two" in texts
    assert "owner three" not in texts and "typed" not in texts


@pytest.mark.asyncio
@pytest.mark.parametrize("editor", ["owner", "teammate"])
async def test_an_edit_of_an_apps_queued_message_is_the_editors(crew, monkeypatch, editor) -> None:
    if editor == "teammate":
        from kiro_crew.dashboard.handlers import source_providers
        from kiro_crew.shared_crew import turn_sender

        monkeypatch.setattr(turn_sender, "sender_of", lambda _request: ("github:mate",))
        monkeypatch.setattr(source_providers, "is_host_owner_dashboard_request", lambda _r: False)
    slot, chat = await _made(crew)
    owner = await _owner_turn(crew, slot)
    sent = await _app_sends(crew, chat, "app words", when_busy="queue")
    (entry,) = slot._queue
    resp = await crew.http.patch(
        QUEUE_EDIT_PATH.format(slot=slot.key, queue_id=entry["id"]),
        json={"content": "OWNER SECRET"},
    )
    assert resp.status == 200, await resp.text()
    assert crew_api_app_chats.GRANT_META_KEY not in entry["meta"]
    assert sent["id"] not in stream.meta_message_ids(entry["meta"])
    listed = await _call(crew, "GET", _at(QUEUE_PATH, chat), status=200, headers=AS_APP)
    assert listed["data"] == [] and listed["other_waiting"] == 1
    gone = await _call(
        crew, "DELETE", _at(QUEUED_PATH, chat, message_id=sent["id"]), status=404, headers=AS_APP
    )
    assert gone["error"]["code"] == "message_not_waiting"
    # The owner's turn ends; the edited message's turn holds until it is read.
    crew.engine.go.set()
    crew.engine.go.clear()
    await async_wait_until(
        lambda: (now := stream.running(crew.state, slot.key)) is not None and now is not owner
    )
    record = stream.running(crew.state, slot.key)
    assert record.starter == "" and "OWNER SECRET" in crew.engine.prompts[-1]
    # No turn of the editor's answers to the id the app was given.
    assert sent["id"] not in record.message_ids
    await crew.settle(slot)
    shown = await _call(crew, "GET", _at(ITEMS_PATH, chat), status=200, headers=AS_APP)
    assert "OWNER SECRET" not in json.dumps(shown)


@pytest.mark.asyncio
@pytest.mark.parametrize("steered", [False, True])
async def test_a_question_answered_in_the_apps_turn_is_the_apps_until_the_owner_steers(
    crew, steered
) -> None:
    from kiro_crew.acp import types as acp

    asked, answered = asyncio.Event(), asyncio.Event()

    async def asks(message: Any):
        crew.engine.prompts.append(str(message))
        yield acp.AcpEvent(kind=acp.EVENT_TOOL_CALL, tool_call_id="q1", title="ask_question")
        # A second call of the app's part, done before any steer.
        yield acp.AcpEvent(kind=acp.EVENT_TOOL_CALL, tool_call_id="b1", title="read notes")
        yield acp.AcpEvent(
            kind=acp.EVENT_TOOL_RESULT, tool_call_id="b1", tool_output="B OUT", tool_final=True
        )
        asked.set()
        # The card is open until the owner answers it; the answer is the call's output.
        await answered.wait()
        yield acp.AcpEvent(
            kind=acp.EVENT_TOOL_RESULT,
            tool_call_id="q1",
            tool_output="OWNER ANSWER",
            tool_final=True,
            tool_status="completed",
        )
        yield acp.AcpEvent(kind=acp.EVENT_COMPLETE, stop_reason="")

    crew.state.sessions.get_or_create.return_value[0].stream = asks
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "app asks")
    await asyncio.wait_for(asked.wait(), default_timeout())
    if steered:
        crew.takes_steers(slot)
        resp = await crew.http.post(
            "/api/chat", json={"message": "owner steers", "slot": slot.key, "steer": True}
        )
        assert resp.status == 200, await resp.text()
    answered.set()
    await crew.settle(slot)
    shown = await _call(crew, "GET", _at(ITEMS_PATH, chat), status=200, headers=AS_APP)
    calls = {i["name"]: i.get("output") for i in shown["data"] if i["type"] == "mcp_call"}
    # The rule: an app reads its own turns' tool calls with their input and output, and
    # none of the owner's part of a turn. After a steer the question stays the app's and
    # only the answer is not.
    assert calls == {"ask_question": None if steered else "OWNER ANSWER", "read notes": "B OUT"}
    assert "owner steers" not in json.dumps(shown)
    assert any((row.get("meta") or {}).get("output") == "OWNER ANSWER" for row in slot.messages)


def test_an_ordinary_chats_queue_merges_as_it_always_has() -> None:
    from kiro_crew.dashboard.chat_utils_injected_rows import _dequeue_next_message

    mark = {crew_api_app_chats.GRANT_META_KEY: GRANT}
    plain = SimpleNamespace(
        _queue=[{"id": f"q{i}", "content": f"m{i}", "meta": {}} for i in range(3)]
    )
    text, taken = _dequeue_next_message(plain, True)
    assert [e["id"] for e in taken] == ["q0", "q1", "q2"] and not plain._queue
    door = SimpleNamespace(
        _queue=[
            {"id": "a1", "content": "app one", "meta": dict(mark)},
            {"id": "a2", "content": "app two", "meta": dict(mark)},
            {"id": "o1", "content": "owner", "meta": {}},
        ],
        queue_pop=lambda i: door._queue.pop(i),
    )
    _text, first = _dequeue_next_message(door, True)
    _text, second = _dequeue_next_message(door, True)
    assert [[e["id"] for e in t] for t in (first, second)] == [["a1", "a2"], ["o1"]]


def test_a_queued_message_keeps_its_grant_across_a_restart_and_an_unmarked_one_has_none() -> None:
    entries = [
        {"id": "a1", "content": "app", "meta": {crew_api_app_chats.GRANT_META_KEY: GRANT}},
        {"id": "o1", "content": "owner", "meta": {}},
    ]
    restored = sanitize_restored_queue(durable_queue_entries(entries))
    assert [crew_api_app_chats.entry_grant(e) for e in restored] == [GRANT, ""]
    assert all(e[RESTORED_QUEUE_KEY] for e in restored)


# ── stream, cancel, items ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_running_turn_is_neither_streamed_to_nor_stopped_by_the_app(crew) -> None:
    slot, chat = await _made(crew)
    record = await _owner_turn(crew, slot)
    assert record.starter == ""
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 404 and (await resp.json())["error"]["code"] == "turn_not_running"
    ended = await _call(
        crew,
        "POST",
        _at(CANCEL_PATH, chat),
        {"response_id": record.response_id},
        status=410,
        headers=AS_APP,
    )
    assert ended["error"]["code"] == "response_ended"
    assert stream.running(crew.state, slot.key) is record and record.result is None


@pytest.mark.asyncio
async def test_an_app_follows_and_stops_a_turn_it_started_also_one_that_waited(crew) -> None:
    slot, chat = await _made(crew)
    crew.engine.go.clear()
    sent = await _app_sends(crew, chat)
    record = stream.running(crew.state, slot.key)
    assert sent["status"] == "started" and record.starter == GRANT
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    owner = await _owner_turn(crew, slot)
    waited = await _app_sends(crew, chat)
    assert waited["status"] == "queued"
    # The owner's turn ends; the turn its queue starts holds until the test ends.
    crew.engine.go.set()
    crew.engine.go.clear()
    await async_wait_until(
        lambda: (r := stream.running(crew.state, slot.key)) is not None and r is not owner
    )
    drained = stream.running(crew.state, slot.key)
    assert drained.starter == GRANT
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 200 and resp.content_type == "text/event-stream"
    resp.close()
    from test_crew_api_chat_cancel import _Stops

    crew.state.sessions.stop_turn = stops = _Stops(crew)
    crew.state.sessions.is_compacting = lambda _key: False
    stopping = await _call(
        crew,
        "POST",
        _at(CANCEL_PATH, chat),
        {"response_id": drained.response_id},
        status=200,
        headers=AS_APP,
    )
    assert stopping["status"] == "cancelling" and [c["key"] for c in stops.calls] == [
        "dashboard:" + slot.key
    ]


def _row(role: str, text: str, mid: str, grant: str = "", **meta: Any) -> dict[str, Any]:
    if grant:
        meta[crew_api_app_chats.GRANT_META_KEY] = grant
    return {
        "role": role,
        "content": text,
        "ts": "2026-12-30T00:00:00Z",
        "meta": {"mid": mid, **meta},
    }


def test_items_give_an_app_the_turns_it_started_up_to_the_owners_steer() -> None:
    rows = [
        _row("user", "app asks", "m1", GRANT),
        _row("assistant", "reply to app", "m2"),
        _row("tool", "Tool: run", "m3", tool_call_id="c1", kind="execute", input="ls"),
        _row("user", "owner asks", "m4"),
        _row("assistant", "reply to owner", "m5"),
        _row("tool", "Tool: run", "m6", tool_call_id="c2", kind="execute", input="cat"),
        _row("user", "app again", "m7", GRANT),
        _row("user", "owner steers in", "m8", steer=True),
        _row("assistant", "mixed reply", "m9"),
        _row("user", "other grant", "m10", OTHER),
        _row("assistant", "other reply", "m11"),
        _row("user", "old row with no mark", "m12"),
        _row("assistant", "old reply", "m13"),
    ]
    key = b"k" * 32
    shown = items._items(rows, key, "h", grant=GRANT)
    texts = [
        part["text"] for item in shown if item["type"] == "message" for part in item["content"]
    ]
    assert texts == ["app asks", "reply to app", "app again"]
    assert [item["arguments"] for item in shown if item["type"] == "mcp_call"] == ["ls"]
    assert len(items._items(rows, key, "h")) > len(shown)


def test_items_give_an_app_no_turn_it_did_not_open_and_end_its_own_at_any_steer() -> None:
    from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS

    kind = sorted(TURN_OPENING_INJECT_KINDS)[0]
    rows = [
        _row("nudge", "loop wakes", "m1"),
        _row("assistant", "reply to the loop", "m2"),
        _row("inject", "a cron says", "m3", injectKind=kind),
        _row("assistant", "reply to the cron", "m4"),
        _row("subagent", "a subagent ends", "m5"),
        _row("assistant", "reply to the subagent", "m6"),
        _row("user", "app asks", "m7", GRANT),
        _row("assistant", "reply to app", "m8"),
        _row("nudge", "a loop steers in", "m9", steer=True),
        _row("assistant", "reply after the steer", "m10"),
    ]
    shown = items._items(rows, b"k" * 32, "h", grant=GRANT)
    texts = [
        part["text"] for item in shown if item["type"] == "message" for part in item["content"]
    ]
    assert texts == ["app asks", "reply to app"]


@pytest.mark.asyncio
async def test_a_steer_from_any_path_makes_the_apps_turn_the_owners(crew, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn

    slot, chat = await _made(crew)
    crew.engine.go.clear()
    await _app_sends(crew, chat, "app asks")
    crew.takes_steers(slot)
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.starter == GRANT
    # A peer session's send_message, not the dashboard composer.
    outcome = await steer_into_running_turn(crew.state, slot, "a peer steers", admission={})
    assert outcome == STEER_STEERED and crew.engine.steers == ["a peer steers"]
    assert record.starter == "" and record.joined_at is not None
    asked = AsyncMock(return_value=None)
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", asked)
    turn = _turn(slot, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.state = crew.state
    assert await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {}) == ""
    assert not asked.called


def _stalled_steers(slot: Any, outcome: Any) -> asyncio.Event:
    """Steers to *slot*'s turn hang on stdin until the event is set, then give *outcome*
    (a bool, or an exception to raise)."""
    let_go = asyncio.Event()

    async def steer(text: str, **_: Any) -> bool:
        await let_go.wait()
        if isinstance(outcome, BaseException):
            raise outcome
        return bool(outcome)

    slot._acp_client = SimpleNamespace(supports_steer=True, steer=steer)
    return let_go


async def _stream_events(resp: Any) -> list[dict[str, Any]]:
    body = await asyncio.wait_for(resp.text(), default_timeout())
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


#: Every place outside the engine layer (``acp/``, ``providers/``, where ``steer`` is
#: defined and forwarded) that writes a steer to a running turn, by a call or by taking
#: the method to call later, and why it may. ``chat_delivery.steer_into_running_turn``
#: marks the turn as no app's (``crew_api_chat_stream.steer_sending``); every other one
#: either never reaches an app's chat or must not take the turn from the app.
_STEER_WRITERS = {
    "dashboard/chat_delivery.py": "steer_into_running_turn, the one place that marks",
    "dashboard/steer_retract.py": "sends again steers a take-back dropped, already marked",
    # The gateway's own text, unmarked on purpose: no person joined the app's turn.
    "dashboard/chat_turn/deny_chokepoints.py": "the gateway's own refusal notice",
    "deny_notice.py": "the gateway's own refusal notice",
    "subagent_manager/continuation.py": "a subagent's own session, never an app's chat",
    "dashboard/handlers/side.py": "a side question's own side: session, never an app's chat",
    # A channel steers the session of its own thread; an app's chat is bound to none.
    "slack/midturn.py": "a Slack thread's own session",
    "discord/transport_dispatch_midturn.py": "a Discord channel's own session",
    "telegram/dispatch/midturn.py": "a Telegram chat's own session",
    "feishu/transport_dispatch.py": "a Feishu chat's own session",
    "imessage/transport_dispatch.py": "an iMessage chat's own session",
    "teams/transport_dispatch.py": "a Teams chat's own session",
    "webex/transport_dispatch.py": "a Webex room's own session",
    "whatsapp/transport_dispatch.py": "a WhatsApp chat's own session",
    "wecom/transport_dispatch.py": "a WeCom chat's own session",
    "weixin/transport_dispatch.py": "a Weixin chat's own session",
}


def test_every_steer_written_to_a_turn_passes_the_one_mark() -> None:
    import re
    from pathlib import Path

    root = Path(crew_api_app_chats.__file__).resolve().parents[1]
    # A call on any receiver, or the method taken by name to be called later.
    writes = re.compile(r"\.steer\(|getattr\([^)]*[\"']steer[\"']")
    found = {
        str(path.relative_to(root).as_posix())
        for path in root.rglob("*.py")
        if path.relative_to(root).parts[0] not in ("acp", "providers")
        and any(
            writes.search(line) and not line.lstrip().startswith("#")
            for line in path.read_text(encoding="utf-8").splitlines()
        )
    }
    assert found == set(_STEER_WRITERS)


async def _long_door_chat(tmp_path, monkeypatch) -> tuple[Any, Any]:
    """A real state and log holding a door chat of 300 finished turns, the owner's and the
    app's in turn, as a gateway restarted since finds it."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat import _save_slot_to_history, restore_recent_sessions

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    state.sessions._session_map.get = MagicMock(return_value="")
    name = crew_api_app_chats.KEY_PREFIX + "c" * 32
    slot = state.get_or_create_slot(name, app=f"local-grant:{GRANT}")
    for n in range(300):
        mark = {crew_api_app_chats.GRANT_META_KEY: GRANT} if n % 2 else {}
        slot.append("user", f"question {n}", meta=dict(mark))
        slot.append("tool", "Tool: run", meta={"tool_call_id": f"c{n}", "kind": "execute"})
        slot.append("assistant", f"answer {n} " + "z" * 200)
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # A restart reads the window back from the saved file.
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    return state, state._slots[name]


@pytest.mark.asyncio
async def test_an_apps_newest_page_costs_its_newest_turns_and_is_the_whole_reads_page(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    state, slot = await _long_door_chat(tmp_path, monkeypatch)
    log, hk, key, page = state.conversation_log, slot_history_key(slot), b"k" * 32, (20, True, None)
    full, whole_reads, itemized = log.derive_messages_chained_full_with_keys, [], []
    rows = items._finished(await items._transcript(state, slot), None)
    expected = items._answer(items._items(rows, key, hk, grant=GRANT), *page, teammate=False)
    real_items = items._items

    def counted(chain_key: str, **kw: Any) -> Any:
        whole_reads.append(chain_key)
        return full(chain_key, **kw)

    def sized(rows: list[dict[str, Any]], *args: Any, **kw: Any) -> Any:
        itemized.append(len(rows))
        return real_items(rows, *args, **kw)

    monkeypatch.setattr(log, "derive_messages_chained_full_with_keys", counted)
    monkeypatch.setattr(items, "_items", sized)

    async def answer(grant: str) -> Any:
        got = await items._read(state, slot, key, hk, page=page, grant=grant)
        return items._answer(got, *page, teammate=False)

    # The newest rows give the app its page, with no whole read.
    assert await answer(GRANT) == expected
    assert whole_reads == [] and max(itemized) <= items._WINDOW_ROWS[0]
    # When they cannot, the whole read still itemizes only the app's newest turns.
    whole_reads.clear(), itemized.clear()
    with monkeypatch.context() as m:
        m.setattr(items, "_window_items", AsyncMock(return_value=None))
        assert await answer(GRANT) == expected
    assert whole_reads and max(itemized) <= items._WINDOW_ROWS[0]
    # The owner's newest page is read from the newest rows too.
    whole_reads.clear()
    owners = items._answer(items._items(rows, key, hk), *page, teammate=False)
    assert await answer("") == owners
    assert whole_reads == []


# ── closing ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_closes_its_chat_only_while_nothing_of_the_owner_runs_or_waits(crew) -> None:
    slot, chat = await _made(crew)
    record = await _owner_turn(crew, slot)
    busy = await _call(crew, "POST", _at(CLOSE_PATH, chat), {}, status=409, headers=AS_APP)
    assert busy["error"]["code"] == "chat_busy"
    assert record.result is None and slot.key in crew.state._slots
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    _owner_queues(slot)
    busy = await _call(crew, "POST", _at(CLOSE_PATH, chat), {}, status=409, headers=AS_APP)
    assert busy["error"]["code"] == "chat_busy" and slot.key in crew.state._slots
    slot._queue.clear()
    closed = await _call(crew, "POST", _at(CLOSE_PATH, chat), {}, status=200, headers=AS_APP)
    assert closed["object"] == "chat.closed" and slot.key not in crew.state._slots


@pytest.mark.asyncio
async def test_a_created_chat_is_on_disk_before_any_message_with_its_grant_and_title(
    crew,
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    slot, _chat = await _made(crew, "Kept")
    meta = crew.state.conversation_log.get_metadata(slot_history_key(slot))
    assert meta.get("app") == f"local-grant:{GRANT}" and meta.get("title") == "Kept"
    assert slot._title_origin == "user"


@pytest.mark.asyncio
async def test_after_the_owner_closes_a_chat_that_held_no_message_the_send_is_chat_closed(
    crew,
) -> None:
    slot, chat = await _made(crew)
    await chat_handlers.close_as_person(crew.state, slot, slot.key)
    answer = await _call(
        crew, "POST", _at(MESSAGES_PATH, chat), {"text": "hi"}, status=409, headers=AS_APP
    )
    assert answer["error"]["code"] == "chat_closed"


@pytest.mark.asyncio
async def test_after_the_owner_closes_the_chat_the_apps_send_is_chat_closed(crew) -> None:
    slot, chat = await _made(crew)
    await _app_sends(crew, chat, "first")
    await crew.settle(slot)
    await chat_handlers.close_as_person(crew.state, slot, slot.key)
    answer = await _call(
        crew, "POST", _at(MESSAGES_PATH, chat), {"text": "hi"}, status=409, headers=AS_APP
    )
    assert answer["error"]["code"] == "chat_closed"


# ── unattended, the background cap ───────────────────────────────────────────


def _turn(slot: Any, *metas: dict[str, Any]) -> Any:
    return SimpleNamespace(
        slot=slot,
        _queued_entries=tuple({"meta": m} for m in metas[1:]),
        _current_message={"meta": metas[0]} if metas else None,
        _gate_failed_closed=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("starter", ["", GRANT])
async def test_the_unattended_list_runs_a_call_only_in_a_turn_its_record_says_the_app_started(
    monkeypatch, starter
) -> None:
    door = SimpleNamespace(
        _app=f"local-grant:{GRANT}", key=crew_api_app_chats.KEY_PREFIX + "x", agent="ada"
    )
    asked = AsyncMock(return_value=None)
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", asked)
    # The marks say the app's either way: only the record names the starter.
    turn = _turn(door, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.client = MagicMock()
    turn.client.approve_tool = lambda request_id, *, withdraw_if=None: None
    turn.state, turn.session_key = MagicMock(), "k"
    assert await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {}) == ""
    assert not asked.called
    stream.open_turn(turn.state, door, 1, session_key="k", starter=starter)
    await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
    assert asked.called is bool(starter)


@pytest.mark.asyncio
async def test_from_the_owners_steer_the_apps_turn_is_the_owners(crew, monkeypatch) -> None:
    from kiro_crew.permission_floor import ApprovalWithdrawn

    slot, chat = await _made(crew)
    crew.engine.go.clear()
    await _app_sends(crew, chat, "app asks")
    crew.takes_steers(slot)
    record = stream.running(crew.state, slot.key)
    assert record is not None and record.starter == GRANT
    await async_wait_until(lambda: any("app asks" in p for p in crew.engine.prompts))
    # The double's engine writes no part of its own: these stand in for what it writes.
    assert stream._add(crew.state, slot.key, stream._TEXT, "for the app")
    resp = await crew.http.get(_at(stream_route.PATH, chat), headers=AS_APP)
    assert resp.status == 200
    # An approval of the app's list waits on the transport when the owner steers in.
    monkeypatch.setattr(crew_api_unattended, "still_approvable", lambda *_a: True)
    cleared = AsyncMock(return_value=("Notely", 0, {}, {}))
    monkeypatch.setattr(crew_api_unattended, "audited_listed_call", cleared)
    monkeypatch.setattr(crew_api_unattended, "_withdrawn", AsyncMock())
    answer_now = asyncio.Event()

    async def approve_tool(_request_id: str, *, withdraw_if: Any = None) -> bool:
        await answer_now.wait()
        if withdraw_if():
            raise ApprovalWithdrawn("withdrawn")
        return True

    turn = _turn(slot, {crew_api_app_chats.GRANT_META_KEY: GRANT})
    turn.client = SimpleNamespace(approve_tool=approve_tool)
    turn.state, turn.session_key = crew.state, "dashboard:" + slot.key
    waiting = asyncio.ensure_future(
        crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
    )
    await async_wait_until(lambda: cleared.await_count == 1)
    steered = await crew.http.post(
        "/api/chat", json={"message": "owner steers", "slot": slot.key, "steer": True}
    )
    assert steered.status == 200, await steered.text()
    assert crew.engine.steers == ["owner steers"] and record.starter == ""
    # What the turn writes after the steer is the owner's.
    assert stream._add(crew.state, slot.key, stream._TEXT, "for the owner")
    answer_now.set()
    assert await asyncio.wait_for(waiting, default_timeout()) == ""
    # A later call of the turn is left to the owner too.
    later = await crew_api_unattended.approve_listed_call(turn, MagicMock(), False, {})
    assert later == "" and cleared.await_count == 1
    # The app's stream ends at the steer, with a terminal event.
    body = await asyncio.wait_for(resp.text(), default_timeout())
    events = [
        json.loads(line[len("data: ") :]) for line in body.splitlines() if line.startswith("data: ")
    ]
    deltas = [e.get("delta") for e in events if e["type"] == "response.output_text.delta"]
    assert "for the app" in deltas and "for the owner" not in deltas
    assert events[-1]["type"] == "response.incomplete"
    crew.engine.go.set()
    await crew.settle(slot)
    # Its items stop at the steer; the owner's chat holds all of it.
    shown = await _call(crew, "GET", _at(ITEMS_PATH, chat), status=200, headers=AS_APP)
    texts = [part["text"] for item in shown["data"] for part in item.get("content") or []]
    assert "app asks" in texts and "owner steers" not in texts
    assert "owner steers" in [row.get("content") for row in slot.messages]


@pytest.mark.asyncio
async def test_an_app_turn_stays_under_the_background_cap_after_the_owner_typed(crew) -> None:
    slot, _chat = await _made(crew)
    slot._human_seen = True
    assert not slot.unattended
    sema = crew.state._background_turn_sema()
    held = [await sema.acquire() for _ in range(sema._value)]  # noqa: SLF001
    started = asyncio.Event()

    async def turn() -> None:
        started.set()

    waiting = asyncio.ensure_future(crew.state.run_background_turn(slot, turn(), app_turn=True))
    # The turn waits on the cap: its acquire is queued on the semaphore.
    await async_wait_until(lambda: bool(sema._waiters))  # noqa: SLF001
    assert not started.is_set()
    for _ in held:
        sema.release()
    await waiting
    assert started.is_set()


# ── revoke, pause, fork ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_revoke_stops_the_running_turn_and_settles_what_waits(crew, grants) -> None:
    slot, chat = await _made(crew)
    record = await _owner_turn(crew, slot)
    app = await _app_sends(crew, chat, when_busy="queue")
    _owner_queues(slot)
    grants.status[GRANT] = la.REVOKED
    from kiro_crew.dashboard.crew_api_response_cancel import _running

    store = SimpleNamespace(live={})
    assert any(e["slot"] is slot for e in _running(crew.state, store))
    crew_api_app_chats.settle_revoked(crew.state, GRANT)
    assert [e["content"] for e in slot._queue] == ["owner waits"]
    assert slot._queue[0][RESTORED_QUEUE_KEY] is True
    assert app["id"] not in json.dumps(slot._queue)
    assert record is not None and slot._app == f"local-grant:{GRANT}"


@pytest.mark.asyncio
async def test_with_the_app_turned_off_the_owners_typing_runs_no_turn_and_says_why(
    crew, grants
) -> None:
    slot, _chat = await _made(crew)
    grants.status[GRANT], grants.kind = la.PAUSED, la.KIND_INSTALLED
    grants.paused_by = la.PAUSED_BY_APP_OFF
    await _owner_types(crew, slot, "owner types")
    await crew.settle(slot)
    assert not any("owner types" in prompt for prompt in crew.engine.prompts)
    assert OFF_SAID in [row.get("content") for row in slot.messages]


@pytest.mark.asyncio
async def test_an_uninstall_settles_what_waits_before_the_turn_it_stops_ends(
    crew, grants, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_response_cancel as cancel

    slot, chat = await _made(crew)
    await _owner_turn(crew, slot)
    await _app_sends(crew, chat, "app waits", when_busy="queue")
    _owner_queues(slot)
    # The uninstall withdrew the grant; the stop itself is left to the turn's own end.
    grants.status[GRANT] = la.REVOKED
    monkeypatch.setattr(cancel, "_stop_turns_of_grant", AsyncMock(return_value=0))
    request = SimpleNamespace(app={"state": crew.state})
    await cancel.end_grant_turns(request, GRANT)
    crew.engine.go.set()
    await async_wait_until(lambda: not slot.running)
    # Nothing drained: the app's message is taken back and the owner's is kept, held.
    assert not any("waits" in prompt for prompt in crew.engine.prompts)
    assert [e["content"] for e in slot._queue] == ["owner waits"]
    assert slot._queue[0][RESTORED_QUEUE_KEY] is True


def test_every_grant_that_ends_settles_its_chats_where_its_turns_stop() -> None:
    from pathlib import Path

    root = Path(crew_api_app_chats.__file__).resolve().parents[1]
    for module in ("apps/routes_uninstall.py", "dashboard/crew_api_grant_requests.py"):
        text = (root / module).read_text(encoding="utf-8")
        assert "end_grant_turns" in text and "stop_turns_of_grant(" not in text, module


def _door(rows: list[str]) -> Any:
    """A chat of this door as the turn's admission reads it, its refusal rows in *rows*."""
    return SimpleNamespace(
        _app=f"local-grant:{GRANT}",
        key=crew_api_app_chats.KEY_PREFIX + "x",
        agent="ada",
        append=lambda role, text, *a, **k: rows.append(text),
    )


async def _admit(slot: Any) -> bool:
    """The owner types in *slot*: whether the turn's admission refused it."""
    from kiro_crew.dashboard.crew_api_app_turn import runs_listed_bot

    bindings = SimpleNamespace(selection_kind="member", resolved_alias="ada")
    granted = await runs_listed_bot(slot, bindings, _settings())
    return app_agent_binding._refuse_app_bot_turn(slot, bindings, granted=granted)


@pytest.mark.asyncio
async def test_after_a_revoke_the_owners_typing_is_refused_with_why_and_what_next(grants) -> None:
    rows: list[str] = []
    slot = _door(rows)
    grants.status[GRANT] = la.PAUSED
    assert await _admit(slot)
    grants.status[GRANT] = la.REVOKED
    assert await _admit(slot)
    assert rows[0] == PAUSED_SAID
    assert rows[1] == (
        "This app's access was removed, so this chat can't run new turns. "
        "Copy it to a new chat of your own to keep going."
    )


@pytest.mark.asyncio
async def test_the_revoked_text_holds_on_every_read_after_a_restart_and_not_once_paused(
    grants,
) -> None:
    from kiro_crew.dashboard.crew_api_app_turn import runs_listed_bot

    rows: list[str] = []
    slot = _door(rows)
    grants.status[GRANT] = la.REVOKED
    bindings = SimpleNamespace(selection_kind="member", resolved_alias="ada")
    granted = await runs_listed_bot(slot, bindings, _settings())
    # The refusal of one turn read twice: the record said revoked both times.
    for _ in range(2):
        assert app_agent_binding._refuse_app_bot_turn(slot, bindings, granted=granted)
    # A restart: a new slot of the same chat, the same record, nothing else kept.
    restarted = _door(rows)
    assert await _admit(restarted)
    assert rows == [crew_api_app_chats.REVOKED_TURN_REFUSAL] * 3
    grants.status[GRANT] = la.PAUSED
    assert await _admit(restarted)
    assert rows[-1] == PAUSED_SAID


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "paused_by", "said"),
    [
        (la.KIND_LOCAL, la.PAUSED_BY_USER, PAUSED_SAID),
        # The owner paused an installed App's grant: enabling the App, already on, would
        # not end that pause, so the owner is given the resume command.
        (la.KIND_INSTALLED, la.PAUSED_BY_USER, PAUSED_SAID),
        (la.KIND_INSTALLED, la.PAUSED_BY_APP_OFF, OFF_SAID),
        # Not active with no pause of the owner's: the App is off without a pause record
        # (its preview is off, say), and a resume would find the grant already active.
        (la.KIND_INSTALLED, None, OFF_SAID),
    ],
)
async def test_while_paused_the_owner_is_told_why_and_how_to_resume_on_every_read(
    grants, kind, paused_by, said
) -> None:
    from kiro_crew.dashboard.crew_api_app_turn import runs_listed_bot

    rows: list[str] = []
    grants.status[GRANT], grants.kind, grants.paused_by = la.PAUSED, kind, paused_by
    slot = _door(rows)
    bindings = SimpleNamespace(selection_kind="member", resolved_alias="ada")
    granted = await runs_listed_bot(slot, bindings, _settings())
    for _ in range(2):
        assert app_agent_binding._refuse_app_bot_turn(slot, bindings, granted=granted)
    assert await _admit(_door(rows))
    assert rows == [said] * 3
    # Resumed: the next turn runs, and no stale text is kept for a later refusal.
    grants.status[GRANT] = la.ACTIVE
    assert not await _admit(slot)
    assert crew_api_app_chats.refusal(slot) == ""


@pytest.mark.parametrize(
    ("grant_id", "named"),
    [
        (GRANT, GRANT),
        ("grt_Ab-_09xyzXYZ12_-", "grt_Ab-_09xyzXYZ12_-"),
        ("grt_not a real id!", "GRANT_ID"),
        ("--yes", "GRANT_ID"),
        ("grt_aaaaaaaaaaaaaaaaa", "GRANT_ID"),
        ("", "GRANT_ID"),
    ],
)
def test_the_paused_text_names_the_grant_only_when_its_id_is_one_the_gateway_makes(
    grant_id, named
) -> None:
    said = crew_api_app_chats.stop_text("paused", grant_id)
    assert said == PAUSED_SAID.replace(GRANT, named)
    assert crew_api_app_chats.stop_text("ended", grant_id) == (
        crew_api_app_chats.REVOKED_TURN_REFUSAL
    )


@pytest.mark.asyncio
async def test_the_owners_copy_of_an_app_chat_carries_none_of_the_apps_standing(
    tmp_path, monkeypatch
) -> None:
    from chat_test_helpers import _make_state
    from dashboard_owner_helpers import as_owner

    from kiro_crew import approval_mode_policy
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_fork

    cfg = KiroCrewConfig()
    cfg.dashboard.default_approval_mode = "normal"
    loader = SimpleNamespace(load=lambda: cfg)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_fork, "KiroCrewConfig", loader)
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", loader)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda mode: True)
    state = _make_state(tmp_path)
    name = crew_api_app_chats.KEY_PREFIX + "f" * 32
    parent = state.get_or_create_slot(name, app=f"local-grant:{GRANT}")
    parent.append("user", "hi", "msg msg-u", meta={crew_api_app_chats.GRANT_META_KEY: GRANT})
    parent.append("assistant", "hello", "msg msg-a")
    parent._resumed_count = parent._disk_window_len = len(parent.messages)
    parent._dirty = False
    parent._trust = True
    parent._session_approvals = {"fs_write"}
    # Filed in the app's folder, as the create files it.
    state._folders.append(
        {"id": "f-app", "name": APP_NAME, "parent_id": "", "owner_app": f"local-grant:{GRANT}"}
    )
    parent.folder_id = "f-app"
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/fork", chat_fork.api_chat_slot_fork)
    async with TestClient(TestServer(as_owner(app))) as client:
        resp = await client.post(f"/api/chat/slots/{name}/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    child = state._slots[body["key"]]
    assert child._app == "" and not child.key.startswith(crew_api_app_chats.KEY_PREFIX)
    assert not child._trust and not child._trust_reads
    assert not child._session_approvals
    # The copy lands where the owner's new chat lands: unfiled, with no default folder set.
    assert child.folder_id == "" and parent.folder_id == "f-app"


@pytest.mark.asyncio
async def test_a_paused_grants_chat_runs_no_turn_and_runs_again_once_resumed(crew, grants) -> None:
    slot, chat = await _made(crew)
    grants.status[GRANT] = la.PAUSED
    await _owner_types(crew, slot, "owner typed")
    await async_wait_until(lambda: not slot.running)
    assert not any("owner typed" in p for p in crew.engine.prompts)
    grants.status[GRANT] = la.ACTIVE
    await _app_sends(crew, chat, "again")
    await async_wait_until(lambda: any("again" in p for p in crew.engine.prompts))


# ── the grant's memory setting ───────────────────────────────────────────────


class _ChatsWriteRecord(la.LocalAuthorization):
    """The real grant record, reading the stand-in token: ``chats:write`` stays dark, so no
    real token carries it, and only the token is a stand-in here."""

    def verify(self, token: str, **_: Any) -> Any:
        read = _read_token(token)
        if read is None or not self.works_now(read[0]):
            return None
        return SimpleNamespace(
            grant_id=read[0],
            scopes=read[1],
            entitlements=frozenset(),
            paused=not self.active_now(read[0]),
            kind=la.KIND_LOCAL,
        )


def _real_grant(tmp_path: Any, monkeypatch: Any, memory: str) -> str:
    """A real grant record holding ``bots:chat`` for ``ada`` under *memory*; its id."""
    from test_local_authorization import ASK, ISSUER, REDIRECT, SUBJECT, VERIFIER, Clock

    monkeypatch.setattr(la, "sel", lambda: MagicMock())
    # A Bot is in a real grant's range only by the member id it had when given.
    monkeypatch.setattr(la, "bot_identities", lambda _cfg: {"ada": "m-ada"})
    clock = Clock()
    store = _ChatsWriteRecord(tmp_path / "local-grants" / "state.json", b"k" * 32, clock)
    query = {**ASK, "scope": la.BOTS_CHAT}
    _, view = store.authorize(query, bots=["ada"])
    request_id = str(view["request_id"])
    store.decide(
        request_id,
        True,
        [la.BOTS_CHAT],
        bots=["ada"],
        identities={"ada": "m-ada"},
        memory=memory,
        caller=SUBJECT,
    )
    clock.now += la.POLL_INTERVAL_SECS
    _, location = store.authorize({**query, "request_id": request_id}, bots=["ada"])
    code = location.split("code=")[1].split("&")[0]
    grant_id = store.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)["grant_id"]
    assert store.memory_setting(grant_id) == memory
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return str(grant_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("memory", "mode"),
    [("none", "temporary"), ("read", "incognito"), ("read_write", "persistent")],
)
async def test_an_app_chat_stays_readable_and_open_and_its_memory_is_the_tiers(
    crew, monkeypatch, tmp_path_factory, memory, mode
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.execution_context import read_session_execution

    grant = _real_grant(tmp_path_factory.mktemp("grants"), monkeypatch, memory)
    slot, chat = await _made(crew, headers=_token(grant))
    sent = {"text": "hello there"}
    await _call(crew, "POST", _at(MESSAGES_PATH, chat), sent, status=202, headers=_token(grant))
    await crew.settle(slot)
    shown = await _call(crew, "GET", _at(ITEMS_PATH, chat), status=200, headers=_token(grant))
    texts = [part["text"] for item in shown["data"] for part in item.get("content") or []]
    assert "hello there" in texts
    # Unchanged from any chat of this memory mode: what the Bot's memory may learn from it,
    # and whether a search from another chat finds it.
    key = slot_history_key(slot)
    assert slot.memory_mode == mode
    execution = await asyncio.to_thread(read_session_execution, key)
    assert (execution is not None and execution.memory_mode == "persistent") == (
        memory == "read_write"
    )
    found = await asyncio.to_thread(
        crew.state.conversation_log.search_sessions,
        "hello there",
        by_meaning=False,
        visible_only=True,
    )
    assert any(row["key"].endswith(slot.key) for row in found) == (memory == "read_write")
    # A restart brings the chat back to the sidebar with what it held.
    await asyncio.to_thread(crew.state.flush_slot_now, slot)
    await asyncio.to_thread(crew.state._persist_open_slots)
    left = tmp_path_factory.mktemp("left") / "data"
    crew.leave(left)
    crew.restart(left, monkeypatch)
    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard.chat import restore_open_slots

    # The restore reads the list where the gateway's data home keeps it.
    listed = await asyncio.to_thread((left / "open_slots.json").read_text)
    await asyncio.to_thread((config_dir() / "open_slots.json").write_text, listed)
    await asyncio.to_thread(restore_open_slots, crew.state)
    kept = crew.state._slots.get(slot.key)
    assert kept is not None and kept.memory_mode == mode
    assert "hello there" in [m.get("content") for m in kept.messages]


# ── what a turn reads and where it works ─────────────────────────────────────

#: The guide files a Bot's folder holds, each with a recognisable line.
_GUIDES = {
    "AGENTS.md": "guide from AGENTS",
    "SOUL.md": "guide from SOUL",
    ".kiro/steering/house.md": "guide from steering",
}


def _Turns() -> Any:
    """The real context builder, recording what each turn names. Its stores are the
    ones :func:`_bots_folder` plants; the chat log it reads holds nothing."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.context import ContextBuilder
    from kiro_crew.skills import SkillsLoader

    class _Recording(ContextBuilder):
        def build_message(self, message: str, *a: Any, **kw: Any) -> Any:
            self.named[message] = {"workspace": kw.get("workspace"), "project": kw.get("project")}
            return super().build_message(message, *a, **kw)

    built = _Recording(
        skills=SkillsLoader(skills_path=config_dir() / "skills", install_builtins=False)
    )
    built.named: dict[str, dict[str, Any]] = {}
    built.conversation_log = SimpleNamespace(
        recent=lambda *_a, **_k: [],
        read_messages=lambda *_a, **_k: [],
        read_newest_first=lambda _key, consume, **_kw: consume(iter([])),
        recent_with_provenance=lambda *_a, **_k: [],
    )
    return built


def _bots_folder(tmp_path: Any, monkeypatch: Any) -> dict[str, Any]:
    """Workspaces ``default`` and ``w2`` and the Bot's own store ``ada``, each holding one
    memory and one lesson that name it; ``w2``, the Bot's folder, holds its guide files."""
    from kiro_crew import context as ctx
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.memory_sections import MemoryStoreConfig
    from kiro_crew.config.sections import KiroCrewAgentConfig
    from kiro_crew.config.sections_session import WorkspaceConfig
    from kiro_crew.learn import Lesson, LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.memory_stores import ensure_memory_store_dir

    dirs = {name: tmp_path / f"ws-{name}" for name in ("default", "w2")}
    config = _settings()
    config.workspaces = {**config.workspaces, "w2": WorkspaceConfig(dir=str(dirs["w2"]))}
    config.agents = {"ada": KiroCrewAgentConfig(workspace="w2", memory_store="ada")}
    config.memory_stores = {**config.memory_stores, "ada": MemoryStoreConfig(memory_version=1)}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(ctx, "workspace_dir_for", lambda name: dirs[name or "default"])
    monkeypatch.setattr(ctx, "_memory_stores", {})
    monkeypatch.setattr(ctx, "_lesson_stores", {})
    homes = {**dirs, "ada": ensure_memory_store_dir("ada")}
    for name, path in homes.items():
        memory = MemoryStore(workspace=path)
        memory.init()
        memory._preferences_file.write_text(f"memory of {name}\n", encoding="utf-8")
        LessonStore(base_dir=path).save(
            Lesson(ts="2026-03-01T00:00:00Z", rule=f"lesson of {name}", category="tool")
        )
    for name, line in _GUIDES.items():
        (dirs["w2"] / name).parent.mkdir(parents=True, exist_ok=True)
        (dirs["w2"] / name).write_text(line + "\n", encoding="utf-8")
    return dirs


def _held(made: _Crew, text: str) -> set[str]:
    """Which memories, lessons and guides the turn that ran *text* held, and whether it
    named the Bot's folder (``ws-w2``)."""
    prompt = next(p for p in made.engine.prompts if text in p)
    marks = [f"{k} of {n}" for k in ("memory", "lesson") for n in ("default", "w2", "ada")]
    return {mark for mark in (*marks, *_GUIDES.values(), "ws-w2") if mark in prompt}


def _works_in(made: _Crew, session_key: str) -> Any:
    """The folder the engine session *session_key* was started in: the ``cwd`` the turn
    asked for, else the empty per-session folder the provider derives from the key."""
    from pathlib import Path

    from kiro_crew.config.loader_locations import _session_work_dir

    asked = [
        call.kwargs.get("cwd")
        for call in made.state.sessions.get_or_create.await_args_list
        if call.args and call.args[0] == session_key
    ]
    assert asked, session_key
    return Path(asked[-1]) if asked[-1] else _session_work_dir(session_key)


def _not_the_bots(folder: Any, dirs: dict[str, Any]) -> bool:
    from pathlib import Path

    return all(Path(folder) != d and d not in Path(folder).parents for d in dirs.values()) and (
        not Path(folder).exists() or not any(Path(folder).iterdir())
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("memory", ["none", "read", "read_write"])
async def test_an_app_chats_turns_read_only_the_bots_own_memory_and_work_in_an_empty_folder(
    crew, monkeypatch, tmp_path_factory, memory
) -> None:
    from dashboard_owner_helpers import as_owner

    from kiro_crew.config.paths import config_dir
    from kiro_crew.dashboard import chat_fork, chat_runner
    from kiro_crew.dashboard.chat import restore_open_slots

    dirs = _bots_folder(tmp_path_factory.mktemp("workspaces"), monkeypatch)
    grant = _real_grant(tmp_path_factory.mktemp("grants"), monkeypatch, memory)
    # The settings' Bot has no member id, so the session's record holds none: each turn is
    # judged by the grant's range alone, as the first one is. The admission reads the name
    # from ``chat_runner``, where its functions are patched.
    judged = chat_runner.runs_listed_bot

    async def runs_listed_bot(slot: Any, bindings: Any, config: Any) -> bool:
        return await judged(slot, dataclasses.replace(bindings, execution_context=None), config)

    monkeypatch.setattr(chat_runner, "runs_listed_bot", runs_listed_bot)
    # The Bot's own memory and lessons, by the grant's tier, and nothing else.
    held = set() if memory == "none" else {"memory of ada", "lesson of ada"}
    turns = crew.state.context_builder = _Turns()
    slot, chat = await _made(crew, headers=_token(grant))
    key = "dashboard:" + slot.key
    sent = {"text": "app asks"}
    await _call(crew, "POST", _at(MESSAGES_PATH, chat), sent, status=202, headers=_token(grant))
    await crew.settle(slot)
    assert _held(crew, "app asks") == held
    # The workspace a door chat names is the one every chat with none names.
    assert turns.named["app asks"] == {"workspace": "default", "project": None}
    assert _not_the_bots(_works_in(crew, key), dirs)
    # The owner steers into a turn the app started, then types a turn of their own there.
    crew.engine.go.clear()
    sent = {"text": "app again"}
    await _call(crew, "POST", _at(MESSAGES_PATH, chat), sent, status=202, headers=_token(grant))
    await async_wait_until(lambda: any("app again" in p for p in crew.engine.prompts))
    crew.takes_steers(slot)
    steered = await crew.http.post(
        "/api/chat", json={"message": "owner steers", "slot": slot.key, "steer": True}
    )
    assert steered.status == 200, await steered.text()
    assert crew.engine.steers == ["owner steers"]
    await crew.settle(slot)
    await _owner_types(crew, slot, "owner after")
    await crew.settle(slot)
    assert _held(crew, "owner after") == held
    assert turns.named["owner after"] == {"workspace": "default", "project": None}
    assert _not_the_bots(_works_in(crew, key), dirs)
    # The owner's copy is the owner's own chat: the app cannot read it. What its first
    # turn carries is the fork's own behaviour, recorded here and not held to a rule.
    app = web.Application()
    app["state"] = crew.state
    app.router.add_post("/api/chat/slots/{slot}/fork", chat_fork.api_chat_slot_fork)
    async with TestClient(TestServer(as_owner(app))) as client:
        resp = await client.post(f"/api/chat/slots/{slot.key}/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    child = crew.state._slots[body["key"]]
    copy = crew.id_of(child)
    await _call(crew, "GET", _at(ITEMS_PATH, copy), status=404, headers=_token(grant))
    await _owner_types(crew, child, "in the copy")
    await crew.settle(child)
    print(
        "the copy's first turn:",
        _held(crew, "in the copy"),
        turns.named["in the copy"],
        _works_in(crew, "dashboard:" + child.key),
    )
    # After a restart the app's turn still reads and works as before.
    await asyncio.to_thread(crew.state.flush_slot_now, slot)
    await asyncio.to_thread(crew.state._persist_open_slots)
    left = tmp_path_factory.mktemp("left") / "data"
    crew.leave(left)
    crew.restart(left, monkeypatch)
    turns = crew.state.context_builder = _Turns()
    listed = await asyncio.to_thread((left / "open_slots.json").read_text)
    await asyncio.to_thread((config_dir() / "open_slots.json").write_text, listed)
    await asyncio.to_thread(restore_open_slots, crew.state)
    kept = crew.state._slots[slot.key]
    # The restarted gateway's routes serve the new state.
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        sent = {"text": "after restart"}
        await _call(crew, "POST", _at(MESSAGES_PATH, chat), sent, status=202, headers=_token(grant))
        await crew.settle(kept)
    assert _held(crew, "after restart") == held
    assert turns.named["after restart"] == {"workspace": "default", "project": None}
    assert _not_the_bots(_works_in(crew, key), dirs)


def test_only_a_grants_chat_comes_back_in_every_memory_mode(monkeypatch) -> None:
    """An owner's own incognito chat named like an app's is still left out of a restart."""
    from kiro_crew.dashboard import dashboard_persistence

    prefix = crew_api_app_chats.KEY_PREFIX
    app = SimpleNamespace(key=prefix + "a", memory_mode="incognito", _app="local-grant:grt_x")
    own = SimpleNamespace(key=prefix + "notes", memory_mode="incognito", _app="")
    slots = {app.key: app, own.key: own}
    monkeypatch.setattr(dashboard_persistence, "unlisted_ready_workers", lambda _o: frozenset())
    tabs = dashboard_persistence.persistent_tabs(SimpleNamespace(_slots=slots))
    assert [name for name, _ in tabs] == [app.key]


# ── who can get the scope ────────────────────────────────────────────────────


def test_only_an_installed_app_the_owner_ticked_gets_chats_write(tmp_path, monkeypatch) -> None:
    from test_local_authorization import ASK

    from kiro_crew.apps import crew_api_grant as grant

    monkeypatch.setattr(la, "sel", lambda: MagicMock())
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32)
    kind, location = store.authorize({**ASK, "scope": f"responses:write {WRITE}"})
    assert kind == "redirect" and "error=invalid_scope" in location
    assert WRITE not in la.SCOPES and WRITE in grant.INSTALLED_SCOPES
    declared = {grant.GRANT_FAMILY: ["responses:write", WRITE]}
    for shown in (None, {}, {grant.GRANT_FAMILY: ["responses:write"]}):
        kept = grant.without_unshown_bot_entries(declared, shown)
        assert kept[grant.GRANT_FAMILY] == ["responses:write"]
    ticked = {grant.GRANT_FAMILY: ["responses:write", WRITE]}
    assert grant.without_unshown_bot_entries(declared, ticked) == declared
