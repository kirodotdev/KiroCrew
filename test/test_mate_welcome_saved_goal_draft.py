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
from types import SimpleNamespace

import pytest
from member_goals_helpers import (  # noqa: F401 -- autouse fixtures
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)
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
from kiro_crew.testing.synthetic_credentials import github_classic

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


def _agreement_card_sentences(kickoff: str) -> list[str]:
    """Sentences of the whole kickoff that send the Bot to ``set_goal`` other than for
    a change to the goal or a goal added beside it."""
    sentences = re.split(r"(?<=[.;:])\s+", kickoff)
    return [s for s in sentences if "set_goal" in s and not re.search(r"\b(change|add)", s)]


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
    # The Bot restates the draft in its own words, so the wording the user confirms
    # rarely matches the record: a confirmation goes to no set_goal card at all.
    # Nothing else in the kickoff may send an agreement there either.
    to_card = _agreement_card_sentences(kickoff)
    assert to_card == [], (
        "the welcome sends the Bot to set_goal for a goal its record already holds, "
        f"which the card refuses no_change: {to_card}"
    )
    # A change replaces the recorded goal by its id instead of adding a second one.
    assert "goal_id" in kickoff
    assert "  " not in kickoff  # the hello and the draft join with one space

    # A profile description written later does not hide the saved goal.
    described = SimpleNamespace(display_name="Rover", description="Answer every issue")
    kickoff = mate_welcome.goal_kickoff(described, NEW_MEMBER, NEW_MEMBER_ID, has_mate_tools=True)
    assert GOAL in kickoff
    assert _agreement_card_sentences(kickoff) == []

    # Without the tools the same recorded goal is never called unsaved.
    no_tools = mate_welcome.goal_kickoff(entry, NEW_MEMBER, NEW_MEMBER_ID, has_mate_tools=False)
    assert GOAL in no_tools
    assert "no tool to save it" not in no_tools
    assert "not on your Goals tab yet" not in no_tools
    # The Goals tab edits a saved goal; its New goal button only writes to this chat.
    assert "edit the saved goal on your Goals tab" in no_tools
    assert "add goals on your Goals tab" not in no_tools
    assert "no tool to add one" in no_tools


@pytest.mark.usefixtures("_card_owner")
def test_a_new_bot_card_draft_still_goes_to_set_goal_on_a_confirmation(tmp_path: Path) -> None:
    """The description draft is not recorded yet: its confirmation still builds a card."""
    _seed()
    state = _CardState(tmp_path)
    member = "scout"
    entry = SimpleNamespace(display_name="Scout", description=GOAL)
    kickoff = mate_welcome.goal_kickoff(entry, member, "", has_mate_tools=True)
    assert _confirm_sentences(kickoff), "a confirmation of a new draft is proposed with set_goal"
    assert "goal_id" not in kickoff  # nothing is recorded yet, so there is no goal to replace
    assert _goal_card_refusal(state, member, GOAL) == ""


def test_a_recorded_goal_reaches_the_welcome_scrubbed() -> None:
    """The record keeps a goal's raw text; the welcome gets what the Goals tab shows."""
    _seed()
    slug = _slug(ORDINARY)
    token = github_classic()
    member_goals.set_goal(slug, ORDINARY, f"Rotate the deploy token {token}", by="user")
    assert token in member_goals.read_goals(slug, ORDINARY)["goals"][0]["text"]
    entry = SimpleNamespace(display_name="Rover", description="Answer every issue")
    for tools in (True, False):
        kickoff = mate_welcome.goal_kickoff(entry, ORDINARY, slug, has_mate_tools=tools)
        assert "Rotate the deploy token" in kickoff
        assert token not in kickoff
