"""Each line of a joined restart card belongs to the chat that asked for it.

``learn-cron-dashboard.md``, "The restart card". Each row of the card names the chat
that asked for it (``asked_in``), and each asking chat's reason is kept on its own
(``params.reasons``), so the card shows it only beside that chat's rows. A Decline
pressed in one chat takes only that chat's lines off the card, the reverse of a join:
its row reads declined with its own lines' title and its agent hears that, while the
other asking chats keep the card, revised and redrawn. The card is cancelled only when
no other chat's line would remain.
"""

from __future__ import annotations

import json
from typing import Any

import change_cards_helpers
import pytest
import test_restart_card
from change_cards_helpers import OWNER, SLOT
from test_restart_card import NOTE, OTHER, OTHER_PATH, RESTART_PATH, _agent, _ask, _press, _run
from test_restart_card_chats import OTHER_NOTE, TWO, _join, _seen

from kiro_crew.change_card_restart import ASKED_IN_FIELD, RESTART_ROW_FIELD, agent_view
from kiro_crew.dashboard import card_continuation, mate_user_actions
from kiro_crew.dashboard.change_cards import CardStore

world = change_cards_helpers.world
restart_world = test_restart_card.restart_world

WHY = "You asked for shorter answers."
OTHER_WHY = "You asked for a plain style."
ONE_SLOT = f"Change {RESTART_PATH}, then restart Kiro Crew"


async def _ask_why(c, slot: str, path: str, value: str, why: str, note: str = "") -> dict:
    r = await c.post(
        "/api/cards/agent/propose",
        json={
            "kind": "setting.change",
            "params": {"path": path, "value": value},
            "reason": why,
            "after_restart_note": note,
        },
        headers=_agent(slot),
    )
    assert r.status == 200, await r.text()
    return await r.json()


async def _decline(c, card: dict[str, Any], slot: str | None) -> dict[str, Any]:
    body: dict[str, Any] = {"revision": card["revision"]}
    if slot is not None:
        body["slot"] = slot
    r = await c.post(f"/api/cards/{card['id']}/cancel", json=body, headers=OWNER)
    assert r.status == 200, await r.text()
    return await r.json()


@pytest.fixture
def continued(monkeypatch):
    """Each chat the card's Decline continues, with the outcome it was told."""
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(
        card_continuation,
        "_after_outcome_in",
        lambda _state, card, action, _applied: told.append((card["slot_key"], action)),
    )
    return told


# ── which chat asked for each line ──


def test_each_row_names_the_chat_that_asked_for_it_with_that_chats_own_reason(
    restart_world, tmp_path
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        first = await _ask_why(c, SLOT, RESTART_PATH, "ultra-brief", WHY)
        joined = await _ask_why(c, OTHER, OTHER_PATH, "plain", OTHER_WHY)
        return first, joined

    first, joined = _run(restart_world, store, body)

    rec = store.get(first["id"])
    public = store.public(rec)
    assert [r.get(ASKED_IN_FIELD) for r in public["changes"]] == [SLOT, OTHER, None]
    assert public["changes"][-1]["field"] == RESTART_ROW_FIELD
    assert public["params"]["reasons"] == {SLOT: WHY, OTHER: OTHER_WHY}
    assert first["reason"] == WHY, "one chat's card shows its reason"
    assert public["reason"] == "", "two chats' card shows each reason beside its own rows"
    assert joined["id"] == first["id"]


def test_a_chats_agent_reads_no_other_chats_name_or_reason(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask_why(c, SLOT, RESTART_PATH, "ultra-brief", WHY)
        return await _ask_why(c, OTHER, OTHER_PATH, "plain", OTHER_WHY)

    joined = _run(restart_world, store, body)

    view = agent_view(store.public(store.get(joined["id"])), OTHER)
    text = json.dumps(view) + json.dumps(joined)
    assert WHY not in text and SLOT not in text and ASKED_IN_FIELD not in text
    assert "reasons" not in view["params"] and "reasons" not in joined["params"]


def test_a_chat_asking_again_without_a_reason_keeps_its_first_reason(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask_why(c, SLOT, RESTART_PATH, "ultra-brief", WHY)
        await _ask_why(c, OTHER, OTHER_PATH, "plain", OTHER_WHY)
        return await _ask_why(c, SLOT, RESTART_PATH, "brief", "")

    card = _run(restart_world, store, body)

    assert store.get(card["id"])["params"]["reasons"] == {SLOT: WHY, OTHER: OTHER_WHY}


# ── a Decline in one chat ──


def test_a_decline_in_a_joining_chat_takes_only_its_lines_off(restart_world, tmp_path, continued):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        left = await _decline(c, card, OTHER)
        statuses = await _press(c, left)
        return card, left, statuses

    card, left, statuses = _run(restart_world, store, body)

    assert left["id"] == card["id"] and left["revision"] == card["revision"] + 1
    assert left["status"] == "pending" and left["title"] == ONE_SLOT
    assert left["params"]["changes"] == [{"path": RESTART_PATH, "value": "ultra-brief"}]
    assert left["params"]["asking"] == {SLOT: NOTE}
    assert [r.get(ASKED_IN_FIELD) for r in left["changes"]] == [SLOT, None]
    told_other = [action for key, action in continued if key == OTHER]
    assert told_other == [mate_user_actions.CARD_DECLINED], "its own lines' Decline, only"
    # The press then writes only chat 1's setting, and restarts once.
    assert all(s < 300 for s in statuses)
    assert restart_world.calls == [("PATCH", "/api/config/kirocrew")]
    assert restart_world.config[RESTART_PATH] == "ultra-brief"
    assert OTHER_PATH not in restart_world.config
    assert restart_world.restarts == [{"force": True}]
    assert _seen(restart_world, card["id"]) == {
        SLOT: ("applied", ONE_SLOT, SLOT),
        OTHER: ("cancelled", f"Change {OTHER_PATH}, then restart Kiro Crew", OTHER),
    }


def test_the_declining_chats_agent_hears_its_own_lines_declined_once(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        return await _decline(c, await _join(c), OTHER)

    card = _run(restart_world, store, body)

    [told] = store.take_unreported(OTHER)
    assert told["status"] == "cancelled"
    assert told["title"] == f"Change {OTHER_PATH}, then restart Kiro Crew"
    assert store.take_unreported(OTHER) == []
    assert store.take_unreported(SLOT) == [], "the card goes on for chat 1"
    assert store.get(card["id"])["status"] == "pending"


def test_a_decline_in_the_chat_that_raised_it_hands_the_card_to_the_other(
    restart_world, tmp_path, continued
):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        return await _decline(c, await _join(c), SLOT)

    left = _run(restart_world, store, body)

    rec = store.get(left["id"])
    assert rec["slot_key"] == OTHER and rec["status"] == "pending"
    assert rec["params"]["changes"] == [{"path": OTHER_PATH, "value": "plain"}]
    assert rec["params"]["asking"] == {OTHER: OTHER_NOTE}
    assert continued == [(SLOT, mate_user_actions.CARD_DECLINED)]
    assert [o["status"] for o in store.take_unreported(SLOT)] == ["cancelled"]
    assert store.take_unreported(OTHER) == []
    seen = _seen(restart_world, left["id"])
    assert seen[SLOT][0] == "cancelled" and seen[OTHER][0] == "pending"


def test_a_decline_that_would_leave_no_line_cancels_the_card(restart_world, tmp_path):
    """Chat 2 asked for chat 1's setting later, so every line is chat 2's."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _ask(c)
        card = await _ask(c, slot=OTHER, path=RESTART_PATH, value="brief", note="")
        return await _decline(c, card, OTHER)

    card = _run(restart_world, store, body)

    assert card["status"] == "cancelled"
    assert {k: v[0] for k, v in _seen(restart_world, card["id"]).items()} == {
        SLOT: "cancelled",
        OTHER: "cancelled",
    }


def test_a_decline_whose_other_lines_were_set_by_hand_cancels_the_card(restart_world, tmp_path):
    """Chat 2's setting already has its value, so no line is left to make."""
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        restart_world.config[OTHER_PATH] = "plain"  # set by hand in Settings
        return await _decline(c, card, SLOT)

    card = _run(restart_world, store, body)

    assert card["status"] == "cancelled"
    assert restart_world.restarts == []


def test_a_decline_with_no_chat_named_cancels_the_whole_card(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        return await _decline(c, await _join(c), None)

    card = _run(restart_world, store, body)

    assert card["status"] == "cancelled" and card["title"] == TWO


def test_a_chat_that_declined_may_join_again(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        await _decline(c, await _join(c), OTHER)
        return await _ask(c, slot=OTHER, path=OTHER_PATH, value="plain", note=OTHER_NOTE)

    card = _run(restart_world, store, body)

    rec = store.get(card["id"])
    assert rec["status"] == "pending" and rec["title"] == TWO
    assert set(rec["params"]["asking"]) == {SLOT, OTHER}
    assert store.unheard_ids(OTHER) == [], "its row is the live card again"
    assert _seen(restart_world, card["id"])[OTHER] == ("pending", TWO, OTHER)


def test_a_stale_decline_is_refused(restart_world, tmp_path):
    store = CardStore(tmp_path / "c.json")

    async def body(c):
        card = await _join(c)
        r = await c.post(
            f"/api/cards/{card['id']}/cancel",
            json={"revision": card["revision"] - 1, "slot": OTHER},
            headers=OWNER,
        )
        return card, r.status

    card, status = _run(restart_world, store, body)

    assert status == 409
    assert store.get(card["id"])["params"]["asking"] == {SLOT: NOTE, OTHER: OTHER_NOTE}
