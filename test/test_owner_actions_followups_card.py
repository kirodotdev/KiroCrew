"""Owner actions on the dashboard card: Decline, restarts, repeats and the store (#58639 follow-ups)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from change_cards_helpers import _propose
from test_owner_actions_card import BY_OWNER, _card, acting  # noqa: F401

from kiro_crew import change_card_owner_action as card_kind
from kiro_crew.dashboard import change_cards as card_mod
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.owner_actions import cards
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import Answerer


@pytest.mark.asyncio
async def test_a_decline_is_the_owners_no_only_once_it_is_saved(tmp_path, monkeypatch) -> None:
    store = CardStore(tmp_path / "cards.json")
    rec = _propose(store)
    rec["kind"] = card_kind.KIND_OWNER_ACTION
    monkeypatch.setattr(card_mod, "card_store_for", lambda _state: store)
    req = cards._request_from_card(_card())
    req.card_id = rec["id"]
    store.cancel(rec, rec["revision"])
    assert await cards.CARRIER.still_open(SimpleNamespace(), req) is None
    await store.flush(strict=True)
    ended = await cards.CARRIER.still_open(SimpleNamespace(), req)
    assert ended is not None and ended["state"] == flow.DECLINED


def test_a_press_after_a_restart_registers_its_request_before_waiting(
    acting, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew.owner_actions import request_kinds

    state = SimpleNamespace()
    seen: list[Any] = []
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    facts = acting[0]

    async def resolve(st: Any, args: dict, app: str) -> dict:
        seen.append(flow.find(state, "0123456789ab"))
        return dict(facts)

    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    status, _body = asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))
    assert status == 200 and len(seen) == 1 and seen[0] is not None


def test_a_repeat_joins_the_card_it_found_even_when_it_settles_meanwhile(monkeypatch) -> None:
    card = {**_card(), "status": "applied", "expires_at": 4e12}
    store = SimpleNamespace(get=lambda cid: card, open_duplicate=lambda *a: None)
    monkeypatch.setattr(card_mod, "card_store_for", lambda _state: store)
    req = cards._request_from_card(_card(request_id="ba9876543210"))
    req.card_id = "cc_1"
    found = asyncio.run(cards.CARRIER.standing(SimpleNamespace(), req))
    assert found is not None and found.id == "0123456789ab"


def test_a_duplicate_refusal_names_the_card_it_repeats() -> None:
    store = CardStore(None)
    first = _propose(store)
    with pytest.raises(card_mod.CardError) as refused:
        _propose(store)
    assert refused.value.code == "duplicate_card" and refused.value.card_id == first["id"]


def test_a_repeat_press_keeps_the_first_presser(acting, monkeypatch) -> None:  # noqa: F811
    named: list[Any] = []
    store = SimpleNamespace(add_result_data=lambda cid, key, value: named.append(value))
    monkeypatch.setattr(card_mod, "card_store_for", lambda _state: store)
    state = SimpleNamespace()
    asyncio.run(cards.perform_card(state, _card(), by=BY_OWNER))
    later = Answerer(caller="someone-else", host_owner=False)
    status, body = asyncio.run(cards.perform_card(state, _card(), by=later))
    assert (status, body["code"]) == (409, cards.ALREADY_ANSWERED)
    assert [n["caller"] for n in named] == [BY_OWNER.caller]


@pytest.mark.asyncio
async def test_the_cards_line_is_read_off_the_event_loop(monkeypatch) -> None:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards_readers as readers

    where: list[bool] = []

    def preview(*_args: Any) -> dict[str, Any]:
        where.append(threading.current_thread() is threading.main_thread())
        return {}

    async def nothing(*_args: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(readers, "read_state", nothing)
    monkeypatch.setattr(readers, "read_context", nothing)
    monkeypatch.setattr(readers, "check_preview_text", lambda preview: None)
    monkeypatch.setattr(catalog, "build_preview", preview)
    await readers.build(card_kind.KIND_OWNER_ACTION, {}, state=None, app=None)
    assert where == [False]


@pytest.mark.asyncio
async def test_the_cards_parameters_are_checked_off_the_event_loop(monkeypatch) -> None:
    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.handlers import change_cards as routes
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

    where: list[bool] = []

    def check(kind: str, params: Any) -> Any:
        where.append(threading.current_thread() is threading.main_thread())
        raise routes.CardError(400, "stop_here", "enough")

    monkeypatch.setattr(catalog, "validate_params", check)
    monkeypatch.setattr(routes, "_propose_refusal", lambda *a: None, raising=False)
    state = SimpleNamespace(get_slot=lambda key: SimpleNamespace(_app=""))
    with pytest.raises(routes.CardError):
        await propose_in_slot(
            state, "s1", "dashboard:s1", kind=card_kind.KIND_OWNER_ACTION, params={}, reason=""
        )
    assert where == [False]


def test_a_card_that_could_not_be_saved_gives_back_the_cards_it_pruned(monkeypatch) -> None:
    monkeypatch.setattr(card_mod, "MAX_STORED_CARDS", 1)
    store = CardStore(None)
    old = _propose(store)
    old["status"] = "failed"
    monkeypatch.setattr(CardStore, "_evictable", lambda self, rec: rec["id"] == old["id"])
    new = _propose(store, params={"path": "chat.verbosity", "value": "brief"})
    assert [r for r in (old["id"], new["id"]) if r in store._cards] == [new["id"]]
    store.discard(new["id"])
    assert list(store._cards) == [old["id"]]
