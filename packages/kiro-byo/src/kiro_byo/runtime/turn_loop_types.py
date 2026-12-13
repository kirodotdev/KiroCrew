"""Typed turn-loop state and directives; no provider or ACP dispatch logic.

Re-exported from turn_runner for compatibility with earlier extensions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .execution_guard import ExecutionGuard
from ..errors import DurableCheckpointError
from ..providers.base import ProviderError
from .turn_state import RoundOutcome, TurnState


class TurnRequestLimitExceeded(ProviderError):
    category = "request_budget"


MAX_PROVIDER_ROUNDS = 64
MAX_TOOL_CALLS = 256

@dataclass(frozen=True)
class _PostStageOutcome:
    text: str
    provider_id: str
    model_id: str
    usage: Any | None
    thinking: str = ""
    effort: str = ""
    elapsed_ms: float = 0.0
    applied: bool = False

@dataclass(frozen=True)
class _ProviderRoundOutcome:
    """Concrete provider result plus the small Turn Engine control summary."""

    turn: Any
    elapsed_ms: float
    control: RoundOutcome


@dataclass(frozen=True)
class _ToolBatchOutcome:
    """Aggregated effects of executing one already-emitted tool-call batch."""

    cancelled: bool = False
    steered: bool = False
    replan_requested: bool = False
    stop_requested: bool = False
    guard_reason: str = ""
    pending_replan_notice: str = ""
    novel_actions: bool = False
    tool_ms: float = 0.0
    mcp_wait_ms: float = 0.0
    native_calls: int = 0
    tool_search_calls: int = 0
    tool_search_loaded: int = 0
    uncertain: bool = False


class _LoopDirective(str, Enum):
    """Explicit control-flow edges of ``_run_provider_tool_loop``.

    The names intentionally mirror the ten historical ``continue`` branches so
    characterization tests and code review can prove that step rewind semantics
    did not change while the 0.2.2 loop is split into smaller responsibilities.
    """

    NONE = "none"
    SUBAGENTS_HAND_BACK = "subagents_hand_back"
    STEER_AFTER_INTERRUPT = "steer_after_interrupt"
    WORKER_FAILED_HAND_BACK = "worker_failed_hand_back"
    RETRY_SAME_MODEL = "retry_same_model"
    PRISTINE_FALLBACK = "pristine_fallback"
    WORKER_FINDINGS_HAND_BACK = "worker_findings_hand_back"
    QUEUED_STEER_AFTER_FINAL = "queued_steer_after_final"
    WORKER_GUARD_HAND_BACK = "worker_guard_hand_back"
    EXECUTION_GUARD_REPLAN = "execution_guard_replan"
    STEER_AFTER_TOOLS = "steer_after_tools"
    FINAL = "final"
    STOP = "stop"
    RETURN = "return"


@dataclass
class _ProviderLoopState:
    """Mutable state shared across provider/tool rounds for one user turn."""

    provider: Any
    model: Any
    mode_fallbacks: list[tuple[Any, Any]]
    relay: Any
    turn_effort: str
    turn_thinking: str
    turn_run_id: str
    turn_trace_id: str

    step: int = 0
    relay_next_role: str = "lead"
    relay_rounds: int = 0
    # TurnTokenBudget for this turn. Typed as Any to avoid a module-level
    # import cycle with turn_token_budget.py; None disables budget observation.
    token_budget: Any = None
    first_visible_at: float | None = None
    last_visible_at: float | None = None
    previous_visible_at: float | None = None
    upstream_ms: float = 0.0
    tool_ms: float = 0.0
    mcp_wait_ms: float = 0.0
    tool_calls_total: int = 0
    transport_retries_total: int = 0
    # One upstream availability observation per connection per user turn;
    # the bounded same-turn transport retry must not count as another request.
    health_failed_connections: set[tuple[str, str]] = field(default_factory=set)
    fallbacks_total: int = 0
    # A rejected lead deployment must not be revived as a detached reviewer.
    failed_review_deployments: set[tuple[str, str]] = field(default_factory=set)
    side_effect_risk_seen: bool = False
    side_effect_classes_seen: set[str] = field(default_factory=set)
    execution_guard_halted: bool = False
    execution_guard_reason: str = ""
    pending_replan_notice: str = ""
    # One-shot, turn-local notice merged into the next provider round's replan
    # feedback. It is never persisted, so a budget hint cannot leak across turns.
    pending_turn_notice: str = ""
    # Ephemeral feedback: only admitted/completed tool batches may set it.
    dynamic_feedback: str = ""
    dynamic_read_batches: int = 0
    dynamic_effort: str = ""
    dynamic_effort_deployment: tuple[str, str] = ("", "")
    dynamic_switches: int = 0
    dynamic_transitions: list[dict[str, Any]] = field(default_factory=list)
    execution_guard: ExecutionGuard = field(default_factory=ExecutionGuard)
    native_tool_calls_total: int = 0
    tool_search_calls_total: int = 0
    tool_search_loaded_total: int = 0
    tool_schema_bytes: int = 0
    active_tools_count: int = 0
    stream_chunks: int = 0
    stream_chars: int = 0
    max_chunk_chars: int = 0
    max_gap_ms: float = 0.0
    round_text_parts: list[str] = field(default_factory=list)
    round_reasoning_emitted: bool = False
    # Separately logged decision receipt is included only in ACP turn totals.
    decision_usage: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cache_observed_input_tokens: int = 0
    cache_observed_read_tokens: int = 0
    cache_usage_reported: bool = False
    cache_write_usage_reported: bool = False
    reasoning_usage_reported: bool = False
    # Direct model receipts, excluding aggregated child-session usage. A
    # missing input counter cannot establish a per-call peak or sample.
    direct_input_tokens: int = 0
    peak_direct_input_tokens: int | None = None
    direct_input_observations: int = 0
    direct_usage_rounds: int = 0
    child_input_tokens: int | None = None
    # Latest exact active-lead occupancy from one provider receipt. A
    # point-in-time meter, never a summable turn counter; zero means no exact
    # value was reported, so the telemetry basis stays ``unavailable``.
    context_used_tokens: int = 0
    context_window_tokens: int = 0
    provider_usage: dict[str, dict[str, Any]] = field(default_factory=dict)
    served_model_id: str = ""
    served_provider_id: str = ""
    telemetry_recorded: bool = False
    terminal_record_committed: bool = False
    final_text: str = ""
    # A planned post-stage review may rewrite ``final_text`` after the primary
    # round. Incremental delivery cannot retract the pre-review body, so the
    # turn must stay final-only whenever a reviewer is scheduled.
    visible_streaming_blocked: bool = False
    observed_thinking_modes: set[str] = field(default_factory=set)
    observed_efforts: set[str] = field(default_factory=set)
    turn_state: TurnState = field(default_factory=TurnState)
    # Snapshot request settings and completed direct adapter calls, not stream
    # events. The existing round budget bounds this list independently of logs.
    requested_effort_mode: str = ""
    requested_effort_level: str = ""
    reasoning_calls: list[dict[str, Any]] = field(default_factory=list)
    reasoning_call_count: int = 0
    reasoning_completed_modes: set[str] = field(default_factory=set)
    reasoning_completed_efforts: set[str] = field(default_factory=set)
    reasoning_completed_preferences: set[str] = field(default_factory=set)

    def observe_reasoning_call(self, *, provider: Any, model: Any, role: str,
                               stage: str, thinking: str, effort: str, thinking_preference: str | None = None) -> None:
        from ..cardinal.reasoning_control import effort_is_active, transport_effort_level
        level = transport_effort_level(model, thinking, effort)
        effective_effort = level or ("inactive" if not effort_is_active(model, thinking) else "default")
        preference = str((getattr(model, "thinking_preference", "") if thinking_preference is None else thinking_preference) or "")[:16]
        self.reasoning_call_count += 1
        self.reasoning_completed_modes.add(thinking or "default")
        self.reasoning_completed_efforts.add(effective_effort)
        if preference:
            self.reasoning_completed_preferences.add(preference)
        provider_id, model_id = str(provider.id), str(model.model_id)
        # Never silently truncate deployment identity. Keep aggregate controls
        # even when a very long identity cannot fit the per-call detail budget.
        if (len(self.reasoning_calls) >= MAX_PROVIDER_ROUNDS
                or len(provider_id.encode("utf-8", errors="replace")) > 256
                or len(model_id.encode("utf-8", errors="replace")) > 256):
            return
        self.reasoning_calls.append({
            "index": self.reasoning_call_count,
            "provider_id": provider_id, "model_id": model_id,
            "role": str(role)[:32], "stage": str(stage)[:32],
            "thinking_preference": preference,
            "thinking": thinking or "default", "effort": effective_effort,
        })

    @property
    def provider_rounds_total(self) -> int:
        """Legacy read name for the single budget/receipt attempt counter."""
        return self.turn_state.provider_rounds

    @provider_rounds_total.setter
    def provider_rounds_total(self, value: int) -> None:
        """Preserve direct assignment by older internal fixtures/extensions."""
        self.turn_state.provider_rounds = value

    def observe_provider_usage(self, provider_id: str, receipt: dict[str, Any]) -> None:
        if provider_id and receipt.get("completed_rounds"):
            from ..providers.usage_receipt import merge_receipt
            merge_receipt(self.provider_usage.setdefault(provider_id, {}), receipt)

    def add_usage(self, usage: Any, *, aggregate: bool | None = None) -> None:
        """Accumulate provider, reviewer and child usage with identical semantics.

        A child reports a dictionary, while model adapters return UsageInfo.
        Missing counters stay unknown rather than being treated as reported zero.
        """
        from ..providers.base import cache_observation
        eligible, cached = cache_observation(usage)
        self.cache_observed_input_tokens += eligible
        self.cache_observed_read_tokens += cached
        read = usage.get if isinstance(usage, dict) else lambda key, default=0: getattr(usage, key, default)
        # Legacy dictionaries are child aggregates; callers may specify the
        # provenance explicitly. Never interpret a child's sum as one request.
        aggregate = isinstance(usage, dict) if aggregate is None else aggregate
        inp = read("input_tokens", 0)
        if aggregate:
            if type(inp) is int and inp > 0:
                self.child_input_tokens = (self.child_input_tokens or 0) + inp
        else:
            self.direct_usage_rounds += 1
            if type(inp) is int and inp > 0:
                self.direct_input_tokens += inp
                self.direct_input_observations += 1
                self.peak_direct_input_tokens = max(self.peak_direct_input_tokens or 0, inp)
        for field_name in (
            "input_tokens", "output_tokens", "cached_tokens",
            "cache_write_tokens", "reasoning_tokens",
        ):
            setattr(self, field_name, getattr(self, field_name) + int(read(field_name, 0) or 0))
        for source, target in (
            ("cached_tokens_reported", "cache_usage_reported"),
            ("cache_write_tokens_reported", "cache_write_usage_reported"),
            ("reasoning_tokens_reported", "reasoning_usage_reported"),
        ):
            setattr(self, target, getattr(self, target) or bool(read(source, False)))


@dataclass(frozen=True)
class _ProviderRoundContext:
    provider: Any
    model: Any
    role: str
    stage: str
    effort: str
    thinking: str
    reasoning_signals: Any
    tools: list[dict[str, Any]]
    replan_notice: str = ""
