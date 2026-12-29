"""Bring a granted MCP server to a running KAS worker without ending its background command.

Fabric-only. Main's re-injection closes the session and loads the same id with the new
set (``session_provider_mcp_reinject``), and that close ends every command the session
runs in the background. A person who changes the settings asked for it. A conductor that
grants a server did not: the worker it helps may be in the middle of a build, and a long
command moves to the background by itself.

So a grant, or its withdrawal, is OWED (:func:`owe`) and becomes main's mark at the first
turn that finds nothing to lose (:func:`settle`). :func:`held` is that question, asked
again at each turn, since a command can start after the grant. A settings change that
comes first is applied as main does it, and pays what is owed with the same load.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import background_tasks

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider

logger = logging.getLogger("kiro_crew.acp.session_provider")

#: The session provider's attribute: its session is behind its record's grants.
_OWED = "_mcp_grant_owed"


def owe(provider: Any) -> None:
    """Note that *provider*'s session is behind the grants on its record.

    On the inner session provider, where main keeps its own mark, and only on a host that
    re-injects, as main's mark.
    """
    inner = getattr(provider, "_client", None) or provider
    if getattr(inner, "mcp_config_wire_reinject", False) is True:
        setattr(inner, _OWED, True)


def behind(provider: Any) -> bool:
    """Whether *provider*'s session still runs without a change made for it."""
    inner = getattr(provider, "_client", None) or provider
    return (
        getattr(inner, _OWED, False) is True
        or getattr(inner, "_mcp_reinject_pending", False) is True
    )


def loading(provider: Any) -> bool:
    """Whether a turn of *provider* is applying a change now, before its prompt.

    The mark is consumed when that begins and set again when a background command keeps
    the change waiting, so :func:`behind` answers for the session only after it.
    """
    inner = getattr(provider, "_client", None) or provider
    return getattr(inner, "_mcp_reinject_applying", False) is True


def runs_command(provider: Any) -> bool:
    """Whether *provider*'s session runs a command in the background now."""
    return background_tasks.provider_running_jobs(provider) > 0


def held(provider: Any) -> bool:
    """Whether closing *provider*'s session now would lose a background command's work.

    Main's rule for a change that only adds servers (``provider_jobs_held``), and one case
    more: the turn that reports an ended command failed, and the prompt that goes on from
    it is under way.
    """
    if background_tasks.provider_jobs_held(provider):
        return True
    session_id, _backend = background_tasks.provider_session(provider)
    record = background_tasks.STORE._records.get(session_id) if session_id else None
    return record is not None and record.unattended()


def settle(self: AcpSessionProvider) -> None:
    """Turn what is owed into main's mark, unless this turn would cost a background command."""
    if getattr(self, _OWED, False) is not True:
        return
    if not self._mcp_reinject_pending and held(self):
        logger.info(
            "session %s: a background command runs; its granted MCP servers wait for it",
            self.session_id,
        )
        return
    setattr(self, _OWED, False)
    self._mcp_reinject_pending = True


__all__ = ["behind", "held", "loading", "owe", "runs_command", "settle"]
