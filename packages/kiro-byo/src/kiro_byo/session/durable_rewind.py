"""Protocol-neutral durable prompt rewind. Caller owns both turn locks."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable
from ..host.host_work_link import validate_work_link
from ..session.recovery_admission import durable_recovery_decision
from .session_affinity import SESSION_LEAD_KEY
from .session_events import append_lifecycle, clear_route_pin, derive_messages, truncate_messages

@dataclass(frozen=True)
class RewindResult:
    ok: bool
    reason: str = ""
    checkpoint_failed: bool = False

@dataclass(frozen=True)
class RewindPorts:
    read_run: Callable[..., Any]
    persist: Callable[..., Any]
    selected_type: Callable[..., Any]
    runtime_event: Callable[..., Any]


def rewind_durable_prompt(ports: RewindPorts, session_id: str, session: Any, config: Any,
                          resume_run_id: str, recovery_strategy: str) -> RewindResult:
    """Revalidate and rewind only after the session turn lock was acquired."""
    record = ports.read_run(resume_run_id)
    recovery = durable_recovery_decision(record, strategy=recovery_strategy or "resume")
    if (
        not recovery.safe or record is None
        or str(record.get("session_id") or "") != session_id
    ):
        return RewindResult(False, f"durable recovery is no longer safe: {recovery.reason}")
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    # A pooled Crew Worker can be rebound between turns. Resuming an old
    # Run under a different Work Ledger task would replay its original
    # prompt under the new task's identity. Check before rewinding any
    # history; a legacy Run without a link cannot prove a new binding.
    try:
        run_link = validate_work_link(metadata.get("host_work_link", {}))
        active_link = validate_work_link(getattr(session, "host_work_link", {}) or {})
    except (ValueError, TypeError):
        return RewindResult(False, "durable recovery blocked: invalid Crew work association")
    if run_link != active_link:
        return RewindResult(False, "durable recovery blocked: Crew work assignment changed")
    with session.state_lock:
        recovery_history_start = metadata.get("history_start")
        anchor = metadata.get("user_event_seq")
        events = session.events
        # Do not rewind a newer task, a compacted conversation, or a
        # damaged anchor. Repeated explicit recovery of this same Run is
        # allowed; steering/new user messages are not silently discarded.
        if (type(recovery_history_start) is not int or recovery_history_start < 0
                or type(anchor) is not int or not 0 < anchor < len(events)
                or events[anchor].get("type") != "user/message"
                or not isinstance(events[anchor].get("data", {}).get("message"), dict)
                or events[anchor - 1].get("type") != "turn/start"
                or events[anchor - 1].get("data", {}).get("history_start") != recovery_history_start):
            return RewindResult(False, "durable recovery blocked: invalid persisted transcript anchor")
        prefix = derive_messages(events[:anchor])
        if (len(prefix) != recovery_history_start
                or session.messages[:recovery_history_start] != prefix):
            return RewindResult(False, "durable recovery blocked: transcript prefix changed")
        for index in range(anchor + 1, len(events)):
            event = events[index]
            kind = event.get("type")
            data = event.get("data", {})
            if kind in {"transcript/reset", "transcript/clear", "compaction/summary"}:
                return RewindResult(False, "durable recovery blocked: transcript was reset or compacted")
            if kind == "transcript/truncate" and (type(data.get("length")) is not int
                    or data["length"] < recovery_history_start):
                return RewindResult(False, "durable recovery blocked: transcript was shortened past anchor")
            if (kind == "turn/start" and data.get("recovery_run_id") != resume_run_id
                    or kind == "user/message" and not (
                        events[index - 1].get("type") == "turn/start"
                        and events[index - 1].get("data", {}).get("recovery_run_id") == resume_run_id)):
                return RewindResult(False, "durable recovery blocked: newer user task exists")
        if len(session.messages) > recovery_history_start:
            truncate_messages(session, recovery_history_start, reason="durable_recovery_rewind")
            append_lifecycle(
                session, "run/recovery_rewind",
                {
                    "run_id": resume_run_id, "history_start": recovery_history_start,
                    "strategy": recovery_strategy or "resume",
                },
            )
        if (recovery_strategy or "").lower() == "replan":
            selected_type_for_replan = ports.selected_type(config, session.model)
            if selected_type_for_replan is not None:
                clear_route_pin(
                    session, f"{config.mode_pack}:{selected_type_for_replan}",
                    reason="durable_replan",
                )
                clear_route_pin(session, SESSION_LEAD_KEY, reason="durable_replan")
    if ports.persist(session) is False:
        # A Run may have been rewound in memory but not on disk. No new
        # provider/tool work may start until the operator reconciles it.
        return RewindResult(False, "Durable recovery checkpoint could not be saved; inspect the Run ledger", checkpoint_failed=True)
    ports.runtime_event(
        "run.recovery.rewound", session,
        data={
            "run_id": resume_run_id, "history_start": recovery_history_start,
            "strategy": recovery_strategy or "resume",
        },
    )
    return RewindResult(True)

