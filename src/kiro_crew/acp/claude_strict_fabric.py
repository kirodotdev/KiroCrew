"""The Runtime Fabric's one addition to Claude's session envelope.

A worker whose execution record carries an MCP selection (``_mcp_ref_scope``: a
selection, not bare) runs only the servers its wire array carries, not Claude
Code's own user or project ones, so its envelope carries ``strictMcpConfig``.
``client_claude_session._claude_session_meta`` calls the callable stored at
:data:`STRICT_ATTR` and can only ADD ``strictMcpConfig: True`` from it; a holder
without one (every holder with the fabric off) gets main's envelope.

The two writers of the scope store the callable: ``mcp_array_fabric.compose_scope``
on a per-chat client and ``fabric_runtime_session_setup.note_ref_scope`` on a
``ClaudeSharedSession``. Both run only with the fabric on. The callable reads the
switch and the scope when the envelope is built, not when it is stored, so a client
armed with the switch on is not strict once the switch is off.
"""

from __future__ import annotations

from typing import Any, Callable

#: The holder attribute ``_claude_session_meta`` reads.
STRICT_ATTR = "_mcp_strict"


def strict_flag(holder: Any) -> Callable[[], bool]:
    """Whether *holder*'s envelope must carry ``strictMcpConfig``, read at call time."""

    def strict() -> bool:
        from kiro_crew.edition_locks import runtime_fabric_on

        if not runtime_fabric_on():
            return False
        selection, bare = getattr(holder, "_mcp_ref_scope", (None, False))
        return selection is not None and not bare

    return strict


def arm(holder: Any) -> None:
    """Store :func:`strict_flag` for *holder* at :data:`STRICT_ATTR`."""
    setattr(holder, STRICT_ATTR, strict_flag(holder))
