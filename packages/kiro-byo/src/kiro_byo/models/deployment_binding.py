"""Opaque, revision-bound metadata for correlating existing runtime events.

This is an observation partition, NOT a credential proof or API attestation.
Only BYO-managed connection edits rotate connection_revision; external secret
rotation is not observable here. Legacy connections without a revision remain
unbound rather than promoting historical traces as current evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec, ProviderSpec


def _scope(provider: "ProviderSpec", model: "ModelSpec", transport: str,
           namespace: str) -> str:
    revision = str(getattr(provider, "connection_revision", "") or "")
    scope = (
        namespace, str(provider.id), revision,
        str(provider.type), str(transport), str(provider.base_url),
        str(provider.chat_completions_path), str(provider.credential_ref),
        str(provider.platform_id), str(provider.product_id), str(provider.profile_id),
        str(model.model_id), str(model.wire_model_id), str(model.transport),
    )
    # Never include an API key, headers, user content or subscription tokens.
    return hashlib.sha256(json.dumps(scope, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:32]


def execution_binding(provider: "ProviderSpec", model: "ModelSpec") -> str:
    """Return non-reversible, credential-free tag for a configured execution wire."""
    revision = str(getattr(provider, "connection_revision", "") or "")
    if not re.fullmatch(r"[0-9a-f]{24}", revision):
        return ""
    from ..providers.transport_binding import _effective_provider
    try:
        transport = _effective_provider(provider, model).type
    except (ValueError, RuntimeError):
        return ""
    return _scope(provider, model, transport, "byo-execution-binding-v1")


def continuation_binding(provider: "ProviderSpec", model: "ModelSpec", transport: str) -> str:
    """Scope native continuation to a wire/deployment, even for legacy configs.

    This is not an entitlement or credential attestation. External secret
    rotation without a changed reference/revision is not observable.
    """
    return _scope(provider, model, transport, "byo-continuation-binding-v1")


def model_execution_binding(host, provider, model) -> str:
    """Compatibility entry point; computing an identity owns no runtime resource."""
    return execution_binding(provider, model)
