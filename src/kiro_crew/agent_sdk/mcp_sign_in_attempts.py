"""A session's MCP sign-in attempts, for code outside the ACP layer.

The agent-SDK boundary in front of ``acp.mcp_sign_in_attempts``: the chat's
Authorize cards (``dashboard.mcp_sign_in_cards``) read the attempts of a session's
MCP report through this module.
"""

from __future__ import annotations

from kiro_crew.acp.mcp_sign_in_attempts import SignInAttempts

__all__ = ["SignInAttempts"]
