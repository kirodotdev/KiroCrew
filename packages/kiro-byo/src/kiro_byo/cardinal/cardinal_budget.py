"""Cardinal-owned request admission: shared counters and paid intent fence.

No network, storage, provider selection or host permission decisions here.
The same session state/locks are shared by all callers; this is not a second
budget or a billing ledger.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..runtime.task_admission_contract import fresh_optional_task
from ..cardinal.specialist_receipt_contracts import INPUT_DIGEST_RECEIPTS, SPECIALIST_TOOLS
from .cardinal_scheduler import AdmissionResultV1, PythonScheduler, ScheduleRequestV1, SCHEMA_VERSION, protected_worker_rounds

from ..session.paid_intents import PaidTurn, ChildPaidTurn


def reserve_provider_round(session: Any, state: Any, *, keep_for_lead: bool = False) -> bool:
    """Charge one Chat/Agent attempt, shared by lead, planned workers and review."""
    from ..runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

    with session.state_lock:
        limit = MAX_PROVIDER_ROUNDS - int(keep_for_lead)
        if session.cancel_event.is_set() or state.turn_state.provider_rounds >= limit:
            return False
        return _commit_round(state)


def _commit_round(state: Any) -> bool:
    # Only called while the existing session lock is held.
    state.turn_state.note_provider_round()
    return True


def admit_optional_worker_round(session: Any, state: Any, *, required_review: bool) -> AdmissionResultV1:
    """Evaluate against the live budget and commit under its existing lock.

    Not a reusable lease: each call represents one existing attempt boundary.
    The caller still owns Crew veto, task cancellation, eligibility and dispatch.
    """
    with session.state_lock:
        return _optional_worker_round_locked(session, state, required_review=required_review, commit=True)


def _optional_worker_round_locked(session: Any, state: Any, *, required_review: bool,
                                  commit: bool) -> AdmissionResultV1:
    """Use one budget calculation under the caller's existing session lock."""
    from ..runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

    used = state.turn_state.provider_rounds
    remaining = max(0, MAX_PROVIDER_ROUNDS - used)
    request = ScheduleRequestV1(SCHEMA_VERSION, used, remaining, required_review,
                                session.cancel_event.is_set())
    decision = PythonScheduler().propose(request)
    if not request.cancelled and session.cancel_event.is_set():
        request = ScheduleRequestV1(SCHEMA_VERSION, used, remaining, required_review, True)
        decision = PythonScheduler().propose(request)
    accepted = commit and decision.action == 'keep' and _commit_round(state)
    return AdmissionResultV1(request, decision, accepted,
                             max(0, MAX_PROVIDER_ROUNDS - state.turn_state.provider_rounds))


_CURRENT_PAID_SCOPE = object()


def reserve_specialist_intent(session: Any, name: str, arguments: dict[str, Any], *,
                              expected_scope: Any = _CURRENT_PAID_SCOPE) -> bool:
    """Reserve one paid request shape before network dispatch; never save input.

    This is deliberately process-local. After an ACP crash the Durable Run
    recovery policy must still ask for manual review before replaying an
    unknown side effect. It is NOT a billing receipt or provider idempotency.
    """
    native_search = name == "web_search" and arguments.get("strategy") == "provider_native"
    if name not in SPECIALIST_TOOLS and not native_search:
        return True
    if name == "video_task" and arguments.get("action") != "submit":
        return True
    scope = getattr(session, "paid_turn", None)
    if expected_scope is not _CURRENT_PAID_SCOPE and scope is not expected_scope:
        return False
    turn_id = getattr(session, "active_turn_id", "")
    if not isinstance(scope, (PaidTurn, ChildPaidTurn)) or scope.turn_id != turn_id:
        return False
    canonical = {"strategy": "provider_native"} if native_search else {key: value for key, value in arguments.items() if key != "description"}
    if name in INPUT_DIGEST_RECEIPTS:
        # Changing a local integrity check does not create a new paid intent.
        # Fail closed even if the prior attempt stopped at the digest check.
        canonical.pop("expected_sha256", None)
    try:
        encoded = json.dumps([turn_id, name, canonical], sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False
    signature = hashlib.sha256(encoded).hexdigest()
    return scope.claim(signature)



class OptionalWorkerBatchAdmission:
    """Per-batch attempt readiness, not a budget ledger or task registry.

    Membership, readiness and existing budget reservation are serialized under the
    parent session lock. No storage/network/trace calls within the lock.
    """

    def __init__(self, session: Any, state: Any, tasks: tuple, *, required_review: bool):
        self.session = session
        self.state = state
        self.required_review = required_review
        # One bounded map replaces the previous pending-initial map. Active
        # members cannot reserve a peer slot until a tool bundle is returned.
        self._members = {task.task_id: (task, 'initial') for task in tasks}

    fresh = staticmethod(fresh_optional_task)

    def _phase(self, task: Any) -> str:
        entry = self._members.get(task.task_id)
        return entry[1] if entry is not None and entry[0] is task else ''

    def finish(self, task: Any) -> None:
        with self.session.state_lock:
            if self._phase(task):
                self._members.pop(task.task_id, None)

    def note_tool_bundle(self, task: Any) -> None:
        """Observe readiness for one existing continuation, not tool success."""
        with self.session.state_lock:
            if (self._phase(task) == 'active' and task.status == 'running' and self.fresh(task)
                    and not self.session.cancel_event.is_set()
                    and not self.session.steer_event.is_set()
                    and not getattr(self.session, 'crew_graph_owned_seen', False)):
                self._members[task.task_id] = (task, 'continuation')

    def retry_budget_exhausted(self, task: Any) -> bool:
        """Read-only early-stop hint: this turn's used rounds only increase.

        Peer priority can change while waiting, so it is NOT considered here.
        The subsequent normal admission remains authoritative; no lease, debit,
        evidence write, or new execution permission is produced by this peek.
        """
        from ..runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

        lock = self.session.state_lock
        # An optional observation must not extend the retry wait while another
        # thread owns the session lock. Unknown -> preserve existing wait.
        if not lock.acquire(blocking=False):
            return False
        try:
            return (self.fresh(task) and
                    MAX_PROVIDER_ROUNDS - self.state.turn_state.provider_rounds
                    <= protected_worker_rounds(self.required_review))
        finally:
            lock.release()

    def initial_budget_refusal(self, task: Any) -> AdmissionResultV1 | None:
        """Early, non-debiting refusal only for a fresh pending first attempt.

        Used rounds are monotone within the existing turn. Unknown/busy state
        falls through to normal preparation and authoritative admission.
        """
        from ..runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

        lock = self.session.state_lock
        if not lock.acquire(blocking=False):
            return None
        try:
            if (self._phase(task) != 'initial' or not self.fresh(task)
                    or self.session.cancel_event.is_set()
                    or getattr(self.session, 'crew_graph_owned_seen', False) is True
                    or MAX_PROVIDER_ROUNDS - self.state.turn_state.provider_rounds
                    > protected_worker_rounds(self.required_review)):
                return None
            result = _optional_worker_round_locked(self.session, self.state,
                                                   required_review=self.required_review, commit=False)
            return result if result.decision.action == 'reduce_optional_work' else None
        finally:
            lock.release()

    def admit(self, task: Any, phase: str) -> tuple[bool, str, dict | None]:
        from .cardinal_scheduler import (WorkerRetryRequestV3, PythonWorkerRetryScheduler,
                                         progress_retry_refusal, retry_yields_to_peers)
        from ..host.crew_orchestration_boundary import crew_owns_task_graph
        from ..runtime.turn_loop_types import MAX_PROVIDER_ROUNDS

        # Ownership discovery can acquire the MCP catalogue lock; do not
        # invoke it while holding the session lock. Positive veto is monotone.
        if crew_owns_task_graph(self.session):
            return False, '', None
        peer_refusal = None
        progress = None
        with self.session.state_lock:
            # The existing caller also checks these immediately before admission.
            if (self.session.cancel_event.is_set() or task.cancel_event.is_set()
                    or getattr(self.session, 'crew_graph_owned_seen', False) is True):
                return False, '', None
            if phase in {'initial', 'continuation'} and self._phase(task):
                self._members[task.task_id] = (task, 'active')
            elif phase == 'safe_retry' and self.fresh(task):
                initial = continuation = 0
                for peer, readiness in self._members.values():
                    if peer is task or readiness == 'active' or not self.fresh(peer):
                        continue
                    if readiness == 'initial':
                        initial += 1
                    elif readiness == 'continuation' and peer.status == 'running':
                        continuation += 1
                used = self.state.turn_state.provider_rounds
                remaining = max(0, MAX_PROVIDER_ROUNDS - used)
                if 0 < initial <= 64:
                    request = WorkerRetryRequestV3(3, used, remaining, self.required_review, initial)
                    decision = PythonWorkerRetryScheduler().propose(request)
                    if decision.action == 'reduce_optional_work':
                        peer_refusal = (request, decision)
                if (peer_refusal is None and continuation and initial + continuation <= 64
                        and not self.session.steer_event.is_set()
                        and retry_yields_to_peers(remaining, self.required_review, initial + continuation)):
                    progress = (used, remaining, self.required_review, initial, continuation)
            # Exactly one existing budget commit, under the same RLock.
            if peer_refusal is None and progress is None:
                receipt = _optional_worker_round_locked(self.session, self.state, required_review=self.required_review, commit=True)
                # A rejected initial/continuation is not an active member.
                if not receipt.accepted and phase in {'initial', 'continuation'} and self._phase(task):
                    self._members.pop(task.task_id, None)
        # Serialize immutable observations outside the budget lock; never reread live state.
        if peer_refusal is not None:
            request, decision = peer_refusal
            return False, 'cardinal.scheduler.retry', decision.refusal_evidence(request)
        if progress is not None:
            return False, 'cardinal.scheduler.progress', progress_retry_refusal(*progress)
        return receipt.accepted, 'cardinal.scheduler.admission', None if receipt.accepted else receipt.evidence()
