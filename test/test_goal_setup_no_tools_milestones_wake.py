"""A Bot without its card tools is never promised a wake no milestone save sends.

Without the ``kirocrew-mate`` tools the goal-setup kickoff
(``goal_setup.kickoff_prompt``, ``has_mate_tools=False``) has the Bot write its
milestones in the chat (``goal_setup.kickoff_step3_no_tools``). The Goals tab
edits and removes milestones but has no control to add a first one, and a
Goals-page edit sends no ``[Milestones confirmed]`` turn: only a
``crewmate.key_results`` card's Apply does (``REQ_CARD_KEY_RESULTS_APPLY``;
``test_member_goals_cards.test_a_goals_page_milestone_edit_sends_no_milestones_nudge``
pins that a Goals-page edit sends none). So step 3 must not send the user to add
them on the Goals tab, and step 4 must not tell the Bot it "will be told" when
they are saved: the Bot would wait for a wake that never comes and the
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
    # The Goals tab cannot add a first milestone, so neither step sends the user there
    # to save them; step 3 names the tool they need instead.
    assert "Goals tab" not in step3
    assert "Goals tab" not in step4
    assert "no tool to save them" in step3
    assert "KAS as Agent harness" in step3
    assert not _PROMISE.search(step4), (
        "the no-tools kickoff promises the Bot a wake that a Goals-tab save never "
        f"sends: {step4!r}"
    )
    # The check-ins are still offered, pointing where a Bot without tools turns them on.
    assert "Schedules tab" in step4
    # The switches are read here, not on the turn that offers them, so the offer
    # names none as off: the user may have turned one on since.
    assert "not on yet" in step4
    assert "never say which ones are off" in step4


def test_no_tools_offer_follows_the_research_result_even_with_no_milestones() -> None:
    """``kickoff_unmeasured`` has the Bot propose no milestones for a goal it cannot
    measure, so the offer waits on the research result, not on written milestones."""
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship the docs site", by="user")
    lines = _kickoff_lines(slug, has_mate_tools=False)
    step4 = next(line for line in lines if line.startswith("4. "))
    assert "after you wrote the milestones" not in step4
    assert "why there are none" in step4
    # The reminders' turns save reports and readings with the Bot tools.
    assert "Bot tools" in step4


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
    # Without the tools no turn can write a reading onto the Goals tab.
    assert "reading" not in step4.casefold()
