"""Optional evidence enrichment for BYO provider catalogue discovery.

Separates the provider-facing discovery protocol from untrusted public model
specifications and native loopback metadata.  No cost-bearing calls.
"""
from __future__ import annotations

from .discovery import DiscoveredModel
from .model_metadata_sources import enrich_official_models, enrich_endpoint_models, public_catalogues
from ..native_local_metadata import enrich_loopback_models


def enrich_connection_models(
    models: list[DiscoveredModel], *, preset_id: str, base_url: str,
    api_key: str = "", official_endpoint: bool = False, refresh: bool = False,
) -> list[DiscoveredModel]:
    if not models:
        return models
    if official_endpoint:
        # Public snapshots contain no BYO credentials or customer model IDs.
        from ..provider_products import interactive_plan_endpoint
        # Plan products must match the exact serving endpoint, not the lab
        # namespace of the underlying model. Generic official endpoints retain
        # the existing family evidence before filling exact-endpoint gaps.
        if not interactive_plan_endpoint(base_url):
            models = enrich_official_models(models, preset_id, public_catalogues(refresh=refresh))
        models = enrich_endpoint_models(models, base_url,
            public_catalogues(refresh=refresh, sources=("models.dev.providers",)))
    if refresh:
        # Native reads are only sent to a configured loopback origin.  An
        # arbitrary remote OpenAI-compatible gateway is never probed here.
        models = enrich_loopback_models(models, base_url, api_key=api_key)
    return models


def enrich_fallback_models(
    fallback: tuple[str, str, list[DiscoveredModel]], preset_id: str,
    base_url: str, api_key: str, refresh: bool,
) -> tuple[str, str, list[DiscoveredModel]]:
    """A provider-declared static fallback still receives current evidence."""
    identity, name, models = fallback
    # _fallback_catalogue only returns a snapshot for a verified official URL.
    return identity, name, enrich_connection_models(
        models, preset_id=preset_id, base_url=base_url,
        api_key=api_key, official_endpoint=True, refresh=refresh,
    )
