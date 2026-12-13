"""Conservative, cached community evidence for BYO model capability discovery.

Public catalogues describe *model families*, NOT a relay's deployed endpoint.
Only exact, provider-scoped model identifiers may enrich an official endpoint;
custom relays are never certified by a name match.  Missing is not False.
No inference or paid requests are made here.
"""
from __future__ import annotations

from .. import secure_http

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping
import json
import os
import tempfile
import time
import urllib.request

from .discovery import DiscoveredModel
from ..paths import app_home

# Fixed HTTPS origins; user-controlled metadata can never choose fetch targets.
_CATALOG_URLS = {
    "models.dev": "https://models.dev/models.json?type=all",
    "models.dev.providers": "https://models.dev/api.json?type=all",
    "litellm": "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
}
_CACHE_TTL = 24 * 60 * 60
_RETRY_TTL = 30 * 60
_MAX_BYTES = 24 * 1024 * 1024
_MAX_RECORDS = 50000

# Preset identity describes the actual provider family, not a guessed model
# behind a private relay.  A provider's own discovery facts still take priority.
_FAMILIES: dict[str, frozenset[str]] = {
    "openai": frozenset({"openai"}),
    "anthropic": frozenset({"anthropic"}),
    "gemini": frozenset({"google", "gemini"}),
    "deepseek": frozenset({"deepseek"}),
    "qwen": frozenset({"alibaba", "qwen", "dashscope"}),
    "xiaomi": frozenset({"xiaomi", "mimo"}),
    "xiaomi-tokenplan": frozenset({"xiaomi", "mimo"}),
    "moonshot": frozenset({"moonshot", "moonshotai", "kimi"}),
    "zhipu": frozenset({"zhipu", "zhipuai", "glm"}),
    "grok": frozenset({"xai", "x-ai"}),
    "mistral": frozenset({"mistral"}),
    "cohere": frozenset({"cohere"}),
    "minimax": frozenset({"minimax"}),
    "hunyuan": frozenset({"tencent", "hunyuan"}),
    "qianfan": frozenset({"baidu", "qianfan"}),
    "stepfun": frozenset({"stepfun"}),
}
_FIELDS = ("tool_use", "reasoning", "context_window", "max_output_tokens", "input_modalities", "output_modalities")


def _cache_root() -> Path:
    return app_home() / "data" / "model_metadata_cache"


def _read_json(path: Path) -> Mapping[str, Any]:
    try:
        if path.stat().st_size > _MAX_BYTES:
            return {}
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def _fetch_catalogue(url: str, *, timeout: float = 5.0) -> Mapping[str, Any]:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Kiro-BYO-Model-Metadata/1"})
    with secure_http.open_request(request, timeout=timeout) as response:
        payload = response.read(_MAX_BYTES + 1)
    if len(payload) > _MAX_BYTES:
        raise ValueError("community catalogue exceeded the size limit")
    result = json.loads(payload.decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("community catalogue is not a JSON object")
    return result


def _atomic_json(path: Path, raw: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".catalog-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(raw, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass


def public_catalogues(*, refresh: bool = False, cache_root: Path | None = None, sources: tuple[str, ...] = ("models.dev", "litellm")) -> dict[str, Mapping[str, Any]]:
    """Return cached catalogues; refresh on an explicit user-driven request.

    Failed downloads never replace a working cache and are backed off.  Import
    and ordinary inference never access external catalogues.  Cache contains
    public metadata only, never provider URLs, local model lists, or secrets.
    """
    root = cache_root or _cache_root()
    result: dict[str, Mapping[str, Any]] = {}
    for name in sources:
        url = _CATALOG_URLS[name]
        path = root / (name.replace(".", "-") + ".json")
        cached = _read_json(path)
        try:
            age = max(0, time.time() - path.stat().st_mtime)
        except OSError:
            age = float("inf")
        retry_path = root / (name.replace(".", "-") + ".retry")
        try:
            backed_off = time.time() - retry_path.stat().st_mtime < _RETRY_TTL
        except OSError:
            backed_off = False
        if refresh and age >= _CACHE_TTL and not backed_off:
            try:
                fetched = _fetch_catalogue(url)
                if fetched:
                    _atomic_json(path, fetched)
                    cached = fetched
                    retry_path.unlink(missing_ok=True)
            except (OSError, ValueError, TimeoutError, UnicodeError):
                # A read-only cache directory must not break normal provider
                # discovery or destroy an older valid snapshot.
                try:
                    root.mkdir(parents=True, exist_ok=True)
                    retry_path.touch()
                except OSError:
                    pass
        if cached:
            result[name] = cached
    return result


def _match_model(raw: Mapping[str, Any], model_id: str, families: frozenset[str], *, source: str) -> Mapping[str, Any]:
    """Exact ID within an allowed model family, without fuzzy name matching."""
    if not model_id or len(model_id) > 256 or len(raw) > _MAX_RECORDS:
        return {}
    records = raw.get("models") if isinstance(raw.get("models"), dict) else raw
    if not isinstance(records, dict):
        return {}
    names: list[str] = [model_id]
    if "/" not in model_id:
        names += [f"{family}/{model_id}" for family in sorted(families)]
    candidates: list[Mapping[str, Any]] = []
    for key in names:
        row = records.get(key)
        if not isinstance(row, dict):
            continue
        namespace = key.split("/", 1)[0].lower() if "/" in key else ""
        if source == "litellm":
            listed_provider = str(row.get("litellm_provider") or "").lower()
            if listed_provider and listed_provider not in families:
                continue
            if namespace not in families and listed_provider not in families:
                continue
        elif namespace not in families:
            # models.dev canonical keys need a provable lab/family namespace.
            continue
        candidates.append(row)
    return candidates[0] if len(candidates) == 1 else {}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0 and float(value).is_integer():
        return int(value)
    return None


def _modalities(value: Any) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    result = []
    for item in value:
        if not isinstance(item, str):
            continue
        kind = item.strip().lower().split("/", 1)[0]
        if kind in {"text", "image", "audio", "video", "file"} and kind not in result:
            result.append(kind)
    return tuple(result) or None


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict) and isinstance(value.get("supported"), bool):
        return value["supported"]
    return None


def _modeldev_facts(row: Mapping[str, Any]) -> dict[str, Any]:
    capabilities = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
    limits = row.get("limit") if isinstance(row.get("limit"), dict) else {}
    modalities = row.get("modalities") if isinstance(row.get("modalities"), dict) else {}
    return {
        "tool_use": _as_bool(capabilities.get("tools", row.get("tool_call"))),
        "reasoning": _as_bool(capabilities.get("reasoning", row.get("reasoning"))),
        "context_window": _positive_int(limits.get("context")),
        "max_output_tokens": _positive_int(limits.get("output")),
        "input_modalities": _modalities(modalities.get("input")),
        "output_modalities": _modalities(modalities.get("output")),
    }


def _litellm_facts(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "tool_use": _as_bool(row.get("supports_function_calling")),
        "reasoning": _as_bool(row.get("supports_reasoning")),
        # LiteLLM max_input_tokens is not the full context window; legacy
        # max_tokens can mean output or total depending on the entry.  Do not
        # silently equate either with BYO context_window.
        "context_window": None,
        "max_output_tokens": _positive_int(row.get("max_output_tokens")),
        # supports_vision=true proves one ability, not the exhaustive list of
        # input modalities; do not replace a missing list with guessed values.
        "input_modalities": None,
        "output_modalities": None,
    }


def _model_fact(model: DiscoveredModel, field: str) -> Any:
    return model.reasoning_supported if field == "reasoning" else getattr(model, field)


def _combine(model: DiscoveredModel, candidates: list[tuple[str, Mapping[str, Any]]]) -> DiscoveredModel:
    sources = dict(model.capability_evidence)
    modifications: dict[str, Any] = {}
    conflicts = list(model.capability_conflicts)
    for field in _FIELDS:
        declared = _model_fact(model, field)
        chosen = declared
        chosen_source = sources.get(field, "")
        for source, facts in candidates:
            value = facts.get(field)
            if value is None:
                continue
            if chosen is None or chosen == ():
                chosen, chosen_source = value, source
            elif chosen == value and chosen_source == "bundled-profile":
                # Exact, current community metadata corroborates a bundled
                # fallback. Attribute the fact to the refreshed reference.
                chosen_source = source
            elif chosen != value:
                # Bundled defaults are not stronger than updated community
                # evidence.  But conflicts between community sources must not
                # silently create a false capability on an unknown endpoint.
                if chosen_source == "bundled-profile":
                    chosen, chosen_source = value, source
                elif chosen_source in {"models.dev", "litellm"}:
                    chosen = None
                    chosen_source = "conflicting-community"
                if field not in conflicts:
                    conflicts.append(field)
        if chosen is not None and chosen != () and (chosen != declared or chosen_source != sources.get(field)):
            if field == "reasoning":
                modifications["reasoning_supported"] = chosen
                # A Boolean reasoning claim NEVER creates effort controls.
                # A confirmed negative supersedes stale bundled effort hints.
                if chosen is False:
                    modifications.update(
                        reasoning_mode="unsupported", effort_supported_levels=(),
                        effort_default_level="", reasoning_fixed_level="",
                        reasoning_can_disable=None,
                    )
            else:
                modifications[field] = chosen
            sources[field] = chosen_source
        elif chosen is None and chosen_source == "conflicting-community":
            if field == "reasoning":
                modifications.update(
                    reasoning_supported=None, reasoning_mode="unknown",
                    effort_supported_levels=(), effort_default_level="",
                    reasoning_fixed_level="", reasoning_can_disable=None,
                )
            else:
                modifications[field] = () if field.endswith("modalities") else None
            sources.pop(field, None)
    return replace(model, **modifications, capability_evidence=tuple(sorted(sources.items())),
                   capability_conflicts=tuple(sorted(set(conflicts))))


def enrich_official_models(models: list[DiscoveredModel], preset_id: str, catalogues: Mapping[str, Mapping[str, Any]]) -> list[DiscoveredModel]:
    """Enrich exact official-family IDs; do not use for custom relays.

    Model IDs, invocation targets, candidate task types and routing scores are
    never rewritten by public community model specifications.
    """
    families = _FAMILIES.get(preset_id.lower())
    if not families or not catalogues:
        return models
    enriched: list[DiscoveredModel] = []
    for model in models:
        evidence: list[tuple[str, Mapping[str, Any]]] = []
        for source, parser in (("models.dev", _modeldev_facts), ("litellm", _litellm_facts)):
            raw = catalogues.get(source, {})
            row = _match_model(raw, model.id, families, source=source)
            if row:
                evidence.append((source, parser(row)))
        enriched.append(_combine(model, evidence) if evidence else model)
    return enriched


def enrich_endpoint_models(models: list[DiscoveredModel], base_url: str,
                           catalogues: Mapping[str, Mapping[str, Any]]) -> list[DiscoveredModel]:
    """Register only exact live/cached endpoint facts, with community provenance.

    Never promote offline drawer seeds, deployment aliases, pricing or wire
    controls. Explicit discovery facts and recorded conflicts remain authoritative.
    """
    rows = [{"id": m.id, "invocation_target": m.wire_model_id} for m in models]
    projection = public_model_references([{"id": "discovery", "official_endpoint": True,
                                           "base_url": base_url, "models": rows}], catalogues)
    facts = {r["model_id"]: r["fields"] for r in projection["references"]}
    result = []
    for model in models:
        fields = facts.get(model.id, {})
        candidates = {field: fields.get("reasoning_supported" if field == "reasoning" else field)
                      for field in _FIELDS if field not in model.capability_conflicts
                      and _model_fact(model, field) in (None, ())}
        result.append(_combine(model, [("models.dev", candidates)]) if candidates else model)
    return result


def public_model_references(providers: list[dict[str, Any]], catalogues: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Read-only product-specific references, never runtime capability claims.

    Only the official endpoint and exact model ID can identify a catalogue row.
    Disagreement is omitted per field. No local connection data leaves this process.
    """
    eligible = [p for p in providers if p.get("official_endpoint") is True and p.get("models")]
    if not eligible:
        return {"references": [], "catalogue_available": False}
    use_seed = catalogues is None
    if catalogues is None:
        catalogues = public_catalogues(refresh=True, sources=("models.dev.providers",))
    raw = catalogues.get("models.dev.providers", {})
    seed = _read_json(Path(__file__).resolve().parents[1] / "catalog" / "model_reference_seed.v1.json").get("providers", {}) if use_seed else {}
    by_endpoint: dict[str, list[Mapping[str, Any]]] = {}
    for entry in raw.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("api"), str) or not isinstance(entry.get("models"), dict):
            continue
        by_endpoint.setdefault(entry["api"].rstrip("/"), []).append(entry["models"])
    seeds_by_endpoint = {entry["api"].rstrip("/"): entry["models"] for entry in seed.values() if isinstance(entry, dict) and isinstance(entry.get("api"), str) and isinstance(entry.get("models"), dict)}
    references = []
    for provider in eligible:
        base = str(provider.get("base_url") or "")
        groups = by_endpoint.get(base.rstrip("/"), [])
        # First-party SDK-backed provider records can omit api. Do not extend
        # that identity fallback to subscription products or custom relays.
        if not groups and provider.get("entitlement") == "usage":
            families = _FAMILIES.get(str(provider.get("preset_id") or ""), frozenset())
            groups = [entry["models"] for key, entry in raw.items()
                      if key in families and isinstance(entry, dict) and not entry.get("api") and isinstance(entry.get("models"), dict)]
        for model in provider["models"]:
            model_id = model.get("id")
            if not isinstance(model_id, str) or model.get("invocation_target", model_id) != model_id:
                continue
            facts_by_row = []
            for group in groups:
                row = group.get(model_id)
                if not isinstance(row, dict) or row.get("id", model_id) != model_id:
                    continue
                facts = _modeldev_facts(row)
                facts["reasoning_supported"] = facts.pop("reasoning")
                for dest, src in (("structured_outputs", "structured_output"), ("temperature_adjustable", "temperature"), ("open_weights", "open_weights")):
                    facts[dest] = _as_bool(row.get(src))
                release = row.get("release_date")
                if isinstance(release, str) and len(release) == 10:
                    try:
                        from datetime import date
                        facts["release_date"] = date.fromisoformat(release).isoformat()
                    except ValueError:
                        pass
                facts_by_row.append(facts)
            fields = {}
            for key in set().union(*(f.keys() for f in facts_by_row)):
                values = [f[key] for f in facts_by_row if f.get(key) is not None]
                if values and all(v == values[0] for v in values):
                    fields[key] = values[0]
            # A seed is a small, dated offline reference, not a substitute for
            # an explicit conflicting live field or an authoritative limit.
            seed_row = seeds_by_endpoint.get(base.rstrip("/"), {}).get(model_id)
            seed_used = False
            if isinstance(seed_row, dict):
                fallback = _modeldev_facts(seed_row)
                fallback["reasoning_supported"] = fallback.pop("reasoning")
                fallback["structured_outputs"] = _as_bool(seed_row.get("structured_output"))
                for key, value in fallback.items():
                    if value is not None and key not in fields and not any(f.get(key) is not None for f in facts_by_row):
                        fields[key] = value
                        seed_used = True
            if fields:
                references.append({"provider_id": provider["id"], "base_url": base,
                                   "connection_revision": provider.get("connection_revision", ""),
                                   "model_id": model_id, "source": "public-snapshot" if seed_used else "models.dev", "fields": fields})
    return {"references": references, "catalogue_available": bool(raw or seed)}
