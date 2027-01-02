"""The notes that wait on the person by their producer's word (``waits_on_person``).

With ``dashboard.smart_notification`` on, a note about work that stays stopped until the
person acts (a paused task run or loop, a scheduled job that is held, paused or refused),
one that needs their decision, and a reminder they asked for are stamped
``inbox: "waiting"``, while a note about work that ended is held; with Smart notification
off each is delivered as it always was. The flag is delivery-only, and neither an app
push nor ``meta`` can set it. The producers with a test file of their own pin their flag
there.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from real_dashboard_state import settle_notification_writes

from kiro_crew.autonudge import NudgeLoop
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.monitoring.models import MonitorOutcome, MonitorState
from kiro_crew.notifications import inbox
from kiro_crew.notifications.bus import (
    _RESERVED_NOTE_KEYS,
    NotificationPayload,
    NotificationValidationError,
    payload_from_legacy,
)
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _settle_writes():
    """Wait for queued notification appends before the conftest home pin is undone."""
    yield
    settle_notification_writes()


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.dnd.config_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def smart(monkeypatch):
    """Turn Smart notification on or off in the live snapshot the delivery sink reads."""

    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


def _state() -> DashboardState:
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


def _last(state: DashboardState) -> dict[str, Any]:
    return state._notification_log[-1]


async def _reminder(state: DashboardState, *, one_time: bool) -> dict[str, Any]:
    gw_ = _make_gw_for_llm()
    gw_.dashboard_state = state
    gw_._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(
        name="sim", message="Update the SIM", notify_only=True, delete_after_run=one_time
    )
    await gw.GatewayOrchestrator._deliver_cron_reminder(gw_, job)
    return _last(state)


def _orchestrator(state: DashboardState) -> Any:
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch: Any = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.slack = MagicMock()
    orch.slack.post_message = AsyncMock(return_value="111.1")
    orch._open_dm_with_retry = AsyncMock(return_value="D_OWNER")
    orch._deliver_cron_to_channel = AsyncMock(return_value=False)
    orch.dashboard_state = state
    return orch


def _job() -> CronJob:
    return CronJob(
        id="j", name="watcher", message="m", schedule=CronSchedule(kind="every", every_secs=600)
    )


async def _held_for_sign_in(
    state: DashboardState,
    *,
    sign_in: bool,
    denied: bool = False,
    parked: bool = False,
    one_time: bool = False,
    install_removed: bool = False,
) -> dict[str, Any]:
    orch = _orchestrator(state)
    job = _job()
    if one_time:
        job.schedule = CronSchedule(kind="at", at_ts=1.0)
    job.record_failure(auth_expiry=install_removed)
    job.refusal_cannot_clear = parked
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._alert_cron_failure(
            job, "sign in again", awaiting_sign_in=sign_in, denied=denied
        )
    return _last(state)


def _refused(state: DashboardState, *, offer: bool) -> dict[str, Any]:
    job = SimpleNamespace(id="job1", name="nightly")
    key = r"\bterraform\s+destroy\b"
    cron_deny_allow.notify_refused(state, job, {key: ("terraform destroy", True)}, {key: offer})
    return _last(state)


def _skill_candidate(state: DashboardState, monkeypatch) -> dict[str, Any]:
    from kiro_crew.dashboard import server

    staged: list = []
    monkeypatch.setattr(server, "set_pending_staged_hook", staged.append)
    monkeypatch.setattr(server, "set_pending_consumed_hook", lambda _hook: None)
    server._register_pending_skill_hooks(state)
    staged[0]({"slug": "tidy", "name": "tidy", "description": "d", "kind": "new"})
    return _last(state)


class TestTheScheduledJobAndSkillProducers:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("one_time", [True, False], ids=["one-time", "recurring"])
    async def test_a_reminder_waits(self, home, smart, one_time):
        smart(True)
        note = await _reminder(_state(), one_time=one_time)
        assert note["title"] == "Reminder: sim"
        assert (note["inbox"], note["priority"]) == ("waiting", "default")

    @pytest.mark.asyncio
    async def test_a_run_held_for_the_sign_in_waits(self, home, smart):
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=True)
        assert note["inbox"] == "waiting"

    @pytest.mark.asyncio
    async def test_a_plain_run_failure_is_held(self, home, smart):
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=False)
        assert note["inbox"] == "held"

    @pytest.mark.asyncio
    async def test_a_refused_run_waits(self, home, smart):
        """Every later run is refused too, until the person changes what refuses it."""
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=False, denied=True)
        assert note["inbox"] == "waiting"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("one_time", [True, False])
    async def test_a_one_time_job_its_own_setup_refuses_waits(self, home, smart, one_time):
        """Such as one whose chat was deleted: it is not tried again. A recurring job is."""
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=False, parked=True, one_time=one_time)
        assert note["inbox"] == ("waiting" if one_time else "held")

    @pytest.mark.asyncio
    async def test_a_job_whose_install_was_removed_waits_for_the_restart(self, home, smart):
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=False, install_removed=True)
        assert (note["inbox"], note["job_waits"]) == ("waiting", "run")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("signed_out", [True, False])
    async def test_an_agent_job_waits_only_for_a_sign_in(self, home, smart, signed_out):
        smart(True)
        state = _state()
        orch = _orchestrator(state)
        with patch.object(gw, "sel", lambda: MagicMock()):
            await orch._cron_single_failure(
                _job(), RuntimeError("x"), "cron:j", False, True, False, _auth_expiry=signed_out
            )
        note = _last(state)
        assert note["inbox"] == ("waiting" if signed_out else "held")
        assert note.get("job_waits") == ("run" if signed_out else None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", [True, False], ids=["agent", "script"])
    @pytest.mark.parametrize("signed_out", [True, False])
    async def test_a_sign_in_waits_from_the_first_failure_without_a_sound(
        self, home, smart, agent, signed_out
    ):
        """The person asked to be alerted after three: the bell lists it, and rings nothing."""
        smart(True)
        state = _state()
        orch = _orchestrator(state)
        job = _job()
        job.alert_after_failures = 3
        with patch.object(gw, "sel", lambda: MagicMock()):
            if agent:
                await orch._cron_single_failure(
                    job, RuntimeError("x"), "cron:j", False, True, False, _auth_expiry=signed_out
                )
            else:
                job.record_failure(auth_expiry=signed_out)
                await orch._alert_cron_failure(job, "sign in again")
        note = _last(state)
        assert "1 of 3" in note["title"] or "until failure 3" in note["body"]
        assert note["inbox"] == ("waiting" if signed_out else "held")
        assert note.get("job_waits") == ("run" if signed_out else None)
        assert note["no_sound"] is True
        orch.slack.post_message.assert_not_awaited()

    def test_a_resource_subscription_that_stays_paused_waits(self, home, smart):
        from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher

        smart(True)
        state = _state()
        wakes = ResourceWakeDispatcher.__new__(ResourceWakeDispatcher)
        wakes._state = lambda: state
        wakes._report_liveness_pause(SimpleNamespace(server="docs", reason="no subscribe"))
        note = _last(state)
        assert (note["title"], note["inbox"]) == ("Resource subscription paused", "waiting")

    @pytest.mark.parametrize("offer", [True, False], ids=["allow-offered", "no-allow"])
    def test_a_job_a_rule_refuses_waits(self, home, smart, monkeypatch, offer):
        """Every later run is refused too, and it is said once per job and rule."""
        monkeypatch.setenv("KIROCREW_HOME", str(home / "home"))
        smart(True)
        assert _refused(_state(), offer=offer)["inbox"] == "waiting"

    @pytest.mark.asyncio
    async def test_a_job_that_paused_itself_waits(self, home, smart):
        smart(True)
        state = _state()
        orch = _orchestrator(state)
        with patch.object(gw, "sel", lambda: MagicMock()):
            await orch._alert_cron_auto_paused(_job(), 5, "boom")
        note = _last(state)
        assert note["title"] == "Cron: watcher paused itself"
        assert (note["inbox"], note["job_waits"]) == ("waiting", "resume")

    def test_a_schedule_that_could_not_be_read_waits(self, home, smart):
        smart(True)
        state = _state()
        orch = _orchestrator(state)
        orch._cron_quarantine = home / "crons.json.unreadable"
        orch._announce_cron_quarantine()
        assert _last(state)["inbox"] == "waiting"

    def test_jobs_missing_their_mcp_servers_wait(self, home, smart):
        from kiro_crew.cron_service.mcp_check import MissingServer
        from kiro_crew.notifications import cron_mcp_check_note

        smart(True)
        state = _state()
        found = {"j": ("nightly", [MissingServer(server="alpha", reason="not configured")])}
        state.notification_bus.push(cron_mcp_check_note._payload(found))
        assert _last(state)["inbox"] == "waiting"

    def test_a_skill_candidate_waits_without_a_sound(self, home, smart, monkeypatch):
        smart(True)
        note = _skill_candidate(_state(), monkeypatch)
        assert note["channel"] == "system.skills"
        assert (note["inbox"], note["priority"], note["no_sound"]) == ("waiting", "default", True)

    def test_a_plain_cron_result_is_held(self, home, smart):
        smart(True)
        state = _state()
        state.notify("cron", "Cron: report", "done", meta={"job_id": "j"})
        assert (_last(state)["inbox"], _last(state)["priority"]) == ("held", "passive")


async def _task_note(
    state: DashboardState, title: str, *, status: str = "paused"
) -> dict[str, Any]:
    """*title* through the gateway's own Task Runner sink, its run in *status*."""
    orch = _orchestrator(state)
    orch.sessions = MagicMock()
    orch.ctx_builder = MagicMock()
    orch.conv_log = MagicMock()
    orch.consolidator = MagicMock()
    orch.slack = None
    with patch("kiro_crew.slack.gateway.TaskRunner") as runner:
        runner.return_value._runs = {"task_1": MagicMock(status=status)}
        orch._init_task_runner()
    await runner.call_args.kwargs["on_notify"](title, "body", "task_1")
    return _last(state)


def _loop(**fields: Any) -> NudgeLoop:
    return NudgeLoop(
        id="loop", slot_key="chat-7-1700000000", message="babysit", max_cycles=24, **fields
    )


def _monitor(outcome: MonitorOutcome, reason: str) -> NudgeLoop:
    loop = NudgeLoop(id="monitor", slot_key="chat-1-1700000000", message="")
    loop.active = False
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="https://github.com/acme/widgets/pull/7",
        objective="review_ready",
        created_ts=1.0,
        outcome=outcome,
        stopped_at=2.0,
        stopped_reason=reason,
    )
    return loop


class TestWorkThatStaysStopped:
    """Nothing starts it again but the person, so its note waits on them."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "title, inbox",
        [
            ("[Nightly build] Task 2 needs input", "waiting"),
            ("[Nightly build] Task 2 denied", "waiting"),
            ("[Nightly build] Run not auto-resumed", "waiting"),
            ("[Nightly build] Error: Task not saved", "waiting"),
            # The approval itself is listed; its notice would list it twice.
            ("[Nightly build] Task 2 requires approval", "held"),
            ("[Nightly build] Task completed", "held"),
            ("[Nightly build] Error: Task 2/3 failed", "held"),
            # A run's own name never decides: only how the heading ends.
            ("[Find why access was denied] Done: Task 1/3", "held"),
        ],
    )
    async def test_a_paused_task_run_waits_and_one_that_reports_does_not(
        self, home, smart, title, inbox
    ):
        smart(True)
        note = await _task_note(_state(), title)
        assert (note["title"], note["inbox"]) == (title, inbox)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "title, step",
        [
            ("[Nightly build] Task 2 needs input", 2),
            ("[Nightly build] Task 12 denied", 12),
            # The run waits, but on no one step.
            ("[Nightly build] Run not auto-resumed", None),
            ("[Nightly build] Error: Task 2/3 failed", None),
            # A run's own name is never read as the step.
            ("[Task 7 needs input] Run not auto-resumed", None),
        ],
    )
    async def test_a_paused_runs_note_names_the_step_it_is_paused_on(
        self, home, smart, title, step
    ):
        smart(True)
        assert (await _task_note(_state(), title)).get("task_index") == step

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["failed", "cancelling", "completed"])
    async def test_a_step_that_asks_after_its_run_ended_waits_for_nothing(
        self, home, smart, status
    ):
        """Another step running beside it failed the run first."""
        smart(True)
        note = await _task_note(_state(), "[Nightly] Task 2 needs input", status=status)
        assert note["inbox"] == "held" and "run_paused" not in note

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    async def test_a_step_that_asked_ends_its_title_as_the_sink_reads_it(self, smart, on):
        from kiro_crew.dashboard import task_run_notices
        from kiro_crew.task_executor import _pause_on_options
        from kiro_crew.task_models import Project, Task

        smart(on)
        run = Project(spec_path="t.md", spec_content="s", status="running")
        step = Task(index=2, title="Build", description="d")
        step.result = "Which branch?\n\n[OPTIONS: main | release]"
        said: list[tuple[str, str]] = []

        async def on_notify(title: str, body: str, *, run: Any) -> None:
            said.append((title, body))

        assert await _pause_on_options(run, step, on_notify)
        assert run.status == "paused"
        runner = MagicMock(_runs={"r": run})
        fields = [task_run_notices.pause_fields(t, runner, "r") for t, _ in said]
        assert fields == [{"run_paused": True, "task_index": 2}]
        # The note and the step say the same way to answer, in the page's own words. With
        # the setting off, both read as before it.
        way = "add your answer to the task description, save it, then press Resume."
        before = "Edit this step with your answer, then Resume."
        asked = "Which branch? [main | release]"
        assert said[0][1] == (
            f"Build\n\n{asked}\n\nIn Task Runner, {way}" if on else f"Build\n{asked}\n{before}"
        )
        assert step.error == f"Waiting on input: {asked}\n" + (
            f"To answer, {way}" if on else before
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    @pytest.mark.parametrize("route", ["execute_plan", "retry"])
    async def test_resuming_the_run_reads_its_pause_note_and_no_other(
        self, home, smart, monkeypatch, task_runner_on, route, on
    ):
        from handlers_taskrunner_coverage_helpers import _request

        from kiro_crew.dashboard import inbox_settle
        from kiro_crew.dashboard.handlers import taskrunner as routes

        smart(True)
        state = _state()
        # On a channel the person raised to critical, a step's result waits in the bell
        # too, until they read it: resuming a later step does not answer it.
        state.notification_channel_settings.update("system.taskrunner", priority="critical")
        result = await _task_note(state, "[Nightly build] Done: Task 1/3")
        assert result["inbox"] == "waiting"
        asked = await _task_note(state, "[Nightly build] Task 2 needs input")
        state.notify("taskrunner", "[Other] Task 1 needs input", "b", meta={"task_id": "task_2"})
        other = _last(state)
        smart(on)
        runner = MagicMock(_runs={"task_1": MagicMock(task_id="task_1")})
        runner.execute_plan = AsyncMock()
        runner.retry_from_task = AsyncMock()
        state.task_runner = runner
        monkeypatch.setattr(routes, "_canonical_task_reference", lambda _runner, ref: ref)
        answer = await getattr(routes, f"api_taskrunner_{route}")(
            _request(state, match_info={"task_id": "task_1"}, json_body={})
        )
        assert answer.status == 200
        await asyncio.wait_for(asyncio.gather(*inbox_settle._pending), FALLBACK_TIMEOUT_SECS)
        # With the setting off, resuming a run reads no note, as before the setting.
        read = [bool(note.get("acked")) for note in (asked, result, other)]
        assert read == [on, False, False]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    @pytest.mark.parametrize("end", ["delete_run", "cancel_paused"])
    async def test_ending_a_paused_run_reads_its_pause_note(self, home, smart, end, on):
        """Whichever page or tool asked: each ends the run through the runner. The stored
        title of a run with the longest name is cut, and says nothing of the pause."""
        from kiro_crew.dashboard import inbox_settle
        from kiro_crew.task_models import Project

        smart(True)
        state = _state()
        asked = await _task_note(state, f"[{'n' * 500}] Task 2 needs input")
        assert not asked["title"].endswith("needs input")
        smart(on)
        orch = _orchestrator(state)
        orch.sessions = MagicMock()
        orch._init_task_runner()
        run = Project(spec_path=str(home / "spec.md"), spec_content="s", status="paused")
        run.task_id = "task_1"
        orch.task_runner._runs = {"task_1": run}
        assert await getattr(orch.task_runner, end)("task_1") is True
        await asyncio.wait_for(asyncio.gather(*inbox_settle._pending), FALLBACK_TIMEOUT_SECS)
        assert bool(asked.get("acked")) is on

    @pytest.mark.asyncio
    async def test_a_cancel_whose_caller_left_still_reads_the_pause_note(self, home, smart):
        from kiro_crew.dashboard import inbox_settle
        from kiro_crew.task_models import Project

        smart(True)
        state = _state()
        asked = await _task_note(state, "[Nightly build] Task 2 needs input")
        orch = _orchestrator(state)
        orch.sessions = MagicMock()
        orch._init_task_runner()
        run = Project(spec_path=str(home / "spec.md"), spec_content="s", status="paused")
        run.task_id = "task_1"
        runner = orch.task_runner
        runner._runs = {"task_1": run}
        saving, saved = asyncio.Event(), asyncio.Event()

        async def _settle(*_args: Any, **_kw: Any) -> None:
            saving.set()
            await asyncio.wait_for(saved.wait(), FALLBACK_TIMEOUT_SECS)

        runner._settle_stopped_run = _settle
        call = asyncio.create_task(runner.cancel_paused("task_1"))
        await asyncio.wait_for(saving.wait(), FALLBACK_TIMEOUT_SECS)
        ending = runner._stop_settles["task_1"]
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        saved.set()
        await asyncio.wait_for(ending, FALLBACK_TIMEOUT_SECS)
        await asyncio.wait_for(asyncio.gather(*inbox_settle._pending), FALLBACK_TIMEOUT_SECS)
        assert asked["acked"] is True

    def test_a_held_loop_waits(self, home, smart):
        smart(True)
        state = _state()
        loop = _loop(cycle_count=3)
        assert _orchestrator(state)._notify_nudge_held(loop)
        note = _last(state)
        assert (note["inbox"], note["loop_waits"]) == ("waiting", loop.slot_key)

    @pytest.mark.parametrize(
        "loop, inbox",
        [
            (_loop(cycle_count=24), "waiting"),
            (_monitor(MonitorOutcome.BLOCKED, "pull_request_closed"), "waiting"),
            (_monitor(MonitorOutcome.BUDGET, "budget"), "waiting"),
            (_monitor(MonitorOutcome.SUCCESS, "review_ready"), "held"),
            (_monitor(MonitorOutcome.SUCCESS, "pull_request_merged"), "held"),
        ],
        ids=["cycle-cap", "closed-unmerged", "budget", "review-ready", "merged"],
    )
    def test_a_loop_waits_only_when_it_stopped_short_of_its_goal(self, home, smart, loop, inbox):
        smart(True)
        state = _state()
        assert _orchestrator(state)._notify_nudge_expired(loop)
        note = _last(state)
        assert note["inbox"] == inbox
        assert note.get("loop_waits") == (loop.slot_key if inbox == "waiting" else None)

    def test_loops_left_without_auto_approve_wait(self, home, smart, monkeypatch):
        from kiro_crew.dashboard import server

        svc = MagicMock(list_all=lambda: [_loop()])
        monkeypatch.setattr(server, "_autonudge_get", lambda: svc)
        smart(True)
        state = _state()
        server._notify_unattended_expiry(state, "dashboard")
        assert _last(state)["inbox"] == "waiting"

    def test_a_chat_at_its_turn_limit_waits(self, home, smart):
        from kiro_crew.messaging import turn_ceiling

        smart(True)
        state = _state()
        turn_ceiling._notification_sink("slack:C1:1.0", "slack")
        note = _last(state)
        assert (note["title"], note["inbox"]) == ("Conversation paused: turn limit", "waiting")

    def test_unsaved_work_in_an_environment_waits(self, home, smart):
        from kiro_crew.coder.retention import feed_notifier

        smart(True)
        state = _state()
        notify = feed_notifier(state)
        assert notify is not None
        notify("Unsaved work", "Commit it.")
        assert _last(state)["inbox"] == "waiting"

    def test_messages_lost_in_a_tab_hand_over_wait_to_be_sent_again(self, home, smart):
        from kiro_crew.dashboard.chat_api.handover_drain import _report_lost_queued_prompts

        smart(True)
        state = _state()
        _report_lost_queued_prompts(state, "chat-1", 2, "chat-1-history")
        assert _last(state)["inbox"] == "waiting"

    @pytest.mark.asyncio
    async def test_a_programs_message_a_closed_chat_never_ran_waits(self, home, smart):
        from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND
        from kiro_crew.dashboard.slot_close_handoff import _notify_unsaved_messages

        smart(True)
        state = _state()
        closed = state.get_or_create_slot("chat-1")
        closed.queue_append("backup is done", kind=CRON_NOTIFICATION_KIND)
        state._slots.pop("chat-1")
        await _notify_unsaved_messages(state, closed)
        assert (_last(state)["body"], _last(state)["inbox"]) == ("backup is done", "waiting")

    def test_an_updated_app_whose_setup_script_failed_waits(self, home, smart):
        from kiro_crew.apps.routes_lifecycle import _note_on_enable_failed_after_update_to

        smart(True)
        state = _state()
        _note_on_enable_failed_after_update_to(state, "demo", "exit 1")
        assert _last(state)["inbox"] == "waiting"

    def test_a_knowledge_library_that_was_reset_waits_for_its_sources(self, home, smart):
        smart(True)
        state = _state()
        damaged = SimpleNamespace(
            kept_as="knowledge.db.bad",
            warnings=["Add your sources again."],
            side_files=[],
            tell_when_log_is_lost=lambda tell: None,
        )
        with patch(
            "kiro_crew.dashboard.state_parts.dashboard_state.KnowledgeStore.open_recovering",
            return_value=damaged,
        ):
            assert state.knowledge_store is damaged
        assert _last(state)["inbox"] == "waiting"

    def test_a_knowledge_library_that_lost_its_log_waits_for_the_restart(self, home, smart):
        smart(True)
        state = _state()
        told = []
        library = SimpleNamespace(
            kept_as="",
            warnings=[],
            side_files=[home / "knowledge.db.unsaved-1"],
            tell_when_log_is_lost=told.append,
        )
        with patch(
            "kiro_crew.dashboard.state_parts.dashboard_state.KnowledgeStore.open_recovering",
            return_value=library,
        ):
            assert state.knowledge_store is library
        assert "knowledge.db.unsaved-1" in _last(state)["body"]
        assert (home / "knowledge.db.unsaved-1.told").exists()
        assert _last(state)["inbox"] == "waiting"
        told[0]("Restart Kiro Crew.")
        assert _last(state)["body"] == "Restart Kiro Crew."
        assert _last(state)["inbox"] == "waiting"


class TestTheAgentsOwnMessage:
    """``send_message`` (and a script's ``ctx.notify``) with and without its flag."""

    @staticmethod
    async def _send(state: DashboardState, body: dict[str, Any]) -> dict[str, Any]:
        from kiro_crew.dashboard.handlers import api_send_message

        app = web.Application()
        app.router.add_post("/api/send-message", api_send_message)
        app["state"] = state
        with patch("kiro_crew.sel.sel", return_value=MagicMock()):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post("/api/send-message", json=body)
                assert resp.status == 200
                return await resp.json()

    @pytest.mark.asyncio
    async def test_a_routine_report_is_held_and_the_answer_says_so(self, home, smart):
        smart(True)
        state = _state()
        answer = await self._send(state, {"text": "Nightly sweep done."})
        assert _last(state)["inbox"] == "held" and answer["held"] is True

    @pytest.mark.asyncio
    async def test_the_flag_makes_it_wait(self, home, smart):
        smart(True)
        state = _state()
        answer = await self._send(state, {"text": "The disk is full.", "waits_on_person": True})
        assert _last(state)["inbox"] == "waiting" and "held" not in answer

    @pytest.mark.asyncio
    async def test_off_the_flag_only_marks_it_and_nothing_is_held(self, home, smart):
        smart(False)
        state = _state()
        answer = await self._send(state, {"text": "The disk is full.", "waits_on_person": True})
        assert "inbox" not in _last(state) and "held" not in answer
        assert inbox.is_waiting(_last(state))

    @pytest.mark.parametrize("held", [True, False])
    def test_the_tool_tells_the_agent_its_message_was_not_shown(self, held):
        from kiro_crew.mcp_core import _call_tool

        with (
            patch("kiro_crew.mcp_core._post") as post,
            patch.dict("os.environ", {"KIROCREW_SESSION_KEY": "dashboard:chat-1"}),
        ):
            post.return_value = {"ok": True, **({"held": True} if held else {})}
            said = _call_tool("send_message", {"text": "x", "waits_on_person": True})
        assert post.call_args[0][1]["waits_on_person"] is True
        assert said.startswith("Notification delivered.")
        assert ("NOT shown" in said and "waits_on_person=true" in said) is held

    @pytest.mark.parametrize("on", [True, False])
    def test_the_flag_is_advertised_only_while_the_setting_is_on(self, monkeypatch, on):
        from kiro_crew.mcp_tools.catalog import messaging

        monkeypatch.setattr(
            "kiro_crew.mcp_tools.control_parts.schemas.smart_notification_on", lambda: on
        )
        (tool,) = [row for row in messaging.schemas() if row["name"] == "send_message"]
        assert ("waits_on_person" in tool["inputSchema"]["properties"]) is on

    def test_a_scripts_notify_forwards_the_flag(self):
        from kiro_crew.cron_script_context import ScriptContext

        ctx = ScriptContext.__new__(ScriptContext)
        ctx.job = SimpleNamespace(id="j1")
        sent: list[dict[str, Any]] = []
        ctx._post = lambda _path, payload: sent.append(payload) or {"ok": True}  # type: ignore
        ctx.notify("The disk is full.", waits_on_person=True)
        assert sent[0]["waits_on_person"] is True and sent[0]["caller_session"] == "cron:j1"


class TestSettingOff:
    @staticmethod
    def _unchanged(notes: list[dict[str, Any]], titles: list[str]) -> None:
        assert [note["title"] for note in notes] == titles
        for note in notes:
            assert "inbox" not in note
            assert "waits_on_person" not in note
            # The one thing added: what waits is then listed once the setting is on.
            assert note["waits"] is True
            assert note["priority"] == "default"
        settle_notification_writes()
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert "waits_on_person" not in stored

    @pytest.mark.asyncio
    async def test_the_cron_producers_are_unchanged(self, home, smart):
        smart(False)
        state = _state()
        notes = [
            await _reminder(state, one_time=False),
            await _held_for_sign_in(state, sign_in=True),
        ]
        self._unchanged(notes, ["Reminder: sim", "Cron: watcher"])

    @pytest.mark.asyncio
    async def test_the_stopped_work_producers_are_unchanged(self, home, smart):
        smart(False)
        state = _state()
        notes = [await _task_note(state, "[Nightly] Task 2 needs input")]
        assert _orchestrator(state)._notify_nudge_held(_loop(cycle_count=3))
        notes.append(_last(state))
        self._unchanged(
            notes,
            [
                "[Nightly] Task 2 needs input",
                "Monitoring loop paused — a tool approval went unanswered",
            ],
        )

    def test_the_refusal_and_the_skill_candidate_are_unchanged(self, home, smart, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(home / "home"))
        smart(False)
        state = _state()
        notes = [_refused(state, offer=True), _skill_candidate(state, monkeypatch)]
        self._unchanged(notes, ["Cron job nightly was refused", notes[1]["title"]])
        assert notes[1]["channel"] == "system.skills"


class TestTheFlag:
    def test_it_is_delivery_only(self, home, smart):
        smart(True)
        state = _state()
        broadcast: list[dict] = []
        state._broadcast = broadcast.append
        state.notify("cron", "Reminder: x", "y", waits_on_person=True)
        note = _last(state)
        assert note["inbox"] == "waiting"
        assert "waits_on_person" not in note
        assert broadcast == [note]
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert "waits_on_person" not in stored

    def test_meta_cannot_set_it(self, home, smart):
        smart(True)
        assert "waits_on_person" in _RESERVED_NOTE_KEYS
        state = _state()
        state.notify("cron", "Cron: report", "done", meta={"waits_on_person": True})
        assert _last(state)["inbox"] == "held"

    def test_it_changes_nothing_about_do_not_disturb(self, home, smart):
        from kiro_crew.notifications.dnd import DoNotDisturb

        smart(True)
        state = _state()
        state.notification_dnd = DoNotDisturb(lambda: 1_800_000_000.0)
        state.notification_dnd.set_manual()
        state.notify("cron", "Reminder: x", "y", waits_on_person=True)
        note = _last(state)
        # Silenced as before, and still listed as waiting, so it is not lost.
        assert (note["silenced"], note["priority"], note["inbox"]) == (True, "passive", "waiting")

    @pytest.mark.parametrize("bad", ["yes", 1, None])
    def test_a_non_boolean_is_refused(self, bad):
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="", waits_on_person=bad
            ).validate()

    def test_the_legacy_adapter_carries_it(self):
        assert payload_from_legacy("cron", "t", "b", waits_on_person=True).waits_on_person is True

    @pytest.mark.asyncio
    async def test_an_app_push_cannot_set_it(self, home, smart, monkeypatch):
        from kiro_crew.dashboard.handlers.notifications_push import api_push_notification

        smart(True)
        state = _state()

        @web.middleware
        async def as_app(request, handler):
            request["app"] = "radar"
            return await handler(request)

        app = web.Application(middlewares=[as_app])
        app["state"] = state
        app.router.add_post("/api/notifications/push", api_push_notification)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
            lambda *_a, **_k: {"ticket": "default"},
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/notifications/push",
                json={
                    "channel": "ticket",
                    "title": "t",
                    "body": "b",
                    "waits_on_person": True,
                    "meta": {"waits_on_person": True, "inbox": "waiting"},
                },
            )
            assert resp.status == 200, await resp.text()
        note = _last(state)
        assert note["source"] == "app:radar"
        assert (note["inbox"], note["priority"]) == ("held", "passive")

    def test_the_crew_api_takes_no_such_field(self):
        from kiro_crew.dashboard import crew_api_notifications

        assert "waits_on_person" not in crew_api_notifications._FIELDS


@pytest.mark.parametrize("review", [True, False], ids=["needs review", "failed"])
def test_an_app_update_waits_only_while_it_needs_the_owners_review(home, smart, review):
    from kiro_crew.apps import auto_update

    smart(True)
    state = _state()
    candidate = auto_update.Candidate(name="notes", installed="1.0.0", published="1.1.0")
    make = auto_update.consent_note if review else auto_update.failed_note
    auto_update.deliver(state, make(candidate, "it asks for more"))
    note = _last(state)
    assert note["channel"] == auto_update.NOTE_CHANNEL
    # Quiet either way: its channel is, and an update can wait for the person to look.
    assert (note["inbox"], note["priority"]) == ("waiting" if review else "held", "passive")


def test_the_dead_turn_note_waits(home, smart):
    """A chat turn that died is ``dnd_exempt``, so it waits on the person."""
    import kiro_crew.dashboard.chat_runner as cr

    smart(True)
    state = _state()
    slot = state.get_or_create_slot("chat-1-123")
    cr._notify_turn_died(
        SimpleNamespace(slot=slot, state=state, session_key="sid-1"), "chat_stopped_error"
    )
    note = _last(state)
    assert note["channel"] == "system.turn"
    assert (note["inbox"], note["priority"]) == ("waiting", "default")


#: Every note field the inbox rule reads to name a wait, fold a note into one, settle
#: it or say it waits (``notifications.inbox``, ``inbox_settle``, ``member_message_notes``,
#: the dashboard's ``sameWait`` / ``mirrorsChatWait``): each is gateway-stamped.
_INBOX_IDENTITY_FIELDS = (
    "inbox",
    "waits_on_person",
    "dnd_exempt",
    "held_priority",
    "reply_ts",
    "offers_choices",
    "kas_ask",
    "acked",
    "silenced",
)
_FORGED = {
    "inbox": "waiting",
    "waits_on_person": True,
    "dnd_exempt": True,
    "held_priority": "critical",
    "reply_ts": "t1",
    "offers_choices": True,
    "kas_ask": "wf-1:node-2",
    "acked": True,
    "silenced": True,
}


class TestNoProducerCanForgeAWait:
    def test_every_field_the_inbox_rule_reads_is_reserved(self):
        assert set(_INBOX_IDENTITY_FIELDS) <= _RESERVED_NOTE_KEYS

    def test_a_gateway_or_agent_notification_meta_cannot_set_them(self, home, smart):
        smart(True)
        state = _state()
        state.notify("agent", "t", "b", meta={"slot": "chat-1", **_FORGED})
        note = _last(state)
        assert note["inbox"] == "held" and not note.get("acked") and not note.get("silenced")
        for field in (
            "waits_on_person",
            "dnd_exempt",
            "reply_ts",
            "offers_choices",
            "kas_ask",
        ):
            assert field not in note, field
        assert note.get("held_priority") != "critical"

    @pytest.mark.asyncio
    async def test_an_app_push_meta_cannot_set_them(self, home, smart, monkeypatch):
        from kiro_crew.dashboard.handlers.notifications_push import api_push_notification

        smart(True)
        state = _state()

        @web.middleware
        async def as_app(request, handler):
            request["app"] = "radar"
            return await handler(request)

        app = web.Application(middlewares=[as_app])
        app["state"] = state
        app.router.add_post("/api/notifications/push", api_push_notification)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
            lambda *_a, **_k: {"ticket": "default"},
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/notifications/push",
                json={
                    "channel": "ticket",
                    "title": "t",
                    "body": "b",
                    "meta": {"slot": "chat-1", **_FORGED},
                },
            )
            assert resp.status == 200, await resp.text()
        note = _last(state)
        assert note["source"] == "app:radar" and note["inbox"] == "held"
        for field in (
            "waits_on_person",
            "dnd_exempt",
            "reply_ts",
            "offers_choices",
            "kas_ask",
        ):
            assert field not in note, field

    def test_the_crew_api_takes_none_of_them(self):
        from kiro_crew.dashboard import crew_api_notifications

        assert not set(_INBOX_IDENTITY_FIELDS) & crew_api_notifications._FIELDS

    def test_the_gateway_producers_stamp_them_as_fields(self, home, smart):
        smart(True)
        state = _state()
        state.notify("agent", "t", "b", meta={"slot": "chat-1"}, kas_ask="k")
        assert _last(state)["kas_ask"] == "k"
