"""The reserved keys a server's declared ``env`` may still carry.

:func:`kiro_crew.env_spec.sanitize_spec_env` drops the ``KIROCREW_`` namespace from a declared
``env``: it carries the caller identity our authorization checks read. The keys here
tell Kiro Crew how to launch the server and name no caller, so no check reads them.
"""

from __future__ import annotations

from kiro_crew.edition_locks import runtime_fabric_on

#: ``KIROCREW_MCP_LAZY`` is read by ``acp.kas_mcp_lazy_launch``.
SPEC_ENV_LAUNCH_HINTS: frozenset[str] = frozenset({"KIROCREW_MCP_LAZY"})


def launch_hint(folded: str) -> bool:
    """*folded* is a launch hint the runtime fabric reads; off, none is (main's drop)."""
    return runtime_fabric_on() and folded in SPEC_ENV_LAUNCH_HINTS
