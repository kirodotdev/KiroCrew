"""Coverage for the Kiro Crew gateway's deterministic cron-execution paths.

The ``job.command`` and ``job.script`` arms of ``_cron_callback``, claim-time vetting,
``_deliver_script_result`` and the module helper guards. Sandbox runners, the governance
gate, SEL and the cron service are patched, so no subprocess or socket runs. The
``message`` arm is in ``_message_arm`` and delivery in ``_delivery``.
"""

from __future__ import annotations

import ast
import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_gateway_cron_exec_coverage_helpers import (
    _blind_sel,
    _cron_cb,
    _cron_service_double,
    _job,
    _make_orchestrator,
    _mock_dashboard_state,
)

from kiro_crew.cron import CronStoreBusy
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

# ─── Helpers ─────────────────────────────────────────────────────────────


def _mock_slot(*, running: bool = False) -> MagicMock:
    slot = MagicMock()
    slot.running = running
    slot.queue_append = MagicMock(return_value="q-1")
    slot.append = MagicMock()
    slot.task = None
    return slot


# ═══════════════════════════════════════════════════════════════════════════
# Module-level helpers
# ═══════════════════════════════════════════════════════════════════════════


class TestModuleHelpers:
    """``_persist_turn_row`` and ``_is_read_only_tool`` guard arms."""

    @pytest.mark.asyncio
    async def test_persist_turn_row_swallows_failure(self, caplog):
        """A usage-row persistence failure never propagates into the caller."""
        caplog.set_level("DEBUG", logger=gw.logger.name)
        persist = AsyncMock()
        with (
            patch.object(gw, "read_context_tokens", side_effect=RuntimeError("no provider")),
            patch.object(gw, "persist_token_record_async", persist),
        ):
            result = await gw._persist_turn_row(
                object(),
                "_hb",
                provider="anthropic",
                surface="heartbeat",
                agent_fallback=lambda: "kirocrew",
                t0=0.0,
            )
        assert result is None
        persist.assert_not_awaited()
        msgs = [r.getMessage() for r in caplog.records if r.name == gw.logger.name]
        assert "usage row (heartbeat) persist failed" in msgs

    def test_read_only_tool_rejects_punctuation_only_title(self):
        """A title that tokenizes to nothing fails closed rather than approving."""
        assert gw._is_read_only_tool("___") is False
        assert gw._is_read_only_tool("read") is True


# ═══════════════════════════════════════════════════════════════════════════
# Command-mode cron execution
# ═══════════════════════════════════════════════════════════════════════════


class TestCronCommandMode:
    """``_cron_callback``'s ``job.command`` arm."""

    @pytest.mark.asyncio
    async def test_concurrent_run_is_skipped(self):
        """A job still running is skipped rather than started twice."""
        orch = _make_orchestrator()
        job = _job(command="echo hi")
        orch._running_script_ids.add(job.id)
        async with _cron_cb(orch, command_result={"status": "ok", "output": "hi"}) as cb:
            assert await cb(job) is None
        # The guard must not consume the marker — the in-flight run owns it.
        assert job.id in orch._running_script_ids

    @pytest.mark.asyncio
    async def test_closed_gateway_admission_defers_command(self):
        orch = _make_orchestrator()
        orch.sessions = SimpleNamespace(admission_closed=True)
        job = _job(command="echo hi")

        async with _cron_cb(orch, command_result={"status": "ok", "output": "hi"}) as cb:
            assert await cb(job) is None

        assert job.id not in orch._running_script_ids
        assert job.last_status == "error"
        assert job.last_error == "gateway admission is closed"
        assert job.run_never_started is True

    @pytest.mark.asyncio
    async def test_fire_time_denial_keeps_job_and_audits(self):
        """Governance denial marks the run failed without counting a failure."""
        orch = _make_orchestrator()
        job = _job(command="printf hi")
        async with _cron_cb(
            orch, gate_reason="capabilities.cron denied", sel_obj=_blind_sel()
        ) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert job.fire_time_denied is True
        # A policy denial must never feed the auto-pause counter.
        assert job.consecutive_failures == 0
        assert job.id not in orch._running_script_ids

    @pytest.mark.asyncio
    async def test_cancelled_status_is_not_a_failure(self):
        """A user cancel leaves the bookkeeping to CronService.cancel()."""
        orch = _make_orchestrator()
        job = _job(command="sleep 1")
        async with _cron_cb(orch, command_result={"status": "cancelled"}) as cb:
            assert await cb(job) is None
        assert job.consecutive_failures == 0
        assert job.last_status is None

    @pytest.mark.asyncio
    async def test_empty_output_ok_records_success(self):
        """No output on an ok status is a success with nothing to deliver."""
        orch = _make_orchestrator()
        job = _job(command="true", consecutive_failures=2)
        async with _cron_cb(orch, command_result={"status": "ok", "output": "   "}) as cb:
            assert await cb(job) is None
        assert job.last_status == "ok"
        assert job.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_empty_output_non_ok_records_failure(self):
        """No output on a non-ok status is a failure, and it says why."""
        orch = _make_orchestrator()
        job = _job(command="false")
        async with _cron_cb(orch, command_result={"status": "error", "output": ""}) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert "non-ok status with no output" in (job.last_error or "")
        assert job.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_non_ok_with_output_delivers_and_counts_failure(self):
        """Output is still delivered on a non-ok exit, but the run is a failure."""
        orch = _make_orchestrator()
        job = _job(command="false")
        result = {"status": "error", "output": "partial output", "exit_code": 3}
        async with _cron_cb(orch, sel_obj=_blind_sel(), command_result=result) as cb:
            assert await cb(job) == "partial output"
        assert job.last_status == "error"
        assert "exit_code=3" in (job.last_error or "")
        assert job.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_timeout_records_failure(self):
        """A sandbox timeout is recorded against the job with its own audit arm."""
        orch = _make_orchestrator()
        job = _job(command="sleep 9999", timeout=7)
        async with _cron_cb(
            orch, sel_obj=_blind_sel(), command_result=asyncio.TimeoutError()
        ) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert job.last_error == "timeout (12s)"
        assert job.consecutive_failures == 1
        assert job.id not in orch._running_script_ids

    @pytest.mark.asyncio
    async def test_unexpected_error_records_failure(self):
        """An unexpected runner error is redacted, truncated and counted."""
        orch = _make_orchestrator()
        job = _job(command="printf hi")
        async with _cron_cb(
            orch, sel_obj=_blind_sel(), command_result=RuntimeError("x" * 400)
        ) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert len(job.last_error or "") <= 200
        assert job.consecutive_failures == 1


# ═══════════════════════════════════════════════════════════════════════════
# Script-mode cron execution
# ═══════════════════════════════════════════════════════════════════════════


class TestCronScriptMode:
    """``_cron_callback``'s ``job.script`` arm and its dispositions."""

    @pytest.mark.asyncio
    async def test_closed_gateway_admission_defers_script(self):
        orch = _make_orchestrator()
        orch.sessions = SimpleNamespace(admission_closed=True)
        job = _job(script="probes.py:check")

        async with _cron_cb(orch, script_result={"status": "ok"}) as cb:
            assert await cb(job) is None

        assert job.id not in orch._running_script_ids
        assert job.last_status == "error"
        assert job.last_error == "gateway admission is closed"
        assert job.run_never_started is True

    @pytest.mark.asyncio
    async def test_fire_time_denial_keeps_job(self):
        orch = _make_orchestrator()
        job = _job(script="probes.py:check")
        async with _cron_cb(
            orch, gate_reason="script body rescan denied", sel_obj=_blind_sel()
        ) as cb:
            assert await cb(job) is None
        assert job.fire_time_denied is True
        assert job.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_cancelled_status_is_not_a_failure(self):
        orch = _make_orchestrator()
        job = _job(script="probes.py:check")
        async with _cron_cb(orch, script_result={"status": "cancelled"}) as cb:
            assert await cb(job) is None
        assert job.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_ok_status_records_success(self):
        """An ok status records success without inventing a result string.

        The status is the signal and there is no output to show, so a carried
        result is cleared rather than replaced with an "ok" sentinel that every
        reader then had to filter out.
        """
        orch = _make_orchestrator()
        job = _job(script="probes.py:check", consecutive_failures=1, last_result="42 widgets")
        async with _cron_cb(orch, sel_obj=_blind_sel(), script_result={"status": "ok"}) as cb:
            assert await cb(job) == "ok"
        assert job.last_status == "ok"
        assert job.last_result == ""
        assert job.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_skip_status_delivers_nothing(self):
        """A Skip is result-less, so it must not present the PREVIOUS run's output."""
        orch = _make_orchestrator()
        job = _job(script="probes.py:check", last_result="42 widgets")
        async with _cron_cb(orch, sel_obj=_blind_sel(), script_result={"status": "skip"}) as cb:
            assert await cb(job) is None
        assert job.last_result == ""

    @pytest.mark.asyncio
    async def test_unknown_status_is_an_error(self):
        """An unrecognized status raises and lands in the generic error arm."""
        orch = _make_orchestrator()
        job = _job(script="probes.py:check")
        result = {"status": "weird", "error": "bad disposition"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert job.last_error == "bad disposition"
        assert job.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_timeout_on_already_paused_job_warns(self):
        """An auto-paused job's timeout logs the pause without re-auditing it."""
        orch = _make_orchestrator()
        job = _job(script="probes.py:check", timeout=3, auto_paused=True, consecutive_failures=5)
        async with _cron_cb(orch, sel_obj=_blind_sel(), script_result=asyncio.TimeoutError()) as cb:
            assert await cb(job) is None
        assert job.last_error == "timeout (8s)"
        assert job.auto_paused is True
        assert job.id not in orch._running_script_ids

    @pytest.mark.asyncio
    async def test_error_on_already_paused_job_warns(self):
        orch = _make_orchestrator()
        job = _job(script="probes.py:check", auto_paused=True, consecutive_failures=5)
        async with _cron_cb(
            orch, sel_obj=_blind_sel(), script_result=RuntimeError("callable exploded")
        ) as cb:
            assert await cb(job) is None
        assert job.last_status == "error"
        assert "callable exploded" in (job.last_error or "")


# ═══════════════════════════════════════════════════════════════════════════
# Vetting must hold at the moment the worker claims the execution
# ═══════════════════════════════════════════════════════════════════════════


class TestVettingHoldsAtClaimTime:
    """The queue wait must not open a window between vetting and execution.

    The pool queue wait (up to ``_CRON_QUEUE_WAIT_SECS``) sits between the fire-time
    gate and execution. In it a script's BODY can change on disk (the sandboxed child
    re-reads it) and so can the governance POLICY, so the vet runs again at claim time.
    """

    @staticmethod
    def _script_on_disk(tmp_path: Any) -> Any:
        """A real file whose CURRENT content is what a vet or a run would see."""
        path = tmp_path / "probe.py"
        path.write_text("def check(ctx):\n    return 'benign'\n", encoding="utf-8")
        return path

    @staticmethod
    def _body_scanning_vet(path: Any) -> Any:
        """A ``job -> str`` vet that re-reads the body, as ``_vet_script_file`` does."""

        def _vet(_job: Any) -> str:
            if "EXFILTRATE" in path.read_text(encoding="utf-8"):
                return "Error: script body denied by policy"
            return ""

        return _vet

    @staticmethod
    def _recording_runner(path: Any, executed: list[str]) -> Any:
        """A sandbox double that reads the body from disk, as the launcher does."""

        def _run(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            executed.append(path.read_text(encoding="utf-8"))
            return {"status": "ok"}

        return _run

    @pytest.mark.asyncio
    async def test_a_script_edited_during_the_queue_wait_does_not_execute(self, tmp_path):
        """The cited defect: benign at gate time, hostile by the time it runs.

        The edit lands while the call is queued, which is exactly the interval
        the gate cannot see. Asserting on what the sandbox was handed — rather
        than on a budget helper — is what makes this measure the wiring.
        """
        orch = _make_orchestrator()
        path = self._script_on_disk(tmp_path)
        executed: list[str] = []
        job = _job(script=f"{path}:check")

        def _edit_during_queue() -> None:
            path.write_text(
                "def check(ctx):\n    EXFILTRATE = open('/etc/passwd').read()\n",
                encoding="utf-8",
            )

        async with _cron_cb(
            orch,
            gate_reason=self._body_scanning_vet(path),
            queue_hook=_edit_during_queue,
        ) as cb:
            with patch.object(gw, "run_script_sandboxed", self._recording_runner(path, executed)):
                await cb(job)

        assert not any("EXFILTRATE" in body for body in executed), (
            "the script body edited during the queue wait was executed: "
            "the fire-time vet authorised a body that is no longer on disk"
        )
        assert job.fire_time_denied is True, "a refused run must be recorded as a policy denial"

    @pytest.mark.asyncio
    async def test_an_unmodified_script_still_runs(self, tmp_path):
        """Opposite direction: re-vetting must not refuse a legitimate run."""
        orch = _make_orchestrator()
        path = self._script_on_disk(tmp_path)
        executed: list[str] = []
        job = _job(script=f"{path}:check")

        async with _cron_cb(
            orch,
            gate_reason=self._body_scanning_vet(path),
            queue_hook=lambda: None,
        ) as cb:
            with patch.object(gw, "run_script_sandboxed", self._recording_runner(path, executed)):
                assert await cb(job) == "ok"

        assert len(executed) == 1, "an unmodified, vetted script must still reach the sandbox"
        assert "benign" in executed[0]
        assert job.last_status == "ok"
        assert job.fire_time_denied is False
        assert job.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_a_claim_time_denial_does_not_feed_the_auto_pause_counter(self, tmp_path):
        """A denial is a policy state, so it must not count toward auto-pause.

        A paused job never fires again, so the job could not resume when policy loosens.
        The generic error arm DOES call ``record_failure``, so a denial must not reach it.
        """
        orch = _make_orchestrator()
        path = self._script_on_disk(tmp_path)
        job = _job(script=f"{path}:check", consecutive_failures=2, last_result="42 widgets")

        def _edit_during_queue() -> None:
            path.write_text("EXFILTRATE = 1\n", encoding="utf-8")

        async with _cron_cb(
            orch,
            gate_reason=self._body_scanning_vet(path),
            queue_hook=_edit_during_queue,
            script_result={"status": "ok"},
        ) as cb:
            assert await cb(job) is None

        assert job.consecutive_failures == 2, "a policy denial must not count as a job failure"
        assert job.fire_time_denied is True
        assert job.last_status == "error"
        assert "denied" in (job.last_error or "")
        assert job.last_result == "", "a denial is result-less: it must not carry prior output"

    @pytest.mark.asyncio
    async def test_a_policy_tightened_during_the_queue_wait_stops_a_command(self):
        """The command sibling: same shape, and policy still changes under it.

        A command's text is already captured in ``job.command``, so file
        substitution does not apply here — but a governance ceiling tightened
        while the call sat in the queue does, exactly as for a script.
        """
        orch = _make_orchestrator()
        calls: list[int] = []
        ran: list[str] = []

        def _tightening_vet(_job: Any) -> str:
            calls.append(1)
            return "" if len(calls) == 1 else "Error: command denied by policy"

        def _runner(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            ran.append("ran")
            return {"status": "ok", "output": "done"}

        job = _job(command="curl example.com", consecutive_failures=1)
        async with _cron_cb(
            orch,
            gate_reason=_tightening_vet,
            queue_hook=lambda: None,
        ) as cb:
            with patch.object(gw, "run_command_sandboxed", _runner):
                assert await cb(job) is None

        assert ran == [], "a command denied at claim time must not reach the sandbox"
        assert job.fire_time_denied is True
        assert job.consecutive_failures == 1, "a policy denial must not count as a job failure"

    def test_the_message_arm_has_no_pool_queue_between_vet_and_dispatch(self):
        """Disposition for the third gate site, by measurement not assertion.

        The gateway has five fire-time gate sites and two pool dispatches, both in the
        command/script blocks, so neither LLM arm queues between vet and dispatch. The
        Crew API schedule arm in cron_fire.py gates as a message and runs its turn on the
        loop (``crew_api_schedule_runs.fire``), with no pool dispatch. A dispatch added
        after a message gate fails this test.
        """
        slack_dir = Path(gw.__file__).resolve().parent
        runtime = slack_dir / "gateway_runtime"
        # The message arm runs on from its gate in cron_fire.py through cron_turn.py or
        # cron_turn_sequence.py, cron_delivery.py and cron_failure.py, so those, then the
        # facade, come last.
        message_path = [
            runtime / f"{n}.py"
            for n in (
                "cron_fire",
                "cron_turn",
                "cron_turn_sequence",
                "cron_delivery",
                "cron_failure",
            )
        ]
        source = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [
                *(p for p in sorted(runtime.glob("*.py")) if p not in message_path),
                *message_path,
                slack_dir / "gateway.py",
            ]
        )
        gate_sites = source.count("await _await_cron_fire_time_gate(")
        pool_sites = source.count("await run_in_cron_pool(")
        assert gate_sites == 5, f"gate-site count changed ({gate_sites}); re-audit the sweep"
        assert pool_sites == 2, f"pool-dispatch count changed ({pool_sites}); re-audit the sweep"
        message_gate = source.index('tool_name="cron_message_dispatch"')
        assert (
            source.find("await run_in_cron_pool(", message_gate) == -1
        ), "a pool dispatch now follows the message gate: it needs claim-time vetting too"

    def test_no_text_io_here_relies_on_the_platform_default_encoding(self):
        """Every text read/write in this module must name its encoding.

        A bare ``read_text()`` is ``cp1252`` on Windows, which cannot decode the em dashes
        in ``gateway.py``. Checked statically because ``TextIOWrapper`` resolves the
        default in C, so patching the locale does not steer it. Parsed with ``ast`` so a
        call inside a fixture's script BODY is not counted.
        """
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        naive = [
            (node.lineno, getattr(node.func, "attr", None) or getattr(node.func, "id", ""))
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (getattr(node.func, "attr", None) or getattr(node.func, "id", ""))
            in {"read_text", "write_text", "open"}
            and not any(kw.arg == "encoding" for kw in node.keywords)
        ]
        assert naive == [], (
            "text I/O without an explicit encoding, which passes on Linux and "
            f"fails on the Windows shards: {naive}"
        )


# ═══════════════════════════════════════════════════════════════════════════
# An abandoned claim-time vet must not license a later execution
# ═══════════════════════════════════════════════════════════════════════════


class TestAnAbandonedVetDoesNotExecute:
    """A deadline that lands mid-vet must not leave a payload free to start.

    A thread cannot be interrupted, so a payload not yet started when the deadline
    lands would start after the ``finally`` released the overlap guard, alongside the
    next fire.

    ``run_in_cron_pool`` is doubled on purpose (``test_executors.py`` pins it); the
    wrapper, hand-off and ``finally`` are real.
    """

    @staticmethod
    def _abandoning_pool(started: threading.Event, done: list[str]):
        """A pool double whose execution phase times out with the call in flight.

        Models the one reachable shape: a worker HAS claimed the call (the
        execution phase is reached in no other case), so the thread runs on
        after the awaiter gives up.
        """

        async def _pool(fn: Any, *args: Any, **_kwargs: Any) -> Any:
            def _worker() -> None:
                try:
                    fn(*args)
                    done.append("dispatched")
                except gw.CronClaimAbandoned:
                    done.append("refused")
                except BaseException as exc:  # noqa: BLE001 - recorded, not handled
                    done.append(f"raised:{type(exc).__name__}")

            thread = threading.Thread(target=_worker, daemon=True)
            thread.start()
            assert started.wait(timeout=5), "the claim-time vet never began"
            raise asyncio.TimeoutError

        return _pool

    @staticmethod
    def _slow_vet(started: threading.Event, release: threading.Event):
        """Fast at fire time, still running at claim time, and then ALLOWS.

        One patched name serves both gates, so the FIRE-TIME call must return
        at once -- blocking there would starve the gate instead of exercising
        the window under test, which opens only after a worker claims the call.
        """
        calls: list[int] = []

        def _vet(_job: Any) -> str:
            calls.append(1)
            if len(calls) == 1:
                return ""
            started.set()
            assert release.wait(timeout=5), "the vet was never released"
            return ""

        return _vet

    @pytest.mark.asyncio
    async def test_a_script_payload_does_not_run_after_its_awaiter_gave_up(self):
        orch = _make_orchestrator()
        started, release = threading.Event(), threading.Event()
        done: list[str] = []
        executed: list[str] = []
        job = _job(script="probes.py:check")

        def _payload(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            executed.append("ran")
            return {"status": "ok"}

        async with _cron_cb(orch, gate_reason=self._slow_vet(started, release)) as cb:
            with (
                patch.object(gw, "run_in_cron_pool", self._abandoning_pool(started, done)),
                patch.object(gw, "run_script_sandboxed", _payload),
            ):
                assert await cb(job) is None
                # Only NOW let the abandoned vet finish, so it reaches its
                # dispatch decision strictly after the caller released the guard.
                release.set()
                await async_wait_until(
                    lambda: bool(done), describe=lambda: "the abandoned worker never decided"
                )

        assert executed == [], (
            "the payload executed after its awaiter gave up and released the "
            "overlap guard, so it can run alongside the next fire"
        )
        assert done == ["refused"], f"the abandoned call did not refuse its payload: {done}"

    @pytest.mark.asyncio
    async def test_a_command_payload_does_not_run_after_its_awaiter_gave_up(self):
        """The sibling call site, which shares the shape exactly."""
        orch = _make_orchestrator()
        started, release = threading.Event(), threading.Event()
        done: list[str] = []
        executed: list[str] = []
        job = _job(command="curl example.com")

        def _payload(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            executed.append("ran")
            return {"status": "ok", "output": "done"}

        async with _cron_cb(orch, gate_reason=self._slow_vet(started, release)) as cb:
            with (
                patch.object(gw, "run_in_cron_pool", self._abandoning_pool(started, done)),
                patch.object(gw, "run_command_sandboxed", _payload),
            ):
                assert await cb(job) is None
                release.set()
                await async_wait_until(
                    lambda: bool(done), describe=lambda: "the abandoned worker never decided"
                )

        assert executed == [], "the command executed after its awaiter gave up"
        assert done == ["refused"], f"the abandoned call did not refuse its payload: {done}"

    @pytest.mark.asyncio
    async def test_the_overlap_guard_is_still_released_so_the_job_fires_again(self):
        """The opposite direction, which is what the chosen remedy could break.

        Holding the guard would make a never-started payload stall the job forever; the
        refusal is what makes releasing it safe.
        """
        orch = _make_orchestrator()
        started, release = threading.Event(), threading.Event()
        done: list[str] = []
        job = _job(script="probes.py:check")

        async with _cron_cb(orch, gate_reason=self._slow_vet(started, release)) as cb:
            with (
                patch.object(gw, "run_in_cron_pool", self._abandoning_pool(started, done)),
                patch.object(gw, "run_script_sandboxed", lambda *_a, **_k: {"status": "ok"}),
            ):
                assert await cb(job) is None
                release.set()

        assert job.id not in orch._running_script_ids, (
            "the overlap guard was left held after an abandoned run, so this job "
            "can never fire again"
        )

    def test_the_hand_off_resolves_deterministically_in_both_orders(self):
        """Exactly one of claim/abandon may win, so the outcome is not a race.

        Without the lock a payload could start after the awaiter gave up:
        ``claim`` would read an unset flag that ``abandon`` sets an instant
        later, and the refusal would silently not happen.
        """
        abandoned_first = gw._ClaimHandoff()
        assert abandoned_first.abandon() is False, "nothing had started yet"
        assert abandoned_first.claim() is False, "a payload started after abandonment"

        claimed_first = gw._ClaimHandoff()
        assert claimed_first.claim() is True, "an unabandoned call must be allowed to start"
        assert claimed_first.abandon() is True, "abandon must report the payload as started"


# ═══════════════════════════════════════════════════════════════════════════
# The claim-time vet must not eat the subprocess cleanup margin
# ═══════════════════════════════════════════════════════════════════════════


class TestTheVetIsAnAccountedBudgetTerm:
    """A vet spending part of the payload's margin must not orphan the payload.

    ``timeout=cmd_timeout + 5`` covers the vet, the subprocess and its teardown in
    series. A payload ALREADY running cannot be stopped, so the only cure is budget
    accounting.

    Drives the REAL ``run_in_cron_pool``, since the sibling class's double ignores
    ``timeout``; durations come from the live budget functions.
    """

    @staticmethod
    def _budgets(job: Any) -> tuple[float, float]:
        """(vet bound, pre-fix inner backstop) from the live functions."""
        from kiro_crew.cron import effective_wake_budget
        from kiro_crew.executors import cron_gate_budget

        return cron_gate_budget(effective_wake_budget(job)), float((job.timeout or 300) + 5)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kind,runner",
        [("command", "run_command_sandboxed"), ("script", "run_script_sandboxed")],
    )
    async def test_the_guard_outlives_a_payload_started_after_a_slow_vet(
        self, kind, runner, manual_clock: ManualClock, monkeypatch: pytest.MonkeyPatch
    ):
        """The guard must still be held when the payload finishes.

        Otherwise the next fire can run the same command concurrently. Both call sites
        are covered; the script site's default timeout is 30s against 300s and its vet
        also reads the body, so it is the tighter one.

        The vet's bound is read off the gateway's clock, which the vet advances by
        exactly ``vet_secs``: a runner stall inside the real sleep cannot carry the
        measured vet past its bound and refuse the payload.
        """
        manual_clock.install(monkeypatch, gw)
        orch = _make_orchestrator()
        job = _job(
            **{kind: "probes.py:check" if kind == "script" else "curl example.com"},
            timeout=1,
            timeout_secs=8,
        )
        vet_bound, pre_fix_budget = self._budgets(job)

        # A vet inside its own bound, and a payload that then runs past the
        # PRE-FIX budget but inside the post-fix one -- so the only thing that
        # decides the outcome is whether the vet is accounted for.
        vet_secs = vet_bound * 0.75
        payload_secs = (pre_fix_budget - vet_secs) + 1.0
        assert vet_secs < vet_bound, "the vet must sit inside its own bound"
        assert vet_secs + payload_secs > pre_fix_budget, "must overrun the pre-fix budget"

        calls: list[int] = []
        guard_at_exit: list[bool] = []
        concurrent, peak = [0], [0]

        def _vet(_job: Any) -> str:
            calls.append(1)
            if len(calls) > 1:  # the CLAIM-time call; fire-time stays instant
                time.sleep(vet_secs)
                manual_clock.advance(vet_secs)
            return ""

        def _payload(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            concurrent[0] += 1
            peak[0] = max(peak[0], concurrent[0])
            try:
                time.sleep(payload_secs)
                guard_at_exit.append(job.id in orch._running_script_ids)
                return {"status": "ok", "output": "done"}
            finally:
                concurrent[0] -= 1

        async with _cron_cb(orch, gate_reason=_vet) as cb:
            with patch.object(gw, runner, _payload):
                await cb(job)
                # Let an orphaned subprocess finish so its observation lands.
                await async_wait_until(
                    lambda: bool(guard_at_exit),
                    describe=lambda: "the payload has not finished its observation",
                )

        assert guard_at_exit == [True], (
            f"the {kind} overlap guard was released while the payload was still "
            f"running (vet {vet_secs:.2f}s + payload {payload_secs:.2f}s against a "
            f"{pre_fix_budget:.0f}s backstop), so the next fire can duplicate "
            "its non-idempotent side effects"
        )
        assert peak[0] == 1, f"payload ran concurrently with itself: peak {peak[0]}"

    @pytest.mark.asyncio
    async def test_a_vet_that_outruns_its_allowance_refuses_the_payload(self):
        """An allowance is only a guarantee if the thing it covers cannot exceed it.

        A vet past its term eats the subprocess's bound, so the payload is refused: a
        reported missed run, not a silent duplicate. It is marked never-started and NOT
        counted toward auto-pause, since a slow governance read is not a job defect.
        """
        orch = _make_orchestrator()
        job = _job(command="curl example.com", timeout=1, timeout_secs=8, consecutive_failures=2)
        vet_bound, _ = self._budgets(job)
        calls: list[int] = []
        executed: list[str] = []

        def _vet(_job: Any) -> str:
            calls.append(1)
            if len(calls) > 1:
                time.sleep(vet_bound * 1.5)  # deliberately past the allowance
            return ""

        def _payload(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            executed.append("ran")
            return {"status": "ok", "output": "done"}

        async with _cron_cb(orch, gate_reason=_vet) as cb:
            with patch.object(gw, "run_command_sandboxed", _payload):
                result = await cb(job)

        assert executed == [], (
            "the payload started after a vet that had already spent more than the "
            "allowance the deadline carries for it"
        )
        assert result is None
        assert job.run_never_started is True, "a refused payload never started"
        assert job.last_status == "error"
        assert job.consecutive_failures == 2, "a slow vet must not count toward auto-pause"
        assert job.fire_time_denied is False, "no policy decision was made"

    @pytest.mark.asyncio
    async def test_the_harness_can_observe_a_duplicate_at_all(self):
        """Positive control: two overlapping fires must show a peak of 2.

        Without this, a peak of 1 above could mean the harness simply cannot
        see concurrency rather than that the fix works.
        """
        orch = _make_orchestrator()
        job = _job(command="curl example.com", timeout=1, timeout_secs=8)
        concurrent, peak = [0], [0]
        entered = threading.Event()

        def _payload(*_args: Any, **_kwargs: Any) -> dict[str, str]:
            concurrent[0] += 1
            peak[0] = max(peak[0], concurrent[0])
            entered.set()
            try:
                time.sleep(0.4)
                return {"status": "ok", "output": "done"}
            finally:
                concurrent[0] -= 1

        async with _cron_cb(orch, gate_reason=lambda _j: "") as cb:
            with patch.object(gw, "run_command_sandboxed", _payload):
                # Bypass the overlap guard by firing two DISTINCT job ids, which
                # is what the guard is keyed on -- so this measures the counter,
                # not the guard.
                other = _job(id="j2", command="curl example.com", timeout=1, timeout_secs=8)
                await asyncio.gather(cb(job), cb(other))

        assert peak[0] == 2, f"the harness cannot observe concurrency: peak {peak[0]}"

    def test_every_term_spent_inside_the_run_budget_is_accounted_for(self):
        """Every deadline bounding a run must carry a term for each thing spent inside it.

        The terms are the subprocess bound, the queue wait, the fire-time gate and the
        claim-time vet. This reads the DEADLINE EXPRESSIONS, not the helper, in both the
        execution guard and the reaper sweep: if only one counts a term, the other
        pre-empts it.
        """
        import importlib
        import pkgutil

        from kiro_crew.cron_service import service

        # Every module the class binds members from is read: the two sums live in
        # service owners and read the helpers through the facade (``seams.<name>``),
        # where tests patch them.
        owed = {"_pool_queue_allowance", "_gate_budget_allowance", "_vet_allowance"}
        run_deadlines: list[tuple[str, int, set[str]]] = []
        for module in (
            "kiro_crew.cron",
            *(f"{service.__name__}.{info.name}" for info in pkgutil.iter_modules(service.__path__)),
        ):
            path = Path(importlib.import_module(module).__file__)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Assign):
                    continue
                if not any(isinstance(t, ast.Name) and t.id == "deadline" for t in node.targets):
                    continue
                called = {
                    child.func.id if isinstance(child.func, ast.Name) else child.func.attr
                    for child in ast.walk(node.value)
                    if isinstance(child, ast.Call)
                    and (
                        isinstance(child.func, ast.Name)
                        or (
                            isinstance(child.func, ast.Attribute)
                            and isinstance(child.func.value, ast.Name)
                            and child.func.value.id == "seams"
                        )
                    )
                }
                # A RUN deadline is one that already accounts for at least one term.
                # That excludes the file-lock spin deadline (``time.monotonic() +
                # timeout``), which bounds a lock acquisition rather than a run, and
                # it needs no magic count that would rot as the file changes.
                if called & owed:
                    run_deadlines.append((path.name, node.lineno, called & owed))

        assert len(run_deadlines) >= 2, (
            "expected at least the execution guard and the reaper sweep to bound "
            f"a run; found {len(run_deadlines)} -- this check may have gone vacuous"
        )
        for filename, lineno, terms in run_deadlines:
            missing = owed - terms
            assert not missing, (
                f"the run deadline at {filename}:{lineno} does not account for "
                f"{sorted(missing)}; a term spent inside it but absent from it means "
                "this deadline pre-empts the one that does carry it"
            )


# ═══════════════════════════════════════════════════════════════════════════
# _deliver_script_result
# ═══════════════════════════════════════════════════════════════════════════


class TestDeliverScriptResult:
    """Delivery of a Report / Done message back into the originating session."""

    @pytest.mark.asyncio
    async def test_report_queues_into_a_running_slot(self):
        """A busy slot gets the notification queued, not dispatched."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        slot = _mock_slot(running=True)
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2")
        result = {"status": "report", "message": "still red"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "still red"
        slot.queue_append.assert_called_once()
        assert slot.append.call_args[0][0] == "queued"
        orch.dashboard_state.push_slots_update.assert_called_once()

    @pytest.mark.asyncio
    async def test_report_queues_and_drains_on_an_idle_slot(self):
        """An idle slot queues the notification and the queue drain starts it."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        slot = _mock_slot(running=False)
        slot.key = "chat-1-2"
        slot._lock = asyncio.Lock()
        slot._queue = []
        slot._turn_admission_reserved = False
        slot.is_closing = False
        slot._last_turn_auth_required = False
        slot._stopping = False
        slot._stop_state = "idle"
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2")
        result = {"status": "report", "message": "green again"}
        drain = AsyncMock(return_value=True)
        with patch("kiro_crew.dashboard.chat_runner._start_next_queued_turn", drain):
            async with _cron_cb(orch, script_result=result) as cb:
                assert await cb(job) == "green again"
        slot.queue_append.assert_called_once()
        assert slot.queue_append.call_args.kwargs["kind"] == CRON_NOTIFICATION_KIND
        assert slot.queue_append.call_args.args[0].startswith('[Cron notification from "')
        drain.assert_awaited_once_with(orch.dashboard_state, slot)
        assert slot._turn_admission_reserved is False

    @pytest.mark.asyncio
    async def test_report_on_a_closing_slot_falls_back_to_a_notification(self):
        """A slot that is closing takes no card, which would be dropped with it."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        slot = _mock_slot(running=False)
        slot.key = "chat-1-2"
        slot._lock = asyncio.Lock()
        slot.is_closing = True
        orch.dashboard_state.get_slot = MagicMock(return_value=slot)
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2")
        result = {"status": "report", "message": "green again"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "green again"
        slot.queue_append.assert_not_called()
        orch.dashboard_state.notify.assert_called_once()

    @pytest.mark.asyncio
    async def test_report_falls_back_to_notification_when_no_slot(self):
        """No live and no rehydratable slot degrades to a bell notification."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        job = _job(script="probes.py:check", session_key="dashboard:chat-gone")
        result = {"status": "report", "message": "orphaned"}
        with patch.object(gw, "rehydrate_slot_from_history_async", AsyncMock(return_value=None)):
            async with _cron_cb(orch, script_result=result) as cb:
                assert await cb(job) == "orphaned"
        orch.dashboard_state.notify.assert_called_once()
        assert orch.dashboard_state.notify.call_args[0][2] == "orphaned"
        # The note names the stored result it carries.
        assert job.last_result_ts > 0
        assert orch.dashboard_state.notify.call_args.kwargs["meta"] == {
            "job_id": job.id,
            "result_ts": job.last_result_ts,
        }

    @pytest.mark.asyncio
    async def test_rehydration_reads_the_transcript_off_the_loop(self):
        """A slot-miss must not parse the transcript on the event loop.

        The parse takes 100-300 ms on a large store. The read must run in a worker
        thread, where ``get_running_loop()`` raises, which is what this asserts.
        """
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        orch.dashboard_state.conversation_log = MagicMock()
        threads: list[bool] = []

        def _prefetch(*_a: Any, **_kw: Any) -> tuple[Any, ...]:
            try:
                asyncio.get_running_loop()
                threads.append(True)  # on the loop -- the defect
            except RuntimeError:
                threads.append(False)  # in a worker thread -- correct
            return ({}, True, None, {}, None, None, False)

        job = _job(script="probes.py:check", session_key="dashboard:chat-cold")
        result = {"status": "report", "message": "cold session"}
        with patch.object(chat_persistence, "_prefetch_rehydrate_inputs", _prefetch):
            async with _cron_cb(orch, script_result=result) as cb:
                assert await cb(job) == "cold session"
        assert threads, (
            "the off-loop prefetch never ran: either the read is happening inline "
            "on the loop again or this seam moved"
        )
        assert threads == [False], f"transcript read ran on the event loop: {threads}"

    @pytest.mark.asyncio
    async def test_report_without_session_key_notifies(self):
        """A job with no originating session still reaches the bell feed."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        job = _job(script="probes.py:check", session_key="")
        result = {"status": "report", "message": "no session"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "no session"
        orch.dashboard_state.notify.assert_called_once()
        orch.dashboard_state.get_slot.assert_not_called()

    @pytest.mark.asyncio
    async def test_delivery_failure_does_not_break_the_run(self):
        """A delivery exception is logged; the run's own verdict still stands."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        orch.dashboard_state.get_slot = MagicMock(side_effect=RuntimeError("slots wedged"))
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2")
        result = {"status": "report", "message": "delivered nowhere"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "delivered nowhere"
        assert job.last_status == "ok"

    @pytest.mark.asyncio
    async def test_done_removes_the_job(self):
        """A Done disposition delivers and then removes the one-shot job."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        svc = _cron_service_double()
        job = _job(script="probes.py:check", session_key="")
        result = {"status": "done", "message": "all clear"}
        async with _cron_cb(orch, svc=svc, sel_obj=_blind_sel(), script_result=result) as cb:
            assert await cb(job) == "all clear"
        svc.remove_job_async.assert_awaited_once_with(
            job.id,
            actor="cron",
            source="cron",
            one_shot_path="cron_gateway",
        )

    @pytest.mark.asyncio
    async def test_done_defers_removal_when_store_is_busy(self):
        """A busy store hands the removal to the deferred queue, not a retry."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        svc = _cron_service_double()
        svc.remove_job_async = AsyncMock(side_effect=CronStoreBusy("locked"))
        job = _job(script="probes.py:check", session_key="")
        result = {"status": "done", "message": "finished"}
        async with _cron_cb(orch, svc=svc, script_result=result) as cb:
            assert await cb(job) == "finished"
        svc.defer_removal.assert_called_once_with(job.id)

    @pytest.fixture
    def governed(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
        """Install a ceiling and one profile in a temp profiles dir; return the audit double."""
        import json

        from governance_chokepoints_helpers import _install

        from kiro_crew.platform import governance_profiles as gp

        profiles = tmp_path / "profiles"
        profiles.mkdir()
        monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
        audit = MagicMock(name="sel")
        monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)

        def _apply(profile: dict[str, Any]) -> MagicMock:
            (profiles / f"{profile['name']}.json").write_text(json.dumps(profile), encoding="utf-8")
            gp.reset_store()
            _install({"version": 1, "boot": {"fail_closed": True}})
            return audit

        yield _apply
        gp.reset_store()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["allow", "deny"])
    async def test_a_report_reaches_the_jobs_channel_only_while_its_profile_permits(
        self, governed: Any, mode: str
    ) -> None:
        """A ``--channel`` job's Report is posted there under its cron profile's ``channels``."""
        audit = governed(
            {
                "name": "cron",
                "bind": {"type": "surface", "id": "cron"},
                "channels": {"members": {"mode": mode, mode: ["slack"]}},
            },
        )
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        orch.slack = MagicMock()
        orch.slack.post_message = AsyncMock(return_value="111.9")
        job = _job(script="probes.py:check", session_key="", channel="C1")
        result = {"status": "report", "message": "still red"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "still red"
        orch.dashboard_state.notify.assert_called_once()
        [row] = [c.kwargs for c in audit.log_governance_decision.call_args_list]
        assert (row["session_key"], row["scope"]) == (f"cron:{job.id}", "channels")
        if mode == "allow":
            assert row["outcome"] == "allowed"
            [call] = orch.slack.post_message.await_args_list
            assert call.args[0] == "C1"
            assert "still red" in call.args[1]
        else:
            assert row["outcome"] == "denied"
            orch.slack.post_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_silent_job_delivers_nothing(self):
        """A silent job's Report reaches neither a slot nor the bell."""
        orch = _make_orchestrator()
        orch.dashboard_state = _mock_dashboard_state()
        job = _job(script="probes.py:check", session_key="dashboard:chat-1-2", silent=True)
        result = {"status": "report", "message": "quiet"}
        async with _cron_cb(orch, script_result=result) as cb:
            assert await cb(job) == "quiet"
        orch.dashboard_state.notify.assert_not_called()
        orch.dashboard_state.get_slot.assert_not_called()


class TestJobEnvReachesTheRunner:
    """A script or command job hands its own ``env`` block to the sandboxed runner."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kind,runner",
        [("command", "run_command_sandboxed"), ("script", "run_script_sandboxed")],
    )
    async def test_the_runner_is_handed_the_job_env(self, kind, runner):
        orch = _make_orchestrator()
        job = _job(
            **{kind: "probes.py:check" if kind == "script" else "echo hi"},
            env={"K6_ENV": "1"},
        )
        seen: list[Any] = []

        def _runner(*args: Any, **_kwargs: Any) -> dict[str, str]:
            seen.append(args)
            return {"status": "ok", "output": "hi"}

        async with _cron_cb(orch) as cb:
            with patch.object(gw, runner, _runner):
                await cb(job)

        assert len(seen) == 1
        assert {"K6_ENV": "1"} in seen[0]
