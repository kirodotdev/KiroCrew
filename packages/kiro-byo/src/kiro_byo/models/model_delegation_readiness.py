"""Passive cross-model specialist readiness for the existing capability drawer.

BYO already executes media specialists through native Crew-authorized tool calls.
This read-only projection does not advertise or invoke a tool, probe a remote API,
change the seven-Type router, or promote a chat model's native modalities.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from ..cardinal.specialist_receipt_contracts import TASK_TOOL_PAIRS
from ..specialist_router import specialist_candidates
from ..cardinal.cardinal_capability import iter_chat_specialists

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec
    from ..config import KiroByoConfig



def delegation_readiness(config: "KiroByoConfig", leader: "ModelSpec", *,
                         evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Count currently eligible *configured* specialist wires, not entitlements.

    No credential is used and no external request is made. Actual advertisement
    is still gated by the app-owned native policy; every paid/specialist call
    must separately pass Crew's host approval and workspace checks.
    """
    claim = (
        "declared_supported" if leader.tool_use is True else
        "declared_unsupported" if leader.tool_use is False else "unknown"
    )
    from ..cardinal_modules.catalog import installed
    from ..resource_contracts import ConfigError
    from ..config import KiroByoConfig
    if installed("tool_layer"):
        from ..cardinal_modules.tool_layer.configuration import load_tool_config
        try:
            config = load_tool_config(config, resolve_credentials=False)
        except (ConfigError, OSError, ValueError, RuntimeError):
            config = KiroByoConfig(())
    else:
        config = KiroByoConfig((), tool_only=True)
    tasks = []
    observations = (evidence or {}).get("specialist", {})
    observed_tasks = observations.get("tasks", {}) if isinstance(observations, Mapping) else {}
    for task, tool in TASK_TOOL_PAIRS:
        candidates = (list(iter_chat_specialists(config, "structured")) if task == "information_extraction"
                      else list(iter_chat_specialists(config, "vision")) if task in {"ocr_document_understanding", "multimodal_understanding"}
                      else list(iter_chat_specialists(config, "text")) if task == "text_generation"
                      else specialist_candidates(config, task))
        observed = observed_tasks.get(task, {}) if isinstance(observed_tasks, Mapping) else {}
        def count(key: str) -> int:
            value = observed.get(key) if isinstance(observed, Mapping) else None
            return min(value, 20000) if type(value) is int and value >= 0 else 0
        tasks.append({"task": task, "tool": tool,
                      "configured_candidates": min(len(candidates), 10000),
                      "status": "configured_not_verified" if candidates else "no_compatible_configuration",
                      "observed": count("observed"), "reported_outputs": count("output_reported"),
                      "pending": count("pending"), "uncertain": count("uncertain")})
    return {"scope": "configuration_and_local_observation_no_api_probe", "lead_tool_claim": claim,
            "permission": "crew_host_required_for_every_specialist_call",
            "native_modalities_promoted": False, "tasks": tasks}
