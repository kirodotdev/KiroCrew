"""One gate call's shared reads of its own text, and its substitution budget.

A deny judgement asks the same question of the same text many times: each floor
tokenizes the command again and peels the same word again. :func:`sharing_views`
opens a memo for the length of ONE call and a reader marked :func:`once_per_call`
keeps its answers there, so a distinct text is read once inside that call. The memo
is dropped when the call returns: nothing is kept between calls, judgements or
sessions, and outside a call every reader computes afresh.

Only a PURE reader may be marked: its answer is decided by its arguments and by
module constants, never by the filesystem, the clock or configuration. That is what
makes one read and many reads the same verdict; ``test_deny_gate_call_sharing.py``
judges a corpus with the memo and without. A leaf, so every shell reader can import it.

The same call scope holds :func:`substitution_budget`: the characters the same-line
variable assignment resolvers may add in one call. A call that spends it is refused
(:func:`substitution_budget_spent`), so a reading kept after the budget ran out never
decides an allow.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Hashable
from contextvars import ContextVar
from typing import Any, TypeVar, cast

_F = TypeVar("_F", bound=Callable[..., Any])

#: One gate call's answers; unset outside a call. The redirect views key on the plain
#: text, the walks on ``(walk name, text)`` and a marked reader on ``(reader, args)``
#: or ``(reader, args, keyword items)``.
_CALL_VIEWS: ContextVar[dict[Hashable, Any] | None] = ContextVar("call_views", default=None)


def sharing_views(fn):  # type: ignore[no-untyped-def]  # one view cache per call of fn
    @functools.wraps(fn)
    def run(*args, **kwargs):  # type: ignore[no-untyped-def]
        scope = _CALL_VIEWS.set({})
        try:
            return fn(*args, **kwargs)
        finally:
            _CALL_VIEWS.reset(scope)

    return run


def once_per_call(
    *,
    fresh: Callable[[Any], Any] | None = None,
    state: Callable[[], Hashable] | None = None,
    words: bool = False,
    most: int = 0,
) -> Callable[[_F], _F]:
    """Mark a pure reader: inside a call, each distinct set of arguments is read once.

    The arguments must be hashable. The same values spelled another way (a default
    left out, a keyword given by position) are a second key, so they are read again,
    never handed another reading's answer. *fresh* copies a mutable answer on EVERY
    return, the first included, so a caller that edits what it was handed cannot
    change what the next one reads. An answer that raised is not kept, nor one read while
    :func:`read_cut_short` was told of a failure. *state* names what
    else decides the answer, such as a context variable that selects the reading: a read
    under another state is another key. With *words*, an argument may be a list of words,
    which the key holds as a tuple. *most* bounds what one call keeps of a reader whose answer
    is much larger than its text, in characters of the texts: past it, a new text is read
    afresh each time and not kept.
    """

    def mark(fn: _F) -> _F:
        @functools.wraps(fn)
        def read(*args: Any, **kwargs: Any) -> Any:
            views = _CALL_VIEWS.get()
            if views is None:
                return fn(*args, **kwargs)
            named, options = args, tuple(kwargs.items())
            if words:
                named = tuple(tuple(a) if isinstance(a, list) else a for a in args)
                options = tuple((k, tuple(a) if isinstance(a, list) else a) for k, a in options)
            key: tuple[Any, ...] = (fn, named, options) if options else (fn, named)
            if state is not None:
                key += (state(),)
            try:
                answer = views[key]
            except KeyError:
                cut = views.get(_CUT, 0)
                answer = fn(*args, **kwargs)
                kept = views.get((fn, _KEPT), 0) + len(args[0]) if most else 0
                if kept <= most and views.get(_CUT, 0) == cut:
                    views[key] = answer
                    if most:
                        views[fn, _KEPT] = kept
            return answer if fresh is None else fresh(answer)

        return cast(_F, read)

    return mark


#: With a reader, the key of how many characters its kept answers are for.
_KEPT = object()
#: The key of how many reads of this call ran out of stack.
_CUT = object()


def read_cut_short() -> None:
    """Say that a read ran out of stack: a caller less deep can read the same text in full, so
    no answer that rests on this one is kept."""
    views = _CALL_VIEWS.get()
    if views is not None:
        views[_CUT] = views.get(_CUT, 0) + 1


#: The characters the same-line variable substitutions of one gate call may add, over
#: both assignment resolvers and every nested text: the size of the largest command the
#: gate reads at all (``paths.MAX_SCANNABLE_COMMAND_CHARS``).
SUBSTITUTION_BUDGET_CHARS = 20 * 1024
_SUBSTITUTION_REFUSAL = (
    f"variable substitutions adding more than {SUBSTITUTION_BUDGET_CHARS} characters"
)
_SUBSTITUTION_NOTE = (
    "a command whose variable substitutions add more than 20 KiB of text is refused;"
    " write the value out or split the command"
)
#: The budget's key in a call's views: an object no text or reader key equals.
_BUDGET = object()


def _covered(added: int) -> bool:
    return True


def substitution_budget(key: Hashable) -> Callable[[int], bool]:
    """The charge for one resolution of *key* in the current gate call.

    A resolver calls it with the characters one substitution is about to add, before
    it builds them, and substitutes only on True. Past the budget every charge in the
    call answers False, so the use stays as written and the gate refuses the command.
    A *key* already resolved in this call adds nothing again: a text the floors
    resolve many times is counted once. Outside a call nothing is counted.
    """
    views = _CALL_VIEWS.get()
    if views is None:
        return _covered
    state = views.setdefault(_BUDGET, {"spent": 0, "seen": set()})
    first = key not in state["seen"]
    state["seen"].add(key)

    def charge(added: int) -> bool:
        if first and state["spent"] <= SUBSTITUTION_BUDGET_CHARS:
            state["spent"] += max(added, 0)
        return bool(state["spent"] <= SUBSTITUTION_BUDGET_CHARS)

    return charge


def substitution_budget_spent() -> bool:
    """Whether a resolver of the current gate call left a use unresolved for the budget."""
    views = _CALL_VIEWS.get()
    state = views.get(_BUDGET) if views is not None else None
    return state is not None and bool(state["spent"] > SUBSTITUTION_BUDGET_CHARS)
