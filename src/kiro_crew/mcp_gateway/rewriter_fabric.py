"""The runtime fabric's half of the overlay rewriter (``mcp_gateway/rewriter.py``).

A server that asked for its client's roots is kept per chat from the next rewrite on
(``folder_use.roots_keeps_per_chat``): no overlay names its stub any more, and on main
the daemon started after that rewrite holds no target for it. An engine session opened
before the rewrite still runs that stub. It re-attaches to the new daemon, is told
there is no target, and its call fails with "stopped being shared". With the fabric on
one engine carries many chats and outlives the restart, so the daemon keeps the target
(:class:`AttachedTargets`) and serves the stub its own backend there
(``hazards.retreat_codes``). A new session reads the overlay and is not affected.
Loaded only with the switch on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Collection

from kiro_crew.mcp_gateway import rewriter_spec
from kiro_crew.mcp_gateway.rewriter_launch import _WRAPPER_MARKER
from kiro_crew.mcp_utils import mcp_server_alias


class AttachedTargets:
    """The servers a roots request withdrew in this pass, and the targets they keep."""

    def __init__(self, names: Collection[str]) -> None:
        self.names = frozenset(names)
        self._settings: dict[str, Any] = {}

    def leave_out(self, names: Collection[str]) -> None:
        """Drop *names*, which another rule keeps per chat: no session has their stub."""
        self.names -= frozenset(names)

    def note_settings(
        self, settings: dict[str, Any], stub_servers: frozenset[str], **options: Any
    ) -> None:
        """Remember the withdrawn servers the global ``mcp.json`` declares.

        *options* are the pass's own, as for ``rewriter_spec._injectable_settings_servers``.
        """
        if not self.names:
            return
        found = rewriter_spec._injectable_settings_servers(settings, stub_servers, **options)
        self._settings = {n: e for n, e in found.items() if self._withdrawn(n)}

    def stubs(
        self,
        spec: dict[str, Any],
        wrap_kwargs: dict[str, Any],
        *,
        spec_path: Path,
        settings: bool = True,
    ) -> dict[str, Any]:
        """The stub entries of agent *spec*'s withdrawn servers, for their targets only.

        Wrapped as the pass wraps every other server, so a launch needs the same
        approval and its env sidecar is staged with the agent's others. The caller
        reads the targets and leaves the entries out of the overlay. *settings* adds
        the global file's servers, as the pass does for an agent.
        """
        if not self.names:
            return {}
        servers = spec.get("mcpServers")
        declared = servers if isinstance(servers, dict) else {}
        withdrawn = {n: e for n, e in declared.items() if self._withdrawn(n)}
        # A name the agent declares itself is not taken from the global file.
        injected = {n: e for n, e in self._settings.items() if settings and n not in declared}
        if not withdrawn and not injected:
            return {}
        kwargs = {**wrap_kwargs, "roots_excluded": wrap_kwargs["roots_excluded"] - self.names}
        wrapped, _count = rewriter_spec._rewrite_single_spec(
            {**spec, "mcpServers": withdrawn},
            **kwargs,
            inject_servers=injected,
            spec_path=spec_path,
        )
        return {
            name: entry
            for name, entry in (wrapped.get("mcpServers") or {}).items()
            if isinstance(entry, dict) and entry.get(_WRAPPER_MARKER) is True
        }

    def _withdrawn(self, name: str) -> bool:
        return name in self.names or mcp_server_alias(name) in self.names
