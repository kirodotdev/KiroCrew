"""The event-routing core: envelope, outcome, ports, registry, router, recorders, policies.

Depends on nothing outside itself and the standard library
(``test/test_event_core_boundaries.py``). Sources and handlers adapt to it;
it never adapts to them.
"""

from kiro_crew.event_core.envelope import (
    EVENT_VERSION,
    KIND_DUE,
    Event,
    due,
    event,
    occurrence_id,
)
from kiro_crew.event_core.outcome import ACCEPTED, ERROR, REFUSED, Outcome
from kiro_crew.event_core.policies import DeferWhenBusy, FirstMatch, SkipWhenBusy
from kiro_crew.event_core.ports import (
    BusyPolicy,
    DispatchPolicy,
    DueSink,
    Handler,
    LoopDrivesQuery,
    OutcomeRecorder,
    RuntimePort,
)
from kiro_crew.event_core.recorder import FanoutRecorder, LogRecorder, MemoryRecorder
from kiro_crew.event_core.registry import Binding, BindingRegistry
from kiro_crew.event_core.router import (
    DIAGNOSTIC_ID_MAX,
    NO_ROUTE,
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED,
    OUTCOME_FAILED,
    OUTCOME_REFUSED,
    OUTCOME_UNROUTED,
    STAGES,
    Attempt,
    EventRouter,
    NullRuntime,
    ShadowReading,
    ShadowStats,
    diagnostic_id,
)

__all__ = [
    "ACCEPTED",
    "DIAGNOSTIC_ID_MAX",
    "ERROR",
    "EVENT_VERSION",
    "KIND_DUE",
    "NO_ROUTE",
    "OUTCOME_CANCELLED",
    "OUTCOME_COMPLETED",
    "OUTCOME_FAILED",
    "OUTCOME_REFUSED",
    "OUTCOME_UNROUTED",
    "REFUSED",
    "STAGES",
    "Attempt",
    "Binding",
    "BindingRegistry",
    "BusyPolicy",
    "DeferWhenBusy",
    "DispatchPolicy",
    "DueSink",
    "Event",
    "EventRouter",
    "FanoutRecorder",
    "FirstMatch",
    "Handler",
    "LogRecorder",
    "LoopDrivesQuery",
    "MemoryRecorder",
    "NullRuntime",
    "Outcome",
    "OutcomeRecorder",
    "RuntimePort",
    "ShadowReading",
    "ShadowStats",
    "SkipWhenBusy",
    "diagnostic_id",
    "due",
    "event",
    "occurrence_id",
]
