"""Undo of the last goal's removal and the check-ins that removal turned off."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _jobs_by_cadence,
    _owner,
    _quiet_sel,
    _reminder_state,
    _seed,
    _slug,
)

from kiro_crew import member_goals
from kiro_crew.dashboard import goal_reminder


def _start(tmp_path: Path, goals: tuple[str, ...]):
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    for text in goals:
        status, body = _owner(
            state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": text}
        )
        assert status == 200, body
    status, body = _owner(
        state,
        "PUT",
        base + "/schedules",
        {"member": ORDINARY, "heartbeat": True, "daily": True},
    )
    assert status == 200, body
    return slug, state, base


def test_undoing_the_last_goals_removal_turns_its_check_ins_back_on(tmp_path: Path) -> None:
    slug, state, base = _start(tmp_path, ("Ship it",))
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]

    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    assert not any(body["schedules"][c] for c in member_goals.CADENCES)
    assert all(v == [] for v in _jobs_by_cadence(state, slug).values())

    status, body = _owner(state, "POST", f"{base}/items/{gid}/restore", {"member": ORDINARY})
    assert status == 200, body

    assert [g["id"] for g in body["goals"]] == [gid]
    assert body["schedules"]["heartbeat"] is True
    assert body["schedules"]["daily"] is True
    assert body["schedules"]["weekly"] is False
    assert body["schedules"]["monthly"] is False
    jobs = _jobs_by_cadence(state, slug)
    assert len(jobs["heartbeat"]) == 1 and len(jobs["daily"]) == 1
    assert jobs["weekly"] == [] and jobs["monthly"] == []


def test_undoing_a_removal_that_left_a_goal_keeps_the_check_ins_as_they_are(
    tmp_path: Path,
) -> None:
    slug, state, base = _start(tmp_path, ("Ship it", "Keep it running"))
    first = {c: [j.id for j in v] for c, v in _jobs_by_cadence(state, slug).items()}
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]

    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200 and body["schedules"]["heartbeat"] is True
    status, body = _owner(state, "POST", f"{base}/items/{gid}/restore", {"member": ORDINARY})
    assert status == 200, body

    assert len(body["goals"]) == 2
    assert {c: [j.id for j in v] for c, v in _jobs_by_cadence(state, slug).items()} == first


def test_a_kept_removal_from_before_the_check_ins_were_stored_still_undoes(
    tmp_path: Path,
) -> None:
    slug, state, base = _start(tmp_path, ("Ship it",))
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    raw = member_goals.read_goals(slug, ORDINARY)
    removed = dict(raw["removed_goal"])
    removed.pop("check_ins", None)

    def drop(rec: dict) -> dict:
        rec["removed_goal"] = removed
        return {}

    member_goals._mutate(slug, ORDINARY, drop)

    status, body = _owner(state, "POST", f"{base}/items/{gid}/restore", {"member": ORDINARY})
    assert status == 200, body
    assert [g["id"] for g in body["goals"]] == [gid]
    assert not any(body["schedules"][c] for c in member_goals.CADENCES)


def test_an_undo_after_a_goal_was_added_leaves_the_persons_check_ins(tmp_path: Path) -> None:
    slug, state, base = _start(tmp_path, ("Ship it",))
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body
    status, body = _owner(
        state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Keep it running"}
    )
    assert status == 200, body
    before = member_goals.read_goals(slug, ORDINARY)["schedules"]

    status, body = _owner(state, "POST", f"{base}/items/{gid}/restore", {"member": ORDINARY})
    assert status == 200, body

    assert len(body["goals"]) == 2
    assert member_goals.read_goals(slug, ORDINARY)["schedules"] == before
    assert all(v == [] for v in _jobs_by_cadence(state, slug).values())


def test_an_undo_whose_check_ins_cannot_be_scheduled_leaves_them_off(
    tmp_path: Path, _floor_monkeypatch: Any
) -> None:
    slug, state, base = _start(tmp_path, ("Ship it",))
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]
    status, body = _owner(state, "DELETE", f"{base}/items/{gid}?member={ORDINARY}")
    assert status == 200, body

    async def broken(*_a: Any, **_kw: Any) -> None:
        raise OSError("cron store down")

    _floor_monkeypatch.setattr(goal_reminder, "sync_schedule", broken)
    status, body = _owner(state, "POST", f"{base}/items/{gid}/restore", {"member": ORDINARY})

    assert (status, body["code"]) == (503, "schedule_failed")
    rec = member_goals.read_goals(slug, ORDINARY)
    assert [g["id"] for g in rec["goals"]] == [gid]
    assert not any(rec["schedules"][c] for c in member_goals.CADENCES)
