"""A check-in whose job was paused outside the Schedules tab reads off and stays paused."""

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


def _heartbeat_then_pause(tmp_path: Path) -> tuple[object, str, str]:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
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
    # What `kirocrew cron pause <id>` does.
    assert state.crons.svc.enable_job(job.id, enabled=False)
    return state, slug, job.id


def test_a_paused_heartbeat_reads_off(tmp_path: Path) -> None:
    state, slug, _job_id = _heartbeat_then_pause(tmp_path)

    status, body = _owner(state, "GET", f"/api/members/{slug}/goals?member={ORDINARY}")

    assert status == 200, body
    assert body["schedules"]["heartbeat"] is False


def test_saving_another_switch_keeps_a_paused_heartbeat_paused(tmp_path: Path) -> None:
    state, slug, job_id = _heartbeat_then_pause(tmp_path)

    status, body = _owner(
        state, "PUT", f"/api/members/{slug}/goals/schedules", {"member": ORDINARY, "weekly": True}
    )

    assert status == 200, body
    jobs = _jobs_by_cadence(state, slug)
    assert [(j.id, j.enabled) for j in jobs["heartbeat"]] == [(job_id, False)]
    assert [j.enabled for j in jobs["weekly"]] == [True]
    assert body["schedules"]["heartbeat"] is False
    assert body["schedules"]["weekly"] is True


def test_a_paused_daily_stays_paused_when_the_shared_time_changes(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"})
    _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "daily": True, "weekly": True})
    (daily,) = _jobs_by_cadence(state, slug)["daily"]
    assert state.crons.svc.enable_job(daily.id, enabled=False)

    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "time": "07:15"})

    assert status == 200, body
    jobs = _jobs_by_cadence(state, slug)
    assert [(j.schedule.cron_expr, j.enabled, j.user_paused) for j in jobs["daily"]] == [
        ("15 7 * * *", False, True)
    ]
    assert [j.enabled for j in jobs["weekly"]] == [True]
    assert body["schedules"]["daily"] is False


def test_turning_a_paused_heartbeat_on_resumes_it_in_place(tmp_path: Path) -> None:
    state, slug, job_id = _heartbeat_then_pause(tmp_path)

    status, body = _owner(
        state,
        "PUT",
        f"/api/members/{slug}/goals/schedules",
        {"member": ORDINARY, "heartbeat": True},
    )

    assert status == 200, body
    assert [(j.id, j.enabled) for j in _jobs_by_cadence(state, slug)["heartbeat"]] == [
        (job_id, True)
    ]
    assert body["schedules"]["heartbeat"] is True


def test_a_resume_of_a_job_removed_meanwhile_adds_a_running_one(
    tmp_path: Path, monkeypatch
) -> None:
    state, slug, job_id = _heartbeat_then_pause(tmp_path)

    async def removed_meanwhile(job, *_a, **_k) -> bool:
        state.crons.svc.remove_job(job, actor="cli", source="cli")
        return False

    monkeypatch.setattr(state.crons.svc, "enable_job_async", removed_meanwhile)
    status, body = _owner(
        state,
        "PUT",
        f"/api/members/{slug}/goals/schedules",
        {"member": ORDINARY, "heartbeat": True},
    )

    assert status == 200, body
    jobs = _jobs_by_cadence(state, slug)["heartbeat"]
    assert [j.enabled for j in jobs] == [True] and jobs[0].id != job_id
    assert body["schedules"]["heartbeat"] is True


def test_a_paused_heartbeat_resumes_against_the_schedules_it_was_shown(tmp_path: Path) -> None:
    """A save that sends the switches it was shown as ``expected`` names the paused one off."""
    state, slug, job_id = _heartbeat_then_pause(tmp_path)
    status, shown = _owner(state, "GET", f"/api/members/{slug}/goals?member={ORDINARY}")
    assert status == 200, shown

    status, body = _owner(
        state,
        "PUT",
        f"/api/members/{slug}/goals/schedules",
        {"member": ORDINARY, "heartbeat": True, "expected": shown["schedules"]},
    )

    assert status == 200, body
    assert [(j.id, j.enabled) for j in _jobs_by_cadence(state, slug)["heartbeat"]] == [
        (job_id, True)
    ]


def test_a_save_shown_before_the_pause_is_refused(tmp_path: Path) -> None:
    """A save planned while the Heartbeat ran names it on; after a pause that is stale."""
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"})
    _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True})
    status, shown = _owner(state, "GET", f"{base}?member={ORDINARY}")
    assert status == 200, shown
    (job,) = _jobs_by_cadence(state, slug)["heartbeat"]
    assert state.crons.svc.enable_job(job.id, enabled=False)

    status, body = _owner(
        state,
        "PUT",
        base + "/schedules",
        {"member": ORDINARY, "heartbeat": False, "expected": shown["schedules"]},
    )

    assert status == 409, body
    assert [(j.id, j.enabled) for j in _jobs_by_cadence(state, slug)["heartbeat"]] == [
        (job.id, False)
    ]


def test_a_running_heartbeat_reads_on_and_keeps_its_job_on_another_save(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship it"})
    _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True})
    (job,) = _jobs_by_cadence(state, slug)["heartbeat"]

    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "weekly": True})

    assert status == 200, body
    assert [(j.id, j.enabled) for j in _jobs_by_cadence(state, slug)["heartbeat"]] == [
        (job.id, True)
    ]
    assert body["schedules"]["heartbeat"] is True
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["heartbeat"] is True
