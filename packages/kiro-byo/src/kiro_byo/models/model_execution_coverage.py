"""Read-only source-of-truth projection of *configured* model execution routes.

An inventory entry and an ability-drawer declaration do not prove API access.
Only adapters already implemented by BYO may appear as configured specialist
routes; this module must never probe a provider or change routing decisions.
"""
from __future__ import annotations

from ..config import KiroByoConfig
from ..specialist_router import specialist_protocol
from ..cardinal.media_contracts import SPECIALIST_TASKS, MEDIA_JSON
from ..providers.transport_binding import _effective_provider
from ..providers.wire_contracts import reasoning_off_contract
from ..providers.protocol_families import protocol_family_public
from ..providers.feature_contracts import feature_contracts
from ..providers.base import ProviderError
from ..cardinal.cardinal_capability import chat_admission_exclusion


def model_execution_coverage(config: KiroByoConfig) -> dict[tuple[str, str], dict]:
    """Return safe UI facts keyed by (provider *instance* id, model id).

    These results are only configured execution eligibility, not paid API
    conformance, subscription entitlement, task quality or permission grants.
    Hidden models are absent because the same runtime configuration is used.
    """
    result: dict[tuple[str, str], dict] = {}
    for provider in config.providers:
        for model in provider.models:
            protocols = [
                {"task": task, "protocol": protocol}
                for task in SPECIALIST_TASKS
                if (protocol := specialist_protocol(provider, model, task)) is not None
            ]
            configured_tasks = {item["task"] for item in protocols}
            catalogue_only = sorted(set(model.task_types) - configured_tasks - {
                "unknown", "agent_chat", "text_generation", "code_generation",
            })
            try:
                bound = _effective_provider(provider, model)
                transport = bound.type
                wire = reasoning_off_contract(transport, model, provider=provider).public()
            except ProviderError:
                transport = str(model.transport or provider.type)
                wire = {"state": "unmapped", "parameter": "", "reason": "unsupported_model_transport",
                        "source": "installed_adapter_contract", "deployment_verified": False}
            exclusion = chat_admission_exclusion(provider, model)
            result[(provider.id, model.model_id)] = {
                "state": "configured" if protocols else "catalogue_only",
                "effective_transport": transport,
                "protocol_family": protocol_family_public(transport),
                "reasoning_off_wire": wire,
                "feature_contracts": feature_contracts(transport, model, provider=provider),
                "model_reasoning_declaration": {
                    "supported": model.reasoning_supported,
                    "can_disable": model.reasoning_can_disable,
                    "source": (str(model.capability_source) if model.capability_source == "official-bailian-wire-contract"
                               else "user_declaration_unverified" if "reasoning_can_disable" in model.manual_capability_fields
                               else str(model.capability_source or "unknown")),
                },
                "agent_candidate": model.agent_candidate,
                "agent_chat_eligible": not bool(exclusion),
                "agent_chat_exclusion_reason": exclusion,
                "protocols": protocols,
                **({"media_json_route_state": provider.media_json_route_state}
                   if dict(model.active_profile).get("media_protocol") == MEDIA_JSON else {}),
                "catalogue_only_tasks": catalogue_only,
                "evidence": "configured_adapter_not_provider_verified",
                "live_api_verified": False,
                "host_e2e_verified": False,
            }
    return result
