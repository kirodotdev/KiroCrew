"""Who opened a dashboard chat, read from its tab (switch on only).

The lease table places people's chats and background work on engines of their own class
(``runtime_ownership_leases_fabric._person_start``). Which class a chat is in is a fact
of the chat, not of the turn that starts it: a cron notification that wakes a person's
hibernated chat starts it for a turn no person sent, and placed by that turn it stayed
on a background engine for as long as its person kept using it.

A conductor's chat that another session opened works on an item of that session's board,
so its engine describes the tool that reports on one up front
(``acp.kas_deferral_share_fabric``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.session_control_parts.caller_access import UNVERIFIED_CREATOR
from kiro_crew.dashboard.slot_ownership import CRON_CREATOR_PREFIX
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.runtime_ownership import table
from kiro_crew.session_hibernate import holds_live_work

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.dashboard.server import DashboardState
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

_SESSION_PREFIX = "dashboard:"


def is_person_chat(slot: Any) -> bool:
    """A chat a person opened in the dashboard, as ``chat_slack.auto_link_eligible`` reads
    it: USER origin and no creator. A cron's or an app's tab has another origin; a chat an
    agent opened (a dispatched worker) has USER and names who opened it."""
    return (
        getattr(slot, "_origin", "") == SlotOrigin.USER
        and not getattr(slot, "_created_by", "")
        # One reopened from history: its creator is kept there and not put back.
        and not getattr(slot, "_saved_created_by", "")
        and not getattr(slot, "_app", "")
    )


def is_dispatched_chat(slot: Any) -> bool:
    """A chat another session opened: one answer for its whole life, since the service
    refuses a conversation whose requests open with other tools than it began with. So the
    saved claim comes first, which a reopen and a restart that cannot confirm it keep. A
    script cron's stamp names no session, nor does the fence on a handed-over chat."""
    creator = slot._saved_created_by or slot._created_by
    return creator not in ("", UNVERIFIED_CREATOR) and not creator.startswith(CRON_CREATOR_PREFIX)


def bind(state: DashboardState) -> None:
    """Let the lease table ask *state*'s tabs whose chat a session key is, and its session
    manager what work a session holds. All live as long as the gateway, so the table
    holds *state* itself."""

    def asked(question: Callable[[Any], bool]) -> Callable[[str], bool]:
        def of(session_key: str) -> bool:
            if not session_key.startswith(_SESSION_PREFIX):
                return False
            slot = state._slots.get(session_key.removeprefix(_SESSION_PREFIX))
            # A tab re-linked to a cron's or a channel's session runs its turns there.
            return (
                slot is not None and effective_session_key(slot) == session_key and question(slot)
            )

        return of

    leases = cast("FabricRuntimeOwnership", table())
    leases.person_chats = asked(is_person_chat)
    leases.dispatched_chats = asked(is_dispatched_chat)
    leases.live_work = lambda session_key: holds_live_work(state.sessions, session_key)
