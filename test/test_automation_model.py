"""The internal automation model reads every existing kind of record, and writes none."""

from __future__ import annotations

import copy

import pytest

from kiro_crew.automation_model import (
    ACTION_COMMAND,
    ACTION_NOTIFY,
    ACTION_SCRIPT,
    ACTION_TURN,
    SCOPE_BOT,
    SCOPE_OWNER,
    SCOPE_SESSION,
    TRIGGER_EVENT,
    TRIGGER_TIME,
    TRIGGER_WATCH,
    Action,
    Automation,
    Trigger,
    from_cron_job,
    from_hook_registration,
    from_nudge_loop,
)
from kiro_crew.autonudge_service.model import NudgeLoop
from kiro_crew.cron import CronJob, CronSchedule


def _job(**kw) -> CronJob:
    base = dict(
        id="j1", name="n", message="check", schedule=CronSchedule(kind="every", every_secs=600)
    )
    base.update(kw)
    return CronJob(**base)


@pytest.mark.parametrize(
    ("fields", "action"),
    [
        ({}, ACTION_TURN),
        ({"command": "echo hi"}, ACTION_COMMAND),
        ({"script": "/x.py:run"}, ACTION_SCRIPT),
        ({"notify_only": True}, ACTION_NOTIFY),
    ],
)
def test_a_cron_job_reads_as_a_time_trigger_and_its_action(fields, action) -> None:
    job = _job(**fields)
    before = copy.deepcopy(job)
    auto = from_cron_job(job)
    assert job == before  # a projection writes nothing
    assert (auto.id, auto.store, auto.record_id) == ("cron:j1", "crons.json", "j1")
    assert auto.trigger.kind == TRIGGER_TIME
    assert (auto.trigger.spec["kind"], auto.trigger.spec["every_secs"]) == ("every", 600)
    assert auto.action.kind == action
    assert auto.scope == SCOPE_OWNER


def test_a_bot_bound_cron_job_is_scoped_to_its_bot() -> None:
    auto = from_cron_job(_job(member_id="momo"))
    assert (auto.scope, auto.owner) == (SCOPE_BOT, "momo")


def test_a_monitor_loop_reads_as_a_session_scoped_watch() -> None:
    loop = NudgeLoop(id="l1", slot_key="dashboard_s1", message="keep going", idle_secs=1800)
    before = copy.deepcopy(loop)
    auto = from_nudge_loop(loop)
    assert loop == before
    assert (auto.id, auto.scope, auto.owner) == ("watch:l1", SCOPE_SESSION, "dashboard_s1")
    assert auto.trigger.kind == TRIGGER_WATCH
    assert (auto.trigger.spec["subject"], auto.trigger.spec["every_secs"]) == ("prompt", 1800)
    assert auto.action.kind == ACTION_TURN


def test_a_registered_hook_reads_as_an_event_trigger() -> None:
    row = {"session_key": "hook:ci", "context_summary": "waiting on CI"}
    auto = from_hook_registration("ci", row)
    assert (auto.id, auto.scope, auto.trigger.kind) == ("hook:ci", SCOPE_SESSION, TRIGGER_EVENT)
    assert auto.trigger.spec["session_key"] == "hook:ci"


def test_the_shapes_refuse_unknown_kinds_and_are_frozen() -> None:
    with pytest.raises(ValueError):
        Trigger("sometimes")
    with pytest.raises(ValueError):
        Action("dance")
    with pytest.raises(ValueError):
        Automation("a", "s", "r", "o", "everyone", Trigger(TRIGGER_TIME), Action(ACTION_TURN))
    spec = {"k": 1}
    trig = Trigger(TRIGGER_TIME, spec)
    spec["k"] = 2
    assert trig.spec["k"] == 1
    with pytest.raises(TypeError):
        trig.spec["k"] = 3  # type: ignore[index]
