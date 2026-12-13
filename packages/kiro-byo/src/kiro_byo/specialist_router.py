"""Rank adapter-eligible models only; catalog claims are not permissions."""
from __future__ import annotations

from typing import Iterator, Sequence
from urllib.parse import urlsplit

from .resource_contracts import ModelSpec, ProviderSpec
from .config import KiroByoConfig
from .cardinal.cardinal_capability import lifecycle_exclusion
from .models.connection_health import connection_health, specialist_health_scope
from .policy_packs import PolicyPackError, get_policy_pack
from .cardinal.media_contracts import IMPLEMENTED_TASK_PROTOCOLS, MEDIA_TASKS, MEDIA_GATEWAY, MEDIA_JSON
from .providers.base import ProviderError
from .providers.transport_binding import _effective_provider


class SpecialistCoolingDown(ValueError):
    """All otherwise eligible automatic candidates are temporarily cooling."""


def choose_specialist(config: KiroByoConfig,
                      options: Sequence[tuple[ProviderSpec, ModelSpec]], *,
                      model: str = "", pack: str = "", policy: str = "",
                      preferred_task: str = "") -> tuple[ProviderSpec, ModelSpec, dict]:
    """Choose only eligible models; manual pin wins; unknown policy fails."""
    # Shared automatic cooldown for media, vision and structured specialists.
    # Explicit user pins retain their existing bypass; privacy-scoped health wins.
    if not model:
        health = specialist_health_scope.get() or connection_health
        # One coherent ledger observation per selection, even if a connection
        # owns hundreds of models. Object identity preserves distinct configured
        # connection revisions and avoids hashing mutable ProviderSpec fields.
        providers = tuple({id(p): p for p, _ in options}.values())
        cooling = dict(zip((id(p) for p in providers), health.remaining_many(providers)))
        healthy = [(p, m) for p, m in options if not cooling[id(p)]]
        if options and not healthy:
            raise SpecialistCoolingDown("no eligible specialist model (connection cooldown)")
        options = healthy
    if not options:
        raise ValueError("no eligible specialist model")
    if model:
        identity = config.resolve_catalogue_identity(model)
        selected = [(p, m) for p, m in options if identity is not None
                    and (p.id, m.key) == (identity[0].id, identity[1].key)]
        if len(selected) != 1:
            raise ValueError("requested specialist model is not eligible")
        p, m = selected[0]
        return p, m, {"selection_source": "explicit_model", "selection_policy": None,
                      "eligible_count": len(options)}
    if config.tool_only:
        # Explicitly configured order is the tool owner's preference. No Type
        # routing, synthetic quality claims, extra calls, or hidden mixing.
        p, m = options[0]
        return p, m, {"selection_source": "tool_configuration_order", "selection_policy": None,
                      "eligible_count": len(options)}
    pack_id, policy_id = pack or config.mode_pack, policy or config.mode_type
    pack_definition = get_policy_pack(pack_id)
    definition = pack_definition.policy(policy_id) if pack_definition and pack_definition.enabled else None
    if definition is None:
        raise PolicyPackError("specialist selection policy is unavailable")
    # Session tool discovery only consumes the eligibility checks below.
    # Load the ranker when this call has a real automatic selection to make.
    from .cardinal.mode_router import _model_priors, _task_fit_bonus

    weights = definition.routing
    def task_bonus(candidate: ModelSpec) -> float:
        if not preferred_task or preferred_task not in candidate.task_types:
            return 0.0
        return _task_fit_bonus(candidate, weights.fit)

    def rank(item: tuple[ProviderSpec, ModelSpec]) -> tuple[float, str, str]:
        quality, speed, economy, _ = _model_priors(item[1])
        # Larger score wins; stable IDs are a tie-break, never a freshness claim.
        score = weights.quality * quality + weights.speed * speed + weights.economy * economy + task_bonus(item[1])
        return (-score, item[0].id, item[1].model_id)
    p, m = min(options, key=rank)
    return p, m, {"selection_source": "type_static_prior", "selection_policy": f"{pack_id}:{policy_id}",
                  "eligible_count": len(options), "evidence": "static_prior_not_task_quality",
                  "declared_task_fit_bonus": task_bonus(m)}


# Executor contracts, not claims of endpoint entitlement. A model may have
# several task/protocol bindings; api_mode remains a legacy drawer hint only.
_COMPAT = frozenset({"openai-compatible", "openai-chat-completions"})
# Chat codecs are NOT evidence that the corresponding embedding/rerank API
# speaks the same wire. An explicit OpenAI-compatible connection can use the
# implemented /embeddings and /rerank shapes; Cohere v2 has its own rerank wire.


def _retired_official_video_endpoint(provider: ProviderSpec) -> bool:
    """Reject the retired official Videos endpoint, not third-party relays."""
    try:
        return (urlsplit(provider.base_url).hostname or "").rstrip(".") == "api.openai.com"
    except ValueError:
        return False


def specialist_protocol(provider: ProviderSpec, model: ModelSpec, task: str) -> str | None:
    """Choose implemented wire only after task and deployment checks."""
    from .cardinal_modules.catalog import installed
    if not installed("tool_layer"):
        return None
    # The main Chat runtime honors per-model transport overrides, but native
    # specialist executors use the configured connection's endpoint and auth.
    # Do not silently run an OpenAI specialist request on a different chat
    # codec. Equivalent OpenAI Chat variants share this specialist HTTP wire.
    try:
        effective_type = _effective_provider(provider, model).type
    except (ProviderError, ValueError):
        return None
    if effective_type != provider.type and not (
        effective_type in _COMPAT and provider.type in _COMPAT
    ):
        return None
    profile = dict(model.active_profile)
    if lifecycle_exclusion(model, specialist=True):
        return None
    api = profile.get("api_mode")
    def matches(inputs: str, outputs: str) -> bool:
        return ((not model.input_modalities or inputs in model.input_modalities)
                and (not model.output_modalities or outputs in model.output_modalities))
    if task == "image_generation":
        return "openai_images_generations" if (provider.type in _COMPAT and api == "image"
                and task in model.task_types and matches("text", "image")) else None
    if task == "transcription":
        binding = profile.get("transcription_protocol")
        return "openai_audio_transcriptions" if (provider.type in _COMPAT
                and (binding == "openai_audio_transcriptions" or (binding is None and api == "audio"))
                and task in model.task_types and matches("audio", "text")) else None
    if task == "speech_synthesis":
        if task not in model.task_types or not matches("text", "audio"):
            return None
        binding = profile.get("speech_protocol")
        if binding == "chat_assistant_audio" and provider.type in (_COMPAT | {"xiaomi-mimo-chat"}):
            return "chat_assistant_audio"
        if provider.type in _COMPAT and (
                binding == "openai_audio_speech" or (binding is None and api == "audio")):
            return "openai_audio_speech"
        return None
    if task in {"embedding", "rerank"}:
        if (provider.type not in (_COMPAT | {"cohere-v2"})
                or (api and api != task)):
            return None
        if task not in model.task_types and api != task:
            return None
        if task == "embedding" and not matches("text", "vector"):
            return None
        if task == "rerank" and ((model.input_modalities and "text" not in model.input_modalities)
                                  or (model.output_modalities and not set(model.output_modalities)
                                      .intersection({"text", "vector"}))):
            return None
        if task == "embedding" and provider.type != "cohere-v2":
            return "openai_embeddings"
        if task == "rerank" and provider.type == "cohere-v2":
            return "cohere_rerank_v2"
        if task == "rerank" and provider.type in _COMPAT:
            return "openai_rerank"
    if task == "video_generation":
        # Explicit binding to an implemented asynchronous contract; api_mode is
        # only a hint and cannot authorize a paid video POST on its own.
        binding = profile.get("video_protocol")
        if (provider.type in _COMPAT and binding in IMPLEMENTED_TASK_PROTOCOLS["video_generation"]
                and not _retired_official_video_endpoint(provider)
                and task in model.task_types and matches("text", "video")):
            return binding
    if task in MEDIA_TASKS:
        binding = profile.get("media_protocol")
        inputs, outputs, _ = MEDIA_TASKS[task]
        # Positive modalities and explicit deployment binding are mandatory.
        if (provider.type in _COMPAT and task in model.task_types
                and inputs.issubset(model.input_modalities)
                and outputs.intersection(model.output_modalities)
                and binding in IMPLEMENTED_TASK_PROTOCOLS[task]):
            # The relay is a distinct opt-in wire; do not send relay requests
            # to the official OpenAI endpoint even if manually misconfigured.
            if binding == MEDIA_GATEWAY and _retired_official_video_endpoint(provider):
                return None
            if binding == MEDIA_JSON and not any(key == task for key, _ in provider.media_json_routes):
                return None
            return binding
    # Unimplemented wires remain catalogue-only.
    return None


def _specialist_bindings(
    config: KiroByoConfig, task: str,
) -> Iterator[tuple[ProviderSpec, ModelSpec, str]]:
    for provider in config.providers:
        for model in provider.models:
            protocol = specialist_protocol(provider, model, task)
            if protocol is not None:
                yield provider, model, protocol


def has_specialist(config: KiroByoConfig, task: str) -> bool:
    """Existence-only discovery; never load an executor or materialize candidates."""
    return next(_specialist_bindings(config, task), None) is not None


def specialist_candidates(config: KiroByoConfig, task: str) -> list[tuple[ProviderSpec, ModelSpec]]:
    return [(provider, model) for provider, model, _ in _specialist_bindings(config, task)]


def choose_task_specialist(config: KiroByoConfig, task: str, *, model: str = "",
                           pack: str = "", policy: str = "", required_protocol: str = "",
                           required_input_modality: str = "") -> tuple[ProviderSpec, ModelSpec, dict]:
    """Shared task + protocol gate followed by the existing seven-Type scorer."""
    bindings = [
        (p, m, protocol) for p, m, protocol in _specialist_bindings(config, task)
        if (not required_protocol or protocol == required_protocol)
        and (not required_input_modality or required_input_modality in m.input_modalities)
    ]
    provider, selected, explanation = choose_specialist(
        config, [(p, m) for p, m, _ in bindings], model=model, pack=pack, policy=policy,
        preferred_task=task,
    )
    protocol = next(wire for p, m, wire in bindings if p is provider and m is selected)
    return provider, selected, {**explanation, "task": task,
                                "execution_protocol": protocol, "wire_model_id": selected.wire_model_id,
                                "protocol_evidence": "configured_not_provider_verified"}
