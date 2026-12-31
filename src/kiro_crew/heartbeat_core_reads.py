"""The ``kirocrew-core`` reads a heartbeat may call.

One list, two readers: the gateway's heartbeat allowlist, which approves the call
(``slack/gateway_runtime/tool_policy.py``), and the heartbeat's agent spec, which names
the tools its model sees (``agent_materialization/heartbeat_tools.py``). It imports
nothing, so writing the spec does not load the gateway.
"""

from __future__ import annotations

#: The one server the heartbeat spec always mounts.
HEARTBEAT_CORE_SERVER = "kirocrew-core"

#: Kiro Crew core reads (no side effects) served by :data:`HEARTBEAT_CORE_SERVER`.
#: Matched ONLY as the qualified ``@kirocrew-core/<name>`` identity, never bare: any
#: MCP server, an edition's included, could expose a tool with one of these names,
#: and a same-named tool on any other server is denied.
HEARTBEAT_SAFE_CORE_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "learn_list",
        "spawn_list",
        "spawn_status",
        "artifact_list",
        "artifact_get",
        "artifact_versions",
        "local_knowledge_search",
    }
)
