"""Who may press a change card: a widen card is the owner's; every other card a teammate's too.

rfc-agent-self-change, "Who may ask, and who presses": a teammate has the owner's rights,
so a teammate presses an ordinary card. A card the catalog marks widen loosens what an
agent may do, a security setting, so only the machine owner applies it. That exception is
one ``OWNER_RULES`` row, read through ``useOwnerOnlyAction`` on the card.
"""

from __future__ import annotations

import change_cards_helpers
import pytest
from change_cards_helpers import AGENT, _card_headers, _run

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import change_cards_press_rules as press_rules
from kiro_crew.shared_crew import teammate_rules

world = change_cards_helpers.world

_WIDEN = {"path": "knowledge.auto_add_documents", "value": True}


def _a_teammate(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Shared Crew teammate passes the owner gate but is not the host owner."""
    monkeypatch.setattr(routes, "_is_host_owner_browser", lambda _request: False)


def _press(world, store: CardStore, params: dict) -> tuple[dict, int, dict]:
    async def go(c):
        r = await c.post(
            "/api/cards/agent/propose",
            json={"kind": "setting.change", "params": params},
            headers=AGENT,
        )
        assert r.status == 200, await r.text()
        card = await r.json()
        pressed = await c.patch(
            "/api/config/kirocrew",
            json=card["plan"]["apply"][0]["body"],
            headers=_card_headers(card),
        )
        return card, pressed.status, await pressed.json()

    return _run(world, store, go)


def test_a_teammate_press_on_a_widen_card_is_refused_and_the_owners_applies(
    world, tmp_path, monkeypatch
) -> None:
    world.config["knowledge.auto_add_documents"] = False
    store = CardStore(tmp_path / "c.json")
    with monkeypatch.context() as teammate:
        _a_teammate(teammate)
        card, status, body = _press(world, store, _WIDEN)
    assert card["risk"] == catalog.RISK_WIDEN
    assert (status, body["code"]) == (403, "owner_only")
    assert body["error"] == press_rules.WIDEN_PRESS_REFUSAL
    assert world.calls == [] and world.config["knowledge.auto_add_documents"] is False
    assert store.get(card["id"])["status"] == "pending"

    async def owner_presses(c):
        rec = store.public(store.get(card["id"]))
        r = await c.patch(
            "/api/config/kirocrew", json=rec["plan"]["apply"][0]["body"], headers=_card_headers(rec)
        )
        return r.status

    assert _run(world, store, owner_presses) == 200
    assert world.config["knowledge.auto_add_documents"] is True


def test_a_teammate_presses_an_ordinary_card(world, tmp_path, monkeypatch) -> None:
    store = CardStore(tmp_path / "c.json")
    _a_teammate(monkeypatch)
    card, status, body = _press(world, store, {"path": "chat.verbosity", "value": "brief"})
    assert card["risk"] != catalog.RISK_WIDEN and card["widen"] is False
    assert status == 200, body
    assert world.config["chat.verbosity"] == "brief"


@pytest.mark.parametrize(
    ("card", "held"),
    [
        ({"risk": catalog.RISK_WIDEN, "widen": True}, True),
        # A capabilities card that also runs code: its risk reads code_exec, its flag widen.
        ({"risk": "code_exec", "widen": True}, True),
        ({"risk": catalog.RISK_NORMAL, "widen": False}, False),
        ({"risk": "tighten"}, False),
    ],
)
def test_a_card_widens_when_its_risk_or_its_flag_says_so(card: dict, held: bool) -> None:
    assert press_rules.widens(card) is held


def test_only_the_apply_of_a_widen_card_is_held(monkeypatch) -> None:
    _a_teammate(monkeypatch)
    card = {"risk": catalog.RISK_WIDEN, "widen": True}
    assert press_rules.press_refusal(object(), card, catalog.OP_APPLY) is not None
    # Undo narrows back, and nothing else a card does is a widen.
    assert press_rules.press_refusal(object(), card, catalog.OP_UNDO) is None


def test_the_widen_press_is_one_security_row_and_removing_it_opens_the_press(monkeypatch) -> None:
    (row,) = [r for r in teammate_rules.OWNER_RULES if r.action == press_rules.WIDEN_PRESS]
    assert row.reason == teammate_rules.Reason.SECURITY
    assert row.held_in == press_rules.__name__ and row.paths == ()
    _a_teammate(monkeypatch)
    card = {"risk": catalog.RISK_WIDEN, "widen": True}
    monkeypatch.setattr(
        teammate_rules, "OWNER_RULES", tuple(r for r in teammate_rules.OWNER_RULES if r is not row)
    )
    assert press_rules.press_refusal(object(), card, catalog.OP_APPLY) is None


def _patch(key: str, value: object) -> dict:
    return {
        "method": "PATCH",
        "path": "/api/config/kirocrew",
        "body": {"path": key, "value": value},
    }


@pytest.mark.parametrize("op", [catalog.OP_APPLY, catalog.OP_UNDO])
def test_a_plan_that_writes_an_owner_only_key_is_refused_before_its_first_step(
    monkeypatch, op
) -> None:
    """A joined card writes its ordinary setting first: refused up front, nothing is
    written and then stopped at the owner's key, and the route's own answer is given."""
    from kiro_crew.shared_crew.teammate_access import owner_only_config_key_refusal

    _a_teammate(monkeypatch)
    plan = [_patch("chat.verbosity", "brief"), _patch("agent.sandbox", "off")]
    card = {"risk": catalog.RISK_NORMAL, "widen": False, "plan": {op: plan}}
    why = press_rules.press_refusal(object(), card, op)
    assert why is not None and why == owner_only_config_key_refusal("agent.sandbox")
    ordinary = {**card, "plan": {op: plan[:1]}}
    assert press_rules.press_refusal(object(), ordinary, op) is None
    monkeypatch.setattr(routes, "_is_host_owner_browser", lambda _request: True)
    assert press_rules.press_refusal(object(), card, op) is None, "the machine owner may"
