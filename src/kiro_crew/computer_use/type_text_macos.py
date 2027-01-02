"""Type into a macOS app so that it arrives, and say when nothing shows that it did.

:meth:`MacOSBackend.type_text <kiro_crew.computer_use.macos_driver.MacOSBackend.type_text>`
calls :func:`type_into` once the addressed element holds the app's focus. One rule for
every app, with no list of names:

1. **An app that is not in front gets the text while its window is its key window**
   (:func:`macos_skylight.key_window`), and the window is given back in the same call.
   Many apps drop or damage posted characters otherwise. Measured on macOS 26 with
   another app in front: PowerPoint took none of a text, and Excel lost its first
   character, so ``=SUM(B2:B4)`` became ``SUM(B2:B4)``. That is why the window is borrowed
   first and not after a look at what went wrong. The app in front keeps the front and the
   user's own keys. Where the window cannot be borrowed the text is posted as it is, and
   so it is for an element not known to be native (:func:`is_native`): a web page takes it
   in the background, and giving the window back would close the list of suggestions the
   next key picks from.
2. **The window is given back only when the text has arrived** (:func:`_await_taken`): all
   of it is read where the caret was, with the caret right behind it, or it can be read
   somewhere and stands still, or the time a text of its length needs has
   passed. A long one goes out in parts, each waited for, until the time of the call is
   used up or the keys would go elsewhere. What an app reads after that is lost, and an app answers
   accessibility between two keys, so a quick answer does not mean that it is done:
   PowerPoint lost the last letters of a title that way. What a search field finds comes
   later than its text, and is waited for with the window given back (:func:`await_found`).
   A text that cannot be read back
   whole adds :data:`NOTE_NOT_VERIFIED`, and one that the app gave other capitals or
   quotes :data:`NOTE_OTHER_LETTERS`.
3. **The result is read** and compared with the reading from before: the element's own
   value, or the text of its whole window for an element that has none, such as a slide or
   a sheet. Nothing different adds :data:`NOTE_NOTHING_CHANGED`, and a field that does not
   show the text once more :data:`NOTE_NOT_VERIFIED`, in front too. A difference claims
   nothing: the result's Effect line stays what it is without a readback.
4. **A line break at the start is sent by itself** to a field of an app in front, and once
   more when an open suggestion used it up (:func:`_break_first`).

:func:`press` borrows the window for a named key too. Giving it back ends an open edit in
some apps: after a cell name typed into Excel's name box, a Return posted to the app
behind did not go to that cell. A character key is sent as it is: under a borrowed
window an active input method would take it as the start of a word (:func:`borrows`).
"""

from __future__ import annotations

import hashlib
import threading
import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from typing import Callable, Final, Iterable, Iterator, NamedTuple, TypeVar

from kiro_crew.computer_use import (
    apps_macos,
    effect,
    keymap,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    served_call,
    set_value_macos,
    snapshot_macos,
    structured,
)
from kiro_crew.computer_use.types import (
    AX_FOCUSED_UI_ELEMENT,
    AX_ROLE,
    AX_SELECTED_TEXT_RANGE,
    AX_SUBROLE,
    AX_TEXT_ROLES,
    AX_VALUE,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    REFUSAL_SECURE_TARGET,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    AppRef,
    ComputerUseError,
    DriverResult,
    EffectFact,
    ElementRec,
    SnapshotRequest,
)
from kiro_crew.messaging.graphemes import joins_previous

_T = TypeVar("_T")

# The AX attribute set so typed keystrokes land in the addressed element rather
# than wherever the target app last had focus.
AX_FOCUSED = "AXFocused"
#: The subrole of a field that looks for what is typed into it.
SEARCH_FIELD: Final = "AXSearchField"
#: With nothing changed for this long the app counts as done with the text.
QUIET_SECS: Final = 1.0
#: The time a text gets when it cannot be seen to have arrived: PowerPoint took up to 0.05 s
#: for a character.
LEAST_WAIT_SECS: Final = 1.0
LEAST_WAIT_PER_CHAR_SECS: Final = 0.05
#: On top of that time, for a reading in which other things change by themselves.
UNREST_WAIT_SECS: Final = 5.0
#: A text goes out in parts of this many characters, each waited for before the next.
PART_CHARS: Final = 200
#: No new part starts when it would end later than this. The tool server's caller gives up
#: after 90 s, and an answer it does not get invites a second try.
TYPING_BUDGET_SECS: Final = 45.0
#: Where a walk over the parents of an element ends.
_TOP_ROLES: Final = ("AXWindow", "AXApplication")
#: How long the window stays borrowed after a key.
KEY_WAIT_SECS: Final = 0.5
_POLL_SECS: Final = 0.05
#: How long asking whether an element is on a web page may take.
_SURFACE_WAIT_SECS: Final = 1.0

NOTE_NOTHING_CHANGED: Final = (
    ", but nothing that can be read there changed, so '{app}' may not have taken the text, "
    "or not all of it. Check before you type it again. If it is not there, click where it belongs with "
    'computer_click first (click_method "sky_click" while another app is in front)'
)
ERR_FIELD_NOT_FOCUSED: Final = (
    "element {index} of '{app}' is a text field that did not take the focus (accessibility "
    "error {code}), and nothing else was sent. Click it at its x and y"
)
_ERR_PASSWORD_FOCUS: Final = (
    "nothing was sent: '{app}' has a password field focused now, which is not the element "
    "you named. Call computer_get_state again"
)
_ERR_FOCUS_UNKNOWN: Final = (
    "nothing was sent: '{app}' did not say which of its fields has the focus. It may be "
    "busy, so wait a moment and try again"
)
_ERR_ONE_PIECE: Final = (
    "nothing was sent: the text begins with one written character made of so many combining "
    "marks that it cannot be typed within a call. Trying it again does not help"
)
ERR_KEYS_ELSEWHERE: Final = (
    "nothing was sent: it is not confirmed that the keys of '{app}' go to the window this call "
    "names. Another window or a dialog can have them, or its title can be one that computer use "
    "may not drive. To put text in a field of that window, use computer_set_value, which needs "
    "no keys. For other keys, name an element_index of it from a new computer_get_state. If that "
    "is refused too, ask the user to click in that window first"
)
_KEYS_NOT_CONFIRMED: Final = (
    "it is not confirmed that the keys still go to the window this call names"
)
_READ_FIRST: Final = "Read the field before you go on."
NOTE_NOT_VERIFIED: Final = (
    ", but the whole text could not be read back there, so check that all of it is there"
)
NOTE_OTHER_LETTERS: Final = (
    ", and they are all there: the app itself changed capitals or quotes in them, so do not "
    "type them again"
)
#: What a Mac app puts for a typed quote or line break by itself, in one language or another.
_OTHER_SIGNS: Final = str.maketrans(
    "\u2018\u2019\u201a\u2039\u203a\u201c\u201d\u201e\u00ab\u00bb\r\u2028\u2029",
    "'" * 5 + '"' * 5 + "\n" * 3,
)
_REST: Final = "so the rest was NOT sent: check what is there, then type from character {next} on"
NOTE_REST_TIME: Final = f". The time of this call was used up, {_REST}"
NOTE_REST_MOVED: Final = (
    ". The focus went to another field, some text was selected, the window was closed, or the "
    f"user brought the app to the front, {_REST}"
)
_ERR_ENDED: Final = "{refusal} {sent} of {total} character(s) had been typed"

#: One keyboard call at a time: a second one would move the focus, or read the borrowed app
#: as in front, between another's focus write and its last key.
TURN = threading.Lock()


def in_turn(send: "Callable[[], _T]") -> _T:
    """*send*'s answer, once no other keyboard call is under way (:func:`served_call.turn`)."""
    with served_call.turn(TURN):
        return send()


class Reading(NamedTuple):
    """What a comparison needs of a text, so that no text is kept between two reads."""

    mark: bytes
    #: In UTF-16 units, in which an app counts its caret.
    length: int
    #: How often the typed text stands in it.
    shown: int
    #: The same, whatever the capitals and the kind of the quotes (:func:`plain_text`).
    alike: int
    #: The typed text is seen at its :class:`_Spot`, with the caret right behind it: letter by
    #: letter, or in other capitals or quotes. ``None`` where that is not seen.
    arrived: "bool | None" = None


#: What a read answers for an element or a window that is gone or refuses, unlike ``None``
#: for one that did not answer in time.
_GONE: Final = Reading(b"", 0, 0, 0)


class _Spot(NamedTuple):
    """Where the next text goes into a field, in UTF-16 units."""

    at: int
    #: The length of what stays in the field: all but what the text replaces.
    stays: int


class Look(NamedTuple):
    """How an element is read for a text, and the reading from before its first part."""

    read: "Callable[[str], Reading | None]"
    before: "Reading | None"
    #: The element, when it is read by its own value, which is the whole text of a field.
    field: "object | None" = None
    #: It looks for its text, and shows what it found a while later (:func:`await_found`).
    finds: bool = False


def look(
    app: AppRef,
    element: object,
    text: str,
    budget: "SnapshotRequest | None" = None,
    finds: bool = False,
) -> Look:
    """The reading to compare with once *text* is typed: the element's own value, or for one
    without the text of its window.

    Taken before the focus is written, so that nothing lies between that write and the
    first key: a person can click another field while a whole window is read.
    """
    first = parts(text)[0]
    before = _read_own(element, first)
    if before is not None and before is not _GONE:
        return Look(lambda typed: _read_own(element, typed), before, element, finds)
    before = _read_window(app, budget, first)
    return Look(lambda typed: _read_window(app, budget, typed), None if before is _GONE else before)


def parts(text: str) -> "list[str]":
    """*text* in pieces of about :data:`PART_CHARS`, cut between two written characters."""
    out = []
    while len(text) > PART_CHARS:
        cut = PART_CHARS
        while cut < len(text) and (joins_previous(text, cut) or text[cut - 1 : cut + 1] == "\r\n"):
            cut += 1
        out.append(text[:cut])
        text = text[cut:]
    return [*out, text] if text or not out else out


class Aim(NamedTuple):
    """What :func:`aimed` did: the focus write's ``AXError``, if it wrote, and the borrow."""

    err: int
    wrote: bool
    borrowed: bool


@contextmanager
def aimed(
    app: AppRef, element: "object | None", *, borrow: bool, or_nothing: bool = False
) -> "Iterator[Aim]":
    """Give *element* the focus, in its app's key window when *borrow* asks for it.

    ``None`` leaves the focus where the app has it in that window. *or_nothing* is for keys
    that go out only into a borrowed window: without one, the focus is not touched either.

    The focus is written after the window is borrowed and right before the caller sends
    its keys: becoming key can move an app's focus, and so can a click that held the
    window until then.
    """
    window = macos_skylight.key_window(app.pid, app.window_id) if borrow else nullcontext(False)
    with window as borrowed:
        if or_nothing and not borrowed:
            yield Aim(macos_ffi.AX_ERR_SUCCESS, False, False)
            return
        served_call.check()
        err, wrote = macos_ffi.AX_ERR_SUCCESS, False
        if element is not None:
            err, wrote = focus(app, element)
            if borrowed and err == macos_ffi.AX_ERR_SUCCESS:
                _refuse_password_focus(app)
        yield Aim(err, wrote, borrowed)


def check_keys(app: AppRef) -> None:
    """Raise, for nothing to be sent, unless the window of the call has *app*'s keys.

    Asked once the caller knows whether the focus was written, so that a refusal names it.
    """
    if not other_space_macos.has_keys(app):
        raise ComputerUseError(ERR_KEYS_ELSEWHERE.format(app=app.name))


def _until(app: AppRef, ends: float) -> "Callable[[], str]":
    """What ``macos_ffi.post_text`` asks before each character: why not to send it, or ``""``.

    The time on both sides of the read of the window, which can wait.
    """

    def why() -> str:
        if time.monotonic() < ends and not other_space_macos.has_keys(app):
            return _KEYS_NOT_CONFIRMED
        return "the time of this call was used up" if time.monotonic() >= ends else ""

    return why


def type_unaddressed(app: AppRef, text: str) -> None:
    """Type *text* where *app* has its focus, for a call that names no element."""
    macos_ffi.typable(text)
    check_keys(app)
    ends = time.monotonic() + TYPING_BUDGET_SECS
    macos_ffi.post_text(app.pid, text, why_stop=_until(app, ends))


def type_into(
    app: AppRef, text: str, seen: "Look | None", borrowed: bool, *, soft_breaks: bool = False
) -> "tuple[int, str]":
    """Type *text* where *app*'s focus is: how many characters went out, and a note or ``""``.

    *seen* is what :func:`look` answered for the element that has the focus, ``None`` for
    one that is not native, and *borrowed* what :func:`aimed` did.
    """
    macos_ffi.typable(text)
    check_keys(app)
    if borrowed and seen is not None:
        return _type_in_parts(app, text, seen, soft_breaks)
    ends = time.monotonic() + TYPING_BUDGET_SECS
    post = partial(
        macos_ffi.post_text,
        app.pid,
        total=len(text),
        why_stop=_until(app, ends),
        soft_breaks=soft_breaks,
    )
    if seen is None or seen.before is None:
        post(text)
        return len(text), ""
    before, had, sent = seen.before, None, 0
    if seen.field is not None:
        before = seen.read(text) or before
        at_caret = macos_ffi.ax_range_length(seen.field, AX_SELECTED_TEXT_RANGE) == 0
        # The text replaces a selection, which can hold the same text itself.
        had = before.alike if at_caret else 0
        if at_caret and text.startswith("\n"):
            sent, goes_on = _break_first(app, seen, post)
            if text[sent:] and not goes_on:
                return sent, NOTE_REST_MOVED.format(next=sent + 1)
    if text[sent:]:
        with _counted(sent, len(text)):
            post(text[sent:], done=sent)
    now = _once_shown(seen, text, before, had, ends)
    if _same(now, before):
        return len(text), NOTE_NOTHING_CHANGED.format(app=app.name)
    if apps_macos.is_frontmost(app.pid) is not True or _lacks(now, had):
        return len(text), NOTE_NOT_VERIFIED  # an app that is not in front may have lost a part
    return len(text), ""


@contextmanager
def _counted(sent: int, total: int) -> "Iterator[None]":
    """Have a refusal that comes before the first key say that *sent* characters went out already."""
    try:
        yield
    except macos_ffi.TextCutShort:
        raise  # it counts in the whole text itself
    except ComputerUseError as stop:
        if not sent:
            raise
        raise ComputerUseError(_ERR_ENDED.format(refusal=stop, sent=sent, total=total)) from stop


def _break_first(app: AppRef, seen: Look, post: "Callable[[str], None]") -> "tuple[int, bool]":
    """Send the line break a text begins with by itself: 1 once it is sent, and 0 for it to be sent
    with the text. And whether more may be sent: not when another field is seen to have the focus,
    nor when something is selected by then, which the text would replace. An app that does not say
    where its focus is gets the text as it is, without a second break.

    A suggestion that is open for the word before the caret uses up the first Return after the
    caret was moved, whatever key or character it comes as (TextEdit, measured: "one", Command
    and Down, a break and "two" became "Onetwo"). The next one goes in. Only a text that changed
    and has no break more shows that. One that did not change can be late, and one that is empty
    or lost the focus took the break as Return: no second one is sent there.
    """
    before = seen.read("\n")
    if before is None or not before.length:
        return 0, True
    if not snapshot_macos.holds_focus(app, seen.field):
        return 0, not _focus_elsewhere(app, seen.field)
    post("\n")
    now = effect.reread(
        lambda: seen.read("\n"), lambda read: read is None or read.alike > before.alike
    )
    # The focus last: the look at the selection can wait, and a person can click meanwhile.
    if _selects(seen.field) or _focus_elsewhere(app, seen.field):
        return 1, False
    if now is None or not now.length or now.alike > before.alike or _same(now, before):
        return 1, True
    return 0 if snapshot_macos.holds_focus(app, seen.field) else 1, True


def _focus_elsewhere(app: AppRef, field: object) -> bool:
    """Is *app*'s focus seen on an element that is not *field*, not in it and not around it?

    An app that does not say, or not in time, is no sign of that: some have their focus on a
    part of the field, or name none.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        with snapshot_macos._focused_element(app_elem) as focused:
            return (
                focused is not None
                and not macos_ffi.same_element(focused, field)
                and _inside(focused, field) is False
                and _inside(field, focused) is False
            )


def _inside(element: object, other: object) -> "bool | None":
    """Is *element* somewhere in *other*? ``None`` when the walk up did not get to a window."""
    owned: list[object] = []
    try:
        while len(owned) < set_value_macos.SURFACE_HOPS:
            at = owned[-1] if owned else element
            above = macos_ffi.ax_parent(at)
            if above is None:
                return False if macos_ffi.ax_str(at, AX_ROLE) in _TOP_ROLES else None
            owned.append(above)
            if macos_ffi.same_element(above, other):
                return True
        return None
    finally:
        macos_ffi.release_all(owned)


def _selects(field: object) -> bool:
    """Is some text of *field* selected, and still a moment later? An app can select a word for a
    moment while it corrects it. One that does not say has none."""
    if not macos_ffi.ax_range_length(field, AX_SELECTED_TEXT_RANGE):
        return False
    time.sleep(effect.REREAD_INTERVAL_SECS)
    return bool(macos_ffi.ax_range_length(field, AX_SELECTED_TEXT_RANGE))


def _once_shown(
    seen: Look, text: str, before: Reading, had: "int | None", ends: float
) -> "Reading | None":
    """The reading once a field shows *text*, once it changes no more or does not answer, or once
    the time of the call *ends*. Without a value of its own, once anything changed."""
    now: "Reading | None" = before
    ends = min(ends, time.monotonic() + _needs(text))
    while True:
        last = now
        now = effect.reread(
            lambda: seen.read(text), lambda read: not _same(read, last), soon=not seen.finds
        )
        if now in (None, _GONE) or _same(now, last) or not _lacks(now, had):
            return now
        if time.monotonic() >= ends:
            return now


def _lacks(now: "Reading | None", had: "int | None") -> bool:
    """Is *now* a field not seen to have the typed text? *had*: how often it stood there before,
    and ``None`` for an element that is not read by its own value."""
    return had is not None and (now is None or now.alike <= had)


def _type_in_parts(
    app: AppRef, text: str, seen: Look, soft_breaks: bool = False
) -> "tuple[int, str]":
    """:func:`type_into` inside a borrow, which must last until the app has the text.

    Each part is waited for before the next, so that the typing ends between two parts,
    with a count: on a Stop, when the time of the call is used up, and when the keys would
    go to another place than the first ones did.
    """
    if _needs(parts(text)[0]) + UNREST_WAIT_SECS > TYPING_BUDGET_SECS:
        raise ComputerUseError(_ERR_ONE_PIECE)
    held: list[object] = []
    try:
        if not _hold_focused(app, held):
            raise ComputerUseError(_ERR_FOCUS_UNKNOWN.format(app=app.name))
        return _send_parts(app, text, seen, held, soft_breaks)
    finally:
        if held:
            macos_ffi.release_all(held)


def _send_parts(
    app: AppRef, text: str, seen: Look, held: "list[object]", soft_breaks: bool
) -> "tuple[int, str]":
    ends, total, sent = time.monotonic() + TYPING_BUDGET_SECS, len(text), 0
    whole, exact, changed, before, rest, last = True, True, False, seen.before, "", ""
    for part in parts(text):
        if sent:
            before = seen.read(part)
            if before is _GONE or _moved_on(app, held, last):
                rest = NOTE_REST_MOVED
            elif time.monotonic() + _needs(part) + UNREST_WAIT_SECS > ends:
                rest = NOTE_REST_TIME
            if rest:
                break
        spot = _spot(seen.field, before)
        try:
            with _counted(sent, total):
                served_call.check()
                macos_ffi.post_text(
                    app.pid,
                    part,
                    done=sent,
                    total=total,
                    why_stop=_until(app, ends),
                    soft_breaks=soft_breaks,
                )
        except macos_ffi.TextCutShort as cut_short:
            if not sent + cut_short.sent:
                raise
            # Its count is of what was sent, and that must arrive too.
            _await_taken(seen, before, part[: cut_short.sent], spot)
            raise ComputerUseError(f"{cut_short} {_READ_FIRST}") from cut_short
        sent, last = sent + len(part), part
        after, took_all = _await_taken(seen, before, part, spot)
        whole = whole and took_all
        exact = exact and _once_more(after, before)
        changed = changed or after is None or not _same(after, before)
    if whole:
        note = "" if exact else NOTE_OTHER_LETTERS
    else:
        note = NOTE_NOT_VERIFIED if changed else NOTE_NOTHING_CHANGED.format(app=app.name)
    return sent, note + rest.format(next=sent + 1)


def _spot(field: "object | None", before: "Reading | None") -> "_Spot | None":
    """Where the next text goes into *field*, which read *before*. ``None`` for a field that does
    not say where its caret is, and for an element without a text of its own."""
    if field is None or before is None:
        return None
    with macos_ffi.ax_read_scope():  # of its own, as in :func:`_read_own`
        chosen = macos_ffi.ax_range(field, AX_SELECTED_TEXT_RANGE)
    return None if chosen is None else _Spot(chosen[0], before.length - chosen[1])


def _needs(part: str) -> float:
    """How long the app gets for *part* when it cannot be seen to have arrived."""
    return LEAST_WAIT_SECS + len(part) * LEAST_WAIT_PER_CHAR_SECS


def _hold_focused(app: AppRef, held: "list[object]", typed: str = "") -> bool:
    """Add what has *app*'s focus to *held*, for *typed* only when it shows that text."""
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        with snapshot_macos._focused_element(app_elem) as focused:
            if focused is None:
                return False
            if typed:
                role, subrole = (macos_ffi.ax_str(focused, n) for n in (AX_ROLE, AX_SUBROLE))
                if not role or snapshot_macos._is_secure(role, subrole):
                    return False  # a password field can show its text for a moment
                own = _read_own(focused, typed)
                if own is None or not own.shown:
                    return False
            held.append(macos_ffi.retain(focused))
            return True


def _moved_on(app: AppRef, held: "list[object]", typed: str) -> bool:
    """Would more keys go elsewhere: to another window, another element than the one that took
    *typed*, or an app that the person has brought to the front meanwhile and works in?

    *held* ends with the element that had the focus last. An app can move the focus by
    itself at the first key, as Excel does from the sheet to the editor in a cell. That
    editor shows what was typed, and any other field does not.
    """
    if apps_macos.is_frontmost(app.pid) is not False:
        return True
    if not other_space_macos.has_keys(app):
        return True
    if held and snapshot_macos.holds_focus(app, held[-1]):
        return False
    return not _hold_focused(app, held, typed)


def _same(a: "Reading | None", b: "Reading | None") -> bool:
    """Do two readings hold the same text, whatever was looked for in them?"""
    return a is not None and b is not None and a.mark == b.mark


def is_native(element: object) -> bool:
    """Is *element* known to be the app's own, and no part of a web page?

    Asked once for each keyboard call. One whose surface cannot be told takes the plain
    route, as a web page does.
    """
    return surface(element) in (SURFACE_NATIVE, SURFACE_DOCUMENT)


def surface(element: object) -> "str | None":
    """The ``SURFACE_*`` that *element* sits on, or ``None`` when it cannot be told in time."""
    return set_value_macos.surface_of(element, time.monotonic() + _SURFACE_WAIT_SECS)


def focus(app: AppRef, element: object) -> "tuple[int, bool]":
    """Give *element* the app's focus unless it holds it: the ``AXError``, and if it was written.

    A second ``AXFocused`` write is not harmless: Excel's name box keeps its focus in a
    field inside it, and the write took it out again, so the Return after a cell name was
    lost. A password field inside *element* never counts as holding it.
    """
    if snapshot_macos.holds_focus(app, element):
        return macos_ffi.AX_ERR_SUCCESS, False
    served_call.check_over()  # that read waits for the app, and a Stop can fall into it
    err = macos_ffi.ax_set_true(element, AX_FOCUSED)
    if err == macos_ffi.AX_ERR_SUCCESS and structured.guarded():
        # A web page says yes first and moves its focus a moment later, and the first character
        # of a fast run is not typed before that (:func:`structured.may_type`).
        _took_focus(app, element)
    return err, True


def _took_focus(app: AppRef, element: object) -> bool:
    """Whether *element* has the focus it was just given, looked at again for a short time."""
    # Bounded, also for an app that stops answering: other calls wait for the keyboard's turn.
    with macos_ffi.ax_read_scope(time.monotonic() + set_value_macos.READBACK_BUDGET_SECS):
        return effect.reread(lambda: snapshot_macos.holds_focus(app, element), bool)


def click(app: AppRef, rec: ElementRec, element: object) -> "DriverResult | None":
    """A click in the text field *element*, which takes no press: it gets the app's focus, and
    no action is sent. A password field is refused, as it is for typing. ``None`` for one that
    cannot have the focus, as text in a row that is not edited now."""
    label = app.bundle_id or app.name
    if rec.secure:
        kind = rec.subrole or rec.role
        refused = REFUSAL_SECURE_TARGET.format(index=rec.index, app=label, subrole=kind)
        return DriverResult(ok=False, text=refused)
    if snapshot_macos.holds_focus(app, element):
        text = f"element {rec.index} has the focus already"
        same = EffectFact(READBACK_UNCHANGED, same_handle=True)
        return DriverResult(ok=True, text=text, app=app, effect=same)
    if macos_ffi.ax_settable_opt(element, AX_FOCUSED) is False:
        return None
    # Read before the write: the person can change apps while the focus is read back.
    front = apps_macos.is_frontmost(app.pid)
    served_call.check()
    err, timed_out = macos_ffi.ax_set_true_bounded(element, AX_FOCUSED)
    if err != macos_ffi.AX_ERR_SUCCESS and not timed_out:
        text = ERR_FIELD_NOT_FOCUSED.format(index=rec.index, app=label, code=err)
        return DriverResult(ok=False, text=text)
    held = not timed_out and _took_focus(app, element)
    did = f"focused element {rec.index}" if held else f"asked element {rec.index} to take the focus"
    read = EffectFact(READBACK_MATCHED if held else READBACK_INCONCLUSIVE, same_handle=True)
    return DriverResult(
        ok=True,
        text=f"{did} (a text field takes the focus rather than a press)",
        app=app,
        effect=effect.TIMED_OUT if timed_out else read,
        took_focus=front if held or front is False else None,
    )


def borrows(key: str, flags: int) -> bool:
    """Is *key* one :func:`press` borrows the window for: no character, and no Command?

    A Command chord goes to the menu bar of the app in front, which ``macos_driver``
    decides before anything is sent.
    """
    return not flags & keymap.FLAG_COMMAND and keymap.key_character(key) is None


def press(app: AppRef, keycode: int, flags: int, key: str, borrowed: bool) -> None:
    """Post one key where *app*'s focus is, and keep a borrowed window until it is taken."""
    # Whether it may can wait for the app, in which another window can take the keys meanwhile.
    served_call.check()
    check_keys(app)
    served_call.check_over()
    macos_ffi.post_key(app.pid, keycode, flags, name=key)
    if borrowed:
        time.sleep(KEY_WAIT_SECS)


def _await_taken(
    seen: Look, before: "Reading | None", part: str, spot: "_Spot | None"
) -> "tuple[Reading | None, bool]":
    """Wait until the app has *part*: the last reading, and whether all of it was seen.

    Two readings in a row in which it arrived at *spot* end the wait. An editor that closes a
    bracket or indents a line by itself shows a text before it has the last key, but its caret
    is not behind that text yet, or something is there that nobody typed.

    Where that is not seen, seen means that the part stands there once more than *before*, in
    the capitals and the quotes that the app gives it, that the reading grew by all of its
    characters, and that it then stood still for :data:`QUIET_SECS`. Anything else is no proof,
    however still: the wait ends after the time the part needs, and says so.
    """
    read = seen.read if spot is None else partial(_read_own, seen.field, spot=spot)
    last, after, started = before, None, time.monotonic()
    changed_at, arrived, size = started, False, _size(part)
    while True:
        now, at = read(part), time.monotonic()
        if now is _GONE:
            return _GONE, False
        once, arrived = arrived, now is not None and now.arrived is not None
        if once and arrived:
            if seen.finds:
                served_call.note_sent()  # what it finds has its time from here on
            return now, True
        whole = (
            now is not None
            and before is not None
            and (now.alike > before.alike or _once_more(now, before))
            and now.length - before.length >= size
        )
        if now is not None:
            after = now
        if now is None or not _same(now, last):
            last, changed_at = now or last, at  # a read that timed out is no sign of rest
        rested = at - changed_at >= QUIET_SECS
        if rested and (whole or at - started >= _needs(part)):
            return after, whole
        if at - started >= _needs(part) + UNREST_WAIT_SECS:
            return after, False
        time.sleep(_POLL_SECS)


def _once_more(now: "Reading | None", before: "Reading | None") -> bool:
    """Does the typed text stand in *now* once more than in *before*, letter by letter?"""
    if now is not None and now.arrived is not None:
        return now.arrived
    return now is not None and before is not None and now.shown > before.shown


def await_found(borrowed: bool) -> None:
    """Leave the app of a :data:`SEARCH_FIELD` the time to find something.

    The list follows the text, often in two steps: first that the app is looking, or no row at
    all. Nothing tells that from what was found. So a *borrowed* window, which goes back once it
    has the text, is left alone for :data:`QUIET_SECS` from then on. The pause after an act comes
    on top, in front too.
    """
    if borrowed:
        ends = (served_call.sent_at() or time.monotonic()) + QUIET_SECS
        time.sleep(max(0.0, ends - time.monotonic()))
    served_call.note_sent()


def plain_text(text: str) -> str:
    """*text* without what an app changes in it by itself: TextEdit makes a capital of the
    first letter of a sentence, and a curly quote of a straight one. Two letters for one, as
    "ss" for a sharp s, are another spelling."""
    return text.replace("\r\n", "\n").translate(_OTHER_SIGNS).lower()


def _units(text: str) -> bytes:
    """*text* as UTF-16, in which an app counts its caret."""
    return text.encode("utf-16-le", "surrogatepass")


def _size(text: str) -> int:
    return len(_units(text)) // 2


def _measure(parts: "Iterable[str]", typed: str) -> Reading:
    """The :class:`Reading` of *parts*, with *typed* looked for in them."""
    mark, length, shown, alike = hashlib.blake2b(digest_size=16), 0, 0, 0
    plain = plain_text(typed)
    for part in parts:
        mark.update(f"{len(part)}:{part}".encode("utf-8", "surrogatepass"))
        length += _size(part)
        if typed:
            shown += part.count(typed)
            alike += plain_text(part).count(plain)
    return Reading(mark.digest(), length, shown, alike)


def _at_spot(text: str, typed: str, spot: _Spot) -> "bool | None":
    """Is *typed* all that came into *text*, at *spot*? Letter by letter, or ``False`` for in
    other capitals or quotes, and ``None`` when it is not."""
    units, size = _units(text), len(_units(typed))
    there = units[2 * spot.at : 2 * spot.at + size].decode("utf-16-le", "surrogatepass")
    if len(units) != 2 * spot.stays + size or plain_text(there) != plain_text(typed):
        return None
    return there == typed


def _read_own(element: object, typed: str, spot: "_Spot | None" = None) -> "Reading | None":
    """*element*'s value when it is text, the empty text included. With a *spot* the reading
    says whether *typed* arrived there.

    ``None`` when it did not answer in time, and :data:`_GONE` for any other answer.
    """
    # A scope of its own: after one read that timed out, the caller's reads nothing more.
    with (
        macos_ffi.ax_read_scope() as scope,
        macos_ffi.ax_owned_attr(element, AX_VALUE) as (raw, err),
    ):
        if scope.timed_out:
            return None
        if err == macos_ffi.AX_ERR_NO_VALUE:
            role = macos_ffi.ax_str(element, AX_ROLE)
            if scope.timed_out:
                return None
            if role in AX_TEXT_ROLES:
                return _measure(("",), typed)  # how some fields say that they are empty
        if err != macos_ffi.AX_ERR_SUCCESS or not macos_ffi.cf_is(raw, macos_ffi.type_ids().string):
            return _GONE
        text = macos_ffi.cf_string_value(raw)
        read = _measure((text,), typed)
        if spot is not None and (arrived := _at_spot(text, typed, spot)) is not None:
            behind = (spot.at + _size(typed), 0)
            if macos_ffi.ax_range(element, AX_SELECTED_TEXT_RANGE) == behind:
                read = read._replace(arrived=arrived)
        return read


def _read_window(app: AppRef, budget: "SnapshotRequest | None", typed: str) -> "Reading | None":
    """All a walk of *app*'s window reads as text, to compare two moments of it.

    ``None`` when the app stopped answering or was too slow part way: two such readings
    differ for a reason that is no change of the window. :data:`_GONE` when there is no
    such window.
    """
    req = replace(budget or SnapshotRequest(), want_image=False)
    with macos_ffi.ax_read_scope() as scope, macos_ffi.ax_application(app.pid) as app_elem:
        window, _err = snapshot_macos._frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title, exact=bool(app.named)
        )
        if window is None:
            return None if scope.timed_out else _GONE
        try:
            records, stats, _element = snapshot_macos._walk(window, req)
        finally:
            macos_ffi.release_all([window])
        if scope.timed_out or stats.time_truncated:
            return None
        return _measure((part for r in records for part in (r.title, r.value)), typed)


#: What an app answers for a subrole that is not there.
_NO_SUBROLE: Final = (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED)


def _refuse_password_focus(app: AppRef) -> None:
    """Refuse when *app*'s own focus is in a password field, or it does not say where it is.

    An app can hand the focus it was given on to another field, and only the element the
    model named was checked for a password field.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        with macos_ffi.ax_owned_attr(app_elem, AX_FOCUSED_UI_ELEMENT) as (focused, err):
            if err != macos_ffi.AX_ERR_SUCCESS or not macos_ffi.cf_is(
                focused, macos_ffi.type_ids().ax_element
            ):
                raise ComputerUseError(_ERR_FOCUS_UNKNOWN.format(app=app.name))
            macos_ffi.ax_bound(focused)
            role = macos_ffi.ax_str(focused, AX_ROLE)
            with macos_ffi.ax_owned_attr(focused, AX_SUBROLE) as (raw, read_err):
                subrole = macos_ffi.cf_string_value(raw) if raw else ""
            if not role or read_err not in (macos_ffi.AX_ERR_SUCCESS, *_NO_SUBROLE):
                raise ComputerUseError(_ERR_FOCUS_UNKNOWN.format(app=app.name))
            if snapshot_macos._is_secure(role, subrole):
                raise ComputerUseError(_ERR_PASSWORD_FOCUS.format(app=app.name))


__all__ = [
    "ERR_FIELD_NOT_FOCUSED",
    "ERR_KEYS_ELSEWHERE",
    "KEY_WAIT_SECS",
    "NOTE_NOTHING_CHANGED",
    "NOTE_NOT_VERIFIED",
    "NOTE_REST_MOVED",
    "NOTE_REST_TIME",
    "PART_CHARS",
    "QUIET_SECS",
    "TURN",
    "TYPING_BUDGET_SECS",
    "Aim",
    "Look",
    "Reading",
    "aimed",
    "await_found",
    "borrows",
    "check_keys",
    "click",
    "focus",
    "in_turn",
    "is_native",
    "look",
    "parts",
    "press",
    "surface",
    "type_unaddressed",
    "type_into",
]
