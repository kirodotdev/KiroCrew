"""A crew log growth that lands while a generation is being published still re-binds the card.

A generation folds the numbers AGAIN after its model call and publishes them. Growth that
arrives after that read but before the publish was lost: for a session's first card the
refresher ignores growth (no card has a payload yet), and on a later card the refresher's
newer numbers are overwritten by the generation's older ones. Either way the card keeps the
older numbers until some later event. Counted here: the value the card shows against the
value the fold holds once every task has settled. No sleeps; the one wait is a signal.
"""

import asyncio
import threading

import pytest
from dynamic_dashboard_cards_helpers import _seeded_session_tree  # noqa: F401
from dynamic_dashboard_cards_helpers import lifecycle_fixture  # noqa: F401
from dynamic_dashboard_cards_helpers import _settle

from kiro_crew.dashboard.dynamic_cards import CardBudget


def _reads(turns: int) -> dict:
    return {
        "status": {"lifecycle": "open", "turns_completed": turns},
        "usage": {},
        "approvals": {},
        "work": {"items": [{"state": "open", "status": "progress"}], "omitted": 0},
    }


def _wire(lifecycle, monkeypatch):
    from kiro_crew.crew_log import projection
    from kiro_crew.dashboard import card_lifecycle

    service, slot, state = lifecycle
    service.publisher.budget = CardBudget(debounce=0, per_session=0)
    state.serving_loop = asyncio.get_running_loop()
    fold = {"now": _reads(2)}
    monkeypatch.setattr(card_lifecycle, "_read_card_folds", lambda key: fold["now"])
    monkeypatch.setattr(projection, "slot_of_session", lambda unit: "one" if unit == "u" else "")
    calls: list[str] = []

    async def generate(*args, **kwargs):
        calls.append(kwargs["crew_log_session_key"])
        return '{"html":"<p>status</p>","data":{}}'

    monkeypatch.setattr(card_lifecycle, "run_bg_oneliner", generate)
    return service, slot, state, fold, calls


@pytest.mark.asyncio
async def test_growth_while_the_first_card_publishes_reaches_the_card(lifecycle, monkeypatch):
    from kiro_crew.dashboard import card_lifecycle

    service, slot, state, fold, calls = _wire(lifecycle, monkeypatch)
    original = card_lifecycle._root_card_output

    def output_then_grow(*args, **kwargs):
        # Runs in the generation's finish step, AFTER its fold read: the turn ends now.
        payload = original(*args, **kwargs)
        fold["now"] = _reads(3)
        service.log_grew("u")
        return payload

    monkeypatch.setattr(card_lifecycle, "_root_card_output", output_then_grow)
    service.notify(slot, "user")
    await _settle(state)

    assert calls == ["dashboard:one"]
    card = (await service.read(slot))["card"]
    assert card["data"]["turns"] == "3 turns finished", card["data"]["turns"]
    await service.shutdown()


@pytest.mark.asyncio
async def test_a_refresh_during_a_later_publish_is_not_overwritten(lifecycle, monkeypatch):
    from kiro_crew.dashboard import card_lifecycle

    service, slot, state, fold, calls = _wire(lifecycle, monkeypatch)
    service.notify(slot, "user")
    await _settle(state)
    assert (await service.read(slot))["card"]["data"]["turns"] == "2 turns finished"

    refreshed = threading.Event()
    original_refresh = service._refresh_numbers

    async def refresh_and_signal(key):
        await original_refresh(key)
        entry = service.publisher.entries.get(key)
        if entry is not None and entry.payload and entry.payload["data"]["turns"].startswith("4 "):
            refreshed.set()

    monkeypatch.setattr(service, "_refresh_numbers", refresh_and_signal)
    original = card_lifecycle._root_card_output

    def output_then_grow(*args, **kwargs):
        payload = original(*args, **kwargs)
        fold["now"] = _reads(4)
        service.log_grew("u")
        # The refresher re-binds the card to 4 before this generation publishes its 3.
        assert refreshed.wait(60), "the refresher never re-bound the card"
        return payload

    fold["now"] = _reads(3)
    monkeypatch.setattr(card_lifecycle, "_root_card_output", output_then_grow)
    service.notify(slot, "done")
    await _settle(state)

    assert calls == ["dashboard:one", "dashboard:one"]
    card = (await service.read(slot))["card"]
    assert card["data"]["turns"] == "4 turns finished", card["data"]["turns"]
    await service.shutdown()


@pytest.mark.asyncio
async def test_a_raising_post_publish_step_leaves_the_worker_publishing(
    lifecycle, monkeypatch, caplog
):
    from types import SimpleNamespace

    service, slot, state, fold, calls = _wire(lifecycle, monkeypatch)
    other = SimpleNamespace(
        key="two",
        _dashboard_card_identity="owner-two",
        memory_mode="persistent",
        messages=list(slot.messages),
    )
    state._slots["two"] = other
    raised: list[str] = []

    def broken(key):
        raised.append(key)
        raise RuntimeError("re-bind broke")

    service.publisher.published = broken
    service.notify(slot, "user")
    service.notify(other, "user")
    await _settle(state)

    # The first publish's step raised, and the same worker still published the next card.
    assert raised == ["one", "two"]
    assert calls == ["dashboard:one", "dashboard:two"]
    assert (await service.read(other))["card"]["data"]["turns"] == "2 turns finished"
    assert service.worker.done() and service.worker.exception() is None
    assert "post-publish step failed" in caplog.text
    await service.shutdown()
