"""A Bot without its card tools is never promised a wake its Goals-tab save never sends.

Without the ``kirocrew-mate`` tools the goal-setup kickoff
(``goal_setup.kickoff_prompt``, ``has_mate_tools=False``) has the Bot write its
milestones in the chat and ask the user to add them on its Goals tab
(``goal_setup.kickoff_step3_no_tools``). A Goals-tab save of the milestones sends
no ``[Milestones confirmed]`` turn: only a ``crewmate.key_results`` card's Apply
does (``REQ_CARD_KEY_RESULTS_APPLY``;
``test_member_goals_cards.test_a_goals_page_milestone_edit_sends_no_milestones_nudge``
pins that a Goals-page edit sends none). So step 4 must not tell the Bot it "will be told"
when the user saves them: the Bot would wait for a wake that never comes and the
check-ins are never offered.
"""

from __future__ import annotations

import re

from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
)

from kiro_crew import member_goals
from kiro_crew.dashboard import goal_setup

#: How a kickoff line promises the Bot a later wake.
_PROMISE = re.compile(r"\byou will be told\b|\byou are told\b|\bwill wake you\b", re.I)


def _kickoff_lines(slug: str, *, has_mate_tools: bool) -> list[str]:
    rec = member_goals.read_goals(slug, ORDINARY)
    text = goal_setup.kickoff_prompt(rec, rec["goals"][0]["id"], has_mate_tools=has_mate_tools)
    assert text is not None
    return text.splitlines()


def test_no_tools_kickoff_promises_no_wake_the_goals_tab_save_never_sends() -> None:
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the docs site", by="user")
    lines = _kickoff_lines(slug, has_mate_tools=False)
    step3 = next(line for line in lines if line.startswith("3. "))
    step4 = next(line for line in lines if line.startswith("4. "))
    # Step 3 sends the user to the Goals tab: that save is what step 4 waits on.
    assert "Goals tab" in step3
    assert not _PROMISE.search(step4), (
        "the no-tools kickoff promises the Bot a wake that a Goals-tab save never "
        f"sends: {step4!r}"
    )
    # The check-ins are still offered, pointing where a Bot without tools turns them on.
    assert "Schedules tab" in step4


def test_the_card_kickoff_keeps_its_promise_of_the_milestones_turn() -> None:
    """With the tools the milestones are a card, whose Apply does send the turn."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the docs site", by="user")
    lines = _kickoff_lines(slug, has_mate_tools=True)
    step4 = next(line for line in lines if line.startswith("4. "))
    assert _PROMISE.search(step4)
    assert "set_key_results" in next(line for line in lines if line.startswith("3. "))


def test_no_tools_kickoff_offers_no_check_in_that_already_runs() -> None:
    """A Schedules-tab switch posts nothing in the chat, so the record decides."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the docs site", by="user")
    member_goals.set_schedules(slug, ORDINARY, {"weekly": True})
    member_goals.set_goal(slug, ORDINARY, "Answer every issue", by="user")
    rec = member_goals.read_goals(slug, ORDINARY)
    text = goal_setup.kickoff_prompt(rec, rec["goals"][-1]["id"], has_mate_tools=False)
    assert text is not None
    step4 = next(line for line in text.splitlines() if line.startswith("4. "))
    assert "Schedules tab" not in step4
    assert "already runs" in step4
    assert not _PROMISE.search(step4)
