"""A chat that joined the restart card continues it as its own, and joins run one at a time.

``learn-cron-dashboard.md``, "The restart card". The card's record names the chat
that raised it (``slot_key``); a chat whose change joined it is in ``shown_in``, and
the card keeps, per chat, whether that chat's ask came on a person's turn
(``PERSON_ASKS_KEY``). The gateway's turn that continues the card in a chat (after
the restart, after it did not restart, after a failed press or an Undo) may raise the
next card the request needs when that chat's ask did. Two chats that ask at the same
time land on one card with both changes, and a join built while the card moved is
refused instead of written over it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import change_cards_helpers
import pytest
import test_restart_card
from change_cards_helpers import SLOT
from guide_route_helpers import in_dashboard_turn
from test_chat_trust_restart_notice import home  # noqa: F401
from test_restart_card import (
    NOTE,
    OTHER,
    OTHER_PATH,
    RESTART_PATH,
    _agent,
    _ask,
    _boot,
    _BootState,
    _kept,
    _reload_store,
    _run,
)

from kiro_crew.change_card_restart import KIND_RESTART_GATEWAY, PERSON_ASKS_KEY
from kiro_crew.dashboard import card_continuation
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard import pending_restart
from kiro_crew.dashboard.change_cards import STATUS_FAILED, STATUS_UNDONE, CardError, CardStore
from kiro_crew.dashboard.chat_utils_injected_rows import GATEWAY_PROMPT_INJECT_KINDS
from kiro_crew.dashboard.handlers import guide_turn_origin
from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import await_until

world = change_cards_helpers.world
restart_world = test_restart_card.restart_world
turns = test_restart_card.turns

THIRD = "chat-3"
THIRD_PATH = "knowledge.extraction_effort"


def _on(slot: Any, started: tuple[str, str, str, dict]) -> Any:
    """*slot* running the gateway turn *started* (as ``gateway_wake.start_turn`` got it)."""
    _key, _text, kind, meta = started
    slot._turn_user_sent = False
    slot._turn_row = {
        "role": "inject",
        "meta": {"injectKind": GATEWAY_PROMPT_INJECT_KINDS[kind], **meta},
    }
    return slot


def _may_raise_next(store: CardStore, state: Any, started: list) -> dict[str, bool]:
    """Each chat whose continuation was started: may that turn raise the next card?"""
    return {
        t[0]: guide_turn_origin.continues_a_persons_request(store, _on(state.get_slot(t[0]), t))
        for t in started
    }


def _applied_on_disk(restart_world, tmp_path) -> tuple[CardStore, dict]:
    """Chat 1 asks, chat 2 joins, chat 2 presses; the next image's store."""
    _store, card = test_restart_card._applied_card(restart_world, tmp_path)
    return _reload_store(tmp_path), card


# ── a joined chat's continuation ──


@pytest.mark.usefixtures("home")
def test_a_joined_chats_turn_after_the_restart_may_raise_the_next_card(
    restart_world, tmp_path, turns
):
    store, card = _applied_on_disk(restart_world, tmp_path)
    _kept(card["id"], test_restart_card._asking(store, card))

    state = _boot(store, SLOT, OTHER)
    asyncio.run(pending_restart.continue_after_restart(state, frozenset()))

    assert _may_raise_next(store, state, turns) == {SLOT: True, OTHER: True}
    assert PERSON_ASKS_KEY not in store.public(store.get(card["id"]))


@pytest.mark.usefixtures("home")
def test_a_joined_chats_turn_after_a_later_start_may_raise_the_next_card(
    restart_world, tmp_path, turns
):
    """No restart record came back: the card reads its settings back at the later boot."""
    store, card = _applied_on_disk(restart_world, tmp_path)

    state = _boot(store, SLOT, OTHER)
    asyncio.run(pending_restart.continue_after_restart(state, frozenset()))

    restart = store.get(card["id"])["result"]["restart"]
    assert restart["code"] == pending_restart.LATER_CODE
    assert _may_raise_next(store, state, turns) == {SLOT: True, OTHER: True}


@pytest.mark.parametrize("status", [STATUS_FAILED, STATUS_UNDONE])
def test_a_joined_chats_turn_after_a_failed_press_or_an_undo_may_raise_the_next_card(
    restart_world, tmp_path, turns, status
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        return await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="")

    card = _run(restart_world, store, body)
    store.get(card["id"])["status"] = status
    state = _BootState(store, SLOT, OTHER)

    for key in (SLOT, OTHER):
        card_continuation._start(state, state.get_slot(key))

    assert _may_raise_next(store, state, turns) == {SLOT: True, OTHER: True}


def test_a_joined_chats_continuation_raises_the_next_card_through_the_route(
    restart_world, tmp_path
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        card = await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="")
        slot = c.server.app["state"].get_slot(OTHER)
        _on(slot, (OTHER, "", "card_result", {"cardIds": [card["id"]]}))
        r = await c.post(
            "/api/cards/agent/propose",
            json={"kind": "setting.change", "params": {"path": "chat.tone", "value": "warm"}},
            headers=_agent(OTHER),
        )
        return r.status, await r.json()

    status, body = _run(restart_world, store, body)

    assert status == 200, body
    assert store.get(body["id"])["raised_on_person_turn"] is True


def test_a_chat_that_joined_on_no_persons_turn_may_not_raise_the_next_card(
    restart_world, tmp_path, turns
):
    """The gateway's own join (no person asked in that chat) gives that chat nothing."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        state = c.server.app["state"]
        state.get_slot(OTHER)._turn_user_sent = False  # a turn the gateway opened
        return await propose_in_slot(
            state,
            OTHER,
            f"dashboard:{OTHER}",
            kind="setting.change",
            params={"path": OTHER_PATH, "value": "plain"},
            reason="the gateway's own change",
        )

    card = _run(restart_world, store, body)
    rec = store.get(card["id"])
    assert OTHER in rec["params"]["asking"] and OTHER not in (rec.get(PERSON_ASKS_KEY) or ())
    rec["status"] = STATUS_FAILED
    state = _BootState(store, SLOT, OTHER)

    for key in (SLOT, OTHER):
        card_continuation._start(state, state.get_slot(key))

    assert _may_raise_next(store, state, turns) == {SLOT: True, OTHER: False}


# ── one join at a time ──


def _gate_the_first_build(monkeypatch) -> tuple[asyncio.Event, asyncio.Event]:
    """The first card build waits for ``release``; ``building`` is set once it waits."""
    real = cards.build
    building, release = asyncio.Event(), asyncio.Event()
    calls = {"n": 0}

    async def build(kind, params, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            building.set()
            await await_until(release, what="the release of the first build")
        return await real(kind, params, **kw)

    monkeypatch.setattr(cards, "build", build)
    return building, release


class _CountedLock(asyncio.Lock):
    """The store's join lock, telling the test when a second join waits on it."""

    def __init__(self) -> None:
        super().__init__()
        self.second = asyncio.Event()
        self.tries = 0

    async def acquire(self) -> bool:
        self.tries += 1
        if self.tries == 2:
            self.second.set()
        return await super().acquire()


def _join(state: Any, slot_key: str, path: str, value: str) -> Any:
    return pending_restart.join(
        state,
        slot_key,
        f"dashboard:{slot_key}",
        change={"path": path, "value": value},
        note="",
        reason="asked",
        raised_on_person_turn=True,
    )


@pytest.mark.parametrize("pending", [False, True], ids=["no-card-yet", "card-waiting"])
def test_two_chats_asking_at_once_share_one_card_with_both_changes(
    restart_world, tmp_path, monkeypatch, pending
):
    monkeypatch.setattr(
        pending_restart,
        "_requires_restart",
        lambda p: p.get("path") in (RESTART_PATH, OTHER_PATH, THIRD_PATH),
    )
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        state = c.server.app["state"]
        state._slots[THIRD] = in_dashboard_turn(_ChatSlot(THIRD))
        if pending:
            await _ask(c)
        await store.warm()
        lock = store._restart_join_lock = _CountedLock()
        building, release = _gate_the_first_build(monkeypatch)
        first = asyncio.ensure_future(_join(state, OTHER, OTHER_PATH, "plain"))
        await await_until(building, what="the first build")
        second = asyncio.ensure_future(_join(state, THIRD, THIRD_PATH, "high"))
        await await_until(lock.second, what="the second join at the lock")
        release.set()
        return await await_until(asyncio.gather(first, second), what="both joins")

    first, second = _run(restart_world, store, body)

    restart_cards = [r for r in store.pending(None) if r["kind"] == KIND_RESTART_GATEWAY]
    assert [r["id"] for r in restart_cards] == [first["id"]] and second["id"] == first["id"]
    rec = store.get(first["id"])
    assert {c["path"] for c in rec["params"]["changes"]} == {OTHER_PATH, THIRD_PATH} | (
        {RESTART_PATH} if pending else set()
    )
    assert set(rec["params"]["asking"]) == {OTHER, THIRD} | ({SLOT} if pending else set())


def test_a_join_built_while_the_card_was_declined_is_refused(restart_world, tmp_path, monkeypatch):
    """A Decline during the join's build: the join is refused, the card stays declined."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        state = c.server.app["state"]
        card = await _ask(c)
        building, release = _gate_the_first_build(monkeypatch)
        joining = asyncio.ensure_future(_join(state, OTHER, OTHER_PATH, "plain"))
        await await_until(building, what="the first build")
        rec = store.get(card["id"])
        store.cancel(rec, rec["revision"])
        release.set()
        try:
            await await_until(joining, what="the join")
        except CardError as exc:
            return card, exc
        return card, None

    card, refused = _run(restart_world, store, body)

    assert refused is not None and refused.status == 409, refused
    rec = store.get(card["id"])
    assert rec["status"] == "cancelled" and set(rec["params"]["asking"]) == {SLOT}


def test_a_join_built_while_the_card_was_revised_is_refused(restart_world, tmp_path, monkeypatch):
    """Another write moved the card's revision during the build: no write over it."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        state = c.server.app["state"]
        card = await _ask(c)
        building, release = _gate_the_first_build(monkeypatch)
        joining = asyncio.ensure_future(_join(state, OTHER, OTHER_PATH, "plain"))
        await await_until(building, what="the first build")
        rec = store.get(card["id"])
        preview, before, context = await cards.build(
            KIND_RESTART_GATEWAY, rec["params"], state=state, app=None
        )
        store.revise(
            rec,
            revision=rec["revision"],
            params=rec["params"],
            preview=preview,
            before=before,
            context=context,
            joined=True,
        )
        release.set()
        try:
            await await_until(joining, what="the join")
        except CardError as exc:
            return card, exc
        return card, None

    card, refused = _run(restart_world, store, body)

    assert refused is not None and refused.code == "stale_revision", refused
    assert set(store.get(card["id"])["params"]["asking"]) == {SLOT}
    assert NOTE in store.get(card["id"])["params"]["asking"][SLOT]
