"""A card is listed and pushed only in the state the store's file holds.

A change whose write fails stays in memory and is written again shortly; until then
every read and every push shows the card as the file last held it, and the change is
pushed once the retry write lands.
"""

from __future__ import annotations

import asyncio
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _decision_rows,
    _fields,
    _locked,
    _open,
    _store,
    _stored_status,
    env,
)

from kiro_crew.dashboard import card_send, decision_cards, decision_cards_gate
from kiro_crew.shared_crew import send_race
from kiro_crew.testing.wait import async_wait_until, await_until

#: The bound on a wait the test's own code releases: a lost run, never a timing guess.
LOST_RUN_SECS = 60.0


def _failing_writes(monkeypatch):
    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", boom)


def _ids(frame):
    return [c["card_id"] for c in frame[1]["cards"]]


@pytest.mark.asyncio
async def test_a_reopening_whose_write_failed_is_shown_only_once_the_retry_lands(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """Chat admission refused an answer after its card was saved ``sending``."""
    state, slot, _, _, frames, _ = env
    store = decision_cards.store_for(state)
    rec = await _open(state, slot)
    await _locked(store, store.reserve, rec["card_id"])
    assert await store.flush(strict=True) is True
    real_write = decision_cards._write_locked
    _failing_writes(monkeypatch)
    assert await _locked(store, store.release, rec["card_id"]) is True
    await decision_cards.publish(state)
    # The file still holds ``sending``: nothing lists it, nothing pushes it.
    assert decision_cards.open_cards(state) == []
    assert all(rec["card_id"] not in _ids(f) for f in frames)
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    # The retry write lands: the card is pushed once, open.
    monkeypatch.setattr(decision_cards, "_write_locked", real_write)
    state._decision_card_retry_timer.cancel()
    state._decision_card_retry_timer = None
    await decision_cards.publish(state)
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert [_ids(f).count(rec["card_id"]) for f in frames] == [1]
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
@pytest.mark.parametrize("lands", [True, False], ids=["write-lands", "write-fails"])
async def test_a_withdrawal_or_a_reservation_is_read_only_once_its_write_lands(
    env, monkeypatch, lands  # noqa: F811
):
    """While the write runs, every read shows the card as the file holds it, same version."""
    state, slot, _, _, _, _ = env
    store = decision_cards.store_for(state)
    rec = await _open(state, slot)
    cid = rec["card_id"]
    assert await store.flush(strict=True) is True
    real_write = decision_cards._write_locked
    started, release = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(*args):
        loop.call_soon_threadsafe(started.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=LOST_RUN_SECS)
        if not lands:
            raise OSError("disk full")
        return real_write(*args)

    monkeypatch.setattr(decision_cards, "_write_locked", held)
    for change in (
        lambda: store.withdraw_saved(cid, slot.key),
        lambda: store.reserve_saved(cid),
    ):
        before = decision_cards.listing(state)
        task = asyncio.ensure_future(change())
        await await_until(started)
        during = decision_cards.listing(state)
        assert [c["card_id"] for c in during["cards"]] == [cid]
        assert during["seq"] == before["seq"]
        assert store.get_shown(cid) is not None
        assert [c["card_id"] for c in store.list_for_bot(slot.key)] == [cid]
        release.set()
        if lands:
            await await_until(task)
            after = decision_cards.listing(state)
            assert after["cards"] == [] and after["seq"] > before["seq"]
            return
        with pytest.raises(decision_cards.CardError):
            await await_until(task)
        assert [c["card_id"] for c in decision_cards.listing(state)["cards"]] == [cid]
        started.clear()
        release.clear()


@pytest.mark.asyncio
async def test_an_answer_during_a_withdrawal_that_fails_waits_for_it_and_is_sent(
    env, monkeypatch  # noqa: F811
):
    """No 404 from a removal still being written: the failed write puts the card back."""
    state, slot, _, _, _, app = env
    store = decision_cards.store_for(state)
    await store.warm()
    rec = await _open(state, slot)
    cid = rec["card_id"]
    assert await store.flush(strict=True) is True
    real_write = decision_cards._write_locked
    started, release = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    calls = []

    def held(*args):
        calls.append(1)
        if len(calls) > 1:
            return real_write(*args)
        loop.call_soon_threadsafe(started.set)
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=LOST_RUN_SECS)
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", held)
    looked = asyncio.Event()
    real_get_open = store.get_open

    def get_open(card_id):
        found = real_get_open(card_id)
        if found is None:
            looked.set()
        return found

    monkeypatch.setattr(store, "get_open", get_open)
    withdrawal = asyncio.ensure_future(store.withdraw_saved(cid, slot.key))
    await await_until(started)
    async with TestClient(TestServer(app)) as client:
        answer = asyncio.ensure_future(client.post("/api/chat?ws=1", json=_answer(slot, rec)))
        # The answer has found the card missing while the removal is being written.
        await await_until(looked)
        release.set()
        with pytest.raises(decision_cards.CardError):
            await await_until(withdrawal)
        resp = await await_until(answer)
        assert resp.status == 200


@pytest.mark.asyncio
async def test_a_settle_whose_write_failed_lists_nothing_and_a_restart_settles_it(
    env, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, _, frames, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
    state.flush_slot_now(slot)
    timer = getattr(state, "_decision_card_settle_timer", None)
    if timer is not None:
        timer.cancel()
        state._decision_card_settle_timer = None
    pushed = len(frames)
    real_write = decision_cards._write_locked
    _failing_writes(monkeypatch)
    await decision_cards.settle_sending(state)
    assert decision_cards.open_cards(state) == []
    assert all(rec["card_id"] not in _ids(f) for f in frames[pushed:])
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    # The gateway stops before the retry; the next one settles it from the thread.
    retry = getattr(state, "_decision_card_retry_timer", None)
    if retry is not None:
        retry.cancel()
        state._decision_card_retry_timer = None
    monkeypatch.setattr(decision_cards, "_write_locked", real_write)
    state._decision_card_store = _store(tmp_path)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {}
    assert len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_reservation_tells_a_gone_card_from_one_being_answered(env):  # noqa: F811
    """A card withdrawn while an answer waited is gone (404), not being answered (409)."""
    state, slot, _, _, _, _ = env
    store = decision_cards.store_for(state)
    await store.warm()
    gone = await _open(state, slot)
    taken = await _open(state, slot, title="Which file?")
    assert await store.flush(strict=True) is True
    assert await store.withdraw_saved(gone["card_id"], slot.key) is not None
    assert await store.reserve_saved(gone["card_id"]) is None
    assert await store.reserve_saved(taken["card_id"]) is True
    assert await store.reserve_saved(taken["card_id"]) is False


@pytest.mark.asyncio
async def test_an_answers_row_is_written_to_disk_before_the_send_is_acknowledged(
    env, monkeypatch  # noqa: F811
):
    """The card is on disk as ``sending``; the row that settles it is too, before the 200."""
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    real_save = decision_cards_gate._save_answer_snapshot
    written: list[tuple[int, str]] = []

    def save(state_, s, row, *a):
        # The answer's row in the write, not yet in the window.
        written.append((len(_decision_rows(slot)), row["role"]))
        return real_save(state_, s, row, *a)

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", save)

    async def stopped(request, resp):  # the process ends right after the 200
        return None

    monkeypatch.setattr(decision_cards, "after_chat_send", stopped)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    # Written inside the request, the row in the write and not in the window.
    assert written == [(0, "user")]
    assert len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_a_send_during_the_answers_row_write_queues_behind_it(env, monkeypatch):  # noqa: F811
    """The row is written under the slot's reservation: a second send waits its turn."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    real_save = decision_cards_gate._save_answer_snapshot
    started, release = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()

    def held(*a):
        if not started.is_set():
            loop.call_soon_threadsafe(started.set)
            asyncio.run_coroutine_threadsafe(release.wait(), loop).result(timeout=LOST_RUN_SECS)
        return real_save(*a)

    monkeypatch.setattr(decision_cards_gate, "_save_answer_snapshot", held)
    async with TestClient(TestServer(app)) as client:
        answer = asyncio.ensure_future(client.post("/api/chat?ws=1", json=_answer(slot, rec)))
        await await_until(started)
        assert slot._turn_admission_reserved
        second = asyncio.ensure_future(
            client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "and also this"})
        )
        # The second send waits on the answer's send claim, not yet committed.
        registry = send_race.send_race_for(state)
        await async_wait_until(
            lambda: any(
                e.pending is not None and e.pending.settled._waiters
                for e in registry._sessions.values()
            )
        )
        assert turns == []
        release.set()
        assert (await await_until(answer)).status == 200
        assert (await await_until(second)).status in (200, 202)
    # One turn started: the answer's. The second send queued behind it.
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_reservation_never_takes_a_card_opened_again_under_the_same_id(
    env,  # noqa: F811
):
    """An answer read one card; a replacement under its id is not the card it answers."""
    state, slot, _, _, _, _ = env
    store = decision_cards.store_for(state)
    await store.warm()
    cid = "d" * 32

    async def open_it(title):
        rec, _ = await store.open_saved(
            slot_key=slot.key,
            owner_kind="bot",
            owner_name=slot.agent,
            session_key=f"dashboard:{slot.key}",
            fields=_fields(title=title),
            card_id=cid,
        )
        return rec

    first = await open_it("Which page?")
    assert await store.withdraw_saved(cid, slot.key) is not None
    again = await open_it("Which file?")
    assert again is not first
    assert await store.reserve_saved(cid, first) is None
    assert store.get_open(cid) is again
    assert await store.reserve_saved(cid, again) is True


@pytest.mark.asyncio
async def test_a_failed_reservation_leaves_the_card_answerable_by_another_tab(
    env, monkeypatch  # noqa: F811
):
    """The undo puts back a copy of the same open: the other tab's answer still takes it."""
    state, slot, _, _, _, _ = env
    store = decision_cards.store_for(state)
    await store.warm()
    rec = await _open(state, slot)
    cid = rec["card_id"]
    assert await store.flush(strict=True) is True
    read_by_b = store.get_open(cid)
    real_write = decision_cards._write_locked
    _failing_writes(monkeypatch)
    with pytest.raises(decision_cards.CardError):
        await store.reserve_saved(cid, rec)
    monkeypatch.setattr(decision_cards, "_write_locked", real_write)
    assert await store.reserve_saved(cid, read_by_b) is True


@pytest.mark.asyncio
async def test_an_older_answer_never_settles_a_card_opened_again_under_its_id(
    env,  # noqa: F811
):
    """The first answer's row is older than the reopened card: the new card is answered."""
    state, slot, _, turns, _, app = env
    store = decision_cards.store_for(state)
    await store.warm()
    cid = "e" * 32

    async def open_it(title):
        rec, _ = await store.open_saved(
            slot_key=slot.key,
            owner_kind="bot",
            owner_name=slot.agent,
            session_key=f"dashboard:{slot.key}",
            fields=_fields(title=title),
            card_id=cid,
        )
        return rec

    first = await open_it("Which page?")
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, first))).status == 200
        state.flush_slot_now(slot)
        assert await decision_cards.settle_sending(state) is False
        assert store.get(cid) is None
        again = await open_it("Which file?")
        card_send._reset_rate_limit_for_tests()  # one press each, not a burst
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, again, "a"))
        assert resp.status == 200, await resp.text()
    assert len(turns) == 2 and len(_decision_rows(slot)) == 2


@pytest.mark.asyncio
async def test_the_answers_row_names_a_synced_directory_before_it_is_published(
    env, monkeypatch  # noqa: F811
):
    """The transcript's directory is synced under the lock, then the row is published."""
    from kiro_crew import atomic_write
    from kiro_crew.dashboard.slot_persistence import write_guards

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    calls: list[tuple[str, object]] = []
    real_dir, real_publish = atomic_write.fsync_dir, write_guards.publish_swap

    def sync_dir(path, **kw):
        # The answer path's own sync: the card store's write may name the same folder.
        if sys._getframe(1).f_code.co_filename == decision_cards_gate.__file__:
            calls.append(("dir", str(path)))
        return real_dir(path, **kw)

    def publish(s, swap):
        calls.append(("publish", swap.added[0]["role"]))
        return real_publish(s, swap)

    monkeypatch.setattr(atomic_write, "fsync_dir", sync_dir)
    monkeypatch.setattr(write_guards, "publish_swap", publish)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    at = calls.index(("publish", "user"))
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    transcript = state.conversation_log._path(slot_history_key(slot))
    assert at > 0 and calls[at - 1] == ("dir", str(transcript.parent))
