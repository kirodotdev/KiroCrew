"""How a shared-runtime session answers a tool permission request, and the refusal
reasons its handle kept for the caller to read.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name, so
it reads and writes the provider's own state on the instance, and a patch of the method
on the class or on an instance reaches every caller.

Instance fields read: ``_handle``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.trust_patterns import GrantDeadline


async def approve_tool(
    self: AcpSessionProvider,
    request_id: str | int,
    option_id: str | None = None,
    *,
    always: bool = False,
    deadline: GrantDeadline | None = None,
    withdraw_if: Callable[[], bool] | None = None,
    deny_waivers: frozenset[str] = frozenset(),
) -> bool:
    """Approve a pending tool permission request. Accepts an explicit
    option_id (signature parity with AcpClient.approve_tool); falls back to
    allow_always/allow_once from `always`. A ``deadline`` is passed on to
    the handle, which raises ``GrantEnded`` rather than send once it passes.
    *withdraw_if* and *deny_waivers* are the handle's (see
    AcpSessionHandle.approve_tool)."""
    resolved = option_id or ("allow_always" if always else "allow_once")
    withdrawal: dict[str, Any] = {}
    if withdraw_if is not None:
        withdrawal["withdraw_if"] = withdraw_if
    if deny_waivers:
        withdrawal["deny_waivers"] = deny_waivers
    if deadline is None:
        return await self._guarded(
            self._handle.approve_tool(request_id, option_id=resolved, **withdrawal)
        )
    return await self._guarded(
        self._handle.approve_tool(request_id, option_id=resolved, deadline=deadline, **withdrawal)
    )


def take_batch_refusal(self: AcpSessionProvider, request_id: str | int) -> str | None:
    """The handle's batch-guard refusal reason for *request_id*, taken once."""
    return self._handle.take_batch_refusal(request_id)


def take_floor_refusal(self: AcpSessionProvider, request_id: str | int) -> str | None:
    """The handle's security-floor refusal reason for *request_id*, taken once."""
    return self._handle.take_floor_refusal(request_id)


async def reject_tool(self: AcpSessionProvider, request_id: str | int, reason: str = "") -> None:
    """Reject a pending tool permission request.

    *reason* is what the person typed with the rejection, passed on only when
    given (see ``AcpSessionHandle.reject_tool``).
    """
    if reason:
        await self._guarded(self._handle.reject_tool(request_id, reason=reason))
    else:
        await self._guarded(self._handle.reject_tool(request_id))
