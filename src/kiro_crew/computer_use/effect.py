"""The Effect line: what one mutating computer-use action did, said from evidence.

Every ok mutating result carries exactly one line, after the driver's detail and its
pointer, focus and came-to-the-front notes, right before ``Refreshed state:``
(``service._act`` puts it there). It says one of three things:

* ``confirmed``: a readback through the element the driver wrote, on a surface whose
  readback is the control's own state, shows the state the action wrote;
* ``no change seen``: the same kind of readback shows the state from before the
  action. Advisory, never ``Error:``;
* ``could not confirm (<reason>)``: everything else, with one reason from a closed set.

An action that read nothing back is worded a second time once its window was walked again
(:func:`seen`): ``the window changed: ...`` with what is different there, or ``no change
seen in this window``. Neither says that the action did it, so it is no ``confirmed``.

This module is the one owner of those words and of the rule that picks them. A driver
never writes an Effect word: it reports an :class:`~kiro_crew.computer_use.types.EffectFact`
(what it read back, through which handle, on which surface), or ``None`` when it read
nothing back, and a source scan pins that no driver module phrases the line.

**A producer may only lower certainty, never raise it.** ``confirmed`` needs a readback
bound to the written handle on a native surface, and anything less resolves lower:
:func:`resolve` reads the weakest part of a fact first, so no field can lift what
another field took away. A web area echoes a write whether or not the page took it, and
an accessibility write into a document window leaves the edit unregistered, so neither
ever confirms.

An action that got no answer before its timeout carries the ``timed_out`` reason: the
app may have done it, so the line says so and asks for the refreshed state before a
repeat, which would do it twice. It outranks every other field, since nothing at all
was read back.

A write that a trusted readback proves did not apply is not an Effect: it is the refusal
:data:`ERR_WRITE_NOT_APPLIED`, which names the next route and, like every refusal,
carries no Effect line. The line never quotes a value of its own; :func:`seen` has the words of
``what_changed``, which quotes no field.

Platform-free and stdlib-only. :func:`reread` and :func:`reread_late` sleep on this
module's own ``time`` binding, so a test drives them with a manual clock.
"""

from __future__ import annotations

import time
from typing import Callable, TypeVar

from kiro_crew.computer_use.types import (
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_TIMED_OUT,
    READBACK_UNCHANGED,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    EffectFact,
)

_T = TypeVar("_T")

# ── The closed vocabulary, most certain first ──
CONFIRMED = "confirmed"
NO_CHANGE_SEEN = "no change seen"
COULD_NOT_CONFIRM = "could not confirm"
#: What :func:`seen` says in place of a readback that was not made.
WINDOW_CHANGED = "the window changed"
VALUES: tuple[str, ...] = (CONFIRMED, NO_CHANGE_SEEN, COULD_NOT_CONFIRM)

# ── The closed reasons a "could not confirm" carries ──
REASON_NO_READBACK = "no readback for this action"
REASON_WEB_ECHO = "web content echoes writes"
REASON_DOCUMENT_EDIT = "the document edit is not registered"
REASON_UNREADABLE = "the value cannot be read back"
REASON_TIMED_OUT = "the app did not answer in time; the action may have landed"
REASONS: tuple[str, ...] = (
    REASON_NO_READBACK,
    REASON_WEB_ECHO,
    REASON_DOCUMENT_EDIT,
    REASON_UNREADABLE,
    REASON_TIMED_OUT,
)

#: The fact an action reports when it got no answer before its timeout: nothing was read
#: back, and the app may still have done it. One fact for every driver that times out.
TIMED_OUT = EffectFact(readback=READBACK_TIMED_OUT, same_handle=False)

#: The fact of a state that was written and reads back so through the same element.
READ_BACK = EffectFact(readback=READBACK_MATCHED, same_handle=True)

EFFECT_PREFIX = "Effect: "
_LINE_CONFIRMED = EFFECT_PREFIX + CONFIRMED + " (read back from the element)."
_LINE_NO_CHANGE_SEEN = EFFECT_PREFIX + NO_CHANGE_SEEN + " (the element reads back as before)."
_LINE_COULD_NOT_CONFIRM = EFFECT_PREFIX + COULD_NOT_CONFIRM + " ({reason}); {next}."
#: Where each reason sends the model. Every one points at the refreshed state in the
#: same result, except the web echo, which that tree repeats, so it points at a
#: screenshot instead. None asks for another ``computer_get_state`` call by name.
_NEXT: dict[str, str] = {
    REASON_NO_READBACK: "check the refreshed state below",
    REASON_UNREADABLE: "check the refreshed state below",
    REASON_DOCUMENT_EDIT: (
        "the refreshed state below can show a value the app does not take or save, so type it "
        "with computer_type_text instead; select the old text first if yours replaces it. A font "
        "or size box changes only text you selected first"
    ),
    REASON_TIMED_OUT: "check the refreshed state below before you repeat it",
    REASON_WEB_ECHO: (
        "the page can show a value it did not take, so look for its response in a screenshot"
    ),
}

#: A set_value that a trusted readback still shows at its old value after the rereads.
#: A refusal, so SEL records it failed. It names the element, never the value, and its
#: next route is the one that goes through the app's own text input.
ERR_WRITE_NOT_APPLIED = (
    "the value set on element {index} did not apply: the element still reads back its "
    "old value, so nothing changed. Click the field with computer_click, then enter the "
    "text with computer_type_text"
)

#: The bounded reread after a write: up to this many more reads, this far apart, for an
#: app that applies a write a moment after it answers the call.
REREAD_COUNT = 3
REREAD_INTERVAL_SECS = 0.1
#: The first of those intervals, in four: most apps apply a write within a few hundredths of a
#: second.
SOON_WAITS_SECS = (0.01, 0.02, 0.03, 0.04)


def resolve(fact: "EffectFact | None") -> "tuple[str, str]":
    """The value *fact*'s evidence allows, and its reason (``""`` unless could not confirm).

    The weakest evidence is read first: no fact, an action that timed out (no answer
    at all), a web surface (its readback is an echo, whatever it says), a read through
    another handle, an inconclusive read, a document window, a surface this module
    does not know. Only a fact that passes all of them reaches ``confirmed`` or
    ``no change seen``.
    """
    if fact is None:
        return COULD_NOT_CONFIRM, REASON_NO_READBACK
    if fact.readback == READBACK_TIMED_OUT:
        return COULD_NOT_CONFIRM, REASON_TIMED_OUT
    if fact.surface == SURFACE_WEB:
        return COULD_NOT_CONFIRM, REASON_WEB_ECHO
    if not fact.same_handle:
        return COULD_NOT_CONFIRM, REASON_NO_READBACK
    conclusive = fact.readback in (READBACK_MATCHED, READBACK_UNCHANGED)
    if conclusive and fact.surface == SURFACE_DOCUMENT:
        return COULD_NOT_CONFIRM, REASON_DOCUMENT_EDIT
    if not conclusive or fact.surface != SURFACE_NATIVE:
        return COULD_NOT_CONFIRM, REASON_UNREADABLE
    return (CONFIRMED if fact.readback == READBACK_MATCHED else NO_CHANGE_SEEN), ""


def line(fact: "EffectFact | None") -> str:
    """The one Effect line for an ok mutation that reported *fact*."""
    value, reason = resolve(fact)
    if value == CONFIRMED:
        return _LINE_CONFIRMED
    if value == NO_CHANGE_SEEN:
        return _LINE_NO_CHANGE_SEEN
    return _LINE_COULD_NOT_CONFIRM.format(reason=reason, next=_NEXT[reason])


_LINE_WINDOW_CHANGED = EFFECT_PREFIX + WINDOW_CHANGED + ": {words}."
# Both are said: a form that was sent off can look as before, and is not to be sent twice. Nor
# is a press that an app gets a moment later, as the first one in a browser that has just started.
_LINE_WINDOW_SAME = (
    f"{EFFECT_PREFIX}{NO_CHANGE_SEEN} in {{what}}{{words}}: the action did nothing yet, or "
    "something that does not show here."
)
_THIS_WINDOW = "this window"
_READ_PART = "the part of this window that was read"


def seen(said: str, changed: bool, words: str, *, whole: bool) -> str:
    """*said*, an action's Effect line, once its window was walked again.

    *changed* and *words* are ``what_changed.Watch.words``'s, and *whole* whether both walks
    reached the end of the window. Only a line that rests on no readback is replaced. One of
    an action that timed out, or whose readback failed, keeps its reason and gets a change
    after it. A readback, also one of a page or a document, says more than the window.
    """
    if said == line(None):
        if changed:
            return _LINE_WINDOW_CHANGED.format(words=words)
        what = _THIS_WINDOW if whole else _READ_PART
        return _LINE_WINDOW_SAME.format(what=what, words=f" ({words})" if words else "")
    unread = (EffectFact(READBACK_INCONCLUSIVE, same_handle=True), TIMED_OUT)
    if changed and said in map(line, unread):
        return f"{said} {WINDOW_CHANGED.capitalize()}: {words}."
    return said


#: How long an app is asked again for what it said yes to, and how far apart the reads are.
LATE_SECS = 1.0
LATE_POLL_SECS = 0.02


def reread_late(read: Callable[[], _T], settled: Callable[[_T], bool]) -> _T:
    """Return *read*'s answer once *settled*, asked again for :data:`LATE_SECS` at most.

    For what an app says yes to first and does afterwards, as a browser does in the page's
    own process. Bounded by the time and not by a count: no read starts after it, so one
    that hangs is the last.
    """
    ends = time.monotonic() + LATE_SECS
    while not settled(answer := read()):
        time.sleep(LATE_POLL_SECS)
        if time.monotonic() >= ends:
            break
    return answer


def write_not_applied(fact: "EffectFact | None") -> bool:
    """True when *fact* proves a write did not apply, so the call must refuse.

    That takes a readback through the written handle that still shows the old state
    after :func:`reread`, on a surface whose readback is the control's own state. A
    document window's is (only the save is in doubt there); a web area's is an echo,
    so its old value proves nothing either way and the result stays could not confirm.
    """
    return (
        fact is not None
        and fact.same_handle
        and fact.readback == READBACK_UNCHANGED
        and fact.surface in (SURFACE_NATIVE, SURFACE_DOCUMENT)
    )


def reread(read: Callable[[], _T], settled: Callable[[_T], bool], *, soon: bool = True) -> _T:
    """Return *read*'s answer once *settled*, rereading up to :data:`REREAD_COUNT` times.

    The first read is immediate; each reread follows a :data:`REREAD_INTERVAL_SECS`
    pause. It stops at the first answer *settled* accepts, which is where a caller
    stops on an unreadable answer too, so a hung app costs one read and not four.

    The first pause has :data:`SOON_WAITS_SECS` with a read after each, unless a read takes as
    long as the first of them: one that walks a window is not made more often. Nor is any
    unless *soon*.
    """
    began = time.monotonic()
    answer = read()
    waits = (REREAD_INTERVAL_SECS,) * REREAD_COUNT
    if soon and time.monotonic() - began < SOON_WAITS_SECS[0]:
        waits = SOON_WAITS_SECS + waits[1:]
    for wait in waits:
        if settled(answer):
            break
        time.sleep(wait)
        answer = read()
    return answer


__all__ = [
    "CONFIRMED",
    "COULD_NOT_CONFIRM",
    "EFFECT_PREFIX",
    "ERR_WRITE_NOT_APPLIED",
    "LATE_POLL_SECS",
    "LATE_SECS",
    "NO_CHANGE_SEEN",
    "READ_BACK",
    "REASONS",
    "REASON_DOCUMENT_EDIT",
    "REASON_NO_READBACK",
    "REASON_TIMED_OUT",
    "REASON_UNREADABLE",
    "REASON_WEB_ECHO",
    "REREAD_COUNT",
    "REREAD_INTERVAL_SECS",
    "SOON_WAITS_SECS",
    "TIMED_OUT",
    "VALUES",
    "WINDOW_CHANGED",
    "line",
    "resolve",
    "reread",
    "reread_late",
    "seen",
    "write_not_applied",
]
