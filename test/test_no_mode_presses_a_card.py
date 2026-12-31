"""No approval mode presses a change card: a person presses it, in every mode.

rfc-agent-self-change, "Who may ask, and who presses", and the decision that every change
to Kiro Crew itself is a card a person presses in every mode: YOLO, Trust and
Approve-for-me answer an agent's tool calls, never a card. The agent's own call with the
card's headers is refused whatever the chat's mode, and the card waits for the person.
"""

from __future__ import annotations

import re

import change_cards_helpers
import pytest
from change_cards_helpers import REPO, SK, SLOT, _card_headers, _propose_setting, _run

from kiro_crew.approval_mode_policy import APPROVE_FOR_ME_MODE
from kiro_crew.dashboard.change_cards import CardStore

world = change_cards_helpers.world

#: The only code that admits a card step: the person's press, and the owner's own
#: ``agents.<name>.self_apply`` list for a Bot's check-in (``member_self_apply``).
_STEP_ADMITTERS = {
    "src/kiro_crew/dashboard/handlers/change_cards.py",
    "src/kiro_crew/dashboard/handlers/member_self_apply.py",
}
_MODE_WORDS = re.compile(r"yolo|approve_for_me|approval_mode|_trust\b|_trust_held|_trust_reads")


def _in_mode(state, mode: str) -> None:
    slot = state.get_slot(SLOT)
    if mode == "trust":
        slot._trust_held = True
    else:
        state.gateway_approval_mode = mode


@pytest.mark.parametrize("mode", ["yolo", "trust", APPROVE_FOR_ME_MODE])
def test_no_approval_mode_applies_a_card(world, tmp_path, mode: str) -> None:
    store = CardStore(tmp_path / "c.json")

    async def go(c):
        _in_mode(c.server.app["state"], mode)
        card = await _propose_setting(c)
        r = await c.patch(
            "/api/config/kirocrew",
            json=card["plan"]["apply"][0]["body"],
            headers={**_card_headers(card, auth="internal"), "X-Session-Key": SK},
        )
        return card, r.status

    card, status = _run(world, store, go)
    assert card["status"] == "pending"
    assert status == 403
    assert world.calls == [] and world.config["chat.verbosity"] == "standard"
    assert store.get(card["id"])["status"] == "pending"


def test_only_a_press_and_the_owners_self_apply_list_admit_a_card_step() -> None:
    callers = {
        path.relative_to(REPO).as_posix()
        for path in (REPO / "src/kiro_crew").rglob("*.py")
        if ".begin_step(" in path.read_text(encoding="utf-8")
    }
    assert callers == _STEP_ADMITTERS
    for rel in _STEP_ADMITTERS:
        assert not _MODE_WORDS.search((REPO / rel).read_text(encoding="utf-8")), rel
