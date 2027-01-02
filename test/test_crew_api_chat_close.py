"""``POST /v1/crew/chats/{chat_id}/close`` and ``/reopen``.

Driven against a real dashboard state with its transcripts in a temporary home, through
the real close and reopen of the dashboard, so what a close leaves on disk is what the
reopen reads. One test per cell of the state table in the RFC's
amendment: who asks, what state the chat is in, and the answer.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app, _make_state, store_unlistable
from jsonschema import Draft202012Validator
from redaction_structured_cases import github_classic
from yaml_helpers import load_yaml_file

from kiro_crew import (
    crew_mode,
    history_projection_reads,
    history_search_listing,
    history_state_places,
    members,
)
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import (
    chat_handlers,
    crew_api_auth,
)
from kiro_crew.dashboard import crew_api_chat_close as close_mod
from kiro_crew.dashboard import (
    crew_api_chat_edit,
)
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import (
    crew_api_chat_stream,
    crew_api_chat_stream_route,
    crew_api_chats,
    crew_api_closed_chats,
    route_access,
)
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import (
    session_managers,
    workflow_inject,
)
from kiro_crew.dashboard.chat_persistence import restore_open_slots
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT
from kiro_crew.shared_crew.contracts import (
    SESSION_ATTRIBUTION_META_KEY,
    AttributionAvailability,
    Provenance,
    SessionAttribution,
)
from kiro_crew.shared_crew.identity import tailnet_principal
from kiro_crew.testing.wait import finished

OWNER = "local-app"
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]
_PUBLIC = load_yaml_file(_SPEC / "crew-public.yaml")
_NOBODY = "chat_" + "0" * 32


@pytest.fixture(autouse=True)
def _world(_floor_monkeypatch):
    patch = _floor_monkeypatch
    patch.setattr("kiro_crew.dashboard.crew_api_instance._instance_id", lambda: "instance-1")
    patch.setattr("kiro_crew.dashboard.crew_api_models.usable_models", lambda: [{"id": "kirocrew"}])
    patch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    patch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: b"s" * 32)
    patch.setattr(sc, "manager_chain_enabled", lambda: False)
    session_managers.reset_cache()
    yield
    session_managers.reset_cache()


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.sessions.remove = AsyncMock()
    return made


def _chat(state, key: str, text: str = "hello there", **fields: Any) -> Any:
    slot = state.get_or_create_slot(key)
    for name, value in fields.items():
        setattr(slot, name, value)
    if text:
        slot.append("user", text, "msg msg-u")
        slot.append("assistant", "an answer", "msg msg-a")
    return slot


def _id(history_key: str) -> str:
    return rows_mod.chat_id(rows_mod.id_key(b"s" * 32), history_key)


def _app(state, user: str = OWNER) -> web.Application:
    @web.middleware
    async def caller(request: web.Request, handler):
        request["app"] = ""
        request["user"] = user
        request["is_dashboard_user"] = True
        request["internal_auth"] = False
        return await handler(request)

    app = web.Application(middlewares=[caller])
    app["state"] = state
    app.router.add_get(names.PATH, crew_api_chats.api_chats)
    app.router.add_post(names.CLOSE_PATH, close_mod.api_chat_close)
    app.router.add_post(names.REOPEN_PATH, close_mod.api_chat_reopen)
    app.router.add_patch(names.CHAT_PATH, crew_api_chat_edit.api_chat_edit)
    app.router.add_get(
        names.PATH + "/{chat_id}/stream",
        crew_api_chat_stream_route.api_chat_stream,
    )
    return app


async def _closed_ids(state) -> tuple[int, Any]:
    """The closed chats an id can name, in the shape of a list answer, and whether every
    saved chat could be read."""
    ctx = await asyncio.to_thread(crew_api_chats._Context, None, OWNER)
    found, unread = await crew_api_closed_chats.closed_chats(state, ctx)
    return 200, {"data": [{"id": chat.id} for chat in found], "complete": unread == frozenset()}


async def _do(state, *calls: tuple[str, str], user: str = OWNER) -> list[tuple[int, Any]]:
    """Each ``(method, path)`` in turn, as one caller."""
    out = []
    async with TestClient(TestServer(_app(state, user))) as client:
        for method, path in calls:
            if (method, path) == CLOSED:
                out.append(await _closed_ids(state))
                continue
            resp = await client.request(method, path)
            out.append((resp.status, await resp.json()))
    return out


def _close(chat: str) -> tuple[str, str]:
    return ("POST", f"{names.PATH}/{chat}/close")


def _reopen(chat: str) -> tuple[str, str]:
    return ("POST", f"{names.PATH}/{chat}/reopen")


#: Not a request: :func:`_do` answers it with :func:`_closed_ids`.
CLOSED = ("FIND", "closed")
OPEN = ("GET", names.PATH)


def _ids(answer: tuple[int, Any]) -> list[str]:
    assert answer[0] == 200, answer
    return [row["id"] for row in answer[1]["data"]]


def _refusal(answer: tuple[int, Any]) -> tuple[int, str]:
    return answer[0], answer[1]["error"]["code"]


def _valid(schema: str, body: Any) -> None:
    Draft202012Validator(
        {"$ref": f"#/components/schemas/{schema}", "components": _COMPONENTS}
    ).validate(body)


# ── close and reopen ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chat_closes_and_reopens_under_one_id(state) -> None:
    slot = _chat(state, "chat-1-100", title="Plan the trip")
    chat = _id("dashboard:chat-1-100")

    opened, closed, now_open, now_closed, back, open_again, closed_again = await _do(
        state, OPEN, _close(chat), OPEN, CLOSED, _reopen(chat), OPEN, CLOSED
    )

    assert _ids(opened) == [chat]
    assert closed == (
        200,
        {
            "object": "chat.closed",
            "id": chat,
            "already_closed": False,
            "closed_workers": [],
            "failed_workers": [],
        },
    )
    _valid("ChatClosed", closed[1])
    assert _ids(now_open) == [] and _ids(now_closed) == [chat]
    assert back == (200, {"object": "chat.reopened", "id": chat, "already_open": False})
    _valid("ChatReopened", back[1])
    assert _ids(open_again) == [chat] and _ids(closed_again) == []
    again = state._slots["chat-1-100"]
    assert again is not slot
    assert [m["content"] for m in again.messages] == ["hello there", "an answer"]


@pytest.mark.asyncio
async def test_a_closed_chat_cannot_be_changed_and_a_reopened_one_can(state) -> None:
    _chat(state, "chat-1-101", title="Plan the trip")
    chat = _id("dashboard:chat-1-101")
    path = f"{names.PATH}/{chat}"
    log = state.conversation_log

    async with TestClient(TestServer(_app(state))) as client:
        assert (await client.post(f"{path}/close")).status == 200
        closed = await client.patch(path, json={"title": "Renamed"})
        closed_body = await closed.json()
        saved = log.get_metadata("dashboard:chat-1-101")
        assert (await client.post(f"{path}/reopen")).status == 200
        reopened = await client.patch(path, json={"title": "Renamed"})
        reopened_body = await reopened.json()

    assert (closed.status, closed_body["error"]["code"]) == (404, "not_found")
    assert saved.get("closed") is True and saved.get("title") != "Renamed"
    assert reopened.status == 200, reopened_body
    assert reopened_body["id"] == chat and reopened_body["title"] == "Renamed"


@pytest.mark.asyncio
async def test_closing_twice_and_reopening_twice_say_so(state) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")

    first, second, back, back_again = await _do(
        state, _close(chat), _close(chat), _reopen(chat), _reopen(chat)
    )

    assert (first[0], first[1]["already_closed"]) == (200, False)
    assert (second[0], second[1]["already_closed"]) == (200, True)
    assert (back[0], back[1]["already_open"]) == (200, False)
    assert (back_again[0], back_again[1]["already_open"]) == (200, True)


@pytest.mark.asyncio
async def test_two_closes_and_two_reopens_at_once_leave_one_chat(state) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    async with TestClient(TestServer(_app(state))) as client:
        for path, flag in ((_close(chat)[1], "already_closed"), (_reopen(chat)[1], "already_open")):
            answers = await finished(
                asyncio.gather(client.post(path), client.post(path)), "both calls"
            )
            seen = [(a.status, await a.json()) for a in answers]
            assert any(status == 200 and body[flag] is False for status, body in seen), seen
            assert all(
                status == 200 or (status, body["error"]["code"]) == (409, "chat_busy")
                for status, body in seen
            ), seen
    assert list(state._slots) == ["chat-1-100"]
    assert len(state._slots["chat-1-100"].messages) == 2


@pytest.mark.asyncio
async def test_a_closed_chat_is_listed_and_reopens_after_a_restart(state, tmp_path) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))

    later = _make_state(tmp_path)
    later.sessions.remove = AsyncMock()
    listed, back = await _do(later, CLOSED, _reopen(chat))

    assert _ids(listed) == [chat]
    assert (back[0], back[1]["already_open"]) == (200, False)
    assert slot_history_key(later._slots["chat-1-100"]) == "dashboard:chat-1-100"


@pytest.mark.asyncio
async def test_a_chat_whose_history_is_gone_is_an_unknown_id(state) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    state.conversation_log.delete_session("dashboard:chat-1-100")

    listed, back, closed = await _do(state, CLOSED, _reopen(chat), _close(chat))

    assert _ids(listed) == []
    assert _refusal(back) == _refusal(closed) == (404, "not_found")
    assert state._slots == {}, "no empty chat is made"


@pytest.mark.asyncio
async def test_a_history_deleted_while_the_chat_reopens_is_a_404(state, monkeypatch) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    log = state.conversation_log
    read = log.read_messages_chained

    def _deleted_after(key):
        rows = read(key)
        log.delete_session("dashboard:chat-1-100")
        return rows

    monkeypatch.setattr(log, "read_messages_chained", _deleted_after)
    (back,) = await _do(state, _reopen(chat))

    assert _refusal(back) == (404, "not_found")
    assert state._slots == {}


# ── a running turn ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_closing_a_running_chat_ends_its_stream(state, monkeypatch) -> None:
    """Also when the turn ends by itself only after the close gave up waiting for it."""
    slot = _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    crew_api_chat_stream.open_turn(state, slot, 1)
    record = crew_api_chat_stream.running(state, slot.key)
    assert record is not None
    async with TestClient(TestServer(_app(state))) as client:
        stream = await client.get(f"{names.PATH}/{chat}/stream")
        assert stream.status == 200
        closed = await client.post(_close(chat)[1])
        assert closed.status == 200
        text = (await finished(stream.text(), "the stream's end")).strip()
        last = json.loads(text.splitlines()[-1].removeprefix("data: "))
        assert (last["type"], last["response"]["status"]) == ("response.incomplete", "cancelled")
        assert (await _ask(client, _reopen(chat)))[0] == 200
        stale = await client.get(f"{names.PATH}/{chat}/stream?response_id={last['response']['id']}")
        assert stale.status == 410


@pytest.mark.asyncio
@pytest.mark.parametrize("send_first", [True, False], ids=["send-then-close", "close-then-send"])
async def test_a_message_sent_while_the_chat_closes_is_never_lost(
    state, monkeypatch, send_first
) -> None:
    """The message is in the history either way. Sent first, its turn is cancelled and the
    chat closes; sent during the close, it opens the chat again, as in the dashboard."""
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    started, release = asyncio.Event(), asyncio.Event()

    async def _turn(state_, slot_, *_a, **_kw):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", _turn)
    real_save = chat_handlers.save_slot_off_loop
    saving = asyncio.Event()

    async def _slow_save(*args, **kw):
        saving.set()
        await release.wait()
        return await real_save(*args, **kw)

    app = _make_app(state)
    app.router.add_post(names.CLOSE_PATH, close_mod.api_chat_close)
    app.router.add_get(names.PATH, crew_api_chats.api_chats)
    send = {"message": "one more thing", "slot": "chat-1-100"}
    async with TestClient(TestServer(app)) as client:
        if send_first:
            sent = await client.post("/api/chat", json=send)
            await finished(started.wait(), "the turn's start")
            closed = await client.post(_close(chat)[1])
        else:
            monkeypatch.setattr(chat_handlers, "save_slot_off_loop", _slow_save)
            closing = asyncio.ensure_future(client.post(_close(chat)[1]))
            await finished(saving.wait(), "the close's save")
            sent = await client.post("/api/chat", json=send)
            release.set()
            closed = await finished(closing, "the close")
        assert (sent.status, closed.status) == (200, 200)
        listing = await client.get(OPEN[1])
        now_open = _ids((listing.status, await listing.json()))
        now_closed = _ids(await _closed_ids(state))
        live = state._slots.get("chat-1-100")
        if live is not None and live.task is not None:
            live.task.cancel()
    saved = [m["content"] for m in state.conversation_log.read_messages("dashboard:chat-1-100")]
    assert saved[:2] == ["hello there", "an answer"]
    if send_first:
        assert (now_open, now_closed) == ([], [chat]) and saved[2:] == ["one more thing"]
    else:
        assert (now_open, now_closed) == ([chat], [])
        assert [m["content"] for m in live.messages] == ["one more thing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("another", [False, True], ids=["one-close", "another-close-ends-first"])
async def test_a_list_check_during_the_close_leaves_the_stream_its_end(
    state, monkeypatch, another
) -> None:
    """The chat is out of the list before the close is over and can end its streams."""
    sse = crew_api_chat_stream_route.crew_api_event_sse
    monkeypatch.setattr(sse, "HEARTBEAT_SECS", 0.05)  # flake-ok: the test waits for frames
    slot = _chat(state, "chat-1-100")
    crew_api_chat_stream.open_turn(state, slot, 1)
    _chat(state, "chat-2-100")
    taken, release = asyncio.Event(), asyncio.Event()
    real = chat_handlers.close_as_person

    async def _slow(state_: Any, slot_: Any, name: str, **kw: Any) -> Any:
        result = await real(state_, slot_, name, **kw)
        if name == slot.key:
            taken.set()
            await release.wait()
        return result

    monkeypatch.setattr(chat_handlers, "close_as_person", _slow)
    checked = asyncio.Event()
    listed = crew_api_chat_stream_route._still_listed

    def _listed(*args: Any) -> bool:
        checked.set()
        return listed(*args)

    monkeypatch.setattr(crew_api_chat_stream_route, "_still_listed", _listed)
    async with TestClient(TestServer(_app(state))) as client:
        stream = await client.get(f"{names.PATH}/{_id('dashboard:chat-1-100')}/stream")
        closing = asyncio.ensure_future(client.post(_close(_id("dashboard:chat-1-100"))[1]))
        await finished(taken.wait(), "the chat to leave the open ones")
        if another:
            other = await client.post(_close(_id("dashboard:chat-2-100"))[1])
            assert other.status == 200
        checked.clear()
        await finished(checked.wait(), "a list check with the chat gone")
        release.set()
        assert (await closing).status == 200
        text = (await finished(stream.content.read(), "the stream's end")).decode().strip()
    last = json.loads(text.splitlines()[-1].removeprefix("data: "))
    assert (last["type"], last["response"]["status"]) == ("response.incomplete", "cancelled")


@pytest.mark.asyncio
async def test_a_run_that_finishes_after_the_close_does_not_rewrite_the_streams_end(state) -> None:
    """The scheduler's run can end before the let-go reader takes its next step."""
    slot = _chat(state, "chat-1-100")
    crew_api_chat_stream.open_turn(state, slot, 1)
    record = crew_api_chat_stream.running(state, slot.key)
    assert record is not None
    async with TestClient(TestServer(_app(state))) as client:
        stream = await client.get(f"{names.PATH}/{_id('dashboard:chat-1-100')}/stream")
        assert stream.status == 200
        record.let_go()
        record.end("completed")
        text = (await finished(stream.text(), "the stream's end")).strip()
    last = json.loads(text.splitlines()[-1].removeprefix("data: "))
    assert (last["type"], last["response"]["status"]) == ("response.incomplete", "incomplete")


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_waits", [False, True], ids=["run-alone", "owner-waits"])
async def test_closing_a_jobs_tab_ends_its_stream_and_not_its_run(
    state, monkeypatch, owner_waits
) -> None:
    """The scheduler's run goes on, and a reopened tab streams all of it."""
    slot = _chat(state, "cron-0a1b2c3d", linked_session_key="cron:0a1b2c3d")
    chat = _id("cron:0a1b2c3d")
    monkeypatch.setattr(type(slot), "linked_turn_running", property(lambda self: True))
    run = crew_api_chat_stream.open_run(state, "cron:0a1b2c3d")
    assert run is not None
    if owner_waits:
        # The owner's message started a turn that waits for the job's session.
        slot.task = asyncio.create_task(asyncio.Event().wait())
    crew_api_chat_stream.note_text(state, slot.key, "part one ")
    path = f"{names.PATH}/{chat}/stream"

    async def _rest(stream: Any) -> tuple[str, dict[str, Any]]:
        text = (await finished(stream.text(), "the stream's end")).strip()
        return text, json.loads(text.splitlines()[-1].removeprefix("data: "))

    async with TestClient(TestServer(_app(state))) as client:
        before = await client.get(path)
        assert before.status == 200
        assert (await _ask(client, _close(chat)))[0] == 200
        _text, last = await _rest(before)
        assert (last["type"], last["response"]["status"]) == ("response.incomplete", "incomplete")

        assert (await _ask(client, _reopen(chat)))[0] == 200
        crew_api_chat_stream.note_text(state, slot.key, "part two")
        # The ended stream's cursor would skip new text: its last events used numbers.
        cursor = f"response_id={last['response']['id']}&starting_after={last['sequence_number']}"
        stale = await client.get(f"{path}?{cursor}")
        assert stale.status == 410
        assert (await stale.json())["error"]["code"] == "response_ended"
        after = await client.get(path)
        assert after.status == 200
        crew_api_chat_stream.close_turn(state, *run, "completed")
        text, last = await _rest(after)
    assert "part one" in text and "part two" in text
    assert (last["type"], last["response"]["status"]) == ("response.completed", "completed")


# ── workers ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_closing_a_bots_own_chat_names_the_workers_it_closed(state, monkeypatch) -> None:
    """A Bot's own chat closes as the dashboard closes it, with the workers it manages."""
    _chat(state, "cond", mode=crew_mode.MATE_SLOT_MODE)
    for worker, creator in (("w1", "cond"), ("w2", "cond"), ("w1-sub", "w1")):
        _chat(state, worker, _created_by=creator)
    _chat(state, "hidden", _created_by="cond", memory_mode="incognito")
    _chat(state, "other")
    real = chat_handlers.close_slot

    async def _one_fails(state_, slot, name, **kw):
        if name == "w2":
            raise chat_handlers.SlotCloseError("no", code="history_save_failed")
        return await real(state_, slot, name, **kw)

    monkeypatch.setattr(chat_handlers, "close_slot", _one_fails)
    ((status, body),) = await _do(state, _close(_id("dashboard:cond")))

    assert status == 200
    assert sorted(body["closed_workers"]) == sorted(
        [_id("dashboard:w1"), _id("dashboard:w1-sub")]
    ), "the incognito worker closed too and is not named"
    assert body["failed_workers"] == [_id("dashboard:w2")]
    assert set(state._slots) == {"w2", "other"}


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["closes", "stays-open"])
async def test_a_worker_opened_during_the_close_is_named_and_its_stream_ends(
    state, monkeypatch, fails
) -> None:
    """A worker can open one of its own while the close already runs. It closes too, so the
    answer names it, and a stream of its turn gets its end also when a list check comes
    due between the two."""
    sse = crew_api_chat_stream_route.crew_api_event_sse
    monkeypatch.setattr(sse, "HEARTBEAT_SECS", 0.05)  # flake-ok: the test waits for frames
    _chat(state, "cond", mode=crew_mode.MATE_SLOT_MODE)
    _chat(state, "w1", _created_by="cond")
    late = _id("dashboard:w1-late")
    real = chat_handlers.close_slot
    streams: list[Any] = []
    checked = asyncio.Event()
    missed: list[AssertionError] = []
    listed = crew_api_chat_stream_route._still_listed

    def _listed(state_: Any, record: Any, ctx: Any) -> bool:
        kept = listed(state_, record, ctx)
        if record.key == "w1-late" and record.key not in state._slots:
            checked.set()
        return kept

    monkeypatch.setattr(crew_api_chat_stream_route, "_still_listed", _listed)

    async def _opens_one(state_, slot, name, **kw):
        if name == "w1":
            made = _chat(state, "w1-late", _created_by="w1")
            crew_api_chat_stream.open_turn(state, made, 1)
            streams.append(await client.get(f"{names.PATH}/{late}/stream"))
            assert streams[0].status == 200
        if name == "w1-late" and fails:
            raise chat_handlers.SlotCloseError("no", code="history_save_failed")
        await real(state_, slot, name, **kw)
        if name == "w1-late":
            try:
                await finished(checked.wait(), "a list check with the worker gone")
            except AssertionError as exc:  # the close would report it as a failed worker
                missed.append(exc)

    monkeypatch.setattr(chat_handlers, "close_slot", _opens_one)
    async with TestClient(TestServer(_app(state))) as client:
        status, body = await _ask(client, _close(_id("dashboard:cond")))
        assert (status, missed) == (200, [])
        w1 = _id("dashboard:w1")
        if fails:
            assert (body["closed_workers"], body["failed_workers"]) == ([w1], [late])
            record = crew_api_chat_stream.running(state, "w1-late")
            assert record is not None and (record.result, record.closing) == (None, 0)
            record.end("completed")
        else:
            assert (body["closed_workers"], body["failed_workers"]) == ([w1, late], [])
        text = (await finished(streams[0].text(), "the stream's end")).strip()
    last = json.loads(text.splitlines()[-1].removeprefix("data: "))
    assert last["response"]["status"] == ("completed" if fails else "cancelled")


@pytest.mark.asyncio
async def test_an_open_workers_turn_that_ends_during_the_close_keeps_its_last_event(
    state, monkeypatch
) -> None:
    """The turn ends by itself after its Bot's chat closed and before the worker does. A slow
    reader has not read that end when a list check finds the worker gone."""
    sse = crew_api_chat_stream_route.crew_api_event_sse
    _chat(state, "cond", mode=crew_mode.MATE_SLOT_MODE)
    crew_api_chat_stream.open_turn(state, _chat(state, "w1", _created_by="cond"), 1)
    record = crew_api_chat_stream.running(state, "w1")
    assert record is not None
    write, close = crew_api_chat_stream_route.write_sse_or_abort, chat_handlers.close_slot
    reading, gone = asyncio.Event(), asyncio.Event()

    async def _slow(request: Any, resp: Any, frame: bytes) -> None:
        if b"part one" in frame and not reading.is_set():
            reading.set()
            await finished(gone.wait(), "the worker to close")
            monkeypatch.setattr(sse, "HEARTBEAT_SECS", 0)  # a list check before each frame
        await write(request, resp, frame)

    async def _ends_first(state_: Any, slot: Any, name: str, **kw: Any) -> None:
        await close(state_, slot, name, **kw)
        if name == "cond":
            crew_api_chat_stream.close_turn(state, "w1", 1, "completed")
        else:
            gone.set()

    monkeypatch.setattr(crew_api_chat_stream_route, "write_sse_or_abort", _slow)
    monkeypatch.setattr(chat_handlers, "close_slot", _ends_first)
    async with TestClient(TestServer(_app(state))) as client:
        stream = await client.get(f"{names.PATH}/{_id('dashboard:w1')}/stream")
        crew_api_chat_stream.note_text(state, "w1", "part one")
        await finished(reading.wait(), "the reader to fall behind")
        status, body = await _ask(client, _close(_id("dashboard:cond")))
        assert (status, body["closed_workers"]) == (200, [_id("dashboard:w1")])
        text = (await finished(stream.text(), "the stream's end")).strip()
    last = json.loads(text.splitlines()[-1].removeprefix("data: "))
    assert (last["type"], last["response"]["status"]) == ("response.completed", "completed")
    assert record.closing == 1, "marked once, though it was open and then closed as a worker"


@pytest.mark.asyncio
async def test_closing_a_plain_chat_keeps_the_chat_it_opened(state) -> None:
    _chat(state, "lead")
    _chat(state, "w1", _created_by="lead")

    ((status, body),) = await _do(state, _close(_id("dashboard:lead")))

    assert (status, body["closed_workers"]) == (200, [])
    assert set(state._slots) == {"w1"}


# ── a close that does not happen ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_close_that_cannot_save_leaves_the_chat_open(state, monkeypatch) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    monkeypatch.setattr(
        chat_handlers, "save_slot_off_loop", AsyncMock(side_effect=OSError("disk full"))
    )
    closed, listed = await _do(state, _close(chat), OPEN)

    assert _refusal(closed) == (503, "instance_unavailable")
    assert "disk full" not in json.dumps(closed[1])
    assert _ids(listed) == [chat]


@pytest.mark.asyncio
async def test_a_close_that_cannot_read_an_open_chat_closes_nothing(state, monkeypatch) -> None:
    """No turn stays marked: its stream must again be cut when its chat leaves the list."""
    for name in ("lead", "w1"):
        crew_api_chat_stream.open_turn(state, _chat(state, name), 1)
    records = [crew_api_chat_stream.running(state, name) for name in ("lead", "w1")]
    look, row = close_mod._look, state.serialize_slot

    def _no_worker_row(slot: Any) -> Any:
        if slot.key == "w1":
            raise RuntimeError("no row")
        return row(slot)

    async def _looked(state_: Any, chat: str) -> Any:
        found = await look(state_, chat)
        monkeypatch.setattr(state, "serialize_slot", _no_worker_row)
        return found

    monkeypatch.setattr(close_mod, "_look", _looked)
    (closed,) = await _do(state, _close(_id("dashboard:lead")))

    assert _refusal(closed) == (503, "instance_unavailable")
    assert "still open" in closed[1]["error"]["message"]
    assert set(state._slots) == {"lead", "w1"}
    assert [record.closing for record in records if record is not None] == [0, 0]

    monkeypatch.setattr(close_mod, "_look", look)
    monkeypatch.setattr(state, "serialize_slot", row)
    (again,) = await _do(state, _close(_id("dashboard:lead")))
    assert (again[0], again[1]["already_closed"]) == (200, False)
    assert set(state._slots) == {"w1"}


@pytest.mark.asyncio
async def test_a_worker_whose_row_cannot_be_read_still_closes_with_its_bot(
    state, monkeypatch
) -> None:
    """The Bot's chat is closed by then, so a retry would not reach the worker."""
    _chat(state, "cond", mode=crew_mode.MATE_SLOT_MODE)
    for name in ("w1", "w2"):
        _chat(state, name, _created_by="cond")
    row = state.serialize_slot

    def _no_row_once_closing(slot: Any, **kw: Any) -> Any:
        if slot.key == "w1" and "cond" not in state._slots:
            raise RuntimeError("no row")
        return row(slot, **kw)

    monkeypatch.setattr(state, "serialize_slot", _no_row_once_closing)
    (closed,) = await _do(state, _close(_id("dashboard:cond")))

    assert (closed[0], closed[1]["closed_workers"]) == (200, [_id("dashboard:w2")])
    assert closed[1]["failed_workers"] == []
    assert state._slots == {}


@pytest.mark.asyncio
async def test_a_close_that_cannot_save_leaves_a_jobs_stream_to_resume(state, monkeypatch) -> None:
    """The run goes on under the id it had, and its mark is taken back."""
    slot = _chat(state, "cron-0a1b2c3d", linked_session_key="cron:0a1b2c3d")
    path = f"{names.PATH}/{_id('cron:0a1b2c3d')}/stream"
    run = crew_api_chat_stream.open_run(state, "cron:0a1b2c3d")
    assert run is not None
    record = crew_api_chat_stream.running(state, slot.key)
    assert record is not None
    before = record.response_id
    monkeypatch.setattr(
        chat_handlers, "save_slot_off_loop", AsyncMock(side_effect=OSError("disk full"))
    )
    async with TestClient(TestServer(_app(state))) as client:
        assert (await _ask(client, _close(_id("cron:0a1b2c3d"))))[0] == 503
        resumed = await client.get(f"{path}?response_id={before}")
        assert resumed.status == 200
        crew_api_chat_stream.close_turn(state, *run, "completed")
        await finished(resumed.text(), "the stream's end")
    assert record.closing == 0


@pytest.mark.asyncio
async def test_a_chat_made_incognito_during_the_close_stays_open(state, monkeypatch) -> None:
    slot = _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    real = chat_handlers.close_as_person

    async def _switched(state_, slot_, name, **kw):
        slot_.memory_mode = "incognito"
        return await real(state_, slot_, name, **kw)

    monkeypatch.setattr(chat_handlers, "close_as_person", _switched)
    (closed,) = await _do(state, _close(chat))

    assert _refusal(closed) == (404, "not_found")
    assert state._slots["chat-1-100"] is slot and not slot.is_closing


def _hold_the_save(monkeypatch, *, fails: bool = False) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold a close's save: set the second event to let it go on, or fail."""
    real = chat_handlers.save_slot_off_loop
    saving, release = asyncio.Event(), asyncio.Event()

    async def _held(*args, **kw):
        saving.set()
        await release.wait()
        if fails:
            raise OSError("disk full")
        return await real(*args, **kw)

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", _held)
    return saving, release


async def _ask(client: TestClient, call: tuple[str, str]) -> tuple[int, Any]:
    resp = await finished(client.request(*call), f"the answer of {call[1]}")
    return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["hello there", ""], ids=["saved", "never-saved"])
async def test_while_a_close_saves_the_chat_is_busy(state, monkeypatch, text) -> None:
    """Neither closed nor unknown: the save can still fail and open the chat again."""
    slot = _chat(state, "chat-1-100", text=text)
    chat = _id("dashboard:chat-1-100")
    if text:
        await chat_handlers.save_slot_off_loop(state, slot)
    with monkeypatch.context() as patch:
        saving, release = _hold_the_save(patch, fails=True)
        async with TestClient(TestServer(_app(state))) as client:
            first = asyncio.ensure_future(_ask(client, _close(chat)))
            await finished(saving.wait(), "the close's save")
            assert state._slots == {}
            second, back = await _ask(client, _close(chat)), await _ask(client, _reopen(chat))
            release.set()
            failed = await finished(first, "the first close")

    assert _refusal(second) == _refusal(back) == (409, "chat_busy")
    assert _refusal(failed) == (503, "instance_unavailable")
    assert "still open" in failed[1]["error"]["message"]
    assert state._slots["chat-1-100"] is slot
    (closed,) = await _do(state, _close(chat))
    assert (closed[0], closed[1]["already_closed"]) == (200, False)
    assert state._slots == {}


@pytest.mark.asyncio
async def test_a_close_overtaken_by_one_that_still_saves_is_busy(state, monkeypatch) -> None:
    """The second close found the chat open and lost it to the first one's pop."""
    slot = _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await chat_handlers.save_slot_off_loop(state, slot)
    saving, release = _hold_the_save(monkeypatch)
    real = chat_handlers.close_as_person
    calls = 0

    async def _second_waits(*args, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            found.set()
            await saving.wait()
        return await real(*args, **kw)

    found = asyncio.Event()
    monkeypatch.setattr(chat_handlers, "close_as_person", _second_waits)
    async with TestClient(TestServer(_app(state))) as client:
        late = asyncio.ensure_future(_ask(client, _close(chat)))
        await finished(found.wait(), "the late close's lookup")
        first = asyncio.ensure_future(_ask(client, _close(chat)))
        overtaken = await finished(late, "the late close")
        assert not first.done()
        release.set()
        closed = await finished(first, "the first close")

    assert _refusal(overtaken) == (409, "chat_busy")
    assert (closed[0], closed[1]["already_closed"]) == (200, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [
        {"memory_mode": "incognito"},
        {"_app": "demo-app"},
        {"linked_session_key": "slack:1785370133.085469", "channel_origin": True},
    ],
    ids=["incognito", "an-apps", "from-a-channel"],
)
async def test_an_unlisted_chat_being_closed_stays_an_unknown_id(
    state, monkeypatch, fields
) -> None:
    slot = _chat(state, "chat-1-100", **fields)
    chat = _id(slot_history_key(slot))
    saving, release = _hold_the_save(monkeypatch)
    closing = asyncio.ensure_future(chat_handlers.close_as_person(state, slot, slot.key))
    await finished(saving.wait(), "the dashboard close's save")
    assert state._slots == {}

    answers = await _do(state, _close(chat), _reopen(chat))
    release.set()
    await finished(closing, "the dashboard close")

    assert [_refusal(answer) for answer in answers] == [(404, "not_found")] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_close, _reopen], ids=["close", "reopen"])
async def test_a_chat_opened_during_the_closed_lookup_is_found_open(
    state, monkeypatch, call
) -> None:
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    real = crew_api_closed_chats.find_closed

    async def _opened_meanwhile(state_, chat_, ctx):
        monkeypatch.setattr(crew_api_closed_chats, "find_closed", real)
        ((status, body),) = await _do(state, _reopen(chat))
        assert (status, body["already_open"]) == (200, False)
        return await real(state_, chat_, ctx)

    monkeypatch.setattr(crew_api_closed_chats, "find_closed", _opened_meanwhile)
    ((status, body),) = await _do(state, call(chat))

    assert status == 200, body
    if call is _reopen:
        assert body["already_open"] is True and list(state._slots) == ["chat-1-100"]
    else:
        assert body["already_closed"] is False and state._slots == {}


@pytest.mark.asyncio
async def test_a_close_that_saves_during_the_lookup_is_not_a_404(state, monkeypatch) -> None:
    """The scan read an empty chat's line before the close saved it."""
    slot = _chat(state, "chat-1-100", text="")
    await chat_handlers.save_slot_off_loop(state, slot, force=True)
    chat = _id("dashboard:chat-1-100")
    saving, release = _hold_the_save(monkeypatch, fails=False)
    real = crew_api_closed_chats.find_closed

    async with TestClient(TestServer(_app(state))) as client:
        closing = asyncio.ensure_future(_ask(client, _close(chat)))
        await finished(saving.wait(), "the close's save")

        async def _saved_after_the_scan(state_, chat_, ctx):
            monkeypatch.setattr(crew_api_closed_chats, "find_closed", real)
            seen = await real(state_, chat_, ctx)
            release.set()
            assert (await finished(closing, "the close"))[0] == 200
            return seen

        monkeypatch.setattr(crew_api_closed_chats, "find_closed", _saved_after_the_scan)
        answer = await _ask(client, _reopen(chat))

    assert _refusal(answer) == (409, "chat_busy")


@pytest.mark.asyncio
async def test_a_failed_close_whose_chat_was_replaced_does_not_say_it_is_open(
    state, monkeypatch
) -> None:
    slot = _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    saving, release = _hold_the_save(monkeypatch, fails=True)
    async with TestClient(TestServer(_app(state))) as client:
        closing = asyncio.ensure_future(_ask(client, _close(chat)))
        await finished(saving.wait(), "the close's save")
        replacement = _chat(state, "chat-1-100", text="")
        release.set()
        failed = await finished(closing, "the close")

    assert state._slots["chat-1-100"] is replacement is not slot
    assert _refusal(failed) == (503, "instance_unavailable")
    message = failed[1]["error"]["message"]
    assert "not known" in message and "still open" not in message


# ── every kind of chat, closed here or in the dashboard ──────────────────────


#: Each kind of chat: its slot name, its fields, its history key, and whether the open
#: list shows it to the machine owner. A close must not change that last answer.
_KINDS: dict[str, tuple[str, dict[str, Any], str, bool]] = {
    "plain": ("chat-1-100", {}, "", True),
    "empty": ("chat-1-100", {"text": ""}, "", True),
    "bots own": (
        "member-scout",
        {"mode": crew_mode.MATE_SLOT_MODE, "agent": "scout"},
        "",
        True,
    ),
    "hidden by its app": ("chat-1-100", {"mode": "demo-app"}, "", True),
    "an apps": ("demo-app-1", {"_app": "demo-app"}, "", False),
    "an apps hidden": ("demo-app-1", {"_app": "demo-app", "mode": "demo-app"}, "", False),
    "from a channel": (
        "chat-1-100",
        {"linked_session_key": "slack:1785370133.085469", "channel_origin": True},
        "slack:1785370133.085469",
        False,
    ),
    "cron job": ("cron-0a1b2c3d", {"linked_session_key": "cron:0a1b2c3d"}, "cron:0a1b2c3d", True),
    "incognito": ("chat-1-100", {"memory_mode": "incognito"}, "", False),
    "temporary": ("chat-1-100", {"memory_mode": "temporary"}, "", False),
    "api turn from history": ("resp-" + "a" * 32, {}, "", True),
    "grants api turn from history": ("resp-g-" + "a" * 32, {}, "", False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("closed_by", ["api", "dashboard"])
@pytest.mark.parametrize("kind", list(_KINDS))
async def test_a_close_keeps_each_kind_as_reachable_as_it_was(
    state, tmp_path, monkeypatch, kind, closed_by
) -> None:
    monkeypatch.setattr(
        "kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda mode: mode == "demo-app"
    )
    name, fields, history_key, shown = _KINDS[kind]
    if kind == "bots own":
        await asyncio.to_thread(
            members.write_dm_binding, "scout", member="scout", slot_key="member-scout"
        )
        state.get_or_create_slot(name, agent="scout", mode=members.DM_SLOT_MODE)
    slot = _chat(state, name, **fields)
    await chat_handlers.save_slot_off_loop(state, slot, force=True)
    if kind == "empty":
        await asyncio.to_thread(
            state.conversation_log.update_metadata, f"dashboard:{name}", {"agent": "kirocrew"}
        )
    chat = _id(history_key or f"dashboard:{name}")
    (opened,) = await _do(state, OPEN)
    assert _ids(opened) == ([chat] if shown else [])

    if closed_by == "api":
        (closed,) = await _do(state, _close(chat))
        assert closed[0] == (200 if shown else 404)
        assert (name in state._slots) is not shown
        if not shown:
            await chat_handlers.close_as_person(state, slot, name)
    else:
        async with TestClient(TestServer(_make_app(state))) as client:
            assert (await client.delete(f"/api/chat/slots/{name}")).status == 200

    later = _make_state(tmp_path)
    later.sessions.remove = AsyncMock()
    for world in (state, later):
        listed, again, back = await _do(world, CLOSED, _close(chat), _reopen(chat))
        assert _ids(listed) == ([chat] if shown else [])
        assert again[0] == back[0] == (200 if shown else 404), (again, back)
        if not shown:
            assert world._slots == {}
            continue
        assert again[1]["already_closed"] is True and back[1]["already_open"] is False
        now_open, now_closed = await _do(world, OPEN, CLOSED)
        assert (_ids(now_open), _ids(now_closed)) == ([chat], [])
        if world is state:
            await chat_handlers.close_as_person(world, world._slots[name], name)


@pytest.mark.asyncio
async def test_an_api_turn_closed_while_it_runs_becomes_an_ordinary_closed_chat(state) -> None:
    """The open list hides a running API turn. The dashboard can close it by name, and the
    saved line is then the same as that of one opened from History, which the list shows."""
    key = "resp-" + "a" * 32
    slot = _chat(state, key, _dashboard_card_exempt=True)
    chat = _id(f"dashboard:{key}")
    opened, refused = await _do(state, OPEN, _close(chat))
    assert _ids(opened) == [] and _refusal(refused) == (404, "not_found")

    await chat_handlers.close_as_person(state, slot, key)

    (listed,) = await _do(state, CLOSED)
    assert _ids(listed) == [chat]


@pytest.mark.asyncio
@pytest.mark.parametrize("marked", [True, False])
async def test_only_a_marked_line_is_spared_the_older_sessions_rule(
    state, monkeypatch, marked
) -> None:
    monkeypatch.setattr(
        "kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda mode: mode == "demo-app"
    )
    mark = {"closed": True, "closed_at": 1.0} if marked else {}
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1", mode="demo-app", **mark)

    listed, back = await _do(state, CLOSED, _reopen(chat))

    assert _ids(listed) == ([chat] if marked else [])
    assert back[0] == (200 if marked else 404)


@pytest.mark.asyncio
async def test_a_mark_the_listing_has_not_seen_yet_still_spares_the_chat(
    state, monkeypatch
) -> None:
    """A close that saves between the listing and the line read leaves a row with no mark."""
    monkeypatch.setattr(
        "kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda mode: mode == "demo-app"
    )
    mark = {"closed": True, "closed_at": 1.0}
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1", mode="demo-app", **mark)
    real = state.conversation_log.list_sessions_status

    def _listed_before_the_mark():
        rows, complete = real()
        return [{k: v for k, v in row.items() if k != "closed_at"} for row in rows], complete

    monkeypatch.setattr(state.conversation_log, "list_sessions_status", _listed_before_the_mark)
    ((status, body),) = await _do(state, _reopen(chat))

    assert status == 200, body


@pytest.mark.asyncio
async def test_a_start_that_has_not_found_every_close_yet_lists_the_closed_chats(state) -> None:
    """The dashboard's list still leaves the close out. This one reads each chat's own."""
    log = state.conversation_log
    mark = {"closed": True, "closed_at": 1.0}
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1", **mark)
    history_state_places._folders.clear()
    history_state_places.search_later(log._dir)
    log._invalidate_cache("dashboard_chat-1-1")
    (row,) = await asyncio.to_thread(log.list_sessions_indexed)
    assert "closed_at" not in row

    listed, back = await _do(state, CLOSED, _reopen(chat))

    assert _ids(listed) == [chat]
    assert back[0] == 200, back


@pytest.mark.asyncio
async def test_only_a_close_marks_a_chat_closed_and_a_reopen_clears_it(state) -> None:
    """No request body writes the mark: a create or a rename that names it does not."""
    slot = _chat(state, "chat-1-100")
    await chat_handlers.save_slot_off_loop(state, slot, force=True)
    chat = _id("dashboard:chat-1-100")
    mark = {"closed": True, "closed_at": 1.0}
    async with TestClient(TestServer(_make_app(state))) as client:
        path = "/api/chat/slots/chat-1-100/title"
        assert (await client.patch(path, json={"title": "New", **mark})).status == 200
    await chat_handlers.save_slot_off_loop(state, slot, force=True)
    read = state.conversation_log.get_metadata
    assert "closed" not in read("dashboard:chat-1-100")

    await _do(state, _close(chat))
    assert read("dashboard:chat-1-100")["closed"] is True
    await _do(state, _reopen(chat))
    assert not {"closed", "closed_at"} & set(read("dashboard:chat-1-100"))


# ── the closed chats no id names ────────────────────────────────────────────


def _saved(state, key: str, **meta: Any) -> str:
    """A saved transcript no chat holds, with *meta* on its line; its chat id."""
    log = state.conversation_log
    log.append(key, "user", "words of the user")
    if meta:
        log.update_metadata(key, meta)
    return _id(key)


_SOMEONE = {
    SESSION_ATTRIBUTION_META_KEY: SessionAttribution(
        creator=tailnet_principal(
            "bob@example.com", "phone.tail.ts.net", Provenance.TAILSCALE_SERVE
        ),
        availability=AttributionAvailability.RECORDED,
    ).to_dict()
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "meta"),
    [
        ("dashboard:chat-2-1", {"memory_mode": "incognito"}),
        ("dashboard:chat-2-1", {"memory_mode": "temporary"}),
        ("dashboard:chat-2-1", {"app": "another-app"}),
        ("dashboard:chat-2-1", {"channel_origin": True}),
        ("dashboard:chat-2-1", {"linked_session_key": "slack:1785370133.085469"}),
        ("slack:1785370133.085469", {}),
        ("dashboard:resp-" + "a" * 32, {}),
        ("dashboard:resp-g-" + "a" * 32, {}),
        ("dashboard:resp-w" + "a" * 32, {}),
        ("dashboard:resp-r-" + "a" * 32, {}),
        ("dashboard:oai-chatcmpl-" + "a" * 24, {}),
        ("subagent:abc", {}),
        ("wf:run1", {}),
        ("side:dashboard:chat-1", {}),
        ("cli:default", {}),
    ],
    ids=lambda value: value if isinstance(value, str) else "-".join(value) or "plain",
)
async def test_a_transcript_the_open_list_would_not_show_is_not_listed_or_opened(
    state, key, meta
) -> None:
    kept = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1")
    left_out = await asyncio.to_thread(_saved, state, key, **meta)

    listed, back, closed = await _do(state, CLOSED, _reopen(left_out), _close(left_out))

    assert _ids(listed) == [kept]
    assert _refusal(back) == _refusal(closed) == (404, "not_found")
    assert state._slots == {}


@pytest.mark.asyncio
async def test_a_chat_a_workflow_result_tab_saved_into_keeps_its_id(state, tmp_path) -> None:
    """The tab's save leaves a link to the chat itself on the chat's line. The chat is
    listed closed, reopens, and is still listed when a restart restores it."""
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    tab = state.get_or_create_slot("workflow-run1", linked_session_key="dashboard:chat-1-100")
    tab.append("assistant", "the result", "msg msg-a")
    await chat_handlers.save_slot_off_loop(state, tab)
    state._slots.pop("workflow-run1")
    line = state.conversation_log.get_metadata("dashboard:chat-1-100")
    assert line["linked_session_key"] == "dashboard:chat-1-100"

    listed, back, opened = await _do(state, CLOSED, _reopen(chat), OPEN)

    assert _ids(listed) == [chat]
    assert back[0] == 200, back
    assert _ids(opened) == [chat]

    await chat_handlers.save_slot_off_loop(state, state._slots["chat-1-100"], force=True)
    assert "channel_origin" not in state.conversation_log.get_metadata("dashboard:chat-1-100")
    kept = {"keys": ["chat-1-100"], "ts": time.time()}
    (config_dir() / "open_slots.json").write_text(json.dumps(kept), encoding="utf-8")
    later = _make_state(tmp_path)
    later.sessions.remove = AsyncMock()
    assert await asyncio.to_thread(restore_open_slots, later) == 1
    after, closed, listed = await _do(later, OPEN, _close(chat), CLOSED)
    assert _ids(after) == _ids(listed) == [chat]
    assert closed[0] == 200


@pytest.mark.asyncio
async def test_a_chat_an_open_workflow_result_tab_shows_is_busy_not_unknown(state) -> None:
    """A run can finish after its chat was closed: its result tab then shows the chat's
    transcript. Only one tab may write it, so the chat opens once that tab is closed."""
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    run = {"session_key": "dashboard:chat-1-100", "name": "report", "result": "the result"}
    assert workflow_inject.inject_workflow_result(state, "run1", run)
    tab = state._slots["workflow-run1"]
    await chat_handlers.save_slot_off_loop(state, tab)

    busy, again, nobody = await _do(state, _reopen(chat), _close(chat), _reopen(_NOBODY))

    assert _refusal(busy) == (409, "chat_busy")
    assert "workflow result" in busy[1]["error"]["message"]
    assert (again[0], again[1]["already_closed"]) == (200, True)
    assert _refusal(nobody) == (404, "not_found")
    assert set(state._slots) == {"workflow-run1"}

    await chat_handlers.close_as_person(state, tab, tab.key)
    back, opened = await _do(state, _reopen(chat), OPEN)
    assert back[0] == 200, back
    assert _ids(opened) == [chat]
    texts = [row.get("content") for row in state._slots["chat-1-100"].messages]
    assert "hello there" in texts and any("Workflow `report`" in str(text) for text in texts)


@pytest.mark.asyncio
async def test_an_api_turn_opened_as_a_chat_closes_and_reopens(state) -> None:
    key = "resp-" + "a" * 32
    _chat(state, key)
    chat = _id(f"dashboard:{key}")

    opened, closed, listed, again, back = await _do(
        state, OPEN, _close(chat), CLOSED, _close(chat), _reopen(chat)
    )

    assert _ids(opened) == _ids(listed) == [chat]
    assert closed[1]["already_closed"] is False and again[1]["already_closed"] is True
    assert (back[0], back[1]["already_open"]) == (200, False)


@pytest.mark.asyncio
async def test_a_persons_chat_named_like_an_api_turn_is_listed(state) -> None:
    kept = await asyncio.to_thread(_saved, state, "dashboard:resp-planning")

    (listed,) = await _do(state, CLOSED)

    assert _ids(listed) == [kept]


@pytest.mark.asyncio
async def test_another_persons_chat_and_with_shared_crew_an_unattributed_one_are_left_out(
    state, monkeypatch
) -> None:
    kept = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1")
    await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", **_SOMEONE)

    (alone,) = await _do(state, CLOSED)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    (shared,) = await _do(state, CLOSED)

    assert _ids(alone) == [kept]
    assert _ids(shared) == []


@pytest.mark.asyncio
async def test_a_chat_that_was_never_saved_and_an_unreadable_line_are_left_out(state) -> None:
    _chat(state, "chat-1-100", text="")
    chat = _id("dashboard:chat-1-100")
    await asyncio.to_thread(_saved, state, "dashboard:chat-2-1")
    before, closed = await _do(state, CLOSED, _close(chat))
    _damage(state, "dashboard:chat-2-1")
    (listed,) = await _do(state, CLOSED)

    assert closed[0] == 200
    assert _ids(before) == [_id("dashboard:chat-2-1")] and before[1]["complete"] is True
    assert _ids(listed) == [] and listed[1]["complete"] is False


@pytest.mark.asyncio
async def test_a_line_that_turns_private_before_the_reopen_publishes_is_a_404(
    state, monkeypatch
) -> None:
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1", closed=True, closed_at=1.0)
    log = state.conversation_log
    read = log.read_messages_chained

    def _app_took_it(key):
        rows = read(key)
        log.update_metadata("dashboard:chat-1-1", {"app": "another-app"})
        return rows

    monkeypatch.setattr(log, "read_messages_chained", _app_took_it)
    (back,) = await _do(state, _reopen(chat))

    assert _refusal(back) == (404, "not_found")
    assert state._slots == {}
    assert log.get_metadata("dashboard:chat-1-1").get("closed") is True


@pytest.mark.asyncio
async def test_a_cron_jobs_tab_keeps_its_id(state) -> None:
    chat = await asyncio.to_thread(
        _saved,
        state,
        "cron:0a1b2c3d",
        linked_session_key="cron:0a1b2c3d",
        closed=True,
        closed_at=1.0,
        title="Morning report",
        cron_run="tab",
    )
    listed, back, opened = await _do(state, CLOSED, _reopen(chat), OPEN)

    assert _ids(listed) == [chat]
    assert back[0] == 200, back
    assert _ids(opened) == [chat]


@pytest.mark.asyncio
async def test_while_the_start_opens_the_saved_chats_only_a_closed_one_is_listed(state) -> None:
    await asyncio.to_thread(_saved, state, "dashboard:chat-1-1")
    closed = await asyncio.to_thread(
        _saved, state, "dashboard:chat-2-1", closed=True, closed_at=1.0
    )
    state.restoring_open_slots = True

    (listed,) = await _do(state, CLOSED)

    assert _ids(listed) == [closed] and listed[1]["complete"] is False


# ── a saved chat that cannot be read ─────────────────────────────────────────
# A failed read is never "there is no such chat": 503, and nothing changes.


_MARK = {"closed": True, "closed_at": 1.0}
_KEY, _STEM = "dashboard:chat-1-1", "dashboard_chat-1-1"
_BOTH = pytest.mark.parametrize("call", [_close, _reopen], ids=["close", "reopen"])
_UNAVAILABLE = (503, "instance_unavailable")


def _files(state) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in state.conversation_log._dir.glob("*.jsonl")}


def _damage(state, key: str, line: bytes = b'{"_type": "metadata", "app": "x') -> None:
    """Replace the metadata line of *key* with *line*, which cannot be read."""
    path = state.conversation_log._path(key)
    rows = path.read_bytes().split(b"\n", 1)
    path.write_bytes(line + b"\n" + rows[1])


def _fail_reads(state, monkeypatch, fails) -> None:
    """A metadata read is unreadable when *fails* says so, asked with the key it names and
    how many reads named it before. The lookup and the route's own checks name the file's
    stem, the dashboard's reopen the history key."""
    log, seen = state.conversation_log, Counter()

    def _wrap(real, failed):
        def _read(*args):
            before = seen[args[-1]]
            seen[args[-1]] += 1
            return failed if fails(args[-1], before) else real(*args)

        return _read

    monkeypatch.setattr(log, "get_metadata_status", _wrap(log.get_metadata_status, ({}, False)))
    lookup = _wrap(crew_api_closed_chats._read_line, ({}, METADATA_LINE_TRANSIENT))
    monkeypatch.setattr(crew_api_closed_chats, "_read_line", lookup)


async def _unchanged(state, *calls: tuple[str, str]) -> list[tuple[int, Any]]:
    """The answers of *calls*, which made no slot and wrote no saved chat."""
    before = _files(state)
    answers = await _do(state, *calls)
    assert state._slots == {}
    assert _files(state) == before
    return answers


@pytest.mark.asyncio
@_BOTH
async def test_a_history_folder_that_cannot_be_listed_is_a_503(state, call) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    with store_unlistable(state.conversation_log) as refused:
        (answer,) = await _unchanged(state, call(chat))

    assert _refusal(answer) == _UNAVAILABLE
    assert refused


@pytest.mark.asyncio
@_BOTH
async def test_an_unknown_id_is_a_503_while_another_file_cannot_be_opened(
    state, monkeypatch, call
) -> None:
    await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    hidden = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", **_MARK)
    log = state.conversation_log
    log._meta_cache.clear()
    locked = log._path("dashboard:chat-2-1")
    before = _files(state)

    def _open(path, *args, **kw):
        if Path(path) == locked:
            raise PermissionError(13, "in use", str(path))
        return open(path, *args, **kw)

    with monkeypatch.context() as patch:
        for module in (history_projection_reads, history_search_listing):
            patch.setattr(module, "open", _open, raising=False)
        answers = await _do(state, call(hidden), call(_NOBODY))

    assert [_refusal(answer) for answer in answers] == [_UNAVAILABLE] * 2
    assert state._slots == {} and _files(state) == before


@pytest.mark.asyncio
@_BOTH
async def test_an_unknown_id_is_a_503_when_only_the_line_read_fails(
    state, monkeypatch, call
) -> None:
    """The listing had the row; the read of its line after it failed."""
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    _fail_reads(state, monkeypatch, lambda key, _before: key == _STEM)

    answers = await _unchanged(state, call(chat), call(_NOBODY))

    assert [_refusal(answer) for answer in answers] == [_UNAVAILABLE] * 2


@pytest.mark.asyncio
@_BOTH
@pytest.mark.parametrize(
    "line", [b'{"_type": "metadata", "app": "x', b"\xff\xfe"], ids=["json", "utf8"]
)
async def test_a_damaged_line_makes_only_its_own_id_a_503(state, line, call) -> None:
    """The file's name says which chat it is, so no other id can be that chat's."""
    await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    damaged = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", **_MARK)
    _damage(state, "dashboard:chat-2-1", line)

    answers = await _unchanged(state, call(damaged), call(_NOBODY))

    assert [_refusal(answer) for answer in answers] == [_UNAVAILABLE, (404, "not_found")]


@pytest.mark.asyncio
@_BOTH
@pytest.mark.parametrize(
    "stem",
    [
        "cron_0a1b2c3d_4e5f6a7b",
        "cron_0a1b2c3d",
        "dashboard_cron-0a1b2c3d",
        "dashboard_dashboard_chat-2-1",
        "dashboard_caf\u00e9",
        "slack_1785370133.085469",
        "notes",
    ],
)
async def test_a_damaged_line_under_a_name_that_is_not_certain_makes_every_unknown_id_a_503(
    state, stem, call
) -> None:
    """Also one the Older sessions rule would leave out by its name alone."""
    await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    (state.conversation_log._dir / f"{stem}.jsonl").write_bytes(b"{torn\n")

    answers = await _unchanged(state, call(_id("dashboard:chat-2-1")), call(_NOBODY))

    assert [_refusal(answer) for answer in answers] == [_UNAVAILABLE] * 2


@pytest.mark.asyncio
@_BOTH
async def test_a_damaged_line_does_not_make_up_for_a_file_that_cannot_be_opened(
    state, monkeypatch, call
) -> None:
    await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", **_MARK)
    _damage(state, "dashboard:chat-2-1")
    _fail_reads(state, monkeypatch, lambda key, _before: key == _STEM)

    (answer,) = await _unchanged(state, call(_NOBODY))

    assert _refusal(answer) == _UNAVAILABLE


@pytest.mark.asyncio
async def test_the_log_tells_of_a_damaged_file_once_without_its_name_or_content(
    state, caplog
) -> None:
    """A name from before the check on chat names can hold a token."""
    token = github_classic(seed=58)
    path = state.conversation_log._dir / f"dashboard_{token}.jsonl"
    path.write_bytes(b'{"title": "words of the owner\n')

    await _do(state, _close(_NOBODY), _reopen(_NOBODY))

    told = [r for r in caplog.records if f"file number {path.stat().st_ino} " in r.getMessage()]
    assert [r.levelname for r in told] == ["WARNING"]
    assert token not in caplog.text and "words of the owner" not in caplog.text


@pytest.mark.asyncio
async def test_the_log_stops_at_a_bound_and_says_once_that_there_may_be_more(
    state, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(crew_api_closed_chats, "MAX_DAMAGED_TOLD", 2)
    keys = [f"dashboard:chat-{n}-1" for n in range(2, 6)]
    for key in keys:
        await asyncio.to_thread(_saved, state, key, **_MARK)
        _damage(state, key)

    answers = await _do(state, *(_close(_id(key)) for key in keys), _close(_NOBODY))

    assert [status for status, _body in answers] == [503] * 4 + [404]
    assert len(state.conversation_log._damaged_told) == 2
    assert caplog.text.count("file number") == 2
    assert caplog.text.count("There may be more damaged chat files") == 1


@pytest.mark.asyncio
async def test_a_lookup_reads_a_damaged_line_once(state, monkeypatch) -> None:
    """Such a line can be as long as the whole file."""
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    path = state.conversation_log._path(_KEY)
    good = path.read_bytes()
    _damage(state, _KEY)
    reads: Counter = Counter()
    real = state.conversation_log._read_metadata_state

    def _count(key):
        reads[key] += 1
        return real(key)

    monkeypatch.setattr(state.conversation_log, "_read_metadata_state", _count)
    (answer,) = await _do(state, _close(chat))
    assert _refusal(answer) == _UNAVAILABLE and reads == {_STEM: 1}

    path.write_bytes(good)
    ((status, body),) = await _do(state, _close(chat))
    assert (status, body["already_closed"]) == (200, True)


@pytest.mark.asyncio
@_BOTH
async def test_without_a_history_store_an_unknown_id_is_a_503(state, monkeypatch, call) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    before = _files(state)
    with monkeypatch.context() as patch:
        patch.setattr(state, "conversation_log", None)
        (answer,) = await _do(state, call(chat))

    assert _refusal(answer) == _UNAVAILABLE
    assert state._slots == {} and _files(state) == before


@pytest.mark.asyncio
@_BOTH
@pytest.mark.parametrize("hidden", [False, True], ids=["plain", "not-in-older-sessions"])
async def test_a_chat_the_start_has_not_opened_yet_is_a_503(
    state, monkeypatch, hidden, call
) -> None:
    monkeypatch.setattr(
        "kiro_crew.apps.hidden_sessions.may_hide_sessions", lambda mode: mode == "demo-app"
    )
    meta = {"mode": "demo-app"} if hidden else {}
    chat = await asyncio.to_thread(_saved, state, _KEY, **meta)
    state.restoring_open_slots = True

    (answer,) = await _unchanged(state, call(chat))

    assert _refusal(answer) == _UNAVAILABLE


@pytest.mark.asyncio
@_BOTH
async def test_a_damaged_line_does_not_hide_a_chat_that_was_found(state, call) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    await asyncio.to_thread(_saved, state, "dashboard:chat-2-1")
    _damage(state, "dashboard:chat-2-1")

    ((status, body),) = await _do(state, call(chat))

    assert status == 200, body
    assert body["already_closed" if call is _close else "already_open"] is (call is _close)
    assert list(state._slots) == ([] if call is _close else ["chat-1-1"])


@pytest.mark.asyncio
@_BOTH
@pytest.mark.parametrize("mark", [_MARK, {}], ids=["marked", "unmarked"])
async def test_a_chat_deleted_during_the_lookup_is_a_404(state, monkeypatch, mark, call) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **mark)
    log = state.conversation_log
    listing = log.list_sessions_status

    def _deleted_after():
        listed = listing()
        assert [row["key"] for row in listed[0]] == [_STEM]
        log._path(_KEY).unlink()
        return listed

    monkeypatch.setattr(log, "list_sessions_status", _deleted_after)
    (answer,) = await _do(state, call(chat))

    assert _refusal(answer) == (404, "not_found")
    assert state._slots == {} and _files(state) == {}


@pytest.mark.asyncio
@_BOTH
async def test_an_unknown_id_is_a_404_when_every_chat_was_read(state, call) -> None:
    await asyncio.to_thread(_saved, state, _KEY, **_MARK)

    (answer,) = await _unchanged(state, call(_NOBODY))

    assert _refusal(answer) == (404, "not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [True, False], ids=["still-unreadable", "readable-again"])
async def test_a_line_unreadable_at_the_reopens_identity_read_is_a_503(
    state, monkeypatch, again
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    _fail_reads(state, monkeypatch, lambda key, before: key == _KEY or (again and before > 0))

    (back,) = await _unchanged(state, _reopen(chat))

    assert _refusal(back) == _UNAVAILABLE


@pytest.mark.asyncio
async def test_a_chat_replaced_before_the_reopens_identity_read_is_a_404(
    state, monkeypatch
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    log = state.conversation_log
    real = chat_handlers.resume_slot_from_history

    async def _replaced(*args, **kw):
        await asyncio.to_thread(log.update_metadata, _KEY, {"created_at": "2001-01-01T00:00:00"})
        return await real(*args, **kw)

    monkeypatch.setattr(chat_handlers, "resume_slot_from_history", _replaced)
    (back,) = await _do(state, _reopen(chat))

    assert _refusal(back) == (404, "not_found")
    assert state._slots == {} and log.get_metadata(_KEY)["closed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("nth", [1, 2], ids=["before-the-clear", "after-the-clear"])
async def test_a_line_unreadable_when_the_reopen_asks_the_rule_again_is_a_503(
    state, monkeypatch, nth
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    line = dict(state.conversation_log.get_metadata(_KEY))
    _fail_reads(state, monkeypatch, lambda key, before: key == _STEM and before == nth)

    (back,) = await _do(state, _reopen(chat))

    assert _refusal(back) == _UNAVAILABLE
    assert state._slots == {}
    assert state.conversation_log.get_metadata(_KEY) == line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("again", "answer"),
    [(True, _UNAVAILABLE), (False, (409, "chat_busy"))],
    ids=["still-unreadable", "readable-again"],
)
async def test_a_line_unreadable_after_the_mark_was_cleared_stays_closed(
    state, monkeypatch, again, answer
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)
    log = state.conversation_log
    line = dict(log.get_metadata(_KEY))
    clear, restore = log.clear_closed, log.update_metadata_if
    steps: list[str] = []

    def _clear(*args, **kw):
        clear(*args, **kw)
        assert "closed" not in log.get_metadata(_KEY)
        steps.append("cleared")

    def _restore(*args, **kw):
        done = restore(*args, **kw)
        steps.append("restored")
        return done

    monkeypatch.setattr(log, "clear_closed", _clear)
    monkeypatch.setattr(log, "update_metadata_if", _restore)
    monkeypatch.setattr(chat_handlers, "_REOPEN_REREAD_RETRY_SECS", 0)
    _fail_reads(
        state,
        monkeypatch,
        lambda key, _before: steps == ["cleared"]
        or (again and key == _STEM and steps == ["cleared", "restored"]),
    )
    (back,) = await _do(state, _reopen(chat))

    assert steps == ["cleared", "restored"]
    assert _refusal(back) == answer
    assert state._slots == {}
    assert log.get_metadata(_KEY) == line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step", "fails", "answer"),
    [
        ("read_messages_chained", True, _UNAVAILABLE),
        ("clear_closed", True, _UNAVAILABLE),
        ("clear_closed", False, (409, "chat_busy")),
    ],
    ids=["transcript-read-fails", "clear-fails", "clear-does-nothing"],
)
async def test_a_reopen_whose_read_or_write_fails_leaves_the_chat_closed(
    state, monkeypatch, step, fails, answer
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)

    def _step(*_args, **_kw):
        if fails:
            raise OSError("input/output error")

    monkeypatch.setattr(state.conversation_log, step, _step)
    (back,) = await _unchanged(state, _reopen(chat))

    assert _refusal(back) == answer
    assert state.conversation_log.get_metadata(_KEY)["closed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["resume_conflict", "member_resume_conflict"])
@pytest.mark.parametrize("unread", [True, False])
async def test_a_conflict_from_an_unreadable_line_is_a_503(
    state, monkeypatch, code, unread
) -> None:
    chat = await asyncio.to_thread(_saved, state, _KEY, **_MARK)

    async def _conflict(*_args, **_kw):
        _fail_reads(state, monkeypatch, lambda _key, _before: unread)
        refusal = chat_handlers.ResumeRefusal("changed", code, 409)
        return SimpleNamespace(refusal=refusal, already_live=False)

    monkeypatch.setattr(chat_handlers, "resume_slot_from_history", _conflict)
    (back,) = await _unchanged(state, _reopen(chat))

    assert _refusal(back) == (_UNAVAILABLE if unread else (409, "chat_busy"))


# ── the list's paging and its callers ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_close(_NOBODY), _reopen(_NOBODY)])
async def test_only_the_machine_owner_is_served(state, call) -> None:
    _chat(state, "chat-1-100")
    (teammate,) = await _do(state, call, user="someone-else")
    assert _refusal(teammate) == (403, "owner_only")

    app = _app(state)
    request = make_mocked_request(call[0], call[1], app=app, match_info={"chat_id": _NOBODY})
    request["app"] = "local-grant:g1"
    request["user"] = "app:g1"
    request[CREDENTIAL_KEY] = SimpleNamespace(
        grant_id="g1", scopes=frozenset({names.SCOPE}), entitlements=frozenset()
    )
    handler = {"close": close_mod.api_chat_close, "reopen": close_mod.api_chat_reopen}[
        call[1].rsplit("/", 1)[-1]
    ]
    response = await handler(request)
    assert (response.status, json.loads(response.body)["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_an_id_nobody_made_is_a_404(state) -> None:
    for answer in await _do(state, _close(_NOBODY), _reopen(_NOBODY)):
        assert _refusal(answer) == (404, "not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "status", "answer"),
    [
        ("resume_in_progress", 409, (409, "chat_busy")),
        ("resume_session_deleted", 409, (404, "not_found")),
        ("member_pin_mismatch", 409, (409, "chat_not_reopenable")),
        ("reopen_failed", 503, (503, "instance_unavailable")),
    ],
)
async def test_the_dashboards_refusals_have_contract_codes(
    state, monkeypatch, code, status, answer
) -> None:
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-1-1")
    refusal = chat_handlers.ResumeRefusal("why", code, status)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.resume_slot_from_history",
        AsyncMock(return_value=chat_handlers.ResumeOutcome(refusal=refusal)),
    )
    (back,) = await _do(state, _reopen(chat))
    assert _refusal(back) == answer


def test_the_routes_are_one_row_in_every_table() -> None:
    for path, operation in (
        (names.CLOSE_PATH, close_mod.CLOSE_OPERATION),
        (names.REOPEN_PATH, close_mod.REOPEN_OPERATION),
    ):
        # An app closes its own chat (``crew_api_app_chats``); it never reopens one.
        served = ("POST", path) in crew_api_auth.APP_SERVED_ROUTES
        assert served == (path == names.CLOSE_PATH)
        assert route_access.ROUTES[("POST", path)].action == operation
        op = _PUBLIC["paths"][path]["post"]
        assert op["x-crew-available-to"] == (["owner", "app"] if served else ["owner"])
        assert op["x-crew-status"] == "available"
    assert not any(
        "delete" in operations
        for path, operations in _PUBLIC["paths"].items()
        if path in (names.PATH, names.PATH + "/{chat_id}", names.CLOSE_PATH, names.REOPEN_PATH)
    ), "a chat is closed, never deleted"
