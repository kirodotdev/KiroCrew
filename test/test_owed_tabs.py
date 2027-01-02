"""A request naming a saved tab the startup restore has not built waits for that tab.

The restore builds the asked-for tab next, past its budget too, and the request then acts
on the chat: a close, a rename or a pin sticks. A wait that runs out, and a tab that could
not be read, answer ``409 session_loading``, never the 404 that makes a page drop the row.
A message whose chat is stopped while it waits is refused for good.
An app caller never waits.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import threading

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from open_slots_persistence_helpers import _seed_session
from restore_window_helpers import no_pause_between_tries

from kiro_crew.dashboard import boot_tabs, chat_persistence, owed_tabs
from kiro_crew.dashboard import ws as ws_mod
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT, METADATA_LINE_TRANSIENT
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
    until_parked,
)

#: Newest transcript first once :func:`_home` has stamped them.
NAMES = ["chat-1-a", "chat-2-b", "chat-3-c", "chat-4-d"]
LOADING = (409, "session_loading")
#: Not asked again by any client, as ``session_loading`` is.
STOPPED = (409, "stopped_before_start")


@pytest.fixture(autouse=True)
def _no_running_loop_service(_floor_monkeypatch):
    """The start reads the loop store from disk: no auto-nudge service runs yet."""
    _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)


@pytest.fixture(autouse=True)
def _generous_waits(_floor_monkeypatch):
    """No wait here ends on its own clock, unless the test says so."""
    for name in ("OPEN_WAIT_SECONDS", "CHANGE_WAIT_SECONDS"):
        _floor_monkeypatch.setattr(owed_tabs, name, FALLBACK_TIMEOUT_SECS)


def _home(tmp_path, monkeypatch, *, closed=()):
    """A data home whose registry lists :data:`NAMES`, and the state of its next start."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    for age, name in enumerate(NAMES):
        _seed_session(seed, name, closed=name in closed)
        path = seed.conversation_log._path(slot_transcript_key(name))
        os.utime(path, (2_000_000 - age, 2_000_000 - age))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": NAMES}), encoding="utf-8")
    state = _make_state(tmp_path / "sessions")
    state.begin_slot_list_rebuild()
    return state


def _client(state, *, app: str = "") -> TestClient:
    from kiro_crew.dashboard.chat import api_chat_slot_pin

    application = _make_app(state)
    if app:

        @web.middleware
        async def _as_app(request, handler):
            request["app"] = app
            return await handler(request)

        application.middlewares.insert(0, _as_app)
    application.router.add_patch("/api/chat/slots/{slot}/pin", api_chat_slot_pin)
    return TestClient(TestServer(application))


async def _answer(response) -> tuple[int, str]:
    body = await response.json()
    return response.status, body.get("code", "")


class _Restore:
    """The open-tab restore, running beside the test, parked while it reads one tab."""

    def __init__(self, state, monkeypatch, *, parked_on: str) -> None:
        self.built: list[str] = []
        self._state = state
        self._go = threading.Event()
        self._reading = threading.Event()
        real_read = chat_persistence._prefetch_open_slot_inputs
        real_apply = chat_persistence._apply_restored_open_slot

        def _read(log, history_key, **kwargs):
            if history_key == slot_transcript_key(parked_on):
                self._reading.set()
                self._go.wait()
            return real_read(log, history_key, **kwargs)

        def _apply(st, key, **kwargs):
            self.built.append(key)
            return real_apply(st, key, **kwargs)

        monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _read)
        monkeypatch.setattr(chat_persistence, "_apply_restored_open_slot", _apply)

    async def __aenter__(self) -> _Restore:
        self._task = asyncio.create_task(chat_persistence.restore_open_slots_async(self._state))
        await async_wait_until(self._reading.is_set, describe=lambda: self.built)
        return self

    async def __aexit__(self, *_exc) -> None:
        self._go.set()
        await finished(asyncio.wait({self._task}), "the end of the restore")

    async def go(self) -> None:
        """Let the parked read go on, and run the restore to its end."""
        self._go.set()
        await await_until(self._task, what="the restore")


def _built_by_the_restore(state, key: str) -> None:
    with owed_tabs.building(state, key):
        state.get_or_create_slot(key)


async def _asked(state, key: str) -> None:
    await async_wait_until(
        lambda: owed_tabs.asked_for(state, key), describe=lambda: state.restore_front_keys
    )


# ── A request on an unbuilt tab ──


@pytest.mark.asyncio
async def test_a_click_is_built_next_and_answered(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        click = asyncio.create_task(client.get("/api/chat/slots/chat-4-d?limit=50"))
        await _asked(state, "chat-4-d")
        assert not click.done()
        await restore.go()
        response = await await_until(click, what="the click")
        body = await response.json()

    assert response.status == 200
    assert [m["content"] for m in body["messages"]] == ["hello"]
    assert restore.built == ["chat-1-a", "chat-4-d", "chat-2-b", "chat-3-c"]


@pytest.mark.asyncio
async def test_a_click_before_the_restore_starts_is_built_first(tmp_path, monkeypatch):
    """The click waits through the registry read too, so it needs no earlier signal."""
    state = _home(tmp_path, monkeypatch)
    async with _client(state) as client:
        click = asyncio.create_task(client.get("/api/chat/slots/chat-3-c?limit=50"))
        boot_tabs.kick(state)
        await _asked(state, "chat-3-c")
        assert not click.done() and state.restoring_open_slots is False
        async with _Restore(state, monkeypatch, parked_on="chat-3-c") as restore:
            await restore.go()
        response = await await_until(click, what="the click")
    assert response.status == 200
    assert restore.built[0] == "chat-3-c"


@pytest.mark.asyncio
async def test_a_close_a_rename_and_a_pin_stick(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        requests = {
            "chat-2-b": client.delete("/api/chat/slots/chat-2-b"),
            "chat-3-c": client.patch("/api/chat/slots/chat-3-c/title", json={"title": "Mine"}),
            "chat-4-d": client.patch("/api/chat/slots/chat-4-d/pin", json={"pinned": True}),
        }
        sent = {key: asyncio.create_task(request) for key, request in requests.items()}
        for key in sent:
            await _asked(state, key)
        await restore.go()
        for key, task in sent.items():
            response = await await_until(task, what=key)
            assert response.status == 200, (key, await response.text())

    assert set(state._slots) == {"chat-1-a", "chat-3-c", "chat-4-d"}
    closed = state.conversation_log.get_metadata(slot_transcript_key("chat-2-b"))
    assert closed.get("closed") is True
    assert state._slots["chat-3-c"].title == "Mine"
    assert state._slots["chat-4-d"].pinned is True


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True], ids=["before its turn", "after its turn"])
async def test_a_tab_past_the_budget_is_built_when_asked_for(tmp_path, monkeypatch, late):
    """One place, so the middle tabs stay in history; the pinned last one is exempt."""
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 1)
    state = _home(tmp_path, monkeypatch)
    await asyncio.to_thread(
        state.conversation_log.update_metadata, slot_transcript_key("chat-4-d"), {"pinned": True}
    )
    parked_on = "chat-4-d" if late else "chat-1-a"
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=parked_on) as restore,
    ):
        click = asyncio.create_task(client.get("/api/chat/slots/chat-3-c?limit=50"))
        await _asked(state, "chat-3-c")
        await restore.go()
        response = await await_until(click, what="the click")
        assert response.status == 200
        # The other one nobody asked for: in Older Sessions, as after any restart.
        assert await _answer(await client.get("/api/chat/slots/chat-2-b")) == (
            404,
            "slot_not_found",
        )
    assert sorted(restore.built) == ["chat-1-a", "chat-3-c", "chat-4-d"]


@pytest.mark.asyncio
async def test_a_closed_tab_answers_not_found(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, closed=["chat-2-b"])
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        click = asyncio.create_task(client.get("/api/chat/slots/chat-2-b"))
        await _asked(state, "chat-2-b")
        await restore.go()
        answer = await _answer(await await_until(click, what="the click"))
    assert answer == (404, "slot_not_found")


@pytest.mark.asyncio
async def test_a_tab_that_could_not_be_read_is_loading_not_gone(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    real = state.conversation_log.get_metadata_status

    def _unreadable(key):
        return ({}, False) if key == slot_transcript_key("chat-2-b") else real(key)

    monkeypatch.setattr(state.conversation_log, "get_metadata_status", _unreadable)
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        click = asyncio.create_task(client.get("/api/chat/slots/chat-2-b"))
        await _asked(state, "chat-2-b")
        await restore.go()
        assert await _answer(await await_until(click, what="the click")) == LOADING
        # And at once for whoever asks next.
        assert await _answer(await client.delete("/api/chat/slots/chat-2-b")) == LOADING


@pytest.mark.asyncio
async def test_a_tab_with_a_damaged_first_line_does_not_load_for_ever(tmp_path, monkeypatch):
    """That line never becomes readable, so the request goes on and gives its own answer."""
    state = _home(tmp_path, monkeypatch)
    path = state.conversation_log._path(slot_transcript_key("chat-2-b"))
    first, rest = path.read_bytes().split(b"\n", 1)
    path.write_bytes(first[:20] + b"\n" + rest)
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        await restore.go()
        owed_tabs.end(state)
        assert owed_tabs.unread(state, "chat-2-b")
        for _ in range(2):
            answer = await _answer(await client.get("/api/chat/slots/chat-2-b"))
            assert answer == (404, "slot_not_found")
        # Its file still holds the person's messages: "delete all closed" leaves it.
        assert owed_tabs.unread(state, "chat-2-b")


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [True, False])
async def test_a_reader_that_asks_again_reads_an_unread_chat_only_when_due(
    tmp_path, monkeypatch, damaged
):
    """A changed file is read at once, a failed read again after the pause, and a damaged
    line never again: a goals read that polls does not read the whole file each time."""
    state = _home(tmp_path, monkeypatch)
    log, transcript = state.conversation_log, slot_transcript_key("chat-2-b")
    clock = ManualClock()
    clock.install(monkeypatch, owed_tabs)
    reads: list[str] = []

    def unreadable(key):
        reads.append(key)
        return {}, False

    monkeypatch.setattr(log, "get_metadata_status", unreadable)
    line = METADATA_LINE_CORRUPT if damaged else METADATA_LINE_TRANSIENT
    monkeypatch.setattr(log, "metadata_line_state", lambda _key: line)
    owed = owed_tabs._owed_of(state)
    owed.unread = {"chat-2-b"}

    async def asked() -> int:
        owed_tabs.read_again_if_due(state, "chat-2-b")
        if look := owed.checking.get("chat-2-b"):
            await await_until(look, what="the look at the file")
        if task := owed.rereading.get("chat-2-b"):
            await await_until(task, what="the read behind the caller")
        return len(reads)

    assert [await asked() for _ in range(3)] == [1, 1, 1]
    with open(log._path(transcript), "ab") as file:
        file.write(b"\n")
    assert [await asked() for _ in range(3)] == [2, 2, 2]
    clock.advance(owed_tabs.REREAD_PAUSE_SECONDS)
    assert [await asked() for _ in range(3)] == ([2, 2, 2] if damaged else [3, 3, 3])
    owed_tabs.let_go(state, "chat-2-b")
    with open(log._path(transcript), "ab") as file:
        file.write(b"\n")
    assert await asked() == (2 if damaged else 3)


@pytest.mark.asyncio
async def test_a_look_at_the_file_that_fails_is_a_read_that_failed(tmp_path, monkeypatch, caplog):
    _home(tmp_path, monkeypatch)
    state = _make_state(tmp_path / "sessions")  # no restore runs: it has ended
    clock = ManualClock()
    clock.install(monkeypatch, owed_tabs)
    owed = owed_tabs._owed_of(state)
    owed.unread = {"chat-2-b"}
    owed.tried["chat-2-b"] = (None, math.inf)
    looks: list[str] = []

    def broken(transcript):
        looks.append(transcript)
        raise RuntimeError("no look")

    async def asked() -> int:
        owed_tabs.read_again_if_due(state, "chat-2-b")
        for tasks in (owed.checking, owed.rereading):
            if task := tasks.get("chat-2-b"):
                await await_until(task, what="the work behind the caller")
        return len(looks)

    with monkeypatch.context() as patched:
        patched.setattr(state.conversation_log, "file_identity", broken)
        assert [await asked() for _ in range(3)] == [1, 1, 1]
        assert caplog.text.count("was not looked at") == 1
    clock.advance(owed_tabs.REREAD_PAUSE_SECONDS)
    await asked()
    assert owed_tabs._built(state, "chat-2-b") and not owed_tabs.unread(state, "chat-2-b")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "delete"])
async def test_a_wait_that_runs_out_is_loading(tmp_path, monkeypatch, method):
    for name in ("OPEN_WAIT_SECONDS", "CHANGE_WAIT_SECONDS"):
        monkeypatch.setattr(owed_tabs, name, 0)
    state = _home(tmp_path, monkeypatch)
    async with _client(state) as client:
        # Before the registry has been read any key may be a saved tab.
        assert await _answer(await getattr(client, method)("/api/chat/slots/x")) == LOADING
        boot_tabs.kick(state)
        assert await boot_tabs.boot_tabs_of(state, 60) is not None
        assert await _answer(await getattr(client, method)("/api/chat/slots/chat-2-b")) == LOADING
        assert (await getattr(client, method)("/api/chat/slots/x")).status == 404


@pytest.mark.asyncio
async def test_an_app_gets_the_uniform_404_at_once(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None
    async with _client(state, app="some-app") as client:
        for request in (
            client.get("/api/chat/slots/chat-2-b"),
            client.delete("/api/chat/slots/chat-2-b"),
        ):
            answer = await _answer(await finished(request, "the app's request"))
            assert answer == (404, "slot_not_found")
    assert state.restore_front_keys == []


@pytest.mark.asyncio
async def test_a_bulk_change_waits_for_the_whole_restore(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    async with _client(state) as client:
        cleanup = asyncio.create_task(
            client.post("/api/chat/slots/cleanup", json={"dry_run": True})
        )
        await until_parked(owed_tabs._owed_of(state).ended)
        assert not cleanup.done()
        owed_tabs.end(state)
        assert (await await_until(cleanup, what="the cleanup")).status == 200


@pytest.mark.asyncio
async def test_a_bulk_change_that_waits_too_long_is_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    async with _client(_home(tmp_path, monkeypatch)) as client:
        answer = await _answer(await client.post("/api/chat/slots/cleanup", json={}))
    assert answer == LOADING


@pytest.mark.asyncio
async def test_a_read_that_names_its_chat_in_the_query_waits_for_it(tmp_path, monkeypatch):
    """The Files tab of a chat that is not back yet is not told there is no such chat."""
    from kiro_crew.dashboard.session_files import api_project_session_files

    state = _home(tmp_path, monkeypatch)
    client = _client(state)
    client.app.router.add_get("/api/project/session-files", api_project_session_files)
    async with (
        client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        files = asyncio.create_task(client.get("/api/project/session-files?slot=chat-4-d"))
        await _asked(state, "chat-4-d")
        assert not files.done()
        assert (await client.get("/api/project/session-files?slot=chat-0-none")).status == 404
        await restore.go()
        assert (await await_until(files, what="the read")).status == 200


@pytest.mark.asyncio
async def test_a_sign_in_that_is_not_the_owners_never_waits_on_a_read(tmp_path, monkeypatch):
    monkeypatch.setattr(owed_tabs, "OPEN_WAIT_SECONDS", 0)
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None
    who = {"user": "someone-else"}

    @web.middleware
    async def _signed_in(request, handler):
        request["user"] = who["user"]
        return await handler(request)

    async def _named(request):
        return web.json_response({"slot": request.query["slot"]})

    client = _client(state)
    client.app.middlewares.insert(1, _signed_in)
    client.app.router.add_get("/api/named", _named)
    async with client:
        for name in ("chat-2-b", "chat-0-none"):
            assert (await client.get(f"/api/named?slot={name}")).status == 200
        assert not owed_tabs.asked_for(state, "chat-2-b")
        # The owner's own read is held, and this one is over at once.
        who["user"] = "local-app"
        assert await _answer(await client.get("/api/named?slot=chat-2-b")) == LOADING


@pytest.mark.asyncio
async def test_a_bot_is_told_what_it_is_told_for_no_such_chat(tmp_path, monkeypatch):
    """Another answer would tell a Bot which of the person's saved chats exist. Its request
    waits for every chat, not for the one it names, and so builds none."""
    from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY

    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None

    @web.middleware
    async def _as_a_bot(request, handler):
        request["internal_auth"] = True
        request[MEMBER_CHAT_PRINCIPAL_KEY] = "member:ada"
        return await handler(request)

    client = _client(state)
    client.app.middlewares.insert(0, _as_a_bot)
    answers = {}
    async with client:
        for name in ("chat-2-b", "chat-0-none"):
            pin = client.patch(f"/api/chat/slots/{name}/pin", json={"pinned": True})
            reply = await finished(pin, "the Bot's request")
            answers[name] = (reply.status, await reply.json())
    assert answers["chat-2-b"] == answers["chat-0-none"]
    assert state.restore_front_keys == []
    assert not owed_tabs.asked_for(state, "chat-2-b")


# ── Messages and changes keep their order, and a Stop stops ──


def _said(state, name: str) -> list[str]:
    rows = state.conversation_log.read_messages(slot_transcript_key(name))
    return [row["content"] for row in rows if row.get("role") == "user"]


@pytest.mark.asyncio
async def test_a_message_stopped_while_it_waits_is_never_delivered(tmp_path, monkeypatch):
    monkeypatch.setattr(owed_tabs, "SEND_WAIT_SECONDS", FALLBACK_TIMEOUT_SECS)
    state = _home(tmp_path, monkeypatch)
    before = await asyncio.to_thread(_said, state, "chat-4-d")
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        send = asyncio.create_task(
            client.post("/api/chat?ws=1", json={"slot": "chat-4-d", "message": "do not run me"})
        )
        await _asked(state, "chat-4-d")
        line = owed_tabs._owed_of(state).lines["chat-4-d"]
        stop = asyncio.create_task(client.post("/api/chat/slots/chat-4-d/stop", json={}))
        await async_wait_until(lambda: line.stops == 1, describe=lambda: "no stop yet")
        await restore.go()
        assert await _answer(await await_until(send, what="the message")) == STOPPED
        assert (await await_until(stop, what="the stop")).status == 200
        assert state._slots["chat-4-d"].running is False
        assert [m["content"] for m in state._slots["chat-4-d"].messages] == ["hello"]
    assert await asyncio.to_thread(_said, state, "chat-4-d") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["regenerate", "rewind"])
async def test_what_would_start_a_turn_is_dropped_like_a_message(tmp_path, monkeypatch, path):
    state = _home(tmp_path, monkeypatch)
    async with (
        _client(state) as client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        turn = asyncio.create_task(client.post(f"/api/chat/slots/chat-4-d/{path}", json={}))
        await _asked(state, "chat-4-d")
        owed_tabs.stop(state, "chat-4-d")
        await restore.go()
        assert await _answer(await await_until(turn, what=path)) == STOPPED


@pytest.mark.asyncio
async def test_a_stopped_message_is_not_asked_again_when_the_time_runs_out(tmp_path, monkeypatch):
    """The line's end is ``loading`` for the change in it, which is then asked again."""
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    wait = owed_tabs.wait_in_line
    message = asyncio.create_task(wait(state, "chat-1-a", 60, message=True))
    change = asyncio.create_task(wait(state, "chat-1-a", 60))
    await _asked(state, "chat-1-a")
    owed_tabs.stop(state, "chat-1-a")
    owed_tabs.settle(state, "chat-1-a", owed_tabs.LOADING)
    answers = await await_until(asyncio.gather(message, change), what="the line")
    assert answers == [owed_tabs.STOPPED, owed_tabs.LOADING]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["side/stop", "pin", "title"])
async def test_only_the_chats_own_stop_drops_its_messages(tmp_path, monkeypatch, path):
    async def _any(_request):
        return web.json_response({"ok": True})

    state = _home(tmp_path, monkeypatch)
    waiting: list[bool] = []
    real = owed_tabs.wait_in_line

    async def _seen(*args, message=False):
        waiting.append(message)
        return await real(*args, message=message)

    monkeypatch.setattr(owed_tabs, "wait_in_line", _seen)
    client = _client(state)
    client.app.router.add_post("/api/chat/slots/{slot}/side/stop", _any)
    async with (
        client,
        _Restore(state, monkeypatch, parked_on=NAMES[0]) as restore,
    ):
        message = asyncio.create_task(owed_tabs.wait_in_line(state, "chat-4-d", 60, message=True))
        await _asked(state, "chat-4-d")
        method = client.post if path == "side/stop" else client.patch
        body = {"pin": {"pinned": True}, "title": {"title": "Mine"}}.get(path, {})
        other = asyncio.create_task(method(f"/api/chat/slots/chat-4-d/{path}", json=body))
        await async_wait_until(lambda: waiting == [True, False], describe=lambda: waiting)
        await restore.go()
        assert await await_until(message, what="the message") == owed_tabs.BUILT
        assert (await await_until(other, what=path)).status == 200


@pytest.mark.asyncio
async def test_what_waits_for_one_chat_is_refused_together(tmp_path, monkeypatch):
    """Else the second message is delivered while the first, refused, is still to come."""
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    first = asyncio.create_task(owed_tabs.wait_in_line(state, "chat-1-a", 60, message=True))
    await asyncio.sleep(0)
    line = owed_tabs._owed_of(state).lines["chat-1-a"]
    second = asyncio.create_task(owed_tabs.wait_in_line(state, "chat-1-a", 60, message=True))
    await asyncio.sleep(0)
    # The first one's time is up, and the tab lands before the second one looks.
    line.over = True
    with owed_tabs.building(state, "chat-1-a"):
        state.get_or_create_slot("chat-1-a")
    owed_tabs.settle(state, "chat-1-a")
    answers = await await_until(asyncio.gather(first, second), what="the messages")
    assert answers == [owed_tabs.LOADING] * 2
    # Asked again, each finds the chat there.
    assert await owed_tabs.wait_in_line(state, "chat-1-a", 60, message=True) == owed_tabs.BUILT


@pytest.mark.asyncio
async def test_a_later_message_shares_the_end_of_the_first_ones_wait(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    held = asyncio.create_task(owed_tabs.wait_in_line(state, "chat-1-a", 60))
    await asyncio.sleep(0)
    owed_tabs._owed_of(state).lines["chat-1-a"].until = 0.0
    later = owed_tabs.wait_in_line(state, "chat-1-a", FALLBACK_TIMEOUT_SECS, message=True)
    assert await finished(later, "the later message") == owed_tabs.LOADING
    # The next one starts a line of its own.
    assert "chat-1-a" not in owed_tabs._owed_of(state).lines
    with owed_tabs.building(state, "chat-1-a"):
        state.get_or_create_slot("chat-1-a")
    owed_tabs.settle(state, "chat-1-a")
    assert await await_until(held, what="the first") == owed_tabs.LOADING


# ── The waiters themselves ──


@pytest.mark.asyncio
async def test_a_waiter_that_leaves_does_not_stop_the_others(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    assert await owed_tabs.wait_for_tab(state, "chat-1-a", 0) == owed_tabs.LOADING
    gone = asyncio.create_task(owed_tabs.wait_for_tab(state, "chat-1-a", 60))
    stays = asyncio.create_task(owed_tabs.wait_for_tab(state, "chat-1-a", 60))
    await asyncio.sleep(0)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(gone, what="the waiter that leaves")
    _built_by_the_restore(state, "chat-1-a")
    owed_tabs.settle(state, "chat-1-a")
    assert await await_until(stays, what="the other waiter") == owed_tabs.BUILT


@pytest.mark.asyncio
async def test_a_waiter_finds_the_chat_as_the_restore_leaves_it(tmp_path, monkeypatch):
    """The slot exists before its kept approval mode is back; the waiter sees both."""
    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None
    held = asyncio.create_task(owed_tabs.wait_for_tab(state, "chat-2-b", 60))
    await _asked(state, "chat-2-b")
    seen: list[bool] = []

    async def _mode_given_back(key: str) -> None:
        for _turn in range(5):
            await asyncio.sleep(0)
        if key == "chat-2-b":
            seen.append(held.done())

    await chat_persistence.restore_open_slots_async(state, on_restored=_mode_given_back)
    assert await await_until(held, what="the waiter") == owed_tabs.BUILT
    assert seen == [False]


@pytest.mark.asyncio
async def test_the_end_of_the_restore_answers_every_waiter(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    waits = [asyncio.create_task(owed_tabs.wait_for_tab(state, name, 60)) for name in NAMES]
    await asyncio.sleep(0)
    _built_by_the_restore(state, "chat-1-a")
    state.restoring_open_slot_keys = frozenset()
    owed_tabs.end(state)
    answers = await await_until(asyncio.gather(*waits), what="the waiters")
    assert answers == [owed_tabs.BUILT, *[owed_tabs.LOADING] * 3]
    # Nothing is owed from here on: the handler answers for a missing chat.
    assert await owed_tabs.wait_for_tab(state, "chat-2-b", 60) == owed_tabs.ABSENT
    assert state.restore_front_keys == []


@pytest.mark.asyncio
async def test_the_startup_restore_ends_the_waits_when_it_raises(tmp_path, monkeypatch):
    from types import SimpleNamespace

    no_pause_between_tries(monkeypatch, tries=1)

    from kiro_crew.dashboard import server as srv

    state = _home(tmp_path, monkeypatch)
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None
    held = asyncio.create_task(owed_tabs.wait_for_all(state, 60))

    async def _raises(*_args, **_kwargs):
        raise RuntimeError("the restore broke")

    monkeypatch.setattr(srv.chat, "restore_open_slots_async", _raises)
    dashboard = SimpleNamespace(
        restore_window_minutes=30,
        restore_sessions=True,
        idle_slot_sweep_days=0,
        surface_channel_sessions=False,
    )
    with pytest.raises(RuntimeError):
        await srv._restore_dashboard_sessions(state, SimpleNamespace(dashboard=dashboard))
    assert await await_until(held, what="the waiter") is False
    assert await owed_tabs.wait_for_tab(state, "chat-2-b", 60) == owed_tabs.LOADING


# ── A chat focused before its tab is back ──


@pytest.mark.asyncio
async def test_a_focus_on_an_owed_tab_is_handled_once_it_is_built(tmp_path, monkeypatch):
    """The frame arrives before the slot, so the agent prefetch it arms would be lost."""
    state = _home(tmp_path, monkeypatch)
    state.restoring_open_slot_keys = frozenset(NAMES)
    state.owed_slot_keys_known.set()
    handled: list[tuple[object, bool]] = []

    at_once_of: list[bool] = []

    def _focused(st, key, prev, *, owner, at_once):
        handled.append((key, st.get_slot(key) is not None if key else False))
        at_once_of.append(at_once)
        return prev

    monkeypatch.setattr(ws_mod, "_handle_slot_focused", _focused)
    skills_read: list[tuple[object, bool]] = []
    monkeypatch.setattr(
        ws_mod,
        "read_skills_ahead",
        lambda st, key: skills_read.append((key, st.get_slot(key) is not None)),
    )

    @web.middleware
    async def _as_the_owner(request, handler):
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = state.owner_id or "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_as_the_owner])
    app["state"] = state
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", ws_mod.api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        sock = await client.ws_connect("/api/ws")
        # The look comes first and then the key, which leaves the start no wait once it is built.
        for key, typed in (("chat-2-b", False), ("chat-3-c", False), ("chat-3-c", True)):
            await sock.send_json({"type": "slot_focused", "slot": key, "typing": typed})
        await async_wait_until(lambda: len(handled) == 3, describe=lambda: handled)
        assert state.restore_front_keys == ["chat-3-c", "chat-2-b"]
        # Built in that order. Only the one still on screen is handled again, once.
        for key in ("chat-2-b", "chat-3-c"):
            _built_by_the_restore(state, key)
            owed_tabs.settle(state, key)
        await async_wait_until(lambda: len(handled) == 4, describe=lambda: handled)
        await sock.close()
    assert handled[:4] == [
        ("chat-2-b", False),
        ("chat-3-c", False),
        ("chat-3-c", False),
        ("chat-3-c", True),
    ]
    assert skills_read == handled[:4]
    assert at_once_of[:4] == [True, False, True, True]


# ── Older Sessions while the tabs come back ──


@pytest.mark.asyncio
async def test_a_tab_still_coming_back_is_not_an_older_session(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import _open_row_test

    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 2)
    state = _home(tmp_path, monkeypatch, closed=["chat-1-a"])
    stem = {name: f"dashboard_{name}" for name in NAMES}
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None

    # The closed newest tab takes no place, so the budget leaves out the last one.
    is_open = _open_row_test(state)
    assert [is_open(stem[name]) for name in NAMES] == [True, True, True, False]
    owed_tabs.ask(state, "chat-4-d")
    assert _open_row_test(state)(stem["chat-4-d"])

    assert await chat_persistence.restore_open_slots_async(state) == 3
    is_open = _open_row_test(state)
    assert [is_open(stem[name]) for name in NAMES] == [False, True, True, True]
    # Closed while the others still come back: an older session at once.
    state._slots.pop("chat-2-b")
    assert not _open_row_test(state)(stem["chat-2-b"])
