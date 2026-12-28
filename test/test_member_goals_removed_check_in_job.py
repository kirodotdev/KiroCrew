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

    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "weekly": True}
    )
    assert status == 200, body

    jobs = _jobs_by_cadence(state, slug)
    assert jobs["heartbeat"] == []
    assert len(jobs["weekly"]) == 1
    assert body["schedules"]["heartbeat"] is False
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["heartbeat"] is False
