"""Main's own tests for ``test_mcp_shared_deferred_tools.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import contextlib
import threading
from typing import Any

import pytest
from test_mcp_shared import _initialize
from test_mcp_shared import _LoopHarness as _PlainLoopHarness
from test_mcp_shared import _tools_call, _tools_call_with_caller

import kiro_crew.mcp_shared as mcp_shared
from kiro_crew.mcp_caller import (
    INFLIGHT_CAPABILITY_KEY,
    INFLIGHT_NOTIFICATION,
    build_tenant_meta,
    current_caller,
    current_tenant_nonce,
)
from kiro_crew.mcp_shared import DeferredTool


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


class _Parked(DeferredTool):
    """A deferred call that settles when ``release`` is set, stepping on each tick."""

    def __init__(
        self, text: str, *, release: threading.Event, hold_step: threading.Event | None = None
    ):
        self.text = text
        self.release = release
        self.hold_step = hold_step
        self.steps = 0
        self.cancelled = False
        self.settled: list[str] = []

    def on_settled(self, text: str) -> None:
        self.settled.append(text)

    def due_at(self) -> float:
        return 0.0  # always due

    def step(self) -> str | None:
        self.steps += 1
        if self.hold_step is not None:
            self.hold_step.wait(timeout=5.0)
        return self.text if self.release.is_set() else None

    def cancel(self) -> None:
        self.cancelled = True


class _IdentityParked(_Parked):
    """Record the identity cleanup receives, including a hook that raises."""

    def __init__(self, *args, cancel_raises: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.cancel_identity: list = []
        self.cancel_raises = cancel_raises

    def cancel(self) -> None:
        self.cancel_identity.append((current_caller(), current_tenant_nonce()))
        super().cancel()
        if self.cancel_raises:
            raise RuntimeError("cleanup failed")


def _identity_call(req_id: Any, tool_name: str, session_key: str, nonce: str) -> dict:
    msg = _tools_call_with_caller(req_id, tool_name, session_key)
    msg["params"]["_meta"].update(build_tenant_meta(nonce))
    return msg


def _tools_call_named(req_id: Any, tool_name: str) -> dict:
    return _tools_call(req_id, tool_name)


def contextlib_suppress():
    """The harness's close writes to a loop that may already be gone."""
    return contextlib.suppress(Exception)


def _ping(req_id: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "method": "ping"}


def _cancel(req_id: Any) -> dict:
    return {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": req_id}}


def _audits(harness: _LoopHarness, req_id: Any, outcome: str) -> list:
    return [
        c
        for c in harness.sel_mock.log_tool_invocation.call_args_list
        if c.kwargs.get("outcome") == outcome and c.kwargs.get("request_id") == str(req_id)
    ]


def _text(harness: _LoopHarness, req_id: Any) -> str:
    return next(r for r in harness.responses if r[0] == req_id)[1]["content"][0]["text"]


class _LoopHarness(_PlainLoopHarness):
    """The shared harness, started the way ``kirocrew-core`` starts its loop:
    with the in-flight report opted in, so these tests exercise that path."""

    def __init__(self, monkeypatch, call_tool_fn, loop_kwargs=None, list_tools_fn=None):
        super().__init__(
            monkeypatch,
            call_tool_fn,
            {"reports_inflight": True, **(loop_kwargs or {})},
            list_tools_fn,
        )


def _initialize_asking_for_inflight(req_id: Any) -> dict:
    msg = _initialize(req_id)
    msg["params"] = {"capabilities": {"experimental": {INFLIGHT_CAPABILITY_KEY: {}}}}
    return msg


class TestDeferredAdmission:
    @staticmethod
    def _parked_ids(monkeypatch) -> list[set]:
        """Every in-flight report's ids: the loop names each call it holds in
        its parked table, so these are the table's contents tick by tick."""
        reports: list[set] = []
        monkeypatch.setattr(mcp_shared, "INFLIGHT_REPORT_SECS", 0.0)
        monkeypatch.setattr(
            mcp_shared,
            "notify",
            lambda m, p: (
                reports.append(set(p["requestIds"])) if m == INFLIGHT_NOTIFICATION else None
            ),
        )
        return reports

    def test_parked_overflow_is_cancelled_audited_and_never_retained(self, monkeypatch):
        """A full table refuses only the overflow; admitted calls still settle."""
        monkeypatch.setattr(mcp_shared, "DEFERRED_PARKED_MAX", 2)
        reports = self._parked_ids(monkeypatch)
        release = threading.Event()
        parked = [_IdentityParked(f"slept-{i}", release=release) for i in range(3)]
        harness = _LoopHarness(
            monkeypatch,
            lambda n, a: parked[int(n.split("-")[1])] if n.startswith("wait-") else "ok",
        )
        dispatch_contexts: list = []
        # Reports and responses come from the one dispatch thread, so the
        # report count at the refusal's own response is an exact boundary.
        refused_at: list[int] = []

        def respond(req_id, result, error=None):
            dispatch_contexts.append((current_caller(), current_tenant_nonce()))
            if req_id == 3:
                refused_at.append(len(reports))
            harness._record(req_id, result, error)

        monkeypatch.setattr(mcp_shared, "respond", respond)
        try:
            harness.send(_initialize_asking_for_inflight(0))
            for i in range(3):
                harness.send(_identity_call(i + 1, f"wait-{i}", f"dashboard:call-{i}", f"n-{i}"))
            assert harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
            overflow = next(r for r in harness.responses if r[0] == 3)
            # Before its refusal call 3 may be named while it is still QUEUED
            # behind the worker (a queued call is reported so it is not aged);
            # from the refusal on it must never be named again.
            (boundary,) = refused_at
            assert overflow[1] is None and overflow[2] == {
                "code": -32000,
                "message": "Server busy: parked-call table is full; retry",
            }
            assert len(_audits(harness, 3, "failed")) == 1
            assert _audits(harness, 3, "failed")[0].kwargs["session_key"] == "dashboard:call-2"
            assert parked[2].cancelled and parked[2].steps == 0 and parked[2].settled == []
            caller, nonce = parked[2].cancel_identity[0]
            assert caller.session_key == "dashboard:call-2" and nonce == "n-2"
            assert harness.wait_for(lambda: all(p.steps >= 1 for p in parked[:2]))
            assert harness.wait_for(lambda: {1, 2} in list(reports)[boundary:])
            # Only the two admitted calls were ever parked: the overflow never
            # entered the table, so it cannot be retained past its refusal.
            assert all(ids <= {1, 2} for ids in list(reports)[boundary:])
            assert not any(p.cancelled for p in parked[:2])
            harness.send(_tools_call_named(4, "fast"))
            assert harness.wait_for(lambda: any(r[0] == 4 for r in harness.responses))
            release.set()
            assert harness.wait_for(lambda: {1, 2} <= {r[0] for r in harness.responses})
            assert _text(harness, 1) == "slept-0" and _text(harness, 2) == "slept-1"
            # Settling frees capacity for a retry of the refused tool.
            harness.send(_tools_call_named(5, "wait-2"))
            assert harness.wait_for(lambda: any(r[0] == 5 for r in harness.responses))
            assert _text(harness, 5) == "slept-2"
            assert all(ctx == (None, "") for ctx in dispatch_contexts)
        finally:
            release.set()
            harness.close()

    def test_an_overflow_that_already_acted_answers_its_abandon_text(self, monkeypatch):
        """A refused call whose children already run (a spawn) is answered with
        its ``abandon`` text, settled once and never audited failed or
        cancelled, so the caller does not retry and spawn the batch again; one
        whose hook returns None still gets the retryable busy error."""
        monkeypatch.setattr(mcp_shared, "DEFERRED_PARKED_MAX", 1)
        reports = self._parked_ids(monkeypatch)
        release = threading.Event()
        holder = _Parked("slept", release=release)
        spawned = _Abandoning("spawned: a1, a2; do not spawn them again")
        retryable = _Abandoning(None)
        calls = {"hold": holder, "spawn": spawned, "retryable": retryable}
        harness = _LoopHarness(monkeypatch, lambda n, a: calls.get(n, "ok"))
        # The report count at each refusal's own response (same thread as the
        # reports): the later of the two is an exact boundary.
        answered_at: dict[Any, int] = {}

        def respond(req_id, result, error=None):
            if req_id in (2, 3):
                answered_at[req_id] = len(reports)
            harness._record(req_id, result, error)

        monkeypatch.setattr(mcp_shared, "respond", respond)
        try:
            harness.send(_initialize_asking_for_inflight(0))
            harness.send(_tools_call_named(1, "hold"))
            harness.send(_identity_call(2, "spawn", "dashboard:spawner", "spawn-nonce"))
            harness.send(_tools_call_named(3, "retryable"))
            assert harness.wait_for(lambda: {2, 3} <= {r[0] for r in harness.responses})
            # Calls 2 and 3 may be named while still QUEUED behind the worker;
            # once refused they must never be named again.
            boundary = max(answered_at.values())
            answered = {r[0]: r for r in harness.responses}
            assert answered[2][2] is None
            assert _text(harness, 2) == "spawned: a1, a2; do not spawn them again"
            assert spawned.settled == [_text(harness, 2)] and not spawned.cancelled
            assert _audits(harness, 2, "failed") == [] and _audits(harness, 2, "cancelled") == []
            caller, nonce = spawned.abandon_identity[0]
            assert caller.session_key == "dashboard:spawner" and nonce == "spawn-nonce"
            assert answered[3][1] is None and answered[3][2] == {
                "code": -32000,
                "message": "Server busy: parked-call table is full; retry",
            }
            assert retryable.cancelled and retryable.settled == []
            assert len(_audits(harness, 3, "failed")) == 1
            assert harness.wait_for(lambda: {1} in list(reports)[boundary:])
            assert all(ids <= {1} for ids in list(reports)[boundary:])
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
            assert _text(harness, 1) == "slept"
        finally:
            release.set()
            harness.close()


class TestStepRunsUnderItsOwnIdentity:
    def test_each_step_sees_its_call_identity_and_the_pool_thread_is_cleared(self, monkeypatch):
        """Two sessions park a call each; every step runs with its OWN caller and
        tenant nonce installed, and the pool thread is reset between steps. This
        is what keeps a parked ``wait``'s keepalive on its own session in a
        pooled backend; a step that saw the wrong (or no) identity would post
        for somebody else."""
        release = threading.Event()
        seen: list = []
        between: list = []

        class Identified(_Parked):
            def __init__(self, text: str):
                super().__init__(text, release=release)

            def step(self) -> str | None:
                caller = current_caller()
                seen.append(
                    (self.text, caller.session_key if caller else None, current_tenant_nonce())
                )
                return super().step()

        parked = {"wait": Identified("alpha"), "ask_question": Identified("beta")}
        real_submit = mcp_shared._StepPool.submit

        def submit(self, fn, *args):
            # Observe the pool thread BETWEEN steps: identity must be cleared.
            def probe(entry):
                between.append((current_caller(), current_tenant_nonce()))
                return fn(entry)

            return real_submit(self, probe, *args)

        monkeypatch.setattr(mcp_shared._StepPool, "submit", submit)
        harness = _LoopHarness(monkeypatch, lambda name, args: parked[name])
        try:
            harness.send(_identity_call(1, "wait", "dashboard:alpha", "alpha-nonce"))
            harness.send(_identity_call(2, "ask_question", "dashboard:beta", "beta-nonce"))
            assert harness.wait_for(
                lambda: parked["wait"].steps >= 2 and parked["ask_question"].steps >= 2
            )
            release.set()
            assert harness.wait_for(lambda: {r[0] for r in harness.responses} >= {1, 2})
        finally:
            harness.close()

        by_call = {
            text: {(key, nonce) for t, key, nonce in seen if t == text}
            for text in ("alpha", "beta")
        }
        assert by_call["alpha"] == {("dashboard:alpha", "alpha-nonce")}
        assert by_call["beta"] == {("dashboard:beta", "beta-nonce")}
        assert between and set(between) == {(None, "")}


class TestLoopSurvivesStepFailures:
    def test_a_pool_that_cannot_start_fails_only_that_call(self, monkeypatch):
        """Not one thread for the step pool (the scope's task ceiling): the call
        that needed it gets an error, every other parked call and the loop live
        on, and the pool is tried again on the next tick."""
        release = threading.Event()
        parked = {"wait-a": _Parked("a", release=release), "wait-b": _Parked("b", release=release)}
        real_pool = mcp_shared._StepPool
        attempts: list = []

        class _StarvedOnce(real_pool):  # type: ignore[misc,valid-type]
            def __init__(self, workers: int, name: str) -> None:
                attempts.append(1)
                if len(attempts) == 1:
                    raise RuntimeError("can't start new thread")
                super().__init__(workers, name)

        monkeypatch.setattr(mcp_shared, "_StepPool", _StarvedOnce)
        harness = _LoopHarness(monkeypatch, lambda n, a: parked.get(n, "ok"))
        try:
            harness.send(_tools_call_named(1, "wait-a"))
            harness.send(_tools_call_named(2, "wait-b"))
            assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
            text = _text(harness, 1)
            assert text.startswith("Error:") and "can't start new thread" in text
            assert len(_audits(harness, 1, "failed")) == 1
            # The refused call retracts what it opened (a question card is
            # withdrawn) before it is answered; the surviving call is untouched.
            assert parked["wait-a"].cancelled and not parked["wait-b"].cancelled
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
            assert _text(harness, 2) == "b"
            assert len(attempts) == 2, "the pool was not retried after the failed start"
            harness.send(_tools_call_named(3, "fast"))
            assert harness.wait_for(lambda: any(r[0] == 3 for r in harness.responses))
        finally:
            release.set()
            harness.close()

    def test_a_pool_that_cannot_start_answers_a_call_that_acted_with_its_abandon_text(
        self, monkeypatch
    ):
        """The pool failure answers a spawn whose children already run with its
        ``abandon`` text, not an error the caller would retry, and drops the
        call: once the pool starts, it is never stepped."""
        release = threading.Event()
        spawned = _Abandoning("spawned: a1; do not spawn it again", due=0.0)
        parked = {"spawn": spawned, "wait-b": _Parked("b", release=release)}
        real_pool = mcp_shared._StepPool
        attempts: list = []

        class _StarvedOnce(real_pool):  # type: ignore[misc,valid-type]
            def __init__(self, workers: int, name: str) -> None:
                attempts.append(1)
                if len(attempts) == 1:
                    raise RuntimeError("can't start new thread")
                super().__init__(workers, name)

        monkeypatch.setattr(mcp_shared, "_StepPool", _StarvedOnce)
        harness = _LoopHarness(monkeypatch, lambda n, a: parked.get(n, "ok"))
        try:
            harness.send(_identity_call(1, "spawn", "dashboard:spawner", "spawn-nonce"))
            assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
            assert _text(harness, 1) == "spawned: a1; do not spawn it again"
            assert spawned.settled == [_text(harness, 1)] and not spawned.cancelled
            assert _audits(harness, 1, "failed") == []
            caller, nonce = spawned.abandon_identity[0]
            assert caller.session_key == "dashboard:spawner" and nonce == "spawn-nonce"
            harness.send(_tools_call_named(2, "wait-b"))
            assert harness.wait_for(lambda: parked["wait-b"].steps >= 1)
            release.set()
            assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
            assert len(attempts) == 2
            # Removed from the table on its answer: the started pool never stepped it.
            assert spawned.steps == 0
            assert [r[0] for r in harness.responses].count(1) == 1
        finally:
            release.set()
            harness.close()

    """``_StepPool`` exists because ``ThreadPoolExecutor.submit`` queues the work
    item BEFORE starting a thread: a start that fails there raises out of
    ``submit`` while an idle worker runs the orphan later -- for a deferred step,
    a call just answered with an error consuming an answer or a collect. The
    pool below starts every thread up front, so ``submit`` only enqueues."""


class TestPrunedExitDeliversRunningSteps:

    def test_a_step_a_worker_claims_as_it_is_cancelled_is_delivered_not_refused(self, monkeypatch):
        """``Future.cancel`` can lose to a worker that claims the item between
        the ``done()`` check and the cancel. That step IS running and may
        consume something a retry would repeat, so the exit must treat it as
        running -- wait for it and deliver -- not refuse it. The loss is
        forced: the queued future's ``cancel`` first lets the one worker free
        up and claim the step, then runs the real cancel, which returns False.
        """
        monkeypatch.setattr(mcp_shared, "DEFERRED_STEP_WORKERS", 1)
        monkeypatch.setattr(mcp_shared, "DEFERRED_STEP_STUCK_SECS", 2.0)
        hold_stuck = threading.Event()
        hold_claimed = threading.Event()
        claimed = threading.Event()
        stuck = _Parked("stuck", release=threading.Event(), hold_step=hold_stuck)

        class _Claimable(_Parked):
            def step(self) -> str | None:
                claimed.set()
                hold_claimed.wait(timeout=5.0)
                return super().step()

        released = threading.Event()
        released.set()
        queued = _Claimable("answered", release=released)
        futures: dict = {}
        real_submit = mcp_shared._StepPool.submit

        def _recording_submit(self, fn, *args):
            fut = real_submit(self, fn, *args)
            futures[args[0].req_id] = fut
            return fut

        monkeypatch.setattr(mcp_shared._StepPool, "submit", _recording_submit)
        pruned = [False]
        monkeypatch.setattr(mcp_shared, "install_pruned", lambda: pruned[0])
        monkeypatch.setattr(mcp_shared, "respawned_by_pool", lambda: True)
        monkeypatch.setattr(mcp_shared.sys, "exit", lambda code=0: None)
        harness = _LoopHarness(
            monkeypatch, lambda n, a: {"stuck": stuck, "queued": queued}.get(n, "ok")
        )
        try:
            harness.send(_tools_call_named(1, "stuck"))
            assert harness.wait_for(lambda: stuck.steps >= 1)
            harness.send(_tools_call_named(2, "queued"))
            harness.send(_ping(9))
            assert harness.wait_for(lambda: any(r[0] == 9 for r in harness.responses))
            harness.send(_ping(10))
            assert harness.wait_for(lambda: any(r[0] == 10 for r in harness.responses))
            assert harness.wait_for(lambda: 2 in futures), "the queued step was not submitted"
            real_cancel = futures[2].cancel

            def _losing_cancel() -> bool:
                hold_stuck.set()  # the worker finishes the stuck step and claims this one
                assert claimed.wait(timeout=5.0)
                hold_claimed.set()  # and finishes it promptly
                return real_cancel()  # False: already running

            futures[2].cancel = _losing_cancel  # type: ignore[method-assign]
            pruned[0] = True
            harness.send(_tools_call_named(3, "fast"))
            harness._thread.join(timeout=15.0)
            assert not harness._thread.is_alive()
            answered = {r[0]: r for r in harness.responses}
            assert (
                answered[2][1]["content"][0]["text"] == "answered"
            ), "a step a worker was running was refused instead of delivered"
            assert queued.steps == 1 and not queued.cancelled
        finally:
            hold_stuck.set()
            hold_claimed.set()
            harness.close()


class _Abandoning(_Parked):
    """Parked and never stepped; its ``abandon`` answers, returns None, or raises."""

    def __init__(
        self, abandon_text: str | None, *, raises: bool = False, due: float = float("inf")
    ):
        super().__init__("never", release=threading.Event())
        self.abandon_text = abandon_text
        self.raises = raises
        self.due = due
        self.abandon_identity: list = []
        self.settled: list[str] = []

    def due_at(self) -> float:
        return self.due

    def abandon(self) -> str | None:
        self.abandon_identity.append((current_caller(), current_tenant_nonce()))
        if self.raises:
            raise RuntimeError("abandon failed")
        return self.abandon_text

    def on_settled(self, text: str) -> None:
        self.settled.append(text)


def test_ask_queue_budget_is_inside_the_outcome_retention_grace():
    """Every parked card is polled again before the dashboard drops its answer:
    a full step pool serializes the cards, one server-fixed slice each."""
    import math

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.validation import ASK_WAIT_SLICE_SECS

    queue_budget = (
        math.ceil(mcp_shared.DEFERRED_PARKED_MAX / mcp_shared.DEFERRED_STEP_WORKERS)
        * ASK_WAIT_SLICE_SECS
    )
    assert queue_budget < DashboardState._AGENT_ASK_STALE_SECS
