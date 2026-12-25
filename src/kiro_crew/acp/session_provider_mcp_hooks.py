"""The provider's MCP sign-in and elicitation hooks, and the readiness of the MCP servers
its session declares. Its consent hook is ``session_provider_mcp_consent``.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name,
so it reads and writes the provider's own state on the instance, and a patch of the
method on the class or on an instance reaches every caller. It logs under
``kiro_crew.acp.session_provider``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.acp import kas_mcp_apps
from kiro_crew.acp.mcp_session_report import McpSessionReport


async def answer_elicitation(
    self,
    request_id: str | int,
    action: str,
    content: dict[str, Any] | None = None,
    *,
    person: bool = True,
) -> bool:
    """Answer a pending MCP elicitation (see AcpSessionHandle.answer_elicitation)."""
    return await self._guarded(
        self._handle.answer_elicitation(request_id, action, content, person=person)
    )


def set_mcp_sign_in_ended_hook(self, hook: Callable[[str], None]) -> None:
    """See LLMProvider. Installed on the runtime for this provider's current session."""
    self._runtime.set_mcp_sign_in_ended_hook(self._handle.session_id, hook)


def mcp_sign_in_ended(self, server_name: str) -> bool:
    """See LLMProvider. The runtime holds a sign-in's slot until its attempt ends.

    ``reattempts_mcp_servers`` is the live-host test ``begin_mcp_sign_in`` makes:
    elsewhere Crew starts no sign-in, and a link is the engine's own.
    """
    return self._runtime.reattempts_mcp_servers and not self._runtime.mcp_sign_in_holds(
        self._handle.session_id, server_name
    )


def starts_mcp_sign_in_when_named(self) -> bool:
    """See LLMProvider. The same live-host test ``begin_mcp_sign_in`` makes."""
    return self._runtime.reattempts_mcp_servers is True


def kas_mcp_app_channel(self) -> Any:
    """See LLMProvider. ``kas_mcp_apps.AppChannel`` for this session, or None."""
    return kas_mcp_apps.app_channel(self._runtime, self._handle.session_id)


def pop_pending_oauth_requests(self) -> list[dict[str, str]]:
    """Drain OAuth requests captured while the shared session initialized."""
    return self._handle.pop_pending_oauth_requests()


def mcp_session_report(self) -> McpSessionReport:
    """This session's MCP registration report."""
    return self._handle.mcp_session_report()


async def wait_for_declared_mcp(
    self, timeout: float, skip: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Hold the first prompt until the spec's servers report (see the handle)."""
    return await self._handle.wait_for_declared_mcp(timeout, skip)
