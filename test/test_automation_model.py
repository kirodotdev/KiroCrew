"""The internal automation model reads every existing kind of record, and writes none."""

from __future__ import annotations

import copy

import pytest

from kiro_crew.automation_model import (
    ACTION_COMMAND,
    ACTION_NOTIFY,
    ACTION_SCRIPT,
    ACTION_TURN,
    PRINCIPAL_BOT,
    PRINCIPAL_PERSON,
    PRINCIPAL_SESSION,
    TRIGGER_EVENT,
    TRIGGER_TIME,
    TRIGGER_WATCH,
    Action,
    Principal,
    Trigger,
    from_cron_job,
    from_hook_registration,
    from_nudge_loop,
)
from kiro_crew.automation_model.requests import request_for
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
    assert auto.owner == auto.creator == Principal(PRINCIPAL_PERSON, "")
    assert auto.target == ""


def test_a_cron_job_owner_is_its_bot_or_person_and_its_creator_who_made_it() -> None:
    by_person = from_cron_job(_job(created_by="U1"))
    assert by_person.owner == by_person.creator == Principal(PRINCIPAL_PERSON, "U1")
    by_bot = from_cron_job(_job(member_id="momo", owner_member_id="helper", created_by="U1"))
    assert by_bot.owner == Principal(PRINCIPAL_BOT, "momo")
    assert by_bot.creator == Principal(PRINCIPAL_BOT, "helper")
    by_session = from_cron_job(_job(member_id="momo", session_key="dashboard:s1"))
    assert by_session.creator == Principal(PRINCIPAL_SESSION, "dashboard:s1")


def test_a_monitor_loop_targets_its_session_and_is_owned_as_derived() -> None:
    loop = NudgeLoop(id="l1", slot_key="dashboard_s1", message="keep going", idle_secs=1800)
    before = copy.deepcopy(loop)
    auto = from_nudge_loop(loop)
    assert loop == before
    assert (auto.id, auto.target) == ("watch:l1", "dashboard_s1")
    assert auto.owner == auto.creator == Principal(PRINCIPAL_SESSION, "dashboard_s1")
    assert auto.trigger.kind == TRIGGER_WATCH
    assert (auto.trigger.spec["subject"], auto.trigger.spec["every_secs"]) == ("prompt", 1800)
    assert auto.action.kind == ACTION_TURN
    assert "session" not in auto.action.spec


def test_a_registered_hook_targets_its_session_and_is_owned_by_its_bot() -> None:
    row = {"session_key": "hook:ci", "context_summary": "waiting on CI"}
    auto = from_hook_registration("ci", row)
    assert (auto.id, auto.trigger.kind, auto.target) == ("hook:ci", TRIGGER_EVENT, "hook:ci")
    assert auto.owner == auto.creator == Principal(PRINCIPAL_SESSION, "hook:ci")
    assert auto.trigger.spec["session_key"] == "hook:ci"
    bot_row = {"session_key": "hook:m:ci", "execution_context": {"member_id": "momo"}}
    bot_hook = from_hook_registration("m:ci", bot_row)
    assert (bot_hook.owner, bot_hook.target) == (Principal(PRINCIPAL_BOT, "momo"), "hook:m:ci")


def test_a_write_request_splits_creator_owner_and_target() -> None:
    watch = request_for("monitor_start", {"message": "go"}, caller="dashboard:s1").automation
    assert watch is not None
    assert watch.owner == watch.creator == Principal(PRINCIPAL_SESSION, "dashboard:s1")
    assert watch.target == "dashboard:s1"
    hook = request_for("register_hook", {"hook_id": "ci"}, caller="dashboard:s1").automation
    assert hook is not None
    assert (hook.owner, hook.target) == (Principal(PRINCIPAL_SESSION, "dashboard:s1"), "hook:ci")
    cron = request_for("cron_add", {"member_id": "momo"}, caller="dashboard:s1").automation
    assert cron is not None
    assert cron.owner == Principal(PRINCIPAL_BOT, "momo")
    assert (cron.creator, cron.target) == (Principal(PRINCIPAL_SESSION, "dashboard:s1"), "")


def test_the_shapes_refuse_unknown_kinds_and_are_frozen() -> None:
    with pytest.raises(ValueError):
        Trigger("sometimes")
    with pytest.raises(ValueError):
        Action("dance")
    with pytest.raises(ValueError):
        Principal("everyone")
    spec = {"k": 1}
    trig = Trigger(TRIGGER_TIME, spec)
    spec["k"] = 2
    assert trig.spec["k"] == 1
    with pytest.raises(TypeError):
        trig.spec["k"] = 3  # type: ignore[index]


def test_creator_owner_and_target_stay_independent() -> None:
    from dataclasses import replace

    from kiro_crew.automation_model import Automation

    person, bot = Principal(PRINCIPAL_PERSON, "u1"), Principal(PRINCIPAL_BOT, "momo")
    auto = Automation(
        id="a",
        store="s",
        record_id="r",
        creator=person,
        owner=bot,
        target="dashboard:elsewhere",
        trigger=Trigger(TRIGGER_TIME),
        action=Action(ACTION_TURN),
    )
    moved = replace(auto, target="dashboard:other")
    assert (moved.creator, moved.owner, moved.target) == (person, bot, "dashboard:other")
    # Projection: a Bot's job made by another Bot keeps both, with no target session.
    job = from_cron_job(_job(member_id="momo", owner_member_id="maker"))
    assert (job.owner, job.creator, job.target) == (bot, Principal(PRINCIPAL_BOT, "maker"), "")
    # Projection: a Bot's hook aimed at another session keeps owner = the Bot.
    row = {"session_key": "hook:other", "execution_context": {"member_id": "momo"}}
    hook = from_hook_registration("ci", row)
    assert (hook.owner, hook.target) == (bot, "hook:other")
    # Request: a session asking for a Bot's job is its creator, not its owner.
    cron = request_for("cron_add", {"member_id": "momo"}, caller="dashboard:s1").automation
    assert cron is not None
    assert (cron.owner, cron.creator) == (bot, Principal(PRINCIPAL_SESSION, "dashboard:s1"))
