"""A goal removed and a new one added on the Goals tab: the Heartbeat is offered again.

Removing a crewmate's last goal turns every check-in off, the Heartbeat included
(``member_goals._no_goals_left``). The goal card's "accepted" answer described the
Heartbeat that removal turned off, so the next goal saved on the Goals tab must
have its goal-setup turn ask about the Heartbeat again. A decline is kept, and a
removal that leaves another goal keeps either answer.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner,
    _owner_ok,
    _quiet_sel,
    _reminder_state,
    _seed,
    _slug,
)
from test_member_goals_cards import _CardState, _propose_card, _run_card_plan
from test_member_goals_heartbeat_card import _card_owner  # noqa: F401

from kiro_crew import change_card_catalog as catalog
from kiro_crew import member_goals
from kiro_crew.dashboard import goal_setup


@pytest.mark.parametrize("remove", ["delete", "clear_text"])
def test_a_new_goal_after_the_last_was_removed_offers_the_heartbeat_again(
    tmp_path: Path, _card_owner, remove: str  # noqa: F811
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _CardState(tmp_path)
    rec = _propose_card(
        state, catalog.KIND_CREWMATE_GOAL, {"member": ORDINARY, "long_term": "Ship the docs"}
    )
    assert _run_card_plan(state, rec, "apply") == [200, 200]
    applied = member_goals.read_goals(slug, ORDINARY)
    assert applied["schedules"]["heartbeat"] is True
    assert applied["heartbeat_offer"] == "accepted"

    path = f"/api/members/{slug}/goals/long-term"
    tab = _reminder_state(tmp_path)
    gid = applied["goals"][0]["id"]
    if remove == "delete":
        item = f"/api/members/{slug}/goals/items/{gid}?member={ORDINARY}"
        status, _ = _owner(tab, "DELETE", item)
    else:
        body = {"member": ORDINARY, "long_term": "", "goal_id": gid}
        status, _ = _owner(tab, "PUT", path, body)
    assert status == 200
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["heartbeat"] is False

    status, body = _owner(tab, "PUT", path, {"member": ORDINARY, "long_term": "Grow the team"})
    assert status == 200
    readded = member_goals.read_goals(slug, ORDINARY)
    assert readded["schedules"]["heartbeat"] is False
    text = goal_setup.kickoff_prompt(readded, body["goal_id"], has_mate_tools=True)
    assert text is not None
    assert "set_check_ins" in text, "the Heartbeat removal turned off is never offered again"
    # Once the person turns it back on, the next goal-setup turn asks nothing.
    on = {**readded, "schedules": {**readded["schedules"], "heartbeat": True}}
    quiet = goal_setup.kickoff_prompt(on, body["goal_id"], has_mate_tools=True)
    assert quiet is not None and "set_check_ins" not in quiet


@pytest.mark.parametrize("answer", ["accepted", "declined"])
@pytest.mark.parametrize("other_goal_left", [False, True])
def test_removing_a_goal_forgets_only_an_accepted_answer_and_only_for_the_last(
    tmp_path: Path, answer: str, other_goal_left: bool
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    tab = _reminder_state(tmp_path)
    path = f"/api/members/{slug}/goals/long-term"
    first = {"member": ORDINARY, "long_term": "Ship", "heartbeat_offer": answer}
    status, body = _owner(tab, "PUT", path, first)
    assert status == 200
    gid = body["goal_id"]
    if other_goal_left:
        status, _ = _owner(tab, "PUT", path, {"member": ORDINARY, "long_term": "Grow"})
        assert status == 200
    item = f"/api/members/{slug}/goals/items/{gid}?member={ORDINARY}"
    status, _ = _owner(tab, "DELETE", item)
    assert status == 200
    after = member_goals.read_goals(slug, ORDINARY)
    assert len(after["goals"]) == int(other_goal_left)
    forgotten = answer == member_goals.HEARTBEAT_OFFER_ACCEPTED and not other_goal_left
    assert after["heartbeat_offer"] == (None if forgotten else answer)
