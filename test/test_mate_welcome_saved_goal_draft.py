"""A Bot made on a ``crewmate.create`` card is not told to re-propose the goal it already has.

The card writes the new Bot's goal into its goal record (``change_card_catalog_plans``,
the ``PUT .../goals/long-term`` step), with no ``description``. Its first chat opens
on the goal welcome (``mate_welcome.goal_kickoff``), which reads that recorded goal
as the "first draft" and appends ``welcome.goal_draft`` + ``welcome.goal_known_tools``.
The expected answer to "is that the goal?" is yes. A ``crewmate.goal`` card for a goal
the Bot already has is refused ``no_change`` ("the Bot already has that goal"), so the
welcome must not send the Bot to ``set_goal`` for a plain confirmation of it.

The New Bot card's draft (a ``description``, nothing recorded yet) is the sibling the
fix leaves alone: there a confirmation still goes to ``set_goal``, whose card builds.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from member_goals_helpers import _owner_ok, _quiet_sel, _seed  # noqa: F401 -- autouse fixtures
from test_member_goals_cards import (  # noqa: F401 -- _card_owner is a fixture
    NEW_MEMBER,
    NEW_MEMBER_ID,
    _apply_create,
    _card_owner,
    _CardState,
    _propose_create,
)

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard import goal_setup, mate_welcome

GOAL = "Keep the docs current"


def _goal_card_refusal(state: _CardState, member: str, text: str) -> str:
    """The code ``set_goal``'s card refuses *text* for *member* with, or ``""`` when it builds."""
    params = catalog.validate_params(
        catalog.KIND_CREWMATE_GOAL, {"member": member, "long_term": text}
    )
    before = asyncio.run(
        cards.read_state(catalog.KIND_CREWMATE_GOAL, params, [], state=state, app=None)
    )
    try:
        catalog.build_preview(catalog.KIND_CREWMATE_GOAL, params, before, {})
    except catalog.CardCatalogError as exc:
        return exc.code
    return ""


def _confirm_sentences(kickoff: str) -> list[str]:
    """The draft part's sentences that tell the Bot what to do on a confirmation."""
    draft = kickoff[kickoff.index("When you were created") :]
    sentences = re.split(r"(?<=[.;])\s+", draft)
    return [s for s in sentences if "confirm" in s and "set_goal" in s]


@pytest.mark.usefixtures("_card_owner")
def test_a_create_card_bot_is_not_sent_to_set_goal_for_the_goal_it_already_has(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    _seed()
    state = _CardState(tmp_path)
    _floor_monkeypatch.setattr(goal_setup, "schedule_nudge", lambda *a: None)
    card = _propose_create(state, {"name": "Rover", "goal": GOAL})
    assert [status for status, _ in _apply_create(state, card)] == [200, 200]
    rec = member_goals.read_goals(NEW_MEMBER_ID, NEW_MEMBER)
    assert [g["text"] for g in rec["goals"]] == [GOAL]
    entry = KiroCrewConfig.load().agents[NEW_MEMBER]
    assert (entry.description or "") == ""

    kickoff = mate_welcome.goal_kickoff(entry, NEW_MEMBER, NEW_MEMBER_ID, has_mate_tools=True)
    assert GOAL in kickoff  # the recorded goal is the draft the Bot asks the user to confirm
    # What the Bot is told to do on that confirmation is refused by the card it raises.
    assert _goal_card_refusal(state, NEW_MEMBER, GOAL) == "no_change"
    unconditional = [s for s in _confirm_sentences(kickoff) if "already" not in s]
    assert unconditional == [], (
        "the welcome sends the Bot to set_goal for a goal its record already holds, "
        f"which the card refuses no_change: {unconditional}"
    )


@pytest.mark.usefixtures("_card_owner")
def test_a_new_bot_card_draft_still_goes_to_set_goal_on_a_confirmation(tmp_path: Path) -> None:
    """The description draft is not recorded yet: its confirmation still builds a card."""
    from types import SimpleNamespace

    _seed()
    state = _CardState(tmp_path)
    member = "scout"
    entry = SimpleNamespace(display_name="Scout", description=GOAL)
    kickoff = mate_welcome.goal_kickoff(entry, member, "", has_mate_tools=True)
    assert _confirm_sentences(kickoff), "a confirmation of a new draft is proposed with set_goal"
    assert _goal_card_refusal(state, member, GOAL) == ""
