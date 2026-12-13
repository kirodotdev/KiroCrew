"""Provider-neutral inference contracts for Kiro BYO.

ACP/session/tool orchestration must not depend on one upstream wire format.  A
provider adapter is responsible only for model transport: encode messages/tools,
stream visible text, report usage, and yield promptly to host interruption.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec, ProviderSpec


class ProviderError(RuntimeError):
    """Provider response/runtime failure normalized at the adapter boundary."""

    category = "provider"
    retryable = False
    retry_after_seconds: float | None = None
    outcome_unknown = False
    credential_failover_allowed = False  # Explicit upstream 401 only; never a host permission bypass.

    def __init__(self, message: str, *, failover_allowed: bool = True) -> None:
        super().__init__(message)
        # An invalid explicit setting must not be hidden by selecting a model
        # whose behavior differs from the user's configured contract.
        self.failover_allowed = failover_allowed


class ProviderTransportError(ProviderError):
    """Transient network/HTTP-body transport failure before protocol completion."""

    category = "transport"
    retryable = True
    # Optional content-free observation supplied by the shared HTTP reader.
    transport_phase: str = ""
    stream_lines_received: int | None = None
    stream_bytes_received: int | None = None


class ProviderTimeoutError(ProviderTransportError):
    category = "timeout"


class ProviderInterrupted(ProviderError):
    """An in-flight provider request was interrupted by cancel/steer."""

    category = "control"
    retryable = False

    def __init__(self, partial_text: str = "") -> None:
        super().__init__("upstream turn interrupted by host control-plane request")
        self.partial_text = partial_text


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments_text: str

    def validated_arguments(self) -> dict[str, Any]:
        """Accept only a complete JSON object before a tool is dispatched."""
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key in tool arguments")
                result[key] = value
            return result

        def finite_number(value: str) -> float:
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("non-finite number in tool arguments")
            return number

        try:
            parsed = json.loads(self.arguments_text, object_pairs_hook=unique_pairs,
                                parse_float=finite_number, parse_constant=finite_number)
        except RecursionError as exc:
            raise ValueError("tool arguments are nested too deeply") from exc
        if not isinstance(parsed, dict):
            raise ValueError("tool arguments must be a JSON object")
        return parsed

    def arguments(self) -> dict[str, Any]:
        if not self.arguments_text.strip():
            return {}
        try:
            parsed = json.loads(self.arguments_text)
        except json.JSONDecodeError:
            return {"_raw": self.arguments_text}
        return parsed if isinstance(parsed, dict) else {"value": parsed}


@dataclass(frozen=True)
class UsageInfo:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    # Distinguish "provider reported zero" from "provider did not expose this
    # counter". Diagnostics should never present unknown cache support as 0%.
    cached_tokens_reported: bool = False
    cache_write_tokens_reported: bool = False
    reasoning_tokens_reported: bool = False


def cache_observation(usage: Any) -> tuple[int, int]:
    """Return (eligible input, cache-read) for a reported, consistent observation.

    Child reports carry their own aggregate eligibility; unknown rounds must
    never dilute the denominator. Old single-request UsageInfo stays supported.
    """
    get = usage.get if isinstance(usage, dict) else lambda key, default=None: getattr(usage, key, default)
    inp, read = get("input_tokens", 0), get("cached_tokens", 0)
    if not (type(inp) is int and type(read) is int and inp >= 0 and read >= 0):
        return 0, 0
    observed = get("cache_observed_input_tokens")
    observed_read = get("cache_observed_read_tokens")
    if observed is not None or observed_read is not None:
        if (type(observed) is int and type(observed_read) is int
                and 0 <= observed_read <= observed <= inp and observed_read <= read):
            return observed, observed_read
        return 0, 0
    if inp > 0 and read <= inp and (get("cached_tokens_reported", False) or read > 0):
        return inp, read
    return 0, 0


@dataclass(frozen=True)
class ChatTurn:
    text: str
    tool_calls: tuple[ToolCall, ...] = ()
    usage: UsageInfo = UsageInfo()
    served_model: str = ""
    # Opaque, provider-authentic continuation data (reasoning signatures/items,
    # tool-use blocks, etc.). The session stores this next to the provider-neutral
    # assistant message so native adapters can replay it exactly on later turns.
    provider_context: dict[str, Any] | None = None


def matching_context(message: dict[str, Any], provider: "ProviderSpec") -> dict[str, Any] | None:
    """Return native replay data only from the exact originating connection.

    Compare uncoerced identities so malformed/cross-provider annotations can
    never become trusted continuation state through string coercion.
    """
    raw = message.get("_kiro_provider_context")
    if not isinstance(raw, dict) or raw.get("provider_id") != provider.id or raw.get("transport") != provider.type:
        return None
    data = raw.get("data")
    return data if isinstance(data, dict) else None


class ProviderAdapter(Protocol):
    """Wire adapter selected from ``ProviderSpec.type``."""

    transport: str

    def completion_turn(
        self,
        provider: "ProviderSpec",
        model_id: str,
        messages: list[dict[str, Any]],
        on_text: Callable[[str], None],
        *,
        on_reasoning: Callable[[str], None] | None = None,
        reasoning_effort: str | None = None,
        thinking_mode: str = "",
        model: "ModelSpec | None" = None,
        cache_key: str = "",
        tools: list[dict[str, Any]] | None = None,
        should_interrupt: Callable[[], bool] | None = None,
    ) -> ChatTurn: ...

    def completion(
        self,
        provider: "ProviderSpec",
        model_id: str,
        messages: list[dict[str, Any]],
        on_text: Callable[[str], None],
        *,
        on_reasoning: Callable[[str], None] | None = None,
        reasoning_effort: str | None = None,
        thinking_mode: str = "",
        model: "ModelSpec | None" = None,
        cache_key: str = "",
    ) -> str: ...


def make_chat_text(get_turn: Callable[[], Callable[..., ChatTurn]]) -> Callable[..., str]:
    """Legacy text-only API over the current, replaceable Turn entry.

    Resolve the Turn callable when invoked (not when initialized) so test
    injection and runtime instrumentation keep working across transports.
    """
    def chat_completion(
        provider: "ProviderSpec", model_id: str, messages: list[dict[str, Any]],
        on_text: Callable[[str], None], *,
        on_reasoning: Callable[[str], None] | None = None,
        reasoning_effort: str | None = None, thinking_mode: str = "",
        model: "ModelSpec | None" = None, cache_key: str = "",
    ) -> str:
        return get_turn()(
            provider, model_id, messages, on_text,
            on_reasoning=on_reasoning, reasoning_effort=reasoning_effort,
            thinking_mode=thinking_mode, model=model, cache_key=cache_key,
        ).text

    chat_completion.__module__ = get_turn().__module__
    return chat_completion
