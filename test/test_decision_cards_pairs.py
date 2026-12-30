"""Which list a tab ends on, for every ordered pair of whole gateway events.

The rule: a tab keeps the gateway's newest list, by ``(epoch, seq)``
(``applyDecisionCards`` in the dashboard). So the gateway must (1) never hand out two
different lists under one version, (2) never hand out a lower version after a higher
one, and (3) tell the tabs every change it keeps, so the newest list a tab was handed is
what the store holds. This walks each ordered pair of events (a read, a frame, an open,
an answer, a refused answer's release, the preview turned off, turned back on) in both
orders, through the calls the routes and the chat send make, and checks all three.
Events that run at the same time are ``test_decision_cards_interleave.py``'s.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _fields,
    _filed_cards,
    env,
)

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import decision_cards

OPEN_A = "a" * 32
SENT_S = "5" * 32
NEW_N = "e" * 32


def _switch(on: bool) -> None:
    KiroCrewConfig.load().dashboard.feature_previews = {decision_cards.PREVIEW: True} if on else {}


def _on() -> bool:
    return decision_cards.enabled()


async def _new_card(store, slot, card_id: str) -> None:
    await store.open_saved(
        slot_key=slot.key,
        owner_kind=decision_cards.OWNER_BOT,
        owner_name=slot.agent,
        session_key=f"dashboard:{slot.key}",
        fields=_fields(),
        card_id=card_id,
    )


async def _read(state, slot, seen) -> None:
    # ``GET /api/decision-cards``: refused before the store while the preview is off.
    if _on():
        seen.append(decision_cards.listing(state))


async def _frame(state, slot, seen) -> None:
    # A timer's publish (expiry, a retried write).
    await decision_cards.publish(state)


async def _open(state, slot, seen) -> None:
    # ``POST /api/agent-decision/open``: refused while off.
    if _on():
        await _new_card(decision_cards.store_for(state), slot, NEW_N)
        await decision_cards.publish(state)


async def _answer(state, slot, seen) -> None:
    # The answer's reservation in ``POST /api/chat``: refused while off.
    if _on() and await decision_cards.store_for(state).reserve_saved(OPEN_A):
        await decision_cards.publish(state)


async def _release(state, slot, seen) -> None:
    # Chat admission refused an answer already reserved (``after_chat_send``); this can
    # land after the preview went off.
    store = decision_cards.store_for(state)
    await decision_cards.publish(state, lambda: [store.release(c) for c in (SENT_S, OPEN_A)])


async def _off(state, slot, seen) -> None:
    _switch(False)


async def _turn_on(state, slot, seen) -> None:
    # What the ``dashboard.feature_previews`` applier arms (``on_preview_change``).
    if not _on():
        _switch(True)
        await decision_cards.settle_sending(state)


EVENTS = {
    "read": _read,
    "frame": _frame,
    "open": _open,
    "answer": _answer,
    "release": _release,
    "off": _off,
    "on": _turn_on,
}
PAIRS = list(itertools.permutations(EVENTS, 2))


def _file(state) -> dict[str, str]:
    path = decision_cards.store_for(state)._path
    return {cid: rec["status"] for cid, rec in _filed_cards(path).items()}


def test_every_ordered_pair_is_walked():
    assert len(PAIRS) == len(EVENTS) * (len(EVENTS) - 1)
    assert set(PAIRS) == {(b, a) for a, b in PAIRS}


@pytest.mark.asyncio
@pytest.mark.parametrize("first,second", PAIRS, ids=[f"{a}-then-{b}" for a, b in PAIRS])
async def test_a_tab_ends_on_what_the_store_holds(env, first, second):  # noqa: F811
    state, slot, _, _, frames, _ = env
    store = decision_cards.store_for(state)
    await store.warm()
    # One open card and one being answered, on disk, and the tabs told.
    await _new_card(store, slot, OPEN_A)
    await _new_card(store, slot, SENT_S)
    assert await store.reserve_saved(SENT_S)
    await decision_cards.publish(state)
    # Every list handed to a tab, in the order it was handed: frames and reads.
    handed: list[dict[str, Any]] = [d for kind, d in frames if kind == decision_cards.WS_EVENT]
    try:
        # The switch ends on, as the person leaves it, and that turn-on settles.
        for name in (first, second, "on"):
            mark = len(frames)
            await EVENTS[name](state, slot, handed)
            handed.extend(d for kind, d in frames[mark:] if kind == decision_cards.WS_EVENT)
        versions = [(d["epoch"], d["seq"]) for d in handed]
        # (1) One version, one list.
        by_version: dict[tuple[int, int], list[str]] = {}
        for d, key in zip(handed, versions):
            ids = [c["card_id"] for c in d["cards"]]
            assert by_version.setdefault(key, ids) == ids, (key, by_version[key], ids)
        # (2) Never a lower version after a higher one.
        assert versions == sorted(versions), versions
        # (3) The newest list a tab was handed is what the store holds, and the file
        # holds what memory does.
        newest = handed[-1]
        truth = decision_cards.listing(state)
        assert [c["card_id"] for c in newest["cards"]] == [c["card_id"] for c in truth["cards"]]
        assert not store.held_back()
        assert _file(state) == {cid: rec["status"] for cid, rec in store._cards.items()}
    finally:
        for name in ("_decision_card_expiry_timer", "_decision_card_retry_timer"):
            timer = getattr(state, name, None)
            if timer is not None:
                timer.cancel()
