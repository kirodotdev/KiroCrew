"""Start now: the machine owner starts one queued chat turn ahead of fair admission.

:func:`start_now` checks the memory floor, takes a slot from :meth:`FairScheduler.force_admit`
(at most :data:`START_NOW_EXTRA_MAX` host-wide) and admits it via ``_promote`` with ``extra``.
Spec: ``docs/system-specs/modules/shared-crew.md`` (Start now).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.shared_crew.admission import TERMINAL, AcceptedWork, OperationState, ReasonCode
from kiro_crew.shared_crew.admission_gate import AdmissionEnded
from kiro_crew.shared_crew.contracts import ActionOutcome, ActionType, ActorContext
from kiro_crew.shared_crew.scheduler import (
    FORCED_BY_KEY,
    FORCED_KEY,
    START_NOW_EXTRA_MAX,
    Decision,
    ForceResult,
)

if TYPE_CHECKING:
    from kiro_crew.shared_crew.admission_gate import AdmissionService

logger = logging.getLogger(__name__)

END_SETTLE_SECS = 5.0
FORCED_OVER_KEY = "forced_over"

OUTCOME_STARTED = "started"
OUTCOME_ALREADY_STARTED = "already_started"
OUTCOME_REFUSED = "refused"
OUTCOME_FAILED = "failed"
REASON_NONE = "none"
REASON_NOT_QUEUED = "not_queued"
REASON_OWNER_ONLY = "owner_only"
REASON_APP_TOKEN = "app_token"
OVER_NONE = "none"
OVER_PRINCIPAL = "principal"
OVER_CREW = "crew"
OVER_BOTH = "both"
CALLER_DASHBOARD = "dashboard"
CALLER_APP = "app"
CALLER_INTERNAL = "internal"
_CALLERS = frozenset({CALLER_DASHBOARD, CALLER_APP, CALLER_INTERNAL})
#: The detail an unknown or foreign slot's refusal carries: its audit ``code``, not the metric's.
SLOT_NOT_FOUND: dict[str, Any] = {"code": "slot_not_found"}
#: A refused reason -> the route's ``(error, status)``; any other refusal is ``not_queued``.
START_NOW_ERRORS = {
    ReasonCode.START_NOW_LIMIT: ("two turns already started early", 429),
    ReasonCode.MEMORY_FLOOR: ("the host is low on memory", 503),
    ReasonCode.RUNTIME_ERROR: ("the turn could not be started", 500),
    ReasonCode.NOT_QUEUED: ("The requested turn is not queued on this tab.", 409),
}

#: ``(floor_gb, available_gb, cause)``; available is negative when unmeasurable.
MemoryReader = Callable[[], Awaitable[tuple[float, float, str]]]
#: Audits and counts a forced start's final outcome; see :func:`start_now`.
Recorder = Callable[["StartNowOutcome"], None]


@dataclass(frozen=True)
class StartNowOutcome:
    """What one Start now call did."""

    started: bool
    forced: bool = False
    over: tuple[str, ...] = ()
    #: Forced turns holding a slot, or None when this attempt did not measure it.
    in_use: int | None = None
    max: int = START_NOW_EXTRA_MAX
    work: AcceptedWork | None = None
    reason: ReasonCode | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    #: True when ``start_now``'s recorder already audited and counted this outcome.
    recorded: bool = False

    def start_now_usage(self) -> dict[str, int]:
        return {"in_use": self.in_use or 0, "max": self.max}


async def read_host_memory() -> tuple[float, float, str]:
    """The spawn floor and the host's free-memory reading, read in a worker thread."""
    from kiro_crew.subagent import _host_memory_reading_off_loop, _spawn_memory_floor_and_cost

    floor, _cost = await asyncio.to_thread(_spawn_memory_floor_and_cost)
    available, cause = await _host_memory_reading_off_loop(floor)
    return floor, available, cause


async def _memory_refusal(reader: MemoryReader) -> dict[str, Any] | None:
    """Why host memory refuses a forced start, or None when it allows one. Fails closed."""
    try:
        floor, available, cause = await reader()
    except Exception:  # noqa: BLE001 -- an unreadable reading refuses
        logger.debug("shared crew: start now memory read failed", exc_info=True)
        return {"memory": "unreadable"}
    from kiro_crew.subagent import MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE as USAGE_UNREADABLE

    if available < 0 or cause == USAGE_UNREADABLE:
        return {"memory": "unreadable", "cause": str(cause or "")[:64]}
    if available < floor:
        return {"memory": "below_floor"}
    return None


def caller_of(request: Any) -> str:
    """The authenticated caller type of *request*: ``app``, ``internal`` or ``dashboard``."""
    getter = getattr(request, "get", None)
    if not callable(getter):
        return CALLER_DASHBOARD
    if getter("app"):
        return CALLER_APP
    if getter("internal_auth") is True:
        return CALLER_INTERNAL
    return CALLER_DASHBOARD


def forced_in_use(service: AdmissionService) -> dict[str, int]:
    return {"in_use": service.scheduler.forced_in_use(), "max": START_NOW_EXTRA_MAX}


async def start_now(
    service: AdmissionService,
    work_id: str,
    *,
    memory_reader: MemoryReader | None = None,
    caller: str = CALLER_DASHBOARD,
    record: Recorder | None = None,
) -> StartNowOutcome:
    """Start queued chat turn *work_id* now. Safe to repeat: it leaves the queue once.

    A *caller* of ``app`` takes the apps' share of the cap (``START_NOW_APP_EXTRA_MAX``).
    Once a slot is forced, the service-owned task passes the final outcome to *record*,
    even when the caller is cancelled, and returns it with ``recorded`` set.
    """
    scheduler = service.scheduler
    live = service._live.get(work_id) if service.enabled and work_id else None

    def refused(reason: ReasonCode, **kw: Any) -> StartNowOutcome:
        work = live.work if live is not None else None
        return StartNowOutcome(
            False, reason=reason, in_use=scheduler.forced_in_use(), work=work, **kw
        )

    async def gone(**kw: Any) -> StartNowOutcome:  # ``runtime_error`` if a failed write ended it
        if live is not None and live.work.state not in TERMINAL:
            if not scheduler.is_parked(work_id):  # an end in flight settles first
                try:
                    await asyncio.wait_for(live.ended.wait(), END_SETTLE_SECS)
                except asyncio.TimeoutError:  # its end never landed: say so in the audit
                    kw["detail"] = {**kw.get("detail", {}), "queue": "end_unsettled"}
        failed = live is not None and live.work.reason is ReasonCode.RUNTIME_ERROR
        return refused(ReasonCode.RUNTIME_ERROR) if failed else refused(ReasonCode.NOT_QUEUED, **kw)

    if live is None:
        return StartNowOutcome(False, reason=ReasonCode.NOT_QUEUED)
    forced: ForceResult | None = None

    async def settle() -> StartNowOutcome:
        if live.work.state not in TERMINAL:
            with contextlib.suppress(AdmissionEnded, KeyError):  # an end may drop it from ``_live``
                await service.wait_admitted(work_id)
        if live.work.state in TERMINAL:
            return await gone()  # an expiry or cancel that won is no failure
        if forced is None:
            return StartNowOutcome(True, in_use=scheduler.forced_in_use(), work=live.work)
        return StartNowOutcome(True, True, forced.over, forced.in_use, work=live.work)

    if not scheduler.is_active(work_id):
        if not scheduler.is_queued(work_id):
            return await gone()
        memory = await _memory_refusal(memory_reader or read_host_memory)
        # ``_promote`` may admit the turn during the read: check only a still-queued one.
        if not scheduler.is_queued(work_id):
            if not scheduler.is_active(work_id):
                return await gone()
        elif not service.enabled:  # a policy refresh turned admission off during the read
            return refused(ReasonCode.NOT_QUEUED)
        elif live.ticket.lapsed(service._clock()):
            await service._end(live, OperationState.EXPIRED, reason=ReasonCode.QUEUE_EXPIRED)
            return await gone(detail={"queue": "expired"})
        elif memory is not None:
            return refused(ReasonCode.MEMORY_FLOOR, detail=memory)
        else:
            result = scheduler.force_admit(work_id, by_app=caller == CALLER_APP)
            if result.decision is Decision.REJECTED:
                return refused(result.reason or ReasonCode.START_NOW_LIMIT)
            if result.forced:
                forced = result
                extra = {
                    FORCED_KEY: True,
                    FORCED_OVER_KEY: list(result.over),
                    FORCED_BY_KEY: caller,
                }

                async def finish() -> StartNowOutcome:
                    await service._promote(work_id, extra=extra)
                    outcome = await settle()
                    if record is None:
                        return outcome
                    record(outcome)
                    return replace(outcome, recorded=True)

                # the service owns the write and its audit, so a cancelled caller skips neither
                task = asyncio.get_running_loop().create_task(finish())
                service._promotions.add(task)
                task.add_done_callback(service._promotions.discard)
                return await asyncio.shield(task)
    return await settle()


def outcome_body(outcome: StartNowOutcome) -> tuple[dict[str, Any], int]:
    """The route's JSON body and HTTP status for *outcome*."""
    usage = outcome.start_now_usage()
    if outcome.started:
        body: dict[str, Any] = {
            "started": True,
            "forced": outcome.forced,
            "start_now": usage,
            "work": outcome.work.to_public_dict() if outcome.work is not None else None,
        }
        if outcome.forced:
            body["over"] = list(outcome.over)
        return body, 200
    reason = outcome.reason if outcome.reason in START_NOW_ERRORS else ReasonCode.NOT_QUEUED
    error, status = START_NOW_ERRORS[reason]
    if reason is ReasonCode.MEMORY_FLOOR and outcome.detail.get("memory") == "unreadable":
        error = "the host memory reading is unavailable"
    if reason is ReasonCode.START_NOW_LIMIT and usage["in_use"] < usage["max"]:
        error = "an app's early start is already running"
    body = {"error": error, "code": reason.value}
    if reason is ReasonCode.START_NOW_LIMIT:
        body["start_now"] = usage
    return body, status


def over_label(over: tuple[str, ...]) -> str:
    """The metric's ``over`` value: ``none``, ``principal``, ``crew`` or ``both``."""
    if not over:
        return OVER_NONE
    if len(over) > 1:
        return OVER_BOTH
    return OVER_PRINCIPAL if over[0] == OVER_PRINCIPAL else OVER_CREW


def metric_reason(outcome: StartNowOutcome | None, refusal: str) -> str:
    """The metric's ``reason`` value, from a gate *refusal* or the outcome's code."""
    if refusal == REASON_APP_TOKEN:
        return REASON_APP_TOKEN
    if refusal:
        return REASON_OWNER_ONLY
    if outcome is None or outcome.started:
        return REASON_NONE
    known = (ReasonCode.START_NOW_LIMIT, ReasonCode.MEMORY_FLOOR, ReasonCode.RUNTIME_ERROR)
    return outcome.reason.value if outcome.reason in known else REASON_NOT_QUEUED


def metric_outcome(outcome: StartNowOutcome | None) -> str:
    if outcome is not None and outcome.reason is ReasonCode.RUNTIME_ERROR:
        return OUTCOME_FAILED
    if outcome is None or not outcome.started:
        return OUTCOME_REFUSED
    return OUTCOME_STARTED if outcome.forced else OUTCOME_ALREADY_STARTED


def _installed_in_use() -> int | None:
    """The installed service's forced count, or None when no service is installed."""
    from kiro_crew.shared_crew.admission_gate import installed_service

    service = installed_service()
    return service.scheduler.forced_in_use() if service is not None else None


def record_attempt(
    *,
    actor: ActorContext,
    caller: str,
    session_key: str = "",
    target: str = "",
    outcome: StartNowOutcome | None = None,
    refusal: str = "",
) -> None:
    """Audit, log and count one Start now attempt. *refusal* names a gate refusal. Never raises."""
    caller = caller if caller in _CALLERS else CALLER_DASHBOARD
    started = outcome is not None and outcome.started
    failed = metric_outcome(outcome) == OUTCOME_FAILED
    forced = outcome is not None and outcome.forced
    reason = metric_reason(outcome, refusal)
    over = over_label(outcome.over) if outcome is not None and forced else OVER_NONE
    in_use = outcome.in_use if outcome is not None else None
    if in_use is None:
        in_use = _installed_in_use()
    extra: dict[str, Any] = {
        "over": list(outcome.over) if outcome is not None else [],
        **({"in_use": in_use} if in_use is not None else {}),
        "max": START_NOW_EXTRA_MAX,
        "code": reason,
        "forced": forced,
        "caller": caller,
    }
    if outcome is not None and outcome.detail:
        extra.update(outcome.detail)
    if started:
        msg = "shared crew: start now %s on %s (forced=%s, over=%s, in use %s/%d)"
        logger.info(msg, target, session_key, forced, over, in_use, START_NOW_EXTRA_MAX)
    else:
        logger.info("shared crew: start now refused for %s on %s (%s)", target, session_key, reason)
    refused_as = ActionOutcome.FAILED if failed else ActionOutcome.REJECTED
    try:
        from kiro_crew.shared_crew.audit import schedule_action_audit

        schedule_action_audit(
            ActionType.START_NOW,
            session_key=session_key,
            initiator=actor,
            outcome=ActionOutcome.APPLIED if started else refused_as,
            target=target,
            extra=extra,
        )
    except Exception:  # noqa: BLE001 -- the audit must not change the answer
        logger.debug("shared crew: start now audit failed", exc_info=True)
    from kiro_crew.metrics.events import SHARED_CREW_START_NOW, emit_counter

    emit_counter(
        SHARED_CREW_START_NOW,
        {"outcome": metric_outcome(outcome), "reason": reason, "over": over, "caller": caller},
    )


__all__ = [
    "FORCED_BY_KEY",
    "FORCED_KEY",
    "FORCED_OVER_KEY",
    "SLOT_NOT_FOUND",
    "StartNowOutcome",
    "caller_of",
    "forced_in_use",
    "outcome_body",
    "read_host_memory",
    "record_attempt",
    "start_now",
]
