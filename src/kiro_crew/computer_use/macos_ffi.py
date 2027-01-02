"""The macOS native layer: its import path, and its CoreGraphics event synthesis.

Everything native lives here: CoreFoundation memory discipline, the
Accessibility (AX) attribute/action calls, CoreGraphics window enumeration and
event synthesis, and the in-process ImageIO encode, across this module and its
owners: the framework binding in :mod:`~kiro_crew.computer_use.macos_ffi_bind`, the
CoreFoundation helpers in :mod:`~kiro_crew.computer_use.macos_ffi_cf`, the AX calls in
:mod:`~kiro_crew.computer_use.macos_ffi_ax`, the request for several attributes at once in
:mod:`~kiro_crew.computer_use.macos_ffi_batch`, window enumeration and capture in
:mod:`~kiro_crew.computer_use.macos_ffi_window`, and the event synthesis below. Every
other computer-use module talks to macOS through these helpers, read and patched as
``macos_ffi.<name>`` (see :mod:`kiro_crew._facade_mirror`), so the FFI hazards are audited
in one module family instead of scattered across the five modules that use them.

``import ctypes`` is a top-level import statement (AUTOSDE ``top-level-imports``
is about statements, not about *loading* a library), but **no ``CDLL`` or
``find_library`` runs at module scope**. The frameworks load inside
:func:`_frameworks`, cached in a module global, and raise
:class:`ComputerUseUnsupported` off macOS — so this family imports cleanly on the
Linux and Windows CI shards and a test can exercise the binding logic with a fake
``CDLL``.

Six hazards this family exists to contain. Each was reproduced live on a real Mac
(darwin-arm64, Darwin 25.5.0); the failure mode of the first three is a **process
abort**, not a Python exception, so none of them can be handled by a caller.

1. **A missing ``argtypes`` truncates a 64-bit pointer to 32 bits and
   SEGFAULTS.** One omitted ``argtypes`` produced a real ``EXIT=139``. Hence the
   declarative :data:`_FN_SPECS` table and a single bind pass: no function in
   this family can be reached un-bound, and :func:`_bind` RAISES on
   ``argtypes=None`` rather than accepting the ctypes default.
2. **``CFArrayGetValueAtIndex`` past the end raises an UNCATCHABLE ObjC
   ``NSRangeException``** — verified ``EXIT=134``, ``libc++abi: terminating``, on
   an empty ``CFArray``. ctypes cannot translate an ObjC exception into a Python
   one, so every array read goes through :func:`cf_array_items`, which reads the
   count FIRST and never indexes out of range.
3. **``CGEventCreateScrollWheelEvent`` is VARIADIC and ctypes marshals its
   variadic tail incorrectly on arm64.** Asking for ``(axis1=-3, axis2=0)``
   through the 5-argument form produced ``axis2=30416`` — garbage that would
   scroll a live window sideways by an arbitrary amount. Only the fixed
   (``wheelCount=1``) prototype is declared, and the second axis is set
   afterwards through the non-variadic
   ``CGEventSetIntegerValueField`` (verified exact for every input).
4. **``kCFTypeDictionaryKeyCallBacks`` is a STRUCT, not a pointer.**
   ``c_void_p.in_dll(...).value`` reads its first word — ``None`` — and passing
   that means "no callbacks", i.e. CF neither retains nor releases the dictionary
   contents. :func:`_cf_type_dict` passes ``ctypes.addressof`` instead.
5. **A synthesized key event inherits the user's LIVE modifier state.** Typing
   ``abc`` produced ``' I Abc'`` until the events were built from a *private*
   event source with flags set EXPLICITLY on every event. See :func:`post_key`.
6. **A CFString leak is a real RSS bug.** One tree walk creates thousands of
   them, so :func:`cf_string` is a context manager that always ``CFRelease``s.
7. **``CGEventCreateMouseEvent`` takes a ``CGPoint`` BY VALUE**, and there is no
   generic "mouse down" event type — the type is PER-BUTTON. Passing two bare
   doubles mis-marshals the call under the AArch64 convention, and posting a
   right-click as ``kCGEventLeftMouseDown`` with ``button=1`` is delivered as a
   LEFT click. Both are handled by :data:`MOUSE_EVENT_TYPES` +
   :func:`_mouse_event`. A multi-click is one down/up pair per click, and the
   Nth pair carries ``kCGMouseEventClickState`` N (:func:`_click_plan`), which is
   where AppKit reads ``NSEvent.clickCount`` from.

**One deliberate exception to the "``CGEventPostToPid`` only" rule.**
``CGEventPost`` (the global HID tap) and ``CGWarpMouseCursorPosition`` are bound
and are called from :func:`post_mouse_global` / :func:`post_mouse_drag_global`
and nowhere else. Those are the ``click_method: "global"`` path, which
deliberately takes over the operator's physical mouse and is therefore reachable
only when the model NAMED that method — ``auto`` never resolves onto it, and the
resolution happens upstream at the dispatch chokepoint. A test pins the call-site
count, so a stray global post anywhere else in the family fails CI. Each event
those two post goes out through :class:`.hid_witness.Gesture`, which tells the
desktop agent's hold just before and just after, so the hold counts as the
gateway's own only the events it posted (:mod:`.hid_witness`).

Every AX read is also type-checked with ``CFGetTypeID`` *before* the value is
used: AX attributes are polymorphic and a wrong-type read is another segfault
rather than an exception.
"""

from __future__ import annotations

import importlib as _importlib
import sys as _sys
import time
from contextlib import contextmanager
from ctypes import Array, c_bool, c_int32, c_int64, c_long, c_uint16, c_uint32, c_uint64, c_void_p
from typing import TYPE_CHECKING, Callable, Iterator, Sequence, TypeVar

from kiro_crew import platform_compat  # noqa: F401
from kiro_crew import _facade_mirror
from kiro_crew.computer_use import backend, hid_witness
from kiro_crew.computer_use import keymap as _keymap
from kiro_crew.computer_use.macos_ffi_bind import (
    CLICK_PAIR_DELAY_SECS,
    DRAG_STEP_DELAY_SECS,
    DRAG_STEPS,
    INPUT_SOURCE_STATES,
    K_CG_EVENT_SOURCE_STATE_COMBINED_SESSION,
    K_CG_HID_EVENT_TAP,
    K_CG_MOUSE_EVENT_CLICK_STATE,
    K_CG_SCROLL_DELTA_AXIS_1,
    K_CG_SCROLL_DELTA_AXIS_2,
    K_CG_SCROLL_EVENT_UNIT_LINE,
    MOUSE_EVENT_TYPES,
    CGPoint,
    Libs,
    _frameworks,
    event_source,
    logger,
)
from kiro_crew.computer_use.types import (  # noqa: F401
    AX_PARENT,
    AX_POSITION,
    AX_SIZE,
    ERR_PARTLY_SENT,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    SCREENSHOT_DIR_NAME,
    ComputerUseError,
    ComputerUseUnsupported,
    PartialPointerGesture,
)

_S = TypeVar("_S")

#: The flags a key-up leaves off: Command matters only on the key-down, where an app
#: matches its key commands (see :func:`post_key`).
_KEY_UP_CLEARED_FLAGS = _keymap.FLAG_COMMAND

#: Every event of a gesture is built before the first one is posted, so this refusal
#: means no input event reached the app and the pointer did not move.
_ERR_NOT_BUILT = (
    "macOS could not create the input events for this {gesture}, so nothing was sent. "
    "It is safe to try again."
)
#: The caller took its permission back between two characters: whole ones only went out.
_ERR_TEXT_STOPPED = "typing was stopped after {typed} of {total} character(s)"
_ERR_TEXT_REFUSED = "{refusal} {typed} of {total} character(s) had been typed"
_ERR_TEXT_ENDED = "typing ended after {typed} of {total} character(s): {why}"
#: Each typed character is its own gesture. The ones before it went out whole, and it
#: was not sent at all, so the model can type exactly the rest.
_ERR_TEXT_CUT_SHORT = (
    "macOS could not create the key events for character {index} of {total}, so typing "
    "stopped after {typed} character(s). Type only the rest."
)
#: The same boundary when posting a character's key-down raised: that key-down was
#: never posted, so nothing of the character reached the app.
_ERR_TEXT_NOT_SENT = (
    "the key events for character {index} of {total} could not be sent ({detail}), so "
    "typing stopped after {typed} character(s). Type only the rest."
)
#: A character's key-down went out and its key-up did not. The app inserts text on
#: the key-down, so that character may have been typed. No "press and release it"
#: here: every typed character is built on keycode 0, the A key, and pressing that
#: would type into whatever window the user has focused.
_ERR_TEXT_KEY_HELD = (
    "typing stopped after {typed} of {total} character(s), and character {index} may "
    "have been typed as well: its key-up could not be posted ({detail}), so the app "
    "may still see that key held. Read the field to see whether character {index} "
    "landed, then type only the rest."
)
#: Posting a release to one app raised while its press was out, so that app may still
#: see the control held. Only that app got the press. No "press and release it" here:
#: the user's own press goes to the app they are using, where a chord such as cmd+w
#: acts, and the model's would send the whole gesture again.
_ERR_RELEASE_NOT_POSTED = (
    "the app may still see the {control} held: its release could not be posted "
    "({detail}). The {gesture} may have landed. Only this app received the press, so "
    "the user's own mouse and keyboard are not held."
)
#: The same on the system-wide tap (a ``global`` gesture): the user's own button may be
#: held, and every move of their hand drags until they press and release it.
_ERR_GLOBAL_RELEASE_NOT_POSTED = (
    "the {control} may still be held: its release could not be posted ({detail}). "
    "The {gesture} may have landed. Press and release it to clear it."
)


class _ReleaseNotPosted(ComputerUseError):
    """A gesture's release raised while its press was out. *detail* names the error.

    Its own type so a caller with a more specific reason (typing, which knows how many
    characters went out, or a ``global`` gesture, whose press reached the user's own
    button) can replace the generic one.
    """

    def __init__(self, *, control: str, gesture: str, detail: str) -> None:
        super().__init__(
            _ERR_RELEASE_NOT_POSTED.format(control=control, gesture=gesture, detail=detail)
        )
        self.control = control
        self.gesture = gesture
        self.detail = detail


#: Every button's down and up event types, for what a mouse plan step does to the
#: button the gesture holds (:func:`_mouse_presses`).
_MOUSE_DOWN_TYPES = frozenset(codes[1] for codes in MOUSE_EVENT_TYPES.values())
_MOUSE_UP_TYPES = frozenset(codes[2] for codes in MOUSE_EVENT_TYPES.values())


def _mouse_presses(event_type: int) -> "bool | None":
    """``True`` for a down, ``False`` for an up, ``None`` for a move or a drag step."""
    if event_type in _MOUSE_DOWN_TYPES:
        return True
    if event_type in _MOUSE_UP_TYPES:
        return False
    return None


def _key_presses(is_down: bool) -> bool:
    """A key plan's step is its ``is_down`` flag: a down presses, an up releases."""
    return is_down


@contextmanager
def _built(
    libs: Libs,
    plan: "Sequence[_S]",
    build: "Callable[[_S], c_void_p | None]",
    refusal: str,
) -> "Iterator[list[tuple[_S, c_void_p]]]":
    """Build every event of one gesture before any is posted, and release them after.

    A down posted before its up exists is a button left held when the up comes back
    NULL. On the ``global`` path that is the operator's own mouse, and every move of
    their hand becomes a drag. So the whole *plan* is built first, and one NULL raises
    *refusal* while nothing has been sent. Building early does not change when an app
    sees an event: ``CGEventGetTimestamp`` reads 0 on a freshly built one.

    Yields each plan step paired with its event, for :func:`_post_built`.
    """
    built: "list[tuple[_S, c_void_p]]" = []
    try:
        for step in plan:
            event = build(step)
            if event is None:
                raise ComputerUseError(refusal)
            built.append((step, event))
        yield built
    finally:
        for _step, event in built:
            libs.cf.CFRelease(event)


def _post_built(
    built: "Sequence[tuple[_S, c_void_p]]",
    deliver: "Callable[[_S, c_void_p], None]",
    *,
    presses: "Callable[[_S], bool | None]",
    pause: "float | Callable[[_S], float]",
    control: str,
    gesture: str,
) -> None:
    """Post *built* in order, pausing after each event, and never leave a press held.

    The last event of every plan is a release. A gesture that runs to the end posts it
    like any other event. One that stops part way posts it from the ``finally`` only
    while a press is out, so whatever stops a gesture, a posted press is not left held.
    *presses* says what each step does to the held control: ``True`` presses it,
    ``False`` releases it and ``None`` (a move, a drag step) leaves it as it is. So a
    multi-click stopped right after an up, or a gesture whose first event never went
    out, posts no lone release.

    An event counts as sent once *deliver* returns. Every *deliver* raises only before
    its event is posted: a post's ctypes argument check runs before the C call, and the
    ``global`` drag's warp runs before its post. *pause* is seconds, or a function of
    the step. A release that cannot be posted while its press is out raises
    :class:`_ReleaseNotPosted`, whose reason names the held *control*.

    Right before each press a call that has the question is asked whether it may still go to its
    point (``served_call.ServedCall.press``): a no stops the gesture there, with no press out.

    What stops a gesture with nothing sent is raised as it is. Once an event went out it is
    a :class:`PartialPointerGesture`, which says so, whatever stopped the gesture.
    """
    from kiro_crew.computer_use import served_call

    *body, (last_step, last_event) = built
    asked = served_call.current().press
    held = False
    finished = False
    try:
        for step, event in body:
            try:
                if asked and presses(step) and (why := asked()):
                    raise ComputerUseError(why)
                deliver(step, event)
            except Exception as exc:
                if event is body[0][1]:
                    raise
                why = backend.failure_words(gesture, exc).rstrip(".")
                text = ERR_PARTLY_SENT.format(why=why, gesture=gesture)
                raise PartialPointerGesture(text, pointer_moved=False) from exc
            pressed = presses(step)
            if pressed is not None:
                held = pressed
            _pause_after(pause, step)
        finished = True
    finally:
        if finished or held:
            try:
                deliver(last_step, last_event)
            except Exception as exc:
                if not held:
                    raise
                logger.warning("computer-use %s release was not posted", gesture, exc_info=True)
                raise _ReleaseNotPosted(
                    control=control, gesture=gesture, detail=type(exc).__name__
                ) from exc
    served_call.note_sent()
    _pause_after(pause, last_step)


def _post_moving(
    built: "Sequence[tuple[_S, c_void_p]]",
    deliver: "Callable[[_S, c_void_p], None]",
    *,
    presses: "Callable[[_S], bool | None]",
    pause: float,
    control: str,
    gesture: str,
) -> None:
    """:func:`_post_built` for a gesture that moves the operator's real pointer.

    What :func:`_post_built` raises once an event went out comes after the warp, so the
    pointer has moved. It is raised as a :class:`PartialPointerGesture` with
    ``pointer_moved`` set, so the service's refusal says so, as a Windows one does.
    Nothing puts the pointer back. For a release not posted the reason asks for the button
    to be pressed and released, because the press reached the user's own mouse, not one app.
    """
    try:
        _post_built(built, deliver, presses=presses, pause=pause, control=control, gesture=gesture)
    except _ReleaseNotPosted as exc:
        reason = _ERR_GLOBAL_RELEASE_NOT_POSTED.format(
            control=exc.control, gesture=exc.gesture, detail=exc.detail
        )
        raise PartialPointerGesture(reason, pointer_moved=True) from exc
    except PartialPointerGesture as exc:
        exc.pointer_moved = True
        raise


def _pause_after(pause: "float | Callable[[_S], float]", step: _S) -> None:
    seconds = pause(step) if callable(pause) else pause
    if seconds:
        time.sleep(seconds)


def _key_event(
    libs: Libs,
    keycode: int,
    is_down: bool,
    flags: int,
    units: "Array[c_uint16] | None" = None,
) -> "c_void_p | None":
    """Create one key event with explicit *flags*, or ``None``. **Caller must ``CFRelease``.**

    *units* is a UTF-16 buffer the event types in place of *keycode*'s character. An
    event whose setter raises is released here, because no caller holds it yet.
    """
    event = c_void_p(
        libs.cg.CGEventCreateKeyboardEvent(event_source(), c_uint16(int(keycode)), c_bool(is_down))
    )
    if not event:
        return None
    try:
        libs.cg.CGEventSetFlags(event, c_uint64(int(flags)))
        if units is not None:
            libs.cg.CGEventKeyboardSetUnicodeString(event, c_long(len(units)), units)
    except BaseException:
        libs.cf.CFRelease(event)
        raise
    return event


def post_key(pid: int, keycode: int, flags: int = 0, *, name: str = "") -> None:
    """Post one key-down/key-up pair for *keycode* to *pid*.

    Three rules, all verified load-bearing and all violated by the obvious
    implementation:

    1. the event source is PRIVATE (:func:`event_source`);
    2. ``CGEventSetFlags`` is called on EVERY event **including when flags is
       0** — that explicit zero is what clears the inherited modifier state, so
       skipping it "because there are no modifiers" reintroduces the bug;
    3. delivery is ``CGEventPostToPid``, never ``CGEventPost``. The latter goes
       to the global event tap, i.e. to whatever window the user is actually
       typing in — a keystroke aimed at a background app would land in their
       editor.
    4. the key-up carries the key-down's flags WITHOUT Command
       (:data:`_KEY_UP_CLEARED_FLAGS`). A Mac Catalyst app that is not in front
       ignores a key-up sent to its pid with Command still set, so UIKit treats
       the key as held and repeats the shortcut until some other key event
       arrives. The down keeps every flag: that is where the shortcut matches.
       The up's flags are still set explicitly, so a Command-only chord's up
       carries an explicit zero, as rule 2 requires.

    Both events are built before the down is posted (:func:`_built`), so a key-up
    that cannot be built refuses the call instead of leaving the key held. *name* is
    the key as the caller asked for it, so a key-up that cannot be posted names the
    key that may be held. Once both are built the call is asked whether it may still act.
    """
    from kiro_crew.computer_use import served_call

    libs = _frameworks()

    def build(is_down: bool) -> "c_void_p | None":
        return _key_event(
            libs, keycode, is_down, flags if is_down else flags & ~_KEY_UP_CLEARED_FLAGS
        )

    with _built(libs, (True, False), build, _ERR_NOT_BUILT.format(gesture="key press")) as built:
        served_call.check_over()
        _post_built(
            built,
            lambda _is_down, event: libs.cg.CGEventPostToPid(int(pid), event),
            presses=_key_presses,
            pause=0.0,
            control=f"key {name!r}" if name else "key",
            gesture="key press",
        )


class TextCutShort(ComputerUseError):
    """Typing that failed part way. ``sent`` is how many characters the app may have."""

    def __init__(self, message: str, sent: int) -> None:
        super().__init__(message)
        self.sent = sent


def typable(text: str) -> list[bytes]:
    """*text* as the units of each character, or a refusal for one that cannot be typed."""
    try:
        return [char.encode("utf-16-le") for char in text]
    except UnicodeEncodeError as exc:
        raise ComputerUseUnsupported(
            f"the text contains a character that cannot be typed ({exc.reason}); "
            "nothing was sent"
        ) from exc


def post_text(
    pid: int,
    text: str,
    *,
    done: int = 0,
    total: int = 0,
    why_stop: "Callable[[], str] | None" = None,
    soft_breaks: bool = False,
) -> None:
    """Type *text* into *pid* as unicode key events.

    *soft_breaks*: each ``\\n`` goes out as Option+Return, which macOS text views take as a new
    line and never as the Return that sends. The character U+000A counts as that Return there.

    Uses ``CGEventKeyboardSetUnicodeString`` with a keycode of 0 rather than a
    per-character keycode lookup: that makes the path layout-independent and able
    to emit characters the US layout cannot reach in one keystroke (verified: a
    round-trip of ``"Hello, KiroCrew! aA$ 123"`` came back byte-identical). Flags
    are still set explicitly to zero on every event — the unicode payload
    replaces the *keystroke*, not the modifier hygiene.

    Encoded per character as UTF-16LE so an astral character is delivered as its
    full surrogate pair in one event rather than as two lone surrogates.

    **The whole string is encoded BEFORE the first keystroke is posted.** Encoding
    inside the loop meant an unencodable character — a lone surrogate, which
    ``str`` permits and UTF-16 cannot represent — raised ``UnicodeEncodeError``
    *after* every preceding character had already been typed into a live
    application. The caller then saw a failure while the target held a partial
    string, and a model told "typing failed" would retry and double the prefix.
    So an unencodable character refuses the call having typed nothing.
    ``surrogatepass`` is deliberately NOT used: delivering a lone surrogate to
    AppKit is not a meaningful keystroke.

    Key events are built one character at a time, so typing is the one call that can
    stop part way. Each character is its own gesture: its down and up are built before
    either is posted (:func:`_built`), so a NULL stops typing on a character boundary
    with no key held. Once a character is typed, every refusal says how many were. A
    NULL key event and a key-down that could not be posted mean the next character was
    not sent; a key-up that could not be posted means it may have been. So the model
    types only the rest instead of doubling the prefix. The Windows driver reports a
    short accept the same way. Building every event of the string first would make the
    NULL case refuse with nothing typed too, but it would hold two events per character
    at once.

    A text sent in parts names the *done* characters before this one and the *total*, so a
    refusal counts in the whole text. Every refusal after the encoding is a
    :class:`TextCutShort`.

    A fast run's text passes ``structured.gate`` before its first character: the field of a later
    part holds the one before. ``structured.may_type`` is asked
    right before each character's key-down, once its events are built. A no stops typing there,
    with no key held, and the refusal says how many characters were typed. *why_stop* is asked
    at the same place for every text, and any reason it gives ends the typing there.
    """
    from kiro_crew.computer_use import keymap, served_call, structured

    libs = _frameworks()
    encoded = typable(text)
    total = total or done + len(encoded)
    if not done:
        structured.gate(acts=False)
    for typed, units in enumerate(encoded, start=done):
        buf = (c_uint16 * (len(units) // 2)).from_buffer_copy(units)

        def build(is_down: bool, buf: "Array[c_uint16]" = buf) -> "c_void_p | None":
            if soft_breaks and buf[0] == 0x0A:
                return _key_event(libs, keymap.KEYCODES["return"], is_down, keymap.FLAG_ALTERNATE)
            return _key_event(libs, 0, is_down, 0, buf)

        where = {"index": typed + 1, "total": total, "typed": typed}
        refusal = (
            _ERR_TEXT_CUT_SHORT.format(**where) if typed else _ERR_NOT_BUILT.format(gesture="text")
        )
        try:
            with _built(libs, (True, False), build, refusal) as built:
                # The window first, since that read can wait. Then whether the call may still
                # act, with nothing after it: a yes to a fast run counts as sent.
                if why_stop is not None and (why := why_stop()):
                    raise ComputerUseError(_ERR_TEXT_ENDED.format(why=why, **where))
                ended = served_call.current().refusal()
                if ended:
                    raise ComputerUseError(_ERR_TEXT_REFUSED.format(refusal=ended, **where))
                if not structured.may_type():
                    raise ComputerUseError(_ERR_TEXT_STOPPED.format(**where))
                _post_built(
                    built,
                    lambda _is_down, event: libs.cg.CGEventPostToPid(int(pid), event),
                    presses=_key_presses,
                    pause=0.0,
                    control="key",
                    gesture="text",
                )
        except _ReleaseNotPosted as exc:
            message = _ERR_TEXT_KEY_HELD.format(**where, detail=exc.detail)
            raise TextCutShort(message, typed - done + 1) from exc
        except ComputerUseError as exc:
            raise TextCutShort(str(exc), typed - done) from exc
        except Exception as exc:
            # Raised before this character's key-down was posted. With nothing typed
            # yet there is no count to report, so the error passes through as it is.
            if not typed:
                raise
            message = _ERR_TEXT_NOT_SENT.format(**where, detail=type(exc).__name__)
            raise TextCutShort(message, typed - done) from exc


def post_scroll(
    pid: int, delta_y: int, delta_x: int, *, at: "tuple[float, float] | None" = None
) -> None:
    """Post one scroll-wheel event to *pid*, in LINE units, aimed at *at*.

    *at* is a TOP-LEFT SCREEN point. The target app routes a wheel event to the
    view under the event's location, and a new event's location is wherever the
    operator's pointer happens to be. Without *at*, a scroll aimed at a background
    window lands on whatever the pointer is over, and the target app drops it.

    **Never uses the multi-axis constructor.**
    ``CGEventCreateScrollWheelEvent`` is variadic, and ctypes marshals a variadic
    tail incorrectly on arm64: declaring the 5-argument form and asking for
    ``(axis1=-3, axis2=0)`` produced ``axis2=30416`` — an arbitrary sideways
    scroll of a live window. So the event is built with ``wheelCount=1`` through
    the FIXED prototype and both axes are then written with the non-variadic
    ``CGEventSetIntegerValueField``, which was verified exact for every input.

    An event macOS cannot build refuses the call with nothing posted, so the driver
    never reports a wheel scroll that was not sent.
    """
    libs = _frameworks()
    source = event_source()
    event = c_void_p(
        libs.cg.CGEventCreateScrollWheelEvent(source, K_CG_SCROLL_EVENT_UNIT_LINE, 1, c_int32(0))
    )
    if not event:
        raise ComputerUseError(_ERR_NOT_BUILT.format(gesture="scroll"))
    try:
        libs.cg.CGEventSetIntegerValueField(event, K_CG_SCROLL_DELTA_AXIS_1, c_int64(int(delta_y)))
        libs.cg.CGEventSetIntegerValueField(event, K_CG_SCROLL_DELTA_AXIS_2, c_int64(int(delta_x)))
        libs.cg.CGEventSetFlags(event, c_uint64(0))
        if at is not None:
            libs.cg.CGEventSetLocation(event, CGPoint(float(at[0]), float(at[1])))
        libs.cg.CGEventPostToPid(int(pid), event)
    finally:
        libs.cf.CFRelease(event)


def mouse_button_codes(button: str) -> tuple[int, int, int, int]:
    """``(button_number, down_type, up_type, dragged_type)`` for *button*.

    Raises :class:`ComputerUseUnsupported` for an unknown name rather than
    defaulting to left: silently turning an unrecognised ``mouse_button`` into a
    left click would send a DIFFERENT gesture than the caller asked for into a live
    application, which is the same class of defect as
    :func:`~kiro_crew.computer_use.keymap.parse_key` refusing an unknown modifier.
    The dispatch layer validates the enum first, so this is the belt for the
    in-process entry point.
    """
    codes = MOUSE_EVENT_TYPES.get(button)
    if codes is None:
        raise ComputerUseUnsupported(f"unknown mouse button {button!r}")
    return codes


def _mouse_event(
    libs: Libs,
    event_type: int,
    x: float,
    y: float,
    button_number: int,
    *,
    click_state: int = 0,
) -> "c_void_p | None":
    """Create one mouse event, or ``None``. **Caller must ``CFRelease``.**

    Built from the PRIVATE event source for the same reason every keyboard event
    is (:func:`event_source`): the default HID source inherits the user's live
    modifier state, so a synthesized click would arrive as cmd-click if they
    happened to be holding a key. Flags are set to an explicit zero here too —
    the modifier hygiene is about the SOURCE of the event, not about whether it is
    a keystroke.

    ``click_state`` is written only when non-zero: the Nth pair of a multi-click
    carries ``kCGMouseEventClickState`` N (:func:`_click_plan`), because AppKit
    reads ``NSEvent.clickCount`` from that field. An event whose setter raises is
    released here, because no caller holds it yet.
    """
    event = c_void_p(
        libs.cg.CGEventCreateMouseEvent(
            event_source(),
            c_uint32(int(event_type)),
            CGPoint(float(x), float(y)),
            c_uint32(int(button_number)),
        )
    )
    if not event:
        return None
    try:
        libs.cg.CGEventSetFlags(event, c_uint64(0))
        if click_state:
            libs.cg.CGEventSetIntegerValueField(
                event, K_CG_MOUSE_EVENT_CLICK_STATE, c_int64(int(click_state))
            )
    except BaseException:
        libs.cf.CFRelease(event)
        raise
    return event


def post_mouse_click(
    pid: int,
    x: float,
    y: float,
    *,
    button: str = MOUSE_BUTTON_LEFT,
    count: int = 1,
) -> None:
    """Post *count* clicks at ``(x, y)`` to *pid*. **The pointer does NOT move.**

    This is the ``app_post`` click method: the event carries a location and is
    delivered with ``CGEventPostToPid``, so the target application sees a click at
    that point while the operator's physical cursor stays exactly where they left
    it (verified live — the prototype's ``mouse_pos()`` was identical before and
    after). That property is the whole reason this method exists and is the
    default for a coordinate click; :func:`post_mouse_global` is the opt-in
    alternative that does move it.

    ``count`` is *count* down/up pairs whose CLICK STATE counts up from 1 (see
    :func:`_click_plan`), with a sub-double-click-interval pause between them so
    the OS recognizes the repetition.

    Every pair is built before the first down is posted (:func:`_built`), so an up
    that cannot be built refuses the call instead of leaving the button held.
    """
    libs = _frameworks()
    button_number, down_type, up_type, _dragged = mouse_button_codes(button)

    def build(step: "tuple[int, int]") -> "c_void_p | None":
        return _mouse_event(libs, step[0], x, y, button_number, click_state=step[1])

    plan = _click_plan(down_type, up_type, count)
    with _built(libs, plan, build, _ERR_NOT_BUILT.format(gesture="click")) as built:
        _post_built(
            built,
            lambda _step, event: libs.cg.CGEventPostToPid(int(pid), event),
            presses=lambda step: _mouse_presses(step[0]),
            pause=CLICK_PAIR_DELAY_SECS,
            control=f"{button} mouse button",
            gesture="click",
        )


def _click_plan(down_type: int, up_type: int, count: int) -> "list[tuple[int, int]]":
    """``(event_type, click_state)`` for *count* clicks: down, up, down, up, and so on.

    Shared by both click functions so the app-scoped and the pointer-moving click
    cannot disagree about the shape of a multi-click.
    """
    return [
        (event_type, click_index + 1)
        for click_index in range(max(1, int(count)))
        for event_type in (down_type, up_type)
    ]


def drag_path(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    steps: int = DRAG_STEPS,
    points: "Sequence[tuple[float, float]] | None" = None,
) -> "list[tuple[float, float]]":
    """Every point a drag posts, in order: the press, each motion point, the release.

    The one owner of a drag's coordinates. :func:`_drag_plan` builds both drag
    functions' events from this list, and the ``global`` driver path hands the same
    list to the real-pointer guard before it posts (``macos_driver``), so the check and
    the events cannot disagree about where the pointer goes.

    *points* is a caller-supplied path INCLUDING both endpoints (from
    ``cursor_motion.drag_points``); when it is ``None`` the endpoints are interpolated
    into *steps* straight segments, which is what a slider sweep or a range
    selection wants.

    The endpoints come from *start* and *end* rather than from the path's own ends:
    those two points are what the confinement check authorized for the press and the
    release, and a release lands a drop.
    """
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    if points:
        motion = [(float(px), float(py)) for px, py in points[1:-1]]
    else:
        total = max(1, int(steps))
        motion = [
            (x0 + (x1 - x0) * (index / total), y0 + (y1 - y0) * (index / total))
            for index in range(1, total)
        ]
    return [(x0, y0), *motion, (x1, y1)]


def _drag_plan(
    start: tuple[float, float],
    end: tuple[float, float],
    down_type: int,
    up_type: int,
    dragged_type: int,
    steps: int,
    points: "Sequence[tuple[float, float]] | None",
) -> "list[tuple[int, float, float]]":
    """The event plan both drag functions post: down, the motion, up.

    Shared so the two paths cannot disagree about the shape of a gesture: the only
    thing that differs between them is WHERE each event is delivered, and a plan
    built twice is a plan that drifts. The coordinates are :func:`drag_path`'s, one
    event per point.
    """
    path = drag_path(start, end, steps=steps, points=points)
    (x0, y0), (x1, y1) = path[0], path[-1]
    plan: list[tuple[int, float, float]] = [(down_type, x0, y0)]
    plan.extend((dragged_type, px, py) for px, py in path[1:-1])
    plan.append((up_type, x1, y1))
    return plan


def post_mouse_drag(
    pid: int,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    button: str = MOUSE_BUTTON_LEFT,
    steps: int = DRAG_STEPS,
    points: "Sequence[tuple[float, float]] | None" = None,
) -> None:
    """Drag from *start* to *end* inside *pid*. **The pointer does NOT move.**

    Down at the start, interpolated ``MouseDragged`` events, up at the end — all
    app-targeted. The intermediate events are NOT padding: a bare down/up pair is
    not a drag to most applications, because the gesture is recognized from the
    motion between the endpoints (a canvas records two isolated points and a text
    view selects nothing). Verified against TextEdit, which needed the interpolation
    before it registered a selection.

    *points* supplies the whole path when the caller wants a specific SHAPE (a curved
    stroke); otherwise :data:`DRAG_STEPS` straight segments are interpolated, which is
    what a slider sweep and a range selection need.

    The per-step sleep matters for the same reason the intermediate events do:
    identical timestamps let AppKit's recognizer coalesce the whole sequence into one
    motion.

    The whole plan is built before the down is posted (:func:`_built`). A missing up
    would leave the button held, and a missing motion event would draw a different
    stroke, so either refuses the call with nothing sent.
    """
    libs = _frameworks()
    button_number, down_type, up_type, dragged_type = mouse_button_codes(button)

    def build(step: "tuple[int, float, float]") -> "c_void_p | None":
        return _mouse_event(libs, step[0], step[1], step[2], button_number)

    plan = _drag_plan(start, end, down_type, up_type, dragged_type, steps, points)
    with _built(libs, plan, build, _ERR_NOT_BUILT.format(gesture="drag")) as built:
        _post_built(
            built,
            lambda _step, event: libs.cg.CGEventPostToPid(int(pid), event),
            presses=lambda step: _mouse_presses(step[0]),
            pause=DRAG_STEP_DELAY_SECS,
            control=f"{button} mouse button",
            gesture="drag",
        )


def post_mouse_global(
    x: float,
    y: float,
    *,
    button: str = MOUSE_BUTTON_LEFT,
    count: int = 1,
) -> None:
    """MOVE THE OPERATOR'S REAL POINTER to ``(x, y)`` and click it there.

    **The one function in this module that takes over the physical mouse**, and
    the only caller of ``CGWarpMouseCursorPosition`` and ``CGEventPost``. Every
    other input path is app-scoped and leaves the cursor untouched.

    Reachable only through ``click_method: "global"``, which the model must NAME —
    ``policy.resolve_click_method`` never resolves ``auto`` onto it. Do not add a
    second caller: that resolution happens at the dispatch chokepoint, so a call
    site that bypasses the chokepoint bypasses the naming requirement too.

    Why it exists at all, given the app-scoped path works: some UI is only
    reachable by a real physical click: a window belonging to a process whose
    event queue refuses posted events, a Space switcher. The warp is what makes the
    subsequent global click land where the caller asked, because a global event is
    delivered to whatever is under the cursor rather than to a pid.

    ``CGEventPost`` to ``kCGHIDEventTap`` rather than ``CGEventPostToPid``: there
    is no per-pid form of "simulate a physical mouse", and delivering to a pid
    would defeat the point (the app-scoped path already does that, better).

    Every event is built before the warp (:func:`_built`). An up that cannot be
    built would leave the operator's own button held, so it refuses the call with
    the pointer unmoved and nothing posted. A release that cannot be posted refuses
    after the move, and says so (:func:`_post_moving`).
    """
    libs = _frameworks()
    button_number, down_type, up_type, _dragged = mouse_button_codes(button)

    def build(step: "tuple[int, int]") -> "c_void_p | None":
        return _mouse_event(libs, step[0], x, y, button_number, click_state=step[1])

    plan = _click_plan(down_type, up_type, count)
    with (
        hid_witness.gesture() as hid,
        _built(libs, plan, build, _ERR_NOT_BUILT.format(gesture="click")) as built,
    ):
        # Warp FIRST: a global click is delivered to whatever sits under the cursor, so
        # posting before the warp would click wherever the operator happened to leave
        # it. The return code is advisory: a refused warp still leaves a coherent
        # click at the (unchanged) cursor, and refusing the whole action would be worse
        # than a click the caller can verify from the refreshed tree.
        warped = int(libs.cg.CGWarpMouseCursorPosition(CGPoint(float(x), float(y))))
        if warped != 0:
            logger.debug("CGWarpMouseCursorPosition returned %s for (%s, %s)", warped, x, y)
        try:
            _post_moving(
                built,
                lambda step, event: hid.post(
                    step[0], lambda: libs.cg.CGEventPost(c_uint32(K_CG_HID_EVENT_TAP), event)
                ),
                presses=lambda step: _mouse_presses(step[0]),
                pause=CLICK_PAIR_DELAY_SECS,
                control=f"{button} mouse button",
                gesture="click",
            )
        except Exception as exc:  # before the first press too: the warp is done by then
            why = backend.failure_words("click", exc)
            raise PartialPointerGesture(why, pointer_moved=True) from exc


def mouse_button_down() -> bool:
    """Is a mouse button the drivers post (left, right or center) held right now?

    ``CGEventSourceButtonState`` on both tables of :data:`INPUT_SOURCE_STATES`: a button
    held at this Mac shows in both, and one held over Screen Sharing only in the combined
    session state. A press posted to the HID event tap (a ``global`` drag in flight, this
    gateway's or another session's) shows too; one posted to a pid shows in neither. The
    real-pointer guard refuses while a button reads held: the window
    server sends pointer events to the window that took the press until the button is
    released, not to the window under the point, so while a button is held no hit test
    answers where a posted click would go. The check can only ever add a refusal: an
    answer of "up" falls through to the other rules.
    """
    libs = _frameworks()
    return any(
        bool(libs.cg.CGEventSourceButtonState(state, button))
        for button, _down, _up, _dragged in MOUSE_EVENT_TYPES.values()
        for state in INPUT_SOURCE_STATES
    )


def seconds_since_input(event_type: int) -> float:
    """Seconds since the last event of *event_type*, at this Mac or over Screen Sharing.

    ``CGEventSourceSecondsSinceLastEventType`` on both tables of
    :data:`INPUT_SOURCE_STATES`, the newer of the two, for the desktop agent's
    wait for the person and its pointer rule. Raises when the frameworks cannot be bound or
    either answer is not a finite number of seconds, so a caller that cannot read the clock
    treats the person as active.
    """
    libs = _frameworks()
    ages = [
        float(libs.cg.CGEventSourceSecondsSinceLastEventType(state, int(event_type)))
        for state in INPUT_SOURCE_STATES
    ]
    if any(age != age or age == float("inf") or age < 0 for age in ages):
        raise ComputerUseError("the input idle time could not be read")
    return min(ages)


def inputs_so_far(event_type: int, table: int = K_CG_EVENT_SOURCE_STATE_COMBINED_SESSION) -> int:
    """How many events of *event_type* there have been, as *table* counts them.

    ``CGEventSourceCounterForEventType``. Two readings tell how many came in between; an idle
    time names the newest alone. The combined session table has what is done at this Mac and
    over Screen Sharing. A key that repeats counts once. What a gateway posted to the HID event
    tap counts as well, and what it posted to a pid does not (:data:`INPUT_SOURCE_STATES`).
    Raises when the frameworks cannot be bound.
    """
    return int(_frameworks().cg.CGEventSourceCounterForEventType(table, int(event_type)))


def post_mouse_drag_global(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    button: str = MOUSE_BUTTON_LEFT,
    steps: int = DRAG_STEPS,
    points: "Sequence[tuple[float, float]] | None" = None,
) -> None:
    """MOVE THE OPERATOR'S REAL POINTER along a drag from *start* to *end*.

    The pointer-moving counterpart of :func:`post_mouse_drag`, subject to the
    identical two permits (see :func:`post_mouse_global`) and taking the same
    optional *points* path. The cursor is warped before EVERY event, not only the
    first: a global drag is only coherent if the physical cursor tracks the
    synthesized motion, and warping once would leave the OS delivering the
    intermediate events to whatever sat under the start point.

    The whole plan is built before the first warp (:func:`_built`), for the same
    reason as :func:`post_mouse_drag`: nothing moves and nothing is posted unless
    every event, the release included, exists. A release that cannot be posted
    refuses after the move, and says so (:func:`_post_moving`).
    """
    libs = _frameworks()
    button_number, down_type, up_type, dragged_type = mouse_button_codes(button)

    def build(step: "tuple[int, float, float]") -> "c_void_p | None":
        return _mouse_event(libs, step[0], step[1], step[2], button_number)

    plan = _drag_plan(start, end, down_type, up_type, dragged_type, steps, points)
    with (
        hid_witness.gesture() as hid,
        _built(libs, plan, build, _ERR_NOT_BUILT.format(gesture="drag")) as built,
    ):

        def deliver(step: "tuple[int, float, float]", event: c_void_p) -> None:
            libs.cg.CGWarpMouseCursorPosition(CGPoint(step[1], step[2]))
            hid.post(step[0], lambda: libs.cg.CGEventPost(c_uint32(K_CG_HID_EVENT_TAP), event))

        _post_moving(
            built,
            deliver,
            presses=lambda step: _mouse_presses(step[0]),
            pause=DRAG_STEP_DELAY_SECS,
            control=f"{button} mouse button",
            gesture="drag",
        )


__all__ = [
    "AX_ERR_ACTION_UNSUPPORTED",
    "AX_ERR_ATTRIBUTE_UNSUPPORTED",
    "AX_ERR_CANNOT_COMPLETE",
    "AX_ERR_NO_VALUE",
    "AX_ERR_SUCCESS",
    "AX_MANUAL_ACCESSIBILITY",
    "AX_MESSAGING_TIMEOUT_SECS",
    "CGPoint",
    "CGRect",
    "CGSize",
    "CLICK_PAIR_DELAY_SECS",
    "DRAG_STEPS",
    "DRAG_STEP_DELAY_SECS",
    "K_CG_HID_EVENT_TAP",
    "K_CG_MOUSE_EVENT_CLICK_STATE",
    "MOUSE_EVENT_TYPES",
    "ELECTRON_OPT_IN_POLL_SECS",
    "ELECTRON_OPT_IN_WAIT_SECS",
    "CG_WINDOW_LAYER_NORMAL",
    "Libs",
    "TypeIds",
    "WindowInfo",
    "available",
    "ax_actions",
    "ax_app_element",
    "ax_application",
    "ax_attr",
    "ax_attr_error",
    "ax_bool",
    "ax_children",
    "ax_is_process_trusted",
    "ax_owned_attr",
    "ax_perform",
    "ax_range",
    "ax_range_length",
    "ax_retained_elements",
    "ax_set_range",
    "ax_set_str",
    "ax_set_true",
    "ax_str",
    "ax_url",
    "ax_window_id",
    "capture_window_jpeg",
    "cf_array_items",
    "cf_bool_value",
    "cf_is",
    "cf_number_int",
    "cf_string",
    "cf_string_units",
    "cf_string_value",
    "TextTooLong",
    "TextLimit",
    "cf_true",
    "event_source",
    "executable_path",
    "frameworks",
    "inputs_so_far",
    "jpeg_dimensions",
    "mouse_button_codes",
    "post_key",
    "post_mouse_click",
    "post_mouse_drag",
    "post_mouse_drag_global",
    "post_mouse_global",
    "post_scroll",
    "post_text",
    "preflight_screen_capture",
    "release_all",
    "reset_frameworks",
    "retain",
    "seconds_since_input",
    "shots_dir_default",
    "type_ids",
    "window_list",
]


# The owner modules, lowest layer first: the first one that binds a name answers a read
# of it. ``kiro_crew.computer_use.macos_ffi.<name>`` stays the import path and the patch
# surface for every name they define: a patch through this module reaches every owner that
# binds the name (see :mod:`kiro_crew._facade_mirror`).
_OWNERS = (
    "kiro_crew.computer_use.macos_ffi_bind",
    "kiro_crew.computer_use.macos_ffi_cf",
    "kiro_crew.computer_use.macos_ffi_ax",
    "kiro_crew.computer_use.macos_ffi_batch",
    "kiro_crew.computer_use.macos_ffi_window",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.computer_use.macos_ffi_ax import (  # noqa: F401
        _ASKED,
        _READ_SCOPE,
        _SETUP_CLICK,
        _TOKEN_MARK,
        _TOKEN_NUMBERS,
        _TOKEN_SECS,
        AX_NOT_GRANTED,
        AX_TIMED_OUT_AFTER_SECS,
        MAX_ACTION_NAME_LEN,
        MAX_ARRAY_PART,
        MAX_ARRAY_SCAN,
        MAX_NUMBERED,
        AXHit,
        AxReadScope,
        AxRun,
        ElementSet,
        _ax_from_token,
        _ax_value_point,
        _ax_value_size,
        _bounded,
        _copied_at,
        _hit_window_id,
        _may_send,
        _NotGranted,
        _numbering,
        _numbers,
        _sanitize_action,
        _timed_call,
        _truth,
        _unbox_ax_value,
        accessibility_trusted,
        ax_actions,
        ax_app_element,
        ax_app_element_at,
        ax_application,
        ax_array_part,
        ax_attr,
        ax_attr_error,
        ax_bool,
        ax_bool_opt,
        ax_bound,
        ax_children,
        ax_element_at,
        ax_frame,
        ax_is_process_trusted,
        ax_is_settable,
        ax_label_text,
        ax_owned_attr,
        ax_parent,
        ax_perform,
        ax_perform_bounded,
        ax_pid,
        ax_range,
        ax_range_length,
        ax_read_scope,
        ax_read_timed_out,
        ax_retained_elements,
        ax_set_bool,
        ax_set_only_bounded,
        ax_set_range,
        ax_set_str,
        ax_set_true,
        ax_set_true_bounded,
        ax_settable_opt,
        ax_setup_click,
        ax_str,
        ax_switch_opt,
        ax_system_wide,
        ax_text_or_number,
        ax_timed_out,
        ax_url,
        ax_visible_run,
        ax_window_id,
        ax_windows_by_id,
        element_number,
        release_all,
        retain,
        same_element,
    )
    from kiro_crew.computer_use.macos_ffi_batch import (  # noqa: F401
        _HAS_NONE,
        MOST_REFUSED,
        AttributeBatch,
        _taken,
    )
    from kiro_crew.computer_use.macos_ffi_bind import (  # noqa: F401
        _CF_TYPE_ID,
        _FN_SPECS,
        _FRAMEWORK_NAMES,
        _LIBPROC_FALLBACK_PATH,
        _OPTIONAL_FN_SPECS,
        _SYM_AX_FROM_TOKEN,
        _SYM_AX_GET_WINDOW,
        _SYM_CG_SESSION_DICTIONARY,
        _SYM_RESPONSIBLE_PID,
        _VOID,
        AX_ERR_ACTION_UNSUPPORTED,
        AX_ERR_API_DISABLED,
        AX_ERR_ATTRIBUTE_UNSUPPORTED,
        AX_ERR_CANNOT_COMPLETE,
        AX_ERR_NO_VALUE,
        AX_ERR_SUCCESS,
        AX_MANUAL_ACCESSIBILITY,
        AX_MESSAGING_TIMEOUT_SECS,
        CG_BOUNDS_H,
        CG_BOUNDS_W,
        CG_BOUNDS_X,
        CG_BOUNDS_Y,
        CG_DISPLAYS_PER_POINT,
        CG_SCROLL_LINES_PER_PAGE,
        CG_WINDOW_ALPHA,
        CG_WINDOW_BOUNDS,
        CG_WINDOW_LAYER,
        CG_WINDOW_LAYER_DOCK,
        CG_WINDOW_LAYER_MODAL_PANEL,
        CG_WINDOW_LAYER_NORMAL,
        CG_WINDOW_LAYER_NOTIFICATION_CENTER,
        CG_WINDOW_NAME,
        CG_WINDOW_NUMBER,
        CG_WINDOW_OWNER_NAME,
        CG_WINDOW_OWNER_PID,
        ELECTRON_OPT_IN_POLL_SECS,
        ELECTRON_OPT_IN_WAIT_SECS,
        IO_KEY_LOSSY_QUALITY,
        IO_KEY_MAX_PIXEL_SIZE,
        K_AX_VALUE_AX_ERROR,
        K_AX_VALUE_CF_RANGE,
        K_AX_VALUE_CG_POINT,
        K_AX_VALUE_CG_SIZE,
        K_CF_NUMBER_DOUBLE,
        K_CF_NUMBER_SINT32,
        K_CF_STRING_ENCODING_UTF8,
        K_CG_ERROR_SUCCESS,
        K_CG_EVENT_LEFT_MOUSE_DOWN,
        K_CG_EVENT_LEFT_MOUSE_DRAGGED,
        K_CG_EVENT_LEFT_MOUSE_UP,
        K_CG_EVENT_MOUSE_MOVED,
        K_CG_EVENT_OTHER_MOUSE_DOWN,
        K_CG_EVENT_OTHER_MOUSE_DRAGGED,
        K_CG_EVENT_OTHER_MOUSE_UP,
        K_CG_EVENT_RIGHT_MOUSE_DOWN,
        K_CG_EVENT_RIGHT_MOUSE_DRAGGED,
        K_CG_EVENT_RIGHT_MOUSE_UP,
        K_CG_EVENT_SOURCE_STATE_HID_SYSTEM,
        K_CG_EVENT_SOURCE_STATE_PRIVATE,
        K_CG_MOUSE_BUTTON_CENTER,
        K_CG_MOUSE_BUTTON_LEFT,
        K_CG_MOUSE_BUTTON_RIGHT,
        K_CG_NULL_WINDOW_ID,
        K_CG_WINDOW_IMAGE_BOUNDS_IGNORE_FRAMING,
        K_CG_WINDOW_LIST_ALL,
        K_CG_WINDOW_LIST_EXCLUDE_DESKTOP,
        K_CG_WINDOW_LIST_INCLUDING_WINDOW,
        K_CG_WINDOW_LIST_ON_SCREEN_ONLY,
        LIB_AX,
        LIB_CF,
        LIB_CG,
        LIB_IO,
        LIB_PROC,
        PROC_BSDSHORTINFO_FLAGS_OFFSET,
        PROC_BSDSHORTINFO_PPID_OFFSET,
        PROC_BSDSHORTINFO_SIZE,
        PROC_FLAG_CONTROLT,
        PROC_PIDPATH_MAX,
        PROC_PIDT_SHORTBSDINFO,
        UTI_JPEG,
        CFRange,
        CGRect,
        CGSize,
        TypeIds,
        WindowInfo,
        _bind,
        _event_source,
        _init_lock,
        _libs,
        _load_library,
        _type_ids,
        available,
        ax_from_token_function,
        ax_get_window_function,
        cg_session_dictionary_function,
        frameworks,
        reset_frameworks,
        responsible_pid_function,
        type_ids,
    )
    from kiro_crew.computer_use.macos_ffi_cf import (  # noqa: F401
        _TEXT_LIMIT,
        TextLimit,
        TextTooLong,
        _cf_type_dict,
        cf_array_items,
        cf_bool_value,
        cf_false,
        cf_is,
        cf_number_double,
        cf_number_int,
        cf_string,
        cf_string_units,
        cf_string_value,
        cf_true,
    )
    from kiro_crew.computer_use.macos_ffi_window import (  # noqa: F401
        _CG_ALPHA_FIRST,
        _CG_ALPHA_INFO_MASK,
        _CG_ALPHA_LAST,
        _CG_ALPHA_SKIPPED,
        _CG_BITS_PER_COMPONENT,
        _CG_BITS_PER_PIXEL,
        _CG_BYTE_ORDER_32_BIG,
        _CG_BYTE_ORDER_32_LITTLE,
        _CG_BYTE_ORDER_MASK,
        _CG_FLOAT_COMPONENTS,
        _CG_PIXEL_FORMAT_MASK,
        _JPEG_EOI,
        _JPEG_MARKER,
        _JPEG_RST_FIRST,
        _JPEG_RST_LAST,
        _JPEG_SOF_DIMENSION_OFFSET,
        _JPEG_SOF_MARKERS,
        _JPEG_SOI,
        _SESSION_SCREEN_LOCKED_KEY,
        MAX_DISPLAYS,
        MAX_LISTED_PIDS,
        _dict_bounds,
        _dict_float,
        _dict_int,
        _dict_str,
        _entry_value,
        _image_has_content,
        _listed,
        _pixel_layout,
        _session_dictionary,
        _window_info,
        active_displays,
        all_pids,
        all_windows,
        capture_window_jpeg,
        display_bounds_at,
        executable_path,
        jpeg_dimensions,
        preflight_screen_capture,
        process_parent_and_flags,
        responsible_pid,
        session_dictionary_present,
        session_screen_locked,
        shots_dir_default,
        window_identity,
        window_list,
    )
