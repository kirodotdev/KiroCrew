"""What one goose session on a shared process keeps, with the runtime fabric on.

Fabric-only: ``GooseHarness.prepare_session`` imports it inside its switch branch.

A shared session's permission request is read with the server names its own request
placed (``session_handle_permissions._claude_mcp_identity_servers``), through the two
readers the per-chat client has. Main's goose marker has neither, so its first tool
call that asks fails the turn. This one answers both from :attr:`placed`.
"""

from __future__ import annotations

from kiro_crew.acp.harness.goose import _GooseSession


class FabricGooseSession(_GooseSession):
    """Main's marker with the server-name readers a permission request asks."""

    __slots__ = ("_session_key",)

    def __init__(self, session_key: str) -> None:
        super().__init__()
        self._session_key = session_key

    def _placed_mcp_server_names(self) -> tuple[str, ...]:
        """The servers this session's last request placed, as ``AcpClient`` names them."""
        return tuple(sorted(self.placed or ()))

    def _harness_mcp_server_names(self) -> tuple[str, ...]:
        """Every server goose may state a tool of: the placed ones, as on its own process."""
        return self._placed_mcp_server_names()
