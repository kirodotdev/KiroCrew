"""A browser step that waits for a person's yes, shown on the browser's own live view.

``js``, ``cdp``, ``http_get`` and ``upload`` ask before they run unless the chat's
trust or a site grant covers them (``dashboard/handlers/browser_card_ask.py``). The
ask is one of these records, held on the chat's live session
(``LiveSession.approvals``) and drawn on the live browser card with three buttons:
Allow once, Trust the site, Deny. There is no answer box: a person answers only
by pressing one of them, through the owner-only answer route
(``dashboard/handlers/browser_step_ask.py``), and the agent cannot answer it.

Stdlib only.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: The person's three choices, as the answer route names them.
ACTION_ALLOW = "allow"
ACTION_TRUST = "trust"
ACTION_DENY = "deny"
ACTIONS = frozenset({ACTION_ALLOW, ACTION_TRUST, ACTION_DENY})

#: Outcomes. Only :data:`ALLOWED` and :data:`TRUSTED` run the step.
ALLOWED = "allowed"
TRUSTED = "trusted"
DENIED = "denied"
#: The window ran out with no answer.
TIMED_OUT = "timed_out"
#: The tool stopped waiting, or the chat's browsing turn ended.
CANCELLED = "cancelled"
#: The person sent a chat message while the step waited: it ends unrun, and the
#: message comes next (``composer``) or once the turn ends (``queued``).
COMPOSER = "composer"
QUEUED = "queued"
CHAT_REPLY_OUTCOMES = frozenset({COMPOSER, QUEUED})

#: Why a step offers no Trust, for the view's one line: a ``cdp`` method that can
#: reach other sites, a file the sandbox hides, an operator rule, a Dashboard
#: card's turn.
NO_TRUST_CDP = "cdp"
NO_TRUST_HIDDEN = "hidden"
NO_TRUST_OPERATOR = "operator"
NO_TRUST_CARD_TURN = "card_turn"
NO_TRUST_REASONS = frozenset({NO_TRUST_CDP, NO_TRUST_HIDDEN, NO_TRUST_OPERATOR, NO_TRUST_CARD_TURN})

#: Each step's place in the order steps open, gateway-wide (see ``StepApproval.seq``).
_SEQ = itertools.count(1)


@dataclass(eq=False)
class StepApproval:
    """One step waiting on the live view. Built from the call and the browser, never page text."""

    #: The caller's runtime session key: only that session's re-post may spend it.
    caller: str
    #: The dashboard slot whose chat shows the view (sidebar row, bell link).
    slot: str
    op: str
    #: The call's digest (``browser_host_trust._call_digest``): one answer runs this call only.
    digest: bytes
    #: The whole call as the person reads it: everything an Allow runs.
    shown: str
    #: The site the Trust button names, or ``""`` when Trust is not offered.
    trust_host: str = ""
    #: When Trust is not offered, why, as one of :data:`NO_TRUST_REASONS` (the view
    #: words it), or ``""`` when the view needs no line.
    no_trust: str = ""
    #: An upload's files as the card listed them; an Allow sends exactly these.
    groups: Any = None
    #: Whether the step is an upload of a file the sandbox hides (for the notice).
    hidden: bool = False
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    #: Rises with every step opened. The view carries the newest waiting one's
    #: (``upto``), so a chat send ends only the steps that waited when it was
    #: pressed, never one its own turn opened before the send's receipt came back.
    seq: int = field(default_factory=lambda: next(_SEQ))
    #: Epoch ms the step was opened at, for ordering on the view.
    opened_ms: int = 0
    outcome: str = ""
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    #: The window's timer, cancelled once settled.
    timer: Any = None
    #: Called once with this record when it settles, however it settles (the
    #: gateway clears the chat's waiting marks there). Never raises out of settle.
    on_settle: Callable[["StepApproval"], None] | None = None

    def settle(self, outcome: str) -> bool:
        """Set the outcome once; ``False`` if it already had one."""
        if self.outcome:
            return False
        self.outcome = outcome
        self.settled.set()
        timer, self.timer = self.timer, None
        if timer is not None:
            timer.cancel()
        callback, self.on_settle = self.on_settle, None
        if callback is not None:
            try:
                callback(self)
            except Exception:  # noqa: BLE001 - a listener never undoes the outcome
                logger.debug("browser step: settle listener failed", exc_info=True)
        return True

    @property
    def runs(self) -> bool:
        """Whether the outcome runs the step."""
        return self.outcome in (ALLOWED, TRUSTED)

    def wire(self, position: int, count: int, upto: int) -> dict[str, Any]:
        """The live card's ``approval`` field: this step, its place, how many wait,
        and *upto*, the newest waiting step's :attr:`seq`."""
        out: dict[str, Any] = {
            "id": self.id,
            "op": self.op,
            "shown": self.shown,
            "hidden": self.hidden,
            "position": position,
            "count": count,
            "upto": upto,
        }
        if self.trust_host:
            out["trust_host"] = self.trust_host
        elif self.no_trust:
            out["no_trust"] = self.no_trust
        return out


__all__ = [
    "ACTIONS",
    "ACTION_ALLOW",
    "ACTION_DENY",
    "ACTION_TRUST",
    "ALLOWED",
    "CANCELLED",
    "CHAT_REPLY_OUTCOMES",
    "COMPOSER",
    "DENIED",
    "NO_TRUST_CARD_TURN",
    "NO_TRUST_CDP",
    "NO_TRUST_HIDDEN",
    "NO_TRUST_OPERATOR",
    "NO_TRUST_REASONS",
    "QUEUED",
    "StepApproval",
    "TIMED_OUT",
    "TRUSTED",
]
