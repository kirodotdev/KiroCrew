"""Decision cards sit behind the ``decision_cards`` Feature Preview, off by default.

Off, a gateway behaves as one without the feature: every decision-card route and the
``decision_card`` answer origin refuse with ``decision_cards_preview_off`` before the
store is read, nothing settles, and ``decision_cards.json`` is neither read nor
written. The switch is read through the real config path (``preview_on``).
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    OPEN,
    _answer,
    _bot,
    _decision_rows,
    _locked,
    _open,
    _stored_status,
    _user_rows,
    bot_session,
    env,
)

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import decision_cards, decision_cards_recent

CARD = "0" * 32


def _switch(on: bool) -> None:
    """Set the preview on the config ``env`` serves (``KiroCrewConfig.load`` is patched)."""
    KiroCrewConfig.load().dashboard.feature_previews = {decision_cards.PREVIEW: True} if on else {}


@pytest.fixture
def no_store_read(monkeypatch):
    """Fail any read of the store's file, and record whether the store was warmed."""
    warmed: list[bool] = []

    def refuse(_path):
        raise AssertionError("decision_cards.json was read with the preview off")

    async def warm(self):
        warmed.append(True)
        raise AssertionError("the decision card store was loaded with the preview off")

    monkeypatch.setattr(decision_cards, "_read_store", refuse)
    monkeypatch.setattr(decision_cards.DecisionCardStore, "warm", warm)
    return warmed


def test_the_switch_is_off_by_default_and_read_from_the_config():
    cfg = KiroCrewConfig()
    assert decision_cards.enabled(cfg) is False
    cfg.dashboard.feature_previews = {decision_cards.PREVIEW: True}
    assert decision_cards.enabled(cfg) is True
    # Only an exact True turns it on.
    cfg.dashboard.feature_previews = {decision_cards.PREVIEW: "true"}
    assert decision_cards.enabled(cfg) is False


@pytest.mark.asyncio
async def test_off_every_route_refuses_before_the_store_is_read(
    env, bot_session, tmp_path, no_store_read, monkeypatch  # noqa: F811
):
    for read in ("waiting_answers", "recent_answers"):
        monkeypatch.setattr(decision_cards_recent, read, MagicMock(side_effect=AssertionError))
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    _switch(False)
    async with TestClient(TestServer(app)) as client:
        calls = [
            client.get("/api/decision-cards"),
            client.get("/api/decision-cards/recent"),
            client.get(f"/api/decision-cards/{CARD}/frame"),
            client.post("/api/agent-decision/open", json=OPEN, headers=_bot()),
            client.post(f"/api/agent-decision/{CARD}/withdraw", headers=_bot()),
        ]
        for call in calls:
            resp = await call
            assert resp.status == 404
            assert (await resp.json())["code"] == decision_cards.CODE_PREVIEW_OFF
    assert no_store_read == []
    assert frames == []
    assert not (tmp_path / "decision_cards.json").exists()


@pytest.mark.asyncio
async def test_off_a_decision_card_answer_is_refused_and_nothing_runs(
    env, tmp_path, no_store_read  # noqa: F811
):
    state, slot, _, turns, _, app = env
    _switch(False)
    body = {
        "slot": slot.key,
        "origin": decision_cards.ANSWER_ORIGIN,
        "decision": {"card_id": CARD, "answer_id": "a"},
    }
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=body)
        assert resp.status == 404
        assert (await resp.json())["code"] == decision_cards.CODE_PREVIEW_OFF
    assert _user_rows(slot) == [] and turns == []
    assert no_store_read == []
    assert not (tmp_path / "decision_cards.json").exists()


@pytest.mark.asyncio
async def test_off_a_persons_own_message_is_sent_as_before(
    env, tmp_path, no_store_read  # noqa: F811
):
    state, slot, _, turns, _, app = env
    _switch(False)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "hello"})
        assert resp.status == 200
        await asyncio.sleep(0)
    assert [r["content"] for r in _user_rows(slot)] == ["hello"]
    assert len(turns) == 1
    assert no_store_read == []
    assert not (tmp_path / "decision_cards.json").exists()


@pytest.mark.asyncio
async def test_off_no_settle_is_scheduled_and_a_pending_one_reads_nothing(
    env, no_store_read  # noqa: F811
):
    state, *_ = env
    _switch(False)
    # Startup (session restore, the deferred-thread retry) calls this with 0.0.
    decision_cards.schedule_settle(state, 0.0)
    assert getattr(state, "_decision_card_settle_timer", None) is None
    # A settle armed before the switch went off stops without reading the store.
    assert await decision_cards.settle_sending(state) is False
    await decision_cards.publish(state)
    assert no_store_read == []


@pytest.mark.asyncio
async def test_turning_the_switch_on_settles_as_startup_would(env):  # noqa: F811
    """The config applier: off to on arms the settle; a change that leaves it on does not."""
    from types import SimpleNamespace

    state, *_ = env
    off = KiroCrewConfig()
    on = KiroCrewConfig()
    on.dashboard.feature_previews = {decision_cards.PREVIEW: True}
    _switch(True)
    decision_cards.on_preview_change(state, SimpleNamespace(old=on, new=on))
    assert getattr(state, "_decision_card_settle_timer", None) is None
    decision_cards.on_preview_change(state, SimpleNamespace(old=off, new=on))
    timer = state._decision_card_settle_timer
    assert timer is not None
    timer.cancel()


@pytest.mark.asyncio
async def test_a_release_made_while_off_is_written_and_shown_once_it_is_on(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, frames, _ = env
    _switch(True)
    store = decision_cards.store_for(state)
    # As the gateway does before any change: the startup read, once.
    await store.warm()
    rec = await _open(state, slot)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush()
    _switch(False)
    # Chat admission refused the answer after the switch went off.
    await decision_cards.publish(state, lambda: store.release(rec["card_id"]))
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    assert decision_cards.listing(state)["cards"] == []
    _switch(True)
    # What turning it on runs (``on_preview_change`` arms this settle).
    await decision_cards.settle_sending(state)
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}
    assert [c["card_id"] for c in decision_cards.listing(state)["cards"]] == [rec["card_id"]]
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_on_the_startup_settle_is_scheduled(env):  # noqa: F811
    state, *_ = env
    _switch(True)
    decision_cards.schedule_settle(state, 0.0)
    timer = state._decision_card_settle_timer
    assert timer is not None
    timer.cancel()


@pytest.mark.asyncio
async def test_cards_open_when_the_switch_goes_off_wait_untouched_until_it_is_on(
    env, tmp_path  # noqa: F811
):
    state, slot, _, turns, frames, app = env
    _switch(True)
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    saved = (tmp_path / "decision_cards.json").read_bytes()
    _switch(False)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards")
        assert listed.status == 404
        answer = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert answer.status == 404
        assert (await answer.json())["code"] == decision_cards.CODE_PREVIEW_OFF
        # A timer that fires now (expiry, a retried write) writes nothing.
        await _locked(
            decision_cards.store_for(state), decision_cards.store_for(state)._change, "f" * 32
        )
        await decision_cards.publish(state)
        assert (tmp_path / "decision_cards.json").read_bytes() == saved
        assert frames == []
        assert _user_rows(slot) == [] and turns == []

        _switch(True)
        listed = await client.get("/api/decision-cards")
        assert [c["card_id"] for c in (await listed.json())["cards"]] == [rec["card_id"]]
        answer = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert answer.status == 200
        await asyncio.sleep(0)
    assert len(_decision_rows(slot)) == 1 and len(turns) == 1
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    timer = getattr(state, "_decision_card_settle_timer", None)
    if timer is not None:
        timer.cancel()
