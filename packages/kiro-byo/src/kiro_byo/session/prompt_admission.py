"""One owner for ACP prompt admission, session locks and response settlement.

The session layer owns the transaction; the harness supplies the actual turn.
Keep the wire response buffered until both locks have been released. No new
queue, event loop, worker or persistence mechanism is introduced.
"""
from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, Callable
from ..state_io import _file_transaction_lock
from .steering import prepare_turn_steering
from .turn_recovery import no_side_effect_receipt


@dataclass(frozen=True)
class PromptAdmissionPorts:
    get_session: Callable[..., Any]
    error: Callable[..., Any]
    result: Callable[..., Any]
    begin_response: Callable[..., Any]
    take_response: Callable[..., Any]
    send: Callable[..., Any]
    unavailable: Callable[..., bool]
    is_background: Callable[..., bool]
    history_fence: Callable[..., Any]
    session_path: Callable[..., Any]
    assert_current: Callable[..., Any]
    admit_work_link: Callable[..., bool]
    disconnected: Callable[[], bool]
    utility_purpose: Callable[..., str]
    execute: Callable[..., Any]
    clear_steers: Callable[..., Any]
    confirm_steers: Callable[..., Any]
    background_rejected: Callable[..., Any] = lambda *_: None


def admit_prompt(ports: PromptAdmissionPorts, req_id: Any, params: dict[str, Any], *, received_at: float | None = None) -> None:
    t_prompt = time.perf_counter() if received_at is None else received_at
    session_id = str(params.get("sessionId") or "")
    session = ports.get_session(session_id)
    if session is None:
        ports.error(req_id, -32602, "unknown session")
        return
    if not session.turn_lock.acquire(blocking=False):
        # Crew owns prompt queuing. Recovery keeps the same busy status
        # after a turn-lock race as at the public recovery entry point.
        if str(params.get("_kiro_recovery_strategy") or "").strip():
            ports.error(req_id, -32002, "session is busy; wait before resuming a durable run")
        else:
            ports.error(req_id, -32000, "session busy; use the advertised _session/steer extension or let the client queue the message")
        return
    # One owner for both locks, including admission errors and unexpected
    # setup faults. No helper may release locks it did not acquire.
    try:
        with ExitStack() as guards:
            guards.callback(session.turn_lock.release)
            ports.begin_response(req_id)
            unavailable = ports.unavailable(session_id, session)
            if session.host_options_pending:
                ports.error(req_id, -32002, "Crew session options have not been confirmed")
                return
            if unavailable:
                ports.error(req_id, -32002, "session is being replaced or has been closed")
                return
            if ports.is_background(session) and not session.model:
                message = ("Configured BYO background model is unavailable; select a concrete model"
                           if session.selection_source == "background_unavailable" else
                           "Choose a BYO background model before running background tasks")
                ports.background_rejected(session)
                ports.error(req_id, -32602, message)
                return
            try:
                with ports.history_fence():
                    guards.enter_context(_file_transaction_lock(
                        ports.session_path(session_id).with_suffix(".turn"), timeout=0.01,
                    ))
                ports.assert_current(session)
            except (TimeoutError, OSError, RuntimeError) as exc:
                ports.error(req_id, -32002, f"session cannot start a turn: {exc}")
                return

            if not ports.admit_work_link(req_id, params, session):
                return

            # Retirement may have happened during disk admission or work
            # binding. Do not clear a cancellation belonging to retirement.
            with session.state_lock:
                if session.retired or ports.disconnected():
                    # No turn was admitted, so no tool could have run.
                    ports.result(req_id, {
                        "stopReason": "cancelled",
                        "_meta": no_side_effect_receipt(),
                    })
                    return
                if session.cancel_requested_at < t_prompt:
                    session.cancel_event.clear()
                    session.cancel_source = ""
                    session.cancel_requested_at = 0.0
                # A new turn may not inherit a previous turn's unconsumed queue
                # or unconfirmed injection. prepare_turn_steering withdraws
                # only never-effective entries and keeps completed receipts so
                # a retried messageId remains idempotent. Receipts are
                # process-local; they are not persisted user decisions.
                prepare_turn_steering(session)
                session.steer_accepting = not session.cancel_event.is_set()
                session.turn_started_at = t_prompt
                session.active_turn = True
            try:
                resume_run_id = str(params.get("_kiro_resume_run_id") or "")
                recovery_strategy = str(params.get("_kiro_recovery_strategy") or "")
                if session.cancel_event.is_set() or session.retired:
                    # Cancelled before execute; no tool was admitted.
                    ports.result(req_id, {
                        "stopReason": "cancelled",
                        "_meta": no_side_effect_receipt(),
                    })
                else:
                    purpose = ports.utility_purpose(session, params)
                    with session.state_lock:
                        session.active_utility_purpose = purpose
                    ports.execute(
                        req_id, params, session, session_id, t_prompt, resume_run_id, recovery_strategy,
                    )
            finally:
                with session.state_lock:
                    session.active_turn = False
                    session.active_utility_purpose = ""
                    session.paid_turn = None
                    session.active_turn_id = ""
                    session.pending_mcp_images.clear()
                    if not session.retired:
                        session.cancel_event.clear()
                        session.cancel_requested_at = 0.0
                        session.cancel_source = ""
                    session.steer_accepting = False
                    session.turn_started_at = 0.0
                # Both locks remain owned during steering settlement. Clear
                # first so never-consumed guidance is withdrawn (and reported)
                # before this turn's injected receipts are confirmed. Confirm
                # runs even if notification fails, so no turn ledger leaks.
                try:
                    ports.clear_steers(session)
                finally:
                    ports.confirm_steers(session)
    except BaseException:
        # A dispatcher error must not be swallowed by an orphaned response
        # buffer. The outer ACP handler supplies its own terminal error.
        ports.take_response(req_id)
        raise
    finally:
        # ExitStack releases disk then local ownership before any terminal
        # response is visible, including rejected or cancelled admission.
        terminal_payload = ports.take_response(req_id)
        if terminal_payload is not None:
            ports.send(terminal_payload)



class PromptAdmissionMixin:
    """Compatibility adapter; the transaction above has no server dependency."""

    def _handle_prompt_request(self, req_id: Any, params: dict[str, Any], *, received_at: float | None = None) -> None:
        from .work_link_control import admit_prompt_work_link
        from ..diagnostics.utility_purpose import admitted_utility_purpose

        def unavailable(session_id, session):
            with self._sessions_lock:
                return session.retired or session.replacing or self.sessions.get(session_id) is not session

        ports = PromptAdmissionPorts(
            get_session=self._get_session, error=self.error, result=self.result,
            begin_response=self._begin_prompt_response_buffer,
            take_response=self._take_prompt_response_buffer, send=self.send,
            unavailable=unavailable, is_background=self._is_kirocrew_background_session,
            history_fence=lambda: self._durable_run_store().history_fence(),
            session_path=self._session_path, assert_current=self._assert_session_current,
            admit_work_link=lambda rid, params, session: admit_prompt_work_link(self, rid, params, session),
            disconnected=self._host_disconnected.is_set,
            utility_purpose=admitted_utility_purpose, execute=self._execute_prompt_request_locked,
            clear_steers=self._clear_steers, confirm_steers=self._confirm_turn_injected_steers,
            background_rejected=lambda session: self._runtime_event(
                "model.background.admission_rejected", session,
                data={"reason": "unavailable_pin" if session.selection_source == "background_unavailable" else "missing_pin", "attempted": False},
            ),
        )
        admit_prompt(ports, req_id, params, received_at=received_at)
