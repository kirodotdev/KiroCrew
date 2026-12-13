"""Cardinal System's logical ownership inventory (not a plugin loader).

No IO, discovery, imports of optional modules or network calls at import time.
Physical Python import paths and optional package ABI remain stable. Each
implementation has exactly one functional owner; shared infrastructure is Core.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Module:
    name: str
    group: str
    delivery: str = "core"


MODULES = (
    Module("Provider", "Resource"), Module("Model", "Resource"),
    Module("Account", "Resource"),
    Module("Agent Harness", "Runtime"), Module("Session", "Runtime"),
    Module("Task", "Runtime"),
    Module("Decision Engine", "Decision"),
    Module("Tiga", "Decision", "strategy"), Module("Dyna", "Decision", "strategy"),
    Module("Gaia", "Decision", "strategy"),
    Module("Format", "Capability", "optional"), Module("Tool", "Capability", "optional"),
    Module("BYOM", "Management", "optional"), Module("Diagnostics", "Management"),
)
GROUPS = ("Resource", "Runtime", "Decision", "Capability", "Management")

# Prefix ownership. Longest matching component path wins; no substring matching.
# Account compatibility shims and strategy bridges are assigned to their actual
# functional owner, rather than the package where compatibility requires them.
PREFIXES = {
    "accounts": "Account", "models": "Model", "providers": "Provider",
    "catalog": "Provider", "session": "Session", "runtime": "Agent Harness",
    "cardinal": "Decision Engine", "modes": "Decision Engine",
    "diagnostics": "Diagnostics", "tooling": "Tool",
    "cardinal_modules": "Core", "cardinal_modules/byom": "BYOM",
    "cardinal_modules/format_module": "Format", "cardinal_modules/tool_layer": "Tool",
    "acp": "Core", "host": "Core", "platform": "Core",
    "providers/account_queries.py": "Account", "providers/account_status.py": "Account",
    "models/account_usage.py": "Account", "models/account_status.py": "Account",
    "models/provider_admin.py": "Provider", "models/connection_configuration.py": "Provider",
    "models/connection_health.py": "Provider", "models/connection_health_store.py": "Provider",
    "models/provider_native_search.py": "Provider",
    "cardinal/module_registry.py": "Core", "cardinal/mode_contracts.py": "Core", "cardinal/plan_contracts.py": "Core", "cardinal/media_contracts.py": "Core", "cardinal/specialist_receipt_contracts.py": "Core", "cardinal/session_composition.py": "Core", "modes/contracts.py": "Core", "cardinal/module_manager.py": "Core", "cardinal/runtime_composition.py": "Core", "cardinal/management_composition.py": "Core", "cardinal/system.py": "Core",
    "cardinal/__init__.py": "Core", "cardinal/cardinal_budget.py": "Agent Harness",
    "cardinal/cardinal_context.py": "Session", "cardinal/context_budget.py": "Session",
    "cardinal/wire_limits.py": "Session",
    "cardinal/cardinal_scheduler.py": "Agent Harness", "cardinal/recovery_policy.py": "Agent Harness",
    "runtime/agent_runtime.py": "Task", "runtime/agent_team.py": "Task",
    "runtime/agent_plan_lifecycle.py": "Task", "runtime/subagent_execution.py": "Task",
    "runtime/task_resume.py": "Task", "runtime/task_admission_contract.py": "Task", "runtime/subagent_tool_policy.py": "Task", "runtime/turn_relay.py": "Task", "runtime/run_recovery.py": "Session",
    "runtime/turn_telemetry_builder.py": "Diagnostics",
    "runtime/mcp_client.py": "Tool", "runtime/mcp_transports.py": "Tool",
    "runtime/mcp_schema_validation.py": "Tool", "runtime/mcp_result_media.py": "Tool",
    "runtime/mcp_tool_dispatch.py": "Tool", "runtime/tool_dispatch_ports.py": "Tool", "runtime/native_tool_contract.py": "Tool",
    "runtime/native_tool_dispatch.py": "Tool", "runtime/tool_catalog_search.py": "Tool",
    "runtime/tool_effect_policy.py": "Tool", "runtime/tool_display.py": "Tool", "runtime/tool_projection.py": "Tool", "runtime/workspace_artifacts.py": "Tool",
    "tooling/crew_document_read.py": "Format", "tooling/format_routes.py": "Tool",
    "tooling/text_encoding.py": "Format", "modes/tiga.py": "Tiga", "modes/dyna.py": "Dyna", "modes/gaia.py": "Gaia", "modes/gaia_strategy.py": "Gaia",
}
ROOT_FILES = {
    "Core": "__init__ __main__ agent_projection bootstrap_patch cli config credential_store data_encoding errors i18n paths plugin_archive_names process_isolation process_role protocol resource_contracts sandbox secure_http specialist_contracts state_io web_ui",
    "Provider": "bailian_contract provider_catalog provider_products",
    "Model": "capabilities learned_tiers",
    "Agent Harness": "knowledge_language_guard presentation_language",
    "Decision Engine": "adaptive_routing mode_lifecycle mode_plugin_install mode_registry policy_packs specialist_router",
    "Format": "crew_document_read stream_text",
    "Tool": "code_intelligence native_local_metadata native_specs native_tools process_manager specialized_audio specialized_images specialized_media specialized_media_reference specialized_retrieval specialized_speech specialized_structured specialized_text specialized_transport specialized_video specialized_vision tool_center web_read web_tools",
    "Diagnostics": "host_acp_evidence specialist_tool_evidence",
}
ROOT_OWNERS = {name + ".py": owner for owner, names in ROOT_FILES.items() for name in names.split()}


def owner_of(path: str) -> str | None:
    """Resolve a path relative to src/kiro_byo, without accessing the FS."""
    parts = PurePosixPath(path).parts
    if not parts or ".." in parts or parts[0] == "/":
        return None
    if len(parts) == 1:
        return ROOT_OWNERS.get(parts[0])
    for n in range(len(parts), 0, -1):
        owner = PREFIXES.get("/".join(parts[:n]))
        if owner is not None:
            return owner
    return None
