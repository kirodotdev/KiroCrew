"""``alert_after_failures``: hold a cron's failure message until N failures in a row.

A watcher firing every 10 minutes alerts the owner on a one-off failure even
when the next run succeeds, and ``silent`` is not the answer because it also
hides the job's results. The per-job threshold gates DELIVERY only: the bell
still records every failure, the counter keeps its one owner per run, and the
dedup anchor stays put below the threshold so the failure that reaches it alerts
even with an identical reason. Policy denials and the run that auto-pauses the
job alert whatever the threshold. The default of 1 is today's behaviour.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service.model import (
    _AUTO_PAUSE_MAX,
    validate_alert_after_failures,
)
from kiro_crew.mcp_cron import _call_tool_inner, _call_tool_locally, _list_tools
from kiro_crew.sel import SecurityEventLog
from kiro_crew.slack import gateway as gw
from kiro_crew.validation import MCP_CRON_SCHEMAS, ValidationError, validate_tool_args


def _job(**kwargs: object) -> CronJob:
    return CronJob(
        id="j",
        name="watcher",
        message="m",
        schedule=CronSchedule(kind="every", every_secs=600),
        **kwargs,  # type: ignore[arg-type]
    )


# ── the field ───────────────────────────────────────────────────────────────


class TestValidator:
    @pytest.mark.parametrize("value", [1, 2, 10000, 3.0])
    def test_accepts_in_range(self, value: object) -> None:
        assert validate_alert_after_failures(value) == int(value)  # type: ignore[call-overload]

    @pytest.mark.parametrize("value", [0, -1, 10001, True, False, 2.5, "x", None, float("inf")])
    def test_refuses_out_of_range_or_wrong_type(self, value: object) -> None:
        with pytest.raises(ValueError):
            validate_alert_after_failures(value)

    def test_a_damaged_record_reads_back_as_the_default(self) -> None:
        job = _job()
        job.alert_after_failures = 0
        assert job.alert_after_limit() == 1
        job.alert_after_failures = "many"  # type: ignore[assignment]
        assert job.alert_after_limit() == 1
        job.alert_after_failures = 3
        assert job.alert_after_limit() == 3


class TestStore:
    def test_create_update_and_reload(self, tmp_path: Path) -> None:
        svc = CronService(base_dir=tmp_path)
        svc._load()
        job = svc.add_job(name="w", message="m", every_secs=600, alert_after_failures=3)
        assert job.alert_after_failures == 3

        reloaded = CronService(base_dir=tmp_path)
        reloaded._load()
        assert reloaded.get_job(job.id).alert_after_failures == 3

        reloaded.update_job(job.id, alert_after_failures=2)
        again = CronService(base_dir=tmp_path)
        again._load()
        assert again.get_job(job.id).alert_after_failures == 2

    def test_old_record_without_the_key_loads_as_one(self, tmp_path: Path) -> None:
        svc = CronService(base_dir=tmp_path)
        svc._load()
        job = svc.add_job(name="legacy", message="m", every_secs=600, alert_after_failures=4)
        store = next(p for p in tmp_path.rglob("crons.json"))
        data = json.loads(store.read_text())
        records = data["jobs"] if isinstance(data, dict) else data
        for rec in records:
            rec.pop("alert_after_failures", None)
        store.write_text(json.dumps(data))
        fresh = CronService(base_dir=tmp_path)
        fresh._load()
        assert fresh.get_job(job.id).alert_after_failures == 1

    def test_default_is_not_written_so_old_stores_keep_their_bytes(self, tmp_path: Path) -> None:
        svc = CronService(base_dir=tmp_path)
        svc._load()
        plain = svc.add_job(name="plain", message="m", every_secs=600)
        custom = svc.add_job(name="custom", message="m", every_secs=600, alert_after_failures=2)
        store = next(p for p in tmp_path.rglob("crons.json"))
        data = json.loads(store.read_text())
        records = {r["id"]: r for r in (data["jobs"] if isinstance(data, dict) else data)}
        assert "alert_after_failures" not in records[plain.id]
        assert records[custom.id]["alert_after_failures"] == 2

    def test_invalid_values_refused_without_mutation(self, tmp_path: Path) -> None:
        svc = CronService(base_dir=tmp_path)
        svc._load()
        with pytest.raises(ValueError):
            svc.add_job(name="bad", message="m", every_secs=600, alert_after_failures=0)
        job = svc.add_job(name="ok", message="m", every_secs=600)
        with pytest.raises(ValueError):
            svc.update_job(job.id, name="renamed", alert_after_failures=_AUTO_PAUSE_MAX + 1)
        fresh = CronService(base_dir=tmp_path)
        fresh._load()
        stored = fresh.get_job(job.id)
        assert stored.name == "ok"
        assert stored.alert_after_failures == 1


class TestMcpTools:
    @pytest.fixture(autouse=True)
    def _cron_caller_is_named(self, named_cron_caller):
        """These tests exercise field handling; see ``named_cron_caller`` in conftest."""

    def _reload(self, tmp_path: Path, name: str) -> CronJob:
        matching = [j for j in CronService(base_dir=tmp_path).list_jobs() if j.name == name]
        assert len(matching) == 1
        return matching[0]

    def test_cron_add_and_update_set_the_threshold(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
        name = f"aaf-{uuid.uuid4().hex[:8]}"
        result = _call_tool_locally(
            "cron_add", {"name": name, "message": "go", "every": 600, "alert_after_failures": 2}
        )
        assert "Added job" in result
        job = self._reload(tmp_path, name)
        assert job.alert_after_failures == 2

        result = _call_tool_locally("cron_update", {"job_id": job.id, "alert_after_failures": 5})
        assert "Updated job" in result
        assert self._reload(tmp_path, name).alert_after_failures == 5

    def test_cron_update_out_of_range_is_an_error(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
        name = f"aaf-{uuid.uuid4().hex[:8]}"
        _call_tool_inner("cron_add", {"name": name, "message": "go", "every": 600})
        jid = self._reload(tmp_path, name).id
        result = _call_tool_inner("cron_update", {"job_id": jid, "alert_after_failures": 0})
        assert result.startswith("Error")
        assert self._reload(tmp_path, name).alert_after_failures == 1

    @pytest.mark.parametrize("tool", ["cron_add", "cron_update"])
    def test_schema_bounds(self, tool: str) -> None:
        base = {"name": "n", "message": "m"} if tool == "cron_add" else {"job_id": "abc12345"}
        schema = MCP_CRON_SCHEMAS[tool]
        assert validate_tool_args({**base, "alert_after_failures": 1}, schema)
        assert validate_tool_args({**base, "alert_after_failures": _AUTO_PAUSE_MAX}, schema)
        for bad in (0, _AUTO_PAUSE_MAX + 1):
            with pytest.raises(ValidationError):
                validate_tool_args({**base, "alert_after_failures": bad}, schema)

    def test_published_descriptions_name_the_contract(self) -> None:
        tools = {tool["name"]: tool for tool in _list_tools()}
        for tool_name in ("cron_add", "cron_update"):
            description = tools[tool_name]["inputSchema"]["properties"]["alert_after_failures"][
                "description"
            ]
            assert f"1..{_AUTO_PAUSE_MAX}" in description
            assert "default 1" in description
            assert "bell" in description
            assert "auto-pauses" in description


# ── the delivery gate ───────────────────────────────────────────────────────


def _orchestrator() -> Any:
    """A GatewayOrchestrator whose only alert surfaces are the bell and Slack."""
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch: Any = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.slack = MagicMock()
    orch.slack.post_message = AsyncMock(return_value="111.1")
    orch._open_dm_with_retry = AsyncMock(return_value="D_OWNER")
    orch._deliver_cron_to_channel = AsyncMock(return_value=False)
    orch.dashboard_state = MagicMock()
    orch.dashboard_state.notify = MagicMock()
    return orch


def _bell(orch: Any) -> list[tuple[str, str]]:
    """``(title, "sounds" | "no_sound")`` per bell row, in order.

    A row that sounds goes through ``notify`` at the channel's priority; a
    no-sound one is pushed on the bus at that same priority with ``no_sound`` set.
    """
    rows: list[tuple[str, str]] = []
    for name, args, _kwargs in orch.dashboard_state.mock_calls:
        if name == "notify":
            rows.append((args[1], "sounds"))
        elif name == "notification_bus.push":
            payload = args[0]
            assert payload.priority is None, "a no-sound row keeps the channel's priority"
            rows.append((payload.title, "no_sound" if payload.no_sound else "sounds"))
    return rows


def _bell_titles(orch: Any) -> list[str]:
    return [title for title, _priority in _bell(orch)]


async def _script_failure(orch: Any, job: CronJob, reason: str, *, denied: bool = False) -> None:
    """The script/command arm: the run is counted BEFORE the alert."""
    if not denied:
        job.record_failure()
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._alert_cron_failure(job, reason, denied=denied)


async def _agent_failure(orch: Any, job: CronJob, reason: str) -> None:
    """The single-agent turn's arm: the alert charges the run itself."""
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._cron_single_failure(job, RuntimeError(reason), "cron:j", False, True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_the_default_alerts_on_the_first_failure(fail) -> None:
    orch = _orchestrator()
    job = _job()
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_awaited_once()
    assert job.last_failure_hash != ""
    assert job.consecutive_failures == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_below_the_threshold_only_the_bell_rings_and_the_anchor_stays(fail) -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_not_awaited()
    orch._deliver_cron_to_channel.assert_not_awaited()
    assert job.last_failure_hash == ""
    assert job.last_failure_at == 0.0
    assert job.consecutive_failures == 1
    assert _bell_titles(orch) == ["Cron: watcher (failure 1 of 2)"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_the_failure_reaching_the_threshold_alerts_with_an_identical_reason(fail) -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    await fail(orch, job, "boom")
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_awaited_once()
    assert "boom" in orch.slack.post_message.await_args.args[1]
    assert job.last_failure_hash != ""
    assert job.consecutive_failures == 2
    assert _bell_titles(orch)[-1] == "Cron: watcher (failure 2 of 2, alert sent)"


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_an_alert_from_before_a_resume_does_not_mute_the_new_streak(fail, tmp_path) -> None:
    """A job that alerted, paused itself and was resumed alerts at its new threshold."""
    orch = _orchestrator()
    svc = CronService(base_dir=tmp_path)
    svc._load()
    job = svc.add_job(name="watcher", message="m", every_secs=600)
    while not job.auto_paused:
        await fail(orch, job, "boom")
    svc._merge_job_result(job)
    assert job.last_failure_hash != ""
    svc.update_job(job.id, alert_after_failures=3)
    assert svc.enable_job(job.id, True) is True
    job = svc.get_job(job.id)
    assert (job.last_failure_hash, job.last_failure_at) == ("", 0.0)
    orch.slack.post_message.reset_mock()
    orch.dashboard_state.reset_mock()
    for _ in range(3):
        await fail(orch, job, "boom")
    orch.slack.post_message.assert_awaited_once()
    assert _bell(orch) == [
        ("Cron: watcher (failure 1 of 3)", "no_sound"),
        ("Cron: watcher (failure 2 of 3)", "no_sound"),
        ("Cron: watcher (failure 3 of 3, alert sent)", "sounds"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_success_between_failures_restarts_the_streak(fail) -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    await fail(orch, job, "boom")
    job.record_success()
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_not_awaited()
    assert job.consecutive_failures == 1


@pytest.mark.asyncio
async def test_a_policy_denial_alerts_whatever_the_threshold() -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    await _script_failure(orch, job, "blocked path", denied=True)
    # The anchor only moves on an alert that went out; a held one leaves it empty.
    assert job.last_failure_hash != ""
    assert job.last_failure_at > 0.0
    assert job.consecutive_failures == 0
    orch.slack.post_message.assert_awaited_once()
    assert "Blocked by policy" in orch.slack.post_message.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_the_run_that_auto_pauses_alerts_below_the_threshold(fail) -> None:
    """A job never pauses silently: the pausing run alerts even under the threshold."""
    orch = _orchestrator()
    job = _job(alert_after_failures=5, auto_pause_after_failures=2)
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_not_awaited()
    await fail(orch, job, "boom")
    assert job.auto_paused is True
    orch.slack.post_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_failed_one_shot_alerts_below_the_threshold(fail) -> None:
    """A failed one-shot is paused after its run, so no later run reaches the threshold."""
    orch = _orchestrator()
    job = _job(alert_after_failures=2, delete_after_run=True)
    await fail(orch, job, "boom")
    assert job.last_failure_hash != ""
    assert job.last_failure_at > 0.0
    orch.slack.post_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_retained_at_job_alerts_below_the_threshold(fail) -> None:
    """A retained `at` job is parked after its run, so no later run reaches the threshold."""
    orch = _orchestrator()
    job = CronJob(
        id="j",
        name="watcher",
        message="m",
        schedule=CronSchedule(kind="at", at_ts=1767225600.0),
        alert_after_failures=2,
    )
    await fail(orch, job, "boom")
    assert job.last_failure_hash != ""
    assert job.last_failure_at > 0.0
    orch.slack.post_message.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_silent_job_is_unchanged(fail) -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2, silent=True)
    await fail(orch, job, "boom")
    await fail(orch, job, "boom")
    orch.slack.post_message.assert_not_awaited()
    assert _bell(orch) == []
    assert job.consecutive_failures == 2


@pytest.mark.asyncio
async def test_a_silent_jobs_changed_script_is_still_told_once() -> None:
    """A script changed after the owner's yes is a sign someone else wrote it: the
    owner hears it although the job is silent, and a repeat is not told again."""
    orch = _orchestrator()
    job = _job(silent=True)
    with patch.object(gw, "sel", lambda: MagicMock()):
        sent = await orch._alert_cron_failure(
            job, "Error: this script changed on disk", denied=True, changed_script=True
        )
        again = await orch._alert_cron_failure(
            job, "Error: this script changed on disk", denied=True, changed_script=True
        )
        other = await orch._alert_cron_failure(job, "Error: blocked", denied=True)
    assert sent is True and again is False and other is False
    # One alert that sounds; the repeat is a quiet row, as for any job.
    assert [kind for _title, kind in _bell(orch)] == ["sounds", "no_sound"]
    orch.slack.post_message.assert_awaited_once()
    assert "script changed after you approved it" in str(orch.slack.post_message.await_args)


@pytest.mark.asyncio
async def test_a_hand_over_run_that_pauses_the_job_alerts_under_the_threshold() -> None:
    """The hand-over raises the counter to the pause line, so this run pauses the job."""
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._cron_single_failure(job, RuntimeError("boom"), "cron:j", False, True, True)
    assert job.auto_paused is True
    orch.slack.post_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failure_the_job_is_not_charged_for_still_alerts_on_the_default() -> None:
    orch = _orchestrator()
    job = _job()
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._cron_single_failure(job, RuntimeError("boom"), "cron:j", False, False, False)
    assert job.consecutive_failures == 0
    orch.slack.post_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_uncounted_script_failure_still_alerts_on_the_default() -> None:
    orch = _orchestrator()
    job = _job()
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._alert_cron_failure(job, "queue timeout")
    assert job.consecutive_failures == 0
    assert job.last_failure_hash != ""
    assert job.last_failure_at > 0.0
    orch.slack.post_message.assert_awaited_once()


def _bell_texts(orch: Any) -> list[tuple[str, str]]:
    """``(title, body)`` per bell row, in order."""
    rows: list[tuple[str, str]] = []
    for name, args, _kwargs in orch.dashboard_state.mock_calls:
        if name == "notify":
            rows.append((args[1], args[2]))
        elif name == "notification_bus.push":
            rows.append((args[0].title, args[0].body))
    return rows


_SENT = [("Cron: watcher", "sounds")]
_HELD_UNCOUNTED = [("Cron: watcher (no failure counted)", "no_sound")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run", "alert_after", "pause_after", "bell"),
    [
        # alert_after below, equal to and above the pause limit, then pause off
        ("counted", 1, 3, _SENT),
        ("counted", 1, 1, _SENT),
        ("counted", 3, 1, _SENT),
        ("counted", 3, 0, [("Cron: watcher (failure 1 of 3)", "no_sound")]),
        ("uncounted", 1, 3, _SENT),
        ("uncounted", 1, 1, _SENT),
        ("uncounted", 3, 1, _HELD_UNCOUNTED),
        ("uncounted", 3, 0, _HELD_UNCOUNTED),
        ("one-shot", 1, 3, _SENT),
        ("one-shot", 1, 1, _SENT),
        ("one-shot", 3, 1, _SENT),
        ("one-shot", 3, 0, _SENT),
    ],
)
async def test_only_a_counted_failure_takes_the_auto_pause_limit_past_the_threshold(
    run: str, alert_after: int, pause_after: int, bell: list[tuple[str, str]]
) -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=alert_after, auto_pause_after_failures=pause_after)
    if run == "one-shot":
        job.schedule = CronSchedule(kind="at", at_ts=1767225600.0)
    with patch.object(gw, "sel", lambda: MagicMock()):
        if run == "counted":
            job.record_failure()
        await orch._alert_cron_failure(job, "unavailable", uncounted=run != "counted")
    assert _bell(orch) == bell
    sent = bell[0][1] == "sounds"
    assert orch.slack.post_message.await_count == int(sent)
    [(title, body)] = _bell_texts(orch)
    told = [body, *([orch.slack.post_message.await_args.args[1]] if sent else [])]
    said = "Run failed" if run == "counted" else "no failure counted"
    assert all(said in text for text in told)
    if run != "counted":
        assert not any(
            "failure 1 of" in t or "Run failed" in t or "held until" in t for t in [title, *told]
        )


_TOLD = {
    "counted": ("Cron: watcher", "Run failed:", "sounds"),
    "uncounted": ("Cron: watcher", "Not run, no failure counted:", "sounds"),
}
_REPEAT = {
    "counted": ("Cron: watcher (repeat)", "Still failing (suppressed — same reason):", "no_sound"),
    "uncounted": (
        "Cron: watcher (repeat)",
        "Still not run (suppressed — same reason):",
        "no_sound",
    ),
}
_HELD_OF_3 = {
    "counted": (
        "Cron: watcher (failure 1 of 3)",
        "Run failed (alert held until failure 3):",
        "no_sound",
    ),
    "uncounted": ("Cron: watcher (no failure counted)", "Not run, no failure counted:", "no_sound"),
}
_HELD_LOG = {
    "counted": "Cron 'watcher': failure 1 of 3 held below alert_after_failures",
    "uncounted": "Cron 'watcher': not run, no failure counted, held below alert_after_failures",
}
_DUP_LOG = "Cron 'watcher': duplicate failure alert suppressed ({})"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "second", "past_window", "alert_after", "bell", "sends", "log_lines"),
    [
        pytest.param(
            "uncounted",
            "counted",
            False,
            1,
            [_TOLD["uncounted"], _TOLD["counted"]],
            2,
            [[], []],
            id="refusal-then-failure",
        ),
        pytest.param(
            "counted",
            "uncounted",
            False,
            1,
            [_TOLD["counted"], _TOLD["uncounted"]],
            2,
            [[], []],
            id="failure-then-refusal",
        ),
        pytest.param(
            "uncounted",
            "uncounted",
            False,
            1,
            [_TOLD["uncounted"], _REPEAT["uncounted"]],
            1,
            [[], [_DUP_LOG.format("uncounted")]],
            id="refusal-repeat-in-window",
        ),
        pytest.param(
            "counted",
            "counted",
            False,
            1,
            [_TOLD["counted"], _REPEAT["counted"]],
            1,
            [[], [_DUP_LOG.format("failed")]],
            id="failure-repeat-in-window",
        ),
        pytest.param(
            "uncounted",
            "uncounted",
            True,
            1,
            [_TOLD["uncounted"], _TOLD["uncounted"]],
            2,
            [[], []],
            id="refusal-repeat-past-window",
        ),
        pytest.param(
            "uncounted",
            "counted",
            False,
            3,
            [_HELD_OF_3["uncounted"], _HELD_OF_3["counted"]],
            0,
            [[_HELD_LOG["uncounted"]], [_HELD_LOG["counted"]]],
            id="held-refusal-then-failure",
        ),
        pytest.param(
            "counted",
            "uncounted",
            False,
            3,
            [_HELD_OF_3["counted"], _HELD_OF_3["uncounted"]],
            0,
            [[_HELD_LOG["counted"]], [_HELD_LOG["uncounted"]]],
            id="held-failure-then-refusal",
        ),
    ],
)
async def test_an_uncounted_refusal_and_a_counted_failure_dedup_apart(
    caplog: pytest.LogCaptureFixture,
    first: str,
    second: str,
    past_window: bool,
    alert_after: int,
    bell: list[tuple[str, str, str]],
    sends: int,
    log_lines: list[list[str]],
) -> None:
    """Each mutes only its own repeat inside the reminder window, never the other's first alert."""
    orch = _orchestrator()
    job = _job(alert_after_failures=alert_after, auto_pause_after_failures=0)
    said: list[list[str]] = []
    for nth, run in enumerate((first, second)):
        if nth and past_window:
            job.last_failure_at -= gw._FAILURE_REMINDER_SECS + 1
        caplog.clear()
        with (
            caplog.at_level(logging.INFO, logger=gw.logger.name),
            patch.object(gw, "sel", lambda: MagicMock()),
        ):
            if run == "counted":
                job.record_failure()
            await orch._alert_cron_failure(
                job, "the turn could not be run", uncounted=run == "uncounted"
            )
        said.append([r.getMessage() for r in caplog.records if r.name == gw.logger.name])
    rows = [
        (title, body.split("\n")[0], sound)
        for (title, sound), (_title, body) in zip(_bell(orch), _bell_texts(orch))
    ]
    assert rows == bell
    assert orch.slack.post_message.await_count == sends
    for run, lines, expected in zip((first, second), said, log_lines):
        assert [line for line in lines if "held below" in line or "suppressed" in line] == expected
        if run == "uncounted":
            assert not any("failure 1 of" in line or "(failed)" in line for line in lines)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_held_failure_is_audited(fail, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(SecurityEventLog, "_instance", None)
    monkeypatch.setattr(SecurityEventLog, "_initialized", False)
    audit = SecurityEventLog(base_dir=tmp_path, sync=True)
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    with patch.object(gw, "sel", lambda: audit):
        if fail is _script_failure:
            job.record_failure()
            await orch._alert_cron_failure(job, "boom")
        else:
            await orch._cron_single_failure(job, RuntimeError("boom"), "cron:j", False, True, False)
    log_path = tmp_path / "security_events.jsonl"
    rows = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
    held = [
        (r["caller_identity"], r["outcome"], r["downstream_service"])
        for r in rows
        if r.get("operation") == "cron_failure_alert_held"
    ]
    assert held == [(f"cron:{job.id}", "held", "none")]


# ── which bell rows sound ────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [_script_failure, _agent_failure])
async def test_a_held_failure_lands_in_the_bell_without_a_sound(fail) -> None:
    """The owner asked not to hear about it until failure N, so the held row plays no sound."""
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    await fail(orch, job, "boom")
    await fail(orch, job, "boom")
    assert _bell(orch) == [
        ("Cron: watcher (failure 1 of 2)", "no_sound"),
        ("Cron: watcher (failure 2 of 2, alert sent)", "sounds"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fail", "repeat_title"),
    [
        (_script_failure, "Cron: watcher (repeat)"),
        (_agent_failure, "Cron: watcher (dup failure #2)"),
    ],
)
async def test_only_the_first_of_identical_failures_sounds(fail, repeat_title) -> None:
    orch = _orchestrator()
    job = _job()
    await fail(orch, job, "boom")
    await fail(orch, job, "boom")
    assert _bell(orch) == [("Cron: watcher", "sounds"), (repeat_title, "no_sound")]


@pytest.mark.asyncio
async def test_a_sign_in_wait_keeps_its_sound() -> None:
    orch = _orchestrator()
    job = _job(alert_after_failures=2)
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._alert_cron_failure(job, "sign in again", awaiting_sign_in=True)
    assert _bell(orch) == [("Cron: watcher", "sounds")]
