"""Approval cards a background run does not wait out.

A run whose call needs a person waits a short while for the card
(``deferred_approvals.foreground_secs``). With no answer by then the call is declined for
now, the agent goes on with other work, and the card stays open: the approver that drew
it keeps waiting in a task of its own, so each surface that can answer it is unchanged.

The answer belongs to the run that asked and to one call (``call_key``). A person's yes is
used once, by the same call made again in the same run, after every gate judged that call
again. It is told to the agent in its running turn where the harness can take it, and at
the turn's end otherwise. A run does not end while a card of its own is open: it waits for
the answer there (:meth:`LateApprovals.next_prompt`). Ending the run by any other way
closes its cards (:meth:`LateApprovals.close`). All of it is in memory only.

The chat's own cards have their own flow (``dashboard/chat_turn/approval_defer.py``). Spec:
``docs/system-specs/modules/subagent.md`` (Tool approval).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Hashable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from kiro_crew import platform_compat
from kiro_crew.constants import DENY_CAUSE_APPROVAL_UNDELIVERABLE, DENY_CAUSE_SURFACE_POLICY

if TYPE_CHECKING:
    from kiro_crew.dashboard.deferred_approvals import YesHolds

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: A call's key, what its card asks for, and whose authority the run had then.
_Key = tuple[str, str, Hashable]

#: Where the approver being waited on says that its card was not what a person answered.
_answered_by_mode: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "late_approval_answered_by_mode", default=None
)

#: Where it says that a person's own answer approved the call.
_persons_yes: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar(
    "approval_persons_yes", default=None
)

#: Where it leaves what a later use of the yes depends on.
_yes_holds: contextvars.ContextVar[list[YesHolds] | None] = contextvars.ContextVar(
    "late_approval_yes_holds", default=None
)

#: How long the card being asked for here may stay open, when its run does not wait it out.
_card_secs: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "late_approval_card_secs", default=None
)

#: Whether that card, once it was open for as long as its surface waits a card out, closes
#: because the conversation needs the run to end.
_card_yields: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar(
    "late_approval_card_yields", default=None
)

#: How often an open card, and a run held at its turn's end, look at what ends the wait.
_LOOK_SECS = 2.0


class ApprovalDeferred(Exception):
    """The call's card stays open, and its turn goes on without the answer."""


def answered_by_mode_note() -> Callable[[], None]:
    """What marks the approval being waited on here as answered by a mode that was turned
    on, or by a yes for the session on another card.

    While that holds it approves the call made again by itself, so nothing of this answer is
    kept for later. The note may be made from any task.
    """
    holder = _answered_by_mode.get()
    return lambda: None if holder is None else holder.append(True)


def note_answered_by_mode() -> None:
    """Make :func:`answered_by_mode_note`'s mark on the approval being waited on here."""
    answered_by_mode_note()()


def note_persons_yes() -> None:
    """Say that a person, asked for the approval being waited on here, approved it."""
    holder = _persons_yes.get()
    if holder is not None:
        holder.append(True)


@contextlib.contextmanager
def persons_yes_watch() -> Iterator[Callable[[], bool]]:
    """Watch one approver wait: what it yields says whether a person's own yes ended it
    (:func:`note_persons_yes`), and no mode or yes on another card did."""
    pressed: list[bool] = []
    by_mode = _answered_by_mode.get()
    if by_mode is None:
        by_mode = []
    tokens = (_persons_yes.set(pressed), _answered_by_mode.set(by_mode))
    try:
        yield lambda: bool(pressed) and not by_mode
    finally:
        _answered_by_mode.reset(tokens[1])
        _persons_yes.reset(tokens[0])


def note_yes_holds(holds: YesHolds) -> None:
    """The yes to the approval being waited on here is used only while *holds* says so
    (``deferred_approvals.yes_holds_while``)."""
    holder = _yes_holds.get()
    if holder is not None:
        holder.append(holds)


def card_secs(waited_out: float) -> float:
    """How long the card being asked for here stays open: *waited_out*, in seconds, unless
    its run goes on meanwhile and has a window of its own (:class:`LateApprovals`)."""
    own = _card_secs.get()
    return waited_out if own is None else own


async def card_answer(answer: asyncio.Future[T], waited_out: float) -> T:
    """*answer*, waited for as long as its card is open (:func:`card_secs`), or
    ``asyncio.TimeoutError``, with *answer* cancelled as :func:`asyncio.wait_for` does.

    A card open longer than *waited_out* also closes once its run has to go on
    (:class:`LateApprovals`' *yields*).
    """
    window, yields = card_secs(waited_out), _card_yields.get()
    if yields is None or window <= waited_out:
        return await asyncio.wait_for(answer, window)
    opened = platform_compat.deadline_now()
    try:
        while not answer.done():
            age = platform_compat.deadline_now() - opened
            if age >= window or (age >= waited_out and yields()):
                raise asyncio.TimeoutError
            await asyncio.wait({answer}, timeout=min(window - age, _LOOK_SECS))
        return answer.result()
    finally:
        answer.cancel()


@dataclass(eq=False)
class _Card:
    """An open card whose turn went on."""

    key: _Key
    task: asyncio.Task[Any]
    named: str
    client: Any
    persons_yes: Callable[[Any], bool]
    by_mode: list[bool]
    #: The request the run's turn limit counted this call at: its first, which is not this
    #: card's when a harness asks for the command and then for its folder.
    counted_at: str
    #: The yeses the same call already had. They come back with a yes to this card, each
    #: with its own deadline, and end with it on any other answer.
    earlier: dict[_Key, _Yes]
    holds: list[YesHolds]
    #: The files the call creates that were made before the answer.
    made: list[str]
    #: The card said that Kiro Agent flagged the call. A yes counts for no more than its card
    #: said, as on the chat's own card (``deferred_approvals._covers``).
    flagged: bool = False


@dataclass(eq=False)
class _Yes:
    """A person's yes to one call, not used yet."""

    answer: Any
    expires_at: float
    holds: YesHolds | None = None
    #: The agent is still to hear that a file was made where the call makes one.
    unheard: bool = False
    #: As :attr:`_Card.flagged`.
    flagged: bool = False


#: See :attr:`LateApprovals.heading`.
UPDATE_HEADING = "Update after the approval card closed (the text above is from before):"


@dataclass(eq=False)
class _News:
    """What the agent is to hear about an answered card."""

    text: str
    key: _Key
    yes: _Yes | None
    told: bool = False


def _by_host(answer: Any) -> str:
    """The cause of a no the host gave for a person, or ""."""
    cause = getattr(answer, "cause", "")
    if isinstance(cause, str) and cause:
        return cause
    return DENY_CAUSE_SURFACE_POLICY if getattr(answer, "by_host", False) is True else ""


class LateApprovals:
    """The open cards and unused yeses of one run.

    *waiting* is told when the run starts and stops waiting for a person. *authority* says
    whose work the run is now: a yes given under another answer to it is not used.
    *window*, asked for each card, is how many seconds it may stay open (:func:`card_secs`);
    without it each surface's own window holds. *yields* ends that longer window early
    (:func:`card_answer`). *before_wait* runs before a wait at a turn's end, which can take
    hours: the reply so far is shown there.
    """

    def __init__(
        self,
        *,
        waiting: Callable[[bool], None],
        authority: Callable[[], Hashable],
        window: Callable[[], float] | None = None,
        yields: Callable[[], bool] | None = None,
        before_wait: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._waiting = waiting
        self._authority = authority
        self._window = window
        self._yields = yields
        self._before_wait = before_wait
        #: Opens what the run says once a card closed, below what it said while the card was
        #: open. Whoever gets the run's result reads both as one text, and the first part
        #: says that the call has not run. ``""`` where the first part was shown already: a
        #: person reads each part as it comes.
        self.heading = "" if before_wait is not None else UPDATE_HEADING
        #: Whether the person stopped the run while it waited between two prompts.
        self.stopped = False
        #: How many seconds the run waited at the ends of its turns, which no turn took.
        self.waited = 0.0
        self._cards: list[_Card] = []
        self._yeses: dict[_Key, _Yes] = {}
        self._news: list[_News] = []
        self._steers: set[asyncio.Task[None]] = set()
        # The yeses each open call already had, by its id: a call can meet more than one card.
        self._had: dict[str, list[tuple[_Key, _Yes]]] = {}
        #: Whether a prompt of the run is running, so an answer can be steered into it. An
        #: answer that finds none waits for :meth:`next_prompt`. A card is drawn by one.
        self.prompt_runs = True
        # The request each open call was counted at by the run's turn limit, by the call's id.
        self._asked: dict[str, str] = {}
        # The same of the calls approved late: made again, they are not counted again.
        self._counted: set[str] = set()
        self._directed = 0  # how often a caller without the asker's authority steered the run
        #: The prompt the run is held at now, as whoever drew it names it. ``None`` once the
        #: run went on: closing that card then ends no wait.
        self.held_at: object = None

    async def ask(
        self,
        event: Any,
        client: Any,
        kind: str,
        start: Callable[[], Awaitable[T]],
        persons_yes: Callable[[T], bool],
        flagged: bool = False,
    ) -> T:
        """*start*'s answer to *event*'s card, or a yes kept for the same call.

        *kind* is what the card asks for beside the call itself (a held limit, a deny
        rule), *persons_yes* whether an answer is a yes a person gave, and *flagged* whether
        the card says that Kiro Agent flagged the call: it then takes the place of the call's
        cards that did not say so, and of the yes such a card got. A no ends every yes kept
        for the call. Raises :class:`ApprovalDeferred` when the turn goes on without the
        answer.
        """
        from kiro_crew.dashboard import deferred_approvals

        # Off the loop: it reads the config.
        window = await asyncio.to_thread(deferred_approvals.foreground_secs, float("inf"))
        call = deferred_approvals.agents_call_key(event, client)
        key = (call, kind, (self._authority(), self._directed))
        call_id = str(getattr(event, "tool_call_id", "") or "")
        had = self._had.get(call_id, [])
        if flagged and call:
            # First, so that it holds on every path below: the window may have changed since.
            self._forget(call, but_flagged=True)
            self._drop([one for one in self._cards if one.key[0] == call and not one.flagged])
        # A second question under the key of one this call already had cannot be told from it.
        if not call or window == float("inf") or any(key == said for said, _ in had):
            return self._heard(call, await start())
        kept = self._yeses.get(key)
        if kept is not None and kept.unheard:
            # As while its card was open: the agent hears first what changed since.
            raise ApprovalDeferred
        self._yeses.pop(key, None)
        if (
            kept is not None
            and platform_compat.deadline_now() < kept.expires_at
            and await deferred_approvals.still_holds(kept.holds)
            # Asked again, as things are now. Await nothing from here to the answer.
            and platform_compat.deadline_now() < kept.expires_at
            and deferred_approvals.holds_now(kept.holds)
            and key == (call, kind, (self._authority(), self._directed))
        ):
            self._note_had(call_id, key, kept)
            return kept.answer
        for card in self._cards:
            if card.key == key or key in card.earlier or self._answers_flagged(card, key):
                card.earlier.update(self._had.pop(call_id, []))
                raise ApprovalDeferred
        if self._full(deferred_approvals.LATE_ANSWERS_MAX):
            return self._heard(call, await start())
        creates = deferred_approvals.look_for_new_files(event, client)
        by_mode: list[bool] = []
        token = _answered_by_mode.set(by_mode)
        holds: list[YesHolds] = []
        made: list[str] = []
        held = _yes_holds.set(holds)
        secs = _card_secs.set(None if self._window is None else self._window())
        yields = _card_yields.set(self._yields)
        try:
            # The task copies this context, so the approver reads what its caller set.
            task = asyncio.ensure_future(_answered(start, creates, made))
        finally:
            _card_yields.reset(yields)
            _card_secs.reset(secs)
            _yes_holds.reset(held)
            _answered_by_mode.reset(token)
        try:
            done, _ = await asyncio.wait({task}, timeout=window)
        except asyncio.CancelledError:
            task.cancel()
            raise
        if done:
            answer = task.result()
            if persons_yes(answer) and not by_mode:
                self._note_had(call_id, key, _yes(answer, holds, flagged))
            return self._heard(call, answer)
        self.held_at = None
        self._waiting(False)
        counted_at = self._asked.get(call_id, call)
        earlier = dict(self._had.pop(call_id, []))
        card = _Card(
            key,
            task,
            _named(event),
            client,
            persons_yes,
            by_mode,
            counted_at,
            earlier,
            holds,
            made,
            flagged,
        )
        self._cards.append(card)
        task.add_done_callback(lambda _task: self._on_answer(card))
        raise ApprovalDeferred

    def _heard(self, call: str, answer: T) -> T:
        """*answer*, to a card of *call*: a no ends the yeses kept for it. A card nobody
        answered in time said nothing, nor did one the host declined."""
        if not answer and not _by_host(answer) and getattr(answer, "expired", False) is not True:
            self._forget(call)
            # Nor does the agent hear any more that one of them was given.
            self._news = [one for one in self._news if one.yes is None or one.key[0] != call]
        return answer

    def _forget(self, call: str, *, but_flagged: bool = False) -> None:
        """Drop every yes kept for *call*, those an open card would bring back too;
        *but_flagged* leaves the ones given on a flagged card."""

        def _left(yeses: dict[_Key, _Yes]) -> dict[_Key, _Yes]:
            return {
                key: yes
                for key, yes in yeses.items()
                if key[0] != call or (but_flagged and yes.flagged)
            }

        self._yeses = _left(self._yeses)
        for card in self._cards:
            card.earlier = _left(card.earlier)

    @staticmethod
    def _answers_flagged(card: _Card, key: _Key) -> bool:
        """Whether *card* said that the call of *key* is flagged: it then answers that call
        however it comes again, whatever else it is held under."""
        return card.flagged and (card.key[0], card.key[2]) == (key[0], key[2])

    def flagged_card_waits(self, event: Any, client: Any) -> bool:
        """Whether the person is still to answer a card that said *event*'s call is flagged.
        The same call can come again unflagged: no rule and no verdict says yes to it
        meanwhile, as in the chat (``deferred_approvals.flagged_card_waits``)."""
        if not any(card.flagged for card in self._cards):
            return False
        from kiro_crew.dashboard.deferred_approvals import agents_call_key

        key = (agents_call_key(event, client), "", (self._authority(), self._directed))
        return any(self._answers_flagged(card, key) for card in self._cards)

    def _full(self, most: int) -> bool:
        """Whether the run keeps as much as it may: a new card is then waited out."""
        now = platform_compat.deadline_now()
        self._yeses = {key: yes for key, yes in self._yeses.items() if now < yes.expires_at}
        kept = (self._cards, self._yeses, self._news, self._counted, self._had)
        return any(len(held) >= most for held in kept)

    def _note_had(self, call_id: str, key: _Key, yes: _Yes) -> None:
        if call_id:
            self._had.setdefault(call_id, []).append((key, yes))

    def finished(self, call_id: str) -> None:
        """The call *call_id* ended: forget the yeses it had and where it was counted."""
        self._had.pop(call_id, None)
        self._asked.pop(call_id, None)

    def _on_answer(self, card: _Card) -> None:
        """Keep what *card* was answered with, and tell the agent."""
        if card not in self._cards:
            if not card.task.cancelled():
                card.task.exception()  # read, or asyncio reports it as never retrieved
            return
        self._cards.remove(card)
        if card.task.cancelled():
            return
        error = card.task.exception()
        if error is not None:
            logger.warning("An open approval card failed", exc_info=error)
        answer = None if error is not None else self._heard(card.key[0], card.task.result())
        approved = bool(answer)
        if approved:
            self._counted.add(card.counted_at)
            self._yeses.update(card.earlier)
        by_person = approved and card.persons_yes(answer) and not card.by_mode
        yes = None
        if by_person:
            yes = self._yeses[card.key] = _yes(answer, card.holds, card.flagged)
            yes.unheard = bool(card.made)
        from kiro_crew.dashboard.deferred_approvals import answer_text

        expired = getattr(answer, "expired", False) is True
        host_cause = "" if approved else _by_host(answer)
        if error is not None:
            host_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
        if expired and host_cause != DENY_CAUSE_APPROVAL_UNDELIVERABLE:
            host_cause = ""  # nobody answered a card that was there to answer
        # What the person typed with their no, which this call's reject could not carry.
        written = "" if approved else _shown(str(getattr(answer, "reason", "") or ""))
        told = answer_text(
            card.named,
            approved,
            written=written,
            expired=expired,
            host_cause=host_cause,
            by_person=by_person,
            made=card.made,
        )
        news = _News(told, card.key, yes)
        self._news.append(news)
        # A prompt can take a steer and end without reading it: what the agent must hear
        # before it uses the yes is told by the next prompt alone.
        if self.prompt_runs and not card.made:
            steer = asyncio.ensure_future(self._tell(card.client, news))
            self._steers.add(steer)
            steer.add_done_callback(self._steers.discard)

    async def _tell(self, client: Any, news: _News) -> None:
        from kiro_crew.deny_notice import steer_notice_into_refused_turn

        news.told = await steer_notice_into_refused_turn(client, news.text)

    def counted(self, event: Any, client: Any) -> bool:
        """Whether *event*, the first request of a call, makes again a call approved late,
        which the run's turn limit counted when it was first asked for. True once for each
        approved card."""
        from kiro_crew.dashboard.deferred_approvals import LATE_ANSWERS_MAX, agents_call_key

        call = agents_call_key(event, client)
        call_id = str(getattr(event, "tool_call_id", "") or "")
        if call and call_id:
            self._asked[call_id] = call
            if len(self._asked) > LATE_ANSWERS_MAX:
                del self._asked[next(iter(self._asked))]  # it may cost its call a turn
        if call not in self._counted:
            return False
        self._counted.remove(call)
        return True

    def note_redirected(self) -> None:
        """A caller without the authority the run had steers it: a yes to what was asked
        before, given or still to come, is not for what the run does now."""
        self._directed += 1

    def note_approved(self, event: Any, client: Any) -> None:
        """*event*'s call is approved now, by any route: drop what is left of its earlier ask."""
        if not self._cards and not self._yeses:
            return
        from kiro_crew.dashboard.deferred_approvals import agents_call_key

        call = agents_call_key(event, client)
        if not call:
            return
        self._forget(call)
        self._drop([card for card in self._cards if card.key[0] == call])

    async def next_prompt(self) -> str | None:
        """What the agent is told at its turn's end, waiting for the open cards; ``None``
        when there is nothing left to tell.

        A yes told in the turn and not used there is told once more. A no told there is not.
        """
        self._had.clear()
        self._asked.clear()
        if self._cards and self._before_wait is not None:
            await self._before_wait()
        began = time.monotonic()
        try:
            await self.answered(self._waiting)
        finally:
            self.waited += time.monotonic() - began
        texts = self._to_tell()
        for news in self._news:
            if news.yes is not None:
                news.yes.unheard = False
        self._news.clear()
        return "\n\n".join(texts) or None

    async def answered(self, waiting: Callable[[bool], None] = lambda _: None) -> bool:
        """Wait, between two prompts, until :meth:`next_prompt` has an answer to tell; False
        at once when there is none and no card is open. *waiting* is told of the wait."""
        while True:
            if self._steers:
                await asyncio.wait(set(self._steers))
            if self._to_tell():
                return True
            if not self._cards:
                return False
            waiting(True)
            try:
                await asyncio.wait(
                    {card.task for card in self._cards}, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                waiting(False)

    def waits(self) -> bool:
        """Whether, between two prompts, an answer is still to come or to tell."""
        return bool(self._cards or self._steers or self._to_tell())

    async def unless_answered(self, other: Coroutine[Any, Any, T]) -> T | None:
        """What *other*, a wait between two prompts, comes to; ``None``, with it cancelled,
        once :meth:`next_prompt` has an answer to tell first."""
        wait, answer = asyncio.ensure_future(other), asyncio.ensure_future(self.answered())
        try:
            await asyncio.wait({wait, answer}, return_when=asyncio.FIRST_COMPLETED)
            if not wait.done() and answer.result():
                wait.cancel()
                await asyncio.wait({wait})
                if wait.cancelled():
                    return None
            return await wait
        finally:
            wait.cancel()
            answer.cancel()

    def _to_tell(self) -> list[str]:
        return [
            item.text
            for item in self._news
            if not item.told or (item.yes is not None and self._yeses.get(item.key) is item.yes)
        ]

    def close(self) -> None:
        """The run is over: close its open cards and forget its yeses."""
        self._yeses.clear()
        self._counted.clear()
        self._news.clear()
        self._drop(list(self._cards))
        for steer in self._steers:
            steer.cancel()

    def _drop(self, cards: list[_Card]) -> None:
        for card in cards:
            self._cards.remove(card)
            card.task.cancel()


async def _answered(start: Callable[[], Awaitable[T]], creates: list[str], made: list[str]) -> T:
    """*start*'s answer. A yes to a call that *creates* files leaves in *made* those that were
    made while its card was open."""
    answer = await start()
    if answer and creates:
        from kiro_crew.dashboard import deferred_approvals

        made += await asyncio.to_thread(deferred_approvals.files_made_since, creates)
    return answer


def _yes(answer: Any, holds: list[YesHolds], flagged: bool) -> _Yes:
    from kiro_crew.dashboard.deferred_approvals import late_answer_deadline

    return _Yes(answer, late_answer_deadline(), holds[-1] if holds else None, flagged=flagged)


def _shown(text: str) -> str:
    """*text* as the agent may read it: credentials and exfiltration links redacted."""
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    return redact_credentials(redact_exfiltration_urls(text)[0])[0]


def _named(event: Any) -> str:
    """How the agent is told which call an answer is for."""
    from kiro_crew.dashboard.deferred_approvals import call_text

    return call_text(
        event,
        _shown(getattr(event, "title", "") or ""),
        _shown(getattr(event, "tool_input", "") or ""),
        _shown,
    )


__all__ = [
    "ApprovalDeferred",
    "LateApprovals",
    "card_answer",
    "card_secs",
    "note_answered_by_mode",
    "note_persons_yes",
    "persons_yes_watch",
]
