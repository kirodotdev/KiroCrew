"""The runtime fabric's stub base, help sentences and stub-set re-resolution for the
``mcp_gateway`` section. Imported only with the fabric on."""

from __future__ import annotations

from typing import Any

#: Settings key -> its help with the runtime fabric on; off each key shows main's help.
HELP: dict[str, str] = {
    "mcp_gateway.host_budget_max_procs": (
        "Ceiling on MCP backend processes the broker is answerable for on this host -- "
        "pooled, private and the per-session exec a stub runs when the broker cannot "
        "serve it, charged identically. 0 (default) derives it from this machine's "
        "memory (total RAM, or a container's memory limit when lower) at about 150 MB "
        "per backend, never below max_backends; with the runtime_fabric feature preview "
        "on where this gateway's chats share engines, 0 sets no ceiling."
    ),
    "mcp_gateway.stub_servers": (
        "MCP server names given a stub. The stub interposes a "
        "stub, which is what makes server-authored UI (MCP Apps) and backend "
        "sharing possible for that server — so it is the one per-server "
        "decision. The roster an operator writes is empty by default; with "
        "the Runtime Fabric preview and mcp_gateway.enabled on, Kiro Crew's own managed "
        "servers are stubbed on top of it, "
        "so the effective set starts as kirocrew-core and the servers that "
        "follow it. An unstubbed server is launched by the session itself, and "
        "an empty set means no broker runs at all. Whether "
        "stubbed servers SHARE one backend is the separate global switch "
        "(mcp_gateway.enabled). Managed from MCP Management."
    ),
}


def stub_base_on(
    mcp_gateway_data: dict, crew_by_sharing: object = True, document: object = None
) -> list[str]:
    """``integration_sections._resolve_stub_base`` with the fabric on.

    With sharing on, the control plane is stubbed unless the operator said no: it
    needs no launch approval and is built to serve every session from one backend,
    so an install that shares has nothing left to decide about it. *crew_by_sharing*
    False drops that default: main's answer, which a confined session keeps
    (``mcp_gateway.crew_placement``). *document*, the raw config, is the caller's: it
    decides the switch in a process nothing froze or told (``runtime_fabric_on``).
    """
    from kiro_crew.config import integration_sections as _s

    roster = _s._resolve_stub_roster(mcp_gateway_data)
    overrides = _s._resolve_stub_overrides(mcp_gateway_data)
    sharing = crew_by_sharing and _s._safe_bool(
        mcp_gateway_data.get("enabled", _s.field_default(_s.McpGatewayConfig, "enabled")), True
    )
    if not overrides.get(_s.MANAGED_STUB_LEADER, _s.MANAGED_STUB_LEADER in roster or sharing):
        return roster
    present = set(roster)
    leader = [_s.MANAGED_STUB_LEADER] if _s.MANAGED_STUB_LEADER not in present else []
    return roster + leader + [n for n in _s.MANAGED_STUB_FOLLOWERS if n not in present]


def reresolve_stub_servers(cfg: Any, enabled: object) -> None:
    """After ``mcp_gateway.enabled`` is adopted in memory, resolve the stub set again:
    sharing decides whether the control plane is in it."""
    from kiro_crew.config.integration_sections import _resolve_stub_servers

    gateway = cfg.mcp_gateway
    # The previews this load read stand in for its raw document (before the freeze).
    previews = getattr(cfg.dashboard, "feature_previews", None)
    gateway.stub_servers = _resolve_stub_servers(
        {
            "enabled": enabled,
            "stub_servers": list(gateway.stub_roster),
            "stub_overrides": dict(gateway.stub_overrides),
            "cwd_use": dict(gateway.cwd_use),
        },
        document={"dashboard": {"feature_previews": previews}},
    )
