"""A joined restart card is each asking chat's card: its row, its view, its outcome.

``learn-cron-dashboard.md``, "The restart card". When a second chat's change joins the
pending restart card, every chat that asked holds a row of the SAME card. The row
draws that live card, is redrawn when a later join revises it, and reads applied,
cancelled or expired with it; each chat's crew log and agent hear the outcome once.
Each chat's agent reads the card as its own chat sees it: only its own note, and a
sentence that says the card also holds another chat's change and which line is its own.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import change_cards_helpers
import pytest
import test_restart_card
from change_cards_helpers import OWNER, SLOT, Clock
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
    _press,
    _run,
)

from kiro_crew import mcp_guide
from kiro_crew.dashboard import card_continuation, chat_cards, mate_user_actions, pending_restart
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.state import _ChatSlot

world = change_cards_helpers.world
restart_world = test_restart_card.restart_world
turns = test_restart_card.turns

THIRD = "chat-3"
THIRD_PATH = "knowledge.extraction_effort"
OTHER_NOTE = "Run the tests."
TWO = "Apply 2 changes and restart Kiro Crew"
SHARED_LEAD = (
    "This restart card also holds 1 change another chat asked for. That is expected: one "
    "card holds every change that waits for a restart, and one press applies them all and "
    "restarts Kiro Crew once."
)


def _rows(w, card_id: str) -> dict[str, dict[str, Any]]:
    """Each chat's row of the card, as its conversation holds it (``meta.card``)."""
    out = {}
    for key, slot in w.app_state._slots.items():
        for m in slot.messages:
            card = (m.get("meta") or {}).get("card") or {}
            if card.get("id") == card_id:
                out[key] = card
    return out


def _seen(w, card_id: str) -> dict[str, tuple[str, str, str]]:
    return {k: (r["status"], r["title"], r["slot"]) for k, r in _rows(w, card_id).items()}


async def _join(c) -> dict[str, Any]:
    """Chat 1 asks, then chat 2 joins its card; chat 2's answer."""
    await _ask(c)
    return await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note=OTHER_NOTE)


# ── each asking chat's row ──


def test_each_asking_chat_holds_a_row_of_the_joined_card(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    card = _run(restart_world, store, _join)

    assert card["title"] == TWO
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("pending", TWO, SLOT),
        OTHER: ("pending", TWO, OTHER),
    }, "the first chat's row is redrawn with the joined title"


def test_a_later_join_redraws_every_asking_chats_row(restart_world, tmp_path, monkeypatch):
    monkeypatch.setattr(
        pending_restart,
        "_requires_restart",
        lambda p: p.get("path") in (RESTART_PATH, OTHER_PATH, THIRD_PATH),
    )
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        restart_world.app_state._slots[THIRD] = in_dashboard_turn(_ChatSlot(THIRD))
        await _join(c)
        return await _ask(c, slot=THIRD, path=THIRD_PATH, value="high", note="")

    card = _run(restart_world, store, body)

    three = "Apply 3 changes and restart Kiro Crew"
    assert card["revision"] == 3 and card["title"] == three
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("pending", three, SLOT),
        OTHER: ("pending", three, OTHER),
        THIRD: ("pending", three, THIRD),
    }


def _card_rows(w, key: str, card_id: str) -> list[tuple[int, str]]:
    """Where *key*'s conversation holds a row of the card, and each row's status."""
    return [
        (i, card["status"])
        for i, m in enumerate(w.app_state.get_slot(key).messages)
        if (card := (m.get("meta") or {}).get("card") or {}).get("id") == card_id
    ]


@pytest.mark.parametrize("asker", [SLOT, OTHER], ids=["the-raising-chat", "a-joined-chat"])
def test_a_chat_asking_again_meets_the_card_again_at_the_end_of_its_chat(
    restart_world, tmp_path, asker
):
    """A repeated ask draws the waiting card again below it, as a repeated proposal does
    (``a-repeated-card-proposal-shows-the-waiting-card-again``)."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        restart_world.app_state.get_slot(asker).append("assistant", "Working on it.")
        path = RESTART_PATH if asker == SLOT else OTHER_PATH
        await _ask(c, slot=asker, path=path, value="ultra-brief" if asker == SLOT else "plain")
        return card

    card = _run(restart_world, store, body)

    messages = restart_world.app_state.get_slot(asker).messages
    rows = _card_rows(restart_world, asker, card["id"])
    assert len(rows) == 2 and rows[-1] == (len(messages) - 1, "pending"), rows
    assert [len(_card_rows(restart_world, k, card["id"])) for k in (SLOT, OTHER) if k != asker] == [
        1
    ], "only the chat that asked again draws it again"


def test_a_chat_asking_again_after_its_decline_meets_a_live_card_and_its_declined_row_stays(
    restart_world, tmp_path
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        r = await c.post(
            f"/api/cards/{card['id']}/cancel",
            json={"revision": card["revision"], "slot": OTHER},
            headers=OWNER,
        )
        assert r.status == 200, await r.text()
        restart_world.app_state.get_slot(OTHER).append("assistant", "Declined, asking again.")
        again = await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note="")
        # A later revision folds into the newest row only.
        await _ask(c, slot=SLOT, path=RESTART_PATH, value="brief", note="")
        return again

    card = _run(restart_world, store, body)

    messages = restart_world.app_state.get_slot(OTHER).messages
    rows = _card_rows(restart_world, OTHER, card["id"])
    assert [status for _i, status in rows] == ["cancelled", "pending"], rows
    assert rows[-1][0] == len(messages) - 1


WHY = "You asked for shorter answers."


async def _ask_why(c, slot: str, path: str, value: str, why: str) -> dict[str, Any]:
    r = await c.post(
        "/api/cards/agent/propose",
        json={"kind": "setting.change", "params": {"path": path, "value": value}, "reason": why},
        headers=_agent(slot),
    )
    assert r.status == 200, await r.text()
    return await r.json()


@pytest.mark.parametrize("path", [OTHER_PATH, RESTART_PATH], ids=["another", "same"])
def test_each_chats_reason_stays_its_own_once_another_chat_joins(
    restart_world, tmp_path, monkeypatch, path
):
    """The card's own reason is one chat's only while one chat asks; joined, each
    reason is kept per chat (``params.reasons``) and shown beside that chat's rows."""
    monkeypatch.setattr(
        pending_restart,
        "_requires_restart",
        lambda p: p.get("path") in (RESTART_PATH, OTHER_PATH, THIRD_PATH),
    )
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        first = await _ask_why(c, SLOT, RESTART_PATH, "ultra-brief", WHY)
        again = await _ask_why(c, SLOT, THIRD_PATH, "high", "And deeper notes.")
        joined = await _ask_why(c, OTHER, path, "plain", "You asked for a plain style.")
        return first, again, joined

    first, again, joined = _run(restart_world, store, body)

    assert first["reason"] == again["reason"] == WHY, "one chat's card keeps its reason"
    assert joined["id"] == first["id"] and joined["reason"] == ""
    rec = store.get(first["id"])
    assert rec["reason"] == "", "chat 1's reason is not chat 2's"
    assert rec["params"]["reasons"] == {SLOT: WHY, OTHER: "You asked for a plain style."}


def test_one_press_moves_every_asking_chats_row_to_applied(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        # Pressed from the joining chat's card.
        assert all(s < 300 for s in await _press(c, card))
        return card

    card = _run(restart_world, store, body)

    assert restart_world.restarts == [{"force": True}]
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("applied", TWO, SLOT),
        OTHER: ("applied", TWO, OTHER),
    }


def test_a_decline_cancels_the_card_in_every_asking_chat(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        r = await c.post(
            f"/api/cards/{card['id']}/cancel", json={"revision": card["revision"]}, headers=OWNER
        )
        assert r.status == 200, await r.text()
        return card

    card = _run(restart_world, store, body)

    assert restart_world.calls == [] and restart_world.restarts == []
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("cancelled", TWO, SLOT),
        OTHER: ("cancelled", TWO, OTHER),
    }


def test_the_joined_card_expires_in_every_asking_chat(restart_world, tmp_path):
    clock = Clock()
    store = CardStore(tmp_path / "c.json", clock=clock)

    async def body(c):
        card = await _join(c)
        clock.now = store.get(card["id"])["expires_at"] + 1
        r = await c.get(f"/api/cards/pending?slot={OTHER}", headers=OWNER)
        assert r.status == 200, await r.text()
        return card

    card = _run(restart_world, store, body)

    assert store.get(card["id"])["status"] == "expired"
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("expired", TWO, SLOT),
        OTHER: ("expired", TWO, OTHER),
    }


def test_each_asking_chats_crew_log_hears_the_card_once(restart_world, tmp_path, monkeypatch):
    from kiro_crew.crew_log import emit

    proposed: list[tuple[str, str]] = []
    finished: list[tuple[str, str, str]] = []
    monkeypatch.setattr(chat_cards, "_slot_sid", lambda slot: f"sid:{slot.key}")
    monkeypatch.setattr(
        emit, "on_card_proposed", lambda sid, **kw: proposed.append((sid, kw["card_id"]))
    )
    monkeypatch.setattr(
        emit,
        "on_card_finished",
        lambda sid, **kw: finished.append((sid, kw["card_id"], kw["status"])),
    )
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        await _press(c, card)
        return card

    card = _run(restart_world, store, body)

    cid = card["id"]
    assert sorted(proposed) == [(f"sid:{SLOT}", cid), (f"sid:{OTHER}", cid)]
    assert sorted(finished) == [(f"sid:{SLOT}", cid, "applied"), (f"sid:{OTHER}", cid, "applied")]


# ── each asking chat's agent ──


def test_each_asking_chat_hears_the_outcome_once(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        await c.post(
            f"/api/cards/{card['id']}/cancel", json={"revision": card["revision"]}, headers=OWNER
        )
        return card

    card = _run(restart_world, store, body)

    for key in (OTHER, SLOT):
        assert store.unheard_ids(key) == [card["id"]]
        assert [o["status"] for o in store.take_unreported(key)] == ["cancelled"]
        assert store.take_unreported(key) == [] and store.unheard_ids(key) == []
    assert store.unheard_ids(THIRD) == []
    asyncio.run(store.flush(strict=True))
    reloaded = CardStore(tmp_path / "c.json")
    assert reloaded.get(card["id"])["status"] == "cancelled"
    assert reloaded.unheard_ids(OTHER) == [], "what a chat heard survives a restart"


def test_the_joined_card_stays_while_any_asking_chat_is_open(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    card = _run(restart_world, store, _join)

    assert store.retire_closed_slots(lambda key: key == OTHER) == []
    assert store.holds_open_card(OTHER) and {SLOT, OTHER} <= store.slots_with_open_cards()
    assert [c["id"] for c in store.retire_closed_slots(lambda key: False)] == [card["id"]]
    assert store.get(card["id"])["status"] == "cancelled"


def test_a_restart_card_that_did_not_apply_continues_every_asking_chat(monkeypatch):
    scheduled: list[str] = []
    monkeypatch.setattr(card_continuation, "_schedule", lambda _s, slot: scheduled.append(slot.key))
    state = _BootState(CardStore(None), SLOT, OTHER, THIRD)
    card = {
        "id": "cc_restart",
        "kind": "restart.gateway",
        "slot_key": SLOT,
        "params": {"asking": {SLOT: NOTE, OTHER: ""}},
    }

    card_continuation.after_outcome(state, card, mate_user_actions.CARD_APPLY_FAILED)
    assert scheduled == [SLOT, OTHER]

    scheduled.clear()
    card_continuation.after_outcome(state, card, mate_user_actions.CARD_APPLIED)
    assert scheduled == [], "an applied card restarts; the chats go on after it"


def test_a_joining_chats_agent_reads_its_own_line_among_the_other_chats(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        first = await _ask(c)
        second = await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note=OTHER_NOTE)
        views = {}
        for key in (SLOT, OTHER):
            r = await c.get("/api/cards/agent/status", headers=_agent(key))
            assert r.status == 200, await r.text()
            views[key] = await r.json()
        return first, second, views

    first, second, views = _run(restart_world, store, body)

    assert "shared_card" not in first and first["params"]["asking"] == {SLOT: NOTE}
    assert second["slot_key"] == OTHER
    assert second["params"] == {
        "changes": [
            {"path": RESTART_PATH, "value": "ultra-brief"},
            {"path": OTHER_PATH, "value": "plain"},
        ],
        "asking": {OTHER: OTHER_NOTE},
    }
    text = json.dumps(second)
    assert NOTE not in text and "asked_by" not in text, "another chat's note stays its own"
    assert second["shared_card"] == SHARED_LEAD + f" This chat's own line: {OTHER_PATH}."
    assert views[OTHER]["shared_card"] == second["shared_card"]
    assert views[OTHER]["params"]["asking"] == {OTHER: OTHER_NOTE}
    assert views[SLOT]["shared_card"] == SHARED_LEAD + f" This chat's own line: {RESTART_PATH}."
    assert views[SLOT]["params"]["asking"] == {SLOT: NOTE} and views[SLOT]["slot_key"] == SLOT


def test_the_propose_result_leads_with_the_shared_card_sentence(
    restart_world, tmp_path, monkeypatch
):
    store = CardStore(tmp_path / "c.json")
    second = _run(restart_world, store, _join)
    monkeypatch.setattr(mcp_guide, "_post", lambda *_a, **_k: dict(second))
    monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: (f"dashboard:{OTHER}", ""))

    out = json.loads(
        mcp_guide._call_tool_inner(
            "propose_change",
            {"kind": "setting.change", "params": {"path": OTHER_PATH, "value": "plain"}},
        )
    )

    assert "shared_card" not in out
    lead = SHARED_LEAD + f" This chat's own line: {OTHER_PATH}. "
    assert out["next"] == lead + mcp_guide._offer_next(second, "change")


def test_a_later_ask_of_the_same_setting_is_the_later_chats_line(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _join(c)
        # Chat 2 asks for chat 1's setting too: that line is chat 2's now.
        return await _ask(c, slot=OTHER, path=RESTART_PATH, value="brief", note="")

    card = _run(restart_world, store, body)
    views = {key: _view(store, card["id"], key) for key in (SLOT, OTHER)}

    assert "shared_card" not in card, "chat 2 asked for every line the card holds"
    assert views[SLOT]["shared_card"] == (
        "This restart card also holds 2 changes other chats asked for. That is expected: one "
        "card holds every change that waits for a restart, and one press applies them all "
        "and restarts Kiro Crew once. None of its lines is this chat's own now: another chat "
        "asked for the same setting later, or the setting already has the value it asked for."
    )


def test_a_setting_made_by_hand_meanwhile_leaves_the_card_at_the_next_join(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        first = await _ask(c)
        restart_world.config[RESTART_PATH] = "ultra-brief"  # set by hand in Settings
        joined = await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note=OTHER_NOTE)
        return first, joined

    first, joined = _run(restart_world, store, body)

    rec = store.get(first["id"])
    assert joined["id"] == first["id"]
    assert rec["params"]["changes"] == [{"path": OTHER_PATH, "value": "plain"}]
    assert rec["params"]["asked_by"] == [OTHER]
    assert rec["params"]["asking"] == {SLOT: NOTE, OTHER: OTHER_NOTE}, "chat 1 still goes on"
    assert _view(store, first["id"], SLOT)["shared_card"].endswith(
        "or the setting already has the value it asked for."
    )


def test_a_refresh_after_a_setting_made_by_hand_drops_that_line(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        restart_world.config[RESTART_PATH] = "ultra-brief"  # set by hand in Settings
        rec = store.get(card["id"])
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={"params": rec["params"], "revision": rec["revision"]},
            headers=OWNER,
        )
        assert r.status == 200, await r.text()
        return await r.json()

    card = _run(restart_world, store, body)

    rec = store.get(card["id"])
    assert rec["params"]["changes"] == [{"path": OTHER_PATH, "value": "plain"}]
    assert rec["params"]["asked_by"] == [OTHER] and set(rec["params"]["asking"]) == {SLOT, OTHER}
    assert [s["body"]["path"] for s in card["plan"]["apply"][:-1]] == [OTHER_PATH]


def _view(store: CardStore, card_id: str, slot_key: str) -> dict[str, Any]:
    from kiro_crew.change_card_restart import agent_view

    return agent_view(store.public(store.get(card_id)), slot_key)


@pytest.mark.usefixtures("home")
def test_each_chats_turn_after_the_restart_names_its_own_line(
    restart_world, tmp_path, turns, monkeypatch
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        await _press(c, card)
        return card

    card = _run(restart_world, store, body)
    _kept(card["id"], store.get(card["id"])["params"]["asking"])
    monkeypatch.setattr(
        "kiro_crew.dashboard.change_cards.resolve_setting",
        lambda p: {"store": "kirocrew", "key": p["path"], "label": p["path"]},
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.change_cards.read_setting_value",
        lambda target: {RESTART_PATH: "ultra-brief", OTHER_PATH: "plain"}[target["key"]],
    )

    asyncio.run(pending_restart.continue_after_restart(_boot(store, SLOT, OTHER), frozenset()))

    assert {t[0]: t[1] for t in turns} == {
        SLOT: (
            f"{pending_restart.PROMPT}\n"
            f"The card also held 1 change another chat asked for. This chat's own line: "
            f"{RESTART_PATH}.\n"
            f"Your note from before the restart: {NOTE}"
        ),
        OTHER: (
            f"{pending_restart.PROMPT}\n"
            f"The card also held 1 change another chat asked for. This chat's own line: "
            f"{OTHER_PATH}.\n"
            f"Your note from before the restart: {OTHER_NOTE}"
        ),
    }
