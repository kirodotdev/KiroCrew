"""Read-only model execution admission shared by Cardinal and its UI projections.

Catalogue facts are not endpoint certification. Provider-specific wire rules
stay with their adapters. This module owns neither permissions nor configuration.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Iterator

from ..models.model_intelligence import agent_chat_exclusion

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec, ProviderSpec
    from ..config import KiroByoConfig

TEXT_CONSULT_TASKS = ("text_generation", "translation_summarization", "code_generation")

_UNAVAILABLE = frozenset({"retired", "removed", "unavailable", "disabled", "offline", "deleted"})


def lifecycle_exclusion(model: ModelSpec, *, specialist: bool = False) -> str:
    """Keep the existing stricter deprecated-model policy for paid specialists."""
    lifecycle = str(model.lifecycle or "").strip().lower()
    status = str(dict(model.active_profile).get("version_status") or "").strip().lower()
    if lifecycle in _UNAVAILABLE:
        return "model unavailable"
    if status in _UNAVAILABLE:
        return f"model declared {status} (unverified)"
    if specialist and (lifecycle == "deprecated" or status == "deprecated"):
        return "deprecated model excluded from specialist execution"
    return ""


def chat_admission(provider: ProviderSpec, model: ModelSpec, *, specialist: bool = False) -> tuple[str, str]:
    """Return (exclusion, admitted transport) from one effective wire resolution."""
    reason = agent_chat_exclusion(model) or lifecycle_exclusion(model, specialist=specialist)
    if reason:
        return reason, ""
    return _chat_transport(provider, model)


def _chat_transport(provider: ProviderSpec, model: ModelSpec, *, tool_scope: bool = False) -> tuple[str, str]:
    # Lazy imports avoid config -> transport_binding -> config during startup.
    from ..providers.base import ProviderError
    from ..providers.protocol_families import protocol_family
    from ..providers.transport_binding import _effective_provider

    try:
        transport = _effective_provider(provider, model).type
    except ProviderError:
        return "unsupported model transport", ""
    if protocol_family(transport, tool_scope=tool_scope) is None:
        return "unsupported model transport", ""
    return "", transport


def chat_admission_exclusion(provider: ProviderSpec, model: ModelSpec, *, specialist: bool = False) -> str:
    """Compatibility view for catalogue callers that need only eligibility."""
    return chat_admission(provider, model, specialist=specialist)[0]


def specialist_chat_admission(provider: ProviderSpec, model: ModelSpec, *, task: str) -> tuple[str, str]:
    """One-shot tool-free chat specialist; never promotes an ACP Agent.

    Existing chat candidates remain compatible. Other candidates require
    positive task and modality declarations, and an installed chat wire.
    A generic non-Agent flag or schema capability alone is not enough.
    """
    required = {
        "vision": (frozenset({"multimodal_understanding", "ocr_document_understanding"}), {"text", "image"}),
        "structured": (frozenset({"information_extraction", "text_generation"}), {"text"}),
        "text": (frozenset(TEXT_CONSULT_TASKS), {"text"}),
    }.get(task)
    if required is None:
        return "unknown specialist chat task", ""
    reason = lifecycle_exclusion(model, specialist=True)
    if reason:
        return reason, ""
    if agent_chat_exclusion(model):
        tasks, inputs = required
        if (not tasks.intersection(model.task_types)
                or not inputs.issubset(model.input_modalities)
                or "text" not in model.output_modalities):
            return "no explicit compatible specialist chat contract", ""
    exclusion, transport = _chat_transport(provider, model, tool_scope=True)
    if exclusion:
        return exclusion, ""
    from ..providers.protocol_families import protocol_family
    api = str(dict(model.active_profile).get("api_mode") or "").strip().lower()
    family = protocol_family(transport, tool_scope=True)
    if (api not in {"", "chat", "responses", "messages"}
            or (api in {"responses", "messages"} and family.id != api)):
        return "incompatible specialist API declaration", ""
    # Do not admit a specialist whose requested hard Off cannot be encoded.
    from ..providers.wire_contracts import reasoning_off_contract
    if (model.thinking_preference == "off" and model.reasoning_can_disable is True
            and reasoning_off_contract(transport, model, provider=provider).state == "unmapped"):
        return "thinking=off has no installed transport mapping", ""
    return "", transport


def iter_chat_specialists(config: KiroByoConfig, kind: str, task: str = "") -> Iterator[tuple[ProviderSpec, ModelSpec]]:
    """Shared lazy eligibility for discovery, inspection and execution; no executor imports."""
    from ..cardinal_modules.catalog import installed
    if not installed("tool_layer"):
        return
    if kind not in {"vision", "structured", "text"} or (kind == "text" and task and task not in TEXT_CONSULT_TASKS):
        return
    requested = {task, "text_generation"} if task else set(TEXT_CONSULT_TASKS)
    for provider in config.providers:
        for model in provider.models:
            if kind == "structured" and dict(model.active_profile).get("structured_outputs") is not True:
                continue
            if kind == "text" and not (agent_chat_exclusion(model) and requested.intersection(model.task_types)):
                continue
            exclusion, transport = specialist_chat_admission(provider, model, task=kind)
            if exclusion:
                continue
            if kind == "vision" and ("image" not in model.input_modalities
                    or (model.output_modalities and "text" not in model.output_modalities)):
                continue
            if kind == "structured":
                from ..providers.structured_output import schema_wire_contract
                if schema_wire_contract(transport)[0] != "encodable":
                    continue
            yield provider, model
