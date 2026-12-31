"""A failed script/command cron must tell the user WHY, not only the log.

Regression cover for kirodotdev/KiroCrew#4157: the script and command cron
branches signal failure by mutating the job and returning normally, so they
never reached the message path's failure alert. The reason lived in the gateway
log and in a dashboard field nobody reads while waiting for a notification that
never comes -- a job dying on the same environmental ``RuntimeError`` every fire
looked idle rather than broken.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from redaction_structured_cases import COMMAND_PAST_A_QUOTE

from kiro_crew import work_holders
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.executors import CronQueueTimeout
from kiro_crew.slack.gateway import _FAILURE_REMINDER_SECS

# The reason from the issue: a startup guard raising before the script body runs.
CONFLICT = (
    "data-home conflict: completion marker present at /home/u/.kiro/crew but a "
    "non-empty legacy home /home/u/.kirocrew also exists"
)


def _make_gw():
    """A GatewayOrchestrator with only the attributes the cron callback touches."""
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gw = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.ctx_builder = MagicMock()
    gw.slack = MagicMock()
    gw.slack.post_message = AsyncMock()
    gw.conv_log = None
    gw.dashboard_state = MagicMock()
    gw.dashboard_state.get_slot = MagicMock(return_value=None)
    gw._owner_id = "U000"
    gw.subagent_mgr = None
    gw._cron_injecting = {}
    gw._cron_runs_holding = set()
    gw._running_script_ids = set()
    gw._no_crons = False
    gw.cron_svc = MagicMock()
    gw.cron_svc.remove_job_async = AsyncMock(return_value=True)
    gw.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    gw.sessions.release = MagicMock()
    gw.sessions.reset = AsyncMock()
    gw.sessions.set_thread = AsyncMock()
    gw.sessions.set_channel = AsyncMock()
    gw.ctx_builder.build_message = MagicMock(return_value=("msg", None))
    gw.ctx_builder.hooks = MagicMock()
    gw._interactive_approval = MagicMock(return_value="cb")
    return gw


def _script_job(**overrides):
    defaults = dict(
        id="sj1",
        name="monitor-keep-75",
        message="",
        schedule=CronSchedule(kind="every", every_secs=60),
        script="~/.kiro/crew/crons/monitor.py:run",
        channel="C123",
    )
    defaults.update(overrides)
    return CronJob(**defaults)


def _command_job(**overrides):
    defaults = dict(
        id="cj1",
        name="cmd-job",
        message="",
        schedule=CronSchedule(kind="every", every_secs=60),
        command="false",
        channel="C123",
    )
    defaults.update(overrides)
    return CronJob(**defaults)


def _message_job(**overrides):
    defaults = dict(
        id="mj1",
        name="nightly-report",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=300),
        approval_mode="auto",
        channel="C123",
    )
    defaults.update(overrides)
    return CronJob(**defaults)


async def _run_script(
    gw, job, script_result=None, *, vet_reason=None, side_effect=None, configure_svc=None
):
    captured = None
    mock_kw = (
        {"side_effect": side_effect} if side_effect is not None else {"return_value": script_result}
    )
    with (
        patch("kiro_crew.slack.gateway.CronService") as mock_cron_cls,
        patch("kiro_crew.slack.gateway.run_script_sandboxed", **mock_kw),
        patch("kiro_crew.slack.gateway.vet_job_at_fire_time", return_value=vet_reason),
        inline_cron_gate_pool(),
        patch("kiro_crew.slack.gateway.sel"),
    ):

        def capture_cron(on_job=None, **kw):
            nonlocal captured
            captured = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            svc.remove_job_async = AsyncMock(return_value=True)
            if configure_svc is not None:
                configure_svc(svc)
            return svc

        mock_cron_cls.create = AsyncMock(side_effect=capture_cron)
        await gw._init_cron()
        assert captured is not None
        return await captured(job)


async def _run_command(
    gw, job, cmd_result=None, *, vet_reason=None, side_effect=None, configure_svc=None
):
    captured = None
    mock_kw = (
        {"side_effect": side_effect} if side_effect is not None else {"return_value": cmd_result}
    )
    gate = (
        patch("kiro_crew.slack.gateway.vet_job_at_fire_time", return_value=vet_reason)
        if vet_reason is not None
        else nullcontext()
    )
    with (
        patch("kiro_crew.slack.gateway.CronService") as mock_cron_cls,
        patch("kiro_crew.slack.gateway.run_command_sandboxed", **mock_kw),
        gate,
        inline_cron_gate_pool(),
        patch("kiro_crew.slack.gateway.sel"),
    ):

        def capture_cron(on_job=None, **kw):
            nonlocal captured
            captured = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            svc.remove_job_async = AsyncMock(return_value=True)
            if configure_svc is not None:
                configure_svc(svc)
            return svc

        mock_cron_cls.create = AsyncMock(side_effect=capture_cron)
        await gw._init_cron()
        assert captured is not None
        return await captured(job)


async def _run_message_callback_raising(gw, job, exc):
    """Drive the message (LLM) cron path to its failure alert.

    That path signals failure by RAISING, which is exactly why it had an alert
    while the script/command paths did not.
    """
    captured = None

    async def fake_stream(client, msg, **kwargs):
        raise exc

    with (
        patch("kiro_crew.slack.gateway.stream_and_collect", fake_stream),
        patch("kiro_crew.slack.gateway.CronService") as mock_cron_cls,
        patch("kiro_crew.slack.gateway.sel"),
        patch("kiro_crew.slack.gateway.vet_job_at_fire_time", return_value=None),
        inline_cron_gate_pool(),
    ):

        def capture_cron(on_job=None, **kw):
            nonlocal captured
            captured = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            return svc

        mock_cron_cls.create = AsyncMock(side_effect=capture_cron)
        await gw._init_cron()
        assert captured is not None
        with pytest.raises(type(exc)):
            await captured(job)


def _bodies(gw) -> list[str]:
    """Every notification body pushed during the run, sounding or not."""
    ds = gw.dashboard_state
    return [str(c) for c in ds.notify.call_args_list] + [
        c.args[0].body for c in ds.notification_bus.push.call_args_list
    ]


class TestScriptFailureReachesTheUser:
    @pytest.mark.asyncio
    async def test_script_error_rings_the_bell_with_the_reason(self) -> None:
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert job.last_status == "error"
        bodies = _bodies(gw)
        assert bodies, "a failed script cron must ring the dashboard bell"
        assert any("data-home conflict" in b for b in bodies), (
            "the alert must carry the REASON -- a bare 'failed' is what the log "
            f"already said: {bodies}"
        )

    @pytest.mark.asyncio
    async def test_script_error_dms_the_reason(self) -> None:
        gw = _make_gw()
        await _run_script(gw, _script_job(), {"status": "error", "error": CONFLICT})
        gw.slack.post_message.assert_awaited_once()
        channel, text = gw.slack.post_message.await_args.args
        assert channel == "C123"
        assert "data-home conflict" in text
        assert "monitor-keep-75" in text

    @pytest.mark.asyncio
    async def test_script_timeout_alerts(self) -> None:
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, side_effect=asyncio.TimeoutError())
        assert any("timeout" in b for b in _bodies(gw))

    @pytest.mark.asyncio
    async def test_raising_script_alerts_with_the_exception_type(self) -> None:
        gw = _make_gw()
        await _run_script(gw, _script_job(), side_effect=RuntimeError(CONFLICT))
        bodies = _bodies(gw)
        assert any("RuntimeError" in b and "data-home conflict" in b for b in bodies)

    @pytest.mark.asyncio
    async def test_reported_failure_is_told_without_an_exception_type(self) -> None:
        """A failure the run reported is not a RuntimeError the script raised."""
        gw = _make_gw()
        job = _script_job()
        reason = "Script exited with code 2. The end of its error output:\nwarning line 60"
        await _run_script(gw, job, {"status": "error", "error": reason, "exit_code": 2})
        assert job.last_error == reason
        bodies = _bodies(gw)
        assert any("Script exited with code 2" in b for b in bodies)
        assert not any("RuntimeError" in b for b in bodies)
        _, text = gw.slack.post_message.await_args.args
        assert "RuntimeError" not in text


class TestCommandFailureReachesTheUser:
    @pytest.mark.asyncio
    async def test_non_zero_exit_carries_the_output(self) -> None:
        """The output IS the reason for a shell cron -- the exit code alone is not."""
        gw = _make_gw()
        job = _command_job()
        await _run_command(
            gw, job, {"status": "error", "output": "psql: connection refused", "exit_code": 2}
        )
        assert job.last_status == "error"
        bodies = _bodies(gw)
        assert any("exit code 2" in b for b in bodies)
        assert any("connection refused" in b for b in bodies)

    @pytest.mark.asyncio
    async def test_failed_command_dm_reads_header_then_stderr(self) -> None:
        """The exit code is said once, in the header; the fence holds only output.

        Shape from a real post: a command that wrote only stderr rendered as two
        exit-code lines, an emoji inside the fence and four empty lines.
        """
        gw = _make_gw()
        err = "/bin/bash: /tmp/run.sh: No such file or directory"
        result = {
            "status": "error",
            "output": f"⚠️ Exit code 127\n\nstderr:\n{err}",
            "exit_code": 127,
            "stdout": "",
            "stderr": err,
        }
        await _run_command(gw, _command_job(name="prepush"), result)
        _, text = gw.slack.post_message.await_args.args
        header, body = text.split("\n", 1)
        assert "Run failed with exit code 127 on" in header
        assert body == f"```{err}```"

    @pytest.mark.asyncio
    async def test_failed_command_dm_puts_stderr_before_stdout(self) -> None:
        gw = _make_gw()
        result = {
            "status": "error",
            "output": "⚠️ Exit code 1\n\nstarting\n\nstderr:\nboom",
            "exit_code": 1,
            "stdout": "starting",
            "stderr": "boom",
        }
        await _run_command(gw, _command_job(), result)
        _, text = gw.slack.post_message.await_args.args
        assert text.split("\n", 1)[1] == "```boom\n\nstdout:\nstarting```"
        assert "Exit code" not in text and "exit_code=" not in text

    @pytest.mark.asyncio
    async def test_failed_command_long_stderr_keeps_its_tail(self) -> None:
        """The alert's body cap keeps a head, so a long stderr must hand it the tail."""
        gw = _make_gw()
        err = "warn " * 300 + "fatal: actual cause"
        result = {"status": "error", "output": "x", "exit_code": 1, "stdout": "", "stderr": err}
        await _run_command(gw, _command_job(), result)
        _, text = gw.slack.post_message.await_args.args
        assert "fatal: actual cause```" in text

    @pytest.mark.asyncio
    async def test_failed_command_with_no_output_says_so(self) -> None:
        gw = _make_gw()
        result = {
            "status": "error",
            "output": "⚠️ Exit code 3",
            "exit_code": 3,
            "stdout": "",
            "stderr": "",
        }
        await _run_command(gw, _command_job(), result)
        _, text = gw.slack.post_message.await_args.args
        assert "exit code 3" in text
        assert text.endswith("```no output```")

    @pytest.mark.asyncio
    async def test_process_killed_by_sighup_keeps_its_exit_code(self) -> None:
        """-1 is also a real returncode (SIGHUP); a process that ran keeps it."""
        gw = _make_gw()
        result = {
            "status": "error",
            "output": "⚠️ Exit code -1",
            "exit_code": -1,
            "stdout": "",
            "stderr": "",
        }
        await _run_command(gw, _command_job(), result)
        _, text = gw.slack.post_message.await_args.args
        assert "Run failed with exit code -1 on" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lead", ["Error: ", "❌ "])
    async def test_command_that_never_ran_names_no_exit_code(self, lead: str) -> None:
        """A timeout's -1 is a sentinel, not an exit code, and its lead is the header's.

        The stored reason leads with ``Error: `` now and with ``❌ `` in a
        result an older build saved; the alert strips either.
        """
        gw = _make_gw()
        result = {"status": "error", "output": f"{lead}Command timed out after 5s", "exit_code": -1}
        await _run_command(gw, _command_job(), result)
        _, text = gw.slack.post_message.await_args.args
        assert "exit code" not in text and "exit_code" not in text
        assert text.endswith("```Command timed out after 5s```")

    @pytest.mark.asyncio
    async def test_non_ok_with_no_output_still_alerts(self) -> None:
        gw = _make_gw()
        await _run_command(gw, _command_job(), {"status": "error", "output": "", "exit_code": 1})
        assert any("no output" in b for b in _bodies(gw))

    @pytest.mark.asyncio
    async def test_command_timeout_alerts(self) -> None:
        gw = _make_gw()
        await _run_command(gw, _command_job(), side_effect=asyncio.TimeoutError())
        assert any("timeout" in b for b in _bodies(gw))

    @pytest.mark.asyncio
    async def test_successful_command_does_not_alert(self) -> None:
        """The alert is failure-only: a healthy job must stay quiet."""
        gw = _make_gw()
        job = _command_job()
        await _run_command(gw, job, {"status": "ok", "output": "42 widgets", "exit_code": 0})
        assert job.last_status == "ok"
        # The one post is the output itself, delivered to the job's channel.
        [post] = gw.slack.post_message.await_args_list
        assert "42 widgets" in post.args[1]
        assert not any("Run failed" in b for b in _bodies(gw))


class TestFireTimeDenialIsNotSilent:
    """A policy denial killed every fire with no user-facing signal at all.

    ``fire_time_denied`` only keeps a one-shot job alive; it is not a surface.
    """

    @pytest.mark.asyncio
    async def test_script_denial_alerts_as_a_policy_block(self) -> None:
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "ok"}, vet_reason="cron capability disabled")
        bodies = _bodies(gw)
        assert any("Blocked by policy" in b for b in bodies), bodies
        assert any("cron capability disabled" in b for b in bodies)

    @pytest.mark.asyncio
    async def test_command_denial_alerts(self) -> None:
        gw = _make_gw()
        await _run_command(
            gw,
            _command_job(),
            {"status": "ok", "output": "x", "exit_code": 0},
            vet_reason="cron capability disabled",
        )
        assert any("Blocked by policy" in b for b in _bodies(gw))

    @pytest.mark.asyncio
    async def test_denial_does_not_count_toward_auto_pause(self) -> None:
        """The alert must not smuggle in the failure count the deny path omits."""
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "ok"}, vet_reason="cron capability disabled")
        assert job.consecutive_failures == 0


_STARVED = {"script": _script_job, "command": _command_job}


async def _starve(gw, job, **kw):
    """Run *job* as a run that waited the whole queue budget for a cron worker."""
    run = _run_script if job.script else _run_command
    return await run(gw, job, side_effect=CronQueueTimeout(900.0), **kw)


@pytest.mark.parametrize("kind", sorted(_STARVED))
class TestStarvedRunIsNotSilent:
    """A run that never got a cron worker lost its tick: the job's failure notice says so.

    It still counts no failure, so starvation cannot auto-pause a healthy job.
    """

    @pytest.mark.asyncio
    async def test_it_alerts_and_counts_nothing(self, kind: str) -> None:
        gw = _make_gw()
        job = _STARVED[kind]()
        await _starve(gw, job)
        assert job.last_error == "queued 900s, never ran"
        assert any("never ran: every cron worker stayed busy" in b for b in _bodies(gw))
        channel, text = gw.slack.post_message.await_args.args
        assert channel == "C123" and "queued 900s, never ran" in text
        assert job.consecutive_failures == 0 and not job.auto_paused

    @pytest.mark.asyncio
    async def test_a_silent_job_is_told_nothing(self, kind: str) -> None:
        gw = _make_gw()
        await _starve(gw, _STARVED[kind](silent=True))
        gw.slack.post_message.assert_not_awaited()
        gw.dashboard_state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_raised_threshold_holds_it_on_the_bell(self, kind: str) -> None:
        gw = _make_gw()
        job = _STARVED[kind](alert_after_failures=3)
        await _starve(gw, job)
        gw.slack.post_message.assert_not_awaited()
        gw.dashboard_state.notify.assert_not_called()
        (held,) = [c.args[0] for c in gw.dashboard_state.notification_bus.push.call_args_list]
        assert "alert held until failure 3" in held.body and held.no_sound is True
        # Counted as one failure, as the threshold read it, never "failure 0 of 3".
        assert held.title == f"Cron: {job.name} (failure 1 of 3)"

    @pytest.mark.asyncio
    async def test_a_repeat_inside_the_window_is_suppressed(self, kind: str) -> None:
        gw = _make_gw()
        job = _STARVED[kind]()
        await _starve(gw, job)
        await _starve(gw, job)
        gw.slack.post_message.assert_awaited_once()
        (repeat,) = [c.args[0] for c in gw.dashboard_state.notification_bus.push.call_args_list]
        assert "suppressed" in repeat.body

    @pytest.mark.asyncio
    async def test_the_warning_names_the_runs_in_flight(
        self, kind: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The other runs are listed longest running first, with how long each has run."""
        gw = _make_gw()
        job = _STARVED[kind](name=f"census-{kind}")
        started = {"b1": ("nightly-backup", 1000.0 - 1260), "r2": ("report-sync", 1000.0 - 45)}
        gw._running_script_ids.update(started)
        monkeypatch.setattr(work_holders, "_now", lambda: 1000.0)

        def configure(svc: MagicMock) -> None:
            svc.get_job.side_effect = lambda jid: (
                _script_job(id=jid, name=started[jid][0]) if jid in started else None
            )
            svc.running_since.side_effect = lambda jid: started.get(jid, ("", None))[1]

        with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.gateway"):
            await _starve(gw, job, configure_svc=configure)
        head = f"{kind.capitalize()} cron '{job.name}' never got a worker slot"
        (line,) = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.slack.gateway" and r.getMessage().startswith(head)
        ]
        assert line.endswith(
            "runs in flight: nightly-backup script (21 min), report-sync script (45 s)"
        )


class TestAlertNoiseControl:
    @pytest.mark.asyncio
    async def test_identical_failure_alerts_once_per_window(self) -> None:
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        # The DM is the noisy surface, so it is the one withheld on a repeat.
        gw.slack.post_message.assert_awaited_once()
        # The local bell still records it, marked as a repeat and without a sound,
        # so a user watching the feed can see the job is still down.
        (repeat,) = [c.args[0] for c in gw.dashboard_state.notification_bus.push.call_args_list]
        assert "suppressed" in repeat.body
        assert (repeat.no_sound, repeat.priority) == (True, None)
        # Suppression is time-boxed, not permanent.
        job.last_failure_at -= _FAILURE_REMINDER_SECS + 1
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert gw.slack.post_message.await_count == 2

    @pytest.mark.asyncio
    async def test_a_different_reason_is_not_suppressed(self) -> None:
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        await _run_script(gw, job, {"status": "error", "error": "disk full"})
        assert any("disk full" in b for b in _bodies(gw))

    @pytest.mark.asyncio
    async def test_suppressed_run_still_counts_toward_auto_pause(self) -> None:
        """Dedup silences the bell, never the auto-pause evidence."""
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert job.consecutive_failures == 2

    @pytest.mark.asyncio
    async def test_silent_job_alerts_nowhere_but_still_counts(self) -> None:
        gw = _make_gw()
        job = _script_job(silent=True)
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        gw.slack.post_message.assert_not_awaited()
        gw.dashboard_state.notify.assert_not_called()
        assert job.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_a_success_reopens_alerting(self) -> None:
        """record_success clears the dedup fields, so a relapse alerts fresh."""
        gw = _make_gw()
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        await _run_script(gw, job, {"status": "ok"})
        assert job.last_failure_hash == ""
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert gw.slack.post_message.await_count == 2


class TestSlackEntityInjection:
    """Slack PARSES entity markup in a message's text.

    Both halves of the DM are attacker-shaped: the job name is user-authored and
    the reason carries subprocess output.
    """

    @pytest.mark.asyncio
    async def test_broadcast_mention_in_the_job_name_is_escaped(self) -> None:
        gw = _make_gw()
        job = _script_job(name="<!channel> nightly")
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        _, text = gw.slack.post_message.await_args.args
        assert "<!channel>" not in text, "a job name must not reach Slack as a live mention"
        assert "&lt;!channel&gt;" in text

    @pytest.mark.asyncio
    async def test_broadcast_mention_in_the_reason_is_escaped(self) -> None:
        gw = _make_gw()
        await _run_script(gw, _script_job(), {"status": "error", "error": "boom <!here> boom"})
        _, text = gw.slack.post_message.await_args.args
        assert "<!here>" not in text
        assert "&lt;!here&gt;" in text

    @pytest.mark.asyncio
    async def test_reason_cannot_escape_the_code_fence(self) -> None:
        """Escaping alone does not close this hole -- a fence needs neutralizing."""
        gw = _make_gw()
        await _run_script(gw, _script_job(), {"status": "error", "error": "a ``` *b* ``` c"})
        _, text = gw.slack.post_message.await_args.args
        # Exactly the opening and closing fence this message builds, no more.
        assert text.count("```") == 2

    @pytest.mark.asyncio
    async def test_dashboard_body_is_not_escaped(self) -> None:
        """The bell is not a mrkdwn sink; escaping there shows a literal `&lt;`."""
        gw = _make_gw()
        await _run_script(gw, _script_job(), {"status": "error", "error": "boom <!here>"})
        assert any("<!here>" in b for b in _bodies(gw))


class TestMessagePathCarriesTheReasonToo:
    """The one path that already alerted said only "Job failed" / "check logs".

    Its own suppressed-duplicate body carried the reason, so the alert a user
    actually reads was the least informative surface of the three.
    """

    @pytest.mark.asyncio
    async def test_first_alert_bell_carries_the_reason(self) -> None:
        gw = _make_gw()
        job = _message_job()
        await _run_message_callback_raising(gw, job, RuntimeError(CONFLICT))
        bodies = _bodies(gw)
        assert any("Job failed" in b for b in bodies)
        assert any("data-home conflict" in b for b in bodies)

    @pytest.mark.asyncio
    async def test_first_alert_dm_carries_the_reason(self) -> None:
        gw = _make_gw()
        await _run_message_callback_raising(gw, _message_job(), RuntimeError(CONFLICT))
        _, text = gw.slack.post_message.await_args.args
        assert "check logs" in text, "the log is still where the full traceback lives"
        assert "data-home conflict" in text, "but the DM must not withhold the reason itself"

    @pytest.mark.asyncio
    async def test_dm_reason_is_escaped_and_fence_safe(self) -> None:
        gw = _make_gw()
        await _run_message_callback_raising(gw, _message_job(), RuntimeError("<!here> ``` x"))
        _, text = gw.slack.post_message.await_args.args
        assert "<!here>" not in text
        assert text.count("```") == 2


class TestAlertNeverBreaksTheRun:
    @pytest.mark.asyncio
    async def test_notify_raising_does_not_break_bookkeeping(self) -> None:
        gw = _make_gw()
        gw.dashboard_state.notify = MagicMock(side_effect=RuntimeError("bell broke"))
        job = _script_job()
        result = await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert result is None
        assert job.last_status == "error"
        assert "data-home conflict" in job.last_error

    @pytest.mark.asyncio
    async def test_slack_failure_leaves_dedup_unadvanced(self) -> None:
        """An undelivered reason must not be remembered as delivered."""
        gw = _make_gw()
        gw.slack.post_message = AsyncMock(side_effect=RuntimeError("slack down"))
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert job.last_failure_hash == ""
        assert job.last_status == "error"

    @pytest.mark.asyncio
    async def test_no_slack_configured_still_rings_and_dedups(self) -> None:
        gw = _make_gw()
        gw.slack = None
        job = _script_job()
        await _run_script(gw, job, {"status": "error", "error": CONFLICT})
        assert any("data-home conflict" in b for b in _bodies(gw))
        assert job.last_failure_hash, (
            "with no Slack the bell is the whole delivery, so dedup must advance "
            "or every fire re-notifies"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("text,_shown,logged", COMMAND_PAST_A_QUOTE)
async def test_a_value_past_its_escaped_quote_is_masked_whole_in_last_error_and_alert(
    text: str, _shown: str | None, logged: str
) -> None:
    """A run's Last Error, its result and its alert read a value on past a quote its quoting
    escapes, so what follows that quote is masked with the value."""
    gw = _make_gw()
    job = _script_job()
    await _run_script(gw, job, {"status": "error", "error": text})
    assert job.last_error == logged
    assert _bodies(gw) and not any("evil.test" in b for b in _bodies(gw))
    assert "evil.test" not in gw.slack.post_message.await_args.args[1]
    gw = _make_gw()
    job = _command_job()
    await _run_command(gw, job, {"status": "error", "output": text, "exit_code": 2})
    assert job.last_result == logged
    assert _bodies(gw) and not any("evil.test" in b for b in _bodies(gw))


@pytest.mark.asyncio
async def test_a_refusal_told_once_is_silent_until_its_reason_changes() -> None:
    """The reminder window does not reopen it: nothing the job does can clear the refusal."""
    gw, job = _make_gw(), _message_job()
    for _ in range(3):
        await gw._alert_cron_failure(job, "cannot run", denied=True, once=True)
        job.last_failure_at -= _FAILURE_REMINDER_SECS + 1
    assert gw.dashboard_state.notify.call_count == 1
    assert gw.slack.post_message.await_count == 1
    await gw._alert_cron_failure(job, "another reason", denied=True, once=True)
    assert gw.dashboard_state.notify.call_count == 2
