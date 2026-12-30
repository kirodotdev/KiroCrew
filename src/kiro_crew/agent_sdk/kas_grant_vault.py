"""The KAS MCP sign-in vault an organization sign-out writes to.

The agent-SDK boundary in front of ``acp.kas_secret_storage``'s store: one vault
write that sets the signed-out marker and deletes the sign-in together. Only
``connections.mint_kas_idp`` imports it.
"""

from __future__ import annotations

from kiro_crew.acp.kas_secret_storage import McpGrantStore, SecretStorageRefused

__all__ = ["McpGrantStore", "SecretStorageRefused"]
