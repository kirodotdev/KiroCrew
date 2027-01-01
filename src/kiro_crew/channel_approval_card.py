"""A channel member's approval cards, which its turn does not wait out.

A member's call that needs a person posts a card in the channel. The turn waits a short
while for it, then the call is declined for now and the member goes on; the card stays
open, and a late yes is used once by the same call made again in the same turn
(:mod:`kiro_crew.late_approvals`). The turn does not end while a card of its own is open.

The approve endpoint and the mode sweep answer the member, not a card: a member holds one
waiting card (``ChannelAgent._approval_future``). So a turn shows one card at a time, and
a call that comes while another card is open posts its own once that one is answered.
Spec: ``docs/system-specs/modules/persistent-agent-channels.md`` (Approval Boundary).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew import name_grant
from kiro_crew.approval_mode_policy import session_mode_permitted
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.fields import _safe_int
from kiro_crew.config.loader import config_local_path, config_path, read_endorsed_config_text
from kiro_crew.config.resolution import _deep_merge
from kiro_crew.constants import TOOL_APPROVAL_TIMEOUT
from kiro_crew.late_approvals import LateApprovals, note_answered_by_mode

logger = logging.getLogger(__name__)

# The longest a posted approval card waits for a reader before the HOST
# declines it, and the wait while ``agent.tool_approval_timeout_secs`` is left at
# its default (see :func:`_channel_approval_window_secs`). The in-band notice
# quotes the window the wait actually used.
_APPROVAL_TIMEOUT_SECS = 3600


@dataclass(frozen=True)
class Card:
    """One call's card: what the channel shows, and what an answer to it can record."""

    prose: str
    meta: dict[str, str]
    #: The shell command a yes is for, or "".
    command: str
    #: :attr:`command` when a per-command trust may be recorded for it, else "".
    grantable_command: str
    #: Only a person may approve the call: no mode turned on meanwhile answers it.
    person_only: bool
    #: What the card asks for beside its call (``tool_permission.asked_for``).
    kind: str
    shell_loads_no_profile: bool = False


@dataclass(frozen=True)
class CardAnswer:
    """What a card came to. True when the call may run."""

    decision: str  # approved | rejected | trust
    #: Nobody answered within :attr:`window` seconds: the host declined.
    expired: bool = False
    window: float = 0
    #: The approval mode that answered instead of a person, or "".
    mode: str = ""
    #: A person answered this very card: no mode, and no grant given on another one.
    by_person: bool = False
    #: What the person typed with their Reject, for the agent to read, or "".
    reason: str = ""

    def __bool__(self) -> bool:
        return self.decision in ("approved", "trust")

    def audit_metadata(self) -> dict[str, str]:
        """Who gave the answer, for its audit row."""
        if self.by_person:
            return {"human_decision": self.decision}
        return {} if self.expired else {"answered_by": self.mode or "command_grant"}


class TurnCards:
    """The approval cards of one turn of *agent* in *channel*."""

    def __init__(
        self,
        agent: Any,
        channel: Any,
        client: Any,
        thread_id: str | None,
        show_reply_so_far: Callable[[], Awaitable[None]],
    ) -> None:
        self._agent = agent
        self._channel = channel
        self._client = client
        self._thread_id = thread_id
        self._showing = asyncio.Lock()
        self.late = LateApprovals(
            waiting=lambda _waits: None, authority=lambda: "", before_wait=show_reply_so_far
        )

    async def ask(
        self, event: Any, card: Card, answered_already: Callable[[], Awaitable[CardAnswer | None]]
    ) -> CardAnswer:
        """The answer to *event*'s *card*, or a yes kept for the same call.

        *answered_already* is asked when the card had to wait for another one: a mode or a
        grant given there may answer this call too, which then shows no card. Raises
        ``late_approvals.ApprovalDeferred`` when the turn goes on without the answer.
        """
        went_on = False

        async def _asked() -> CardAnswer:
            waited = self._showing.locked()
            async with self._showing:
                answer = await answered_already() if waited else None
                if answer is not None:
                    note_answered_by_mode()
                else:
                    answer = await self._show(card)
            if went_on:
                # The turn has the call as declined for now, so this is its one record. No
                # program file is pinned: the agent worked on meanwhile and may have put
                # another one there, which the person did not see. A later grant by that
                # program's name asks once more.
                self._audit_late(event, answer)
            elif answer and answer.by_person and card.command:
                # A human said yes to this exact command: pin the file behind
                # each program name (the chat slot's witness), so a later grant
                # holds only while the same file answers. Pin BEFORE releasing
                # execution (else a self-replacing script gets its replacement
                # pinned); off-loop, as it stats and digests files.
                await asyncio.to_thread(
                    name_grant.pin_human_approval,
                    card.command,
                    shell_loads_no_profile=card.shell_loads_no_profile,
                )
            return answer

        try:
            return await self.late.ask(event, self._client, card.kind, _asked, bool)
        except BaseException:
            went_on = True
            raise

    async def _show(self, card: Card) -> CardAnswer:
        """Post *card* and wait for its answer."""
        agent = self._agent
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        agent._pending_approval_command = card.grantable_command
        agent._approval_future = future
        agent._pending_approval_person_only = card.person_only
        agent._approval_answered_by = ""
        # The page sends it back, so a click on an earlier card never answers this one.
        agent._pending_approval_id = uuid.uuid4().hex
        window: float = _APPROVAL_TIMEOUT_SECS
        expired = False
        reason = ""  # kept by the approve endpoint before it settles the future
        try:
            # Posting and waiting are one ownership scope. If the post
            # itself fails, neither the Future nor its command authority
            # may leak onto the next approval handled by this agent.
            # The window is read here, inside that scope, for the same
            # reason: a cancel while it is read still clears the Future.
            window = await asyncio.to_thread(_channel_approval_window_secs)
            await self._channel.post(
                agent.id,
                card.prose,
                from_role=agent.role,
                msg_type="approval",
                thread_id=self._thread_id,
                meta={**card.meta, "approval_id": agent._pending_approval_id},
            )
            decision = await asyncio.wait_for(future, timeout=window)
        except asyncio.TimeoutError:
            # Nobody answered: the HOST declines, not the reader.
            # Recorded apart from the decision so the reject can
            # tell the model an expired card from a human's Deny.
            decision, expired = "rejected", True
        finally:
            if agent._approval_future is future:
                agent._approval_future = None
                agent._pending_approval_command = ""
                agent._pending_approval_person_only = False
                agent._pending_approval_id = ""
                reason, agent._rejection_reason = getattr(agent, "_rejection_reason", ""), ""
        mode = agent._approval_answered_by
        if mode:
            note_answered_by_mode()
        if decision not in ("approved", "rejected", "trust"):
            decision = "rejected"
        elif decision == "trust" and not session_mode_permitted("trust"):
            decision = "approved"  # a denied ``trust`` press approves this tool only
        if decision == "trust":
            self._channel.trusted = True
        by_person = not (expired or mode)
        # Only a card whose request takes a reason passes one on, on time or late.
        takes = card.meta.get("rejection_reason_accepted") == "1"
        reason = reason if by_person and decision == "rejected" and takes else ""
        return CardAnswer(decision, expired, window, mode, by_person, reason)

    def _audit_late(self, event: Any, answer: CardAnswer) -> None:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=self._agent.session_key,
            agent=self._agent.agent_name,
            source="channel",
            tool_name=event.text or event.title or "",
            outcome=answer.decision,
            metadata={
                "reason": "approval_expired" if answer.expired else "answered_late",
                **answer.audit_metadata(),
            },
        )

    def close(self) -> None:
        """The turn is over: close its open cards and forget its yeses."""
        self.late.close()


def _written_approval_window() -> int:
    """``agent.tool_approval_timeout_secs`` as ``config.json`` and ``config.local.json`` state it.

    The two documents merge the way the load merges them, the overlay winning key by
    key. The number is read the way the load reads an integer (a numeric string or an
    integral float counts, anything else reads as the default) and BEFORE the load's
    clamps, so a number the loader pulls under the turn ceiling is still the number
    that was written. The field default when neither document states a usable one.
    """
    default = int(TOOL_APPROVAL_TIMEOUT)
    merged: dict = {}
    for path in (config_path(), config_local_path()):
        try:
            document = json.loads(read_endorsed_config_text(path))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict):
            merged = _deep_merge(merged, document)
    agent = merged.get("agent")
    written = agent.get("tool_approval_timeout_secs") if isinstance(agent, dict) else None
    return _safe_int(written, default)


def _channel_approval_window_secs() -> int:
    """How long an unanswered channel approval card waits before it is declined.

    The loaded ``agent.tool_approval_timeout_secs``, capped at
    :data:`_APPROVAL_TIMEOUT_SECS`, once the operator has written a number other than
    its default. While the setting is absent or holds the default the card waits the
    cap, and so it does when config cannot be read.

    Whether a number was chosen is read from the documents
    (:func:`_written_approval_window`), never from the loaded number or from the
    key's presence. ``KiroCrewConfig.save`` writes every field, so a config nobody
    edited carries the default. The loader pulls a window under
    ``agent.chat_turn_timeout_secs``, which rewrites the number: under a 300 s ceiling
    a saved 600 and a written 500 both load as 240, and an omitted key loads as 600.
    Exactly the default cannot be pinned on a channel while any other number can.

    The wait is the loaded number, so it carries the loader's clamps: into 30..7200 s,
    then under the turn ceiling. A configured zero arrives as 30 s. Reads
    ``config.json`` and ``config.local.json``: call it off the loop.
    """
    try:
        window = KiroCrewConfig.load().agent.tool_approval_timeout_secs
        chosen = _written_approval_window() != int(TOOL_APPROVAL_TIMEOUT)
    except Exception:
        logger.debug("channel approval window: config unavailable; using the cap", exc_info=True)
        return _APPROVAL_TIMEOUT_SECS
    return min(_APPROVAL_TIMEOUT_SECS, window) if chosen else _APPROVAL_TIMEOUT_SECS
