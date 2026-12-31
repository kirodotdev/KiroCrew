"""Which tools the ``kirocrew-heartbeat`` spec names.

A heartbeat can call a few ``kirocrew-core`` reads; the gateway refuses every other tool of
that server (``tool_policy._is_heartbeat_safe_tool``). KAS defers no tool of an agent that
does not grant ``tool_search``, so a spec that names the whole server puts the definition of
each of its tools into every heartbeat request. The spec names the callable ones instead.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import agent as agent_mod
from kiro_crew.platform import safe_context_call


def heartbeat_pins() -> frozenset[str]:
    """The edition's ``SlackEnterpriseGate.heartbeat_safe_tools()``, its ``@server/tool`` shapes.

    Fail-closed like every context read: a ``PlatformCompositionError`` re-raises, any
    other lookup failure (an older companion without the method) degrades to no pin.
    """
    empty: frozenset[str] = frozenset()
    pins: frozenset[str] = safe_context_call(
        lambda: frozenset(agent_mod.current_context().slack_gate.heartbeat_safe_tools()),
        fallback=empty,
        log_message="heartbeat_safe_tools lookup failed; mirroring core only",
    )
    return frozenset(p for p in pins if isinstance(p, str) and p.startswith("@") and "/" in p)


def heartbeat_tool_refs(servers: dict[str, Any]) -> list[str]:
    """The ``tools`` list of a heartbeat spec that mounts *servers*.

    ``kirocrew-core`` is named tool by tool: the reads the gateway approves, the edition's
    pins on that server, and each literal ``autoApprove`` name its entry carries, because
    such a call runs without asking the gateway. A server only an edition mounts is named
    whole: its entry keeps the edition's own filters.
    """
    # Loaded here, not with ``kiro_crew.agent``: every MCP helper imports that module.
    from kiro_crew.heartbeat_core_reads import HEARTBEAT_CORE_SERVER, HEARTBEAT_SAFE_CORE_MCP_TOOLS
    from kiro_crew.platform.auto_approve_literals import literal_auto_approve_refs

    core = f"@{HEARTBEAT_CORE_SERVER}"
    refs: list[str] = []
    for name, entry in servers.items():
        if name != HEARTBEAT_CORE_SERVER:
            refs.append(f"@{name}")
            continue
        callable_refs = {f"{core}/{tool}" for tool in HEARTBEAT_SAFE_CORE_MCP_TOOLS}
        callable_refs.update(pin for pin in heartbeat_pins() if pin.startswith(f"{core}/"))
        callable_refs.update(literal_auto_approve_refs({name: entry}))
        refs.extend(sorted(callable_refs))
    return refs
