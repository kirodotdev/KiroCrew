"""The chat's MCP consent hook: the session's consent frames, offered between turns.

A chat installs its hook once (:func:`set_mcp_consent_hook`); the provider keeps it so an
MCP re-injection reload installs it on the runtime again
(``session_provider_mcp_reinject``). While a turn runs, the turn reads its own consent
frames; between turns the runtime offers each one to the hook :func:`install_mcp_consent_hook`
built.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name, so it
reads and writes the provider's own state on the instance, and a patch of the method on the
class or on an instance reaches every caller.

Instance fields read: ``_handle``, ``_runtime``, ``_mcp_consent_hook``. Instance field
written: ``_mcp_consent_hook``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.acp.types import JsonRpcMessage


def set_mcp_consent_hook(self: AcpSessionProvider, hook: Callable[[dict[str, str]], bool]) -> None:
    """See LLMProvider. Kept here, so an MCP re-injection reload installs it again."""
    self._mcp_consent_hook = hook
    self._install_mcp_consent_hook()


def install_mcp_consent_hook(self: AcpSessionProvider) -> None:
    """Offer the current session's consent frames to the chat while no turn reads them.

    A frame a turn would read goes on the queue as before. Any other takes the
    dispatch loop's own checks (``_accept_oauth_request``): one they drop is
    handled and not queued; one they pass goes to the chat's hook.
    """
    consent = self._mcp_consent_hook
    if consent is None:
        return
    hook = consent  # typed non-None for deliver: mypy's late check here drops the narrowing
    handle = self._handle

    def deliver(frame: JsonRpcMessage) -> bool:
        if handle.is_turn_active:
            return False
        accepted = handle._accept_oauth_request(frame)
        if accepted is None:
            return True
        return hook(accepted) is True

    self._runtime.set_mcp_consent_hook(handle.session_id, deliver)
