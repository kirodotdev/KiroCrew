"""The messages that wait in a chat: ``when_busy: "queue"`` of the send, and the list,
delete and run of ``/v1/crew/chats/{chat_id}/queue``.

``crew`` and its engine double are those of ``test_crew_api_chat_send``: a real dashboard
state, chat list, ``api_chat``, queue handlers and turn runner.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_chat_files import _Files
from test_crew_api_chat_send import KEY, _app, _Crew, _texts
from test_crew_api_chat_send_busy import TEXT, _Busy

from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import chat_delivery, chat_handlers, chat_persistence
from kiro_crew.dashboard import crew_api_chat_queue as queue
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.chat import restore_open_slots
from kiro_crew.dashboard.crew_api_chat_names import QUEUE_PATH, QUEUED_PATH, RUN_QUEUED_PATH
from kiro_crew.dashboard.handlers import files as uploads
from kiro_crew.dashboard.slot_queue_repository import RESTORED_BOOT_ACCEPTED_KEY, RESTORED_QUEUE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

WAIT = {"text": TEXT, "when_busy": "queue"}


def _routes(made: _Crew) -> Any:
    app = _app(made)
    app.router.add_get(QUEUE_PATH, queue.api_chat_queue)
    app.router.add_delete(QUEUED_PATH, queue.api_chat_queue_delete)
    app.router.add_post(RUN_QUEUED_PATH, queue.api_chat_queue_run)
    return app


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    made = _Crew(tmp_path)
    async with TestClient(TestServer(_routes(made))) as client:
        made.http = client
        try:
            yield made
        finally:
            for slot in made.state._slots.values():
                slot._queue.clear()
            if made.engine.held is not None:
                made.engine.held.set()
            await made.settle(*made.state._slots.values())


def _stops(made: _Crew) -> list[str]:
    """Let a run stop the running turn, as the agent's cooperative cancel does; the keys
    it stopped."""
    stopped: list[str] = []

    async def _stop(key: str, *, on_soft: Any = None, **_kwargs: Any) -> str:
        stopped.append(key)
        made.engine.stop_reason = "cancelled"
        made.engine.go.set()
        if on_soft is not None:
            done = on_soft()
            if asyncio.iscoroutine(done):
                await done
        return "soft"

    made.state.sessions.stop_turn = AsyncMock(side_effect=_stop)
    return stopped


async def _ask(
    made: _Crew,
    method: str,
    path: str,
    chat: str,
    message_id: str = "",
    status: int = 200,
    **kw: Any,
) -> dict[str, Any]:
    url = path.replace("{chat_id}", chat).replace("{message_id}", message_id)
    resp = await made.http.request(method, url, **kw)
    answer = await resp.json()
    assert resp.status == status, answer
    return answer


async def _list(made: _Crew, chat: str, **kw: Any) -> dict[str, Any]:
    return await _ask(made, "GET", QUEUE_PATH, chat, **kw)


async def _delete(made: _Crew, chat: str, message_id: str, **kw: Any) -> dict[str, Any]:
    return await _ask(made, "DELETE", QUEUED_PATH, chat, message_id, **kw)


async def _run(made: _Crew, chat: str, message_id: str, status: int = 202, **kw: Any) -> Any:
    return await _ask(made, "POST", RUN_QUEUED_PATH, chat, message_id, status, **kw)


def _ran(made: _Crew, text: str = TEXT) -> int:
    return sum(text in prompt for prompt in made.engine.prompts)


# ── when_busy ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["chat", "bot"])
@pytest.mark.parametrize("state", ["idle", "confirms", "cannot join", "approval", "question"])
async def test_a_message_that_asks_to_wait_never_touches_the_running_turn(
    crew, monkeypatch, kind, state
) -> None:
    busy = _Busy(crew, monkeypatch, kind, state)
    await busy.start()
    sent = await crew.post(crew.id_of(busy.slot), WAIT)
    if state == "idle":
        assert (sent["status"], sent["response_id"]) == ("started", busy.turns[0].response_id)
    else:
        assert (sent["status"], sent["response_id"]) == ("queued", None)
        assert not crew.engine.go.is_set() and _ran(crew) == 0
        assert busy.still_open is (True if state in ("approval", "question") else None)
        listed = await _list(crew, crew.id_of(busy.slot))
        assert [row["id"] for row in listed["data"]] == [sent["id"]]
    await busy.finish()
    assert crew.engine.steers == [] and busy.stops == 0
    assert _ran(crew) == 1 and _texts(busy.slot).count(TEXT) == 1
    assert [sent["id"] in turn.message_ids for turn in busy.turns][-1] is True


@pytest.mark.asyncio
async def test_steer_is_what_the_send_does_without_the_field(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    crew.takes_steers(slot)
    sent = await crew.post(chat, {"text": TEXT, "when_busy": "steer"})
    assert (sent["status"], sent["response_id"]) == ("steered", record.response_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["later", "", None, True, ["queue"], {"a": 1}])
async def test_any_other_choice_is_refused_and_nothing_is_sent(crew, value) -> None:
    slot, chat = crew.chat()
    refused = await crew.post(chat, {"text": TEXT, "when_busy": value}, status=400)
    assert refused["error"]["code"] == "invalid_request"
    assert not slot._queue and _texts(slot) == []


@pytest.mark.asyncio
async def test_a_message_cannot_wait_for_a_scheduled_run(crew, monkeypatch, tmp_path) -> None:
    kept = _Files(crew, tmp_path)
    monkeypatch.setattr(uploads, "_upload_dir", lambda: kept.uploads)
    slot, _chat = crew.chat()
    slot.linked_session_key = session = "cron:j1"
    held: list[str] = []
    slot._linked_session_busy = lambda key: key in held
    chat = crew.id_of(slot)
    first = await crew.post(chat, {"text": "first", "when_busy": "queue"}, headers=KEY)
    assert first["status"] == "started"
    await crew.settle(slot)
    held.append(session)
    # The kept answer of an accepted send is given again.
    again = await crew.post(chat, {"text": "first", "when_busy": "queue"}, headers=KEY)
    assert again == first
    body, key = {**WAIT, "files": [kept.add("a.txt")]}, {"Idempotency-Key": "refused-first"}
    for _ in range(2):
        refused = await crew.post(chat, body, headers=key, status=409)
        assert refused["error"]["code"] == "chat_busy" and refused["error"]["retry_after"] > 0
    assert not slot.running and not slot._queue and _texts(slot) == ["first"]
    assert kept.copies() == []
    held.clear()
    assert (await crew.post(chat, body, headers=key))["status"] == "started"
    await crew.settle(slot)
    held.append(session)
    # Without the field the send is what it was.
    assert (await crew.post(chat, {"text": "joins"}))["status"] == "started"
    await crew.settle(slot)
    # A turn of the chat's own empties the queue when it ends.
    await crew.running(slot)
    own = await crew.post(chat, {"text": "after it", "when_busy": "queue"})
    assert own["status"] == "queued"
    await crew.settle(slot)
    assert _ran(crew) == 1 and _ran(crew, "after it") == 1


# ── list ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_list_shows_this_apis_messages_and_only_counts_the_rest(crew) -> None:
    slot, chat = crew.chat()
    assert await _list(crew, chat) == {"object": "list", "data": [], "other_waiting": 0}
    await crew.running(slot)
    one = await crew.post(chat, {"text": "one", "when_busy": "queue"})
    resp = await crew.http.post(
        "/api/chat?ws=1",
        json={"message": "typed secret", "slot": slot.key, "meta": {"sendId": "s-1"}},
    )
    assert resp.status == 200
    slot.queue_append("a report", kind="system")
    two = await crew.post(chat, {"text": "two", "when_busy": "queue"})
    listed = await _list(crew, chat)
    assert listed == {
        "object": "list",
        "data": [
            {
                "object": "chat.queued_message",
                "id": sent["id"],
                "text": text,
                "held": False,
                "deletable": True,
            }
            for sent, text in ((one, "one"), (two, "two"))
        ],
        "other_waiting": 2,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [False, True])
async def test_the_list_names_an_attached_file_and_never_its_path(
    crew, monkeypatch, tmp_path_factory, restarted
) -> None:
    folder = "/srv/my home/uploads/" + "b" * 32
    text = (
        f"![image](<{folder}_shot.png>)\n\nlook\n"
        f"[attached_file 1] {folder}_my notes.txt\n[attached_file 2] {folder}_b.txt"
    )
    meta = {"files": [f"{folder}_my notes.txt", f"{folder}_b.txt"]}
    if restarted:
        left = tmp_path_factory.mktemp("left") / "data"
        slot, chat, _id = await _restarted(crew, monkeypatch, left, text, meta)
    else:
        slot, chat = crew.chat()
        await crew.running(slot)
        await crew.post(chat, {"text": text, "when_busy": "queue"})
        slot._queue[0]["meta"].update(meta)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        (row,) = (await _list(crew, chat))["data"]
    assert row["text"] == "Image: shot.png\n\nlook\nFile: my notes.txt\nFile: b.txt"
    # The agent still gets the files by their paths.
    assert slot._queue[0]["content"] == text


@pytest.mark.asyncio
@pytest.mark.parametrize("act", ["run", "delete"])
async def test_a_waiting_message_with_an_uploaded_file(crew, monkeypatch, tmp_path, act) -> None:
    kept = _Files(crew, tmp_path)
    monkeypatch.setattr(uploads, "_upload_dir", lambda: kept.uploads)
    stopped = _stops(crew)
    slot, chat = crew.chat()
    await crew.running(slot)
    body = {"text": "look", "when_busy": "queue", "files": [kept.add("my notes.txt")]}
    sent = await crew.post(chat, body)
    assert sent["status"] == "queued" and not stopped
    (row,) = (await _list(crew, chat))["data"]
    assert row["text"].startswith("look") and "my_notes.txt" in row["text"]
    assert str(kept.uploads) not in json.dumps(row)
    (copy,) = kept.copies()
    if act == "delete":
        await _delete(crew, chat, sent["id"])
        await crew.settle(slot)
        assert not slot._queue and not any(str(copy) in p for p in crew.engine.prompts)
    else:
        await _run(crew, chat, sent["id"])
        await async_wait_until(lambda: any(str(copy) in p for p in crew.engine.prompts))


@pytest.mark.asyncio
async def test_a_chat_that_is_still_coming_back_is_503_never_404(
    crew, monkeypatch, tmp_path_factory
) -> None:
    left = tmp_path_factory.mktemp("left") / "data"
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    await asyncio.to_thread(crew.state._flush_dirty_slots)
    crew.leave(left)
    crew.restart(left, monkeypatch)
    crew.state.begin_slot_list_rebuild()
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        for call in (
            _list(crew, chat, status=503),
            _delete(crew, chat, sent["id"], status=503),
            _run(crew, chat, sent["id"], status=503),
        ):
            assert (await call)["error"]["code"] == "instance_unavailable"
    owed_tabs.end(crew.state)


# ── delete ───────────────────────────────────────────────────────────────────


def _clock(monkeypatch: Any) -> list[float]:
    """The clock of a removal's save deadline, which stands still until the test moves it."""
    now = [0.0]
    monkeypatch.setattr(queue, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _saved_waiting(made: _Crew, slot: Any) -> list[Any]:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    log = made.state.conversation_log
    return log.get_metadata(slot_history_key(slot)).get("queued_prompts") or []


@pytest.mark.asyncio
async def test_a_message_taken_back_never_runs(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    kept = await crew.post(chat, {"text": "stays", "when_busy": "queue"})
    assert len(_saved_waiting(crew, slot)) == 2
    assert await _delete(crew, chat, sent["id"]) == {
        "object": "chat.queued_message",
        "id": sent["id"],
        "deleted": True,
    }
    assert [entry["meta"]["sendId"] for entry in _saved_waiting(crew, slot)] == [kept["id"]]
    again = await _delete(crew, chat, sent["id"], status=404)
    assert again["error"]["code"] == "message_not_waiting"
    await crew.settle(slot)
    assert _ran(crew) == 0 and _ran(crew, "stays") == 1 and TEXT not in _texts(slot)


@pytest.mark.asyncio
async def test_a_removal_waits_for_the_messages_first_save(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    _clock(monkeypatch)
    flush = crew.state.flush_slot_now
    started, land = threading.Event(), threading.Event()

    def _held_first(*args: Any) -> Any:
        if not started.is_set():
            started.set()
            assert land.wait(30)
        return flush(*args)

    monkeypatch.setattr(crew.state, "flush_slot_now", _held_first)
    # Appended here, not sent: a send saves a second time itself.
    message_id = "msg_" + "1" * 32
    slot.queue_append(TEXT, meta={"sendId": message_id})
    chat_delivery.start_queue_persist(crew.state, slot)
    await async_wait_until(started.is_set)
    removal = asyncio.create_task(_delete(crew, chat, message_id))
    await asyncio.wait({removal}, timeout=1)  # flake-ok: a window for a wrong early 200
    early = removal.done()
    land.set()
    await removal
    await async_wait_until(lambda: not slot._queue_persist_inflight)
    assert not early and _saved_waiting(crew, slot) == []


@pytest.mark.asyncio
async def test_a_removal_that_is_not_saved_is_said(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    monkeypatch.setattr(queue, "STORE_WAIT_SECS", 0.1)  # flake-ok: no save ever succeeds
    monkeypatch.setattr(crew.state, "flush_slot_now", lambda _slot: False)
    refused = await _delete(crew, chat, sent["id"], status=503)
    assert refused["error"]["code"] == "instance_unavailable"
    assert not slot._queue


@pytest.mark.asyncio
@pytest.mark.parametrize("reads_again", [True, False])
async def test_a_file_that_cannot_be_read_confirms_no_removal(
    crew, monkeypatch, reads_again
) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    now = _clock(monkeypatch)
    log = crew.state.conversation_log
    real, flush = log.get_metadata_status, crew.state.flush_slot_now
    unreadable: list[str] = []
    saving: list[bool] = []

    def _flush(*args: Any) -> bool:
        saving.append(flush(*args))
        return True

    def _status(key: str) -> tuple[dict[str, Any], bool]:
        if not saving or (reads_again and unreadable):
            return real(key)
        unreadable.append(key)
        if not reads_again:
            now[0] += queue.STORE_WAIT_SECS  # the deadline passes with this read
        return {}, False

    monkeypatch.setattr(crew.state, "flush_slot_now", _flush)
    monkeypatch.setattr(log, "get_metadata_status", _status)
    monkeypatch.setattr(log, "get_metadata", lambda key: _status(key)[0])
    if reads_again:
        await _delete(crew, chat, sent["id"])
        assert len(saving) > 1
    else:
        refused = await _delete(crew, chat, sent["id"], status=503)
        assert refused["error"]["code"] == "instance_unavailable"
    assert unreadable and not slot._queue


@pytest.mark.asyncio
async def test_a_message_taken_back_while_it_is_run_stays(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    asked = asyncio.Event()

    async def _slow(_key: str, **_kwargs: Any) -> str:
        # The stop is taken, and the turn has not ended yet.
        asked.set()
        return "soft"

    crew.state.sessions.stop_turn = AsyncMock(side_effect=_slow)
    run = asyncio.create_task(_run(crew, chat, sent["id"]))
    await await_until(asyncio.ensure_future(asked.wait()), what="the stop")
    assert (await _list(crew, chat))["data"][0]["deletable"] is False
    refused = await _delete(crew, chat, sent["id"], status=409)
    assert refused["error"]["code"] == "chat_busy" and refused["error"]["retry_after"] > 0
    assert len(slot._queue) == 1
    crew.engine.go.set()
    ran = await await_until(run, what="the run")
    assert ran["status"] == "started" and ran["response_id"].startswith("resp_")
    await crew.settle(slot)
    assert _ran(crew) == 1


@pytest.mark.asyncio
async def test_a_message_whose_run_was_refused_can_be_taken_back(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    slot._stop_state = "soft_pending"
    await _run(crew, chat, sent["id"], status=409)
    slot._stop_state = "idle"
    assert (await _list(crew, chat))["data"][0]["deletable"] is True
    await _delete(crew, chat, sent["id"])
    assert not slot._queue


@pytest.mark.asyncio
async def test_a_message_a_bots_chat_already_shows_stays(crew, monkeypatch) -> None:
    busy = _Busy(crew, monkeypatch, "bot", "approval")
    await busy.start()
    chat = crew.id_of(busy.slot)
    sent = await crew.post(chat, {"text": TEXT})
    assert sent["status"] == "queued"
    assert (await _list(crew, chat))["data"][0]["deletable"] is False
    refused = await _delete(crew, chat, sent["id"], status=409)
    assert refused["error"]["code"] == "message_already_in_chat"
    await busy.finish()
    assert _ran(crew) == 1


@pytest.mark.asyncio
async def test_what_this_api_did_not_send_cannot_be_named(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    slot.queue_append("a report", kind="system")
    stopped = _stops(crew)
    for named in (slot._queue[0]["id"], "msg_" + "0" * 32):
        assert (await _delete(crew, chat, named, status=404))["error"][
            "code"
        ] == "message_not_waiting"
        assert (await _run(crew, chat, named, status=404))["error"]["code"] == "message_not_waiting"
    assert len(slot._queue) == 1 and stopped == [] and slot._stop_state == "idle"


# ── run ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("waits_on", ["nothing", "approval"])
async def test_a_run_stops_the_turn_and_starts_the_message(crew, waits_on) -> None:
    slot, chat = crew.chat()
    first = await crew.running(slot)
    asked = None
    if waits_on == "approval":
        asked = slot._approval_futures["r1"] = asyncio.get_running_loop().create_future()
    await crew.post(chat, {"text": "earlier", "when_busy": "queue"})
    sent = await crew.post(chat, WAIT)
    stopped = _stops(crew)
    held = asyncio.Event()
    real = crew.state.sessions.stop_turn.side_effect

    async def _then_hold(*args: Any, **kwargs: Any) -> str:
        crew.engine.held = held
        return await real(*args, **kwargs)

    crew.state.sessions.stop_turn.side_effect = _then_hold
    ran = await _run(crew, chat, sent["id"])
    now = stream.running(crew.state, slot.key)
    assert now is not None and now is not first and sent["id"] in now.message_ids
    assert ran == {
        "object": "chat.message",
        "id": sent["id"],
        "chat": chat,
        "status": "started",
        "response_id": now.response_id,
    }
    assert len(stopped) == 1 and (asked is None or asked.done())
    held.set()
    await crew.settle(slot)
    assert _ran(crew) == 1 and _ran(crew, "earlier") == 1
    assert not stream.book(crew.state).takers


@pytest.mark.asyncio
async def test_a_run_declines_while_the_chat_compacts_or_stops(crew, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_api import turn_stop

    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    stopped = _stops(crew)
    slot._stop_state = "soft_pending"
    refused = await _run(crew, chat, sent["id"], status=409)
    assert refused["error"]["code"] == "chat_busy" and refused["error"]["retry_after"] > 0
    slot._stop_state = "idle"
    rows = len(slot.messages)
    for module in (chat_handlers, turn_stop):
        monkeypatch.setattr(module, "_compaction_in_flight", lambda *_a: True)
    refused = await _run(crew, chat, sent["id"], status=409)
    assert refused["error"]["code"] == "chat_busy"
    assert stopped == [] and len(slot.messages) == rows and len(slot._queue) == 1


@pytest.mark.asyncio
async def test_a_run_declines_during_a_typed_compact(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    stopped = _stops(crew)
    slot._compact_command_turn = True
    rows = len(slot.messages)
    refused = await _run(crew, chat, sent["id"], status=409)
    assert refused["error"]["code"] == "chat_busy" and refused["error"]["retry_after"] > 0
    assert stopped == [] and len(slot.messages) == rows and len(slot._queue) == 1
    assert slot.running and slot._stop_state == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["[]", '{"a": 1}', "nope"])
async def test_a_run_takes_no_fields(crew, body) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    kw = {"data": body, "headers": {"Content-Type": "application/json"}}
    refused = await _run(crew, chat, sent["id"], status=400, **kw)
    assert refused["error"]["code"] == "invalid_request" and len(slot._queue) == 1


@pytest.mark.asyncio
async def test_a_repeated_run_with_one_key_stops_one_turn(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    stopped = _stops(crew)
    first = await _run(crew, chat, sent["id"], headers=KEY)
    assert await _run(crew, chat, sent["id"], headers=KEY) == first
    unkeyed = await _run(crew, chat, sent["id"], status=404)
    assert unkeyed["error"]["code"] == "message_not_waiting"
    assert len(stopped) == 1 and _ran(crew) == 1


# ── at the same time ─────────────────────────────────────────────────────────


async def _raw(made: _Crew, method: str, path: str, chat: str, message_id: str) -> int:
    url = path.replace("{chat_id}", chat).replace("{message_id}", message_id)
    async with made.http.request(method, url) as resp:
        await resp.read()
        return resp.status


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["delete", "run"])
async def test_a_delete_and_a_run_at_once_do_one_of_the_two(crew, first) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    stopped = _stops(crew)
    calls = [("DELETE", QUEUED_PATH), ("POST", RUN_QUEUED_PATH)]
    if first == "run":
        calls.reverse()
    got = await asyncio.gather(*(_raw(crew, m, p, chat, sent["id"]) for m, p in calls))
    answers = dict(zip((m for m, _ in calls), got))
    await crew.settle(slot)
    deleted = answers["DELETE"] == 200
    assert _ran(crew) == (0 if deleted else 1)
    if deleted:
        assert answers["POST"] == 404 and stopped == []
    else:
        assert answers["DELETE"] in (404, 409) and answers["POST"] == 202


@pytest.mark.asyncio
async def test_two_runs_at_once_run_it_once(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    _stops(crew)
    got = await asyncio.gather(
        *(_raw(crew, "POST", RUN_QUEUED_PATH, chat, sent["id"]) for _ in range(2))
    )
    await crew.settle(slot)
    assert 202 in got and set(got) <= {202, 404, 409} and _ran(crew) == 1


@pytest.mark.asyncio
async def test_a_delete_as_the_turn_ends_removes_it_or_leaves_it_to_run(crew) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    crew.engine.go.set()
    status = await _raw(crew, "DELETE", QUEUED_PATH, chat, sent["id"])
    await crew.settle(slot)
    assert (status, _ran(crew)) in ((200, 0), (404, 1))


# ── after a restart, and a Shared Crew's waiting message ─────────────────────


async def _restarted(
    made: _Crew, monkeypatch: Any, left: Any, text: str = TEXT, meta: Any = None
) -> tuple[Any, str, str]:
    """A gateway that stopped with one message waiting, started again."""
    slot, chat = made.chat()
    await made.running(slot)
    sent = await made.post(chat, {**WAIT, "text": text})
    if meta:
        slot._queue[0]["meta"].update(meta)
        assert await asyncio.to_thread(made.state.flush_slot_now, slot)
    made.leave(left)
    slot._queue.clear()
    await made.settle(slot)
    made.restart(left, monkeypatch)
    (config_dir() / "open_slots.json").write_text(json.dumps({"keys": [slot.key], "ts": 0.0}))
    assert await asyncio.to_thread(restore_open_slots, made.state) == 1
    return made.state._slots[slot.key], chat, sent["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["run", "delete"])
async def test_a_message_that_waited_at_a_restart_is_the_owners_to_run(
    crew, monkeypatch, tmp_path_factory, then
) -> None:
    left = tmp_path_factory.mktemp("left") / "data"
    slot, chat, message_id = await _restarted(crew, monkeypatch, left)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        row = (await _list(crew, chat))["data"][0]
        assert (row["id"], row["text"], row["held"]) == (message_id, TEXT, True)
        # Another turn comes and goes, and it stays.
        crew.engine.go.clear()
        await crew.running(slot)
        crew.engine.go.set()
        await async_wait_until(lambda: not slot.running)
        assert _ran(crew) == 0 and len(slot._queue) == 1
        if then == "run":
            ran = await _run(crew, chat, message_id)
            assert ran["status"] == "started" and ran["response_id"].startswith("resp_")
            await crew.settle(slot)
            assert _ran(crew) == 1
        else:
            await _delete(crew, chat, message_id)
            assert _saved_waiting(crew, slot) == []
            await crew.settle(slot)
            assert _ran(crew) == 0


@pytest.mark.asyncio
async def test_a_held_message_run_during_a_turn_starts_after_it(
    crew, monkeypatch, tmp_path_factory
) -> None:
    left = tmp_path_factory.mktemp("left") / "data"
    slot, chat, message_id = await _restarted(crew, monkeypatch, left)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        await crew.running(slot)
        stopped = _stops(crew)
        ran = await _run(crew, chat, message_id)
        assert ran["status"] == "started" and len(stopped) == 1
        await crew.settle(slot)
        assert _ran(crew) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ask", ["list", "delete", "run"])
async def test_a_restored_chats_rows_are_read_off_the_event_loop(
    crew, monkeypatch, tmp_path_factory, ask
) -> None:
    left = tmp_path_factory.mktemp("left") / "data"
    # As a second restart leaves a chat past the start's eager loads: its rows are read at
    # first need.
    monkeypatch.setattr(chat_persistence, "EAGER_WINDOW_RESTORES", 0)
    monkeypatch.setattr(chat_persistence, "_window_can_wait", lambda _meta: True)
    slot, chat, message_id = await _restarted(crew, monkeypatch, left)
    assert slot.window_pending
    on_loop: list[bool] = []
    read = chat_persistence._PendingWindow.read

    def _read(*args: Any) -> Any:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return read(*args)

    monkeypatch.setattr(chat_persistence._PendingWindow, "read", _read)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        if ask == "list":
            assert (await _list(crew, chat))["data"][0]["id"] == message_id
        elif ask == "delete":
            await _delete(crew, chat, message_id)
        else:
            await _run(crew, chat, message_id)
        await crew.settle(*([] if ask == "list" else [slot]))
    assert on_loop and not any(on_loop)


@pytest.mark.asyncio
async def test_a_message_that_waits_for_a_seat_can_be_taken_back(crew) -> None:
    """A Shared Crew's parked message starts by itself after a restart, so its removal
    must be in the file."""
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    slot._queue[0][RESTORED_QUEUE_KEY] = slot._queue[0][RESTORED_BOOT_ACCEPTED_KEY] = True
    assert (await _list(crew, chat))["data"][0]["held"] is False
    await _delete(crew, chat, sent["id"])
    assert _saved_waiting(crew, slot) == []
    await crew.settle(slot)
    assert _ran(crew) == 0


# ── who ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [{"X-Test-Grant": "g1"}, {"X-Test-User": "U_TEAMMATE"}])
async def test_only_the_machine_owner_is_served(crew, who) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    for refused in (
        await _list(crew, chat, status=403, headers=who),
        await _delete(crew, chat, sent["id"], status=403, headers=who),
        await _run(crew, chat, sent["id"], status=403, headers=who),
    ):
        assert refused["error"]["code"] == "owner_only"
    assert len(slot._queue) == 1


@pytest.mark.asyncio
async def test_a_chat_the_list_does_not_show_is_not_found(crew) -> None:
    slot, _chat = crew.chat()
    await crew.running(slot)
    unknown = "chat_" + "0" * 32
    for refused in (
        await _list(crew, unknown, status=404),
        await _delete(crew, unknown, "msg_x", status=404),
        await _run(crew, unknown, "msg_x", status=404),
    ):
        assert refused["error"]["code"] == "not_found"
    await await_until(asyncio.ensure_future(crew.settle(slot)))


# ── the answer is what was true when the gateway looked ─────────────────────


@pytest.mark.usefixtures("no_disk_sync")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("time", "end", "status"),
    [
        ("during the last save", "a turn opens", "started"),
        ("during the last save", "the run fails before its turn", "no_turn"),
        ("after the look", "a turn opens", "queued"),
    ],
)
async def test_a_message_that_asks_to_wait_is_answered_as_the_chat_shows_it(
    crew, monkeypatch, tmp_path_factory, time, end, status
) -> None:
    from test_crew_api_chat_send_moment import _Moment

    from kiro_crew.dashboard import chat_runner

    slot, chat = crew.chat()
    await crew.running(slot)
    if end == "the run fails before its turn":

        async def _broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("broken")

        monkeypatch.setattr(chat_runner, "_refresh_genuine_turn_allowances", _broken)
    moment = _Moment(crew, slot, monkeypatch, time, end, tmp_path_factory.mktemp("left"))
    sent = await crew.post(chat, WAIT, headers=KEY)
    await await_until(asyncio.ensure_future(moment.happened.wait()), what="the moment")
    named = [t.response_id for t in moment.turns if sent["id"] in t.message_ids]
    assert (sent["status"], sent["response_id"]) == (
        status,
        named[0] if status == "started" else None,
    )
    # The kept answer is that same answer.
    assert await crew.post(chat, WAIT, headers=KEY) == sent
    await crew.settle(slot)
    assert _texts(slot).count(TEXT) == 1


@pytest.mark.asyncio
async def test_a_run_whose_message_opens_no_turn_says_so(crew, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_runner

    slot, chat = crew.chat()
    await crew.running(slot)
    sent = await crew.post(chat, WAIT)
    _stops(crew)

    async def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(chat_runner, "_refresh_genuine_turn_allowances", _broken)
    ran = await _run(crew, chat, sent["id"])
    # Its run failed before a turn started: no turn will open for it.
    assert (ran["status"], ran["response_id"]) == ("no_turn", None)
    await crew.settle(slot)
    assert _ran(crew) == 0 and not slot._queue
