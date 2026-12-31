"""A check-in whose job was removed outside the Schedules tab stays off on the next save."""

from __future__ import annotations

from pathlib import Path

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


def test_saving_another_switch_does_not_bring_back_a_removed_heartbeat(
    tmp_path: Path,
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)  # a cron store under tmp_path
    base = f"/api/members/{slug}/goals"
    status, body = _owner(
        state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"}
    )
    assert status == 200, body
    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True}
    )
    assert status == 200, body
    (job,) = _jobs_by_cadence(state, slug)["heartbeat"]

    # The job goes away behind the record's back, as an outside removal does.
    state.crons.svc.remove_job(job.id, actor="cli", source="cli")

    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "weekly": True})
    assert status == 200, body

    jobs = _jobs_by_cadence(state, slug)
    assert jobs["heartbeat"] == []
    assert len(jobs["weekly"]) == 1
    assert body["schedules"]["heartbeat"] is False
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["heartbeat"] is False


def test_a_failed_sync_after_a_removed_heartbeat_still_turns_the_new_switch_off(
    tmp_path: Path, monkeypatch
) -> None:
    from kiro_crew.dashboard import goal_reminder

    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"})
    _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True})
    (job,) = _jobs_by_cadence(state, slug)["heartbeat"]
    state.crons.svc.remove_job(job.id, actor="cli", source="cli")

    async def boom(*_a, **_k):
        raise OSError("cron store unwritable")

    monkeypatch.setattr(goal_reminder, "sync_schedule", boom)
    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "weekly": True})

    assert status == 503, body
    schedules = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (schedules["weekly"], schedules["heartbeat"]) == (False, False)


def test_an_unreadable_cron_store_clears_no_switch(tmp_path: Path, monkeypatch) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"})
    _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True})

    def unreadable() -> None:
        raise OSError("crons.json is unreadable")

    monkeypatch.setattr(state.crons.svc, "raise_if_store_unreadable", unreadable)
    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "weekly": True})

    assert status == 503, body
    schedules = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (schedules["heartbeat"], schedules["weekly"]) == (True, False)
