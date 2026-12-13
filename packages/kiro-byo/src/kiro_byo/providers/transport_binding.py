"""Pure, runtime-shared provider/model transport selection.

Used by execution, capability drawer, and route preflight. It never changes the
saved connection or guesses that an arbitrary relay supports a native wire.
"""
from __future__ import annotations

from dataclasses import replace

from ..resource_contracts import ModelSpec, ProviderSpec, _ALLOWED_TRANSPORTS
from ..bailian_contract import effective_chat_transport
from .base import ProviderError

_INSTALLED_TRANSPORTS = frozenset(_ALLOWED_TRANSPORTS)


def _effective_provider(provider: ProviderSpec, model_spec: ModelSpec | None) -> ProviderSpec:
    """Apply a verified per-model transport without changing provider identity.

    Some official catalogues expose multiple generations through one endpoint,
    but only a subset supports the richer Responses protocol.  A model-level
    override keeps those models full-fidelity while older models continue using
    the provider's safe default transport.
    """
    override = str(getattr(model_spec, "transport", "") or "").strip().lower()
    from ..bailian_contract import restrict_connection_model_transport
    from ..provider_catalog import restrict_product_model_transport
    override = restrict_product_model_transport(provider.preset_id, provider.base_url, restrict_connection_model_transport(provider.base_url, {"transport": override}))["transport"]
    if not override:
        effective = effective_chat_transport(
            provider.base_url, provider.chat_completions_path, provider.type, "",
            model_spec.wire_model_id if model_spec is not None else "",
        )
        return replace(provider, type=effective) if effective != provider.type else provider
    if override == provider.type:
        return provider
    if override not in _INSTALLED_TRANSPORTS:
        raise ProviderError(
            f"unsupported model transport {override!r} for {model_spec.model_id!r}",
            failover_allowed=False,
        )
    return replace(provider, type=override)

