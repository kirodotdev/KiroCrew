"""Approval cards a chat channel's turn does not wait out.

``TurnDriver`` asks its person through here. With a ``turn_awaited`` of its own, a turn
waits a short while for the card, then the call is declined for now, the agent goes on
and the card stays open (:mod:`kiro_crew.late_approvals`, which holds the cards, the
answers and what the agent is told). Without one (a wake nobody opened) the turn waits the
card out.

How long the card stays open is its decider's: one that waits through
``late_approvals.card_answer`` keeps it :data:`CARD_SECS`, and past the channel's own
window only while nothing waits for the turn, so a message never waits longer for a card
than it does without this. The channels that send their reply only when the turn ends
(Teams, Webex), and WhatsApp, whose answers are typed, keep their own window.

Spec: ``docs/system-specs/modules/messaging.md`` (Cards that outlive the wait).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT, DENY_CAUSE_APPROVAL_UNDELIVERABLE
from kiro_crew.deny_notice import (
    DENY_CAUSE_APPROVAL_DEFERRED,
    DENY_CAUSE_BOT_WAKE_NO_ASKER,
    decider_reject_kwargs,
    host_reject_kwargs,
)
from kiro_crew.late_approvals import (
    _LOOK_SECS,
    ApprovalDeferred,
    LateApprovals,
    note_answered_by_mode,
)
from kiro_crew.messaging.person_holds import asks_person, auto_reason, holds_on
from kiro_crew.messaging.renderer import PROMPT_CHOICE, OutputEvent, trusted_mcp_identity
from kiro_crew.sel import sel
from kiro_crew.tracing import steps as trace_steps

if TYPE_CHECKING:
    from kiro_crew.messaging.driver import TurnDriver

logger = logging.getLogger(__name__)

#: How long a card stays open while its turn goes on: a sub-agent's window.
CARD_SECS = 2 * 60 * 60.0

#: Why a call whose card stays open is declined for now.
WAITING_REASON = "waiting for approval"


@dataclass(frozen=True)
class CardAnswer:
    """What a decider answered, with its reason for a no that no person gave."""

    approved: bool
    cause: str = ""
    #: The mode that approved the call instead of a person, as ``auto_reason`` names it.
    mode: str = ""
    #: What the person typed with a no given after the turn went on, or "".
    reason: str = ""

    def __bool__(self) -> bool:
        return self.approved

    @property
    def expired(self) -> bool:
        return self.cause in (DENY_CAUSE_APPROVAL_TIMEOUT, DENY_CAUSE_APPROVAL_UNDELIVERABLE)


def take_deny_cause(decider: Any) -> str:
    """*decider*'s ``last_deny_cause``, cleared: it is one field for all of its cards, so
    each card takes its own as its wait returns, before another one's can."""
    cause = str(getattr(decider, "last_deny_cause", "") or "")
    if cause:
        decider.last_deny_cause = ""
    return cause


class TurnCards(LateApprovals):
    """The open cards of one channel turn."""

    def __init__(self, driver: TurnDriver, turn_awaited: Callable[[], bool]) -> None:
        super().__init__(
            waiting=lambda _waits: None,
            authority=lambda: driver.owners_turn,
            window=lambda: CARD_SECS,
            # While a prompt runs, ending the card would free nobody.
            yields=lambda: not self.prompt_runs and turn_awaited() is True,
            before_wait=self._show_reply_so_far,
        )
        self._driver = driver
        # A typed answer names no card, so such a channel shows one at a time.
        typed = getattr(driver.decider, "typed_answers", False) is True
        self._shown: Any = asyncio.Lock() if typed else contextlib.nullcontext()

    async def ask_person(
        self,
        event: Any,
        held: list[str],
        show: Callable[[], Awaitable[None]],
        decide: Callable[[], Awaitable[bool]],
        by_mode: Callable[[], Awaitable[str]],
    ) -> CardAnswer:
        """The person's answer to *event*, whose card *show* draws and *decide* waits on.

        *by_mode* is asked when the card had to wait for another one: a Trust given there
        may answer this call too, which then shows no card. Raises
        :class:`ApprovalDeferred` when the turn goes on without the answer.
        """
        from kiro_crew.tool_permission import asked_for

        went_on = False

        async def _start() -> CardAnswer:
            waited = isinstance(self._shown, asyncio.Lock) and self._shown.locked()
            async with self._shown:
                mode = await by_mode() if waited else ""
                if mode:
                    note_answered_by_mode()
                    answer = CardAnswer(True, mode=mode)
                else:
                    await show()
                    if went_on:
                        self._note_went_on(event)
                    answer = CardAnswer(await decide(), take_deny_cause(self._driver.decider))
            if went_on:
                # The turn has the call as declined for now: this is the answer's own record.
                _audit_late(self._driver, event, answer)
                if not answer:
                    # Its reject went out already: the agent reads the reason with the no.
                    reason = decider_reject_kwargs(event, self._driver.decider).get("reason", "")
                    answer = replace(answer, reason=reason)
            return answer

        kind = asked_for("card", *sorted(held))
        try:
            return await self.ask(event, self._driver.provider, kind, _start, bool)
        except ApprovalDeferred:
            went_on = True
            self._note_went_on(event)
            raise

    def _note_went_on(self, event: Any) -> None:
        note = getattr(self._driver.decider, "note_went_on", None)
        if callable(note):
            note(event)

    async def next_prompt(self) -> str | None:
        stop = asyncio.ensure_future(self._until_stopped())
        try:
            told = await super().next_prompt()
        finally:
            stop.cancel()
        if told is not None:
            # What the agent now says answers the person, also after a turn a directive ended.
            self._driver.terminal_directive_applied = False
        return told

    async def _show_reply_so_far(self) -> None:
        try:
            await self._driver.renderer.on_person_wait()
        except Exception:
            logger.debug("could not show that the turn waits for a person", exc_info=True)

    async def _until_stopped(self) -> None:
        """Close the cards once the person stopped the turn."""
        stopped = self._driver.stopped
        while stopped is None or not stopped():
            await asyncio.sleep(_LOOK_SECS)
        self.stopped = True
        self.close()


def of_turn(driver: TurnDriver | None) -> TurnCards | None:
    """The cards of *driver*'s next turn, or ``None`` when it waits each one out."""
    if driver is None or driver.turn_awaited is None or driver.decider is None:
        return None
    return TurnCards(driver, driver.turn_awaited)


def note_approved(driver: TurnDriver, event: Any) -> None:
    """*event*'s call is approved now: close what is open for the same call."""
    if driver.cards is not None:
        driver.cards.note_approved(event, driver.provider)


async def answer(driver: TurnDriver, event: Any, *, held: list[str], purpose: str) -> CardAnswer:
    """The answer of *driver*'s approval ladder to *event*, held for a person under *held*.

    Raises :class:`ApprovalDeferred` when its card stays open and the turn goes on.
    """
    # Nobody's message asked for the call: no mode's default and no prompt answers it.
    if driver.nobody_to_ask is not None and driver.nobody_to_ask(event):
        return CardAnswer(False, DENY_CAUSE_BOT_WAKE_NO_ASKER)

    # The prompt is answerable from its dispatch: its wait starts there.
    asked: list[trace_steps.Asked | None] = []

    async def _show() -> None:
        asked.append(trace_steps.asked_now())
        await _dispatch_prompt(driver, event, held, purpose)

    async def _decide() -> bool:
        since = asked[0] if asked else trace_steps.asked_now()
        return await driver._approve(event, asked=since, held=held)

    async def _by_mode() -> str:
        return auto_reason(driver, event, await holds_on(driver, event))

    # Buttons only when a decider awaits the click. Without one ``_approve`` denies by
    # default, so posting them would leave the person with dead controls.
    if driver.decider is None or not asks_person(driver, held):
        return CardAnswer(await _decide(), take_deny_cause(driver.decider))
    if driver.cards is not None:
        return await driver.cards.ask_person(event, held, _show, _decide, _by_mode)
    await _show()
    return CardAnswer(await _decide(), take_deny_cause(driver.decider))


def _audit_late(driver: TurnDriver, event: Any, answer: CardAnswer) -> None:
    outcome = "auto_approved" if answer.mode else "approved" if answer else "denied"
    reason = answer.mode or ("approval_expired" if answer.expired else "answered_late")
    sel().log_api_access(
        caller="turn_driver",
        operation="tool_permission",
        outcome=outcome,
        source="messaging",
        resources=f"request_id={event.request_id} mode={driver.approval_mode} reason={reason}",
    )


async def decline_for_now(driver: TurnDriver, event: Any) -> None:
    """Refuse *event* on the wire, its card still open, and tell the agent nobody refused it."""
    sel().log_api_access(
        caller="turn_driver",
        operation="tool_permission",
        outcome="denied",
        source="messaging",
        resources=(
            f"request_id={event.request_id} "
            f"mode={driver.approval_mode} reason={DENY_CAUSE_APPROVAL_DEFERRED}"
        ),
    )
    reject_kwargs = host_reject_kwargs(event, WAITING_REASON, cause=DENY_CAUSE_APPROVAL_DEFERRED)
    await driver._steer_host_deny(
        event,
        WAITING_REASON,
        cause=DENY_CAUSE_APPROVAL_DEFERRED,
        audited=True,
        reason_sent=bool(reject_kwargs),
    )
    await driver.provider.reject_tool(event.request_id, **reject_kwargs)


async def _dispatch_prompt(driver: TurnDriver, event: Any, held: list[str], purpose: str) -> None:
    """Hand *event*'s approval prompt to *driver*'s renderer.

    It names the tool from the PERMISSION event's own title, and its *purpose* from the
    tool_call that shares the id. A renderer that instead remembers the last titled
    tool_call names the PREVIOUS tool whenever a permission is not immediately preceded by
    its own, informed consent on a security prompt, so the correct name travels WITH the ask.
    """
    from kiro_crew.messaging.driver import _redact
    from kiro_crew.person_ask import soft_card_line

    # WHICH server the call goes to, from the trusted identity only: the title cannot say,
    # and the model wrote it.
    mcp_server, mcp_tool = trusted_mcp_identity(event)
    await driver.renderer.dispatch(
        OutputEvent(
            kind=PROMPT_CHOICE,
            options=[
                {k: _redact(v) if isinstance(v, str) else v for k, v in option.items()}
                for option in (event.options or [])
            ],
            request_id=event.request_id,
            title=_redact(getattr(event, "title", "") or ""),
            tool_purpose=purpose,
            # The tool's own arguments, so a renderer can show what is being approved.
            # Provider-authored text reaching a channel, so it takes the same redaction as
            # everything else on this path.
            tool_input=_redact(getattr(event, "tool_input", "") or ""),
            mcp_server=_redact(mcp_server),
            tool_name=_redact(mcp_tool),
            # A held irreversible cloud command's high-risk line.
            notice=await soft_card_line(held, event),
            takes_reason=getattr(event, "takes_rejection_reason", False) is True,
        )
    )


__all__ = [
    "CARD_SECS",
    "WAITING_REASON",
    "CardAnswer",
    "TurnCards",
    "answer",
    "decline_for_now",
    "note_approved",
    "of_turn",
    "take_deny_cause",
]
