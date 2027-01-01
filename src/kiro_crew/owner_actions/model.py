"""Who asked for an owner action and how it reached core: the ``Actor`` every audit row names.

An owner action is something only the machine's owner may do (attach a machine, forget a
host record, lend this computer's sign-in to pods). It reaches core one of several ways:
the owner's own click on a page (``via=page``), the owner's press on a card in the chat
that asked (``via=card``), the owner's answer on a messaging channel (``via=channel:<ns>``),
a standing grant the owner made (``via=grant:<id>``), the chat's approval mode
(``via=mode:<mode>``), or no question at all for a read the calling app may make on its own
hosts (``via=tool``). The action itself is the same function whichever way it came
(:mod:`kiro_crew.owner_actions.executor`); the actor only says, on the audit row, how the
owner's yes was given, by whom and for whom.

Who gave it is an :class:`Answerer`: the person who pressed the card or clicked the page
(the dashboard user the Security Event Log names for a card answer), the machine owner on
a channel, or for a grant, a mode or a question-free read the person who sent the asking
turn (``system`` for a turn no person sent). Each says whether that person is the machine
owner, which a Shared Crew teammate is not.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

VIA_PAGE = "page"
VIA_CARD = "card"
VIA_TOOL = "tool"
VIA_CHANNEL_PREFIX = "channel:"
VIA_GRANT_PREFIX = "grant:"
VIA_MODE_PREFIX = "mode:"

#: The caller of a turn no person sent (a background turn, a scheduled run).
SYSTEM_CALLER = "system"
#: The caller of a person the gateway cannot name.
UNKNOWN_CALLER = "unknown"


def session_digest(session_key: str) -> str:
    """The first 12 hex digits of the SHA-256 of *session_key*, ``""`` for none.

    An audit row names the asking chat by this digest, never by its key: a key read
    off an audit row must not let a reader name that chat to a gateway route.
    """
    if not session_key:
        return ""
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Answerer:
    """Who gave an owner action's yes: their Security Event Log caller, and whether they are
    the machine owner (a Shared Crew teammate is not)."""

    caller: str = SYSTEM_CALLER
    host_owner: bool = False

    @classmethod
    def of_request(cls, request: Any) -> "Answerer":
        """The person behind a dashboard *request*: its user, and whether that is the
        machine owner (``is_host_owner_dashboard_request``; never an internal call)."""
        from kiro_crew.dashboard.handlers.source_providers import (
            is_host_owner_dashboard_request,
        )

        try:
            user = str(request.get("user") or "")
            owner = request.get("internal_auth") is not True and bool(
                is_host_owner_dashboard_request(request)
            )
        except Exception:  # noqa: BLE001 - a request that cannot be read is nobody's
            user, owner = "", False
        return cls(caller=user or UNKNOWN_CALLER, host_owner=owner)

    @classmethod
    def machine_owner(cls) -> "Answerer":
        """The machine owner by the subject of their own token: a channel's owner prompt."""
        from kiro_crew.shared_crew.owner import owner_subject

        return cls(caller=owner_subject() or UNKNOWN_CALLER, host_owner=True)

    def said_yes(self) -> str:
        """``The owner (<caller>)``, ``Teammate <caller>``, or ``No person (<caller>)``."""
        if self.host_owner:
            return f"The owner ({self.caller})"
        if self.caller in (SYSTEM_CALLER, UNKNOWN_CALLER):
            return f"No person ({self.caller})"
        return f"Teammate {self.caller}"


SYSTEM = Answerer()


@dataclass(frozen=True)
class Actor:
    """How one owner action reached core, for its audit row.

    ``caller`` is the Security Event Log caller of who gave the yes (:class:`Answerer`) and
    ``host_owner`` whether that is the machine owner; ``app`` and ``tool`` name the app tool
    that asked, ``session`` the asking chat's digest (:func:`session_digest`), ``page_app``
    what a page claimed it was.
    """

    via: str
    caller: str = UNKNOWN_CALLER
    host_owner: bool = False
    app: str = ""
    tool: str = ""
    session: str = ""
    page_app: str = ""

    @classmethod
    def on_page(cls, request: Any, page_app: str = "") -> "Actor":
        """A click on a page: *request* is the dashboard request that made it."""
        by = Answerer.of_request(request)
        return cls(via=VIA_PAGE, caller=by.caller, host_owner=by.host_owner, page_app=page_app)

    @property
    def from_page(self) -> bool:
        return self.via == VIA_PAGE

    @property
    def answered_here(self) -> bool:
        """Whether this action's own question was answered here and now, by anyone.

        A person's answer (a page, a card, a channel), or an approval mode that answered it
        (``mode:trust``, ``mode:yolo``; which turns they answer is
        ``grant_answers.owner_action_answered_by``'s to decide, not this). Not a standing
        grant, which was given before this action's sentence existed, and not a
        question-free read (``via=tool``).
        """
        return (
            self.via in (VIA_PAGE, VIA_CARD)
            or self.via.startswith(VIA_CHANNEL_PREFIX)
            or self.via.startswith(VIA_MODE_PREFIX)
        )

    @property
    def answered_for_this(self) -> bool:
        """Whether this action's own question was answered by the machine owner, here and now.

        :attr:`answered_here`, given by the machine owner (``host_owner``): their own page
        click, card press or channel answer, or a mode's answer on their own turn. A Shared
        Crew teammate's press, and a mode's answer on a teammate's turn, are answers but
        not the owner's. An effect that rests on the owner having read its sentence (the
        pods' key on an attached host, ``owner_actions.kinds_hosts``) counts only these, and
        reads it here alone.
        """
        return self.host_owner and self.answered_here

    def audit(self) -> str:
        """The ``via= session= app= tool=`` words every action row ends with."""
        return (
            f"via={self.via} session={self.session or '-'} app={self.app or '-'} "
            f"tool={self.tool or '-'}"
        )


__all__ = [
    "Actor",
    "Answerer",
    "SYSTEM",
    "SYSTEM_CALLER",
    "UNKNOWN_CALLER",
    "VIA_CARD",
    "VIA_CHANNEL_PREFIX",
    "VIA_GRANT_PREFIX",
    "VIA_MODE_PREFIX",
    "VIA_PAGE",
    "VIA_TOOL",
    "session_digest",
]
