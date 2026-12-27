"""KAS background jobs: which sessions get them, the record, the wake turn, the limits."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.harness.kas_version_floors import KAS_JOBS_MIN_KIRO_CLI, kas_jobs_floor_met
from kiro_crew.acp.runtime import AcpRuntime, AcpSessionHandle
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue, frame_queue_for
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
)
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_job_relief as relief
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.ws_event_scope import _SLOT_SCOPED_EVENTS
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until, await_until

_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS) + ["_kiro/x"]}}}


def test_the_setting_is_stated_on_or_off_never_left_out():
    assert jobs.jobs_settings(True) == {
        "universalBackgroundTool": {"enabled": True, "autoMoveToBackground": True}
    }
    assert jobs.jobs_settings(False) == {"universalBackgroundTool": {"enabled": False}}
    # The person's Auto background switch off: jobs on, nothing moves on its own.
    assert jobs.jobs_settings(True, auto_move=False) == {
        "universalBackgroundTool": {"enabled": True, "autoMoveToBackground": False}
    }
    assert jobs.jobs_settings(False, auto_move=False) == {
        "universalBackgroundTool": {"enabled": False}
    }


@pytest.mark.parametrize(
    "stored,run,expected",
    [
        (True, False, True),
        (False, False, False),
        # A cron run or a sub-agent has no person to move its calls.
        (False, True, True),
    ],
)
def test_auto_background_follows_the_switch_except_for_a_run(monkeypatch, stored, run, expected):
    monkeypatch.setattr(jobs, "run_reads_jobs", lambda _key: run)
    cfg = SimpleNamespace(agent=SimpleNamespace(kas_auto_background=stored))
    assert jobs.auto_background_on("dashboard:chat-1", cfg) is expected


def test_auto_background_is_on_when_the_config_cannot_be_read(monkeypatch):
    monkeypatch.setattr(jobs, "run_reads_jobs", lambda _key: False)
    assert jobs.auto_background_on("dashboard:chat-1", SimpleNamespace()) is True


def test_the_settings_switch_can_save_the_auto_background_key():
    """The Settings row PATCHes this key; with no rule the route answers 400."""
    from kiro_crew.dashboard.handlers.core_config_schema import _editable_config_spec

    assert _editable_config_spec("agent.kas_auto_background") == {"type": "bool"}


def test_the_auto_background_config_key_defaults_on_and_reads_false():
    from kiro_crew.config.loader_builders import _agent_section_fields

    assert _agent_section_fields({}).kas_auto_background is True
    assert _agent_section_fields({"kas_auto_background": False}).kas_auto_background is False


@pytest.mark.parametrize(
    "key,agent,expected",
    [
        ("dashboard:chat-1", "default", True),
        ("dashboard_chat-1", "kirocrew", True),
        ("cron:nightly", "default", False),
        # A native Slack thread no typed turn recorded as unbound: a channel's session.
        ("slack:123.4", "default", False),
        ("subagent:abc", "default", False),
        ("dashboard:chat-1", "kirocrew-worker", True),
        ("dashboard:member-ada", "kirocrew", False),
    ],
)
def test_a_plain_chat_a_worker_and_a_conductor_get_jobs(key, agent, expected):
    # Every kind of chat: test_kas_background_jobs_workers.py and
    # test_kas_background_jobs_one_classifier.py.
    assert jobs.chat_gets_jobs(key, agent) is expected


def test_a_native_slack_thread_its_typed_turn_ran_unbound_gets_jobs(monkeypatch):
    monkeypatch.setattr(bt, "_SLACK_BINDINGS", {})
    bt.note_slack_binding("slack:123.4", bound=False)
    assert jobs.chat_kind("slack:123.4", "default") == jobs.CHAT_SLACK_THREAD
    assert jobs.chat_gets_jobs("slack:123.4", "default") is True


def test_a_conductor_chat_gets_jobs(monkeypatch):
    import kiro_crew.crew_mode as crew_mode

    monkeypatch.setattr(crew_mode, "conductor_agents", lambda: frozenset({"kirocrew-conductor"}))
    assert jobs.chat_gets_jobs("dashboard:chat-1", "kirocrew-conductor") is True


def test_the_engine_must_list_all_three_job_methods():
    assert jobs.engine_has_jobs(_CAPS) is True
    partial = {"_meta": {"kiro": {"extensionMethods": [bt.METHOD_JOB_CANCEL]}}}
    assert jobs.engine_has_jobs(partial) is False
    assert jobs.engine_has_jobs({}) is False
    assert jobs.engine_has_jobs(None) is False


def test_the_kiro_cli_floor_says_nothing_for_an_unknown_version():
    assert kas_jobs_floor_met(None) is True
    assert kas_jobs_floor_met(KAS_JOBS_MIN_KIRO_CLI) is True
    assert kas_jobs_floor_met((3, 10, 9)) is False


def test_a_relay_below_the_floor_states_jobs_off(monkeypatch):
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)
    runtime = SimpleNamespace(
        _agent_capabilities=_CAPS, _harness=SimpleNamespace(jobs_floor_met=False)
    )
    assert asyncio.run(jobs.kas_jobs_on(runtime, "dashboard:chat-1", "default")) is False
    runtime._harness.jobs_floor_met = True
    assert asyncio.run(jobs.kas_jobs_on(runtime, "dashboard:chat-1", "default")) is True


def test_with_agent_started_turns_off_no_session_gets_jobs(monkeypatch):
    # Off, nothing reads the turn a job's end starts, so no session may start jobs.
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: False)
    assert jobs.session_gets_jobs("dashboard:chat-1", "default", _CAPS) is False


def test_started_turns_reads_an_exact_true_only():
    def cfg(value):
        return SimpleNamespace(agent=SimpleNamespace(agent_started_turns=value))

    assert jobs.started_turns_on(cfg(True)) is True
    assert jobs.started_turns_on(cfg(False)) is False
    assert jobs.started_turns_on(cfg("true")) is False
    assert jobs.started_turns_on(SimpleNamespace()) is False


def test_a_users_own_turn_start_opens_no_wake_turn():
    def frame(**kiro):
        return SimpleNamespace(
            params={
                "update": {
                    "sessionUpdate": "session_info_update",
                    "_meta": {"kiro": {"kind": "turn_start", **kiro}},
                }
            }
        )

    assert jobs.starts_wake_turn(frame()) is True
    assert jobs.starts_wake_turn(frame(userMessageTag="prompt_1")) is False
    card = SimpleNamespace(params={"update": {"sessionUpdate": "tool_call_update"}})
    assert jobs.starts_wake_turn(card) is False


def test_wake_reason_reads_only_agent_initiated_chunks():
    def chunk(**kiro):
        return {"sessionUpdate": "agent_message_chunk", "_meta": {"kiro": kiro}}

    assert jobs.wake_reason(chunk(agentInitiated=True, agentInitiatedReason="job-end-wake")) == (
        jobs.ORIGIN_JOB_END
    )
    assert jobs.wake_reason(chunk(agentInitiated=True, agentInitiatedReason="silence")) == (
        jobs.ORIGIN_CHECK_IN
    )
    assert jobs.wake_reason(chunk()) is None


@pytest.mark.asyncio
async def test_a_kas_chat_that_gets_jobs_skips_the_warm_pool(monkeypatch):
    # A pooled KAS session stated jobs off for no session key; a plain chat
    # cold-starts so its own start states them on.
    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.session import SessionManager

    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)
    cfg = _cfg({}, pool_size=2)
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    manager = SessionManager(cfg, provider_factory=_recording_factory([]))
    claim = AsyncMock(return_value=None)
    manager._drain_and_claim = claim
    manager._schedule_replenish = MagicMock()
    decisions: list[str] = []
    manager._record_pool_decision = lambda decision, _key: decisions.append(decision)
    try:
        await manager.get_or_create("dashboard:chat-1")
    finally:
        await manager.close_all()
    assert decisions == ["bypass_kas_jobs"]
    assert claim.await_count == 0


@pytest.mark.asyncio
async def test_a_start_and_a_load_build_their_queue_from_the_value_they_stated(monkeypatch):
    # The setting changed between the request and the queue: the queue still
    # follows the request, so a session KAS runs jobs on keeps a reader for them.
    from test_kas_workflows_off_switch_wire import _frames, _settings

    import kiro_crew.acp.session_handle as sh
    from kiro_crew.acp import runtime_session_create, runtime_session_load
    from kiro_crew.acp import session_handle_agent_turns as turns
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    asked: list[str] = []
    built: list[bool] = []

    for module in (runtime_session_create, runtime_session_load):

        async def _first_on_then_off(runtime, key, agent, _name=module.__name__):
            asked.append(_name)
            return asked.count(_name) == 1

        def _record(per_session_state, kas_jobs=False):
            built.append(kas_jobs)
            return turns.frame_queue_for(per_session_state, kas_jobs)

        monkeypatch.setattr(module, "kas_jobs_on", _first_on_then_off)
        monkeypatch.setattr(module, "frame_queue_for", _record)

    # As test_acp_harness_wire_parity: the fake backend reports no MCP servers.
    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0, raising=False)
    new, load = await _frames(ACP_BACKEND_KAS, monkeypatch)
    assert _settings(new)["universalBackgroundTool"]["enabled"] is True
    assert _settings(load)["universalBackgroundTool"]["enabled"] is True
    assert built == [True, True]
    assert sorted(asked) == sorted([runtime_session_create.__name__, runtime_session_load.__name__])


# ── the backend-neutral record (agent_sdk.background_tasks) ──


def _store() -> bt.BackgroundTaskStore:
    return bt.BackgroundTaskStore()


def test_an_ended_task_does_not_go_back_to_running_on_a_late_frame():
    store = _store()
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    assert store.get("s", "j").status == bt.STATUS_COMPLETED


def test_a_claude_task_resumed_under_a_new_run_goes_back_to_launched():
    store = _store()
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_STOPPED)
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED, resumed=True)
    assert store.get("s", "t").status == bt.STATUS_LAUNCHED


def test_unknown_status_and_kind_are_dropped_and_text_is_one_redacted_line():
    store = _store()
    secret = github_classic()
    task = store.upsert(
        "s",
        bt.BACKEND_KAS,
        "j",
        status="exploded",
        kind="rocket",
        description=bt.one_line(f"line one\nline\u202e two {secret}", bt.DESCRIPTION_MAX),
    )
    assert task is not None
    assert task.status == bt.STATUS_RUNNING and task.kind == bt.KIND_SHELL
    assert "\n" not in task.description and "\u202e" not in task.description
    assert secret not in task.description


def test_wire_shape_says_what_the_backend_can_do():
    store = _store()
    kas = store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    claude = store.upsert("c", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED)
    assert kas is not None and claude is not None
    wire = kas.to_wire("slot-1")
    assert wire["slot"] == "slot-1" and wire["can_cancel"] and wire["can_read_output"]
    assert set(wire) >= {"exit_code", "tool_call_id", "ended_at", "stop_reason", "notice"}
    assert not claude.to_wire("slot-2")["can_cancel"]
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    assert not store.get("s", "j").to_wire("slot-1")["can_cancel"]


def test_crew_stop_reason_survives_kas_naming_the_stop_user():
    store = _store()
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    store.mark_crew_stop("s", "j", bt.STOP_MEMORY_WATCHDOG, "Stopped to free memory.")
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_CANCELLED, stop_reason="user")
    task = store.get("s", "j")
    assert task.status == bt.STATUS_CANCELLED and task.stop_reason == bt.STOP_MEMORY_WATCHDOG
    assert task.notice == "Stopped to free memory."


def test_busy_keys_name_only_bound_sessions_with_a_running_task():
    store = _store()
    store.upsert("a", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    store.upsert("b", bt.BACKEND_KAS, "j2", status=bt.STATUS_COMPLETED)
    store.bind("a", "dashboard:a", None)
    store.bind("b", "dashboard:b", None)
    assert store.busy_session_keys() == frozenset({"dashboard:a"})
    assert store.running_count(bt.BACKEND_KAS) == 1


def test_runtime_exit_ends_that_engines_jobs_as_outcome_unknown():
    store = _store()
    store.upsert("a", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING, runtime_tag="r1")
    store.upsert("b", bt.BACKEND_KAS, "j2", status=bt.STATUS_RUNNING, runtime_tag="r2")
    ended = store.runtime_exited("r1", "The engine stopped.")
    assert list(ended) == ["a"]
    assert store.get("a", "j1").status == bt.STATUS_OUTCOME_UNKNOWN
    assert store.get("a", "j1").notice == "The engine stopped."
    assert store.get("b", "j2").status == bt.STATUS_RUNNING


def test_listeners_hear_each_change_and_one_that_raises_costs_nothing():
    store = _store()
    heard: list[str] = []

    def boom(_sid: str, _task: bt.BackgroundTask) -> None:
        raise RuntimeError("listener bug")

    store.bind("s", "dashboard:s", lambda sid, task: heard.append(task.status))
    store.add_global_listener(boom)
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)  # no change, no call
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    assert heard == [bt.STATUS_RUNNING, bt.STATUS_COMPLETED]


def test_the_record_is_bounded_and_drops_ended_tasks_first():
    store = _store()
    store.upsert("s", bt.BACKEND_KAS, "live", status=bt.STATUS_RUNNING)
    for n in range(bt.MAX_TASKS_PER_SESSION + 5):
        store.upsert("s", bt.BACKEND_KAS, f"done-{n}", status=bt.STATUS_COMPLETED)
    ids = {t.id for t in store.tasks("s")}
    assert len(ids) == bt.MAX_TASKS_PER_SESSION and "live" in ids


def test_live_tasks_stay_visible_past_the_history_bound():
    store = _store()
    live_ids = {f"live-{n}" for n in range(bt.MAX_TASKS_PER_SESSION + 1)}
    for task_id in live_ids:
        store.upsert("s", bt.BACKEND_KAS, task_id, status=bt.STATUS_RUNNING)

    assert {task.id for task in store.tasks("s")} == live_ids
    store.upsert("s", bt.BACKEND_KAS, "done", status=bt.STATUS_COMPLETED)
    assert {task.id for task in store.tasks("s")} == live_ids


def test_upsert_trims_history_when_overflowing_live_tasks_end():
    store = _store()
    task_ids = [f"job-{n}" for n in range(bt.MAX_TASKS_PER_SESSION + 1)]
    for task_id in task_ids:
        store.upsert("s", bt.BACKEND_KAS, task_id, status=bt.STATUS_RUNNING)

    for task_id in task_ids:
        store.upsert("s", bt.BACKEND_KAS, task_id, status=bt.STATUS_COMPLETED)

    tasks = store.tasks("s")
    assert len(tasks) == bt.MAX_TASKS_PER_SESSION
    assert all(not task.live for task in tasks)


def test_end_running_trims_history_after_ending_an_overflowing_batch():
    store = _store()
    for n in range(bt.MAX_TASKS_PER_SESSION + 1):
        store.upsert("s", bt.BACKEND_KAS, f"job-{n}", status=bt.STATUS_RUNNING)

    ended = store.end_running("s", bt.STATUS_COMPLETED)

    assert len(ended) == bt.MAX_TASKS_PER_SESSION + 1
    tasks = store.tasks("s")
    assert len(tasks) == bt.MAX_TASKS_PER_SESSION
    assert all(not task.live for task in tasks)


def test_live_sessions_stay_visible_past_the_session_history_bound():
    store = _store()
    store.upsert("s-0", bt.BACKEND_CLAUDE, "job", status=bt.STATUS_LAUNCHED)
    for n in range(1, bt.MAX_SESSIONS + 1):
        store.upsert(f"s-{n}", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)

    expected = {f"s-{n}" for n in range(bt.MAX_SESSIONS + 1)}
    assert store.live_session_ids() == expected
    store.upsert("s-0", bt.BACKEND_CLAUDE, "job", status=bt.STATUS_COMPLETED)
    store.upsert("new", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
    assert store.live_session_ids() == expected - {"s-0"} | {"new"}
    assert len(store._records) == bt.MAX_SESSIONS + 1


def test_session_trim_keeps_a_running_wake_when_every_other_session_is_live(monkeypatch):
    monkeypatch.setattr(bt, "MAX_SESSIONS", 3)
    store = _store()
    for session_id in ("live-a", "live-b"):
        store.upsert(session_id, bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
    store.upsert("waking", bt.BACKEND_KAS, "done", status=bt.STATUS_COMPLETED)
    store.bind("waking", "slack:1.5", None)
    store.note_wake_running("waking", True)

    store.upsert("new", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)

    assert len(store._records) == bt.MAX_SESSIONS + 1
    assert store.session_key_of("waking") == "slack:1.5"
    assert "slack:1.5" in store.unattended_wake_keys()


def test_wake_origin_names_the_job_whose_notification_came_before_the_wake():
    store = _store()
    store.note_wake_notification("s", "j")
    store.note_wake_start("s")
    store.take_wake("s")
    assert store.wake_origin("s") is None  # no reason until the first chunk
    store.note_wake_reason("s", "job_end")
    assert store.wake_origin("s") == {"reason": "job_end", "task_id": "j"}
    store.note_wake_notification("s", "still")  # a check-in KAS notified first
    store.note_wake_start("s")
    store.note_wake_reason("s", "check_in")
    store.take_wake("s")
    assert store.wake_origin("s") == {"reason": "check_in", "task_id": None}


def test_an_engine_turn_with_no_job_notification_right_before_it_is_no_wake():
    store = _store()
    store.upsert("s", bt.BACKEND_KAS, "done", status=bt.STATUS_COMPLETED)
    store.upsert("s", bt.BACKEND_KAS, "live", status=bt.STATUS_RUNNING)
    frame = object()
    # A running job alone is no reason: a workflow step's turn would pass.
    assert store.note_wake_start("s", frame) is False
    assert store.is_job_wake("s", frame) is False
    # A notification with another frame after it is no reason either.
    store.note_wake_notification("s", "done")
    store.disarm_wake("s")
    assert store.note_wake_start("s", frame) is False
    store.note_wake_notification("s", "done")
    assert store.note_wake_start("s", frame) is True
    assert store.is_job_wake("s", frame) is True
    assert store.is_job_wake("s", frame) is False  # read once


def test_a_job_the_model_stopped_arms_no_wake():
    store = _store()
    store.upsert("s", bt.BACKEND_KAS, "j", status=bt.STATUS_CANCELLED, stop_reason="model")
    store.note_wake_notification("s", "j")
    assert store.note_wake_start("s", object()) is False


def test_queued_wake_frames_past_the_origin_bound_still_open():
    store = _store()
    frames = [object() for _ in range(bt._WAKES_MAX + 2)]
    for frame in frames:
        store.note_wake_notification("s", "j")
        assert store.note_wake_start("s", frame) is True
    assert all(store.is_job_wake("s", frame) for frame in frames)


def test_two_wakes_queued_together_each_keep_their_own_origin():
    store = _store()
    for job in ("job-a", "job-b"):
        store.note_wake_notification("s", job)
        store.note_wake_start("s")
        store.note_wake_reason("s", "job_end")
    store.take_wake("s")
    assert store.wake_origin("s") == {"reason": "job_end", "task_id": "job-a"}
    store.take_wake("s")
    assert store.wake_origin("s") == {"reason": "job_end", "task_id": "job-b"}


def test_a_prompts_turn_takes_the_queued_wakes_with_it():
    store = _store()
    store.note_wake_notification("s", "job-a")
    store.note_wake_start("s")
    store.note_wake_reason("s", "job_end")
    store.note_prompt_start("s")  # the prompt reads job-a's wake as its own
    store.note_wake_notification("s", "job-b")
    store.note_wake_start("s")  # job-b's check-in
    store.note_wake_reason("s", "check_in")
    store.take_wake("s")
    assert store.wake_origin("s") == {"reason": "check_in", "task_id": None}


def test_a_timeout_the_provider_re_raised_is_still_a_timeout():
    import asyncio

    from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout
    from kiro_crew.acp.transport_errors import AcpError

    class _Provider:
        async def kas_job_call(self, *_a):
            try:
                raise AcpRequestTimeout("Request _kiro/job/cancel timed out after 60s")
            except AcpRequestTimeout as exc:
                raise AcpError(str(exc)) from exc

    try:
        asyncio.run(bt.provider_job_call(_Provider(), bt.METHOD_JOB_CANCEL, {}, 60))
    except bt.JobCallError as exc:
        assert exc.timed_out is True
    else:
        raise AssertionError("no JobCallError")


def test_jobs_on_is_read_from_the_sessions_own_queue():
    from types import SimpleNamespace

    from kiro_crew.acp.session_frame_queue import SessionFrameQueue
    from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue

    def provider(queue):
        return SimpleNamespace(_client=SimpleNamespace(_handle=SimpleNamespace(_queue=queue)))

    assert bt.provider_jobs_on(provider(KasJobsFrameQueue())) is True
    assert bt.provider_jobs_on(provider(SessionFrameQueue())) is False
    assert bt.provider_jobs_on(object()) is False


def test_wakes_past_the_bound_keep_the_later_origins_aligned():
    store = _store()
    count = bt._WAKES_MAX + 1
    for n in range(count):
        store.note_wake_notification("s", f"job-{n}")
        store.note_wake_start("s")
        store.note_wake_reason("s", "job_end")
    assert store.take_wake("s") is True  # the dropped oldest: its chat is told
    assert store.wake_origin("s") is None
    for n in range(1, count):
        assert store.take_wake("s") is False
        assert store.wake_origin("s") == {"reason": "job_end", "task_id": f"job-{n}"}


# ── a job's frames and the turn KAS starts when it ends ──
# Driven through the REAL reader loop on a fake stdout (the pattern of
# ``test_acp_observe_turn.py``); no process is launched. The frame shapes are the ones
# KAS 0.66.168 sent in a live run (a job started by a tool call, its end, KAS's
# notification row, then KAS's own ``turn_start`` .. ``turn_end``), with ids shortened.


SID = "sess-job"
JOB = "toolu_job_1"
CALL = "run_command_toolu_job_1"


@pytest.fixture
def _fresh_store():
    """The store this test starts with: the suite-wide reset gave every test a cold one."""
    return bt.STORE


def _kas_runtime() -> tuple[AcpRuntime, asyncio.StreamReader, MagicMock]:
    rt = AcpRuntime(work_dir="/tmp")
    rt._acp_backend = ACP_BACKEND_KAS
    reader = asyncio.StreamReader()
    reader._loop = asyncio.get_running_loop()
    proc = MagicMock()
    proc.stdout = reader
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    return rt, reader, proc


def _feed(reader: asyncio.StreamReader, obj: dict) -> None:
    reader.feed_data((json.dumps(obj) + "\n").encode())


def _update(update: dict) -> dict:
    return {"method": METHOD_SESSION_UPDATE, "params": {"sessionId": SID, "update": update}}


def _info(kind: str, **fields: Any) -> dict:
    return _update(
        {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **fields}}}
    )


def _card(end: dict | None = None) -> dict:
    job: dict[str, Any] = {"id": JOB, "kind": "shell", "outputFile": "/x/tool-outputs/job.log"}
    if end is not None:
        job["end"] = end
    return _update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": CALL,
            "status": "completed" if end else "in_progress",
            # The model-facing text: never parsed (JOBS.md).
            "rawOutput": "Output:\nBG_DONE\n\nExit Code: 0",
            "_meta": {"kiro": {"toolOrigin": "default", "job": job}},
        }
    )


def _job_update(status: str, **extra: Any) -> dict:
    return {
        "method": "_kiro/job/update",
        "params": {
            "sessionId": SID,
            "id": JOB,
            "kind": "shell",
            "description": "Run a 40-second background script",
            "status": status,
            "startedAt": "2026-12-16T08:32:44.674Z",
            **extra,
        },
    }


_END = {
    "status": "completed",
    "startedAt": "2026-12-16T08:32:44.674Z",
    "endedAt": "2026-12-16T08:33:24.697Z",
    "durationMs": 40024,
}


def _notification() -> dict:
    return _update(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ..."},
            "_meta": {
                "kiro": {
                    "notification": {"kind": "system-notification", "jobId": JOB, "jobEnd": _END},
                    "source": "steer",
                }
            },
        }
    )


def _wake_chunk(text: str, reason: str = "job-end-wake") -> dict:
    return _update(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
            "_meta": {"kiro": {"agentInitiated": True, "agentInitiatedReason": reason}},
        }
    )


async def _session(queue: asyncio.Queue) -> tuple[AcpRuntime, Any, MagicMock, Any, asyncio.Task]:
    rt, reader, proc = _kas_runtime()
    rt._session_queues[SID] = queue
    handle = AcpSessionHandle(SID, queue, rt)
    task = asyncio.ensure_future(rt._reader_loop())
    await asyncio.sleep(0)
    return rt, reader, proc, handle, task


async def _stop(task: asyncio.Task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _collect(stream: Any) -> list[Any]:
    return [event async for event in stream]


def test_the_queue_is_watched_only_for_a_kas_chat_with_jobs_on():
    assert type(frame_queue_for(False, False)) is SessionFrameQueue
    assert isinstance(frame_queue_for(False, True), KasJobsFrameQueue)
    # Still a KAS session queue: parked between turns, its re-sent state folded.
    assert isinstance(frame_queue_for(False, True), SessionFrameQueue)


@pytest.mark.asyncio
async def test_a_job_end_wake_is_read_as_the_chats_own_turn_and_recorded(_fresh_store):
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        assert handle.watch_agent_turns(lambda: calls.append("turn")) is True
        # The job starts in the person's turn: its card moves to the job.
        _feed(reader, _job_update("running"))
        _feed(reader, _card())
        # Between turns: the end, KAS's notification row, then KAS's own turn.
        _feed(reader, _card(_END))
        _feed(reader, _job_update("completed", endedAt="2026-12-16T08:33:24.697Z"))
        _feed(reader, _notification())
        # All five frames reached the queue (the reader ran the wake hook on each).
        await async_wait_until(lambda: handle._queue.qsize() >= 5, describe=lambda: "5 queued")
        # None of those opens a turn: only KAS's own turn_start does.
        assert calls == [] and not handle.agent_turn_pending()
        _feed(reader, _info("turn_start", turnStart=True))
        _feed(reader, _wake_chunk("finished: BG_DONE"))
        _feed(reader, _info("turn_end", stopReason="end_turn"))
        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "wake callback")
        events = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the wake turn"
        )
    finally:
        await _stop(task)
    assert [e.text for e in events if e.kind == EVENT_TEXT_CHUNK] == ["finished: BG_DONE"]
    assert events[-1].kind == EVENT_COMPLETE and events[-1].stop_reason == "end_turn"
    # Nothing was written to the engine for this turn.
    assert proc.stdin.write.call_count == 0
    [record] = _fresh_store.tasks(SID)
    assert record.status == bt.STATUS_COMPLETED
    assert record.tool_call_id == CALL and record.duration_ms == 40024
    assert record.exit_code is None  # never parsed from the card's text
    _fresh_store.take_wake(SID)  # the chat turn takes it (``chat_runner._note_kas_wake``)
    assert _fresh_store.wake_origin(SID) == {"reason": "job_end", "task_id": JOB}


@pytest.mark.asyncio
async def test_a_job_the_model_stopped_opens_no_turn(_fresh_store):
    """``job_cancel``: the card closes and the job ends with no wake behind them."""
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        _feed(reader, _job_update("running"))
        _feed(reader, _card({**_END, "status": "cancelled", "stopReason": "model"}))
        _feed(reader, _job_update("cancelled"))
        await async_wait_until(lambda: handle._queue.qsize() >= 3, describe=lambda: "3 queued")
    finally:
        await _stop(task)
    assert calls == [] and not handle.agent_turn_pending()
    assert _fresh_store.tasks(SID)[0].stop_reason == "model"


@pytest.mark.asyncio
async def test_a_permission_request_in_the_wake_turn_reaches_its_reader():
    """It waits for the person's answer instead of being answered by the next drain."""
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    try:
        handle.watch_agent_turns(lambda: None)
        _feed(reader, _notification())  # a job ended: the turn after it is its wake
        _feed(reader, _info("turn_start", turnStart=True))
        _feed(
            reader,
            {
                "id": 9,
                "method": METHOD_REQUEST_PERMISSION,
                "params": {
                    "sessionId": SID,
                    "toolCall": {"toolCallId": "tc-perm", "title": "echo PERM_STEP"},
                    "options": [
                        {"optionId": "accept", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "reject", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            },
        )
        await async_wait_until(handle.agent_turn_pending, describe=lambda: "the wake turn")
        stream = handle.stream_unsolicited()
        seen: list[Any] = []
        async for event in stream:
            seen.append(event)
            if event.kind == EVENT_PERMISSION_REQUEST:
                break
        await stream.aclose()
    finally:
        await _stop(task)
    assert seen[-1].kind == EVENT_PERMISSION_REQUEST
    # Nothing answered it: no reject was written while the card waits.
    assert proc.stdin.write.call_count == 0


@pytest.mark.asyncio
async def test_with_jobs_off_nothing_is_recorded_and_no_turn_is_watched(_fresh_store):
    rt, reader, proc, handle, task = await _session(SessionFrameQueue())
    try:
        assert handle.watch_agent_turns(lambda: None) is False
        _feed(reader, _job_update("running"))
        _feed(reader, _info("turn_start", turnStart=True))
        await async_wait_until(lambda: handle._queue.qsize() >= 2, describe=lambda: "queued")
    finally:
        await _stop(task)
    assert _fresh_store.tasks(SID) == []
    assert not handle.agent_turn_pending()


@pytest.mark.asyncio
async def test_a_kas_queue_opens_no_turn_for_a_childs_request_with_no_wake_pending():
    """Between turns, a child's request is answered fail-closed unless a wake will read it."""
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    try:
        handle.watch_agent_turns(lambda: None)
        queue = handle._queue
        assert queue.opens_turn() is False
        _feed(reader, _notification())
        _feed(reader, _info("turn_start", turnStart=True))
        await async_wait_until(handle.agent_turn_pending, describe=lambda: "the wake turn")
        assert queue.opens_turn() is True
    finally:
        await _stop(task)


@pytest.mark.asyncio
async def test_a_second_wake_queued_behind_the_first_is_read_after_it(_fresh_store):
    # Two jobs end close together: the second wake's turn_start is queued while the
    # first wake is still pending, so only the look again after the first turn ends
    # can mark it.
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        assert handle.watch_agent_turns(lambda: calls.append("turn")) is True
        for text in ("first: BG_DONE", "second: BG_DONE"):
            _feed(reader, _notification())
            _feed(reader, _info("turn_start", turnStart=True))
            _feed(reader, _wake_chunk(text))
            _feed(reader, _info("turn_end", stopReason="end_turn"))
        await async_wait_until(lambda: handle._queue.qsize() >= 8, describe=lambda: "8 queued")
        assert calls == ["turn"]
        first = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the wake turn"
        )
        await async_wait_until(lambda: calls == ["turn", "turn"], describe=lambda: "2nd wake")
        second = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the wake turn"
        )
    finally:
        await _stop(task)
    assert [e.text for e in first if e.kind == EVENT_TEXT_CHUNK] == ["first: BG_DONE"]
    assert [e.text for e in second if e.kind == EVENT_TEXT_CHUNK] == ["second: BG_DONE"]
    assert second[-1].kind == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_a_turn_the_engine_starts_with_no_job_behind_it_stays_unread(_fresh_store):
    # A Kiro Workflows step's turn on the chat's session: no job ended and none runs,
    # so it is no job wake and nothing reads it, as on main.
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        _feed(reader, _info("turn_start", turnStart=True))
        _feed(reader, _wake_chunk("a workflow step"))
        await async_wait_until(lambda: handle._queue.qsize() >= 2, describe=lambda: "2 queued")
    finally:
        await _stop(task)
    assert calls == [] and not handle.agent_turn_pending()
    assert handle._queue.opens_turn() is False


@pytest.mark.asyncio
async def test_a_turn_started_while_a_job_runs_with_no_notification_stays_unread(_fresh_store):
    # Only the frame right after a job's notification opens a wake: a running job
    # alone does not, or a workflow step's turn would take the chat's Trust.
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        _feed(reader, _job_update("running"))
        _feed(reader, _notification())
        _feed(reader, _card())  # another frame between the notification and the turn
        _feed(reader, _info("turn_start", turnStart=True))
        await async_wait_until(lambda: handle._queue.qsize() >= 4, describe=lambda: "4 queued")
    finally:
        await _stop(task)
    assert calls == [] and not handle.agent_turn_pending()


# ── the dashboard side: wake cap, holds, Crew's own stops (dashboard.background_tasks) ──


class _State:
    def __init__(self, slot: Any) -> None:
        self._slots = {slot.key: slot}
        self.frames: list[tuple[str, dict]] = []
        self.sessions = SimpleNamespace(get_provider=lambda _key: self.provider)
        self.provider: Any = None
        self._background_tasks: set = set()

    def broadcast_ws(self, kind: str, payload: dict) -> None:
        self.frames.append((kind, payload))


def _slot(key: str = "chat-1") -> Any:
    return SimpleNamespace(key=key, agent="kirocrew", linked_session_key="")


def test_the_live_events_are_slot_scoped():
    assert {
        dash_bt.WS_TASK_UPDATE,
        dash_bt.WS_TASKS_RESET,
        dash_bt.WS_WAKE_STATE,
        dash_bt.WS_WAKE_TURN,
        dash_bt.WS_WAKE_TURN_END,
    } <= _SLOT_SCOPED_EVENTS


def test_a_wake_turn_says_so_before_its_first_row(monkeypatch, _fresh_store):
    from kiro_crew.dashboard import chat_runner

    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _s, _k: True)
    _fresh_store.note_wake_notification("sid-1", "job-a")
    _fresh_store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    assert _fresh_store.note_wake_start("sid-1", object()) is True
    turn = SimpleNamespace(_kas_wake=False, _agent_cancel_owed=False)
    chat_runner._note_kas_wake(state, slot, turn, object())
    assert turn._kas_wake is True
    assert state.frames == [(dash_bt.WS_WAKE_TURN, {"slot": "chat-1", "task_id": "job-a"})]
    # Past the wake cap the turn is stopped at once, and no frame says it runs.
    state.frames.clear()
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _s, _k: False)
    turn = SimpleNamespace(_kas_wake=False, _agent_cancel_owed=False)
    chat_runner._note_kas_wake(state, slot, turn, object())
    assert turn._agent_cancel_owed is True and state.frames == []


@pytest.mark.asyncio
async def test_a_wake_turn_a_queued_send_takes_over_from_says_it_ended(
    tmp_path, monkeypatch, _fresh_store
):
    """A wake turn with no reply hands its chat to a parked send, which skips
    ``chat_done``: ``background_wake_turn_end`` still goes out, once, before the send
    runs, so the dashboard never takes the person's turn for the wake."""
    from dashboard_approval_helpers import _async_iter, _complete_event, _patch_stats
    from test_dashboard_agent_started_turn import (
        _agent_turn_client,
        _make_slot,
        _make_state,
        _run_agent_turn,
    )

    state, client = _make_state(tmp_path)
    slot = _make_slot()
    _agent_turn_client(state, client, [_complete_event()])
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(dash_bt, "_broadcast", lambda _s, kind, data: sent.append((kind, data)))
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _s, _k: True)
    # The fake state's session store reads as mirrored; the send is the person's own.
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.newly_held_constraints", lambda *_a, **_k: ()
    )

    def _next_turn(*_a: Any, **_k: Any) -> Any:
        sent.append(("the parked send", {}))
        return _async_iter([_complete_event()])

    client.stream = MagicMock(side_effect=_next_turn)
    client.stream_command = client.stream
    slot.queue_append("and the next question", directive_user_origin=True)
    # A reader holds the queue, as the dashboard does; with none a turn's end empties it.
    with _patch_stats(), slot.pending_consumer():
        await _run_agent_turn(state, slot)
    # Once, and before the parked send's turn runs. A chat's first session also asks
    # the dashboard to read its list again (``watch``); that frame is not this test's.
    sent = [s for s in sent if s[0] != dash_bt.WS_TASKS_RESET]
    assert [kind for kind, _d in sent] == [
        dash_bt.WS_WAKE_TURN,
        dash_bt.WS_WAKE_TURN_END,
        "the parked send",
    ]
    assert sent[1][1] == {"slot": slot.key}


def test_a_wake_whose_origin_was_dropped_says_so_in_its_chat(monkeypatch, _fresh_store):
    from kiro_crew.dashboard import chat_runner

    slot = _slot()
    state = _State(slot)
    notices: list[str] = []
    monkeypatch.setattr(dash_bt, "_notice", lambda _s, _k, text, _meta=None: notices.append(text))
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _s, _k: True)
    _fresh_store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    for n in range(bt._WAKES_MAX + 1):
        _fresh_store.note_wake_notification("sid-1", f"job-{n}")
        _fresh_store.note_wake_start("sid-1")
    for _ in range(2):
        chat_runner._note_kas_wake(state, slot, SimpleNamespace(), object())
    assert len(notices) == 1 and str(bt._WAKES_MAX) in notices[0]
    assert state.frames[-1] == (dash_bt.WS_WAKE_TURN, {"slot": "chat-1", "task_id": "job-1"})


def test_wake_cap_pauses_waking_and_says_so_once(monkeypatch):
    slot = _slot()
    state = _State(slot)
    notices: list[str] = []
    monkeypatch.setattr(dash_bt, "_notice", lambda _s, _k, text, _meta=None: notices.append(text))
    allowed = [dash_bt.wake_allowed(state, slot.key) for _ in range(dash_bt.WAKE_CAP + 2)]
    assert allowed == [True] * dash_bt.WAKE_CAP + [False, False]
    assert len(notices) == 1
    assert dash_bt.wake_paused_until(state, slot.key) is not None
    assert [k for k, _p in state.frames] == [dash_bt.WS_WAKE_STATE]


def test_a_wake_follows_the_chats_mode_for_a_deny_rule_unless_a_teammate_may_exist(monkeypatch):
    import kiro_crew.shared_crew.preview as shared
    from kiro_crew.dashboard import deny_override

    def chat(others_wrote: bool, foreign: bool) -> SimpleNamespace:
        return SimpleNamespace(
            key="chat-1",
            linked_session_key="",
            _others_wrote=others_wrote,
            _wake_foreign_wrote=foreign,
        )

    def opens(slot: SimpleNamespace) -> tuple[bool, bool]:
        """Whether a wake here follows the chat's mode, and whether it takes no grant."""
        deny_override.note_turn_opener(slot, "agent", False, background=True)
        return slot._turn_mode_opener, dash_bt.wake_withholds_grants(slot)

    # No teammate exists: the wake follows whoever wrote here, a third chat, a cron or
    # the chat's own creator, since all of them are the owner's crew at work.
    monkeypatch.setattr(shared, "preview_enabled", lambda: False)
    for others_wrote, foreign in ((False, False), (True, True), (True, False)):
        assert opens(chat(others_wrote, foreign)) == (True, False)
    # Under the Shared Crew preview a teammate can reach the chat: a deny rule on the wake
    # asks. The chat's plain grants go too once someone but its creator wrote here.
    monkeypatch.setattr(shared, "preview_enabled", lambda: True)
    assert opens(chat(False, False)) == (False, False)
    assert opens(chat(True, False)) == (False, False)
    assert opens(chat(True, True)) == (False, True)

    def unreadable() -> bool:
        raise OSError("no switch")

    # A switch that cannot be read reads as on.
    monkeypatch.setattr(shared, "preview_enabled", unreadable)
    assert opens(chat(True, True)) == (False, True)


def test_rss_relief_stops_the_oldest_job_when_no_job_could_be_measured(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, sid, task, reason, _n: stopped.append((task.id, reason)) or True,
    )
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "old", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "new", status=bt.STATUS_RUNNING)
    _fresh_store.bind("sid-1", "dashboard:chat-1", None)
    relief = dash_bt._rss_relief(state)
    assert relief("dashboard:chat-1", 6000, 4000) is True
    assert stopped == [("old", bt.STOP_MEMORY_WATCHDOG)]
    assert relief("dashboard:other", 6000, 4000) is False


def test_the_number_of_running_jobs_is_not_limited(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, reason, _n: stopped.append(reason) or True
    )
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    for n in range(60):
        _fresh_store.upsert(f"s{n}", bt.BACKEND_KAS, f"j{n}", status=bt.STATUS_RUNNING)
    assert stopped == []
    assert _fresh_store.running_count(bt.BACKEND_KAS) == 60


def test_a_job_under_a_timed_grant_stops_when_the_grant_ends(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, reason, _n: stopped.append(task.id) or True
    )
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_timed_grant_call(
        SimpleNamespace(tool_call_id="call-under"), True
    )  # YOLO alone approved this call
    # KAS's order: the job's first update, then the card that names the call.
    _fresh_store.upsert("s", bt.BACKEND_KAS, "under", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "under", tool_call_id="call-under")
    # A call a person approved while the grant was on keeps running when it ends.
    _fresh_store.upsert(
        "s", bt.BACKEND_KAS, "approved", status=bt.STATUS_RUNNING, tool_call_id="call-card"
    )
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "after", status=bt.STATUS_RUNNING)
    assert dash_bt.on_timed_grant_expired(state) == 1
    assert stopped == ["under"]


def test_a_timed_grant_is_an_override_that_is_on_and_not_permanent(monkeypatch):
    import kiro_crew.safety_override as grant_mod

    class _Grant:
        def __init__(self, active: bool, permanent: bool) -> None:
            self._active, self.is_permanent = active, permanent

        def is_active(self) -> bool:
            return self._active

    for active, permanent, timed in (
        (True, False, True),
        (True, True, False),
        (False, False, False),
    ):
        monkeypatch.setattr(
            grant_mod, "safety_override", lambda a=active, p=permanent: _Grant(a, p)
        )
        assert dash_bt._timed_grant_active() is timed


def test_idle_holds_are_a_union_of_named_sources():
    from kiro_crew.session_parts import sweeps

    manager = SimpleNamespace(_fold_key=lambda key: key)
    sweeps.set_idle_hold(manager, lambda: {"dashboard:wf"})  # the workflow hold's default name
    sweeps.set_idle_hold(manager, lambda: {"dashboard:job"}, name=dash_bt.HOLD_NAME)
    assert sweeps._idle_held_keys(manager) == frozenset({"dashboard:wf", "dashboard:job"})
    sweeps.set_idle_hold(manager, None)
    assert sweeps._idle_held_keys(manager) == frozenset({"dashboard:job"})
    sweeps.set_idle_hold(manager, None, name=dash_bt.HOLD_NAME)
    assert sweeps._idle_held_keys(manager) == frozenset()


def test_a_kas_wake_opens_as_a_background_turn_and_marks_no_foreign_input(monkeypatch):
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    slot = SimpleNamespace(_others_wrote=False, _wake_foreign_wrote=False)
    deny_override.note_turn_opener(slot, "agent", False, background=True)
    assert slot._turn_mode_opener is True
    assert slot._others_wrote is False and slot._wake_foreign_wrote is False
    # A plain agent-started turn (not a job's wake) follows the chat's mode too; it marks
    # the chat for the wakes a teammate may later stand behind.
    deny_override.note_turn_opener(slot, "agent", False)
    assert slot._turn_mode_opener is True
    assert slot._others_wrote is False and slot._wake_foreign_wrote is True
    # Where a teammate may exist it follows none and marks the chat.
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: False)
    deny_override.note_turn_opener(slot, "agent", False)
    assert slot._turn_mode_opener is False and slot._others_wrote is True
    deny_override.note_turn_opener(slot, "agent", False, background=True)
    assert slot._turn_mode_opener is False


def test_a_stop_that_fails_puts_the_job_back_in_every_limit(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    notices: list[str] = []
    monkeypatch.setattr(dash_bt, "_notice", lambda _s, _k, text, _meta=None: notices.append(text))
    monkeypatch.setattr(dash_bt, "_provider_for", lambda _s, _sid: object())

    async def refused(_provider: Any, _task_id: str) -> Any:
        raise bt.JobCallError("The engine refused it.")

    monkeypatch.setattr(dash_bt, "cancel_job", refused)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    task = _fresh_store.get("sid-1", "j")

    async def scenario() -> None:
        assert dash_bt.crew_stop(state, "sid-1", task, bt.STOP_TIME_LIMIT, "stopping it") is True
        assert _fresh_store.running_count(bt.BACKEND_KAS) == 0
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(scenario())
    assert _fresh_store.get("sid-1", "j").stop_reason is None
    assert _fresh_store.running_count(bt.BACKEND_KAS) == 1
    assert len(notices) == 2 and "could not stop" in notices[1]


def test_a_failed_time_limit_stop_is_not_retried_by_its_own_rollback(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    calls: list[str] = []
    monkeypatch.setattr(dash_bt, "_notice", lambda *_a: None)
    monkeypatch.setattr(dash_bt, "_provider_for", lambda _s, _sid: object())

    async def refused(_provider: Any, task_id: str) -> Any:
        calls.append(task_id)
        raise bt.JobCallError("The engine refused it.")

    monkeypatch.setattr(dash_bt, "cancel_job", refused)

    async def scenario() -> None:
        _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
        late = _fresh_store.get("s0", "j0").started_awake + bt.MAX_JOB_RUN_SECS
        assert dash_bt._time_limit_stop(state, late) == 1
        for _ in range(20):
            await asyncio.sleep(0)
            pending = [t for t in state._background_tasks if not t.done()]
            if pending:
                await asyncio.gather(*pending)
        # The refused stop rolled back; no look asks for it again.
        assert dash_bt._time_limit_stop(state, late + 3600) == 0

    asyncio.run(scenario())
    assert calls == ["j0"]


def test_rss_relief_gives_way_to_the_recycle_after_a_failed_stop_or_past_the_hard_bound(
    monkeypatch, _fresh_store
):
    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(dash_bt, "crew_stop", lambda *_a: True)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    _fresh_store.bind("sid-1", "dashboard:chat-1", None)
    relief = dash_bt._rss_relief(state)
    # Past twice the limit, the session is recycled as the Claude hold allows.
    assert relief("dashboard:chat-1", 9000, 4000) is False
    assert relief("dashboard:chat-1", 6000, 4000) is True
    _fresh_store.mark_crew_stop("sid-1", "j", bt.STOP_MEMORY_WATCHDOG, "stopping")
    _fresh_store.clear_crew_stop("sid-1", "j")
    # A stop the engine refused is not asked again: the recycle runs instead.
    assert relief("dashboard:chat-1", 6000, 4000) is False


def _limit_state(monkeypatch):
    state = _State(_slot())
    stopped: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, sid, task, reason, notice: stopped.append((sid, task.id, reason)) or True,
    )
    return state, stopped


def test_a_job_is_stopped_at_two_hours_and_not_before(monkeypatch, _fresh_store):
    state, stopped = _limit_state(monkeypatch)
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
    start = _fresh_store.get("s0", "j0").started_awake
    assert bt.MAX_JOB_RUN_SECS == 7200
    assert dash_bt._time_limit_stop(state, start + bt.MAX_JOB_RUN_SECS - 1) == 0
    assert stopped == []
    assert dash_bt._time_limit_stop(state, start + bt.MAX_JOB_RUN_SECS) == 1
    assert stopped == [("s0", "j0", bt.STOP_TIME_LIMIT)]


def test_the_time_limit_leaves_a_job_already_stopped_or_not_kas(monkeypatch, _fresh_store):
    state, stopped = _limit_state(monkeypatch)
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("s1", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("s2", bt.BACKEND_CLAUDE, "j2", status=bt.STATUS_RUNNING)
    _fresh_store.mark_crew_stop("s0", "j0", bt.STOP_MEMORY_WATCHDOG, "stopping")
    _fresh_store.get("s1", "j1").stop_failed = True
    late = _fresh_store.get("s2", "j2").started_awake + bt.MAX_JOB_RUN_SECS * 2
    assert dash_bt._time_limit_stop(state, late) == 0
    assert stopped == []


def test_a_resumed_job_starts_its_time_again(monkeypatch, _fresh_store):
    clock = iter((100.0, 900.0))
    monkeypatch.setattr(bt, "awake_now", lambda: next(clock))
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
    assert _fresh_store.get("s0", "j0").started_awake == 100.0
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_CANCELLED)
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING, resumed=True)
    assert _fresh_store.get("s0", "j0").started_awake == 900.0


def test_a_job_that_hit_the_limit_keeps_its_reason_over_kas_naming_the_user(_fresh_store):
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
    _fresh_store.mark_crew_stop("s0", "j0", bt.STOP_TIME_LIMIT, "Stopped at 2 hours.")
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_CANCELLED, stop_reason="user")
    task = _fresh_store.get("s0", "j0")
    assert task.status == bt.STATUS_CANCELLED and task.stop_reason == bt.STOP_TIME_LIMIT


def test_a_retired_job_cap_record_still_loads(_fresh_store):
    _fresh_store.upsert("s0", bt.BACKEND_KAS, "j0", status=bt.STATUS_RUNNING)
    _fresh_store.mark_crew_stop("s0", "j0", bt.STOP_JOB_CAP, "old")
    assert _fresh_store.get("s0", "j0").stop_reason == "job_cap"
    assert "job_cap" in bt.STOP_REASONS


def test_install_starts_the_time_limit_sweep_and_uninstall_cancels_it(monkeypatch, _fresh_store):
    state = _State(_slot())
    seen: list[Any] = []

    def record_sweep(current_state: Any) -> int:
        seen.append(current_state)
        return 0

    monkeypatch.setattr(dash_bt, "_time_limit_stop", record_sweep)
    monkeypatch.setattr(dash_bt, "_TIME_LIMIT_SWEEP_SECS", DEFAULT_INTERVAL_SECS)

    async def scenario() -> None:
        before = asyncio.all_tasks()
        dash_bt.install(state)
        sweep: asyncio.Task[Any] | None = None
        try:
            created = asyncio.all_tasks() - before
            assert len(created) == 1
            sweep = created.pop()
            await async_wait_until(lambda: seen, describe=lambda: "the sweep did not run")
        finally:
            dash_bt.uninstall()
        assert sweep is not None
        await async_wait_until(sweep.done, describe=lambda: "the sweep did not stop")
        assert sweep.cancelled()

    asyncio.run(scenario())


def test_a_running_job_holds_its_chat(monkeypatch, _fresh_store):
    from kiro_crew.session_parts import sweeps

    manager = SimpleNamespace(_fold_key=lambda key: key)
    state = SimpleNamespace(
        sessions=SimpleNamespace(
            set_idle_hold=lambda fn, name="kas_workflows": sweeps.set_idle_hold(
                manager, fn, name=name
            )
        )
    )
    dash_bt.install(state)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    _fresh_store.bind("sid-1", "dashboard:chat-1", None)
    assert sweeps._idle_held_keys(manager) == frozenset({"dashboard:chat-1"})
    dash_bt.uninstall()


def test_a_closed_chats_bindings_and_wake_counts_are_dropped(monkeypatch, _fresh_store):
    first, second = _slot("chat-1"), _slot("chat-2")
    state = _State(first)
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, first, "sid-1")
    reg = state._background_tasks_registry
    reg["wakes"]["chat-1"] = object()
    # chat-1 closes; the next chat's turn prunes what was kept for it.
    state._slots = {second.key: second}
    dash_bt.watch(state, second, "sid-2")
    assert reg["sid_by_slot"] == {"chat-2": "sid-2"}
    assert reg["slot_by_sid"] == {"sid-2": "chat-2"}
    assert "chat-1" not in reg["wakes"]


def test_an_idle_expiry_keeps_a_chat_with_a_running_job(monkeypatch, _fresh_store):
    from kiro_crew.dashboard import kas_workflow_triggers, slot_retention

    slot = _slot()
    monkeypatch.setattr(kas_workflow_triggers, "idle_held_sessions", lambda _s: frozenset())
    _fresh_store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    assert slot_retention.kas_run_held(SimpleNamespace(), slot) is False
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    assert slot_retention.kas_run_held(SimpleNamespace(), slot) is True


def test_a_grant_that_ends_before_the_card_still_stops_its_job(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, _sid, task, reason, _n: stopped.append((task.id, reason)) or True,
    )
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="call-1"), True)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    assert dash_bt.on_timed_grant_expired(state) == 0  # the card has not named it yet
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", tool_call_id="call-1")
    assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]


def test_a_card_a_timed_yolo_answered_ties_its_job_to_the_grant(monkeypatch, _fresh_store):
    """Turning a timed YOLO on answers a waiting card (``resolved: "yolo"`` on its row):
    that job stops when the grant ends. A card a person answered, or one a YOLO with
    no end answered, ties nothing."""
    import json

    slot = _slot()
    rows = {
        "req-yolo": "yolo",
        "req-person": "approved",
        "req-forever": "yolo",
    }
    slot.messages = [
        {"role": "permission", "cls": json.dumps({"request_id": rid, "resolved": how})}
        for rid, how in rows.items()
    ]
    state = _State(slot)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    for rid in rows:
        dash_bt.note_card_call(SimpleNamespace(tool_call_id="c-" + rid, request_id=rid), slot.key)
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    for rid in ("req-yolo", "req-person"):
        _fresh_store.upsert("s", bt.BACKEND_KAS, rid, status=bt.STATUS_RUNNING)
        _fresh_store.upsert("s", bt.BACKEND_KAS, rid, tool_call_id="c-" + rid)
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: True)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "req-forever", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "req-forever", tool_call_id="c-req-forever")
    assert stopped == []
    assert dash_bt.on_timed_grant_expired(state) == 1
    assert stopped == ["req-yolo"]


def _chat_yolo_left(monkeypatch, left: dict[str, int]) -> None:
    """Chat *key*'s own YOLO has ``left[key]`` seconds (-1: until shutdown); no gateway grant."""
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)


def test_a_card_a_chats_own_yolo_answered_keeps_its_job_running(monkeypatch, _fresh_store):
    """A card the chat's own timed YOLO swept is that grant's, not an ended gateway grant's."""
    slot = _slot()
    slot.messages = [
        {"role": "permission", "cls": json.dumps({"request_id": "req", "resolved": "yolo"})}
    ]
    state = _State(slot)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    _chat_yolo_left(monkeypatch, {"dashboard:chat-1": 120})
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_card_call(SimpleNamespace(tool_call_id="c", request_id="req"), slot.key)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
    _fresh_store.bind("s", "dashboard:chat-1", None)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", tool_call_id="c")
    assert stopped == []
    assert [t.id for _sid, t in _fresh_store.under_timed_grant()] == ["job"]


@pytest.mark.asyncio
async def test_a_job_a_chats_own_yolo_approved_stops_when_that_yolo_ends(monkeypatch, _fresh_store):
    """The call the chat's own YOLO approved ties its job to that grant; its end stops it."""
    from kiro_crew.dashboard import chat_yolo

    state = _State(_slot())
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, _sid, task, reason, _n: stopped.append((task.id, reason)) or True,
    )
    left = {"dashboard:chat-1": 120}
    _chat_yolo_left(monkeypatch, left)
    dash_bt.install(state)
    try:
        _fresh_store.add_global_listener(dash_bt._on_any_change(state))
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c"), True, "dashboard:chat-1")
        _fresh_store.upsert("s", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
        _fresh_store.bind("s", "dashboard:chat-1", None)
        _fresh_store.upsert("s", bt.BACKEND_KAS, "job", tool_call_id="c")
        dash_bt._on_chat_yolo_change(state)  # a change that leaves the grant on stops nothing
        assert stopped == []
        left.clear()
        chat_yolo._notify()
        await async_wait_until(lambda: bool(stopped))
        assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]
    finally:
        dash_bt.uninstall()


def test_a_timed_yolo_replaced_by_one_with_no_end_keeps_its_job(monkeypatch, _fresh_store):
    """A chat's timed YOLO, then the whole gateway's until-shutdown one: YOLO never
    stopped holding the job, so neither the scope move nor a late call id stops it."""
    state = _State(_slot())
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    left = {"dashboard:chat-1": 120}
    _chat_yolo_left(monkeypatch, left)
    _fresh_store.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c"), True, "dashboard:chat-1")
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="late"), True, "dashboard:chat-1")
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
    _fresh_store.bind("s", "dashboard:chat-1", None)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job", tool_call_id="c")
    # Whole gateway, until shutdown: the gateway grant is armed, then the chat's ends.
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: True)
    left.clear()
    dash_bt._on_chat_yolo_change(state)
    # A job whose call id arrives only now, after the replacement.
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job2", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("s", bt.BACKEND_KAS, "job2", tool_call_id="late")
    assert stopped == []
    # With no YOLO left at all, the job the timed grant approved stops.
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    dash_bt._on_chat_yolo_change(state)
    assert stopped == ["job"]


@pytest.mark.asyncio
@pytest.mark.parametrize("deny_keys", [[], ["chmod 777.*"]], ids=["plain", "deny-override"])
async def test_every_card_a_yolo_can_answer_notes_its_call(tmp_path, monkeypatch, deny_keys):
    """A plain approval card and a deny-rule override card both note their call, so
    a timed YOLO switched on while either waits ties the job it starts."""
    from test_grant_answers import (
        _make_helper_slot,
        _make_state,
        _no_pins,
        _run_owner_turn,
        _scripted_gate,
        _set_stream,
        _stream,
    )

    noted: list[tuple[str, str]] = []
    monkeypatch.setattr(dash_bt, "note_card_call", lambda e, key: noted.append((e.request_id, key)))
    _no_pins(monkeypatch)
    state, client = _make_state(tmp_path, context_builder=_scripted_gate(deny_keys))
    state.approval_timeout_for = MagicMock(return_value=0.05)
    slot = _make_helper_slot()
    _set_stream(client, _stream("chmod 777 ./build"))
    await _run_owner_turn(state, slot)
    assert noted == [("req-1", slot.key)]


def test_rss_relief_stops_the_heaviest_job_even_when_it_is_the_newer_one(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    _fresh_store.upsert(
        "sid-1",
        bt.BACKEND_KAS,
        "small",
        status=bt.STATUS_RUNNING,
        started_at="2026-12-16T10:00:00.000Z",
    )
    _fresh_store.upsert(
        "sid-1",
        bt.BACKEND_KAS,
        "heavy",
        status=bt.STATUS_RUNNING,
        started_at="2026-12-16T10:05:00.000Z",
    )
    _fresh_store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    base = relief._epoch("2026-12-16T10:00:00.000Z")
    asked: list[int] = []

    def groups(pid: int) -> list[tuple[float, int]]:
        asked.append(pid)
        # Each job's process group starts just after the job: 10 MiB, then 2059 MiB.
        return [(base + 0.4, 10), (base + 300.3, 2059)]

    monkeypatch.setattr(relief, "job_groups", groups)

    async def scenario() -> None:
        relieve = dash_bt._rss_relief(state)
        assert relieve("dashboard:chat-1", 2100, 2000, 4242) is True
        # A tick while the pick runs off the loop stops nothing more.
        assert relieve("dashboard:chat-1", 2100, 2000, 4242) is True
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(scenario())
    assert asked == [4242] and stopped == ["heavy"]


def test_a_gateway_stop_ends_running_jobs_and_says_so_in_the_chat(monkeypatch, _fresh_store):
    slot = _slot()
    state = _State(slot)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, key, text, _meta=None: notices.append((key, text))
    )
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, slot, "sid-1")
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "done", status=bt.STATUS_COMPLETED)
    # A launched Claude shell in another session ends too, though it holds no idle hold.
    _fresh_store.upsert("sid-2", bt.BACKEND_CLAUDE, "sh", status=bt.STATUS_LAUNCHED)
    assert dash_bt.gateway_stopping(state) == 2
    assert _fresh_store.get("sid-2", "sh").status == bt.STATUS_OUTCOME_UNKNOWN
    job = _fresh_store.get("sid-1", "j")
    assert job is not None and job.status == bt.STATUS_OUTCOME_UNKNOWN and job.notice
    assert _fresh_store.get("sid-1", "done").status == bt.STATUS_COMPLETED
    assert [key for key, _text in notices] == ["chat-1"] and "1 background job" in notices[0][1]


def _bound(monkeypatch: Any, provider: Any = None) -> tuple[Any, Any]:
    """A chat bound to session ``sid-1``, whose live provider is *provider*."""
    slot = _slot()
    state = _State(slot)
    state.provider = provider
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    dash_bt.watch(state, slot, provider)
    return state, slot


def test_a_new_session_resets_the_chats_list_and_closed_chats_are_dropped(
    monkeypatch, _fresh_store
):
    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, slot, "sid-1")
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    assert state.frames[-1][0] == dash_bt.WS_TASK_UPDATE
    reg = dash_bt._registry(state)
    reg["sid_by_slot"]["gone"] = "sid-gone"
    reg["slot_by_sid"]["sid-gone"] = "gone"
    reg["wakes"]["gone"] = None
    dash_bt.watch(state, slot, "sid-2")
    assert (dash_bt.WS_TASKS_RESET, {"slot": slot.key}) in state.frames
    assert _fresh_store.tasks("sid-1") == []
    assert dash_bt.slot_session(state, slot.key) == "sid-2"
    assert "gone" not in reg["sid_by_slot"] and "sid-gone" not in reg["slot_by_sid"]
    assert "gone" not in reg["wakes"]
    dash_bt.watch(state, slot, "")  # no session: nothing changes
    assert dash_bt.slot_session(state, slot.key) == "sid-2"


def test_crew_stop_asks_kas_and_a_failed_stop_puts_the_job_back(monkeypatch, _fresh_store):
    answers: list[Any] = [{"jobs": []}, None]
    asked: list[tuple[str, dict]] = []

    class _Provider:
        async def kas_job_call(self, method: str, params: dict, _t: float) -> Any:
            asked.append((method, params))
            return answers.pop(0)

    state, _slot_ = _bound(monkeypatch, _Provider())
    rows: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.state.append_and_surface",
        lambda _s, _slot, _role, text, *_a, **_k: rows.append(text),
    )
    for job in ("ok", "bad"):
        _fresh_store.upsert("sid-1", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)

    async def scenario() -> None:
        for job in ("ok", "bad"):
            task = _fresh_store.get("sid-1", job)
            assert dash_bt.crew_stop(state, "sid-1", task, bt.STOP_TRUST_EXPIRED, "stop " + job)
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(scenario())
    assert [params["jobId"] for _m, params in asked] == ["ok", "bad"]
    assert _fresh_store.get("sid-1", "ok").stop_reason == bt.STOP_TRUST_EXPIRED
    assert _fresh_store.get("sid-1", "bad").stop_reason is None  # it counts again
    assert rows[:2] == ["stop ok", "stop bad"] and "could not stop" in rows[2]
    state._slots.clear()
    state.provider = None  # neither the closed chat nor its bound session has a provider
    assert dash_bt.crew_stop(state, "sid-1", _fresh_store.get("sid-1", "ok"), "x", "y") is False


def test_a_kas_wake_slot_is_a_kas_session_that_started_with_jobs(monkeypatch):
    slot = _slot()
    state = _State(slot)
    state.provider = object()
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    assert dash_bt.is_kas_wake_slot(state, slot) is True
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: False)
    assert dash_bt.is_kas_wake_slot(state, slot) is False
    state.sessions = None  # unreadable: not a wake
    assert dash_bt.is_kas_wake_slot(state, slot) is False


def test_an_engine_exit_tells_each_chat_that_lost_jobs(monkeypatch, _fresh_store):
    state, slot = _bound(monkeypatch, object())
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt, "_notice", lambda _s, key, text, _meta=None: notices.append((key, text))
    )
    runtime = object()
    _fresh_store.upsert(
        "sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING, runtime_tag=bt.runtime_tag(runtime)
    )
    dash_bt._on_runtime_death(state)(runtime, None)
    assert _fresh_store.get("sid-1", "j").status == bt.STATUS_OUTCOME_UNKNOWN
    assert [key for key, _t in notices] == [slot.key] and "1 background job" in notices[0][1]


def test_install_holds_busy_chats_and_uninstall_lets_go(_fresh_store):
    holds: list[tuple[Any, str]] = []
    reliefs: list[Any] = []
    state = _State(_slot())
    state.sessions = SimpleNamespace(
        set_idle_hold=lambda fn, name: holds.append((fn, name)),
        set_rss_job_relief=reliefs.append,
    )
    dash_bt.install(state)
    assert holds[-1] == (_fresh_store.busy_session_keys, dash_bt.HOLD_NAME)
    assert callable(reliefs[-1])
    dash_bt.uninstall()
    assert holds[-1] == (None, dash_bt.HOLD_NAME) and reliefs[-1] is None
    assert dash_bt._UNINSTALL == []


def test_a_wake_pause_ends_when_its_window_does():
    slot = _slot()
    state = _State(slot)
    dash_bt._registry(state)["paused_until"][slot.key] = (0.0, "2026-01-01T00:00:00Z")
    assert dash_bt.wake_paused_until(state, slot.key) is None
    assert state.frames[-1] == (
        dash_bt.WS_WAKE_STATE,
        {"slot": slot.key, "wake_paused_until": None},
    )


def test_jobs_a_gateway_stop_interrupted_are_listed_again_after_the_restart(
    monkeypatch, tmp_path, _fresh_store
):
    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(dash_bt, "_notice", lambda *_a: None)
    monkeypatch.setattr(dash_bt, "_interrupted_path", lambda: tmp_path / "interrupted.json")
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, slot, "sid-1")
    _fresh_store.upsert(
        "sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING, description="npm test"
    )
    assert dash_bt.gateway_stopping(state) == 1
    dash_bt.save_interrupted()
    # The next gateway: a new, empty record, and a new engine session for the chat.
    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    assert bt.STORE.interrupted("dashboard:chat-1") == []
    assert dash_bt.load_interrupted() == 1
    [row] = bt.STORE.interrupted("dashboard:chat-1")
    assert row.id == "j" and row.status == bt.STATUS_OUTCOME_UNKNOWN
    assert row.description == "npm test" and row.notice
    # A second stop keeps them for the start after that.
    dash_bt.save_interrupted()
    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    assert dash_bt.load_interrupted() == 1
    # A dashboard that read the list before the load ended reads it again.
    other = _slot("chat-2")
    state._slots[other.key] = other
    state.frames.clear()
    dash_bt.interrupted_loaded(state)
    assert state.frames == [(dash_bt.WS_TASKS_RESET, {"slot": slot.key})]


def test_a_chats_first_session_after_a_restart_has_its_list_read_again(monkeypatch, _fresh_store):
    """A list read before the chat had a session offered no action: with only the
    rows a gateway stop left, or with none. The chat's first session must make the
    dashboard read it again, or Move to background never shows."""
    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(bt, "provider_session", lambda p: (p, bt.BACKEND_KAS))
    dash_bt.watch(state, slot, "sid-0")  # a new chat, no interrupted rows
    other = _slot("chat-2")
    state._slots[other.key] = other
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}
    _fresh_store.restore_interrupted({"dashboard:chat-2": [row]})
    dash_bt.watch(state, other, "sid-1")
    dash_bt.watch(state, other, "sid-1")  # the same session again: nothing new
    assert state.frames == [
        (dash_bt.WS_TASKS_RESET, {"slot": slot.key}),
        (dash_bt.WS_TASKS_RESET, {"slot": other.key}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [True, False], ids=["before-the-read", "after-the-read"])
async def test_a_stop_before_the_start_read_the_saved_jobs_keeps_the_file(
    monkeypatch, tmp_path, _fresh_store, pending
):
    """A stop while this start still reads the last stop's file must not erase it
    with a snapshot that holds none of its rows; once read, the stop writes."""
    from unittest.mock import patch

    from test_slack_gateway_more_coverage import _make_orchestrator, _mock_dashboard_state

    path = tmp_path / "state" / "interrupted.json"
    path.parent.mkdir()
    path.write_text('{"dashboard:chat-1": [{"id": "old"}]}', encoding="utf-8")
    monkeypatch.setattr(dash_bt, "_interrupted_path", lambda: path)
    _fresh_store.restore_interrupted(
        {"dashboard:chat-2": [{"id": "new", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}]}
    )
    orch = _make_orchestrator()
    orch.cron_svc = orch.heartbeat_svc = orch.subagent_mgr = orch.sessions = None
    orch._dashboard_runner = None
    ds = _mock_dashboard_state()
    ds._loop_watchdog = ds._loop_heartbeat = None
    ds._interrupted_restore_pending = pending
    orch.dashboard_state = ds
    orch._stop_mcp_broker = AsyncMock()
    with patch("kiro_crew.dashboard.chat.save_all_slots_to_history"):
        await orch._shutdown()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved) == (["dashboard:chat-1"] if pending else ["dashboard:chat-2"])


@pytest.mark.asyncio
@pytest.mark.parametrize("stopping", [False, True], ids=["start", "stop-during-the-read"])
async def test_the_start_marks_the_saved_jobs_unread_until_it_has_read_them(monkeypatch, stopping):
    """The file is read off the loop and the record takes it on the loop, the loop
    being the record's only writer; until then a stop keeps the file."""
    import threading

    from kiro_crew.dashboard import kas_workflow_triggers
    from kiro_crew.dashboard.handlers import kas_workflows
    from kiro_crew.dashboard.server_runtime import workflow_startup
    from kiro_crew.kas_workflows import router

    loop_thread = threading.get_ident()
    state = SimpleNamespace(workflow_startup_stopping=stopping)
    reads: list[bool] = []
    loads: list[tuple[Any, bool]] = []

    def read() -> Any:
        reads.append(state._interrupted_restore_pending)
        return {"dashboard:chat-1": []}

    def load(saved: Any = None) -> int:
        loads.append((saved, threading.get_ident() == loop_thread))
        return 0

    monkeypatch.setattr(dash_bt, "read_interrupted", read)
    monkeypatch.setattr(dash_bt, "load_interrupted", load)
    monkeypatch.setattr(dash_bt, "install", lambda _s: None)
    monkeypatch.setattr(kas_workflows, "observe_turn_starter", lambda _s: None)
    monkeypatch.setattr(kas_workflows, "start_kas_boot_recovery", lambda _s: None)
    monkeypatch.setattr(kas_workflow_triggers, "install_kas_workflow_triggers", lambda _s: None)
    monkeypatch.setattr(router, "install_turn_starter", lambda _f: None)
    await workflow_startup._install_kas_workflow_hooks(state)
    assert reads == [True]
    if stopping:
        assert loads == [] and state._interrupted_restore_pending is True
    else:
        assert loads == [({"dashboard:chat-1": []}, True)]
        assert state._interrupted_restore_pending is False


@pytest.mark.parametrize("restored_first", [True, False], ids=["restore-then-load", "load-first"])
def test_a_restored_job_its_session_loads_again_stays_that_sessions(restored_first):
    """Once a session of the chat names the job, the restored row is gone for good:
    forgetting that session later does not bring back its old ``outcome_unknown``."""
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}
    store = bt.BackgroundTaskStore()
    if restored_first:
        store.restore_interrupted({"dashboard:chat-1": [row]})
    store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    if not restored_first:
        assert store.restore_interrupted({"dashboard:chat-1": [row]}) == 0
    assert store.interrupted("dashboard:chat-1") == []
    store.forget("sid-1")  # a reset conversation, or the session evicted
    assert store.interrupted("dashboard:chat-1") == []
    assert "dashboard:chat-1" not in store.interrupted_snapshot()
    # A job the session names after it was bound settles the row too.
    store.restore_interrupted({"dashboard:chat-1": [dict(row, id="k")]})
    store.bind("sid-2", "dashboard:chat-1", lambda _sid, _task: None)
    store.upsert("sid-2", bt.BACKEND_KAS, "k", status=bt.STATUS_COMPLETED)
    assert store.interrupted("dashboard:chat-1") == []


def test_the_jobs_and_chats_the_bounds_leave_out_are_counted_across_restarts():
    store = bt.BackgroundTaskStore()
    store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    for n in range(bt.INTERRUPTED_PER_CHAT + 1):
        store.upsert("sid-1", bt.BACKEND_CLAUDE, f"t{n}", status=bt.STATUS_OUTCOME_UNKNOWN)
    saved = store.interrupted_snapshot()
    assert len(saved["dashboard:chat-1"]) == bt.INTERRUPTED_PER_CHAT
    assert saved[bt.OMITTED_KEY] == {"chats": {"dashboard:chat-1": 1}, "dropped_chats": 0}
    # The next start, and the stop after it, keep the count.
    after = bt.BackgroundTaskStore()
    assert after.restore_interrupted(saved) == bt.INTERRUPTED_PER_CHAT
    assert after.interrupted_omitted("dashboard:chat-1") == 1
    assert after.interrupted_snapshot()[bt.OMITTED_KEY]["chats"] == {"dashboard:chat-1": 1}
    # Chats past the chat bound are counted too.
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}
    many = {f"dashboard:c{n}": [row] for n in range(bt.INTERRUPTED_CHATS + 2)}
    wide = bt.BackgroundTaskStore()
    assert wide.restore_interrupted(many) == bt.INTERRUPTED_CHATS
    assert wide.interrupted_snapshot()[bt.OMITTED_KEY]["dropped_chats"] == 2
    # Nothing left out: no entry.
    assert bt.OMITTED_KEY not in bt.BackgroundTaskStore().interrupted_snapshot()


def test_saving_or_restoring_past_a_bound_says_so_in_the_log(
    monkeypatch, tmp_path, caplog, _fresh_store
):
    import logging

    monkeypatch.setattr(dash_bt, "_interrupted_path", lambda: tmp_path / "state" / "i.json")
    caplog.set_level(logging.WARNING, logger=dash_bt.logger.name)
    left_out = {"chats": {"dashboard:chat-1": 2}, "dropped_chats": 1}
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}

    def warned() -> list[str]:
        found = [
            r.getMessage()
            for r in caplog.records
            if r.levelno == logging.WARNING and r.name == dash_bt.logger.name
        ]
        caplog.clear()
        return found

    dash_bt.save_interrupted({"dashboard:chat-1": [row]})  # nothing left out: no warning
    assert warned() == []
    dash_bt.save_interrupted({"dashboard:chat-1": [row], bt.OMITTED_KEY: left_out})
    [saved] = warned()
    assert "saved" in saved and "2 job(s)" in saved and "1 chat(s)" in saved
    assert dash_bt.load_interrupted() == 1
    [restored] = warned()
    assert "restored" in restored and "2 job(s)" in restored


def test_chats_with_nothing_interrupted_do_not_push_a_saved_row_out():
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}
    store = bt.BackgroundTaskStore()
    store.restore_interrupted({"dashboard:chat-1": [row]})
    for n in range(bt.INTERRUPTED_CHATS + 5):  # chats used since, none interrupted
        store.bind(f"sid-{n}", f"dashboard:other-{n}", lambda _sid, _task: None)
    assert [r["id"] for r in store.interrupted_snapshot()["dashboard:chat-1"]] == ["j"]


def test_a_saved_interrupted_row_that_is_not_one_is_dropped():
    store = bt.BackgroundTaskStore()
    saved = {
        "dashboard:chat-1": [
            {"id": "ok", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL},
            {"id": "x", "backend": "other", "kind": bt.KIND_SHELL},
            {"id": "y\nz", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL},
            "not a row",
        ],
        "": [{"id": "k", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}],
    }
    assert store.restore_interrupted(saved) == 1
    assert [t.id for t in store.interrupted("dashboard:chat-1")] == ["ok"]
    assert store.restore_interrupted("garbage") == 0


def test_a_job_interrupted_twice_is_kept_once(_fresh_store):
    """A restored job its chat's session loads again is that session's: the next stop
    keeps it once, and a file that already holds it twice loads it once."""
    row = {"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}
    store = bt.BackgroundTaskStore()
    assert store.restore_interrupted({"dashboard:chat-1": [row, dict(row), dict(row, id="k")]}) == 2
    assert [t.id for t in store.interrupted("dashboard:chat-1")] == ["j", "k"]
    # The chat's session loads and KAS's card names j again; the gateway stops.
    store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_OUTCOME_UNKNOWN)
    snapshot = store.interrupted_snapshot()
    assert [r["id"] for r in snapshot["dashboard:chat-1"]] == ["k", "j"]
    # Loaded again and ended at that load: its session's own row, not an interrupted one.
    store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_COMPLETED)
    assert [r["id"] for r in store.interrupted_snapshot()["dashboard:chat-1"]] == ["k"]


def test_a_gateway_stop_with_no_interrupted_job_writes_nothing(monkeypatch, tmp_path, _fresh_store):
    path = tmp_path / "state" / "interrupted.json"
    monkeypatch.setattr(dash_bt, "_interrupted_path", lambda: path)
    dash_bt.save_interrupted({})
    assert not path.parent.exists()
    dash_bt.save_interrupted({"dashboard:chat-1": [{"id": "j"}]})
    assert path.is_file()
    if os.name == "posix":  # Windows reports no POSIX permission bits
        assert (path.parent.stat().st_mode & 0o077) == 0
    dash_bt.save_interrupted({})
    assert not path.exists()
