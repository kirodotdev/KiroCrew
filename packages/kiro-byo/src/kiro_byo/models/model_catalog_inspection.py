"""Opt-in read-only full inventory for a configured BYO provider instance.

This intentionally lives outside provider_admin's configuration-write path.
It never sends a completion request, persists a model, or changes a Mode/Type.
"""
from __future__ import annotations

from typing import Any

from ..resource_contracts import ConfigError
from ..credential_store import CredentialStore, CredentialStoreError, decode_provider_secrets
from .discovery import (DiscoveryError, DiscoveredModel, discover_models, filter_agent_models,
                        infer_provider_identity, profile_official_discovered_models)
from ..config import read_raw_config, find_provider_row
from ..credential_store import default_credential_store
from ..provider_catalog import connection_record, official_endpoint_for_preset, discovered_model_record
from .model_capability_enrichment import enrich_connection_models, enrich_fallback_models
from ..provider_catalog import provider_preset


def inspect_provider_model_inventory(
    provider_id: str, *, store: CredentialStore | None = None,
) -> dict[str, Any]:
    """Read-only, opt-in full model catalogue (no inference/probing/config writes).

    This exposes task classification for ALL discovered models, including
    non-chat tasks. It does not change the ACP model picker or Mode/Type rules.
    Endpoint secrets are used only for the configured discovery request, never
    included in the returned payload.
    """
    store = store or default_credential_store()
    provider = find_provider_row(read_raw_config(), provider_id)
    if not isinstance(provider, dict):
        raise ConfigError(f"unknown provider {provider_id!r}")
    base_url = str(provider.get("base_url") or "").strip()
    preset = provider_preset(str(provider.get("preset_id") or "custom")) or provider_preset("custom")
    assert preset is not None
    secret = ""
    ref = str(provider.get("credential_ref") or "").strip()
    if ref:
        saved = store.get(ref)
        if saved is None:
            raise CredentialStoreError(f"provider {provider_id!r} has no configured credentials")
        secret = decode_provider_secrets(saved).api_key
    try:
        _family, _name, models = _discover_for_preset(
            preset, base_url, secret, include_non_agent=True, refresh_public_metadata=True,
        )
    except DiscoveryError as exc:
        message = str(exc)
        if secret:
            message = message.replace(secret, "[REDACTED]")
        raise DiscoveryError(message) from exc
    limit = 2000
    return {
        "provider_id": provider_id,
        "read_only": True,
        "inference_requests": 0,
        "total": len(models),
        "truncated": len(models) > limit,
        "agent_candidates": sum(m.agent_candidate is True for m in models),
        "models": [
            {
                "id": m.id,
                "name": m.name,
                "invocation_target": m.wire_model_id,
                "invocation_target_kind": m.invocation_target_kind,
                "task_types": list(m.task_types),
                "agent_candidate": m.agent_candidate,
                "classification_evidence": m.classification_evidence,
                "classification_conflict": m.classification_conflict,
                "input_modalities": list(m.input_modalities),
                "output_modalities": list(m.output_modalities),
                "tool_use": m.tool_use,
                "reasoning_supported": m.reasoning_supported,
                "effort_supported_levels": list(m.effort_supported_levels),
                "effort_requires_thinking": m.effort_requires_thinking,
                "capability_evidence": dict(m.capability_evidence),
                "capability_conflicts": list(m.capability_conflicts),
                "native_reasoning_options": list(m.native_reasoning_options),
                "native_reasoning_default": m.native_reasoning_default,
                "catalog_source": m.catalog_source,
            }
            for m in models[:limit]
        ],
    }




def _filter_discovered_models(preset: Any, models: list[DiscoveredModel]) -> list[DiscoveredModel]:
    # Always exclude obvious non-agent product rows without generation/model
    # allowlists. Unknown future chat models remain eligible.
    filtered = filter_agent_models(models)
    allow = tuple(str(item).strip() for item in getattr(preset, "discovery_model_allowlist", ()) if str(item).strip())
    if not allow:
        return filtered
    allowed = set(allow)
    return [model for model in filtered if model.id in allowed]


def _profile_discovered_models(preset_id: str, models: list[DiscoveredModel]) -> list[DiscoveredModel]:
    """Compatibility entry; canonical official profiling lives in discovery."""
    return profile_official_discovered_models(preset_id, models, serialize=discovered_model_record)


def _is_official_base(preset: Any, base_url: str) -> bool:
    return official_endpoint_for_preset(preset, base_url)


def _fallback_catalogue(preset: Any, base_url: str) -> tuple[str, str, list[DiscoveredModel]] | None:
    """Return the bundled entitlement snapshot for an official profile.

    This is deliberately a fallback, not an allowlist. Live discovery is tried
    first so a provider/plan can add models without waiting for a Kiro BYO
    release.
    """
    preset_id = str(getattr(preset, "id", "custom"))
    record = connection_record(preset_id, base_url)
    profile = record[2] if record is not None else None
    model_ids = [str(value or "").strip() for value in (getattr(profile, "static_model_ids", ()) or ())]
    model_ids = [value for value in model_ids if value]
    if not model_ids or not _is_official_base(preset, base_url):
        return None
    discovered_id, discovered_name = infer_provider_identity(base_url)
    rows = [
        DiscoveredModel(
            model_id, model_id, capability_source="official-profile",
            invocation_target=model_id, lifecycle="", catalog_source="bundled-fallback",
        )
        for model_id in model_ids
    ]
    models = _profile_discovered_models(preset_id, rows)
    return discovered_id, discovered_name, models


def _discover_for_preset(
    preset: Any, base_url: str, api_key: str, *, include_non_agent: bool = False,
    refresh_public_metadata: bool = False,
) -> tuple[str, str, list[DiscoveredModel]]:
    """Run live model discovery and fall back only when the profile declares it."""
    record = connection_record(str(getattr(preset, "id", "custom")), base_url)
    profile = record[2] if record is not None else None
    policy = str(getattr(profile, "catalog_policy", "live") or "live").strip().lower()
    if policy == "fallback":
        fallback = _fallback_catalogue(preset, base_url)
        if fallback is not None:
            return enrich_fallback_models(fallback, preset.id, base_url, api_key, refresh_public_metadata)

    discovery_url = str(getattr(profile, "discovery_url", "") or "").strip()
    auth_style = str(getattr(profile, "discovery_auth", getattr(preset, "discovery_auth", "bearer")) or "bearer")
    discovery_headers = tuple(getattr(profile, "discovery_headers", ()) or ())
    if not _is_official_base(preset, base_url):
        discovery_url = ""
        discovery_headers = ()
        auth_style = str(getattr(preset, "discovery_auth", "bearer") or "bearer")
    from ..provider_catalog import regional_catalog_endpoint
    discovery_url = regional_catalog_endpoint(getattr(preset, "transport", ""), base_url) or discovery_url
    try:
        discovered_id, discovered_name, models = discover_models(
            base_url,
            api_key,
            endpoint=discovery_url,
            auth_style=auth_style,
            extra_headers=dict(discovery_headers),
            include_non_agent=include_non_agent,
        )
    except DiscoveryError:
        if policy == "live-with-fallback":
            fallback = _fallback_catalogue(preset, base_url)
            if fallback is not None:
                return enrich_fallback_models(fallback, preset.id, base_url, api_key, refresh_public_metadata)
        raise

    if _is_official_base(preset, base_url):
        if include_non_agent:
            # Full inventory keeps non-agent task products; only Agent entries
            # receive the curated chat fallback, without asserting image/video
            # generation protocol support or changing any wire model target.
            chat_rows = [m for m in models if m.agent_candidate]
            profiled = {
                m.id: m for m in _profile_discovered_models(str(getattr(preset, "id", "custom")), chat_rows)
            }
            models = [profiled.get(m.id, m) for m in models]
        else:
            models = filter_agent_models(models)
            allow = tuple(str(item).strip() for item in (getattr(profile, "discovery_model_allowlist", ()) or ()) if str(item).strip())
            if allow:
                allowed = set(allow)
                models = [model for model in models if model.id in allowed]
            else:
                models = _filter_discovered_models(preset, models)
            models = _profile_discovered_models(str(getattr(preset, "id", "custom")), models)
    models = enrich_connection_models(
        models, preset_id=str(getattr(preset, "id", "custom")), base_url=base_url,
        api_key=api_key, official_endpoint=_is_official_base(preset, base_url),
        refresh=refresh_public_metadata,
    )
    if not include_non_agent:
        models = filter_agent_models(models)
        if not models:
            raise DiscoveryError("no Agent-compatible models remain after native capability classification")
    return discovered_id, discovered_name, models

