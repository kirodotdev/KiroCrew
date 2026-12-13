"""Pure capability normalization, evidence, and task classification.

Model IDs never prove underlying identity; no I/O or model probing occurs here.
"""
from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
import hashlib
import json
from typing import Any, Mapping, Iterable
from ..cardinal.media_contracts import IMPLEMENTED_TASK_PROTOCOLS, MEDIA_PROTOCOLS
import re


# These identifiers describe API tasks, NOT the original model vendor.
_NON_AGENT_TASKS = frozenset({
    "embedding", "rerank", "image_generation", "image_edit", "video_generation", "video_edit", "music_generation",
    "speech_synthesis", "transcription", "audio_generation", "world_generation",
    "world_reconstruction", "simulation", "workflow", "decision",
    "classification", "scoring", "reward", "moderation", "robotics", "time_series",
    "realtime_session", "ocr_document_understanding", "object_detection", "image_segmentation",
    "three_d_generation_reconstruction", "tabular_prediction", "bio_sequence_protein",
    "molecular_materials", "action_environment_prediction",
})
_TASK_BY_TYPE = {
    "chat": "agent_chat", "agent_chat": "agent_chat", "text": "text_generation", "text_generation": "text_generation",
    "image": "image_generation", "video": "video_generation", "world": "world_generation",
    "3d": "world_generation", "image-to-video": "video_generation", "text-to-video": "video_generation",
    "text-generation": "text_generation", "language": "text_generation", "completion": "text_generation",
    "reasoning": "agent_chat", "text2text": "text_generation", "llm": "agent_chat",
    "embedding": "embedding", "embeddings": "embedding", "embed": "embedding",
    "rerank": "rerank", "reranking": "rerank",
    "text2image": "image_generation", "text-to-image": "image_generation",
    "image_generation": "image_generation", "image-generation": "image_generation",
    "image2image": "image_edit", "image_edit": "image_edit", "image-edit": "image_edit",
    "text2video": "video_generation", "image2video": "video_generation",
    "video_generation": "video_generation", "video-generation": "video_generation",
    "music": "music_generation", "music_generation": "music_generation", "music-generation": "music_generation",
    "video_edit": "video_edit", "video-edit": "video_edit", "video2video": "video_edit",
    "audio": "audio_generation", "audio_generation": "audio_generation", "speech": "speech_synthesis",
    "realtime": "realtime_session", "realtime_session": "realtime_session", "realtime-session": "realtime_session",
    "tts": "speech_synthesis", "text-to-speech": "speech_synthesis", "asr": "transcription",
    "transcription": "transcription", "speech-to-text": "transcription",
    "world_generation": "world_generation", "world-generation": "world_generation",
    "world_model": "simulation", "world-model": "simulation",
    "world_reconstruction": "world_reconstruction", "world-reconstruction": "world_reconstruction",
    "simulation": "simulation", "simulator": "simulation",
    "workflow": "workflow", "3d-generation": "world_generation",
    "decision": "decision", "choices": "decision", "choice": "decision", "structured_decision": "decision",
    "score": "scoring", "scoring": "scoring", "reward": "reward", "reward_model": "reward",
    "classification": "classification", "classifier": "classification", "moderation": "moderation",
    "robotics": "robotics", "robot": "robotics", "vla": "robotics", "action": "robotics",
    "timeseries": "time_series", "time_series": "time_series", "forecast": "time_series",
    "image_understanding": "agent_chat", "video_understanding": "agent_chat",
    "general": "agent_chat", "general-purpose": "agent_chat", "general_purpose": "agent_chat",
    "ocr": "ocr_document_understanding", "document_ocr": "ocr_document_understanding",
    "vision_language": "agent_chat", "vision-language": "agent_chat",
}
_TASK_BY_CAP = {
    "tg": "text_generation", "reasoning": "agent_chat", "vu": "agent_chat",
    "multimodal-omni": "agent_chat", "realtime-omni": "realtime_session",
    "ig": "image_generation", "vg": "video_generation", "me": "embedding",
    "tr": "rerank", "tts": "speech_synthesis", "asr": "transcription",
    "3d-generation": "world_generation", "world-generation": "world_generation",
    "realtime-text-to-speech": "speech_synthesis", "realtime-asr": "transcription",
    "realtime-audio-translate": "transcription", "decision": "decision",
    "classification": "classification", "scoring": "scoring", "reward": "reward",
    "robotics": "robotics", "vla": "robotics",
}
_TASK_BY_ENDPOINT = {
    "chat": "agent_chat", "chat-completions": "agent_chat", "chat_completions": "agent_chat",
    "realtime": "realtime_session", "realtime-session": "realtime_session",
    "responses": "agent_chat", "completions": "text_generation",
    "embed": "embedding", "embeddings": "embedding", "rerank": "rerank",
    "image": "image_generation", "images": "image_generation",
    "images/generations": "image_generation", "images/edits": "image_edit",
    "videos": "video_generation", "video": "video_generation",
    "speech": "speech_synthesis", "transcriptions": "transcription",
    "worlds": "world_generation", "world-generation": "world_generation",
    "decisions": "decision", "decision": "decision", "classify": "classification",
    "classifications": "classification", "scores": "scoring", "score": "scoring",
    "moderations": "moderation", "actions": "robotics",
}
# Explicit metadata outranks name heuristics. Fallback name exclusion *only*
# protects the existing ACP picker when provider metadata is absent.
_ID_ONLY_NON_AGENT = re.compile(
    r"(?:^|[-_/])(?:embed(?:ding|dings)?|rerank(?:ing)?|tts|asr|audio|realtime|"
    r"transcrib(?:e|er|ing)|ocr|image|text-to-image|video|text-to-video|"
    r"world[-_]?generat(?:ion|or)|world[-_]?reconstruct(?:ion|or)|"
    r"simulation|simulator|3d[-_]?generat(?:ion|or)|decision|"
    r"reward|reranker|classif(?:ier|ication)|moderation|vla|robotics)"
    r"(?=$|[-_/])",
    re.I,
)


def _modalities(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    aliases = {
        "images": "image", "vision": "image", "texts": "text", "audios": "audio",
        "speech": "audio", "videos": "video", "files": "file", "document": "file",
        "documents": "file", "3d": "spatial", "space": "spatial", "geometry": "spatial",
        "actions": "action", "states": "state", "vectors": "vector", "embeddings": "vector",
    }
    return tuple(dict.fromkeys(
        aliases.get(v.strip().lower(), v.strip().lower())
        for v in value if isinstance(v, str) and v.strip()
    ))


def _string_set(value: Any) -> set[str]:
    if not isinstance(value, (list, tuple)):
        return set()
    return {v.strip().lower() for v in value if isinstance(v, str) and v.strip()}


@dataclass(frozen=True)
class ModelClassification:
    task_types: tuple[str, ...]
    # True means general intelligence resource candidate, NOT verified callable.
    # Current ACP admission is a separate check.
    agent_candidate: bool
    evidence: str
    conflict: bool = False


def classify_model_record(row: Mapping[str, Any]) -> ModelClassification:
    """Classify explicit model tasks before considering a potentially deceptive ID.

    General intelligence resource admission is separate from the currently
    installed ACP codec. Missing modalities are not negative evidence.
    A name-only unknown future LLM remains an unverified candidate.
    """
    tasks: set[str] = set()
    sources: set[str] = set()
    type_values = [row.get("type"), row.get("task_type"), row.get("model_type")]
    for key in ("task_types", "tasks"):
        value = row.get(key)
        if isinstance(value, (list, tuple)):
            type_values.extend(value)
    declared_tasks: set[str] = set()
    explicit_general_role = False
    for type_raw in type_values:
        if not isinstance(type_raw, str):
            continue
        name = type_raw.strip().lower()
        task = _TASK_BY_TYPE.get(name) or (name if name in _NON_AGENT_TASKS else None)
        if task:
            explicit_general_role |= name in {"agent_chat", "chat", "llm", "general", "general-purpose", "general_purpose", "reasoning"}
            declared_tasks.add(task)
            tasks.add(task)
            sources.add("declared-type")
    endpoints = _string_set(row.get("endpoints"))
    if endpoints:
        for endpoint in endpoints:
            path = endpoint.strip("/")
            path = path.removeprefix("v1/")
            if path in {"chat/completions", "responses"}:
                path = "chat" if path == "chat/completions" else "responses"
            task = _TASK_BY_ENDPOINT.get(endpoint) or _TASK_BY_ENDPOINT.get(path)
            if task:
                tasks.add(task)
                sources.add("declared-endpoints")
    methods = _string_set(row.get("supportedGenerationMethods"))
    if methods:
        if methods & {"generatecontent", "streamgeneratecontent", "interactions"}:
            tasks.add("agent_chat")
            sources.add("declared-methods")
        if methods & {"embedcontent", "batchembedcontents"}:
            tasks.add("embedding")
            sources.add("declared-methods")
        if not tasks and methods <= {"counttokens"}:
            return ModelClassification(("unknown",), False, "declared-methods-no-generation")
    capabilities = row.get("capabilities")
    explicit_general_role |= "multimodal-omni" in _string_set(capabilities)
    for cap in _string_set(capabilities):
        task = _TASK_BY_CAP.get(cap)
        if task:
            tasks.add(task)
            sources.add("declared-capabilities")

    architecture = row.get("architecture") if isinstance(row.get("architecture"), Mapping) else {}
    inference = row.get("inference_metadata") if isinstance(row.get("inference_metadata"), Mapping) else {}
    output_value = row.get("output_modalities") or architecture.get("output_modalities") or inference.get("response_modality")
    output = _modalities(output_value)
    if output:
        sources.add("declared-output-modalities")

    explicit_chat = bool(tasks & {"agent_chat", "text_generation"})
    explicit_non_chat = bool(tasks & _NON_AGENT_TASKS)
    if declared_tasks & _NON_AGENT_TASKS and not explicit_general_role and "text_generation" not in declared_tasks:
        # A specialist may use the same Chat/Responses wire as an Agent (OCR,
        # extraction, moderation). A shared endpoint does not change its role.
        return ModelClassification(tuple(sorted(declared_tasks | (tasks - {"agent_chat", "text_generation"}))),
                                   False, "+".join(sorted(sources)))
    if "agent_chat" in tasks and explicit_general_role:
        # Positive general-agent evidence defines the resource role. Extra
        # native tasks (including generation, actions or realtime) do not turn
        # the model into a specialist. A declared non-text-only output still
        # blocks the current text ACP runtime, not catalogue retention.
        return ModelClassification(tuple(sorted(tasks)), True, "+".join(sorted(sources)),
                                   conflict=bool(output and "text" not in output and "unknown" not in output))
    if explicit_chat and explicit_non_chat:
        # A generic text-generation label alone is weaker than agent evidence.
        if output and "text" in output:
            return ModelClassification(tuple(sorted(tasks)), True, "+".join(sorted(sources)))
        return ModelClassification(tuple(sorted(tasks)), False, "+".join(sorted(sources)), conflict=True)
    if output and "text" not in output:
        # A non-chat output has priority over any speculative text inference.
        if not tasks:
            tasks.add({"video": "video_generation", "image": "image_generation", "audio": "audio_generation", "3d": "world_generation", "spatial": "world_generation", "action": "robotics", "vector": "embedding", "state": "simulation"}.get(output[0], "unknown"))
        return ModelClassification(tuple(sorted(tasks)), False, "+".join(sorted(sources)), conflict=explicit_chat)
    if explicit_non_chat:
        return ModelClassification(tuple(sorted(tasks)), False, "+".join(sorted(sources)))
    if explicit_chat:
        return ModelClassification(tuple(sorted(tasks)), True, "+".join(sorted(sources)))
    if output and "text" in output:
        # Text output alone does not prove the endpoint can handle agent chat;
        # preserve it as a candidate but show that this is output evidence.
        return ModelClassification(("text_generation",), True, "declared-output-modalities")

    model_id = str(row.get("id") or row.get("model") or row.get("name") or "").strip()
    if _ID_ONLY_NON_AGENT.search(model_id):
        return ModelClassification(("unknown",), False, "id-only-heuristic")
    return ModelClassification(("unknown",), True, "id-only-unverified")


def agent_chat_exclusion(model: Any) -> str:
    """Current ACP/Type text execution gate for saved and discovered models.

    Old configuration can have a stale agent_candidate=True and no task facts.
    For that limited unknown case, fall back to the same conservative identifier
    classification used by discovery. Never treat a name as positive evidence
    of Chat/Agent support and never change the saved catalogue or specialist pool.
    """
    if getattr(model, "agent_candidate", None) is False:
        return "catalogue classifies model as non-Agent (not verified for ACP chat)"
    profile = dict(getattr(model, "active_profile", ()) or ())
    api_mode = str(profile.get("api_mode") or "").strip().lower()
    if api_mode in {"embedding", "rerank", "image", "audio", "video", "other"}:
        return f"ACP text agent incompatible with declared api_mode={api_mode} (unverified)"
    tasks = {str(t).strip().lower() for t in (getattr(model, "task_types", ()) or ())}
    if ("task_types" in (getattr(model, "manual_capability_fields", ()) or ()) and not tasks) or (
        tasks and tasks != {"unknown"} and not tasks.intersection({"agent_chat", "text_generation"})
    ):
        manually = "task_types" in (getattr(model, "manual_capability_fields", ()) or ())
        return "agent chat unsupported" + (" (user-declared, unverified)" if manually else "")
    outputs = _modalities(getattr(model, "output_modalities", ()) or ())
    if outputs and "text" not in outputs and "unknown" not in outputs:
        return "text output unsupported"
    # The old discovery heuristic did not recognize audio/realtime products.
    # Never override explicit Agent task metadata with a name-only guess.
    if not tasks or tasks == {"unknown"}:
        mid = str(getattr(model, "wire_model_id", "") or getattr(model, "model_id", "") or "")
        if not classify_model_record({"id": mid}).agent_candidate:
            return "specialist/realtime model has no verified ACP chat contract (id-only hint)"
    return ""


def resource_model_exclusion(model: Any) -> str:
    """Resource ownership is not the current ACP text transport contract.

    Keep explicitly general-agent resources even if their declared outputs
    cannot be transported by today's ACP codec. Never promote a negative
    catalogue classification, explicit specialist api_mode or name-only
    specialist. Execution must still pass agent_chat_exclusion and the wire
    and lifecycle checks. No implicit specialist delegation or migration.
    """
    reason = agent_chat_exclusion(model)
    tasks = {str(t).strip().lower() for t in (getattr(model, "task_types", ()) or ())}
    if reason == "text output unsupported" and "agent_chat" in tasks:
        return ""
    return reason


def capability_evidence(row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """Record which fields were actually declared in a provider response.

    No absent value is marked unsupported. Rich catalogue aliases are accepted,
    but metadata about a canonical model cannot certify a relay endpoint.
    """
    fields: set[str] = set()
    model_info = row.get("model_info") if isinstance(row.get("model_info"), Mapping) else {}
    architecture = row.get("architecture") if isinstance(row.get("architecture"), Mapping) else {}
    inference = row.get("inference_metadata") if isinstance(row.get("inference_metadata"), Mapping) else {}
    caps = row.get("capabilities")
    for key in ("context_window", "context_length", "max_context_length", "inputTokenLimit"):
        if row.get(key) is not None:
            fields.add("context_window")
    if model_info.get("context_window") is not None:
        fields.add("context_window")
    for key in ("max_output_tokens", "max_completion_tokens", "max_completions_tokens", "outputTokenLimit"):
        if row.get(key) is not None:
            fields.add("max_output_tokens")
    if model_info.get("max_output_tokens") is not None:
        fields.add("max_output_tokens")
    if (row.get("input_modalities") is not None or architecture.get("input_modalities") is not None
            or inference.get("request_modality") is not None):
        fields.add("input_modalities")
    if (row.get("output_modalities") is not None or architecture.get("output_modalities") is not None
            or inference.get("response_modality") is not None):
        fields.add("output_modalities")
    if any(key in row for key in ("tool_use", "supports_tools", "supports_tool_use", "supports_function_calling")):
        fields.add("tool_use")
    if isinstance(caps, Mapping) and any(key in caps for key in ("tool_use", "tools", "function_calling")):
        fields.add("tool_use")
    if isinstance(caps, (list, tuple)) and _string_set(caps) & {"tool_use", "tools", "function_calling", "function-calling"}:
        fields.add("tool_use")
    if _string_set(row.get("features")) & {"function-calling", "function_calling", "tool-use", "tools"}:
        fields.add("tool_use")
    if _string_set(row.get("supported_parameters")) & {"tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"}:
        fields.add("tool_use")
    if "reasoning" in row or "effort" in row or "effort_supported_levels" in row:
        fields.add("reasoning")
    if isinstance(caps, Mapping) and any(k in caps for k in ("reasoning", "reasoning_effort", "default_reasoning_effort")):
        fields.add("reasoning")
    if isinstance(caps, (list, tuple)) and "reasoning" in _string_set(caps):
        fields.add("reasoning")
    return tuple((f, "provider-declared") for f in sorted(fields))


# Canonical normalization shared by discovery, saved settings and management.
REASONING_MODES = {"none", "fixed", "levels", "toggle", "adaptive", "unknown"}

def _string_levels(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, str):
            level = item.strip()
            if level and level not in seen:
                seen.add(level)
                out.append(level)
    return tuple(out)


def _first_explicit_bool(*values: Any) -> bool | None:
    """Return the first real boolean (not a truthy string or integer)."""
    for value in values:
        if isinstance(value, bool):
            return value
    return None


def _first_nonempty_string(*values: Any) -> str:
    """Preserve source priority while ignoring empty or non-string values."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def normalize_reasoning_capability(
    *,
    effort_levels: Iterable[str] = (),
    effort_default: str = "",
    raw_reasoning: Any = None,
    source: str = "provider",
) -> dict[str, Any]:
    """Normalize model reasoning without conflating *Thinking* and *Effort*.

    Thinking answers whether deep reasoning exists and whether it can be
    enabled/disabled. Effort is a distinct model-specific control which may
    remain available even when no Thinking toggle exists or it is disabled,
    but only when the provider contract permits independent Effort. Some
    provider catalogues put
    an ``off`` sentinel in the same wire list as effort values; that sentinel is
    retained as transport metadata but is never counted as an effort level.

    Unknown stays unknown. Kiro BYO only advertises controls that can be mapped
    to provider-declared wire values; it never fabricates a universal on/off or
    a fixed number of effort levels from the provider brand.
    """

    disable_names = {"none", "off", "disabled"}
    enable_names = {"on", "enabled", "thinking"}

    legacy_levels = _string_levels(list(effort_levels))
    legacy_default = str(effort_default or "").strip()
    raw = raw_reasoning if isinstance(raw_reasoning, dict) else {}
    raw_mode = str(raw.get("mode") or "").strip().lower()
    # Preserve provider-declared future mode names as metadata instead of
    # collapsing them to ``unknown``.  Only the small set whose semantics Kiro
    # already understands is allowed to *infer* support below; unfamiliar modes
    # still require explicit supported/can_disable facts and therefore fail
    # closed rather than fabricating a control.
    semantic_mode = raw_mode if raw_mode in REASONING_MODES else ""
    if semantic_mode == "unknown":
        semantic_mode = ""

    raw_effort = raw.get("effort") if isinstance(raw.get("effort"), dict) else {}
    raw_thinking = raw.get("thinking") if isinstance(raw.get("thinking"), dict) else {}

    # New schema wins. Old ``reasoning.levels`` and top-level
    # effort_supported_levels remain accepted for configs written by older builds.
    explicit_effort_levels = _string_levels(raw_effort.get("levels"))
    legacy_reasoning_levels = _string_levels(raw.get("levels"))
    wire_levels = _string_levels(raw_effort.get("wire_levels"))
    if not wire_levels:
        wire_levels = legacy_reasoning_levels or legacy_levels

    default_wire = ""
    for candidate in (raw_effort.get("default"), raw.get("default"), legacy_default):
        if isinstance(candidate, str) and candidate.strip():
            default_wire = candidate.strip()
            break

    disable_value = _first_nonempty_string(raw_thinking.get("disable_value"), raw.get("disable_value"))
    if not disable_value:
        disable_value = next((v for v in wire_levels if v.lower() in disable_names), "")

    enable_value = _first_nonempty_string(raw_thinking.get("enable_value"), raw.get("enable_value"))
    auto_value = _first_nonempty_string(raw_thinking.get("auto_value"), raw.get("auto_value"))

    # If a catalogue explicitly identifies effort levels, trust it. Otherwise
    # split transport sentinels away from the intensity vocabulary. A pure
    # [none, thinking] pair is a toggle, not a one-level effort scale.
    if explicit_effort_levels:
        intensity_levels = explicit_effort_levels
    else:
        candidates = tuple(v for v in wire_levels if v.lower() not in disable_names)
        if raw_mode == "toggle" and len(candidates) == 1 and candidates[0].lower() in enable_names:
            enable_value = enable_value or candidates[0]
            intensity_levels = ()
        elif len(candidates) == 1 and candidates[0].lower() in enable_names and disable_value:
            enable_value = enable_value or candidates[0]
            intensity_levels = ()
        else:
            intensity_levels = candidates

    # De-duplicate again after splitting, preserving provider order exactly.
    intensity_levels = _string_levels(list(intensity_levels))

    effort_default_value = _first_nonempty_string(raw_effort.get("default"))
    if not effort_default_value and default_wire in intensity_levels:
        effort_default_value = default_wire
    if effort_default_value not in intensity_levels:
        effort_default_value = ""

    fixed_level = _first_nonempty_string(raw_effort.get("fixed_level"), raw.get("fixed_level"))
    if not fixed_level and len(intensity_levels) == 1:
        fixed_level = intensity_levels[0]
    if fixed_level and fixed_level not in intensity_levels:
        fixed_level = ""

    supported = _first_explicit_bool(raw_thinking.get("supported"), raw.get("supported"))
    if supported is None:
        if semantic_mode == "none":
            supported = False
        elif semantic_mode in {"fixed", "levels", "toggle", "adaptive"}:
            supported = True
        elif wire_levels or intensity_levels or disable_value or enable_value:
            supported = True

    can_disable = _first_explicit_bool(raw_thinking.get("can_disable"), raw.get("can_disable"))
    if supported is False:
        can_disable = False
    elif semantic_mode == "fixed":
        # Fixed thinking is a provider statement: noisy can_disable metadata may
        # not turn it into a user-facing switch.
        can_disable = False
    elif can_disable is None and semantic_mode == "toggle":
        # ``toggle`` itself explicitly states that both enabled and disabled
        # states exist.  The native transport adapter owns the concrete wire
        # encoding (boolean, thinking.type, reasoning none, ...).
        can_disable = True
    elif can_disable is None and disable_value:
        can_disable = True

    default_enabled = _first_explicit_bool(raw_thinking.get("default_enabled"), raw.get("default_enabled"))
    if default_enabled is None:
        if default_wire and disable_value and default_wire == disable_value:
            default_enabled = False
        elif default_wire and (default_wire in intensity_levels or default_wire == enable_value):
            default_enabled = True
        elif supported is False:
            default_enabled = False
        elif semantic_mode == "fixed":
            default_enabled = True

    supports_auto = _first_explicit_bool(raw_thinking.get("supports_auto"), raw.get("supports_auto"))
    if supports_auto is None and auto_value:
        supports_auto = True

    # Backward-compatible coarse mode. UI and new callers should use the nested
    # ``thinking`` and ``effort`` objects below instead of deriving one from this.
    if supported is False:
        mode = "none"
    elif raw_mode and raw_mode != "unknown":
        # Keep an explicit provider mode name, including future modes Kiro does
        # not yet need to understand.  UI/control eligibility is driven by the
        # independent supported/can_disable facts, not this label.
        mode = raw_mode
    elif can_disable is True and not intensity_levels:
        mode = "toggle"
    elif len(intensity_levels) > 1:
        mode = "levels"
    elif supported is True:
        mode = "fixed"
    else:
        mode = "unknown"

    requires_thinking = _first_explicit_bool(raw_effort.get("requires_thinking"), raw.get("effort_requires_thinking"))
    if requires_thinking is None and supported is False and intensity_levels:
        requires_thinking = False
    selectable = list(intensity_levels) if len(intensity_levels) > 1 else []
    effort = {
        "requires_thinking": requires_thinking,
        "levels": list(intensity_levels),
        "selectable_levels": selectable,
        "default": effort_default_value,
        "fixed_level": fixed_level,
        "configurable": len(selectable) > 1,
        "level_count": len(intensity_levels),
    }
    thinking = {
        "supported": supported,
        "can_disable": can_disable,
        "default_enabled": default_enabled,
        "supports_auto": supports_auto,
        "disable_value": disable_value,
        "enable_value": enable_value,
        "auto_value": auto_value,
        "control": (
            "unsupported" if supported is False else
            "switchable" if can_disable is True else
            "fixed_on" if supported is True and can_disable is False else
            "adaptive" if raw_mode == "adaptive" else
            "unknown"
        ),
    }
    return {
        "mode": mode,
        # Legacy flat fields now refer only to effort intensity; ``off`` is not
        # an effort level. Keep them until old configs/callers have migrated.
        "levels": list(intensity_levels),
        "wire_levels": list(wire_levels),
        "selectable_levels": selectable,
        "default": effort_default_value,
        "fixed_level": fixed_level,
        "can_disable": can_disable,
        "supported": supported,
        "default_enabled": default_enabled,
        "disable_value": disable_value,
        "enable_value": enable_value,
        "auto_value": auto_value,
        "thinking": thinking,
        "effort": effort,
        "source": _first_nonempty_string(raw.get("source")) or source or "unknown",
    }


def normalize_tool_use_capability(row: dict[str, Any]) -> bool | None:
    """Normalize provider-supplied per-model tool-use metadata without brand heuristics."""
    for key in ("tool_use", "supports_tools", "supports_tool_use", "supports_function_calling"):
        value = row.get(key)
        if isinstance(value, bool):
            return value
    caps = row.get("capabilities")
    if isinstance(caps, dict):
        for key in ("tool_use", "tools", "function_calling"):
            value = caps.get(key)
            if isinstance(value, bool):
                return value
            # Claude and some other model catalogues expose capabilities as
            # {"tool_use": {"supported": true}} rather than a flat boolean.
            if isinstance(value, dict) and isinstance(value.get("supported"), bool):
                return bool(value["supported"])
    elif isinstance(caps, list):
        names = {str(value).strip().lower() for value in caps if isinstance(value, str)}
        if names & {"tool_use", "tools", "function_calling", "function-calling"}:
            return True
    features = row.get("features")
    if isinstance(features, list):
        names = {str(value).strip().lower() for value in features if isinstance(value, str)}
        if names & {"function-calling", "function_calling", "tool-use", "tools"}:
            return True
    params = row.get("supported_parameters")
    if isinstance(params, list):
        names = {str(value).strip().lower() for value in params if isinstance(value, str)}
        if names & {"tools", "tool_choice", "parallel_tool_calls", "functions", "function_call"}:
            return True
    return None

def model_reasoning_fields(reasoning: dict[str, Any]) -> dict[str, Any]:
    """Map validated reasoning facts to ModelSpec/DiscoveredModel fields.

    Keeping the exact same mapping for config, discovery and cache prevents
    model-level On/Off/Auto capability claims from diverging across APIs.
    """
    thinking, effort = reasoning["thinking"], reasoning["effort"]
    return {
        "effort_supported_levels": tuple(effort["levels"]),
        "effort_default_level": str(effort["default"] or ""),
        "effort_requires_thinking": effort.get("requires_thinking"),
        "reasoning_mode": str(reasoning["mode"]),
        **{
            f"reasoning_{key}": thinking[key] if isinstance(thinking[key], bool) else None
            for key in ("supported", "can_disable", "default_enabled", "supports_auto")
        },
        "reasoning_disable_value": str(thinking["disable_value"] or ""),
        "reasoning_enable_value": str(thinking["enable_value"] or ""),
        "reasoning_auto_value": str(thinking["auto_value"] or ""),
        "reasoning_fixed_level": str(effort["fixed_level"] or ""),
    }

def model_capability_from_row(row: dict[str, Any], *, native_anthropic: bool = False) -> dict[str, Any]:
    """Normalize public/runtime model capabilities; native fix requires endpoint verification."""

    effort_levels = _string_levels(row.get("effort_supported_levels"))
    effort_default = str(row.get("effort_default_level") or "")
    reasoning = normalize_reasoning_capability(
        effort_levels=effort_levels,
        effort_default=effort_default,
        raw_reasoning=row.get("reasoning"),
        source=str(row.get("capability_source") or "provider"),
    )
    if native_anthropic:
        # A wire-format compatibility rule cannot overrule a negative fact
        # explicitly returned by this deployment / a trusted metadata source.
        # Old, unsourced saved rows still get the native wire compatibility
        # migration after the legacy-bundle scrub above.
        sources = row.get("capability_evidence")
        declared_source = str(sources.get("reasoning") or "").strip().lower() if isinstance(sources, dict) else ""
        explicit_negative = (
            reasoning["thinking"].get("supported") is False
            and declared_source not in {"", "bundled-profile", "bundled-fallback", "official-profile", "curated"}
        )
        if not explicit_negative:
            from ..providers.capabilities import reconcile_anthropic_reasoning
            reasoning = reconcile_anthropic_reasoning(reasoning, str(row.get("invocation_target") or row.get("id") or ""))
    return {
        "reasoning": reasoning,
        "input_modalities": list(_modalities(row.get("input_modalities"))),
        "output_modalities": list(_modalities(row.get("output_modalities"))),
        "context_window": _positive_catalog_int(row.get("context_window")),
        "max_output_tokens": _positive_catalog_int(row.get("max_output_tokens")),
        "tool_use": normalize_tool_use_capability(row),
    }


def _positive_catalog_int(*values: Any) -> int | None:
    """A context/output limit is a positive integral quantity, never bool."""
    for value in values:
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and 0 < value <= 2**32 - 1:
            return value
        if isinstance(value, float) and 0 < value <= 2**32 - 1 and value.is_integer():
            return int(value)
    return None


def parse_catalogue_capabilities(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize provider discovery facts without inferring from model IDs."""
    architecture = row.get("architecture") if isinstance(row.get("architecture"), Mapping) else {}
    inference = row.get("inference_metadata") if isinstance(row.get("inference_metadata"), Mapping) else {}
    model_info = row.get("model_info") if isinstance(row.get("model_info"), Mapping) else {}
    caps = row.get("capabilities")
    cap_map = caps if isinstance(caps, Mapping) else {}
    effort = row.get("effort") if isinstance(row.get("effort"), Mapping) else {}
    levels = _string_levels(effort.get("supported_levels")) or _string_levels(cap_map.get("reasoning_effort"))
    default = effort.get("default_level") or cap_map.get("default_reasoning_effort")
    raw = row.get("reasoning")
    reasoning = dict(raw) if isinstance(raw, Mapping) else ({"supported": raw} if isinstance(raw, bool) else {})
    if isinstance(cap_map.get("reasoning"), bool) and "supported" not in reasoning:
        reasoning["supported"] = cap_map["reasoning"]
    for field in ("mode", "can_disable", "fixed_level"):
        if field not in reasoning and field in effort:
            reasoning[field] = effort[field]
    if "reasoning" in _string_set(caps) and "supported" not in reasoning:
        reasoning["supported"] = True
    return {
        "context_window": _positive_catalog_int(
            row.get("context_window"), row.get("context_length"),
            row.get("max_context_length"), row.get("inputTokenLimit"), model_info.get("context_window")),
        "max_output_tokens": _positive_catalog_int(
            row.get("max_output_tokens"), row.get("max_completion_tokens"),
            row.get("max_completions_tokens"), row.get("outputTokenLimit"), model_info.get("max_output_tokens")),
        "input_modalities": _modalities(row.get("input_modalities") or architecture.get("input_modalities") or inference.get("request_modality")),
        "output_modalities": _modalities(row.get("output_modalities") or architecture.get("output_modalities") or inference.get("response_modality")),
        "tool_use": normalize_tool_use_capability(dict(row)),
        "reasoning": normalize_reasoning_capability(
            effort_levels=levels,
            effort_default=default if isinstance(default, str) else "",
            raw_reasoning=reasoning, source="provider-discovery"),
        "evidence": capability_evidence(row),
    }


# User-supplied model facts are *declarations*, never verified deployment
# observations.  Keep them in one small, strictly validated field vocabulary.
_MANUAL_MODALITIES = frozenset({"text", "image", "audio", "video", "file", "spatial", "action", "state", "vector"})
_MANUAL_TASKS = frozenset({"agent_chat", "text_generation", "embedding", "rerank",
    "image_generation", "image_edit", "video_generation", "video_edit", "music_generation", "speech_synthesis",
    "transcription", "audio_generation", "world_generation", "world_reconstruction",
    "simulation", "workflow", "decision", "classification", "scoring", "reward",
    "moderation", "robotics", "time_series", "code_generation", "multimodal_understanding",
    "information_extraction", "translation_summarization", "object_detection", "image_segmentation",
    "three_d_generation_reconstruction", "tabular_prediction", "bio_sequence_protein",
    "molecular_materials", "action_environment_prediction", "video_understanding", "ocr_document_understanding", "unknown"})
_MANUAL_LEVELS = frozenset({"minimal", "low", "medium", "high", "xhigh", "max"})

# Presentation-only task groups for the model browser. The accepted task IDs
# remain unchanged; every editor task belongs to exactly one browse group.
TASK_FILTER_GROUPS = {
    "agent": ("agent_chat", "workflow", "decision"),
    "text": ("text_generation", "translation_summarization", "information_extraction"),
    "code": ("code_generation",),
    "image": ("image_generation", "image_edit", "multimodal_understanding",
              "object_detection", "image_segmentation", "ocr_document_understanding"),
    "audio": ("audio_generation", "music_generation", "speech_synthesis", "transcription"),
    "video": ("video_generation", "video_edit", "video_understanding"),
    "retrieval": ("embedding", "rerank", "classification", "moderation", "scoring"),
    "data": ("tabular_prediction", "time_series"),
    "special": ("world_generation", "world_reconstruction", "simulation", "robotics",
                "bio_sequence_protein", "molecular_materials",
                "action_environment_prediction", "three_d_generation_reconstruction", "reward"),
    "unknown": ("unknown",),
}
# Quick picks are a curated view of the same capability/profile fields used by
# the editor, not another persistence schema.
QUICK_CAPABILITY_FILTERS = (
    "tool_use:true", "reasoning_supported:true", "input_modalities:image",
    "output_modalities:image", "input_modalities:audio", "output_modalities:audio",
    "input_modalities:video", "profile:structured_outputs:true",
)
PROFILE_FIELDS = {
    "parallel_tool_calls": "bool", "structured_outputs": "bool",
    "json_mode": "bool", "computer_use": "bool",
    "temperature_adjustable": "bool", "top_p_adjustable": "bool",
    "seed_supported": "bool", "logprobs_supported": "bool",
    "streaming": "bool", "batch_api": "bool", "prompt_cache": "bool",
    "open_weights": "bool",
    "reasoning_budget_max": "int", "requests_per_minute": "int",
    "tokens_per_minute": "int",
    "input_price_per_million": "decimal", "output_price_per_million": "decimal",
    "price_currency": "currency",
    "api_mode": "api", "speech_protocol": "speech", "transcription_protocol": "asr", "video_protocol": "video", "media_protocol": "media", "version_status": "status",
    "release_date": "date", "deprecation_date": "date",
    "replacement_model": "name", "license": "name",
    "benchmark_note": "note",
}
_ALLOWED = {
    "api": {"chat", "responses", "messages", "embedding", "rerank", "image", "audio", "video", "other"},
    "status": {"active", "preview", "legacy", "deprecated", "retired", "unknown"},
    "speech": IMPLEMENTED_TASK_PROTOCOLS["speech_synthesis"],
    "asr": IMPLEMENTED_TASK_PROTOCOLS["transcription"],
    "video": IMPLEMENTED_TASK_PROTOCOLS["video_generation"],
    "media": MEDIA_PROTOCOLS,
}

def model_capability_vocabulary() -> dict[str, Any]:
    """Read-only vocabulary for the editor and list filters.

    Returned identifiers are precisely those accepted by manual capability
    validation. No manual declaration or metadata source is treated as proof of
    runtime support; the route/picker retains its own evidence policy.
    """
    return {
        "profile_fields": dict(PROFILE_FIELDS),
        "profile_values": {"api_mode": sorted(_ALLOWED["api"]),
                           "speech_protocol": sorted(_ALLOWED["speech"]),
                           "transcription_protocol": sorted(_ALLOWED["asr"]),
                           "video_protocol": sorted(_ALLOWED["video"]),
                           "media_protocol": sorted(_ALLOWED["media"]),
                           "version_status": sorted(_ALLOWED["status"])},
        "task_types": sorted(_MANUAL_TASKS - {"unknown"}) + ["unknown"],
        "task_filter_groups": {key: list(ids) for key, ids in TASK_FILTER_GROUPS.items()},
        "quick_capability_filters": list(QUICK_CAPABILITY_FILTERS),
        "modalities": [name for name in ("text", "image", "audio", "video", "file",
                                  "spatial", "action", "state", "vector")
                       if name in _MANUAL_MODALITIES],
        "effort_levels": [name for name in ("minimal", "low", "medium", "high", "xhigh", "max")
                          if name in _MANUAL_LEVELS],
        "filter_fields": ["input_modalities", "output_modalities", "tool_use",
                          "reasoning_supported", "reasoning_can_disable",
                          "effort_supported_levels", "effort_requires_thinking", "context_window", "max_output_tokens"],
    }


_MANUAL_BOOLEAN_FIELDS = frozenset({"tool_use", "reasoning_supported", "reasoning_can_disable", "effort_requires_thinking"})
_MANUAL_POSITIVE_FIELDS = frozenset({"context_window", "max_output_tokens"})
_MANUAL_LIST_FIELDS = {
    "input_modalities": _MANUAL_MODALITIES,
    "output_modalities": _MANUAL_MODALITIES,
    "task_types": _MANUAL_TASKS,
    "effort_supported_levels": _MANUAL_LEVELS,
}
MANUAL_CAPABILITY_FIELDS = frozenset(_MANUAL_BOOLEAN_FIELDS | _MANUAL_POSITIVE_FIELDS | _MANUAL_LIST_FIELDS.keys())


def validate_manual_capability(field: str, value: Any) -> Any:
    """Validate one explicit user claim; never infer or probe a model."""
    if not isinstance(field, str):
        raise ValueError("manual capability field must be a string")
    if field in _MANUAL_BOOLEAN_FIELDS and type(value) is bool:
        return value
    if field in _MANUAL_POSITIVE_FIELDS and type(value) is int and 0 < value <= 2**32 - 1:
        return value
    if field in _MANUAL_LIST_FIELDS and isinstance(value, list) and len(value) <= (32 if field == "task_types" else 12):
        allowed = _MANUAL_LIST_FIELDS[field]
        if all(isinstance(v, str) and v in allowed for v in value) and len(value) == len(set(value)):
            return list(value)
    raise ValueError("invalid manual model capability field or value")


def deployment_binding(instance_id: str, endpoint: str, transport: str,
                       invocation_target: str, credential_record: str) -> str:
    """Fingerprint a concrete connection; secrets never leave the digest."""
    scope = [instance_id, endpoint.rstrip('/'), transport, invocation_target, credential_record]
    return hashlib.sha256(json.dumps(scope, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def resolve_manual_capabilities(automatic: Mapping[str, Any], task_types: Iterable[str],
                                fields: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Normalize user declarations without claiming provider verification.

    Shared by the model editor preview and the deployment-bound runtime loader;
    this function is pure and never changes an active execution policy.
    """
    effective = deepcopy(dict(automatic))
    tasks = list(task_types)
    changes = {field: validate_manual_capability(field, value) for field, value in fields.items()}
    if "task_types" in changes:
        tasks = changes.pop("task_types")
    for field in ("tool_use", "context_window", "max_output_tokens", "input_modalities", "output_modalities"):
        if field in changes:
            effective[field] = changes.pop(field)
    if changes:
        raw = deepcopy(effective.get("reasoning") or {})
        thinking = raw.setdefault("thinking", {})
        effort = raw.setdefault("effort", {})
        if "reasoning_supported" in changes:
            supported = changes["reasoning_supported"]
            was_unsupported = thinking.get("supported") is False
            thinking["supported"] = raw["supported"] = supported
            if not supported:
                raw["mode"] = "none"
                if "effort_supported_levels" not in changes and not was_unsupported:
                    # Do not reinterpret stale, thinking-dependent automatic
                    # effort as independent merely because Thinking was denied.
                    raw["levels"] = raw["wire_levels"] = []
                    raw["default"] = ""
                    effort.update({"levels": [], "wire_levels": [], "default": "", "fixed_level": ""})
                # Explicitly supplied independent effort survives the negative
                # Thinking statement; its wire remains transport-gated.
            elif raw.get("mode") == "none":
                raw["mode"] = "unknown"
            if supported and was_unsupported and "reasoning_can_disable" not in changes:
                # "unsupported" implied disabled=false, not necessarily fixed-on.
                thinking["can_disable"] = raw["can_disable"] = None
                thinking["default_enabled"] = raw["default_enabled"] = None
        if "reasoning_can_disable" in changes:
            can_disable = changes["reasoning_can_disable"]
            thinking["can_disable"] = raw["can_disable"] = can_disable
            if can_disable and "reasoning_supported" not in changes:
                thinking["supported"] = raw["supported"] = True
            if raw.get("mode") in {"none", "fixed", "toggle"} and can_disable:
                raw["mode"] = "unknown"  # Prior mode cannot override an explicit user fact.
            elif raw.get("mode") in {"fixed", "toggle"}:
                raw["mode"] = "unknown"
        if "effort_requires_thinking" in changes:
            effort["requires_thinking"] = changes["effort_requires_thinking"]
        if "effort_supported_levels" in changes:
            levels = changes["effort_supported_levels"]
            effort["levels"] = raw["levels"] = raw["wire_levels"] = list(levels)
            effort["wire_levels"] = list(levels)
            if effort.get("default") not in levels:
                effort["default"] = raw["default"] = ""
            if levels and "reasoning_supported" not in changes and thinking.get("supported") is not False:
                thinking["supported"] = raw["supported"] = True
            if raw.get("mode") in {"fixed", "toggle"} and levels:
                raw["mode"] = "unknown"
        effective["reasoning"] = normalize_reasoning_capability(raw_reasoning=raw)
    return effective, tasks
