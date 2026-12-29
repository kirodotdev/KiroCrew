"""Credential/auth failures must not auto-pause a cron agent job.

A cron agent job whose turn fails because the harness needs a new sign-in fails
for an ENVIRONMENTAL reason: it recovers on its own once the user signs in again.
Auto-pausing on such failures silences the whole job after one overnight session
expiry (five failures in ~50 minutes for a 10-minute job), even though the job
itself is healthy.

The gateway decides from typed data on the exception (``_cron_auth_expiry`` via
``acp_error_needs_sign_in``: an ``AcpAuthRequired``, or an ``AcpError`` whose
``auth_required`` tag is ``True`` or whose ``auth_error_code`` is an expired AWS
token; never any error text) and
calls ``record_failure(auth_expiry=True)`` through ``_charge_failure``. The
failure still counts in ``consecutive_failures`` (so the alert, the reminder and
the backoff read the real streak), and only the auto-pause is skipped. Past the
default threshold the job backs off like a never-pause job, so a job that stays
signed out keeps a bounded retry rate.

A failure because an update removed the install the gateway runs from is charged
the same way, for agent, script and command jobs: the restart its error asks for
clears it. So is a dropped network path to the model (``AcpError.connection_failure``,
or ``model_list_unavailable`` from an agent started offline): the job runs again once
the network is back.
"""

from __future__ import annotations

import asyncio
import errno
import os
import subprocess
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.slack.gateway as gw_mod
from kiro_crew import cron_script
from kiro_crew.acp.client import AcpAuthRequired, AcpError, _raise_acp_error
from kiro_crew.acp.install_removed import AcpInstallRemoved
from kiro_crew.acp.types import ACP_BACKEND_KIRO
from kiro_crew.cron import _AUTO_PAUSE_THRESHOLD, CronJob, CronService
from kiro_crew.cron_service.execution import auto_pause_failed_one_shot, run_parks_one_shot
from kiro_crew.cron_service.model import _NEVER_PAUSE_BACKOFF_BASE_SECS, CronSchedule
from kiro_crew.cron_service.schedule import is_due
from kiro_crew.slack.gateway import _charge_failure, _cron_auth_expiry, _failure_alert_due
from kiro_crew.testing.wait import await_until


def _stored(tmp_path, job_id: str) -> CronJob:
    job = CronService(base_dir=tmp_path).get_job(job_id)
    assert job is not None
    return job


def _service_job(svc: CronService) -> CronJob:
    return svc.add_job(name="aws-digest", message="summarise", every_secs=600)


async def _run(svc: CronService, job_id: str) -> bool:
    return await await_until(asyncio.ensure_future(svc.run_job(job_id)), what="run")


def _agent_job(**kw: object) -> CronJob:
    return CronJob(
        id="j1",
        name="agent",
        message="msg",
        schedule=CronSchedule(kind="every", every_secs=60),
        **kw,  # type: ignore[arg-type]
    )


def _frame(data: str) -> dict:
    return {"code": -32603, "message": "Internal error", "data": data}


#: The reported failure as a JSON-RPC error frame (as pinned in
#: ``test_acp_credential_propagation_retry.py``).
_EXPIRED_FRAME = _frame(
    "ExpiredTokenException: The security token included in the request is expired (HTTP 403)"
)


def _raised(error: dict) -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(error)
    return excinfo.value


def _tagged(message: str) -> AcpError:
    err = AcpError(message)
    err.auth_required = True
    return err


# _cron_auth_expiry decides from typed data only


class TestCronAuthExpiryClassifier:
    """The exception type and the ``auth_required`` tag decide; error text never does."""

    def test_signed_out_kiro_cli_is_auth_expiry(self) -> None:
        # kiro-cli signs in on its own, so its sign-out carries no sign-in-card
        # tag: the exception type is the verdict.
        exc = AcpAuthRequired("kiro-cli is not logged in.", backend=ACP_BACKEND_KIRO)
        assert exc.auth_required is False
        assert _cron_auth_expiry(_agent_job(), exc)

    def test_signed_out_harness_of_any_backend_is_auth_expiry(self) -> None:
        exc = AcpAuthRequired("signed out", backend="some-other-harness")
        assert _cron_auth_expiry(_agent_job(), exc)

    def test_session_expiry_tag_is_auth_expiry(self) -> None:
        assert _cron_auth_expiry(_agent_job(), _tagged("Your session has expired."))

    @pytest.mark.parametrize("backend", ["", "claude", "byo-harness"])
    def test_a_session_expiry_frame_on_a_non_kas_harness_is_auth_expiry(self, backend: str) -> None:
        # Only KAS gets ``auth_required`` (the sign-in card); every harness gets
        # ``sign_in_needed``, and that is the tag the cron exemption reads.
        with pytest.raises(AcpError) as excinfo:
            _raise_acp_error(_frame("Your session has expired (HTTP 401)"), backend=backend)
        exc = excinfo.value
        assert exc.sign_in_needed is True and exc.auth_required is False
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
            job.record_failure(auth_expiry=_cron_auth_expiry(job, exc))
        assert job.auto_paused is False

    def test_truthy_non_bool_sign_in_tag_is_not_auth_expiry(self) -> None:
        exc = AcpError("boom")
        exc.sign_in_needed = "yes"  # type: ignore[assignment]
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_expiry_text_without_the_tag_is_not_auth_expiry(self) -> None:
        # The issue's own wording, on an untagged error: text alone never decides.
        exc = AcpError("API error: 403 The security token included in the request is expired")
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_expired_token_name_in_the_message_only_is_not_auth_expiry(self) -> None:
        # Built by hand, so no raise site read a code: the message never decides.
        exc = AcpError("ExpiredTokenException: Request has expired")
        assert exc.auth_error_code == ""
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_the_reported_expired_token_frame_is_auth_expiry(self) -> None:
        # The issue's failure as it arrives: the raise site reads the AWS code.
        exc = _raised(_EXPIRED_FRAME)
        assert exc.auth_error_code == "ExpiredTokenException"
        assert exc.auth_required is False
        job = _agent_job()
        assert _cron_auth_expiry(job, exc)
        for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
            job.record_failure(auth_expiry=_cron_auth_expiry(job, exc))
        assert job.auto_paused is False

    def test_a_permanent_denial_frame_is_not_auth_expiry(self) -> None:
        exc = _raised(_frame("AccessDeniedException: User is not authorized (HTTP 403)"))
        assert exc.auth_error_code == "AccessDeniedException"
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_the_propagation_race_frame_is_not_auth_expiry(self) -> None:
        exc = _raised(
            _frame(
                "UnrecognizedClientException: The security token included in the request "
                "is invalid (HTTP 403)"
            )
        )
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_a_non_str_code_is_not_auth_expiry(self) -> None:
        exc = AcpError("boom")
        exc.auth_error_code = 1  # type: ignore[assignment]
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_curated_expiry_wording_without_the_tag_is_not_auth_expiry(self) -> None:
        exc = AcpError("Your session has expired.", user_worded=True)
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_third_party_expiry_prose_is_not_auth_expiry(self) -> None:
        assert not _cron_auth_expiry(_agent_job(), RuntimeError("gh: session has expired"))

    def test_tag_on_a_non_acp_error_is_not_auth_expiry(self) -> None:
        exc = RuntimeError("boom")
        exc.auth_required = True  # type: ignore[attr-defined]
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_truthy_non_bool_tag_is_not_auth_expiry(self) -> None:
        exc = AcpError("boom")
        exc.auth_required = "yes"  # type: ignore[assignment]
        assert not _cron_auth_expiry(_agent_job(), exc)

    def test_untagged_acp_error_is_not_auth_expiry(self) -> None:
        assert not _cron_auth_expiry(_agent_job(), AcpError("acp process died"))

    @pytest.mark.parametrize(
        "data",
        [
            "dispatch failure: io error: connection reset by peer",
            "getaddrinfo EAI_AGAIN bedrock-runtime.example",
        ],
    )
    def test_a_dropped_network_path_never_pauses(self, data: str) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
            _charge_failure(job, False, auth_expiry=_cron_auth_expiry(job, _raised(_frame(data))))
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD + 1
        assert job.auto_paused is False
        assert job.enabled is True

    @pytest.mark.parametrize(
        "data",
        [
            "InternalServerException: internal server error, please try again",
            "ThrottlingException: Too many requests",
        ],
    )
    def test_a_provider_answer_still_pauses(self, data: str) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            _charge_failure(job, False, auth_expiry=_cron_auth_expiry(job, _raised(_frame(data))))
        assert job.auto_paused is True

    def test_connection_wording_without_the_tag_is_not_exempt(self) -> None:
        assert not _cron_auth_expiry(_agent_job(), AcpError("connection refused"))
        assert not _cron_auth_expiry(_agent_job(), RuntimeError("connection refused"))

    def test_command_job_is_never_auth_expiry(self) -> None:
        assert not _cron_auth_expiry(_agent_job(command="echo hi"), _tagged("expired"))

    def test_script_job_is_never_auth_expiry(self) -> None:
        job = _agent_job(script="some_script.py:main")
        assert not _cron_auth_expiry(job, _tagged("Your session has expired."))


# record_failure(auth_expiry=True): counted, never pauses, backs off


class TestAuthExpiryFailureModel:
    def test_auth_expiry_counts_but_does_not_pause_at_the_limit(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD + 2):
            job.record_failure(auth_expiry=True)
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD + 2
        assert job.failure_recorded is True
        assert job.auto_paused is False
        assert job.enabled is True

    def test_ordinary_failures_still_pause_at_the_limit(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure()
        assert job.auto_paused is True
        assert job.enabled is False

    def test_expiry_text_in_last_error_without_the_flag_still_pauses(self) -> None:
        job = _agent_job()
        job.last_error = "The security token included in the request is expired"
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure()
        assert job.auto_paused is True

    def test_an_ordinary_failure_after_an_auth_streak_pauses(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure(auth_expiry=True)
        assert job.auto_paused is False
        job.record_failure()
        assert job.auto_paused is True

    def test_a_signed_out_job_backs_off_past_the_default_threshold(self) -> None:
        # The bounded retry rate: without it a signed-out every=60 job would
        # start a harness on every tick until someone signed in again.
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD - 1):
            job.record_failure(auth_expiry=True)
        job.last_run_ts = 1_000_000.0
        assert job.failure_backoff_until() is None
        job.record_failure(auth_expiry=True)
        until = job.last_run_ts + _NEVER_PAUSE_BACKOFF_BASE_SECS
        assert job.failure_backoff_until() == until
        assert not is_due(job, job.last_run_ts + 60)
        assert is_due(job, until)

    def test_a_low_limit_signed_out_job_backs_off_too(self) -> None:
        job = _agent_job(auto_pause_after_failures=1)
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            job.record_failure(auth_expiry=True)
        job.last_run_ts = 1_000_000.0
        assert job.enabled is True
        assert job.failure_backoff_until() == job.last_run_ts + _NEVER_PAUSE_BACKOFF_BASE_SECS

    def test_a_paused_job_reports_no_backoff(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD + 3):
            job.record_failure()
        job.last_run_ts = 1_000_000.0
        assert job.auto_paused is True
        assert job.failure_backoff_until() is None

    def test_success_after_an_auth_streak_resets_everything(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
            job.record_failure(auth_expiry=True)
        job.last_run_ts = 1_000_000.0
        job.record_success()
        assert job.consecutive_failures == 0
        assert job.failure_backoff_until() is None

    def test_charge_failure_forwards_the_flag(self) -> None:
        job = _agent_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            _charge_failure(job, False, auth_expiry=True)
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is False

    def test_a_hand_over_on_an_auth_expiry_does_not_pause(self) -> None:
        job = _agent_job()
        _charge_failure(job, True, auth_expiry=True)
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is False


class TestAuthExpiryAlertThreshold:
    """The "run at the pause limit is the last one" alert shortcut needs a pause.

    An auth-expiry failure never pauses the job, so from the pause limit on only
    ``alert_after_failures`` decides. A job that does pause keeps main's rule.
    """

    @pytest.mark.parametrize(
        ("alert_after", "streak", "auth_expiry", "due"),
        [
            # alert_after_failures above the pause limit (default 5)
            (20, _AUTO_PAUSE_THRESHOLD - 1, True, False),
            (20, _AUTO_PAUSE_THRESHOLD, True, False),
            (20, 19, True, False),
            (20, 20, True, True),
            (20, 21, True, True),
            # an ordinary failure at the limit pauses the job: alert as on main
            (20, _AUTO_PAUSE_THRESHOLD - 1, False, False),
            (20, _AUTO_PAUSE_THRESHOLD, False, True),
            # alert_after_failures at or below the limit: unchanged either way
            (1, 1, True, True),
            (3, 2, True, False),
            (3, 3, True, True),
            (3, 3, False, True),
        ],
    )
    def test_alert_due(self, alert_after: int, streak: int, auth_expiry: bool, due: bool) -> None:
        job = _agent_job(alert_after_failures=alert_after)
        assert job.auto_pause_limit() == _AUTO_PAUSE_THRESHOLD
        assert _failure_alert_due(job, streak, auth_expiry=auth_expiry) is due


# Through CronService: a signed-out job is never auto-paused


class TestAuthFailureNoPauseIntegration:
    @pytest.mark.asyncio
    async def test_auth_failures_do_not_auto_pause(self, tmp_path) -> None:
        async def fails_signed_out(j: CronJob) -> None:
            j.last_status = "error"
            j.last_error = "Your session has expired."
            j.record_failure(auth_expiry=True)
            raise RuntimeError("Your session has expired.")

        svc = CronService(base_dir=tmp_path, on_job=fails_signed_out)
        job = _service_job(svc)
        for _ in range(_AUTO_PAUSE_THRESHOLD + 1):
            await _run(svc, job.id)

        stored = _stored(tmp_path, job.id)
        assert stored.last_status == "error"
        assert stored.auto_paused is False
        assert stored.enabled is True
        assert stored.consecutive_failures == _AUTO_PAUSE_THRESHOLD + 1

    @pytest.mark.asyncio
    async def test_ordinary_failures_still_auto_pause(self, tmp_path) -> None:
        async def fails_normally(j: CronJob) -> None:
            j.last_status = "error"
            j.last_error = "command failed (exit_code=1)"
            j.record_failure()
            raise RuntimeError("command failed (exit_code=1)")

        svc = CronService(base_dir=tmp_path, on_job=fails_normally)
        job = _service_job(svc)
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            await _run(svc, job.id)

        stored = _stored(tmp_path, job.id)
        assert stored.auto_paused is True
        assert stored.enabled is False

    @pytest.mark.asyncio
    async def test_success_after_auth_failures_resets_the_counter(self, tmp_path) -> None:
        calls = 0

        async def signed_out_then_ok(j: CronJob) -> None:
            nonlocal calls
            calls += 1
            if calls <= 2:
                j.last_status = "error"
                j.last_error = "Your session has expired."
                j.record_failure(auth_expiry=True)
                raise RuntimeError("session expired")

        svc = CronService(base_dir=tmp_path, on_job=signed_out_then_ok)
        job = _service_job(svc)
        for _ in range(3):
            await _run(svc, job.id)

        stored = _stored(tmp_path, job.id)
        assert stored.last_status == "ok"
        assert stored.auto_paused is False
        assert stored.consecutive_failures == 0


def _gateway(monkeypatch, run):
    """A gateway whose cron pool runs *run(job_id)* in place of the sandboxed launch."""
    from cron_gateway_integration_helpers import _make_gw

    gw = _make_gw()
    gw._alert_cron_failure = AsyncMock()
    gw._deliver_script_result = AsyncMock()
    monkeypatch.setattr(gw_mod, "sel", MagicMock(name="sel"))
    monkeypatch.setattr(gw_mod, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False)))

    async def _pool(fn, handoff, job, runner, *args, timeout=None):
        return run(job.id)

    monkeypatch.setattr(gw_mod, "run_in_cron_pool", _pool)
    return gw


def _enoent(path: str) -> FileNotFoundError:
    return FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), path)


def _script_launch_fails_on(monkeypatch, tmp_path, named: str, *, removed: bool):
    """A cron-pool runner calling the real ``run_script_sandboxed``, whose launch fails on *named*.

    With *removed*, *named* is this gateway's interpreter, gone only while the worker runs:
    the gateway's except arm sees the real one again, so only the worker's verdict counts.
    """
    real = sys.executable

    def _no_spawn(*args, **kwargs):
        # The spawn wrapper's error once the file it names is gone.
        if removed:
            monkeypatch.setattr(sys, "executable", named)
        raise _enoent(named)

    def _run(job_id):
        try:
            return cron_script.run_script_sandboxed("monitor.py:run", job_id)
        finally:
            monkeypatch.setattr(sys, "executable", real)

    script = str(tmp_path / "monitor.py")
    monkeypatch.setattr(cron_script, "resolve_script_path", lambda spec, **kwargs: (script, "run"))
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, **kwargs: (list(argv), None))
    monkeypatch.setattr(cron_script, "popen_limited", _no_spawn)
    return _run


def _cold_shell_probe(monkeypatch, tmp_path) -> tuple[str, dict]:
    """A cold shell-probe cache whose probe launch fails on a removed interpreter.

    Returns the removed interpreter's path and a frozen clock the test moves.
    """
    gone = str(tmp_path / "0.15.0.4" / "bin" / "python3")
    clock = {"now": 1000.0}
    monkeypatch.setattr(cron_script, "_POSIX_STRICT_CACHE", {})
    monkeypatch.setattr(cron_script, "_BRACE_OFF_SHELLS", {})
    monkeypatch.setattr(cron_script, "_FAILED_ON_REMOVED_INSTALL", {}, raising=False)
    monkeypatch.setattr(cron_script.platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(cron_script.os.path, "isfile", lambda p: p == "/bin/sh")
    monkeypatch.setattr(cron_script, "_now", lambda: clock["now"])

    def _probe_launch(*args, **kwargs):
        # The spawn wrapper's error once an update removed this gateway's interpreter.
        raise _enoent(gone)

    monkeypatch.setattr(cron_script, "_run_sandboxed_once_more_after_a_config_save", _probe_launch)
    return gone, clock


def _close_like_the_service(job: CronJob) -> None:
    """What ``CronService`` does with a one-shot once its callback returns.

    ``_execute`` parks a one-shot whose run leaves it disabled, then
    ``_execute_with_timeout``'s finally auto-pauses a failed ``delete_after_run`` one.
    """
    if run_parks_one_shot(job):
        job.enabled = False
    auto_pause_failed_one_shot(job, job.last_status)


_POSIX_SPAWN = pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing")


class TestInstallRemovedNoPause:
    """Every run fails once an update removed the install the gateway runs from.

    Charged like an auth expiry: counted, never auto-paused, so a restart brings
    the job back. An agent job reads ``AcpInstallRemoved``'s tag; a script or
    command job reads its cron worker's verdict (``is_own_install_removed``) on its
    launch's ``FileNotFoundError``: a script's launch error comes back marked
    ``install_removed``, a command's result carries that key. A command job whose shell
    probe failed reads whether each of its launches failed on that interpreter.
    """

    @pytest.mark.asyncio
    async def test_an_agent_job_whose_start_finds_the_install_removed_is_not_paused(self):
        from cron_gateway_integration_helpers import (
            _make_gw_for_llm,
            _make_llm_job,
            _run_llm_callback,
        )

        gw = _make_gw_for_llm()
        job = _make_llm_job()

        async def _removed(*args, **kwargs):
            raise AcpInstallRemoved("/opt/kiro-crew/0.15.0.4/bin/python3")

        for _ in range(_AUTO_PAUSE_THRESHOLD):
            with pytest.raises(AcpInstallRemoved):
                await _run_llm_callback(gw, job, get_or_create_side_effect=_removed)
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is False
        assert job.enabled is True
        # A recurring job's run stays a failure of the job (its trace, a bound record).
        assert job.run_never_started is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("missing", "pauses"), [("interpreter", False), ("script", True)])
    async def test_a_script_job_whose_launch_finds_the_interpreter_removed_is_not_paused(
        self, monkeypatch, tmp_path, missing, pauses
    ):
        from cron_gateway_integration_helpers import _make_script_job

        removed = missing == "interpreter"
        if removed:
            named = str(tmp_path / "0.15.0.4" / "bin" / "python3")
        else:
            # The interpreter is still there: a missing file of the job's own is its failure.
            named = str(tmp_path / "missing.py")

        run = _script_launch_fails_on(monkeypatch, tmp_path, named, removed=removed)
        gw = _gateway(monkeypatch, run)
        job = _make_script_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            await gw._cron_run_script(job)
        assert job.last_status == "error"
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is pauses
        assert job.enabled is not pauses
        assert job.run_never_started is False
        # The launch error reaches the alert as it was raised: same type, same text.
        assert gw._alert_cron_failure.await_args.args[1] == f"FileNotFoundError: {_enoent(named)}"

    @pytest.mark.asyncio
    @pytest.mark.skipif(os.name == "nt", reason="POSIX spawn plumbing")
    async def test_a_command_job_whose_launch_finds_the_interpreter_removed_is_not_paused(
        self, monkeypatch, tmp_path, posix_test_shell
    ):
        from cron_gateway_integration_helpers import _make_command_job

        gone = str(tmp_path / "0.15.0.4" / "bin" / "python3")
        real = sys.executable

        def _no_spawn(*args, **kwargs):
            # The spawn wrapper's error once an update removed this gateway's interpreter.
            monkeypatch.setattr(sys, "executable", gone)
            raise _enoent(gone)

        def _run(job_id):
            try:
                return cron_script.run_command_sandboxed("echo hi", job_id=job_id)
            finally:
                monkeypatch.setattr(sys, "executable", real)

        monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: posix_test_shell)
        monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, **kwargs: (list(argv), None))
        monkeypatch.setattr(cron_script, "popen_limited", _no_spawn)
        gw = _gateway(monkeypatch, _run)
        job = _make_command_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            await gw._cron_run_command(job)
        assert job.last_status == "error"
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is False
        assert job.enabled is True
        assert job.run_never_started is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("removed", [True, False])
    async def test_a_command_job_whose_shell_probe_finds_the_interpreter_removed_is_not_paused(
        self, monkeypatch, tmp_path, removed
    ):
        """No command ran in this process before the removal, so each run probes the shell.

        The probe launches through the gateway's interpreter and fails on it; the run is
        refused for want of a shell. With the interpreter still there, the same refusal
        is a failure of the host's shells and pauses the job as before.
        """
        from cron_gateway_integration_helpers import _make_command_job

        gone, clock = _cold_shell_probe(monkeypatch, tmp_path)
        real = sys.executable

        def _run(job_id):
            if removed:
                monkeypatch.setattr(sys, "executable", gone)
            try:
                return cron_script.run_command_sandboxed("echo hi", job_id=job_id)
            finally:
                monkeypatch.setattr(sys, "executable", real)

        gw = _gateway(monkeypatch, _run)
        job = _make_command_job()
        for _ in range(_AUTO_PAUSE_THRESHOLD):
            await gw._cron_run_command(job)
            # Past the retry interval, so each run meets a new probe failure and counts.
            clock["now"] += cron_script._POSIX_STRICT_RETRY_SECS + 1.0
        assert job.last_status == "error"
        assert job.consecutive_failures == _AUTO_PAUSE_THRESHOLD
        assert job.auto_paused is not removed
        assert job.enabled is removed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("delete_after_run", [False, True])
    @pytest.mark.parametrize(
        "arm",
        [
            "agent",
            "agent-sequence",
            "script",
            pytest.param("command", marks=_POSIX_SPAWN),
            "command-probe",
        ],
    )
    async def test_a_one_shot_whose_launch_finds_the_install_removed_is_kept_for_the_restart(
        self, monkeypatch, tmp_path, request, arm, delete_after_run
    ):
        """Nothing started, so the one-shot is neither auto-paused nor parked, and it counts.

        The probe arm runs again inside the probe's retry interval, as the one-shot's retry
        does: that refusal is the counted failure's, so it is kept without a second charge.
        """
        from cron_gateway_integration_helpers import (
            _make_command_job,
            _make_gw_for_llm,
            _make_llm_job,
            _make_script_job,
            _run_llm_callback,
        )

        one_shot = {
            "schedule": CronSchedule(kind="at", at_ts=1000.0),
            "delete_after_run": delete_after_run,
        }
        gone = str(tmp_path / "0.15.0.4" / "bin" / "python3")
        real = sys.executable
        runs = 1
        if arm.startswith("agent"):
            gw = _make_gw_for_llm()
            job = _make_llm_job(
                agent_sequence=["alpha", "beta"] if arm == "agent-sequence" else [], **one_shot
            )

            async def _removed(*args, **kwargs):
                raise AcpInstallRemoved(gone)

            async def _run_once():
                with pytest.raises(AcpInstallRemoved):
                    await _run_llm_callback(gw, job, get_or_create_side_effect=_removed)
                # CronService._execute's arm for a callback that raised.
                job.last_status = "error"

        elif arm == "script":
            gw = _gateway(
                monkeypatch, _script_launch_fails_on(monkeypatch, tmp_path, gone, removed=True)
            )
            job = _make_script_job(**one_shot)

            async def _run_once():
                await gw._cron_run_script(job)

        else:
            if arm == "command":

                def _no_spawn(*args, **kwargs):
                    # The spawn wrapper's error once an update removed this gateway's interpreter.
                    monkeypatch.setattr(sys, "executable", gone)
                    raise _enoent(gone)

                shell = request.getfixturevalue("posix_test_shell")
                monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: shell)
                monkeypatch.setattr(
                    cron_script, "wrap_argv", lambda argv, **kwargs: (list(argv), None)
                )
                monkeypatch.setattr(cron_script, "popen_limited", _no_spawn)
            else:
                gone, clock = _cold_shell_probe(monkeypatch, tmp_path)
                runs = 2

            def _run(job_id):
                if arm == "command-probe":
                    monkeypatch.setattr(sys, "executable", gone)
                try:
                    return cron_script.run_command_sandboxed("echo hi", job_id=job_id)
                finally:
                    monkeypatch.setattr(sys, "executable", real)

            gw = _gateway(monkeypatch, _run)
            job = _make_command_job(**one_shot)

            async def _run_once():
                await gw._cron_run_command(job)

        for attempt in range(runs):
            if attempt:
                # As CronService._execute starts a run; the retry lands inside the interval.
                job.last_status, job.run_never_started = None, False
                clock["now"] += 60.0
            await _run_once()
            _close_like_the_service(job)
            assert job.last_status == "error"
            assert job.enabled is True
            assert job.auto_paused is False
            assert job.consecutive_failures == 1

    def test_a_refusal_from_a_probe_that_failed_before_the_removal_is_not_tagged(
        self, monkeypatch, tmp_path
    ):
        """The probe timed out while the interpreter was still there, then an update removed
        it: another job's refusal answered from that failure inside the retry interval is a
        failure of the host's shells, so it is not tagged and counts toward the pause limit."""
        gone, clock = _cold_shell_probe(monkeypatch, tmp_path)

        def _timed_out(argv, *args, **kwargs):
            raise subprocess.TimeoutExpired(argv, 5)

        monkeypatch.setattr(cron_script, "_run_sandboxed_once_more_after_a_config_save", _timed_out)

        probed = cron_script.run_command_sandboxed("echo hi", job_id="a")
        monkeypatch.setattr(sys, "executable", gone)
        clock["now"] += 60.0
        other = cron_script.run_command_sandboxed("echo hi", job_id="b")

        assert probed["status"] == "error"
        assert "install_removed" not in probed
        assert other["status"] == "error"
        assert "shell_refusal_cached" not in other
        assert "install_removed" not in other

    def test_a_probe_the_sandbox_refused_is_not_tagged_while_the_interpreter_is_gone(
        self, monkeypatch, tmp_path
    ):
        """The interpreter is gone, but the probe never reached it: ``wrap_argv`` refused it
        for want of a sandbox. Restoring the interpreter would not lift that refusal, so
        neither the run that probed nor a later one answered from its failure is tagged."""
        from kiro_crew.sandbox_unavailable import SandboxUnavailableError

        gone, clock = _cold_shell_probe(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "executable", gone)

        def _no_sandbox(*args, **kwargs):
            raise SandboxUnavailableError("no sandbox backend", "no_backend", "none")

        monkeypatch.setattr(
            cron_script, "_run_sandboxed_once_more_after_a_config_save", _no_sandbox
        )

        probed = cron_script.run_command_sandboxed("echo hi", job_id="a")
        clock["now"] += 60.0
        other = cron_script.run_command_sandboxed("echo hi", job_id="b")

        assert probed["status"] == "error"
        assert "install_removed" not in probed
        assert other["status"] == "error"
        assert "install_removed" not in other

    def test_a_refusal_answered_from_a_believed_probe_failure_carries_the_tag(
        self, monkeypatch, tmp_path
    ):
        """The run that probed, another job's run inside the retry interval, and the first
        job's own repeat all carry it; the repeat is still marked as already counted."""
        gone, clock = _cold_shell_probe(monkeypatch, tmp_path)
        monkeypatch.setattr(sys, "executable", gone)

        probed = cron_script.run_command_sandboxed("echo hi", job_id="a")
        clock["now"] += 60.0
        other = cron_script.run_command_sandboxed("echo hi", job_id="b")
        repeat = cron_script.run_command_sandboxed("echo hi", job_id="a")

        assert probed.get("install_removed") is True
        assert "shell_refusal_cached" not in probed
        assert other.get("install_removed") is True
        assert "shell_refusal_cached" not in other
        assert repeat.get("install_removed") is True
        assert repeat.get("shell_refusal_cached") is True
