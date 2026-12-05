"""The KAS session facts an ``AcpSessionProvider`` reads off its session handle.

KAS reports these per session and the handle records them: the capabilities it
auto-approves, the agent its registered batch was built for, the agents in that batch,
the ids a ``set_model("auto")`` is judged by, the last mode id it reported, the session
recap it replayed during ``session/load``, and the notices and engine versions it left
as str fields. Each reader answers an empty value of its type when the handle holds
none, which is every other backend's answer. A KAS handle with no select of its own
takes its judged ids from the catalog recorded for its vault identity.

Each function here backs an ``AcpSessionProvider`` member: the class binds
``take_session_recap`` by name, wraps the two properties ``LLMProvider`` declares in
typed properties and binds the others with ``property()``, so each reads the provider's
own state on the instance. :func:`handle_str` builds the read-only property the class
binds for each of the handle's str fields.

Instance fields read: ``_handle``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.acp import session_handle_model_selection

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider


def handle_str(name: str) -> property:
    """A read-only property forwarding the handle's str field *name*, see ``AcpSessionHandle``."""

    def read(self: AcpSessionProvider) -> str:
        value = getattr(self._handle, name, "")
        return value if isinstance(value, str) else ""

    return property(read, doc=f"See ``AcpSessionHandle.{name}``.")


def kas_auto_approved_capabilities(self: AcpSessionProvider) -> frozenset[str] | None:
    """See ``AcpSessionHandle.kas_auto_approved``."""
    return getattr(self._handle, "kas_auto_approved", None)


def kas_projected_agent(self: AcpSessionProvider) -> str:
    """See ``AcpSessionHandle.kas_projected_agent``."""
    value = getattr(self._handle, "kas_projected_agent", "")
    return value if isinstance(value, str) else ""


def kas_registered_agents(self: AcpSessionProvider) -> list[dict[str, Any]]:
    """A copy of ``AcpSessionHandle.kas_registered_agents``: the batch KAS holds."""
    value = getattr(self._handle, "kas_registered_agents", None)
    return [dict(a) for a in value if isinstance(a, dict)] if isinstance(value, list) else []


def kas_auto_judged_ids(self: AcpSessionProvider) -> list[str]:
    """A copy of the ids a KAS ``set_model("auto")`` on this session is judged by.

    ``session_handle_model_selection.kas_auto_judged_ids`` over the handle, for
    the turn's settle step, which holds this provider rather than the handle.
    """
    return list(session_handle_model_selection.kas_auto_judged_ids(self._handle))


def kas_active_mode_id(self: AcpSessionProvider) -> str:
    """The last mode id KAS reported for this session, or ``""`` before any switch."""
    value = getattr(self._handle, "_last_kas_mode_id", "")
    return value if isinstance(value, str) else ""


def take_session_recap(self: AcpSessionProvider) -> str | None:
    """See ``AcpSessionHandle.take_session_recap``."""
    recap = self._handle.take_session_recap()
    return recap if isinstance(recap, str) and recap else None
