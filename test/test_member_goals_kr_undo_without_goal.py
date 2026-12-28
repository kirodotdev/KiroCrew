"""Undo of a milestone removed while the Bot has no goal puts that milestone back.

Removing a Bot's last goal keeps its milestones (``remove_goal`` only strips the
goal's id from them), so the Goals tab still lists them and offers Remove, and
every Remove offers one inline Undo. The Undo must bring back the milestone, its
readings and its place, exactly as for a Bot that has a goal: nothing changed
between the removal and the Undo.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner,
    _quiet_sel,
    _reminder_state,
    _seed,
    _slug,
)

from kiro_crew import member_goals

TWO = [{"text": "PRs described", "target": "27"}, {"text": "notes out", "target": "yes"}]


def _start(tmp_path: Path) -> tuple[Any, str, str, str]:
    """A Bot with one goal and :data:`TWO` milestones: (state, base, goal id, first kr id)."""
    _seed()
    state = _reminder_state(tmp_path)
    base = f"/api/members/{_slug(ORDINARY)}/goals"
    status, body = _owner(
        state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship"}
    )
    assert status == 200, body
    status, body = _owner(state, "PUT", base + "/key-results", {"member": ORDINARY, "items": TWO})
    assert status == 200, body
    return state, base, body["goals"][0]["id"], body["key_results"][0]["id"]


def _undo(state: Any, base: str, kid: str) -> tuple[int, dict[str, Any]]:
    return _owner(state, "POST", f"{base}/key-results/{kid}/restore", {"member": ORDINARY})


def test_undo_of_a_milestone_removed_with_no_goal_left_brings_it_back(tmp_path: Path) -> None:
    state, base, gid, kid = _start(tmp_path)
    for value in ("12", "19"):
        member_goals.record_key_result(_slug(ORDINARY), ORDINARY, kid, value)

    # The person removes the Bot's only goal; its milestones stay on the tab.
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    assert body["goals"] == [] and len(body["key_results"]) == len(TWO)
    kept = next(k for k in body["key_results"] if k["id"] == kid)

    # They remove one milestone, and the tab offers its Undo.
    status, body = _owner(state, "DELETE", f"{base}/key-results/{kid}?member={ORDINARY}")
    assert status == 200, body
    assert body["removed_key_result"]["id"] == kid

    # Nothing else happens; they press Undo.
    status, body = _undo(state, base, kid)
    assert status == 200, (status, body)
    assert [k["id"] for k in body["key_results"]][0] == kid
    assert body["key_results"][0] == kept
    assert [r["value"] for r in body["key_results"][0]["readings"]] == ["12", "19"]
    assert body["removed_key_result"] is None


def test_undo_after_the_last_goal_went_since_the_removal_is_still_refused(tmp_path: Path) -> None:
    """Guard: a milestone removed while a goal existed does not come back once it is gone."""
    state, base, gid, kid = _start(tmp_path)
    status, body = _owner(state, "DELETE", f"{base}/key-results/{kid}?member={ORDINARY}")
    assert status == 200, body
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    assert body["goals"] == []

    status, body = _undo(state, base, kid)
    assert status == 409, (status, body)
    assert body["code"] == "stale_undo"


def test_a_removal_held_before_with_goal_was_stored_refuses_as_before(tmp_path: Path) -> None:
    """A held removal on disk without ``with_goal`` reads as one made while a goal existed."""
    state, base, gid, kid = _start(tmp_path)
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    status, body = _owner(state, "DELETE", f"{base}/key-results/{kid}?member={ORDINARY}")
    assert status == 200, body
    path = member_goals.member_goals_path(_slug(ORDINARY))
    stored = json.loads(path.read_text(encoding="utf-8"))
    held = stored["removed_key_result"].pop("with_goal")
    assert held is False
    path.write_text(json.dumps(stored), encoding="utf-8")

    status, body = _undo(state, base, kid)
    assert status == 409, (status, body)
    assert body["code"] == "stale_undo"
