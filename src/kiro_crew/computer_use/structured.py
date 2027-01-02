"""One Computer Use call as data, for a caller inside the gateway that is not a model.

:func:`dispatch_structured` runs :func:`kiro_crew.computer_use.tools.dispatch_tool`,
unchanged, and answers with its final text and the window that text shows, as rows. So
every refusal, check, audit row and note of a tool call holds for it: there is no second
path to the driver.

The rows come from the one place a window's tree becomes text
(``tools_shape._render_snapshot``), after the observation ceiling, and only for the
records that text shows:

* each title and value is an excerpt of at most :data:`FIELD_CHARS`, cut and freed of
  credentials as the app gave it (``credential_cut``), before quotes, folded white space or
  a neighbour could hide one from the scan. So a long document costs its row an excerpt and
  is never copied;
* a secure element keeps its index, its role and that it is secure. Its title, value,
  actions and state are dropped;
* selected text, frames, screenshots and their paths are left out.

A caller can name the one window its call is for (:class:`Only`). The dispatcher compares it
with the window the app's name resolved to before it looks an index up (:func:`require`).
Before a change the live window is read once more in full (:func:`confirm`), and the driver
itself asks :func:`gate` right before it acts. A caller gives each change its own
:class:`Leave`, which that gate takes; a tool call has none, and nothing here holds it.

Nothing here is an HTTP route. The caller names the session its call runs under, and
that session must be one the gateway itself resolved.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterator, Mapping, NamedTuple, NoReturn

from kiro_crew import credential_cut
from kiro_crew.computer_use import effect, render, served_call
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    AppRef,
    ComputerUseError,
    DriverResult,
    ElementRec,
    Snapshot,
)

#: The most characters of one title or value a row carries.
FIELD_CHARS = 200
#: What of a longer field is read to make that excerpt.
_FIELD_READ_CHARS = 4096
#: The roles that take typed text.
FIELD_ROLES: frozenset[str] = frozenset({"textfield", "textarea", "combobox", "edit"})
#: Why this module refused a call. Nothing was sent for any of them.
OTHER_WINDOW = "window"
OTHER_CONTROL = "control"
PASSWORD = "password"
TOO_BIG = "too_big"
OVER = "over"
_REFUSALS = {
    OTHER_WINDOW: "another window answers for this app now, so nothing was done",
    OTHER_CONTROL: "the element or what is around it is another one now, so nothing was done",
    PASSWORD: "the window asks for a password now, so nothing was done",
    TOO_BIG: "the window could not be read in full, so nothing was done",
    OVER: "the run had ended, so nothing was done",
}


@dataclass(frozen=True)
class Row:
    """One element as a caller may read it."""

    index: int
    #: The compact role (``button``).
    role: str
    subrole: str = ""
    #: The role, label, content and state, credential-free, as one line.
    words: str = ""
    #: What a line to the person calls it, credential-free: its title, or for a control that is no
    #: field its value, as an icon has nothing else.
    label: str = ""
    #: What it holds, credential-free. ``""`` when its value is only its description.
    held: str = ""
    #: What names the element (:func:`name_of`), for checks made in this process. Never sent,
    #: logged or shown. ``""`` past :data:`FIELD_CHARS`: a text that long names no control.
    name: str = ""
    actions: tuple[str, ...] = ()
    enabled: bool = True
    secure: bool = False
    #: A press turns it on or off, and whether it is on; ``None`` when it did not say.
    toggles: bool = False
    on: "bool | None" = None
    #: The app's own focus is on it. No part of what tells two reads of a window apart.
    focused: bool = field(default=False, compare=False)

    @property
    def what(self) -> "tuple[str, str, str]":
        """What tells it from the other elements of its window."""
        return self.role, self.subrole, self.name


@dataclass(frozen=True)
class Window:
    """The window a call's text shows."""

    app: str
    bundle_id: str
    pid: int
    window_id: int
    title: str
    rows: tuple[Row, ...]
    #: Stands for the whole title, to tell another one by. Never sent.
    title_mark: int = field(default=0, repr=False)
    #: The window holds a password field, listed or not.
    secure: bool = False
    #: The walk or the reply was cut, so there is more than *rows* shows.
    cut: bool = False


@dataclass(frozen=True)
class Only:
    """The one window a call is for. Without *window_id*, any window of that app, and without
    *pid*, of any process of it."""

    bundle_id: str
    pid: int = 0
    window_id: int = 0
    #: ``Window.title_mark`` when the move was judged: another title can be another document.
    title_mark: "int | None" = None
    #: ``Window.rows`` when the move was judged, and the places in it that change by themselves.
    rows: "tuple[Row, ...] | None" = None
    restless: "frozenset[int]" = frozenset()

    def fits(self, target: AppRef) -> bool:
        return (
            target.bundle_id == self.bundle_id
            and self.pid in (0, target.pid)
            and self.window_id in (0, target.window_id)
        )


@dataclass(frozen=True)
class Result:
    """What one call did."""

    #: The call was not refused and did not fail.
    ok: bool
    #: The final text a tool call answers with.
    text: str
    #: The window as the text shows it, or ``None`` when it shows none.
    window: "Window | None" = None
    #: The driver's own words about the action, apart from the window that follows them.
    said: str = ""
    #: Why this module refused the call, or ``""``.
    refusal: str = ""

    @property
    def unsure(self) -> bool:
        """The app did not answer in time, or its page never says whether it takes a press, so
        the action may have landed or not."""
        from kiro_crew.computer_use.macos_driver_texts import _DELIVERY_UNCONFIRMED

        return any(
            text in self.said for text in (effect.line(effect.TIMED_OUT), _DELIVERY_UNCONFIRMED)
        )


class Leave:
    """The leave of one call to change something, as long as *may_act* says so.

    The caller's own thread and the driver's meet here, so a move is either made before
    :meth:`close` or never.
    """

    def __init__(self, may_act: "Callable[[], bool]") -> None:
        self._may_act = may_act
        self._lock = threading.Lock()
        self._closed = self._taken = False

    def take(self) -> bool:
        with self._lock:
            if self._closed or not self._may_act():
                return False
            self._taken = True
            return True

    def lasts(self) -> bool:
        """Whether what was begun may go on."""
        with self._lock:
            return not self._closed and self._may_act()

    def give_back(self) -> None:
        """The app itself said that it does not know the action."""
        with self._lock:
            self._taken = False

    def close(self) -> bool:
        """Nothing is changed from here on. Whether something may have been."""
        with self._lock:
            self._closed = True
            return self._taken


class Aimed(NamedTuple):
    """The element the driver is about to use."""

    #: As it was when the move was judged.
    judged: ElementRec
    #: Reads it as it is at that moment.
    now: "Callable[[], ElementRec]"
    #: Whether the app's own focus is on it at that moment.
    focused: "Callable[[], bool]"


class _Call:
    """What the structured call on this thread asked for, and what it collected."""

    def __init__(self, only: "Only | None", leave: "Leave | None") -> None:
        self.only, self.leave = only, leave
        self.aimed: "Aimed | None" = None
        self.window: "Window | None" = None
        self.said = self.refusal = ""

    def refuse(self, why: str) -> NoReturn:
        self.refusal = why
        raise ComputerUseError(_REFUSALS[why])


_local = threading.local()


@contextmanager
def _collecting(only: "Only | None", leave: "Leave | None") -> "Iterator[_Call]":
    previous = getattr(_local, "call", None)
    _local.call = call = _Call(only, leave)
    try:
        yield call
    finally:
        _local.call = previous


def name_of(rec: ElementRec) -> str:
    """What names *rec*: its title, else its value, which for a field is its content instead. A
    title that is only a sign is none where the value says more."""
    title = "" if rec.iconic else rec.title
    return title or ("" if rec.short_role in FIELD_ROLES else rec.value)


def require(target: AppRef) -> None:
    """Refuse *target* when this thread's structured call is for another window."""
    call: "_Call | None" = getattr(_local, "call", None)
    if call is not None and call.only is not None and not call.only.fits(target):
        call.refuse(OTHER_WINDOW)


def changed(one: "tuple[Row, ...]", other: "tuple[Row, ...]") -> "frozenset[int] | None":
    """The places where two reads of a window say something else, or ``None`` when they do not
    have the same rows. Digits and signs do not count: a time runs on and a volume moves while
    the window shows the same thing."""
    if [row.what[:2] for row in one] != [row.what[:2] for row in other]:
        return None

    def says(row: Row) -> "tuple[str, bool | None]":
        return "".join(filter(str.isalpha, row.words)), row.on

    return frozenset(at for at, (a, b) in enumerate(zip(one, other)) if says(a) != says(b))


def confirm(
    read: "Callable[[], DriverResult]", rec: "ElementRec | None", *, text_limit: int
) -> None:
    """Read the live window in full before this thread's guarded call changes it.

    *read* walks it, *rec* is the element as it was read. What the driver then finds at its
    index is :func:`gate`'s to compare.
    """
    call = _guarded_call()
    if call is None:
        return
    now = read().snapshot
    if now is None:
        call.refuse(OTHER_WINDOW)
    if now.has_secure or any(element.secure for element in now.elements):
        call.refuse(PASSWORD)
    if now.truncated or now.depth_truncated:
        call.refuse(TOO_BIG)
    if call.only is not None and call.only.title_mark not in (None, hash(now.window_title)):
        call.refuse(OTHER_CONTROL)
    if call.only is not None and call.only.rows is not None:
        since = changed(call.only.rows, export(now, text_limit=text_limit).rows)
        if since is None or since - call.only.restless:
            # The control is the same, and what it is about can be another song or chat.
            call.refuse(OTHER_CONTROL)
    if rec is not None:
        # Another one of its kind that goes by the same name, or by none as well.
        if [_kind(one) for one in now.elements].count(_kind(rec)) != 1:
            call.refuse(OTHER_CONTROL)


def _guarded_call() -> "_Call | None":
    call: "_Call | None" = getattr(_local, "call", None)
    return call if call is not None and call.leave is not None else None


def guarded() -> bool:
    """Whether this thread's call has to pass :func:`gate`: a tool call has not."""
    return _guarded_call() is not None


@contextmanager
def aimed(aim: Aimed) -> "Iterator[None]":
    """While the driver holds the element of *aim*, for :func:`gate` and :func:`may_type`."""
    call = _guarded_call()
    if call is not None:
        call.aimed = aim
    try:
        yield
    finally:
        if call is not None:
            call.aimed = None


def gate(*, acts: bool = True) -> None:
    """For the driver, with nothing slow between this and its native action: refuse unless the
    run may still act, on the control that was judged. *acts*: the action is the change itself,
    not a preparation such as the focus, nor text, each character of which asks
    :func:`may_type`."""
    call = _guarded_call()
    if call is None:
        return
    assert call.leave is not None
    # It can wait for the app's answer, and a player can end its song meanwhile, so the control
    # is read after it.
    served_call.check()
    if call.aimed is not None:
        was, now = call.aimed.judged, call.aimed.now()
        if now.secure:
            call.refuse(PASSWORD)
        if _what(now) != _what(was):
            call.refuse(OTHER_CONTROL)
    # That read can take a moment too, and a yes to the leave counts as sent.
    served_call.check_over()
    if not call.leave.take():
        call.refuse(OVER)
    if not acts:
        call.leave.give_back()


def _what(rec: ElementRec) -> "tuple[str, str, str, bool | None]":
    """What a move on *rec* was judged by."""
    return *_kind(rec), rec.on


def _kind(rec: ElementRec) -> "tuple[str, str, str]":
    """*rec*'s role, and a key of the name the app gave it (:func:`name_of`)."""
    title, value = render.known_by(rec)
    title = "" if rec.iconic else title
    return rec.role, rec.subrole, title or ("" if rec.short_role in FIELD_ROLES else value)


def may_go_on() -> bool:
    """Whether what this thread's call began may go on: always, for a tool call."""
    call = _guarded_call()
    return call is None or call.leave is None or call.leave.lasts()


def may_type() -> bool:
    """For the driver, with nothing between this and the key-down of one character, once
    :func:`served_call.current` refused nothing: whether the app's focus is on the field, which
    a form moves by itself when a field is full, and then whether the run may still act. A yes
    counts as sent."""
    call = _guarded_call()
    if call is None or call.leave is None:
        return True
    if call.aimed is not None and not call.aimed.focused():
        return False
    # A no here is told with the count of what was typed, as every stop of a text is.
    return not served_call.why_over() and call.leave.take()


def launch_refusal(name: str, bundle_id: str, asked: str) -> "str | None":
    """Why this thread's fast run does not start the app that *asked* resolved to."""
    from kiro_crew.computer_use.desktop_agent import never

    if guarded() and never.app_refused(name=name, bundle_id=bundle_id):
        return "this app is not one a fast run works in, so it was not started"
    if guarded() and name.casefold() != asked.casefold():
        # The start of a name finds an app too, once the app of that name is gone.
        return "another app was found by that name, so it was not started"
    return None


def not_known() -> None:
    """The app answered that it does not know the action, so nothing was done."""
    call = _guarded_call()
    if call is not None and call.leave is not None:
        call.leave.give_back()


def note_said(detail: str) -> None:
    """Keep the driver's own words about an action, for the structured call on this thread."""
    call: "_Call | None" = getattr(_local, "call", None)
    if call is not None:
        call.said = str(detail)


def note(snap: Snapshot, shown: "frozenset[int] | None", *, text_limit: int) -> None:
    """Keep *snap*, already through the ceiling, for the structured call on this thread.

    *shown* is the indices the text shows, ``None`` for all. Does nothing outside
    :func:`dispatch_structured`, so a tool call pays one attribute read.
    """
    call: "_Call | None" = getattr(_local, "call", None)
    if call is not None:
        call.window = export(snap, shown, text_limit=text_limit)


def export(
    snap: Snapshot, shown: "frozenset[int] | None" = None, *, text_limit: int = FIELD_CHARS
) -> Window:
    """*snap* as a :class:`Window`, no text of it longer than *text_limit*."""
    snap, limit = render.cleaned(snap), min(text_limit, FIELD_CHARS)
    records = [rec for rec in snap.elements if shown is None or rec.index in shown]
    assert snap.heading is not None
    app, _bundle_id, title = snap.heading
    texts = [app, title]
    texts += [text for rec in records if not rec.secure for text in (rec.title, rec.value)]
    clean = _excerpts(texts, limit)
    app, title, *fields = clean
    left = iter(fields)
    return Window(
        app=app,
        bundle_id=snap.app.bundle_id,
        pid=snap.app.pid,
        window_id=snap.app.window_id,
        title=title,
        title_mark=hash(snap.window_title),
        rows=tuple(
            _row(rec, rec if rec.secure else replace(rec, title=next(left), value=next(left)))
            for rec in records
        ),
        secure=snap.has_secure or any(rec.secure for rec in snap.elements),
        cut=snap.truncated or snap.depth_truncated or shown is not None,
    )


def _excerpts(texts: "list[str]", limit: int) -> "list[str]":
    """The start of each of *texts*, which ``render.cleaned`` has been over, on one line,
    with nothing that the gate would take for a credential."""
    cut = [credential_cut.cut_head(text[:_FIELD_READ_CHARS], limit) for text in texts]
    held = credential_cut.texts_with_keys(cut)
    out = []
    for text in cut:
        if text in held:
            freed = credential_cut.without_credentials(text)
            # Found only beside its neighbour: which part is the key is not known.
            text = freed if freed != text else credential_cut.MARK
        out.append(" ".join(text.split()))
    return out


def _row(rec: ElementRec, shown: ElementRec) -> Row:
    """*rec* as a row in the words of *shown*, its credential-free copy."""
    words = render.record_words(shown, text_limit=FIELD_CHARS)
    if rec.secure:
        return Row(index=rec.index, role=rec.short_role, words=words, enabled=False, secure=True)
    name = name_of(rec)
    return Row(
        index=rec.index,
        role=rec.short_role,
        subrole=rec.subrole,
        words=words,
        label=name_of(replace(rec, title=shown.title, value=shown.value)),
        held="" if rec.described else shown.value,
        # What is left of a redacted name does not say what a press does.
        name=name if len(name) <= FIELD_CHARS and "[REDACTED" not in name else "",
        actions=rec.actions,
        enabled=rec.enabled,
        toggles=rec.toggles,
        on=rec.on,
        focused=rec.focused,
    )


def dispatch_structured(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    session_key: str,
    agent: str = "",
    only: "Only | None" = None,
    leave: "Leave | None" = None,
) -> Result:
    """BLOCKING. Run one tool call for *session_key* and answer with data.

    *session_key* is one the gateway resolved itself, so it is attested. Raises only what
    ``dispatch_tool`` raises.
    """
    from kiro_crew.computer_use import tools

    with _collecting(only, leave) as call:
        text = tools.dispatch_tool(
            tool_name, args, session_key=session_key, agent=agent, attested=True
        )
    return Result(
        ok=not text.startswith(ERROR_PREFIX),
        text=text,
        window=call.window,
        said=call.said,
        refusal=call.refusal,
    )


async def call(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    session_key: str,
    agent: str = "",
    only: "Only | None" = None,
    leave: "Leave | None" = None,
    turn: "int | None" = None,
) -> Result:
    """:func:`dispatch_structured` off the event loop, as the gateway's invoke route runs a
    tool call: on the dispatch pool, inside the session's frame scope, and refused once Kiro
    Crew is stopping. *turn* is the caller's own turn (``live_source``), when it began one."""
    from kiro_crew.computer_use import desktop_agent, overlay, tools
    from kiro_crew.computer_use.dispatch_pool import run_dispatch
    from kiro_crew.computer_use.live_source import driving
    from kiro_crew.computer_use.screencast import frame_scope

    overlay.bind_gateway_loop()
    of = driving().turn_of(session_key) if turn is None else turn

    def run() -> Result:
        with frame_scope(
            session_key=session_key,
            agent=agent,
            attested=True,
            withheld=desktop_agent.screenshots_withheld(session_key, attested=True),
            turn=of,
        ):
            return dispatch_structured(
                tool_name, args, session_key=session_key, agent=agent, only=only, leave=leave
            )

    def refuse() -> Result:
        text = tools.refuse_while_stopping(tool_name, session_key=session_key, agent=agent)
        return Result(ok=False, text=text)

    return await run_dispatch(run, refuse)


__all__ = [
    "Aimed",
    "FIELD_CHARS",
    "FIELD_ROLES",
    "Leave",
    "OTHER_CONTROL",
    "OTHER_WINDOW",
    "OVER",
    "PASSWORD",
    "Only",
    "Result",
    "Row",
    "TOO_BIG",
    "Window",
    "aimed",
    "call",
    "confirm",
    "dispatch_structured",
    "export",
    "gate",
    "guarded",
    "launch_refusal",
    "may_go_on",
    "may_type",
    "name_of",
    "not_known",
    "note",
    "note_said",
    "require",
]
