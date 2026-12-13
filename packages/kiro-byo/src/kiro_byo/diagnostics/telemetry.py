"""Metadata-only telemetry for the KiroCrew ACP backend.

This is deliberately *not* a generic proxy usage ledger.  Kiro BYO's primary
client is KiroCrew, and these records exist to explain backend behaviour: which
provider/model actually served a Crew turn, how long the turn spent upstream or
in tools, and which token counters the upstream chose to report.

Prompt text, assistant text, tool arguments/results, API keys and full workspace
paths are never written here.
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..paths import app_home
from ..state_io import DIAGNOSTIC_MAX_ROW_BYTES, _diagnostic_tail, _append_bounded_jsonl, _clear_jsonl, _clear_unprotected_jsonl, _file_transaction_lock


@dataclass(frozen=True)
class TurnTelemetry:
    timestamp: float
    session_id: str
    outcome: str
    requested_model: str
    provider_id: str
    served_model: str
    effort: str
    total_ms: float
    first_visible_ms: float
    upstream_ms: float
    tool_ms: float
    mcp_wait_ms: float
    tool_calls: int
    native_calls: int
    tool_search_calls: int
    active_tools: int
    tool_schema_bytes: int
    stream_chunks: int
    stream_chars: int
    thinking_mode: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cache_observed_input_tokens: int | None = None
    cache_observed_read_tokens: int | None = None
    cache_usage_reported: bool = False
    cache_write_usage_reported: bool = False
    reasoning_usage_reported: bool = False
    # Current context occupancy is a different measurement from the cumulative
    # input/output counters above: the latter sum every provider round and
    # child call in one turn, while occupancy is one request's prompt plus its
    # reply. ``None`` means no exact value was supplied; the basis string says
    # why instead of inventing a meter reading.
    context_used_tokens: int | None = None
    context_window_tokens: int | None = None
    context_usage_basis: str = ""
    context_window_basis: str = ""
    # Tool overhead is split into the serialized schema payload (bytes are
    # exact for what BYO actually sends) and tool-call-related tokens, which
    # are only present when an upstream reports them separately. A byte-derived
    # token number is always labelled as an estimate.
    tool_schema_token_estimate: int | None = None
    tool_schema_token_basis: str = ""
    tool_call_tokens: int | None = None
    tool_call_token_basis: str = ""
    error_kind: str = ""
    error_category: str = ""
    # Filename/function/line only. No stack locals, secrets or prompt text.
    error_site: str = ""
    transport_retries: int = 0
    fallbacks: int = 0
    cancel_source: str = ""
    # Durable Run id is the stable correlation key between the compact turn
    # summary and the lower-level runtime event ledger. Older rows simply lack
    # it and remain readable.
    run_id: str = ""
    turn_id: str = ""
    # Routing metadata is content-free and lets Tiga learn from its own recent
    # runtime without another Router LLM. Empty values keep old/concrete turns
    # backwards compatible.
    mode_pack: str = ""
    mode_type: str = ""
    task_profile: str = ""
    # SHA-256 of the resolved data-only Type execution policy at this turn.
    # Missing on historical/concrete sessions; NOT a signed run receipt.
    policy_execution_sha256: str = ""
    # A completed ACP turn only proves its runtime control-flow ended. It is
    # NOT proof that the user's requested work passed independent acceptance.
    # Only an explicitly recorded external verifier may ever change this.
    task_verification: str = "not_evaluated"
    # Content-free aggregation of native specialist call receipts in this
    # exact turn. "outputs_reported" is NOT independently accepted task quality.
    specialist_execution_state: str = "not_observed"
    # Required child/lead execution join, not a task-quality verdict. Legacy
    # turns and concrete turns have no Graph join and remain not_observed.
    agent_join_status: str = "not_observed"
    routing_score: float = 0.0
    routing_confidence: str = ""
    # Diagnostics that explain *why* a turn used a Type/model. ``timestamp``
    # remains the completion timestamp for backward compatibility.
    started_at: float = 0.0
    completed_at: float = 0.0
    selection_kind: str = ""
    selection_source: str = ""
    selection_requested: str = ""
    # Concrete background worker route policy (empty for older/explicit rows).
    background_mode_pack: str = ""
    background_mode_type: str = ""
    thinking_preference: str = ""
    client: str = "kiro-crew"
    # Bounded, content-free feature vector recorded *with* the completed turn.
    # This is not a separate ledger: clearing or aging out a turn clears its
    # routing evidence, and dashboard results cannot outlive their source.
    route_signals: dict[str, float] | None = None
    route_diagnostics: dict[str, Any] | None = None
    # Entire scored eligible set captured at decision time, no prompt/body.
    # Historical rows before this field cannot become exact route snapshots.
    route_replay_snapshot: dict[str, Any] | None = None
    # Empty for unchanged base policy; otherwise signed active overlay event.
    overlay_sha256: str = ""
    # Explicit Crew lightweight-role provenance covers both models and forms.
    is_background_role: bool = False
    # Old first_visible_ms could be set by reasoning, not visible answer text.
    # New rows are timing from ACP prompt reception to reply enqueue, not a
    # measurement of host-side UI paint or the provider's first token.
    first_visible_basis: str = ""
    # Optional metadata, backwards-compatible with existing schema 6.
    request_source: str = ""
    request_source_basis: str = ""
    request_utility_purpose: str = ""
    request_parent_session_id: str = ""
    schema_version: int = 6
    # Display-only snapshot, not an execution or accounting identifier.
    served_model_name: str = ""
    # Optional diagnostics; historical rows have no single-call evidence.
    direct_input_tokens: int | None = None
    peak_direct_input_tokens: int | None = None
    direct_input_observations: int | None = None
    direct_usage_rounds: int | None = None
    child_input_tokens: int | None = None
    # Optional, bounded snapshot of completed direct calls. None denotes old
    # records; [] means no completed calls. Adapter arguments are not proof of
    # the provider's internal effort or its raw serialized request body.
    requested_effort_mode: str = ""
    requested_effort_level: str = ""
    reasoning_calls: list[dict[str, Any]] | None = None
    reasoning_call_count: int | None = None
    reasoning_completed_modes: list[str] | None = None
    reasoning_completed_efforts: list[str] | None = None
    reasoning_completed_preferences: list[str] | None = None
    # Display-only snapshot of the actual connection, not model developer.
    provider_name: str = ""
    provider_usage: dict[str, Any] | None = None
    decision_returned: bool | None = None
    decision_mode_pack: str = ""
    decision_mode_type: str = ""
    # Auxiliary routing/form-decision call usage. BYO's provider-round counters
    # exclude it, but Crew's PromptResponse totals (and therefore a Crew token
    # row) include it. Kept separate so neither scope is silently conflated.
    decision_usage: dict[str, int] | None = None
    # Minimal usage-only receipt, excluded from execution/learning evidence.
    accounting_only: bool = False


def _bounded_turn_payload(turn: TurnTelemetry) -> dict[str, Any]:
    """Degrade optional diagnostics before the generic journal truncates a turn.

    Retain complete replay capsules or none; a partial capsule is not replayable.
    Preserve the original generic invalid/oversized-row guard for core metadata.
    """
    payload = asdict(turn)
    route = payload.get("route_diagnostics")
    if (not isinstance(route, dict) and payload.get("route_replay_snapshot") is None
            and not payload.get("reasoning_calls") and not payload.get("provider_usage")):
        return payload

    def fits() -> bool:
        try:
            return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                                  allow_nan=False).encode("utf-8")) + 1 <= DIAGNOSTIC_MAX_ROW_BYTES
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            return False

    if fits():
        return payload
    if payload.get("reasoning_calls"):
        # New optional call details must not displace previously retained
        # replay/route evidence or authoritative usage. Summary survives.
        payload["reasoning_calls"] = []
        if fits():
            return payload
    if isinstance(route, dict):
        # Only stable selection facts survive; never relabel served as selected.
        keep = {"pack", "policy", "policy_label", "selection_source", "selected_model",
                "served_model", "form_decision", "dynamic_transitions", "planned_thinking", "planned_effort", "selected_rank",
                "eligible_models", "in_tier_models", "excluded_models_count"}
        compact = {k: v for k, v in route.items() if k in keep}
        compact.update({"details_omitted": True, "candidate_rows_reported": 0,
                        "candidate_rows_omitted": route.get("eligible_models", 0)})
        payload["route_diagnostics"] = compact
        if fits():
            return payload
    if payload.get("route_replay_snapshot") is not None:
        payload["route_replay_snapshot"] = None
        if not isinstance(payload.get("route_diagnostics"), dict):
            payload["route_diagnostics"] = {}
        payload["route_diagnostics"]["replay_omitted"] = True
    if not fits() and payload.get("provider_usage"):
        payload["provider_usage"] = None
    return payload


USAGE_BREAKDOWN_SCHEMA_VERSION = 1
# A conventional bytes-per-token heuristic, used only for an explicitly
# labelled estimate. Serialized tool schemas are dense JSON, so this is not a
# provider tokenizer and must never be reported as a measured token count.
TOOL_SCHEMA_BYTES_PER_TOKEN = 4


def _nonneg_int(value: Any) -> int | None:
    """Return an exact nonnegative int, or None for unknown/invalid values."""
    if type(value) is not int or value < 0:
        return None
    return value


def _finite_nonneg(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _share(numerator: Any, denominator: Any) -> float | None:
    top = _finite_nonneg(numerator)
    bottom = _finite_nonneg(denominator)
    if top is None or bottom is None or bottom <= 0 or top > bottom:
        # A share above 1 contradicts the counters; report unknown rather than
        # publishing an impossible cache/context ratio.
        return None
    return round(top / bottom, 6)


def estimate_tool_schema_tokens(schema_bytes: Any) -> int | None:
    """Byte-derived estimate, not a provider tokenizer measurement."""
    size = _nonneg_int(schema_bytes)
    if size is None or size <= 0:
        return None
    return max(1, math.ceil(size / TOOL_SCHEMA_BYTES_PER_TOKEN))


def build_usage_breakdown(
    turn: TurnTelemetry,
    *,
    context_used_tokens: int | None = None,
    context_window_tokens: int | None = None,
) -> dict[str, Any]:
    """Pure, bounded, content-free usage projection for one completed turn.

    The two accounting scopes are deliberately kept separate:

    * ``turn_totals`` are cumulative provider counters for every round and
      child call in the turn. Re-sending the growing prompt in later rounds is
      already included, so this must not be presented as context occupancy.
    * ``context`` is a single current-prompt measurement. Callers may pass the
      exact live values Crew uses for ``usage_update``; otherwise a value the
      runtime recorded in the telemetry row is used. Missing values stay
      ``None`` and are labelled unavailable.

    Tool schema bytes are exact for the payload BYO serialized. The token
    estimate is explicitly heuristic. Tool-call tokens are only populated when
    an upstream reports them separately; otherwise they remain unavailable
    (they are embedded in provider input/output counters and cannot be split
    without a tokenizer or provider counter).
    """
    if context_used_tokens is None:
        used = _nonneg_int(turn.context_used_tokens)
        used_basis = turn.context_usage_basis or ("turn_field" if used is not None else "unavailable")
        if used is None:
            used_basis = "unavailable"
    else:
        used = _nonneg_int(context_used_tokens)
        used_basis = "caller_supplied" if used is not None else "unavailable"

    if context_window_tokens is None:
        window = _nonneg_int(turn.context_window_tokens)
        window_basis = turn.context_window_basis or ("turn_field" if window is not None else "unavailable")
        if window is None:
            window_basis = "unavailable"
    else:
        window = _nonneg_int(context_window_tokens)
        window_basis = "caller_supplied" if window is not None else "unavailable"

    observed_input = _nonneg_int(turn.cache_observed_input_tokens)
    observed_read = _nonneg_int(turn.cache_observed_read_tokens)
    cache_reported = bool(turn.cache_usage_reported) or int(turn.cached_tokens or 0) > 0
    if (observed_input is not None and observed_read is not None
            and observed_input > 0 and observed_read <= observed_input):
        cache_share = round(observed_read / observed_input, 6)
        cache_share_basis = "provider_observed_subset"
        cache_share_denominator = observed_input
        cache_share_numerator = observed_read
    elif cache_reported:
        cache_share = _share(turn.cached_tokens, turn.input_tokens)
        cache_share_basis = "reported_tokens_share" if cache_share is not None else "unavailable"
        cache_share_denominator = int(turn.input_tokens or 0) if cache_share is not None else 0
        cache_share_numerator = int(turn.cached_tokens or 0) if cache_share is not None else 0
    else:
        cache_share = None
        cache_share_basis = "unavailable"
        cache_share_denominator = 0
        cache_share_numerator = 0

    schema_bytes = _nonneg_int(turn.tool_schema_bytes) or 0
    schema_estimate = turn.tool_schema_token_estimate
    if _nonneg_int(schema_estimate) is None:
        schema_estimate = estimate_tool_schema_tokens(schema_bytes)
    schema_basis = turn.tool_schema_token_basis or (
        "estimated_bytes_div_4" if schema_estimate is not None else "unavailable")
    call_tokens = _nonneg_int(turn.tool_call_tokens)
    call_basis = turn.tool_call_token_basis or (
        "provider_reported" if call_tokens is not None else "unavailable")

    decision = turn.decision_usage if isinstance(turn.decision_usage, dict) else None
    decision_totals: dict[str, int] | None = None
    if decision is not None:
        candidate = {
            "input_tokens": _nonneg_int(decision.get("input_tokens")) or 0,
            "output_tokens": _nonneg_int(decision.get("output_tokens")) or 0,
            "cached_read_tokens": _nonneg_int(decision.get("cached_tokens")) or 0,
            "cached_write_tokens": _nonneg_int(decision.get("cache_write_tokens")) or 0,
            "reasoning_tokens": _nonneg_int(decision.get("reasoning_tokens")) or 0,
        }
        decision_totals = candidate if any(candidate.values()) else None

    return {
        "schema_version": USAGE_BREAKDOWN_SCHEMA_VERSION,
        "kind": "turn_usage_breakdown",
        "accounting_only": bool(turn.accounting_only),
        "context": {
            "used_tokens": used,
            "window_tokens": window,
            "used_ratio": _share(used, window),
            "used_basis": used_basis,
            "window_basis": window_basis,
            # Largest exact single-call prompt observed, when the provider
            # reported one. Diagnostic only; never substituted for occupancy.
            "peak_direct_input_tokens": _nonneg_int(turn.peak_direct_input_tokens),
            "scope": "current_prompt_occupancy",
        },
        "turn_totals": {
            "input_tokens": _nonneg_int(turn.input_tokens) or 0,
            "output_tokens": _nonneg_int(turn.output_tokens) or 0,
            "cached_read_tokens": _nonneg_int(turn.cached_tokens) or 0,
            "cached_write_tokens": _nonneg_int(turn.cache_write_tokens) or 0,
            "reasoning_tokens": _nonneg_int(turn.reasoning_tokens) or 0,
            "scope": "cumulative_across_provider_rounds",
            "cache_read_reported": cache_reported,
            "cache_write_reported": bool(turn.cache_write_usage_reported),
            "reasoning_reported": bool(turn.reasoning_usage_reported),
            "excludes_decision_usage": decision_totals is not None,
        },
        "decision_usage": decision_totals,
        "cache": {
            "read_tokens": _nonneg_int(turn.cached_tokens) or 0,
            "write_tokens": _nonneg_int(turn.cache_write_tokens) or 0,
            "observed_input_tokens": observed_input,
            "observed_read_tokens": observed_read,
            "read_share": cache_share,
            "read_share_basis": cache_share_basis,
            "read_share_denominator_tokens": cache_share_denominator,
            "read_share_numerator_tokens": cache_share_numerator,
        },
        "tools": {
            "calls": _nonneg_int(turn.tool_calls) or 0,
            "native_calls": _nonneg_int(turn.native_calls) or 0,
            "search_calls": _nonneg_int(turn.tool_search_calls) or 0,
            "active_tools": _nonneg_int(turn.active_tools) or 0,
            "tool_ms": _finite_nonneg(turn.tool_ms),
            "schema_bytes": schema_bytes,
            "schema_token_estimate": schema_estimate,
            "schema_token_basis": schema_basis,
            "call_tokens": call_tokens,
            "call_token_basis": call_basis,
        },
    }


def usage_meta_payload(
    turn: TurnTelemetry,
    *,
    context_used_tokens: int | None = None,
    context_window_tokens: int | None = None,
) -> dict[str, Any]:
    """Compact ``_meta`` payload for a future ACP PromptResponse extension.

    The shape is stable and namespaced so an ACP host that does not understand
    it can ignore the whole object. No prompt or tool content is included.
    """
    breakdown = build_usage_breakdown(
        turn,
        context_used_tokens=context_used_tokens,
        context_window_tokens=context_window_tokens,
    )
    context = breakdown["context"]
    totals = breakdown["turn_totals"]
    cache = breakdown["cache"]
    tools = breakdown["tools"]
    return {
        "kiro": {
            "kind": "turn_usage",
            "schema_version": USAGE_BREAKDOWN_SCHEMA_VERSION,
            "used_tokens": context["used_tokens"],
            "window_tokens": context["window_tokens"],
            "input_tokens": totals["input_tokens"],
            "output_tokens": totals["output_tokens"],
            "cache_read_tokens": totals["cached_read_tokens"],
            "cache_write_tokens": totals["cached_write_tokens"],
            "reasoning_tokens": totals["reasoning_tokens"],
            "decision_usage": breakdown["decision_usage"],
            "tool_calls": tools["calls"],
            "tool_schema_bytes": tools["schema_bytes"],
            "tool_schema_token_estimate": tools["schema_token_estimate"],
            "tool_call_tokens": tools["call_tokens"],
            "bases": {
                "context": context["used_basis"],
                "window": context["window_basis"],
                "tool_schema_tokens": tools["schema_token_basis"],
                "tool_call_tokens": tools["call_token_basis"],
                "turn_totals": totals["scope"],
            },
            "accounting_only": breakdown["accounting_only"],
        }
    }


class TurnTelemetryStore:
    """Append/read a bounded metadata-only turn diagnostic ledger.

    The ledger is deliberately finite.  Diagnostics are for recent backend
    troubleshooting, not long-term analytics, so retaining an unbounded JSONL
    file would be both surprising to users and unnecessary disk growth.
    """

    DEFAULT_MAX_RECORDS = 500

    # Routes construct a fresh TurnTelemetryStore per request, so a per-instance
    # lock would not serialize concurrent append/trim/clear on the same file —
    # a read-then-replace could drop a just-appended line. Share one
    # lock per resolved path across all instances in this process.
    _locks: dict[str, threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, path: Path | None = None, *, max_records: int = DEFAULT_MAX_RECORDS) -> None:
        self.path = path or (app_home() / "data" / "telemetry" / "turns.jsonl")
        self.max_records = max(20, min(int(max_records), 10_000))
        try:
            key = str(self.path.resolve())
        except OSError:
            key = str(self.path)
        with TurnTelemetryStore._locks_guard:
            self._lock = TurnTelemetryStore._locks.setdefault(key, threading.Lock())

    def record(self, turn: TurnTelemetry) -> None:
        with self._lock, _file_transaction_lock(self.path):
            _append_bounded_jsonl(self.path, _bounded_turn_payload(turn), self.max_records)

    def clear(self) -> int:
        """Erase all diagnostic rows, including malformed/failed entries."""
        with self._lock, _file_transaction_lock(self.path):
            return _clear_jsonl(self.path)

    def clear_unprotected(self, *, run_ids: set[str], session_ids: set[str]) -> int:
        """Clear only history not linked to any protected recovery Run."""
        with self._lock, _file_transaction_lock(self.path):
            return _clear_unprotected_jsonl(self.path, run_ids=run_ids, session_ids=session_ids)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), self.max_records, 500))
        if not self.path.exists():
            return []
        # Read only a bounded tail so a long-running install does not make the
        # UI allocate the entire ledger.
        with self._lock:
            try:
                with self.path.open("rb") as handle:
                    raw_lines = _diagnostic_tail(handle, limit)
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for line in raw_lines:
            try:
                item = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeError):
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    @staticmethod
    def _safe_number(value: Any) -> float:
        """Legacy JSONL may contain strings or nonfinite numeric values."""
        if isinstance(value, bool):
            return 0.0
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            return 0.0
        return number if math.isfinite(number) and number >= 0 else 0.0

    @classmethod
    def _safe_count(cls, value: Any) -> int:
        # Protect summaries against broken historical counters while keeping
        # real nonnegative token counts intact.
        return int(min(cls._safe_number(value), 1_000_000_000_000))

    def summary(self, limit: int = 200, *, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        # Records dashboard shares a single bounded ledger read with its timeline.
        # Independent callers keep the original read-on-demand semantics.
        rows = self.recent(limit) if rows is None else rows[-max(1, min(int(limit), self.max_records)): ]
        success = sum(1 for row in rows if row.get("outcome") == "success")
        failed = sum(1 for row in rows if row.get("outcome") == "error")
        cancelled = sum(1 for row in rows if row.get("outcome") == "cancelled")
        interrupted = sum(1 for row in rows if row.get("outcome") == "interrupted")
        error_categories: dict[str, int] = {}
        for row in rows:
            category = str(row.get("error_category") or "").strip()
            if row.get("outcome") == "error" and category:
                error_categories[category] = error_categories.get(category, 0) + 1
        number = self._safe_number
        count = self._safe_count
        totals = [number(row.get("total_ms")) for row in rows if row.get("total_ms") is not None]
        firsts = [number(row.get("first_visible_ms")) for row in rows
                  if row.get("first_visible_basis") == "acp_reply_enqueued"
                  and number(row.get("first_visible_ms")) > 0]
        input_tokens = sum(count(row.get("input_tokens")) for row in rows)
        output_tokens = sum(count(row.get("output_tokens")) for row in rows)
        cached_tokens = sum(count(row.get("cached_tokens")) for row in rows)
        cache_write_tokens = sum(count(row.get("cache_write_tokens")) for row in rows)
        reasoning_tokens = sum(count(row.get("reasoning_tokens")) for row in rows)
        tool_calls = sum(count(row.get("tool_calls")) for row in rows)
        tool_schema_bytes = sum(count(row.get("tool_schema_bytes")) for row in rows)
        tool_schema_token_estimate = sum(count(row.get("tool_schema_token_estimate")) for row in rows)
        # Current occupancy is a point-in-time meter, not a summable counter.
        # Publish only the newest turn that carried an exact value; never add
        # context_used across turns or substitute cumulative input for it.
        context_reported_turns = 0
        last_context: dict[str, Any] | None = None
        for row in rows:
            used = count(row.get("context_used_tokens"))
            if used <= 0:
                continue
            context_reported_turns += 1
            window = count(row.get("context_window_tokens"))
            last_context = {
                "used_tokens": used,
                "window_tokens": window or None,
                "used_ratio": _share(used, window),
                "timestamp": number(row.get("timestamp")),
                "used_basis": str(row.get("context_usage_basis") or "")[:64],
                "window_basis": str(row.get("context_window_basis") or "")[:64],
            }
        # Old records predate the explicit flags. A positive counter proves the
        # provider reported it; a historical zero remains unknown rather than
        # being mislabelled as a real 0% cache hit rate.
        cache_reported_turns = sum(
            1 for row in rows
            if bool(row.get("cache_usage_reported")) or count(row.get("cached_tokens")) > 0
        )
        cache_write_reported_turns = sum(
            1 for row in rows
            if bool(row.get("cache_write_usage_reported")) or count(row.get("cache_write_tokens")) > 0
        )
        reasoning_reported_turns = sum(
            1 for row in rows
            if bool(row.get("reasoning_usage_reported")) or count(row.get("reasoning_tokens")) > 0
        )
        # The denominator must include only turns whose upstream reported cache
        # usage.  A missing cache field is UNKNOWN, not a zero cache hit.
        # Providers sometimes use different token accounting conventions; a
        # contradictory row is excluded rather than publishing >100%.
        cache_denominator = 0
        cache_numerator = 0
        cache_ratio_turns = 0
        for row in rows:
            read = count(row.get("cached_tokens"))
            reported = bool(row.get("cache_usage_reported")) or read > 0
            inp = count(row.get("input_tokens"))
            observed = row.get("cache_observed_input_tokens")
            observed_read = row.get("cache_observed_read_tokens")
            if observed is not None or observed_read is not None:
                if (type(observed) is int and type(observed_read) is int
                        and 0 <= observed_read <= observed <= inp and observed_read <= read and observed > 0):
                    cache_numerator += observed_read
                    cache_denominator += observed
                    cache_ratio_turns += 1
            elif reported and inp > 0 and read <= inp:
                cache_numerator += read
                cache_denominator += inp
                cache_ratio_turns += 1
        cache_hit_rate = (cache_numerator / cache_denominator) if cache_denominator else None
        # Rolling 24-hour buckets. Hour boundaries are relative to the current
        # hour and empty bins are explicit (no fabricated smoothing).
        now_hour = int(time.time() // 3600)
        buckets = [
            {"hour": (now_hour - 23 + i) * 3600, "requests": 0, "success": 0,
             "failed": 0, "total_ms": 0.0, "observed_ms": 0}
            for i in range(24)
        ]
        for row in rows:
            hour = int(number(row.get("timestamp")) // 3600)
            index = hour - (now_hour - 23)
            if 0 <= index < 24:
                bucket = buckets[index]
                bucket["requests"] += 1
                outcome = str(row.get("outcome") or "")
                if outcome == "success":
                    bucket["success"] += 1
                elif outcome in {"error", "failed"}:
                    bucket["failed"] += 1
                # Keep the latency trend consistent with the successful-turn
                # average above it. Cancelled/failed turns can run for a long
                # time without producing a final answer; their elapsed time is
                # diagnostic data, not a completed response latency sample.
                if outcome == "success":
                    latency = number(row.get("total_ms"))
                    if math.isfinite(latency) and latency > 0:
                        bucket["total_ms"] += latency
                        bucket["observed_ms"] += 1
        for bucket in buckets:
            bucket["avg_ms"] = (
                bucket["total_ms"] / bucket["observed_ms"]
                if bucket["observed_ms"] else None
            )
            del bucket["total_ms"]
            del bucket["observed_ms"]
        last24 = [row for row in rows if number(row.get("timestamp")) >= (now_hour - 23) * 3600]
        completed24 = [row for row in last24 if str(row.get("outcome") or "") == "success"]
        durations24 = [number(row.get("total_ms")) for row in completed24
                       if number(row.get("total_ms")) > 0]
        last24_stats = {
            "requests": len(last24),
            "success": len(completed24),
            "failed": sum(1 for row in last24 if str(row.get("outcome") or "") in {"error", "failed"}),
            "avg_total_ms": sum(durations24) / len(durations24) if durations24 else None,
            "median_upstream_ms": _median([number(row.get("upstream_ms")) for row in completed24 if number(row.get("upstream_ms")) > 0]) or None,
            "median_tool_ms": _median([number(row.get("tool_ms")) for row in completed24 if number(row.get("tool_ms")) > 0]) or None,
        }
        provider_health: dict[str, dict[str, Any]] = {}
        for row in rows:
            provider_id = str(row.get("provider_id") or "").strip()
            served_model = str(row.get("served_model") or "").strip()
            if not provider_id or not served_model:
                continue
            key = f"{provider_id}::{served_model}"
            item = provider_health.setdefault(key, {
                "provider_id": provider_id, "model": served_model, "turns": 0,
                "success": 0, "failed": 0, "cancelled": 0,
                "transport_errors": 0, "transport_retries": 0, "fallbacks": 0,
            })
            item["turns"] += 1
            outcome = str(row.get("outcome") or "")
            if outcome == "success":
                item["success"] += 1
            elif outcome == "error":
                item["failed"] += 1
            elif outcome == "cancelled":
                item["cancelled"] += 1
            if str(row.get("error_category") or "") == "transport":
                item["transport_errors"] += 1
            item["transport_retries"] += count(row.get("transport_retries"))
            item["fallbacks"] += count(row.get("fallbacks"))
        for item in provider_health.values():
            turns = int(item["turns"])
            item["success_rate"] = (float(item["success"]) / turns) if turns else 0.0

        from .resource_attribution import record_attribution, source_group, SOURCE_GROUPS
        from .utility_purpose import purpose_for_source
        sources = {}
        purposes = {}
        groups = {group: {"turns": 0, "input_tokens": 0, "output_tokens": 0} for group in SOURCE_GROUPS}
        for row in rows:
            source, _ = record_attribution(row)
            item = sources.setdefault(source, {"turns": 0, "input_tokens": 0, "output_tokens": 0})
            item["turns"] += 1
            for key in ("input_tokens", "output_tokens"):
                item[key] += count(row.get(key))
            group = groups[source_group(source)]
            group["turns"] += 1
            for key in ("input_tokens", "output_tokens"):
                group[key] += count(row.get(key))
            purpose = purpose_for_source(row.get("request_utility_purpose"), source)
            if purpose:
                bucket = purposes.setdefault(source + ":" + purpose, {"turns": 0, "input_tokens": 0, "output_tokens": 0})
                bucket["turns"] += 1
                for key in ("input_tokens", "output_tokens"):
                    bucket[key] += count(row.get(key))
        return {
            "by_request_source": sources,
            "by_request_purpose": purposes,
            "by_request_group": groups,
            "turns": len(rows),
            "success": success,
            "failed": failed,
            "cancelled": cancelled,
            "interrupted": interrupted,
            "error_categories": error_categories,
            "provider_health": sorted(
                provider_health.values(),
                key=lambda item: (-int(item["turns"]), str(item["provider_id"]), str(item["model"])),
            ),
            "median_total_ms": _median(totals),
            "median_first_visible_ms": _median(firsts),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_tokens": cached_tokens,
            "cache_write_tokens": cache_write_tokens,
            "reasoning_tokens": reasoning_tokens,
            "tool_calls": tool_calls,
            "tool_schema_bytes": tool_schema_bytes,
            "tool_schema_token_estimate": tool_schema_token_estimate,
            "tool_schema_token_basis": "estimated_bytes_div_4",
            "context_reported_turns": context_reported_turns,
            "last_context": last_context,
            "cache_usage_reported_turns": cache_reported_turns,
            "cache_write_usage_reported_turns": cache_write_reported_turns,
            "reasoning_usage_reported_turns": reasoning_reported_turns,
            # Compatibility alias: technically this is the *reported cache read
            # token share*, not a provider's request-level cache hit probability.
            "cache_hit_rate": cache_hit_rate,
            "cache_read_token_share": cache_hit_rate,
            "cache_observed_input_tokens": cache_denominator,
            "cache_observed_read_tokens": cache_numerator,
            "cache_ratio_reported_turns": cache_ratio_turns,
            "cache_ratio_denominator_tokens": cache_denominator,
            "cache_ratio_numerator_tokens": cache_numerator,
            "window": len(rows),
            "hourly": buckets,
            "last24": last24_stats,
        }


def _median(values: list[float]) -> float:
    clean = sorted(value for value in values if math.isfinite(value))
    if not clean:
        return 0.0
    middle = len(clean) // 2
    if len(clean) % 2:
        return clean[middle]
    return (clean[middle - 1] + clean[middle]) / 2.0


def now_timestamp() -> float:
    return time.time()
