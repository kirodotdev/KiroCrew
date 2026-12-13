"""Canonical model and connection value contracts, independent of policy and config I/O."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any
from .cardinal.media_contracts import MediaJsonRoute


class ConfigError(RuntimeError):
    """Raised when providers.json exists but is invalid."""


_ALLOWED_TRANSPORTS = {
    "openai-compatible",
    "openai-chat-completions",
    "openai-responses",
    "deepseek-responses",
    "ark-responses",
    "xai-responses",
    "groq-responses",
    "anthropic-messages",
    "gemini-interactions",
    "gemini-generate-content",
    "cohere-v2",
    "bedrock-converse",
    "qwen-chat-v1",
    "qwen-responses",
    "hunyuan-responses",
    "mistral-chat-v1",
    "moonshot-chat-v1",
    "xiaomi-mimo-chat",
    "xiaomi-mimo-responses",
    "minimax-messages",
    "qianfan-responses",
    "zhipu-chat-v4",
}


@dataclass(frozen=True)
class ModelSpec:
    provider_id: str
    provider_name: str
    model_id: str
    name: str
    context_window: int | None = None
    max_output_tokens: int | None = None
    input_modalities: tuple[str, ...] = ()
    output_modalities: tuple[str, ...] = ()
    effort_supported_levels: tuple[str, ...] = ()
    effort_default_level: str = ""
    # None is the legacy conservative contract: effort requires Thinking unless
    # the model has no Thinking capability. False permits independent intensity.
    effort_requires_thinking: bool | None = None
    reasoning_mode: str = "unknown"
    reasoning_supported: bool | None = None
    reasoning_can_disable: bool | None = None
    reasoning_default_enabled: bool | None = None
    reasoning_disable_value: str = ""
    reasoning_enable_value: str = ""
    reasoning_auto_value: str = ""
    reasoning_supports_auto: bool | None = None
    reasoning_fixed_level: str = ""
    # Per-model user policy. "auto" delegates enablement to the active Type;
    # "on"/"off" are hard locks. This is distinct from reasoning effort.
    thinking_preference: str = "auto"
    capability_source: str = "provider"
    tool_use: bool | None = None
    transport: str = ""
    # Catalogue identity is stable UI/routing identity. The wire target may be
    # an endpoint/deployment/inference-profile id on managed platforms.
    invocation_target: str = ""
    invocation_target_kind: str = "model"
    lifecycle: str = "active"
    catalog_source: str = "provider"
    routing_quality: float | None = None
    routing_speed: float | None = None
    routing_economy: float | None = None
    routing_source: str = "unknown"
    routing_confidence: str = "unknown"
    routing_provenance: tuple[tuple[str, str, str], ...] = ()
    # A model may serve more than one routing role. For example a flagship
    # "ultraspeed" endpoint can be both strong and fast, while a near-flagship
    # value model can participate in both balanced and strong pools. This is
    # deliberately many-to-many: a Tiga Type is a model *pool/strategy*, never
    # a one-Type-to-one-model binding.
    routing_tiers: tuple[str, ...] = ()
    # Backward-compatible singular manual tier. Existing configs keep working;
    # new metadata should prefer routing.tiers.
    tier: str = ""
    # A user tool declaration remains unverified, but it must never be silently
    # overridden by automatic probe promotion (even when stale).
    manual_tool_override_present: bool = False
    # Active, deployment-bound user statements. Never treat these as provider-
    # verified facts; the routing gates may use them, with explicit provenance.
    manual_capability_fields: tuple[str, ...] = ()
    # Credential/deployment-bound supplemental facts from the same ability drawer.
    # These are user assertions, NEVER proof of adapter or model quality.
    active_profile: tuple[tuple[str, Any], ...] = ()
    task_types: tuple[str, ...] = ("unknown",)
    # General resource classification is separate from the current ACP gate.
    # Dedicated specialists stay outside the Resource catalogue.
    agent_candidate: bool | None = None

    @property
    def selectable_effort_levels(self) -> tuple[str, ...]:
        """Provider-declared effort values that are actually user-selectable.

        Thinking mode and reasoning effort are orthogonal capabilities. A model
        can use adaptive/toggle/future thinking semantics while independently
        exposing effort levels. A single declared value is a valid explicit
        pin (as distinct from inheriting the provider default). No declaration
        means no control; a Type owns its strategy separately.
        """
        return tuple(dict.fromkeys(self.effort_supported_levels))

    @property
    def key(self) -> str:
        return f"{self.provider_id}/{self.model_id}"

    @property
    def wire_model_id(self) -> str:
        """Identifier sent to the provider inference endpoint."""
        return self.invocation_target or self.model_id

    @property
    def display_name(self) -> str:
        # Human-facing model name returned by the provider.  Provider/model IDs
        # are transport details and should stay out of the normal picker UI.
        return self.name


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    name: str
    type: str
    base_url: str
    api_key: str = field(repr=False)
    models: tuple[ModelSpec, ...]
    credential_ref: str = ""
    default_model: str = ""
    timeout_seconds: float = 120.0
    stream: bool = True
    chat_completions_path: str = "/chat/completions"
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    extra_body: dict[str, Any] = field(default_factory=dict, repr=False)
    temperature: float | None = None
    preset_id: str = "custom"
    # Commercial connection identity is deliberately independent of the wire
    # adapter in ``type``. New plans/regions update these fields/profile data
    # instead of creating another provider adapter class.
    platform_id: str = "custom"
    product_id: str = "compatible-endpoint"
    profile_id: str = "default"
    entitlement: str = "relay"
    connection_revision: str = ""
    media_json_routes: tuple[tuple[str, MediaJsonRoute], ...] = ()
    media_json_route_state: str = "not_configured"

    def model(self, model_id: str) -> ModelSpec | None:
        for model in self.models:
            if model.model_id == model_id:
                return model
        return None


def _require_nonempty_string(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field_name} must be a non-empty string")
    return value.strip()


