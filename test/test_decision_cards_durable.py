"""A card is listed and pushed only in the state the store's file holds.

A change whose write fails stays in memory and is written again shortly; until then
every read and every push shows the card as the file last held it, and the change is
pushed once the retry write lands.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_decision_cards import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _decision_rows,
    _open,
    _store,
    _stored_status,
    env,
)

from kiro_crew.dashboard import decision_cards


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
    rec = _open(state, slot)
    store.reserve(rec["card_id"])
    assert await store.flush(strict=True) is True
    real_write = decision_cards._write_locked
    _failing_writes(monkeypatch)
    assert store.release(rec["card_id"]) is True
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
async def test_a_settle_whose_write_failed_lists_nothing_and_a_restart_settles_it(
    env, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, _, frames, app = env
    rec = _open(state, slot)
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
async def test_an_open_a_running_write_already_saved_is_not_dropped_by_its_own_failed_write(
    tmp_path, monkeypatch
):
    """An open lands while another write waits for the store key: that write saves it,
    so the open's own write has nothing left to do and a disk error then drops nothing."""
    from test_decision_cards import KEY, _fields

    holder: dict = {}

    def key_that_lets_an_open_in() -> bytes:
        if "rec" not in holder:
            holder["rec"], _ = holder["store"].open_card(
                slot_key="member-ada",
                owner_kind=decision_cards.OWNER_BOT,
                owner_name="ada",
                session_key="dashboard:member-ada",
                fields=_fields(),
                pending=True,
            )
        return KEY

    store = decision_cards.DecisionCardStore(
        tmp_path / "decision_cards.json", key=key_that_lets_an_open_in
    )
    holder["store"] = store
    await store.warm()
    store._dirty("0" * 32)
    assert await store.flush() is True
    card_id = holder["rec"]["card_id"]
    assert card_id in _stored_status(tmp_path)
    _failing_writes(monkeypatch)
    assert await store.flush(strict=True) is True
