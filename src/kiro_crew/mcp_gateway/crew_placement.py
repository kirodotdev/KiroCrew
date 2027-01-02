"""Whether a session takes Kiro Crew's own servers as stubs or from its own spec.

A confined session keeps its servers per chat (the MCP server sharing decision in
docs/decisions): each is a stub exactly when main would stub it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.config.integration_sections import (
    MANAGED_STUB_FOLLOWERS,
    MANAGED_STUB_LEADER,
    _resolve_stub_servers,
)
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_gateway.runtime_confinement import confinement_mode, runtime_confined
from kiro_crew.mcp_gateway.session_confinement import is_per_chat_env


def crew_spec_side(gateway: Any, confined: bool) -> frozenset[str]:
    """Crew's own servers a session starts from its spec: unless *confined*, none; else
    those main's rule (``_resolve_stub_servers`` without the sharing default) leaves out.
    None with the Runtime Fabric off: the stub set is then main's rule itself."""
    if not confined or not runtime_fabric_on():
        return frozenset()
    data = {
        "enabled": gateway.enabled,
        "stub_servers": list(gateway.stub_roster),
        "stub_overrides": dict(gateway.stub_overrides),
        "cwd_use": dict(gateway.cwd_use),
    }
    main = set(_resolve_stub_servers(data, crew_by_sharing=False))
    return frozenset({MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS} - main)


def crew_spec_side_of(holder: Any) -> frozenset[str]:
    """:func:`crew_spec_side` for *holder* (a runtime or client), confined as main marks it.

    The per-chat mark or its own tier (``runtime_confined``). Blocking: may load config.
    """
    if not runtime_fabric_on() or not session_confined(holder):
        return frozenset()
    from kiro_crew.config import live

    cfg = live.snapshot()
    if cfg is None:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
    return crew_spec_side(cfg.mcp_gateway, True)


def session_confined(holder: Any) -> bool:
    """Whether *holder*'s session is confined: the per-chat mark, or its own tier."""
    backend = getattr(holder, "_acp_backend", "") or getattr(holder, "backend", "")
    return is_per_chat_env(getattr(holder, "_extra_env", None)) or runtime_confined(
        str(backend or ""), confinement_mode(holder)
    )


def drop_crew_spec_side(items: Any, spec_side: frozenset[str]) -> Any:
    """*items* without *spec_side*: stub elements (a list) or the names withheld (a set)."""
    if not spec_side:
        return items
    if isinstance(items, list):
        return [e for e in items if not (isinstance(e, dict) and e.get("name") in spec_side)]
    return frozenset(items) - spec_side
