"""Read-only capability metadata from configured loopback-native model servers.

No inference calls, no automatic model loading, and no LAN/cloud host scanning.
Only exact loopback origins configured by the user are considered.  Native
model claims describe a runtime, not a passed ACP tool-call conformance test.
"""
from __future__ import annotations

from . import secure_http

from dataclasses import replace
from typing import Any, Mapping
from urllib.parse import urlsplit
import json
import urllib.error
import urllib.request

from .models.discovery import DiscoveredModel

_MAX_BODY = 3 * 1024 * 1024
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


def _origin(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return ""
    if parsed.hostname not in _LOOPBACK:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _open_no_redirect(request: urllib.request.Request, timeout: float):
    return secure_http.open_request(request, timeout=timeout)


def _request_json(url: str, *, api_key: str = "", payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8") if payload is not None else None,
                                     headers=headers, method="POST" if payload is not None else "GET")
    with _open_no_redirect(request, timeout=2.5) as response:
        content = response.read(_MAX_BODY + 1)
    if len(content) > _MAX_BODY:
        raise ValueError("native metadata response too large")
    obj = json.loads(content)
    return obj if isinstance(obj, dict) else {}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _native_merge(model: DiscoveredModel, facts: Mapping[str, Any]) -> DiscoveredModel:
    provenance = dict(model.capability_evidence)
    conflicts = set(model.capability_conflicts)
    changed: dict[str, Any] = {}
    task = facts.get("_native_task_type")
    if task in {"embedding", "decision"}:
        changed.update(task_types=(task,), agent_candidate=False,
                       classification_evidence="local-native-declared")
    options = facts.get("_native_reasoning_options")
    if isinstance(options, (list, tuple)):
        filtered = tuple(value for value in options if value in {"off", "on", "low", "medium", "high", "xhigh"})
        if filtered:
            changed["native_reasoning_options"] = filtered
            default = facts.get("_native_reasoning_default")
            if default in filtered:
                changed["native_reasoning_default"] = default
    for field, value in facts.items():
        if field.startswith("_native_"):
            continue
        if value is None:
            continue
        attr = "reasoning_supported" if field == "reasoning" else field
        existing = getattr(model, attr, None)
        if existing is None or existing == ():
            changed[attr] = value
            provenance[field] = "local-native-declared"
        elif existing != value:
            # The OpenAI-compatible API may expose less than the local weight
            # supports. Preserve the endpoint's actual declaration and surface
            # a conflict rather than manufacturing ACP transport support.
            conflicts.add(field)
    return replace(model, **changed, capability_evidence=tuple(sorted(provenance.items())),
                   capability_conflicts=tuple(sorted(conflicts)))


def _lmstudio_facts(record: Mapping[str, Any]) -> dict[str, Any]:
    cap = record.get("capabilities") if isinstance(record.get("capabilities"), dict) else {}
    reason = cap.get("reasoning") if isinstance(cap.get("reasoning"), dict) else {}
    options = reason.get("allowed_options") if isinstance(reason.get("allowed_options"), list) else []
    typ = str(record.get("type") or "").lower()
    return {
        "tool_use": True if cap.get("trained_for_tool_use") is True else None,
        "reasoning": bool(options) if options else None,
        "context_window": _positive_int(record.get("max_context_length")),
        "input_modalities": ("text", "image") if cap.get("vision") is True else None,
        "output_modalities": ("text",) if typ == "llm" else None,
        "_native_task_type": typ if typ in {"embedding", "decision"} else None,
        # LM Studio's allowed_options apply to its native REST API.  They do
        # not prove that OpenAI-compatible reasoning_effort accepts them.
        "_native_reasoning_options": options,
        "_native_reasoning_default": reason.get("default"),
    }


def _ollama_facts(record: Mapping[str, Any]) -> dict[str, Any]:
    names = {item.lower() for item in record.get("capabilities", []) if isinstance(item, str)} if isinstance(record.get("capabilities"), list) else set()
    info = record.get("model_info") if isinstance(record.get("model_info"), dict) else {}
    context = max((_positive_int(value) or 0 for key, value in info.items() if key.endswith(".context_length")), default=0)
    return {
        "tool_use": "tools" in names if names else None,
        "reasoning": "thinking" in names if names else None,
        "context_window": context or None,
        "input_modalities": ("text", "image") if "vision" in names else None,
        "output_modalities": ("text",) if "completion" in names else None,
        "_native_task_type": "embedding" if "embedding" in names and "completion" not in names else None,
    }


def enrich_loopback_models(models: list[DiscoveredModel], base_url: str, *, api_key: str = "") -> list[DiscoveredModel]:
    """Inspect LM Studio/Ollama natives only on loopback, without generation.

    The `model` passed to Ollama is the exact discovered ID; a local nickname
    never gets replaced by an inferred weight name.  Limit per-model requests.
    """
    origin = _origin(base_url)
    if not origin or not models:
        return models
    # Native endpoints are allowed to be absent (e.g. vLLM/OpenAI-compatible).
    # A model response is accepted only for the exact model key, never a
    # display-name/fuzzy match.
    try:
        lm = _request_json(origin + "/api/v1/models", api_key=api_key)
        records = lm.get("models") if isinstance(lm.get("models"), list) else None
        if records is not None:
            keyed: dict[str, Mapping[str, Any]] = {}
            for record in records[:5000]:
                if isinstance(record, dict) and isinstance(record.get("key"), str):
                    keyed[record["key"]] = record
                    for instance in record.get("loaded_instances", []) if isinstance(record.get("loaded_instances"), list) else []:
                        if isinstance(instance, dict) and isinstance(instance.get("id"), str):
                            keyed[instance["id"]] = record
            return [_native_merge(model, _lmstudio_facts(keyed[model.id])) if model.id in keyed else model for model in models]
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        pass
    try:
        tags = _request_json(origin + "/api/tags", api_key=api_key)
        known = {
            record.get("name") for record in tags.get("models", [])
            if isinstance(record, dict) and isinstance(record.get("name"), str)
        } if isinstance(tags.get("models"), list) else set()
        if not known:
            return models
        result: list[DiscoveredModel] = []
        for model in models:
            if model.id not in known or len(result) >= 64:
                result.append(model)
                continue
            try:
                data = _request_json(origin + "/api/show", api_key=api_key, payload={"model": model.id})
                result.append(_native_merge(model, _ollama_facts(data)))
            except (OSError, ValueError, urllib.error.URLError, TimeoutError):
                result.append(model)
        return result
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        return models
