"""Read-only unified Records projection over existing bounded ledgers.

No new writable datastore, no changes to adaptive route evidence, and never
mutates the recovery/fencing ledger. Counts describe retained records, not an
unbounded lifetime total. Runtime Trace content is never re-exported here.
"""
from __future__ import annotations

import json
import math
import time
from typing import Any

from ..session.durable_runs import AgentStateStore, DurableRunStore
from ..learned_tiers import LearnedTierStore
from ..paths import SESSION_RECORDS, app_home
from .run_history_purge import idle_history_fence
from .runtime_trace import RuntimeTraceStore
from ..state_io import _atomic_json_write, _clear_jsonl, _file_transaction_lock, _require_owned_paths, DIAGNOSTIC_MAX_BYTES, DIAGNOSTIC_MAX_ROW_BYTES
from .telemetry import TurnTelemetryStore
from .resource_attribution import public_attribution, record_form
from .record_revision import records_revision_snapshot

_RECOVERY_STATES = frozenset({"pending_restart", "resuming", "retrying", "replanning", "unknown_side_effect"})
_TERMINAL = frozenset({"completed", "failed", "cancelled"})


# This is a BYO-only display watermark, not a request/Run audit or Crew data.
# It prevents stale Crew Cron summaries from masquerading as a *new* failure
# in the BYO task console after a confirmed complete BYO history purge.
def full_clear_timestamp() -> float:
    path = app_home() / "data" / "telemetry" / "last_full_clear.json"
    try:
        _require_owned_paths(app_home(), path)
        row = json.loads(path.read_text(encoding="utf-8"))
        stamp = float(row["at"]) if isinstance(row, dict) else 0.0
        return stamp if math.isfinite(stamp) and 0 < stamp <= time.time() + 5 else 0.0
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return 0.0


def is_recovery_run(run: dict[str, Any]) -> bool:
    return (any(int(run.get(k) or 0) > 0 for k in ("retry_count", "resume_count", "replan_count"))
            or str(run.get("recovery_state") or "") in _RECOVERY_STATES)


def _event_time(row: dict[str, Any], key: str = "timestamp") -> float:
    try:
        return max(0.0, float(row.get(key) or 0.0))
    except (ValueError, TypeError, OverflowError):
        return 0.0


def _is_route_event(row: dict[str, Any]) -> bool:
    # A truncation marker is evidence of loss, not a retained decision.
    return row.get("event") == "model.route.selected" and not row.get("record_truncated")


def _public_event(row: dict[str, Any]) -> dict[str, Any]:
    """Whitelist event metadata only; never return trace data or content."""
    event = str(row.get("event") or "")[:128]
    selected = _is_route_event(row)
    details = row.get("data") if isinstance(row.get("data"), dict) else {}
    return {
        "kind": "routing" if selected else "runtime",
        "timestamp": _event_time(row),
        "event": event,
        "session_id": str(row.get("session_id") or "")[:160],
        "turn_id": str(row.get("turn_id") or "")[:160],
        "run_id": str(row.get("run_id") or "")[:160],
        # These are known catalog identifiers; do not reflect arbitrary error,
        # tool or prompt metadata in a summary listing.
        "mode": str(details.get("pack") or "")[:64] if selected else "",
        "type": str(details.get("policy") or "")[:64] if selected else "",
        "model": str(details.get("resolved_model") or "")[:128] if selected else "",
    }


def _public_turn(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "turn", "timestamp": _event_time(row, "completed_at") or _event_time(row),
        "event": "turn." + str(row.get("outcome") or "unknown")[:32],
        "session_id": str(row.get("session_id") or "")[:160],
        "turn_id": str(row.get("turn_id") or "")[:160],
        "run_id": str(row.get("run_id") or "")[:160],
        "mode": str(row.get("mode_pack") or "")[:64],
        "type": str(row.get("mode_type") or "")[:64],
        "model": str(row.get("served_model") or "")[:128],
        "duration_ms": row.get("total_ms"),
        "request_form": record_form(row),
    }


def _public_run(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "recovery", "timestamp": _event_time(row, "updated_at"),
        "event": "run." + str(row.get("recovery_state") or row.get("status") or "unknown")[:64],
        "session_id": str(row.get("session_id") or "")[:160],
        "turn_id": "", "run_id": str(row.get("run_id") or "")[:160],
        "mode": str(row.get("mode") or "")[:64],
        "type": str(row.get("selection") or "")[:128],
        "model": "", "status": str(row.get("status") or "")[:32],
    }


def _turn_route_events(turns: list[dict], trace_rows: list[dict]) -> list[dict]:
    """Project genuine Type decisions retained after the trace window rolls over."""
    selected = [row for row in trace_rows if _is_route_event(row)]
    seen_turns = {row["turn_id"] for row in selected if row.get("turn_id")}
    legacy_runs = {row["run_id"] for row in selected if row.get("run_id") and not row.get("turn_id")}
    events = []
    for turn in turns:
        route = turn.get("route_diagnostics")
        if not isinstance(route, dict) or not route.get("pack") or not route.get("policy"):
            continue
        if turn.get("turn_id") in seen_turns or turn.get("run_id") in legacy_runs:
            continue
        model = route.get("selected_model")
        if not isinstance(model, dict) or not model.get("model") or not model.get("provider_id"):
            continue
        data = {key: str(route[key])[:128] for key in ("pack", "policy", "policy_label") if route.get(key)}
        data["provider_id"] = str(model["provider_id"])[:128]
        data["resolved_model"] = str(model["model"])[:128]
        if isinstance(route.get("selection_source"), str):
            data["selection_source"] = route["selection_source"][:64]
        if isinstance(route.get("form_decision"), dict):
            data["form_decision"] = route["form_decision"]
        if isinstance(route.get("dynamic_transitions"), list):
            data["dynamic_transitions"] = route["dynamic_transitions"][:17]
        # Preserve only explicit route-time metadata; never infer it from a
        # completed turn's possibly mixed thinking/effort or fallback model.
        for key in ("planned_thinking", "planned_effort"):
            value = route.get(key)
            if isinstance(value, str) and 0 < len(value) <= 64:
                data[key] = value
        signals = turn.get("route_signals")
        if isinstance(signals, dict):
            data["signals"] = {key: value for key, value in signals.items()
                               if key in {"complexity", "breadth", "parallelizability", "risk", "verification_value"}
                               and type(value) in (int, float) and 0 <= value <= 1}
        audit = data.get("form_decision", {})
        route_at = _event_time(audit, "route_selected_at") or _event_time(audit, "completed_at")
        data["timestamp_basis"] = "route_or_decision" if route_at else "turn_completion_only"
        events.append({
            "event": "model.route.selected", "timestamp": route_at or _event_time(turn),
            "turn_id": str(turn.get("turn_id") or "")[:160],
            "run_id": str(turn.get("run_id") or "")[:160], "data": data,
        })
    return events


def records_snapshot(*, limit: int = 100, kind: str = "", mode: str = "",
                     turns: list[dict[str, Any]] | None = None,
                     trace_rows: list[dict[str, Any]] | None = None,
                     run_rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A bounded, content-free snapshot of all retained record families.

    No reader claims a consistent cross-ledger transaction. The snapshot can
    observe a new event in one ledger before its related Turn is appended.
    """
    limit = max(1, min(int(limit), 200))
    kind = str(kind or "").lower().strip()
    if kind and kind not in {"turn", "routing", "runtime", "recovery"}:
        raise ValueError("invalid record kind")
    mode = str(mode or "").strip().lower()
    if len(mode) > 64:
        raise ValueError("mode filter is too long")
    telemetry = TurnTelemetryStore()
    traces = RuntimeTraceStore()
    durable = DurableRunStore()
    # Each source already has a finite retention limit. Read that retained
    # window before merging, otherwise sparse events vanish from the timeline.
    turns = telemetry.recent(telemetry.max_records) if turns is None else turns
    trace_rows = traces.retained_snapshot() if trace_rows is None else trace_rows
    run_rows = durable.list(limit=500) if run_rows is None else run_rows
    recovered = [r for r in run_rows if is_recovery_run(r)]
    # Match the clear policy exactly: failed/cancelled and uncertain Runs must
    # not be silently represented as deletable history.
    protected = sum(1 for r in run_rows if not DurableRunStore._safe_to_clear(r))
    turn_routes = _turn_route_events(turns, trace_rows)
    events = ([_public_turn(x) for x in turns]
              + [_public_event(x) for x in trace_rows]
              + [_public_event(x) for x in turn_routes]
              + [_public_run(x) for x in recovered])
    if kind:
        events = [e for e in events if e["kind"] == kind]
    if mode:
        events = [e for e in events if e["mode"].lower() == mode]
    events.sort(key=lambda item: item["timestamp"], reverse=True)
    routes_count = sum(1 for row in trace_rows if _is_route_event(row))
    # User-facing events are a projection over the retained raw journal.
    # Grouping is presentation-only: it neither removes nor rewrites events.
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in trace_rows:
        run_id = str(row.get("run_id") or "")[:160]
        turn_id = str(row.get("turn_id") or "")[:160]
        session_id = str(row.get("session_id") or "")[:160]
        event = str(row.get("event") or "unknown")[:128]
        if run_id:
            group_type, key = "run", run_id
        elif turn_id:
            group_type, key = "turn", turn_id
        elif session_id:
            group_type, key = "session", session_id
        else:
            group_type, key = "event", event
        group = groups.setdefault((group_type, key), {
            "group_type": group_type, "group_id": key,
            "session_id": session_id, "turn_id": turn_id, "run_id": run_id,
            "count": 0, "first_at": None, "last_at": 0.0,
            "event_types": {},
        })
        timestamp = _event_time(row)
        group["count"] += 1
        group["first_at"] = min(group["first_at"], timestamp) if group["first_at"] is not None else timestamp
        group["last_at"] = max(group["last_at"], timestamp)
        group["event_types"][event] = group["event_types"].get(event, 0) + 1
    runtime_groups = sorted(groups.values(), key=lambda item: item["last_at"], reverse=True)[:100]
    return {
        "runtime_groups": runtime_groups,
        "summary": {
            "turns": len(turns),
            "routing": routes_count + len(turn_routes),
            "runtime": len(trace_rows) - routes_count,
            "recovery": len(recovered),
            "protected_runs": protected,
            "runs_loaded": len(run_rows),
            # The run listing is page-bounded. Never present a saturated
            # page's protected count as an exhaustive global count.
            "run_page_saturated": len(run_rows) >= 500,
            "scope": "retained",
            "trace_mode": traces.mode,
            "retention": {"turns": telemetry.max_records, "runtime": traces.max_records,
                          "diagnostic_max_bytes_per_file": DIAGNOSTIC_MAX_BYTES,
                          "diagnostic_max_row_bytes": DIAGNOSTIC_MAX_ROW_BYTES,
                          "runs_page_limit": 500},
        },
        "events": events[:limit], "has_more": len(events) > limit,
        "consistency": "eventual",
    }



def project_records_dashboard(usage_projection, *, limit: int = 100) -> dict[str, Any]:
    """One bounded disk pass for the four Records tabs/side panels.

    The old UI issued four concurrent HTTP reads, decoding the same Run files
    three times and the same trace/telemetry twice. Keep all legacy endpoints
    intact for external callers, but share read-only inputs for the App view.
    """
    from .work_trace import work_trace_snapshot
    from .runtime_observations import retained_execution_evidence

    limit = max(1, min(int(limit), 200))
    before = records_revision_snapshot()["revision"]
    telemetry = TurnTelemetryStore()
    traces = RuntimeTraceStore()
    durable = DurableRunStore()
    turns = telemetry.recent(telemetry.max_records)
    trace_rows = traces.retained_snapshot()
    run_rows = durable.list(limit=500)
    records = records_snapshot(limit=limit, turns=turns, trace_rows=trace_rows, run_rows=run_rows)
    usage = usage_projection(turns, trace_rows)
    diagnostics = {
        "usage_summary": usage["total"],
        "summary": telemetry.summary(telemetry.max_records, rows=turns),
        "turns": [public_attribution(row) for row in turns[-50:]],
        "runs": [DurableRunStore.public_record(record) for record in run_rows[:50]],
        "retention_limit": telemetry.max_records,
    }
    trace = {
        "status": traces.status(),
        "events": sorted(
            [row for row in trace_rows if _is_route_event(row)]
            + _turn_route_events(turns, trace_rows), key=_event_time,
        )[-100:],
    }
    work = work_trace_snapshot(limit=50, rows=run_rows)
    evidence = retained_execution_evidence(trace_rows, turns)
    after = records_revision_snapshot()["revision"]
    # Returning the *old* marker after a concurrent write forces another read
    # at the next short poll; a partially overlapped snapshot is never final.
    return {
        "revision": before if before != after else after,
        "unstable": before != after or after == "unavailable",
        "records": records, "diagnostics": diagnostics, "trace": trace, "work": work,
        "execution_evidence": evidence,
    }

def clear_record_history(*, scope: str = "all", confirm_full: bool = False) -> dict[str, Any]:
    """Clear BYO history without touching configuration or Crew-owned tasks.

    ``all`` is an explicit irreversible purge of *all terminal* Runs,
    including failed/cancelled/uncertain runs and their telemetry/traces.
    Other scopes retain the conservative, recovery-aware deletion contract.
    A shared admission fence excludes active and newly arriving Turns from
    full purge. Only learned-tier audit events are history; effective learned
    tiers remain routing state. Files are cleared in order, so interrupted
    deletion is retryable.
    """
    if scope not in {"all", "turns", "trace", "safe_runs"}:
        raise ValueError("invalid records clear scope")
    ledger = DurableRunStore()
    removed = {"turns": 0, "trace_events": 0, "safe_runs": 0}
    derived = {}
    if scope == "all":
        if not confirm_full:
            raise ValueError("full history clear requires explicit confirmation")
        home = app_home()
        turns, traces = TurnTelemetryStore(), RuntimeTraceStore()
        tasks, learned = AgentStateStore(), LearnedTierStore()
        native_audit = home / "data" / "audit" / "native_tools.jsonl"
        clear_marker = home / "data" / "telemetry" / "last_full_clear.json"
        session_root = home / SESSION_RECORDS
        _require_owned_paths(home, ledger.root, session_root, turns.path, traces.path,
                             tasks.path, learned.path, native_audit, clear_marker)
        stage = "run admission"
        try:
            with idle_history_fence(ledger, session_root) as idle:
                stage = "runs"
                removed["safe_runs"] = ledger._purge_history_locked(idle)
                stage = "requests"
                removed["turns"] = turns.clear()
                stage = "runtime events"
                removed["trace_events"] = traces.clear()
                stage = "finished task projections"
                derived["finished_tasks"] = tasks.clear_history()
                stage = "model-learning audit"
                derived["learned_audit_events"] = learned.clear_history()
                stage = "native tool audit"
                with _file_transaction_lock(native_audit):
                    derived["native_audit_events"] = _clear_jsonl(native_audit)
                # Observe the zero-history postcondition before opening the
                # admission fence to new Turns. Outside the fence, a new task
                # can legitimately create new history immediately.
                after = records_snapshot(limit=1)["summary"]
                if all(after[key] == 0 for key in ("turns", "routing", "runtime", "recovery", "runs_loaded")):
                    stage = "task history view watermark"
                    _atomic_json_write(clear_marker, {"at": time.time()})
        except OSError as exc:
            detail = exc.strerror or type(exc).__name__
            raise ValueError(f"history clear stopped at {stage}: {detail}. Re-read records and retry full clear.") from exc
    else:
        rows = ledger.list(limit=500)
        if len(rows) >= 500 and scope in {"turns", "trace"}:
            raise ValueError("recovery Run window is saturated; cannot safely clear linked history")
        protected = [row for row in rows if not DurableRunStore._safe_to_clear(row)]
        run_ids = {str(row.get("run_id")) for row in protected if row.get("run_id")}
        session_ids = {str(row.get("session_id")) for row in protected if row.get("session_id")}
        if scope == "turns":
            removed["turns"] = TurnTelemetryStore().clear_unprotected(
                run_ids=run_ids, session_ids=session_ids)
        elif scope == "trace":
            removed["trace_events"] = RuntimeTraceStore().clear_unprotected(
                run_ids=run_ids, session_ids=session_ids)
        else:
            removed["safe_runs"] = ledger.clear()
    if scope != "all":
        after = records_snapshot(limit=1)["summary"]
    verified_empty = (scope == "all" and all(after[key] == 0 for key in
                      ("turns", "routing", "runtime", "recovery", "runs_loaded")))
    return {
        "cleared": True, "scope": scope, "removed": removed,
        **({"removed_derived": derived} if scope == "all" else {}),
        "remaining": {"turns": after["turns"], "routing": after["routing"],
                      "runtime": after["runtime"], "recovery": after["recovery"],
                      "runs": after["runs_loaded"], "protected_runs": after["protected_runs"]},
        "verified_empty": verified_empty if scope == "all" else None,
        "retained_protected_runs": after["protected_runs"],
        "run_page_saturated": after["run_page_saturated"],
        "consistency": "eventual", "not_atomic": True,
    }
