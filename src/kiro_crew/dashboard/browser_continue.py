"""The agent goes on by itself once the person is through with the browser.

A step waits for a person's takeover for ``budgets.HOLD_TIMEOUT_S`` and an ask for
``ASK_TIMEOUT_S``; past them the agent ends its turn. What comes later then starts one
turn in the chat, so nobody has to write "continue":

* :func:`owe`: the hold ran out. The turn starts once they hand the browser back. A card that
  is only quiet (``TAKEOVER_IDLE_S``) starts none: they may be at work in the real window.
  Words they gave as they handed back go to the chat as their own message, and that message
  is the turn, where it comes in (``_WORDS_SECONDS``);
* :func:`ask_again`: the person opened an ask, or a step's card, that ran out.

Both only after a turn that took the chat's own approval mode up to its end, and while everyone
whose words it ran is still admitted (:class:`_Source`, on ``LiveSession.goes_on``).

The turn is the gateway's (``dispatch_hidden_turn``): no user authority, the chat's own
approval mode, and resting on the same people as the turn it goes on with. It waits as every
such turn does (``gateway_wake.start_when_idle``), and for the person to let go of the browser.
Their own message, in the chat (:func:`forget`) or in its channel (:func:`channel_message`), a
Stop in either, a spent usage limit and a closed chat end the wait, and so does a takeover that
ends without a hand-back. A browser step of the agent does too, which waits for the person
itself. It is kept in memory (``LiveSession.owed``), so a restart starts nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from kiro_crew.browser_harness.live_hub import get_live_hub

#: The kind of the wake (``gateway_wake``): one waits for a chat.
_KIND = "browser_continue"
#: How long the words of a hand-back may take to come into the chat as a message. That message
#: calls the turn off; where it never comes, a send that failed, the turn says so.
_WORDS_SECONDS = 60.0
#: How long the window waits for the first browser step of the turn that goes on in it.
_FIRST_STEP_SECONDS = 15 * 60.0

HANDED_BACK = (
    "[Browser handed back] The user no longer holds the browser. The step that waited for "
    "them did not run, or did not finish. Take a snapshot to see where the page is now, then "
    "go on with what you were doing. If nothing is left to do, say so in one sentence. This is "
    "no approval of anything."
)
WORDS_LOST = (
    " They also wrote you something as they handed it back, and it did not reach this chat: "
    "ask them for it before you act on the page."
)
ASK_AGAIN = (
    "[Browser ask opened again] The user is back and can answer your `{kind}` request that ran "
    "out. Take a snapshot (open the page again if it is gone) and, if it is still needed, ask "
    "for it again with fresh refs, then go on. This is no answer and no approval yet."
)


@dataclass
class _Source:
    """The turn a browser step runs in, and whether what the step leaves open goes on by itself.

    While the turn runs that is asked anew at each call, since another's text may come in:
    whether it takes the chat's approval mode (``grant_answers.takes_answers``), and no while a
    job's wake that takes no grant is it or is about to be. :func:`turn_ends` keeps the last
    answer, and from then on it holds while the *people* whose words the turn ran are admitted.
    A turn that is not known, or is gone without that, is a no."""

    state: Any
    slot: Any
    turn: Any
    marks: tuple[int, int]
    people: tuple[str, ...] | None = None

    def __call__(self) -> bool:
        from kiro_crew.dashboard import background_tasks
        from kiro_crew.dashboard.grant_answers import takes_answers
        from kiro_crew.shared_crew.turn_sender import rights_hold

        if self.people is not None:
            return rights_hold(self.people)
        return (
            self.turn is not None
            and self.slot._running_turn is self.turn
            and takes_answers(self.slot, self.turn)
            and not background_tasks.takes_no_grant_now(self.state, self.slot)
        )


@dataclass
class _Owed:
    """One turn that starts by itself, going on with *source*'s. *marks*: the chat's Stops so far
    (``gateway_wake.stop_marks``), as a later one calls it off. *words*: the hand-backs with words
    that were counted, where a hand-back is waited for; ``None`` for an ask opened again.
    *not_before*: until when (monotonic) such words may still come in as a message."""

    prompt: str
    source: _Source
    marks: tuple[int, int]
    words: int | None
    not_before: float = 0.0


def _slot(state: Any, key: str) -> Any:
    return (getattr(state, "_slots", None) or {}).get(key)


def _start(state: Any, key: str, owed: _Owed) -> None:
    """One owed turn per chat, the newest: a wait that is on already reads it at its next look."""
    from kiro_crew.dashboard import gateway_wake
    from kiro_crew.dashboard.mate_welcome import dispatch_hidden_turn

    hub, slot = get_live_hub(), _slot(state, key)
    sess = hub.get(key)
    if sess is None:
        return
    sess.owed = owed

    def ready() -> bool:
        now = sess.owed
        if now.words is not None and sess.chat_words != now.words:
            # Their own message is the turn, if it comes.
            now.words, now.prompt = sess.chat_words, HANDED_BACK + WORDS_LOST
            now.not_before = time.monotonic() + _WORDS_SECONDS
        # They can take the browser again while the chat is busy.
        free = time.monotonic() >= now.not_before and hub.handed_back(key)
        return free and gateway_wake.idle(state, slot)

    def start() -> None:
        now, sess.owed = sess.owed, None
        hub.keep(key, _FIRST_STEP_SECONDS)
        # It goes on with their words, so a revoke reaches it, and what it starts, at each call.
        people = now.source.people or ()
        dispatch_hidden_turn(state, slot, now.prompt, human_seen=True, rests_on=people)
        if now.words is None:
            hub.ask_dropped(key)

    def over() -> None:
        sess.owed = None

    gateway_wake.start_when_idle(
        state,
        slot,
        kind=_KIND,
        still_needed=lambda: sess.owed is not None and hub.get(key) is sess and sess.owed.source(),
        held=lambda: (
            gateway_wake.stopped_since(state, slot, sess.owed.marks)
            # A limit that is over by the time they let go of the browser holds nothing.
            or (hub.handed_back(key) and _limited(slot, asked=sess.owed.words is None))
        ),
        on_held=lambda: None,
        ready=ready,
        start=start,
        done=over,
    )


def began(state: Any, key: str) -> None:
    """A step of *key*'s chat runs, which waits for the person itself. What it leaves open goes
    on by itself only where its turn takes the chat's own mode, as that turn would."""
    from kiro_crew.dashboard import gateway_wake

    forget(key)
    sess, slot = get_live_hub().get(key), _slot(state, key)
    if sess is not None:
        turn = getattr(slot, "_running_turn", None)
        # Without a turn nothing goes on, so there is no Stop to count either.
        marks = gateway_wake.stop_marks(state, slot) if turn is not None else (0, 0)
        sess.goes_on = _Source(state, slot, turn, marks)


def turn_ends(slot: Any) -> None:
    """*slot*'s turn ends, and what the slot says of it goes next. Where it took less than the
    chat's mode by now (another's text was steered in), nothing it left open goes on."""
    from kiro_crew.shared_crew.turn_sender import of_turn

    hub = get_live_hub()
    sess = hub.get(slot.key)
    source = sess.goes_on if sess is not None else None
    if (
        sess is None
        or not isinstance(source, _Source)
        or source.turn is None
        or source.turn is not slot._running_turn
    ):
        return
    if source():
        source.people = of_turn(slot)
    else:
        sess.owed = None
        hub.ask_dropped(slot.key)
    source.turn = None


def owe(state: Any, key: str) -> bool:
    """The hold of a step of *key*'s chat ran out while the person has the browser. Once per
    hold: ``False`` when it was called off, or no turn that may go on waits on *key*."""
    from kiro_crew.dashboard import gateway_wake

    sess, slot = get_live_hub().get(key), _slot(state, key)
    source = sess.goes_on if sess is not None else None
    if sess is None or slot is None or not isinstance(source, _Source):
        return False
    if gateway_wake.stopped_since(state, slot, source.marks):
        return False
    if sess.hold_settled != sess.parked_until and source():
        sess.hold_settled = sess.parked_until
        _start(state, key, _Owed(HANDED_BACK, source, source.marks, sess.hold_words))
    return sess.owed is not None


def _limited(slot: Any, asked: bool) -> bool:
    """Whether a spent usage limit keeps the turn from starting. One the person *asked* for
    waits as long as their own next message would."""
    from kiro_crew import usage_limit_pause
    from kiro_crew.dashboard import gateway_wake, limit_continue

    if not asked:
        return gateway_wake.limit_holds(slot)
    return usage_limit_pause.hold_in_force() or limit_continue.limit_hold_left(slot.messages) > 0


def ask_again(state: Any, key: str, kind: str) -> str:
    """The person wants to answer *kind*, which ran out. ``""``, or why no turn can start."""
    from kiro_crew.dashboard import gateway_wake

    sess, slot = get_live_hub().get(key), _slot(state, key)
    source = sess.goes_on if sess is not None else None
    if slot is None or not isinstance(source, _Source) or not source():
        return "stale"
    if _limited(slot, asked=True):
        return "usage_limit"
    # Pressed after a Stop, it stands: only a later one calls it off.
    marks = gateway_wake.stop_marks(state, slot)
    _start(state, key, _Owed(ASK_AGAIN.format(kind=kind), source, marks, None))
    return ""


def forget(key: str) -> None:
    """The chat goes on another way: nothing starts by itself, also not for a hold that has
    not run out yet."""
    sess = get_live_hub().get(key)
    if sess is not None:
        sess.hold_settled, sess.owed = sess.parked_until, None


def channel_message(session_key: str) -> None:
    """A person's message starts its turn in the Slack, Discord or other conversation that runs
    on *session_key*, where no tab starts it: their words lead the chat it belongs to."""
    from kiro_crew.dashboard.terminal_run_wake import session_of
    from kiro_crew.messaging.link import canonical_key

    for sess in get_live_hub().sessions():
        source = sess.goes_on
        if isinstance(source, _Source) and source.slot is not None:
            if session_of(source.slot) == canonical_key(session_key):
                forget(sess.session_key)


def discard(key: str) -> None:
    """The conversation was reset: what it owed, and an ask it could open again, are gone."""
    forget(key)
    get_live_hub().ask_dropped(key)


__all__ = [
    "ASK_AGAIN",
    "HANDED_BACK",
    "ask_again",
    "began",
    "channel_message",
    "discard",
    "forget",
    "owe",
    "turn_ends",
]
