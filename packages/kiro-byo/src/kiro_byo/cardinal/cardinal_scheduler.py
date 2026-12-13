"""Cardinal Scheduler: pure, bounded optional-worker admission advice.

Wire format is UTF-8 JSON, ASCII keys, integers and booleans only. No session,
provider, prompt, clock, file or network access. This is deliberately narrower
than a complete model-routing contract; future actions require new evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
import hashlib
import json
from typing import Protocol

SCHEMA_VERSION = 1
_MAX_INT = 2**31 - 1


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate scheduler key')
        result[key] = value
    return result



def _parse_request(cls, payload: bytes, limit: int, label: str):
    if not isinstance(payload, bytes) or len(payload) > limit:
        raise ValueError(f'invalid {label} payload size')
    try:
        row = json.loads(payload.decode('utf-8'), object_pairs_hook=_unique)
        if not isinstance(row, dict) or set(row) != set(cls.__dataclass_fields__):
            raise ValueError(f'invalid {label} fields')
        return cls(**row)
    except (UnicodeError, TypeError, RecursionError) as exc:
        raise ValueError(f'invalid {label} payload') from exc


def _validate_rounds(generation: int, remaining: int, required_review: bool) -> None:
    if any(type(n) is not int or not 0 <= n <= _MAX_INT for n in (generation, remaining)):
        raise ValueError('invalid scheduler round snapshot')
    if generation + remaining > _MAX_INT:
        raise ValueError('scheduler snapshot overflow')
    if type(required_review) is not bool:
        raise ValueError('invalid scheduler flags')


def _record(value) -> dict:
    # All versioned request/decision fields are flat immutable scalars.
    # Preserve declared fields, without recursive deepcopy or extra instance attributes.
    return {field.name: getattr(value, field.name) for field in fields(value)}


def _decision_digest(request, decision) -> str:
    return hashlib.sha256(_canonical({'request': _record(request),
                                     'decision': _record(decision)})).hexdigest()


@dataclass(frozen=True)
class ScheduleRequestV1:
    schema_version: int
    generation: int  # current authoritative used-round count, not a lease
    remaining_rounds: int
    required_review: bool
    cancelled: bool

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise ValueError('unsupported scheduler schema')
        _validate_rounds(self.generation, self.remaining_rounds, self.required_review)
        if type(self.cancelled) is not bool:
            raise ValueError('invalid scheduler flags')

    @classmethod
    def from_json(cls, payload: bytes) -> ScheduleRequestV1:
        return _parse_request(cls, payload, 512, 'scheduler')

    def canonical_bytes(self) -> bytes:
        return _canonical(_record(self))


@dataclass(frozen=True)
class ScheduleDecisionV1:
    schema_version: int
    generation: int
    action: str
    reason_code: str
    protected_rounds: int


class SchedulerPort(Protocol):
    def propose(self, request: ScheduleRequestV1) -> ScheduleDecisionV1: ...


def protected_worker_rounds(required_review: bool) -> int:
    """Lead/reviewer reserve shared by admission and read-only retry-wait observation."""
    return 1 + int(required_review)


class PythonScheduler:
    def propose(self, request: ScheduleRequestV1) -> ScheduleDecisionV1:
        protected = protected_worker_rounds(request.required_review)
        if request.cancelled:
            action, reason = 'stop', 'cancelled'
        elif request.remaining_rounds <= protected:
            action = 'reduce_optional_work'
            reason = ('required_review_slot_reserved' if request.required_review
                      and request.remaining_rounds == protected else 'lead_slot_or_budget_exhausted')
        else:
            action, reason = 'keep', 'within_round_budget'
        return ScheduleDecisionV1(SCHEMA_VERSION, request.generation, action, reason, protected)


@dataclass(frozen=True)
class AdmissionResultV1:
    request: ScheduleRequestV1
    decision: ScheduleDecisionV1
    accepted: bool
    remaining_after: int

    def evidence(self) -> dict:
        """Content-free local admission fact, NOT dispatch, bill or quality."""
        digest = _decision_digest(self.request, self.decision)
        return {
            'scheduler_contract_version': SCHEMA_VERSION,
            'scheduler_decision_digest': digest,
            'role': 'worker', 'phase': 'planned_read_only_worker',
            'action': self.decision.action, 'reason_code': self.decision.reason_code,
            'generation': self.request.generation,
            'budget_before': self.request.remaining_rounds,
            'budget_after': self.remaining_after,
            'protected_rounds': self.decision.protected_rounds,
            'execution_disposition': 'admitted' if self.accepted else 'not_admitted',
            'evidence_grade': 'local_admission_only',
        }


def observed_refusal_reason(data: object) -> str | None:
    """Validate a retained budget-contract refusal; digest consistency is not attestation."""
    if not isinstance(data, dict):
        return None
    try:
        protected = data['protected_rounds']
        if type(protected) is not int or protected not in (1, 2):
            return None
        request = ScheduleRequestV1(data['scheduler_contract_version'], data['generation'],
                                    data['budget_before'], protected == 2, data['action'] == 'stop')
        decision = PythonScheduler().propose(request)
        if decision.action == 'keep':
            return None
        expected = AdmissionResultV1(request, decision, False, request.remaining_rounds).evidence()
        # bool == int in Python; insist on exact scalar types for all fields.
        if any(type(data.get(key)) is not type(value) or data.get(key) != value
               for key, value in expected.items()):
            return None
        return decision.reason_code
    except (KeyError, ValueError, TypeError):
        return None


@dataclass(frozen=True)
class WorkerConnectionRequestV2:
    """Connection advice, independent of authoritative budget admission.

    Only the adapter can establish a fresh optional-worker safe boundary and
    obtain the live availability observation. This payload grants no authority.
    """
    schema_version: int
    phase: str
    cooling: bool

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 2:
            raise ValueError('unsupported worker connection schema')
        if type(self.phase) is not str or self.phase not in ('initial', 'safe_retry'):
            raise ValueError('invalid worker connection phase')
        if type(self.cooling) is not bool:
            raise ValueError('invalid connection observation')

    @classmethod
    def from_json(cls, payload: bytes) -> WorkerConnectionRequestV2:
        return _parse_request(cls, payload, 256, 'worker connection')

    def canonical_bytes(self) -> bytes:
        return _canonical(_record(self))


@dataclass(frozen=True)
class WorkerConnectionDecisionV2:
    schema_version: int
    action: str
    reason_code: str


class WorkerConnectionPort(Protocol):
    def propose(self, request: WorkerConnectionRequestV2) -> WorkerConnectionDecisionV2: ...


class PythonWorkerConnectionScheduler:
    def propose(self, request: WorkerConnectionRequestV2) -> WorkerConnectionDecisionV2:
        return WorkerConnectionDecisionV2(
            2, 'reduce_optional_work' if request.cooling else 'keep',
            'connection_cooling' if request.cooling else 'no_active_cooldown',
        )


def worker_connection_refusal(request: WorkerConnectionRequestV2) -> dict | None:
    decision = PythonWorkerConnectionScheduler().propose(request)
    if decision.action != 'reduce_optional_work':
        return None
    return {
        'scheduler_contract_version': 2,
        'scheduler_decision_digest': _decision_digest(request, decision),
        'role': 'worker', 'phase': request.phase,
        'action': decision.action, 'reason_code': decision.reason_code,
        'execution_disposition': 'not_dispatched',
        'evidence_grade': 'local_connection_observation_only',
    }


def observed_connection_refusal_phase(data: object) -> str | None:
    if not isinstance(data, dict):
        return None
    try:
        request = WorkerConnectionRequestV2(data['scheduler_contract_version'], data['phase'], True)
        expected = worker_connection_refusal(request)
        if expected is None or any(type(data.get(key)) is not type(value) or data.get(key) != value
                                   for key, value in expected.items()):
            return None
        return request.phase
    except (KeyError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class WorkerRetryRequestV3:
    """Local batch snapshot at an already permitted pristine retry boundary."""
    schema_version: int
    generation: int
    remaining_rounds: int
    required_review: bool
    pending_initial: int

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 3:
            raise ValueError('unsupported worker retry schema')
        _validate_rounds(self.generation, self.remaining_rounds, self.required_review)
        if type(self.pending_initial) is not int or not 0 <= self.pending_initial <= 64:
            raise ValueError('invalid pending initial count')

    @classmethod
    def from_json(cls, payload: bytes) -> WorkerRetryRequestV3:
        return _parse_request(cls, payload, 512, 'worker retry')

    def canonical_bytes(self) -> bytes:
        return _canonical(_record(self))


@dataclass(frozen=True)
class WorkerRetryDecisionV3:
    schema_version: int
    action: str
    reason_code: str


    def refusal_evidence(self, request: WorkerRetryRequestV3) -> dict | None:
        """Project the immutable decision; no live budget reads or authority."""
        if self.action != 'reduce_optional_work':
            return None
        return {
            'scheduler_contract_version': 3,
            'scheduler_decision_digest': _decision_digest(request, self),
            'role': 'worker', 'phase': 'safe_retry',
            'action': self.action, 'reason_code': self.reason_code,
            'generation': request.generation, 'budget_before': request.remaining_rounds,
            'budget_after': request.remaining_rounds, 'required_review': request.required_review,
            'pending_initial': request.pending_initial,
            'execution_disposition': 'not_dispatched', 'evidence_grade': 'local_admission_only',
        }

class WorkerRetryPort(Protocol):
    def propose(self, request: WorkerRetryRequestV3) -> WorkerRetryDecisionV3: ...


def retry_yields_to_peers(remaining: int, required_review: bool, peers: int) -> bool:
    """Only veto a retry the ordinary protected-budget gate would admit."""
    protected = protected_worker_rounds(required_review)
    return protected < remaining <= protected + peers


class PythonWorkerRetryScheduler:
    def propose(self, request: WorkerRetryRequestV3) -> WorkerRetryDecisionV3:
        defer = retry_yields_to_peers(request.remaining_rounds, request.required_review,
                                      request.pending_initial)
        return WorkerRetryDecisionV3(3, 'reduce_optional_work' if defer else 'keep',
                                     'peer_initial_slot_reserved' if defer else 'use_existing_admission')


def worker_retry_refusal(request: WorkerRetryRequestV3) -> dict | None:
    decision = PythonWorkerRetryScheduler().propose(request)
    return decision.refusal_evidence(request)


def observed_retry_refusal(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    try:
        request = WorkerRetryRequestV3(data['scheduler_contract_version'], data['generation'],
                                       data['budget_before'], data['required_review'], data['pending_initial'])
        expected = worker_retry_refusal(request)
        return expected is not None and all(type(data.get(k)) is type(v) and data.get(k) == v
                                            for k, v in expected.items())
    except (KeyError, TypeError, ValueError):
        return False


def progress_retry_refusal(generation: int, remaining: int, required_review: bool,
                           pending_initial: int, pending_continuation: int) -> dict | None:
    """Separate unsigned observation; never reinterpret historical retry schema 3.

    A ready continuation means a tool-response bundle, not a successful tool,
    verified finding, or permission to execute. The caller owns live admission.
    """
    _validate_rounds(generation, remaining, required_review)
    if (type(pending_initial) is not int or type(pending_continuation) is not int
            or pending_initial < 0 or pending_continuation < 1
            or pending_initial + pending_continuation > 64):
        raise ValueError('invalid progress peer counts')
    if (retry_yields_to_peers(remaining, required_review, pending_initial)
            or not retry_yields_to_peers(remaining, required_review, pending_initial + pending_continuation)):
        return None
    data = {
        'progress_schema_version': 1, 'role': 'worker', 'phase': 'safe_retry',
        'action': 'reduce_optional_work', 'reason_code': 'peer_continuation_slot_reserved',
        'generation': generation, 'budget_before': remaining, 'budget_after': remaining,
        'required_review': required_review, 'pending_initial': pending_initial,
        'pending_continuation': pending_continuation,
        'execution_disposition': 'not_dispatched', 'evidence_grade': 'local_admission_only',
    }
    return {**data, 'scheduler_decision_digest': hashlib.sha256(_canonical(data)).hexdigest()}


def observed_progress_refusal(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    try:
        expected = progress_retry_refusal(data['generation'], data['budget_before'],
                                          data['required_review'], data['pending_initial'],
                                          data['pending_continuation'])
        return expected is not None and all(type(data.get(k)) is type(v) and data.get(k) == v
                                            for k, v in expected.items())
    except (KeyError, TypeError, ValueError):
        return False
