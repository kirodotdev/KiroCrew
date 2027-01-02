"""``POST /v1/crew/chats/{chat_id}/messages``: the answer tells what was true when the
gateway looked, right after the last save, and a retry with the key gives that answer again.

A busy chat queues the message. A row of :data:`TABLE` names the moment the message leaves
the queue (or the chat closes, or the gateway stops) and how that ends; the cell is the
answer and the answer a retry with the same key gets. ``crew`` and its engine double are
those of ``test_crew_api_chat_send``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_chat_send import KEY, _app, _Saves, _texts, crew  # noqa: F401 - the fixture

from kiro_crew.dashboard import chat_delivery, chat_runner
from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

BEFORE_FIRST = "before the first save"
DURING_FIRST = "during the first save"
DURING_LAST = "during the last save"
AFTER_LOOK = "after the look"

OPENS = "a turn opens"
UNREADABLE = "the prompt file cannot be read"
FAILS = "the run fails before its turn"
TAKEN_OUT = "the owner takes it out"
CLOSED = "the chat closes"
STOPS = "the gateway stops"

#: A retry gives the kept answer again.
SAME = "same"


@dataclass(frozen=True)
class _Cell:
    #: The first answer's HTTP status and its ``status`` or error code.
    http: int
    status: str
    #: What a retry with the key gets: :data:`SAME`, or the code or status it answers.
    retry: str


_QUEUED = _Cell(202, "queued", SAME)
_GONE_503 = _Cell(503, "instance_unavailable", "idempotency_result_gone")
_GONE_404 = _Cell(404, "not_found", "idempotency_result_gone")

TABLE = {
    (BEFORE_FIRST, OPENS): _Cell(202, "started", SAME),
    (DURING_FIRST, OPENS): _Cell(202, "started", SAME),
    (DURING_LAST, OPENS): _Cell(202, "started", SAME),
    (AFTER_LOOK, OPENS): _QUEUED,
    (BEFORE_FIRST, UNREADABLE): _Cell(202, "accepted", SAME),
    (DURING_FIRST, UNREADABLE): _Cell(202, "accepted", SAME),
    (DURING_LAST, UNREADABLE): _Cell(202, "accepted", SAME),
    (AFTER_LOOK, UNREADABLE): _QUEUED,
    (BEFORE_FIRST, FAILS): _Cell(202, "no_turn", SAME),
    (DURING_FIRST, FAILS): _Cell(202, "no_turn", SAME),
    (DURING_LAST, FAILS): _Cell(202, "no_turn", SAME),
    (AFTER_LOOK, FAILS): _QUEUED,
    (BEFORE_FIRST, TAKEN_OUT): _GONE_503,
    (DURING_FIRST, TAKEN_OUT): _GONE_503,
    (DURING_LAST, TAKEN_OUT): _GONE_503,
    (AFTER_LOOK, TAKEN_OUT): _QUEUED,
    (BEFORE_FIRST, CLOSED): _GONE_404,
    (DURING_FIRST, CLOSED): _GONE_404,
    # The save that ends holds the message, and the chat is not looked up again.
    (DURING_LAST, CLOSED): _QUEUED,
    (AFTER_LOOK, CLOSED): _QUEUED,
    # The answer of the gateway that stops never reaches the caller: the retry, on what it
    # left, is what counts.
    (BEFORE_FIRST, STOPS): _Cell(202, "queued", "idempotency_result_gone"),
    (DURING_FIRST, STOPS): _Cell(202, "queued", "accepted"),
    (DURING_LAST, STOPS): _Cell(202, "queued", "accepted"),
    (AFTER_LOOK, STOPS): _Cell(202, "queued", "accepted"),
}

#: Which call of ``_stored`` a time falls in.
_SAVE_OF = {DURING_FIRST: 1, DURING_LAST: 2}


def _rows(slot: Any, message_id: str) -> int:
    return sum(m["role"] == "user" and send._names(m, message_id) for m in slot.messages)


class _Moment:
    """Makes *end* happen at *time* of one send to *slot*, once."""

    def __init__(
        self, made: Any, slot: Any, monkeypatch: pytest.MonkeyPatch, time: str, end: str, copy: Path
    ) -> None:
        self.crew, self.slot, self.time, self.end, self.copy = made, slot, time, end, copy
        self.loop = asyncio.get_running_loop()
        self.ids: list[str] = []
        self.turns: list[stream._Turn] = []
        self.saving = 0
        self.started = False
        self.happened = asyncio.Event()
        real_stored, real_flush = send._stored, made.state.flush_slot_now
        store = made.http.app[idem.STORE_KEY]
        real_save, real_open = store.save, stream.open_turn

        def _open(app_state: Any, found: Any, *args: Any) -> None:
            real_open(app_state, found, *args)
            record = stream.running(app_state, found.key)
            assert record is not None
            self.turns.append(record)

        async def _stored(target: Any, message_id: str) -> bool:
            self.ids.append(message_id)
            n = len(self.ids)
            # After the look both saves must hold the message: only an earlier take-out's
            # save, which never holds it, gets the short deadline.
            if end == TAKEN_OUT and time != AFTER_LOOK and n == _SAVE_OF.get(time, 1):
                monkeypatch.setattr(send, "STORE_WAIT_SECS", 0.3)  # flake-ok: no save holds it
            if time == BEFORE_FIRST and n == 1:
                await self._happen()
            self.saving = n
            try:
                return await real_stored(target, message_id)
            finally:
                self.saving = 0

        def _flush(saved: Any) -> bool:
            if saved is not slot or self.started or self.saving != _SAVE_OF.get(time):
                return real_flush(saved)
            self.started = True
            if end == STOPS:
                done = real_flush(saved)
                self._from_thread()
                return done
            self._from_thread()
            return real_flush(saved)

        def _save(caller: str, key: str, record: dict[str, Any]) -> None:
            if time == AFTER_LOOK and record["kind"] != idem.UNFINISHED and not self.started:
                self.started = True
                self._from_thread()
            real_save(caller, key, record)

        monkeypatch.setattr(stream, "open_turn", _open)
        monkeypatch.setattr(send, "_stored", _stored)
        monkeypatch.setattr(made.state, "flush_slot_now", _flush)
        monkeypatch.setattr(store, "save", _save)
        # The dashboard path's own save of the queue is started and not awaited: left out,
        # only this route's saves write the chat, at the moments the table names.
        monkeypatch.setattr(chat_delivery, "start_queue_persist", lambda *_args: None)

    def _from_thread(self) -> None:
        """Run :meth:`_happen` on the loop from a save's thread, and wait for its end."""
        done = threading.Event()

        def _start() -> None:
            task = asyncio.ensure_future(self._happen())
            task.add_done_callback(lambda _task: done.set())

        self.loop.call_soon_threadsafe(_start)
        assert done.wait(default_timeout())

    async def _happen(self) -> None:
        mid, slot, made = self.ids[0], self.slot, self.crew
        if self.end == OPENS:
            made.engine.go.set()
            await async_wait_until(lambda: any(mid in t.message_ids for t in self.turns))
        elif self.end == UNREADABLE:
            made.engine.go.set()
            await async_wait_until(
                lambda: _rows(slot, mid) == 1 and not slot.running and not slot._queue
            )
        elif self.end == FAILS:
            made.engine.go.set()
            await async_wait_until(lambda: send._settled_without_a_turn(slot, mid))
        elif self.end == TAKEN_OUT:
            entry = next(e for e in slot._queue if send._names(e, mid))
            assert slot.queue_remove_by_id(entry["id"]) is not None
        elif self.end == CLOSED:
            del made.state._slots[slot.key]
        else:
            made.leave(self.copy)
        self.happened.set()


def _code(answer: dict[str, Any]) -> str:
    return answer["error"]["code"] if "error" in answer else answer["status"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("time", "end"), TABLE, ids=lambda value: value.replace(" ", "-"))
async def test_the_answer_is_what_was_true_when_the_gateway_looked(
    crew, monkeypatch, tmp_path_factory, time, end  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    cell = TABLE[time, end]
    text = "hello"
    if end == UNREADABLE:
        project = crew.tmp_path / "project"
        prompts = project / ".kiro" / "prompts"
        prompts.mkdir(parents=True)
        (prompts / "greet.md").write_bytes("say hello".encode("utf-16"))
        slot.project = str(project)
        text = "@greet"
    await crew.running(slot)
    if end == FAILS:

        async def _broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("broken")

        monkeypatch.setattr(chat_runner, "_refresh_genuine_turn_allowances", _broken)
    copy = tmp_path_factory.mktemp("left") / "data"
    moment = _Moment(crew, slot, monkeypatch, time, end, copy)

    sent = await crew.post(chat, {"text": text}, status=cell.http, headers=KEY)
    await await_until(asyncio.ensure_future(moment.happened.wait()), what="the moment")
    assert _code(sent) == cell.status
    mid = moment.ids[0]
    if cell.http == 202:
        assert sent["id"] == mid
        named = [t.response_id for t in moment.turns if mid in t.message_ids]
        assert sent["response_id"] == (named[0] if cell.status == "started" else None)

    if end == STOPS:
        await crew.settle(slot)
        crew.restart(copy, monkeypatch)
        slot, _chat = crew.chat()
        async with TestClient(TestServer(_app(crew))) as client:
            crew.http = client
            again = await crew.post(
                chat, {"text": text}, status=202 if cell.retry == "accepted" else 404, headers=KEY
            )
        assert _code(again) == cell.retry
        if cell.retry == "accepted":
            assert again["id"] == mid
        # The restarted gateway sends nothing; the one that stopped sent the text once.
        assert crew.engine.prompts == []
        slot._queue.clear()
        return

    retried = 202 if cell.retry == SAME else 404
    if end == TAKEN_OUT and cell.http == 503:
        # The refusal can come while its last save still runs in its thread, and the retry
        # reads the file: it is asked once the chat owes the file no queue change.
        await async_wait_until(lambda: not slot.queue_persist_pending)
    again = await crew.post(chat, {"text": text}, status=retried, headers=KEY)
    assert again == sent if cell.retry == SAME else _code(again) == cell.retry
    if end == CLOSED:
        # Opened again, it still has the message; a retry adds none.
        crew.state._slots[slot.key] = slot
    await crew.settle(slot)
    if end == CLOSED and cell.retry != SAME:
        # Opened again, the chat holds the message: a retry finds it and adds none.
        later = await crew.post(chat, {"text": text}, headers=KEY)
        assert (later["id"], later["status"]) == (mid, "accepted")
    else:
        later = await crew.post(chat, {"text": text}, status=retried, headers=KEY)
        assert later == again if cell.retry == SAME else _code(later) == cell.retry
    await crew.settle(slot)
    held = 0 if end == TAKEN_OUT else 1
    assert _rows(slot, mid) == held
    # The typed turn's prompt first; this text at most once after it.
    sent_to_engine = {OPENS: 1, CLOSED: 1}.get(end, 0)
    assert len(crew.engine.prompts) == 1 + sent_to_engine


@pytest.mark.asyncio
async def test_a_retry_while_the_first_request_saves_is_409_and_sends_nothing(
    crew, monkeypatch  # noqa: F811
) -> None:
    slot, chat = crew.chat()
    await crew.running(slot)
    saves = _Saves(crew, slot, monkeypatch)
    first = asyncio.ensure_future(crew.post(chat, headers=KEY))
    try:
        await async_wait_until(saves.asked.is_set)
        busy = await crew.post(chat, status=409, headers=KEY)
        assert busy["error"]["code"] == "idempotency_key_in_use"
        assert len(slot._queue) == 1
    finally:
        saves.go.set()
    sent = await await_until(first)
    assert sent["status"] == "queued"
    assert await crew.post(chat, headers=KEY) == sent
    await crew.settle(slot)
    assert _texts(slot).count("hello") == 1
    assert sum("hello" in prompt for prompt in crew.engine.prompts) == 1
