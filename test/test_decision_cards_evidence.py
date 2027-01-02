"""Decision cards leave ``sending`` only on evidence, and reads write nothing.

An answer's card is open again only when chat admission refused it before its row was
written, and finished only once that row is in the thread's transcript on disk. Each
test drives the real ``POST /api/chat`` or the real list route.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env``, ``bot_session`` are fixtures
    OPEN,
    _answer,
    _bot,
    _decision_rows,
    _fields,
    _locked,
    _open,
    _store,
    _stored_status,
    bot_session,
    env,
)

from kiro_crew import history_locks
from kiro_crew.dashboard import (
    card_send,
    decision_card_page,
    decision_cards,
    decision_cards_delivery,
    decision_cards_gate,
)
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until


def _echoes(state, monkeypatch):
    """The ``chat_message`` frames the send tells the tabs."""
    sent: list[dict] = []
    real = state.broadcast_ws

    def broadcast_ws(kind, data, *a, **kw):
        if kind == "chat_message":
            sent.append(data)
        return real(kind, data, *a, **kw)

    monkeypatch.setattr(state, "broadcast_ws", broadcast_ws)
    return sent


def _rows_on_disk(state, slot):
    return state.conversation_log.read_messages(slot_history_key(slot))


def _answer_rows_on_disk(state, slot, card_id):
    return [
        r
        for r in _rows_on_disk(state, slot)
        if (r.get("meta") or {}).get(decision_cards.CARD_ID_META_KEY) == card_id
    ]


@pytest.mark.asyncio
async def test_an_answer_whose_row_cannot_be_written_is_refused_and_can_be_sent_again(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """No receipt for an answer whose row is not on disk: 503, the row never entered
    the window, and the card is open again, so a second press sends.

    A write that raised after its rename may have landed the row: that row names the
    old open, so it settles nothing and the second press is still sent.
    """
    state, slot, _, turns, _, app = env
    echoes = _echoes(state, monkeypatch)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    old_open = store.get(rec["card_id"])["open_id"]
    real_save = decision_cards_gate._save_answer_snapshot
    monkeypatch.setattr(decision_cards_gate, "ANSWER_ROW_WRITE_SECS", 0.0)
    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", lambda *a: False)  # busy
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, meta={"sendId": "s1"}))
        assert resp.status == 503
        assert (await resp.json())["code"] == "checkpoint_failed"
        assert turns == [] and _decision_rows(slot) == []
        assert echoes == []
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}
        assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
        assert store.get(rec["card_id"])["open_id"] != old_open
        # A write that raised after its rename had landed the row.
        state.conversation_log.append(
            slot_history_key(slot),
            "user",
            "[Decision card: Which page?] Go with B",
            extra_meta={
                decision_cards.CARD_ID_META_KEY: rec["card_id"],
                decision_cards.CARD_OPEN_META_KEY: old_open,
            },
        )
        monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", real_save)
        card_send._reset_rate_limit_for_tests()  # one press each, not a burst
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert again.status == 200, await again.text()
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


#: A bound on a test's own cross-thread hand-off, never reached when the code is right.
LOST_RUN_SECS = 60.0


@pytest.mark.asyncio
async def test_a_settle_during_a_refused_answers_write_never_finishes_its_card(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """The answer's row reaches disk while its write reports failure (a raise after the
    rename), and a settle runs then: the card is the send's until its outcome, so the
    refusal still opens it."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    old_open = store.get(rec["card_id"])["open_id"]
    loop = asyncio.get_running_loop()
    settled: list[bool] = []

    def landed_elsewhere(state_, s, *a):
        if s is slot and not settled:
            state.conversation_log.append(
                slot_history_key(slot),
                "user",
                "[Decision card: Which page?] Go with B",
                extra_meta={
                    decision_cards.CARD_ID_META_KEY: rec["card_id"],
                    decision_cards.CARD_OPEN_META_KEY: old_open,
                },
            )
            settle = asyncio.run_coroutine_threadsafe(decision_cards.settle_sending(state), loop)
            settled.append(settle.result(timeout=LOST_RUN_SECS))
        return False

    monkeypatch.setattr(decision_cards_gate, "ANSWER_ROW_WRITE_SECS", 0.0)
    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", landed_elsewhere)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 503
    assert settled == [True]  # still ``sending`` to the settle, and left alone
    assert turns == []
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}
    assert store.answering == set()


@pytest.mark.asyncio
async def test_a_refused_answer_under_pause_all_owes_resume_nothing(env, monkeypatch):  # noqa: F811
    """Pause all lands while the answer's write is failing: no turn is owed for it."""
    from kiro_crew import crew_pause

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    paused: list[bool] = []
    owed: list[str] = []

    def put_off(*a):
        paused.append(True)
        return False

    monkeypatch.setattr(decision_cards_gate, "ANSWER_ROW_WRITE_SECS", 0.0)
    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", put_off)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda s: bool(paused))
    monkeypatch.setattr(crew_pause, "owe_turn", lambda key, **_: owed.append(key) or True)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 503
        assert (await resp.json())["code"] == "checkpoint_failed"
    assert owed == [] and turns == []


@pytest.mark.asyncio
async def test_an_answer_whose_row_write_is_put_off_once_is_written_and_sent(
    env, monkeypatch  # noqa: F811
):
    """A busy transcript puts the write off; it is tried again and the answer goes.

    The row is in the write, not in the window, until it is on disk; then
    it is appended once and a later save of the window does not write it twice."""
    state, slot, _, turns, _, app = env
    echoes = _echoes(state, monkeypatch)
    rec = await _open(state, slot)
    real_save = decision_cards_gate._save_answer_snapshot
    monkeypatch.setattr(decision_cards_gate, "_ANSWER_ROW_RETRY_SECS", 0.0)
    tries: list[bool] = []

    def save(state_, s, row, *a):
        assert _decision_rows(slot) == [] and echoes == [], "seen before the write"
        assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
        if not tries:
            tries.append(False)
            return False
        tries.append(True)
        return real_save(state_, s, row, *a)

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", save)
    async with TestClient(TestServer(app)) as client:
        answer = _answer(slot, rec, meta={"sendId": "s1"})
        assert (await client.post("/api/chat?ws=1", json=answer)).status == 200
    assert tries == [False, True]
    assert len(echoes) == 1
    assert len(turns) == 1
    assert len(_decision_rows(slot)) == 1
    assert len(_answer_rows_on_disk(state, slot, rec["card_id"])) == 1
    slot._dirty = True
    state.flush_slot_now(slot)
    assert len(_answer_rows_on_disk(state, slot, rec["card_id"])) == 1


def test_a_write_of_the_answer_takes_a_busy_transcript_once(env, monkeypatch):  # noqa: F811
    """One attempt at the lock, never its wait: a busy transcript is a False to retry."""
    from kiro_crew.dashboard import chat_persistence

    state, slot, _, _, _, _ = env
    seen: list[bool] = []

    def busy(*a, **kw):
        seen.append(history_locks._NO_WAIT.get())
        assert kw["retired_rows"] == []  # rows another writer appends are kept
        raise history_locks.HistoryLockBusy("busy")

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", busy)
    row = decision_cards_gate.answer_row(slot, "an answer", "msg msg-u", {})
    assert decision_cards_gate._save_answer_snapshot(state, slot, row, "k", None) is False
    assert seen == [True]


@pytest.mark.asyncio
async def test_an_answer_being_written_is_seen_by_no_reader_and_a_refused_one_never(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """During a slow write the thread's detail, its row events and the tabs show no
    answer row; when the write fails, none of them ever shows one."""
    from kiro_crew.dashboard import chat

    state, slot, _, turns, _, app = env
    echoes = _echoes(state, monkeypatch)
    rows_told: list[dict] = []
    real_on_row = slot._on_row
    slot._on_row = lambda key, msg: (rows_told.append(msg), real_on_row and real_on_row(key, msg))
    app.router.add_get("/api/chat/slots/{slot}", chat.api_chat_slot_detail)
    rec = await _open(state, slot)
    loop = asyncio.get_running_loop()
    writing, release = asyncio.Event(), asyncio.Event()

    def slow_then_failed(*a):
        loop.call_soon_threadsafe(writing.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=LOST_RUN_SECS)
        return False

    def answer_rows(messages):
        return [m for m in messages if (m.get("meta") or {}).get(decision_cards.CARD_ID_META_KEY)]

    monkeypatch.setattr(decision_cards_gate, "ANSWER_ROW_WRITE_SECS", 0.0)
    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", slow_then_failed)
    async with TestClient(TestServer(app)) as client:
        sent = asyncio.ensure_future(
            client.post("/api/chat?ws=1", json=_answer(slot, rec, meta={"sendId": "s1"}))
        )
        await await_until(writing)
        detail = await client.get(f"/api/chat/slots/{slot.key}")
        assert detail.status == 200, await detail.text()
        assert answer_rows((await detail.json()).get("messages") or []) == []
        assert answer_rows(rows_told) == [] and echoes == []
        release.set()
        assert (await await_until(sent)).status == 503
        detail = await client.get(f"/api/chat/slots/{slot.key}")
        assert answer_rows((await detail.json()).get("messages") or []) == []
    assert answer_rows(rows_told) == [] and echoes == [] and turns == []
    assert _decision_rows(slot) == []
    assert _answer_rows_on_disk(state, slot, rec["card_id"]) == []


@pytest.mark.asyncio
async def test_a_save_that_copied_the_window_before_the_answer_was_written_keeps_it(
    env, monkeypatch  # noqa: F811
):
    """The periodic save copies the window, then waits on the transcript the answer's
    write holds; it lands after that write and must not write the answer away."""
    import threading

    from kiro_crew.dashboard.slot_persistence import write_guards

    state, slot, _, turns, _, app = env
    slot.append("user", "earlier message", "msg msg-u")
    slot.append("assistant", "earlier reply")
    assert state.flush_slot_now(slot)
    rec = await _open(state, slot)
    # A row the next periodic save owes, so it has a window to write.
    slot.append("assistant", "a note that arrived since")
    copied = threading.Event()
    results: list[bool] = []
    flush_thread: list[threading.Thread] = []
    real_basis, real_read = write_guards.swap_basis, write_guards.read_line_for_save

    def basis(s):
        if threading.current_thread() in flush_thread:
            copied.set()
        return real_basis(s)

    def read_line(conv_log, s, key):
        # Inside the answer's write, under its lock: a periodic save starts now,
        # copies the window (no answer in it) and then waits for this lock.
        if s is slot and not flush_thread:
            slot._dirty = True
            t = threading.Thread(target=lambda: results.append(state.flush_slot_now(slot)))
            flush_thread.append(t)
            t.start()
            assert copied.wait(LOST_RUN_SECS), "the save never copied the window"
        return real_read(conv_log, s, key)

    monkeypatch.setattr(write_guards, "swap_basis", basis)
    monkeypatch.setattr(write_guards, "read_line_for_save", read_line)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    # Off the loop: the save copies the chat again once the loop has ended its step.
    await asyncio.to_thread(flush_thread[0].join, LOST_RUN_SECS)
    assert not flush_thread[0].is_alive()
    assert results == [True]  # the save wrote, after the answer's
    assert len(turns) == 1
    assert len(_answer_rows_on_disk(state, slot, rec["card_id"])) == 1


def test_the_answer_write_reads_the_prefix_count_before_the_window(env, monkeypatch):  # noqa: F811
    """A front trim between the two reads must move the count the save checks."""
    from kiro_crew.dashboard import chat_persistence

    state, slot, _, _, _, _ = env
    reads: list[str] = []

    class Watched:
        key = slot.key
        _disk_tail_ts = None

        @property
        def messages(self):
            reads.append("window")
            return []

        @property
        def _disk_older_count(self):
            reads.append("count")
            return 0

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", lambda *a, **kw: True)
    row = decision_cards_gate.answer_row(slot, "an answer", "msg msg-u", {})
    assert decision_cards_gate._save_answer_snapshot(state, Watched(), row, "k", None) is True
    assert reads[0] == "count" and "window" in reads


@pytest.mark.asyncio
async def test_a_row_saved_while_the_answer_waits_for_its_write_is_kept(
    env, monkeypatch  # noqa: F811
):
    """A row arrives and the periodic save writes it after the answer is sent but
    before its write takes the transcript: the answer's write keeps that row."""
    state, slot, _, turns, _, app = env
    slot.append("user", "earlier message", "msg msg-u")
    assert state.flush_slot_now(slot)
    rec = await _open(state, slot)
    loop = asyncio.get_running_loop()
    real_save = decision_cards_gate._save_answer_snapshot

    async def arrives_and_is_saved():
        slot.append("assistant", "Started workflow: nightly")
        assert await asyncio.to_thread(state.flush_slot_now, slot)

    def save(*a):
        if not any(m.get("content") == "Started workflow: nightly" for m in slot.messages):
            asyncio.run_coroutine_threadsafe(arrives_and_is_saved(), loop).result(LOST_RUN_SECS)
        return real_save(*a)

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", save)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    on_disk = {r.get("content"): r for r in _rows_on_disk(state, slot)}
    assert "Started workflow: nightly" in on_disk
    (answer,) = _answer_rows_on_disk(state, slot, rec["card_id"])
    # Stamped after the row it follows, on disk and in memory alike.
    assert answer["ts"] > on_disk["Started workflow: nightly"]["ts"]
    assert _decision_rows(slot)[0]["ts"] == answer["ts"]
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_row_that_arrives_during_the_answers_write_stays_after_it(
    env, monkeypatch  # noqa: F811
):
    """A notice lands in the window while the answer is being written: memory puts the
    answer where the write put it, before the notice, with the ts it saved, so memory,
    disk and every ts agree before any later save, and the newest row stays last."""
    state, slot, _, turns, _, app = env
    slot.append("user", "earlier message", "msg msg-u")
    assert state.flush_slot_now(slot)
    rec = await _open(state, slot)
    loop = asyncio.get_running_loop()
    real_save = decision_cards_gate._save_answer_snapshot

    async def notice():
        slot.append("assistant", "Task failed: nightly", "msg")

    def save(*a):
        written = real_save(*a)
        # After the answer's window was copied and stamped, before memory takes it.
        asyncio.run_coroutine_threadsafe(notice(), loop).result(LOST_RUN_SECS)
        return written

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", save)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    rows = [m for m in slot.messages if m["role"] in ("user", "assistant")]
    answer_text = "[Decision card: Which page?] Go with B"
    assert [m["content"] for m in rows][-3:] == [
        "earlier message",
        answer_text,
        "Task failed: nightly",
    ]
    assert rows[-1]["ts"] > rows[-2]["ts"]
    (saved,) = _answer_rows_on_disk(state, slot, rec["card_id"])
    assert saved["ts"] == rows[-2]["ts"]  # memory shows the ts on disk, unchanged
    slot._dirty = True
    assert state.flush_slot_now(slot)
    on_disk = [r for r in _rows_on_disk(state, slot) if r.get("role") in ("user", "assistant")]
    assert [(r["content"], r["ts"]) for r in on_disk][-3:] == [
        (m["content"], m["ts"]) for m in rows[-3:]
    ]
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_row_that_arrives_between_the_copy_and_the_stamp_is_copied_again(
    env, monkeypatch  # noqa: F811
):
    """The answer is stamped after the window it is written after: a row that lands
    between the copy and the stamp makes the write copy the window again."""
    import threading

    state, slot, _, _, _, app = env
    slot.append("user", "earlier message", "msg msg-u")
    rec = await _open(state, slot)
    real_stamp = decision_cards_gate._stamp
    arrived: list[dict] = []

    def stamp(row, window, s):
        in_write = threading.current_thread() is not threading.main_thread()
        if in_write and not arrived and row["meta"].get(decision_cards.CARD_ID_META_KEY):
            # A row lands in the live window right after the answer's copy of it.
            notice = {"role": "assistant", "content": "Task failed", "cls": "msg"}
            real_stamp(notice, s.messages, s)
            notice["meta"] = {"mid": "notice"}
            arrived.append(notice)
            s.messages.append(notice)
        real_stamp(row, window, s)

    monkeypatch.setattr(decision_cards_gate, "_stamp", stamp)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    rows = [m for m in slot.messages if m["role"] in ("user", "assistant")]
    assert [m["content"] for m in rows][-2:] == [
        "Task failed",
        "[Decision card: Which page?] Go with B",
    ]
    assert rows[-1]["ts"] > rows[-2]["ts"]


@pytest.mark.asyncio
async def test_a_stopped_receipt_after_the_row_keeps_the_card_sending_until_it_settles(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """A Stop or Pause all answers ``stopped`` only after the answer's row is written."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    after = decision_cards.after_chat_send

    async def held(request, send):  # the real send, then the receipt a held turn gets
        await send(request)
        receipt = web.json_response({"ok": True, "slot": slot.key, "stopped": True})
        await after(request, receipt)
        return receipt

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards_gate, "settle_after", held)
            resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
            assert (await resp.json())["stopped"] is True
            await asyncio.sleep(0)
        assert len(_decision_rows(slot)) == 1
        assert decision_cards.open_cards(state) == []
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
    state.flush_slot_now(slot)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    assert len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_replayed_send_leaves_a_card_opened_after_it_open(env, tmp_path):  # noqa: F811
    """A retry under an accepted Idempotency-Key answers the old send and touches no card."""
    state, slot, _, turns, _, app = env
    send = {"slot": slot.key, "message": "B, thanks"}
    key = {"Idempotency-Key": "retry-key-0001"}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=send, headers=key)).status == 200
        await asyncio.sleep(0)
        rec = await _open(state, slot)
        await decision_cards.store_for(state).flush()
        replay = await client.post("/api/chat?ws=1", json=send, headers=key)
        assert replay.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_a_stream_that_breaks_after_the_row_never_opens_the_card_again(
    env, monkeypatch  # noqa: F811
):
    """The SSE path appends and starts the turn, then its ``prepare`` fails."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    prepare = web.StreamResponse.prepare

    async def broken(self, request):
        if self.content_type == "text/event-stream":
            raise ConnectionResetError("the tab went away")
        return await prepare(self, request)

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(web.StreamResponse, "prepare", broken)
            try:
                await client.post("/api/chat", json=_answer(slot, rec))
            except Exception:
                pass
            await asyncio.sleep(0)
        assert len(turns) == 1
        assert decision_cards.open_cards(state) == []
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
        await asyncio.sleep(0)
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_restart_whose_bot_thread_is_deferred_never_reopens_an_answered_card(
    env, tmp_path  # noqa: F811
):
    """The restore deferred the Bot's thread: the transcript on disk still settles it."""
    state, slot, _, _, _, app = env
    store = decision_cards.store_for(state)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key=slot.key,
            owner_kind="bot",
            owner_name=slot.agent,
            session_key=slot_history_key(slot),
            fields=_fields(),
        )
    )[0]
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    slot.append(
        "user",
        "[Decision card: Which page?] Go with B",
        "msg msg-u",
        meta={
            decision_cards.CARD_ID_META_KEY: rec["card_id"],
            decision_cards.CARD_OPEN_META_KEY: rec["open_id"],
        },
    )
    state.flush_slot_now(slot)
    # The restart: the thread's tab is not built, and the tabs report rebuilt.
    del state._slots[slot.key]
    state.startup_tabs_rebuilt.set()
    state._decision_card_store = _store(tmp_path)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_only_a_row_reading_as_one_of_the_cards_answers_settles_it(env):  # noqa: F811
    """A row that carries the card's ids under other words (an edit on the way) did
    not deliver what the owner pressed."""
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    ids = {
        decision_cards.CARD_ID_META_KEY: rec["card_id"],
        decision_cards.CARD_OPEN_META_KEY: rec["open_id"],
    }
    key = slot_history_key(slot)
    state.conversation_log.append(
        key, "user", "[Decision card: Which page?] Go with C", extra_meta=ids
    )
    await decision_cards.settle_sending(state)
    # Not put back, not answered: it waits in sending for a visible end or expiry.
    assert [r["card_id"] for r in store.sending()] == [rec["card_id"]]
    assert decision_cards.open_cards(state) == []
    state.conversation_log.append(
        key, "user", "[Decision card: Which page?] Go with B", extra_meta=ids
    )
    await decision_cards.settle_sending(state)
    assert store.sending() == []


@pytest.mark.asyncio
async def test_a_deferred_thread_with_no_transcript_keeps_the_card_sending(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    del state._slots[slot.key]
    state._decision_card_store = _store(tmp_path)
    assert await decision_cards.settle_sending(state) is True
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}


@pytest.mark.asyncio
async def test_listing_the_cards_writes_nothing(env, tmp_path, monkeypatch):  # noqa: F811
    """GET /api/decision-cards is a read: no file write and no broadcast."""
    state, slot, _, _, frames, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):  # the process ended before the send settled
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
            await asyncio.sleep(0)
        state._decision_card_store = _store(tmp_path)
        path = tmp_path / "decision_cards.json"
        before = path.read_bytes()
        frames.clear()
        listed = await client.get("/api/decision-cards")
        assert listed.status == 200
        assert (await listed.json())["cards"] == []
        await asyncio.sleep(0)
    assert path.read_bytes() == before
    assert frames == []


def test_a_label_is_measured_after_its_redaction():
    """What a redaction makes wider than the button is refused at open, never cut."""
    text = "password=hunter2"
    assert len(text) <= decision_cards.LABEL_MAX_CHARS
    with pytest.raises(decision_cards.CardError) as err:
        _fields(answers=[{"id": "a", "label": text}])
    assert err.value.code == "invalid_card" and "units wide" in err.value.message


@pytest.mark.asyncio
async def test_an_expired_sending_card_is_dropped_and_arms_no_timer(env, tmp_path):  # noqa: F811
    state, slot, _, _, _, _ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    clock.advance(decision_cards.CARD_TTL_SECS)
    await decision_cards.publish(state)
    assert _stored_status(tmp_path) == {}
    assert store.next_expiry() is None
    assert getattr(state, "_decision_card_expiry_timer", None) is None


def test_an_answer_row_that_size_rotation_archived_still_counts(tmp_path, monkeypatch):
    """A card an old store copy brings back open is settled even when its answer row
    now lives only in a rotation archive, so it is never answered twice."""
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    log = ConversationLog(base_dir=tmp_path)
    card_id = "a" * 32
    log.append(
        "chat",
        "user",
        "[Decision card: Ship it?] Ship it",
        extra_meta={decision_cards.CARD_ID_META_KEY: card_id},
    )
    for i in range(20):
        log.append("chat", "assistant", f"reply number {i:02d} with enough text to rotate the file")
    assert list((tmp_path / "archive").glob("chat__*.jsonl")), "the fixture must rotate"
    live = log.read_messages_chained("chat")
    assert not any((r.get("meta") or {}).get(decision_cards.CARD_ID_META_KEY) for r in live)
    # The card opened before every row here.
    assert decision_cards._answer_on_disk(log, "chat", card_id, 0.0) is True
    assert decision_cards._answer_on_disk(log, "chat", "b" * 32, 0.0) is False


def test_the_answer_row_of_this_open_counts_even_when_the_clock_went_back(tmp_path):
    """The row's ts is older than the card (the clock stepped back): it still settles it,
    while a row of another open, or one that names no open, never settles a new card."""
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    card_id = "c" * 32

    def answer(meta):
        log.append("chat", "user", "[Decision card: Ship it?] Ship it", extra_meta=meta)

    answer({decision_cards.CARD_ID_META_KEY: card_id})
    answer({decision_cards.CARD_ID_META_KEY: card_id, decision_cards.CARD_OPEN_META_KEY: "old"})
    # The card's created time is after every row here.
    later = max(decision_cards._row_epoch(r) for r in log.read_messages_chained("chat")) + 3600
    assert decision_cards._answer_on_disk(log, "chat", card_id, later, "new") is False
    answer({decision_cards.CARD_ID_META_KEY: card_id, decision_cards.CARD_OPEN_META_KEY: "new"})
    # The Bot's reply lands after the answer, under the same stepped-back clock.
    log.append("chat", "assistant", "Going with that")
    log.append("chat", "assistant", "Done")
    assert decision_cards._answer_on_disk(log, "chat", card_id, later, "new") is True
    # A card that predates open ids is settled by the untagged row alone.
    assert decision_cards._answer_on_disk(log, "chat", card_id, 0.0) is True


@pytest.mark.asyncio
async def test_a_card_opened_again_under_the_id_is_not_finished_by_the_old_answer(tmp_path):
    """The answer is the old open's: the replacement the Bot opened stays as it is."""
    store = _store(tmp_path)
    store._cards = {"c": {"card_id": "c", "open_id": "new", "status": "sending"}}
    assert await _locked(store, store.finish, "c", "old") is False
    # A refused answer to the old open does not open the replacement another tab sends.
    assert await _locked(store, store.release, "c", "old") is False
    assert store.is_sending("c")
    assert await _locked(store, store.finish, "c", "new") is True
    assert not store.is_sending("c")


def test_an_answer_a_later_chain_member_archived_still_counts(tmp_path, monkeypatch):
    """The thread's second transcript rotated the answer out: the first one's rows,
    older than the card, are not what the scan meets before the archive."""
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    tab, first, second = "tabchain-dc1", "dashboard:chat-1-100", "dashboard:chat-2-200"
    for i in range(3):
        log.append(first, "user", f"before the card {i}", tab_id=tab)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    card_id = "d" * 32
    log.append(
        second,
        "user",
        "[Decision card: Ship it?] Ship it",
        tab_id=tab,
        extra_meta={decision_cards.CARD_ID_META_KEY: card_id},
    )
    for i in range(20):
        log.append(
            second, "assistant", f"reply number {i:02d} with enough text to rotate", tab_id=tab
        )
    assert log.chain_mid_rotation(second), "the fixture must rotate the second member"
    # The first member's rows predate the card; every row of the second one is after it.
    monkeypatch.setattr(
        decision_cards_delivery,
        "_row_epoch",
        lambda row: 0.0 if str(row.get("content", "")).startswith("before") else 100.0,
    )
    assert decision_cards._answer_on_disk(log, second, card_id, 50.0) is True


def test_an_answer_in_the_live_file_counts_when_an_older_archive_is_unreadable(
    tmp_path, monkeypatch
):
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    tab, first, second = "tabchain-dc2", "dashboard:chat-1-100", "dashboard:chat-2-200"
    log.append(first, "user", "before the card", tab_id=tab)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    for i in range(20):
        log.append(
            second, "assistant", f"reply number {i:02d} with enough text to rotate", tab_id=tab
        )
    card_id = "f" * 32
    log.append(
        second,
        "user",
        "[Decision card: Ship it?] Ship it",
        tab_id=tab,
        extra_meta={decision_cards.CARD_ID_META_KEY: card_id},
    )
    assert log.chain_mid_rotation(second), "the fixture must rotate the second member"

    def unreadable(key):
        raise OSError("archive unreadable")

    monkeypatch.setattr(log, "read_messages_chained_full", unreadable)
    assert decision_cards._answer_on_disk(log, second, card_id, 0.0) is True


@pytest.mark.asyncio
async def test_an_answer_is_refused_while_its_thread_cannot_be_read(
    env,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """A card read back by a restart may have its first answer on disk: a second one
    is not sent on a failed read."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    state._decision_card_store = _store(tmp_path)

    def unreadable(*args):
        raise OSError("thread unreadable")

    monkeypatch.setattr(decision_cards_delivery, "_answer_on_disk", unreadable)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 503
        assert (await resp.json())["code"] == "checkpoint_failed"
    assert turns == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


def test_a_retaken_copy_puts_the_answer_where_its_write_put_it():
    """A save that re-takes its copy after the answer's write places the answer right
    after the row the write followed, before a row that arrived since."""
    from kiro_crew.dashboard.slot_persistence import write_guards

    a = {"role": "user", "content": "a", "meta": {"mid": "a"}}
    x = {"role": "assistant", "content": "x", "meta": {"mid": "x"}}
    r = {"role": "user", "content": "answer", "meta": {"mid": "r"}}
    swap = write_guards.AppliedSwap(retired=(), reply=r, swapped=r, added=(r,), after=a)
    assert write_guards.apply_committed_swap([a, x], swap) == [a, r, x]
    first = write_guards.AppliedSwap(retired=(), reply=r, swapped=r, added=(r,), after=None)
    assert write_guards.apply_committed_swap([x], first) == [r, x]
    gone = write_guards.AppliedSwap(retired=(), reply=r, swapped=r, added=(r,), after=dict(a))
    assert write_guards.apply_committed_swap([x], gone) == [x, r]
    # Memory already holds its own copy: nothing is added twice.
    held = {**r, "meta": {"mid": "r"}}
    assert write_guards.apply_committed_swap([a, held, x], swap) == [a, held, x]
    # A copy taken mid-append, memory's copy still at the tail: it goes in place.
    assert write_guards.apply_committed_swap([a, x, held], swap) == [a, held, x]


@pytest.mark.asyncio
async def test_an_agent_origin_answer_is_refused_before_the_card_is_reserved(env):  # noqa: F811
    """Only a person's send writes the answer's row before anything is told of it, so a
    send marked as an agent's is refused, and the card stays open."""
    from kiro_crew.dashboard.agent_origin import TURN_ORIGIN_KEY

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        body = {**_answer(slot, rec), TURN_ORIGIN_KEY: "agent"}
        resp = await client.post("/api/chat?ws=1", json=body)
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["code"] == decision_cards_gate.CODE_ANSWER_NOT_PERSON
    assert turns == [] and _decision_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_every_answer_press_gets_a_send_id_of_its_own(env):  # noqa: F811
    """Recovery of accepted work tells an answer's row by its send id, so each press
    gets one the gateway mints: none sent, or a client's reused by a retry, would let
    an earlier answer's row stand for this one."""
    from kiro_crew.shared_crew.admission_entry import CHAT_SEND_ID_PAYLOAD_KEY

    state, slot, _, turns, _, app = env
    first = await _open(state, slot)
    second = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, first))).status == 200
        card_send._reset_rate_limit_for_tests()  # one press each, not a burst
        again = _answer(slot, second, meta={"sendId": "s-1"})
        assert (await client.post("/api/chat?ws=1", json=again)).status == 200
    ids = [row["meta"].get(CHAT_SEND_ID_PAYLOAD_KEY, "") for row in _decision_rows(slot)]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(i.startswith("dc-") for i in ids)
    assert len(turns) == 2


@pytest.mark.asyncio
async def test_an_answer_with_an_idempotency_key_is_refused(env):  # noqa: F811
    """A retry under a key would replay a refused answer's record as a success."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"Idempotency-Key": "k-1"}
        )
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["code"] == decision_cards_gate.CODE_ANSWER_IDEMPOTENCY_KEY
    assert turns == [] and _decision_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_answer_a_reader_imported_from_disk_is_not_appended_twice(
    env, monkeypatch  # noqa: F811
):
    """A tab reads the idle thread from disk after the answer's write and before the
    send appends it: the window then holds the row, and the send does not add another."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    loop = asyncio.get_running_loop()
    real_save = decision_cards_gate._save_answer_snapshot

    async def import_from_disk():
        # What the thread's detail does for a row on disk the window lacks.
        (row,) = _answer_rows_on_disk(state, slot, rec["card_id"])
        slot.messages.append(dict(row))

    def save(*a):
        written = real_save(*a)
        asyncio.run_coroutine_threadsafe(import_from_disk(), loop).result(LOST_RUN_SECS)
        return written

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", save)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    assert len(_decision_rows(slot)) == 1
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_card_from_a_deleted_chat_is_not_answered_into_the_chat_that_took_its_name(
    env,  # noqa: F811
):
    """A card names the transcript its thread had when the Bot asked. A chat that took
    the deleted one's name has another transcript: the answer is refused there and the
    card goes; a card of this transcript is answered as usual."""
    state, slot, _, turns, _, app = env
    slot.append("user", "hello", "msg msg-u")
    assert state.flush_slot_now(slot)
    now = await decision_cards.transcript_of(state, slot_history_key(slot))
    assert now
    store = decision_cards.store_for(state)

    async def open_for(transcript, title):
        rec, _ = await _locked(
            store,
            store.open_card,
            slot_key=slot.key,
            owner_kind="bot",
            owner_name=slot.agent,
            session_key=slot_history_key(slot),
            fields=_fields(title=title),
            transcript=transcript,
        )
        return rec

    stale = await open_for("2020-01-01T00:00:00+00:00", "Which page?")
    current = await open_for(now, "Which file?")
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, stale))
        assert resp.status == 404, await resp.text()
        assert store.get(stale["card_id"]) is None
        card_send._reset_rate_limit_for_tests()  # one press each, not a burst
        # A metadata line that cannot be read now tells nothing: refused before the
        # card is reserved or anything written, and the card kept.
        writes: list[object] = []
        real_status = state.conversation_log.get_metadata_status
        real_save = decision_cards_gate._save_answer_snapshot
        state.conversation_log.get_metadata_status = lambda key: ({}, False)
        decision_cards_gate._save_answer_snapshot = lambda *a: writes.append(a) or False
        try:
            resp = await client.post("/api/chat?ws=1", json=_answer(slot, current))
        finally:
            state.conversation_log.get_metadata_status = real_status
            decision_cards_gate._save_answer_snapshot = real_save
        assert resp.status == 503 and (await resp.json())["code"] == "checkpoint_failed"
        assert writes == []
        assert store.get(current["card_id"])["status"] == decision_cards.STATUS_OPEN
        card_send._reset_rate_limit_for_tests()
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, current))).status == 200
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_deleted_chats_cards_are_not_the_new_chats(env, monkeypatch):  # noqa: F811
    """A chat that took a deleted one's name neither lists nor withdraws its cards, and
    an answer whose thread was replaced while it waited for its write is not written."""
    state, slot, _, turns, _, app = env
    slot.append("user", "hello", "msg msg-u")
    assert state.flush_slot_now(slot)
    now = await decision_cards.transcript_of(state, slot_history_key(slot))
    store = decision_cards.store_for(state)

    async def open_for(transcript, title):
        rec, _ = await _locked(
            store,
            store.open_card,
            slot_key=slot.key,
            owner_kind="bot",
            owner_name=slot.agent,
            session_key=slot_history_key(slot),
            fields=_fields(title=title),
            transcript=transcript,
        )
        return rec

    stale = await open_for("2020-01-01T00:00:00+00:00", "Which page?")
    current = await open_for(now, "Which file?")
    assert [c["card_id"] for c in store.list_for_bot(slot.key, now)] == [current["card_id"]]
    assert await _locked(store, store.withdraw, stale["card_id"], slot.key, now) is None
    assert store.get(stale["card_id"]) is not None
    real_save = decision_cards_gate._save_answer_snapshot
    log = state.conversation_log

    def replaced_meanwhile(*a):
        real_status = log.get_metadata_status
        log.get_metadata_status = lambda key: ({"created_at": "2030-01-01T00:00:00+00:00"}, True)
        try:
            return real_save(*a)
        finally:
            log.get_metadata_status = real_status

    monkeypatch.setattr(decision_cards_gate, "ANSWER_ROW_WRITE_SECS", 0.0)
    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", replaced_meanwhile)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, current))
        assert resp.status == 503
    assert turns == [] and _answer_rows_on_disk(state, slot, current["card_id"]) == []


@pytest.mark.asyncio
async def test_a_card_is_not_opened_while_its_thread_cannot_be_read(env, bot_session):  # noqa: F811
    """Which transcript the thread has is unknown, not absent: no card is opened that a
    deleted chat of the same name could leave behind with no transcript to check."""
    state, _, _, _, _, app = env
    app.middlewares.append(bot_session)
    state.conversation_log.get_metadata_status = lambda key: ({}, False)
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 503, await opened.text()
        assert (await opened.json())["code"] == "checkpoint_failed"
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_card_open_is_refused_when_its_chat_was_replaced_meanwhile(
    env, bot_session, monkeypatch  # noqa: F811
):
    """The chat is deleted and reopened under its name while the open reads the
    transcript: the card is not opened on the new chat's transcript."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    real = decision_cards.transcript_of

    async def replaced(state_, key):
        state._slots[slot.key] = SimpleNamespace(key=slot.key, is_closing=False)  # the new chat
        return await real(state_, key)

    monkeypatch.setattr(decision_cards, "transcript_of", replaced)
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 409, await opened.text()
        assert (await opened.json())["code"] == "slot_closed"
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_card_open_during_its_chats_delete_is_refused_or_taken_back(
    env, bot_session, monkeypatch  # noqa: F811
):
    """A delete of the chat in any of its steps refuses an open; one that starts while
    the card is being saved takes the card back, so no card outlives its chat."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    log = state.conversation_log
    key = "dashboard:member-ada"
    store = decision_cards.store_for(state)
    real_open = store.open_saved
    deleting: list[object] = []

    async def delete_starts_meanwhile(**fields):
        saved = await real_open(**fields)
        window = log.delete_in_flight_window(key)
        window.__enter__()
        deleting.append(window)
        return saved

    async with TestClient(TestServer(app)) as client:
        with log.delete_in_flight_window(key):
            opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
            assert opened.status == 409, await opened.text()
        assert decision_cards.open_cards(state) == []
        monkeypatch.setattr(store, "open_saved", delete_starts_meanwhile)
        try:
            opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        finally:
            for window in deleting:
                window.__exit__(None, None, None)
        assert opened.status == 409, await opened.text()
    assert decision_cards.open_cards(state) == [] and store.list_for_bot(slot.key) == []


@pytest.mark.asyncio
async def test_a_bots_list_and_withdraw_are_refused_when_its_chat_was_replaced(
    env, bot_session, monkeypatch  # noqa: F811
):
    """Every Bot-side card route checks the chat it authorized after reading the
    transcript: a chat reopened under the name meanwhile gets nothing of it."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    rec = await _open(state, slot)
    real = decision_cards.transcript_of

    async def replaced(state_, key):
        state._slots[slot.key] = SimpleNamespace(key=slot.key, is_closing=False)  # the new chat
        return await real(state_, key)

    async with TestClient(TestServer(app)) as client:
        monkeypatch.setattr(decision_cards, "transcript_of", replaced)
        listed = await client.post("/api/agent-decision/list", json={}, headers=_bot())
        assert listed.status == 409, await listed.text()
        state._slots[slot.key] = slot
        gone = await client.post(
            f"/api/agent-decision/{rec['card_id']}/withdraw", json={}, headers=_bot()
        )
        assert gone.status == 409, await gone.text()
    state._slots[slot.key] = slot
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_retried_open_is_refused_when_the_chat_starts_going_meanwhile(
    env, bot_session, monkeypatch  # noqa: F811
):
    """A retry of an open finds the card already there while the chat's delete starts:
    it is not told the card is open."""
    state, _, _, _, _, app = env
    app.middlewares.append(bot_session)
    log = state.conversation_log
    store = decision_cards.store_for(state)
    real_open = store.open_saved
    windows: list[object] = []

    async def delete_starts_meanwhile(**fields):
        saved = await real_open(**fields)
        window = log.delete_in_flight_window("dashboard:member-ada")
        window.__enter__()
        windows.append(window)
        return saved

    body = {**OPEN, "card_id": "a" * 32}
    async with TestClient(TestServer(app)) as client:
        assert (
            await client.post("/api/agent-decision/open", json=body, headers=_bot())
        ).status == 200
        monkeypatch.setattr(store, "open_saved", delete_starts_meanwhile)
        try:
            again = await client.post("/api/agent-decision/open", json=body, headers=_bot())
        finally:
            for window in windows:
                window.__exit__(None, None, None)
        assert again.status == 409, await again.text()


@pytest.mark.asyncio
async def test_a_card_opened_before_its_thread_was_saved_saves_it_first(
    env, bot_session, monkeypatch  # noqa: F811
):
    """A first turn's thread may not be on disk yet: the open saves it and ties the card
    to its transcript; a thread that still has none refuses the open."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    real = decision_cards.transcript_of
    saved: list[object] = []
    on_disk = {"yes": False}

    async def transcript(state_, key):
        return await real(state_, key) if on_disk["yes"] else ""

    def flush(s, *a, **kw):
        saved.append(s)
        on_disk["yes"] = s is slot
        return True

    monkeypatch.setattr(decision_cards, "transcript_of", transcript)
    monkeypatch.setattr(state, "flush_slot_now", flush)
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 200, await opened.text()
        card_id = (await opened.json())["card_id"]
        assert saved == [slot]
        assert decision_cards.store_for(state).get(card_id)["transcript"]
        on_disk["yes"] = False
        monkeypatch.setattr(state, "flush_slot_now", lambda s, *a, **kw: True)
        refused = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert refused.status == 503, await refused.text()


def test_a_page_with_an_unreadable_character_reference_is_an_invalid_card():
    """A number past the interpreter's digit limit is not a page: a 400, not a crash."""
    body = {
        "kind": "go",
        "title": "Ship it?",
        "answers": [{"id": "yes", "label": "Ship it"}],
        "body_html": "<p>&#" + "9" * 5000 + ";</p>",
    }
    with pytest.raises(decision_cards.CardError) as err:
        decision_cards.validate_open(body)
    assert err.value.status == 400 and err.value.code == "invalid_card"


def test_a_page_with_a_marked_section_is_refused_before_any_parser_reads_it(monkeypatch):
    """Some CPython 3.12 parsers raise on an unknown marked section: a 400, not a 500."""
    import _markupbase

    def _old_parser(self, i, report=1):
        raise AssertionError("unknown status keyword 'foo' in marked section")

    monkeypatch.setattr(_markupbase.ParserBase, "parse_marked_section", _old_parser)
    body = {
        "kind": "go",
        "title": "Ship it?",
        "answers": [{"id": "yes", "label": "Ship it"}],
        "body_html": "<p>a</p><![foo[ x ]]><p>b</p>",
    }
    with pytest.raises(decision_cards.CardError) as err:
        decision_cards.validate_open(body)
    assert err.value.status == 400 and err.value.code == "invalid_card"
    assert "a declaration" in err.value.message


@pytest.mark.asyncio
async def test_a_tab_that_saw_an_earlier_open_cannot_answer_or_read_its_replacement(
    env,  # noqa: F811
):
    """The Bot withdrew a card and opened another under its id before the tab heard:
    the answer and the page the tab asks for name the open it saw, and are refused."""
    state, slot, _, turns, _, app = env
    store = decision_cards.store_for(state)
    first = await _open(state, slot, title="Which page?")
    assert await _locked(store, store.withdraw, first["card_id"], slot.key) is not None
    second, _ = await _locked(
        store,
        store.open_card,
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=f"dashboard:{slot.key}",
        fields=_fields(title="Which file?", body_html="<p>new</p>"),
        card_id=first["card_id"],
    )
    await store.flush()
    assert second["open_id"] != first["open_id"]
    listed = decision_cards.open_cards(state)
    assert [c["open_id"] for c in listed] == [second["open_id"]]
    async with TestClient(TestServer(app)) as client:
        stale = await client.post("/api/chat?ws=1", json=_answer(slot, first))
        assert stale.status == 404, await stale.text()
        page = await client.get(
            f"/api/decision-cards/{first['card_id']}/frame?open={first['open_id']}"
        )
        assert page.status == 404
        page = await client.get(
            f"/api/decision-cards/{first['card_id']}/frame?open={second['open_id']}"
        )
        assert (await page.json()) == {"html": "<p>new</p>"}
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, second))).status == 200
    assert len(turns) == 1


def test_the_page_markup_scans_read_a_run_of_whitespace_after_a_bracket_in_linear_time():
    """A page that opens a bracket and then a long run of tabs is read in one pass.

    `<\\s*/?\\s*` gave the two `\\s*` the same run to split, so a 60 KB page under the
    body cap held the request for seconds; both scans now take the optional slash
    with its own whitespace (`(?:/\\s*)?`).
    """
    from conftest_redos import assert_rejected_without_backtracking

    def reject(text: str) -> None:
        assert decision_cards._WIDGET_TAG.search(text) is None
        assert decision_card_page.markup_outside(text) is None

    assert_rejected_without_backtracking(reject, lambda n: "<" + "\t" * n + "x")


@pytest.mark.parametrize(
    "meta, delivered",
    [
        ({}, True),
        ({"steer": True, "steerState": "consumed"}, True),
        ({"steer": True, "steerState": "written"}, False),
        ({"steer": True, "steerState": "requeued"}, False),
        ({"steer": True, "steerState": "superseded"}, False),
        ({"steer": True, "steerState": "retracted"}, False),
    ],
)
def test_only_a_row_a_turn_read_settles_its_card(tmp_path, meta, delivered):
    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    card_id = "e" * 32
    log.append(
        "dashboard:chat-1",
        "user",
        "[Decision card: Ship it?] Ship it",
        extra_meta={decision_cards.CARD_ID_META_KEY: card_id, **meta},
    )
    assert decision_cards._answer_on_disk(log, "dashboard:chat-1", card_id, 0.0) is delivered


def test_the_taken_steer_state_is_the_deliverys_own():
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_CONSUMED

    assert decision_cards_delivery._STEER_TAKEN == STEER_STATE_CONSUMED


@pytest.mark.asyncio
async def test_an_answer_row_without_its_ids_or_on_another_thread_settles_nothing(
    env,  # noqa: F811
):
    """A recovery, rewind, edit-resend or import writes the words without the ids; a
    fork, promote or History copy keeps them on another thread."""
    state, slot, other, _, _, _ = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    ids = {
        decision_cards.CARD_ID_META_KEY: rec["card_id"],
        decision_cards.CARD_OPEN_META_KEY: rec["open_id"],
    }
    text = "[Decision card: Which page?] Go with B"
    state.conversation_log.append(slot_history_key(slot), "user", text)
    state.conversation_log.append(slot_history_key(other), "user", text, extra_meta=ids)
    await decision_cards.settle_sending(state)
    assert [r["card_id"] for r in store.sending()] == [rec["card_id"]]
