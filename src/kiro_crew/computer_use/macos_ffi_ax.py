"""Accessibility (AX) calls in :mod:`kiro_crew.computer_use.macos_ffi`.

The application element and the messaging timeout every element gets before its first
read (:func:`ax_bound`); attribute reads that check the ``CFTypeID`` before use and
discharge the Create Rule (:func:`ax_owned_attr`); frames, parents, children and actions;
the one timeout classifier (:func:`ax_timed_out`), the read scope that stops a call's
reads at its first timeout (:func:`ax_read_scope`), and the action or write sent under
its element's own timeout (:func:`ax_perform_bounded`, :func:`ax_set_true_bounded`);
settable writes; process trust; the AX-to-CoreGraphics window id; and the system-wide
hit tests: the real-pointer guard's (:func:`ax_system_wide`, :func:`ax_element_at`) and an
app's own (:func:`ax_app_element_at`).

**No accessibility request leaves this process while its grant read says it does not
hold the Accessibility grant**, except from the setup step's Run check
(:func:`ax_setup_click`). A read that cannot answer counts as the grant held.
A process reaches macOS's Accessibility alert service once, at its first trust check:
a request then from a process without the grant shows the "Accessibility Access"
alert, while a plain ``AXIsProcessTrusted()`` read shows nothing and lists the app in
System Settings > Accessibility, switched off; no later check shows anything. So the
two functions that make a root element, :func:`ax_app_element` and
:func:`ax_system_wide`, read the grant first (:func:`accessibility_trusted`) and,
without it, hand out :data:`AX_NOT_GRANTED`. Every function here answers that element
``kAXErrorAPIDisabled`` without a call, which is what macOS answers each request from
such a process, so a caller gets the result it got from a refused request.

:mod:`kiro_crew.computer_use.macos_ffi` stays the import path and the patch surface for
every name defined here. :func:`ax_perform_bounded` times its action on this module's
``time`` binding, a name the facade binds too, so a test installs its clock through
``macos_ffi``.
"""

from __future__ import annotations

import ctypes
import itertools
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from ctypes import c_bool, c_float, c_int32, c_uint32, c_void_p
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, NamedTuple, Sequence

from kiro_crew.computer_use import ax_trust_probe, work_interval_macos
from kiro_crew.computer_use.macos_ffi_bind import (
    AX_ERR_API_DISABLED,
    AX_ERR_ATTRIBUTE_UNSUPPORTED,
    AX_ERR_CANNOT_COMPLETE,
    AX_ERR_SUCCESS,
    AX_MESSAGING_TIMEOUT_SECS,
    K_AX_VALUE_CF_RANGE,
    K_AX_VALUE_CG_POINT,
    K_AX_VALUE_CG_SIZE,
    CFRange,
    CGPoint,
    CGSize,
    _frameworks,
    ax_from_token_function,
    ax_get_window_function,
    logger,
    type_ids,
)
from kiro_crew.computer_use.macos_ffi_cf import (
    cf_array_items,
    cf_bool_value,
    cf_false,
    cf_is,
    cf_number_double,
    cf_number_int,
    cf_string,
    cf_string_value,
    cf_true,
)
from kiro_crew.computer_use.types import (
    AX_PARENT,
    AX_POSITION,
    AX_ROLE,
    AX_SIZE,
    AX_SUBROLE,
    AX_VALUE,
    AX_WINDOW,
    SECURE_SUBROLE,
)

# ── The Accessibility grant: no request leaves without it ──


class _NotGranted:
    """The type of :data:`AX_NOT_GRANTED`. Truthy, so a caller treats it as an element.

    A plain object rather than a pointer: should it ever reach a bound C function, the
    ``argtypes`` check refuses it with a Python exception instead of handing macOS an
    address.
    """

    __slots__ = ()

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:
        return "AX_NOT_GRANTED"


#: The root element :func:`ax_app_element` and :func:`ax_system_wide` hand out while
#: this process does not hold the Accessibility grant. No request is ever sent for
#: it: each function here answers it ``kAXErrorAPIDisabled`` (or the value it answers
#: for that error) and leaves it unretained and unreleased. All AX traffic starts at
#: a root element, so no other element exists in its place.
AX_NOT_GRANTED: Any = _NotGranted()

# Set while the setup step's Run check runs (:func:`ax_setup_click`), in that check's
# own context only.
_SETUP_CLICK: "ContextVar[bool]" = ContextVar("ax_setup_click", default=False)


@contextmanager
def ax_setup_click() -> Iterator[None]:
    """Let the block send accessibility requests whether or not the grant is held.

    For the setup step's Run check alone: it runs from the person's click, the one
    place a request may show macOS's Accessibility alert, and it does only when that
    request is this process's first trust check. Scoped to the calling context, so a
    tool call on another thread is gated as before.
    """
    token = _SETUP_CLICK.set(True)
    try:
        yield
    finally:
        _SETUP_CLICK.reset(token)


def accessibility_trusted() -> bool:
    """Does this process hold the Accessibility grant? Never prompts, never raises.

    ``AXIsProcessTrusted()`` in the process that would send, which answers for the
    responsible app macOS checks that request against. A true reading is the answer.
    A false one is not: HIServices keeps the first answer for the life of the process,
    so a grant made since then would never count. Then, or when the read fails, a child
    process reads the grant anew (:func:`ax_trust_probe.fresh_reading`), and a child
    that cannot answer counts as the grant held.
    """
    try:
        if ax_is_process_trusted() is True:
            return True
    except Exception:
        logger.debug("accessibility trust read failed", exc_info=True)
    work_interval_macos.pause()
    return ax_trust_probe.fresh_reading()


def _may_send() -> bool:
    """May a root element be made now? The one gate, asked once per root element.

    The setup step's Run check is the one exception: it is the person's click on a
    setup step, so it sends without reading the grant (:func:`ax_setup_click`). Every
    other request, a tool call, a live frame, the summon or a poll included, is sent
    only while this process holds the grant.
    """
    return _SETUP_CLICK.get() or accessibility_trusted()


# ── Accessibility helpers ──


def ax_app_element(pid: int) -> Any:
    """Create the application-level ``AXUIElement`` for *pid*. **CALLER OWNS it.**

    ``AXUIElementCreateApplication`` is a Create-Rule call (+1, verified retain
    count 1), so the caller must ``CFRelease``. Prefer :func:`ax_application`,
    which does it.

    The messaging timeout is set here, immediately after creation and before any
    attribute read. It belongs to this element object only: an element read out of
    the tree does not inherit it and answers on the process default instead, so
    every element that enters the process gets its own through :func:`ax_bound`.
    Without a timeout a hung target app parks the calling thread with no
    interruption path (ctypes releases the GIL for the duration of the C call, so
    not even a signal handler runs).

    :data:`AX_NOT_GRANTED`, with nothing created, while :func:`_may_send` says no.
    """
    libs = _frameworks()
    if not _may_send():
        return AX_NOT_GRANTED
    elem = c_void_p(libs.ax.AXUIElementCreateApplication(int(pid)))
    return ax_bound(elem)


def ax_bound(elem: Any) -> Any:
    """Give *elem* :data:`AX_MESSAGING_TIMEOUT_SECS` before its first read; return it.

    The fixed timeout, never the time a walk has left: a shorter one would turn a
    healthy read late in a slow walk into a timeout. Never called on the
    system-wide element, whose timeout is every client's default in this process.
    """
    if elem and elem is not AX_NOT_GRANTED:
        _frameworks().ax.AXUIElementSetMessagingTimeout(elem, c_float(AX_MESSAGING_TIMEOUT_SECS))
    return elem


@contextmanager
def ax_application(pid: int) -> Iterator[Any]:
    """:func:`ax_app_element` with the mandatory release.

    Measured leak without it: 1.4MB per 30,000 creations. One per snapshot is not
    dramatic on its own, but a long-lived sidecar taking a snapshot every turn
    accumulates it forever, and the context-manager form makes the obligation
    impossible to forget.
    """
    libs = _frameworks()
    elem = ax_app_element(pid)
    try:
        yield elem
    finally:
        if elem and elem is not AX_NOT_GRANTED:
            libs.cf.CFRelease(elem)


#: How long a ``-25204`` must have taken to be the messaging timeout firing: half of
#: :data:`AX_MESSAGING_TIMEOUT_SECS`. The code alone cannot tell. An app that refuses
#: the request, a destroyed element and an Electron app before its opt-in all answer
#: ``-25204`` at once, while a call that ran out its timeout answers the same code only
#: once that timeout has passed. Half of it leaves room for a timer that fires early.
AX_TIMED_OUT_AFTER_SECS = AX_MESSAGING_TIMEOUT_SECS / 2


def ax_timed_out(err: int, elapsed_secs: float) -> bool:
    """True when *err*, answered after *elapsed_secs*, is the messaging timeout firing.

    The one classifier of an AX timeout: ``-25204`` (``kAXErrorCannotComplete``) that took
    at least :data:`AX_TIMED_OUT_AFTER_SECS`. Every other code, and a ``-25204`` that came
    back sooner, is the app's own answer.
    """
    return err == AX_ERR_CANNOT_COMPLETE and elapsed_secs >= AX_TIMED_OUT_AFTER_SECS


class AxReadScope:
    """One snapshot's or lookup's reads: ``timed_out`` once any of them timed out, or once the
    monotonic time *ends* came."""

    __slots__ = ("ends", "timed_out")

    def __init__(self, ends: "float | None" = None) -> None:
        self.ends = ends
        self.timed_out = False


# The calling thread's open scope. Set and reset by :func:`ax_read_scope` around one
# call, so each thread and each call sees only its own.
_READ_SCOPE: "ContextVar[AxReadScope | None]" = ContextVar("ax_read_scope", default=None)


@contextmanager
def ax_read_scope(ends: "float | None" = None) -> Iterator[AxReadScope]:
    """Stop every read in the block at its first timeout, and at the monotonic time *ends*,
    which holds for a scope inside it too.

    Inside it, a read that :func:`ax_timed_out` classifies marks the scope, and every
    later read answers as unreadable (``-25204``, an empty value) without an AX call.
    An app that stopped answering would otherwise cost a full timeout per read: about
    five per node, over a walk of hundreds of nodes.
    """
    outer = _READ_SCOPE.get()
    scope = AxReadScope(outer.ends if ends is None and outer is not None else ends)
    token = _READ_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _READ_SCOPE.reset(token)


def ax_read_timed_out() -> bool:
    """True when the calling thread's open read scope has met a timeout or its end."""
    scope = _READ_SCOPE.get()
    if scope is not None and scope.ends is not None and time.monotonic() >= scope.ends:
        scope.timed_out = True
    return scope is not None and scope.timed_out


def _timed_call(call: Any, *args: Any) -> int:
    """Run one AX C call on ``args[0]`` and mark the open read scope if it timed out.

    In a scope with an end the call gets the time that is left: such a walk is dropped when
    it is late, so a healthy read that is cut short costs nothing. The element has its usual
    time again after it, for whoever asks it next."""
    scope, started = _READ_SCOPE.get(), time.monotonic()
    work_interval_macos.beat(started)
    if scope is not None and scope.ends is not None:
        left = min(AX_MESSAGING_TIMEOUT_SECS, max(0.01, scope.ends - started))  # 0 is no limit
        _frameworks().ax.AXUIElementSetMessagingTimeout(args[0], c_float(left))
    err = int(call(*args))
    if scope is not None and scope.ends is not None:
        ax_bound(args[0])
    if err == AX_ERR_CANNOT_COMPLETE:
        if scope is not None and ax_timed_out(err, time.monotonic() - started):
            scope.timed_out = True
    return err


#: What the element that is visited now answered to one request for several of its attributes
#: (``macos_ffi_batch``). ``None`` at any other time, so that a read asks the app.
_ASKED: "ContextVar[Callable[[Any, str], tuple[Any, int] | None] | None]" = ContextVar(
    "ax_asked", default=None
)


def ax_attr(elem: Any, name: str) -> "tuple[Any, int]":
    """Read one AX attribute: ``(value_or_None, ax_error)``. **CALLER OWNS the value.**

    ``AXUIElementCopyAttributeValue`` follows CoreFoundation's **Create Rule**: the
    name contains "Copy", so the returned reference is +1 and the caller MUST
    ``CFRelease`` it. Verified: the returned CFString had a retain count of 1, and
    30,000 reads without a release grew RSS by 9.4MB while the same 30,000 with a
    release grew it by 0.0MB.

    This is a genuine leak, not a theoretical one — a single 1,200-node walk
    performs ~5,000 of these reads, which measured at ~400KB of permanent growth
    per walk before the fix. A long session would have been recycled by the
    watchdog on RSS.

    Prefer :func:`ax_owned_attr` (a context manager that releases) or the typed
    helpers built on it. This raw form exists for the two callers that need the
    reference beyond one expression; each releases explicitly.

    Returns the raw CF reference WITHOUT interpreting it — callers type-check via
    :func:`cf_is` before use. A non-zero error yields ``(None, err)`` and the
    out-parameter is never dereferenced: on failure AX leaves it untouched, so
    reading it would dereference uninitialised stack memory.

    Inside an :func:`ax_read_scope` that has met a timeout it sends nothing and
    answers ``(None, -25204)``, and for :data:`AX_NOT_GRANTED` ``(None, -25211)``.
    What :data:`_ASKED` knows of *elem* is given back without a request, +1 as well.
    """
    if elem is AX_NOT_GRANTED:
        return None, AX_ERR_API_DISABLED
    if not elem or ax_read_timed_out():
        return None, AX_ERR_CANNOT_COMPLETE
    asked = _ASKED.get()
    known = asked(elem, name) if asked is not None else None
    if known is not None:
        return known
    libs = _frameworks()
    out = c_void_p()
    with cf_string(name) as key:
        if not key:
            return None, AX_ERR_CANNOT_COMPLETE
        err = _timed_call(libs.ax.AXUIElementCopyAttributeValue, elem, key, ctypes.byref(out))
    if err != AX_ERR_SUCCESS:
        return None, err
    return out.value, err


@contextmanager
def ax_owned_attr(elem: Any, name: str) -> Iterator["tuple[Any, int]"]:
    """:func:`ax_attr` with the mandatory ``CFRelease`` — the form to use.

    A context manager for the same reason :func:`cf_string` is one: the Create Rule
    makes the release obligatory, a tree walk performs thousands of these reads, and
    a ``try/finally`` at every call site is a rule that gets forgotten exactly once
    and then leaks ~400KB per walk (measured, before this existed).

    Note what is NOT safe to do with the yielded value: any CF object derived from
    it (an array's elements, a nested element) is only valid while it is alive, so a
    caller that needs to keep such a derivative must ``CFRetain`` it — which is what
    :func:`ax_retained_elements` does.
    """
    value, err = ax_attr(elem, name)
    try:
        yield value, err
    finally:
        if value:
            _frameworks().cf.CFRelease(value)


def ax_str(elem: Any, name: str) -> str:
    """Read an AX attribute as ``str``, or ``""``.

    Returns ``""`` for a missing attribute AND for a present-but-not-a-string
    one. Both are ordinary: a window answers ``-25205`` for ``AXValue``, and
    ``AXValue`` on a slider is a CFNumber.

    The value is decoded into a Python ``str`` and released before returning, so no
    CF reference escapes. This is THE hot path of a tree walk (~5 calls per node).
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return ""
        if not cf_is(value, type_ids().string):
            return ""
        return cf_string_value(value)


def ax_text_or_number(elem: Any, name: str) -> "tuple[str, float | None]":
    """An AX attribute as text, ``""`` as in :func:`ax_str`, and the number it is instead."""
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return "", None
        if cf_is(value, type_ids().string):
            return cf_string_value(value), None
        return "", cf_number_double(value)


def ax_url(elem: Any, name: str) -> str:
    """Read an AX attribute that is a ``CFURL`` (``AXURL``) as its text, or ``""``."""
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or not cf_is(value, type_ids().url):
            return ""
        return cf_string_value(_frameworks().cf.CFURLGetString(value))


def ax_bool(elem: Any, name: str, *, default: bool = True) -> bool:
    """Read an AX attribute as ``bool``, falling back to *default*.

    *default* matters: ``AXEnabled`` is unsupported on many elements (a window
    answers ``-25205``), and rendering every such node as "(disabled)" would be
    both wrong and noisy. Absent means unknown, and unknown reads as enabled.
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return default
        parsed = _truth(value)
        return default if parsed is None else parsed


def ax_bool_opt(elem: Any, name: str) -> "bool | None":
    """Read a boolean AX attribute, distinguishing ABSENT (``None``) from ``False``.

    :func:`ax_bool` collapses "unsupported" into a caller-chosen default, which is
    right for ``AXEnabled`` (absent means enabled) and wrong for the trait
    attributes: ``AXSelected`` absent means "this element has no notion of
    selection", while ``AXSelected=false`` means "selectable, not selected". A
    renderer that printed "(not selected)" for every node lacking the attribute
    would bury the tree in noise, so the tri-state has to survive the read.
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return None
        return _truth(value)


def _truth(value: Any) -> "bool | None":
    """Yes or no, or ``None`` for a *value* that says neither.

    An app built on the iOS frameworks (Podcasts, Weather) answers a request for one attribute with
    a boolean, and one for several at once with the number 1 or 0.
    """
    said = cf_number_int(value)
    return cf_bool_value(value) if said is None else bool(said)


def ax_switch_opt(elem: Any, name: str) -> "tuple[bool | None, bool]":
    """Whether a switch is on by its attribute *name*, the number 1 or 0, a boolean or, in an app
    built on the iOS frameworks, the text "1" or "0", and whether it is in between, the 2 of a box
    that is ticked in part.

    ``(None, False)`` for anything else: absent, or another text.
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return None, False
        if cf_is(value, type_ids().string):
            return {"0": False, "1": True}.get(cf_string_value(value)), False
        said = cf_number_int(value)
        on = {0: False, 1: True}.get(said) if said is not None else cf_bool_value(value)
        return on, said == 2


def ax_is_settable(elem: Any, name: str) -> bool:
    """True when *name* can be WRITTEN on *elem* (``AXUIElementIsAttributeSettable``).

    The only reliable "is this input editable?" signal. ``AXEnabled`` is about
    interactivity, not writability: a read-only text field (a disabled form input,
    a log pane, a computed cell) reports ``AXEnabled=true`` and a readable
    ``AXValue``, and typing into it silently does nothing. Surfacing settability
    lets the model pick the editable field on the first try instead of discovering
    the read-only one by failing against it.

    Fails CLOSED (``False``) on any error: an unknowable attribute is treated as
    not settable, so the trait is never advertised on speculation.
    """
    return ax_settable_opt(elem, name) is True


def ax_settable_opt(elem: Any, name: str) -> "bool | None":
    """Whether *name* can be written on *elem*, or ``None`` when accessibility did not say.

    An element that does not carry *name* (``AX_ERR_ATTRIBUTE_UNSUPPORTED``) answers
    False, since that is an answer; any other error is ``None``, so a caller that acts
    differently on a settable attribute can tell a failed read from a refusal. Inside a
    read scope that already timed out, and for :data:`AX_NOT_GRANTED`, it is ``None``
    with no AX call.
    """
    if not elem or elem is AX_NOT_GRANTED or ax_read_timed_out():
        return None
    libs = _frameworks()
    out = c_bool(False)
    with cf_string(name) as cf_name:
        if not cf_name:
            return None
        err = _timed_call(libs.ax.AXUIElementIsAttributeSettable, elem, cf_name, ctypes.byref(out))
    if err == AX_ERR_SUCCESS:
        return bool(out.value)
    return False if err == AX_ERR_ATTRIBUTE_UNSUPPORTED else None


def ax_parent(elem: Any) -> Any:
    """The element's parent as a RETAINED reference, or ``None``.

    +1 like :func:`ax_retained_elements`, and for the same reason: the value comes
    from a ``Copy`` call whose result the caller must own, and ``ax_owned_attr``
    releases it on scope exit — using it afterwards without the retain is a
    use-after-free in another process's accessibility client.

    ``None`` for the root and for any element whose app does not answer
    ``AXParent`` (ordinary), so callers treat it as "stop walking up".
    """
    if not elem:
        return None
    with ax_owned_attr(elem, AX_PARENT) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return None
        if not cf_is(value, type_ids().ax_element):
            return None
        return ax_bound(retain(value))


def ax_label_text(elem: Any, name: str) -> str:
    """The text of the label element *elem*'s *name* attribute points at, or ``""``.

    For ``AXTitleUIElement``: the static text a form lays out beside a field that has
    no title of its own. AppKit answers it with an element whose role is ``AXUnknown``
    and whose ``AXValue`` is the label's text, so the role is not trusted to say it is
    a label. The label element gets its messaging timeout before its first read, like
    every element read out of a tree (:func:`ax_bound`), and a secure one answers
    nothing: its value is never read, as in the walk.
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return ""
        if not cf_is(value, type_ids().ax_element):
            return ""
        label = ax_bound(value)
        if SECURE_SUBROLE in (ax_str(label, AX_ROLE), ax_str(label, AX_SUBROLE)):
            return ""
        return ax_str(label, AX_VALUE)


def same_element(a: Any, b: Any) -> bool:
    """True when *a* and *b* name the SAME accessibility element.

    ``CFEqual``, not ``==``. ``AXFocusedUIElement`` returns a freshly created
    reference, so the pointer it yields differs from the one the same node got
    while being walked from ``AXChildren`` even though both address one UI element.
    Comparing addresses would therefore report "not focused" for every element —
    the focus marker would simply never appear, which is a silent no-op rather
    than a visible failure.

    Both NULL is ``False``, not ``True``: "no element" is not identity with "no
    element", and the one caller (the focus marker) must not light up every record
    when nothing is focused. :data:`AX_NOT_GRANTED` names no element, so it is
    ``False`` too.
    """
    if not a or not b or a is AX_NOT_GRANTED or b is AX_NOT_GRANTED:
        return False
    return bool(_frameworks().cf.CFEqual(a, b))


class ElementSet:
    """Elements, each in it once, by whichever reference it came (:func:`same_element`).

    ``CFHash`` finds the few that can be the same one, so that a list of hundreds is not compared
    pair by pair. Each is held until :meth:`close`, for a freed one cannot be compared.
    """

    __slots__ = ("_held",)

    def __init__(self) -> None:
        self._held: "dict[int, list[Any]]" = {}

    def add(self, elem: Any) -> bool:
        """Put *elem* in. False when it was in it already, and for no element."""
        if not elem or elem is AX_NOT_GRANTED:
            return False
        alike = self._held.setdefault(int(_frameworks().cf.CFHash(elem)), [])
        if any(same_element(elem, other) for other in alike):
            return False
        alike.append(retain(elem))
        return True

    def close(self) -> None:
        """Let go of all that is in it."""
        for alike in self._held.values():
            release_all(alike)
        self._held = {}


#: How many elements have a number at one time. One that falls out gets another the next time.
MAX_NUMBERED = 64
_numbers = itertools.count(1)
_numbering = threading.Lock()


def element_number(elem: Any) -> "int | None":
    """The number that stands for *elem* on the driver seam, which carries data only.

    The same one each time for the same element (:func:`same_element`). Another one that took its
    place has another, however alike it is. The app is not asked.
    """
    if not elem or elem is AX_NOT_GRANTED:
        return None
    libs = _frameworks()
    with _numbering:
        kept = libs.numbered
        number = next((at for at, one in kept.items() if same_element(one, elem)), None)
        if number is None:
            number = next(_numbers)
            kept[number] = libs.cf.CFRetain(elem)
        kept.move_to_end(number)
        if len(kept) > MAX_NUMBERED:
            libs.cf.CFRelease(kept.popitem(last=False)[1])
    return number


def ax_frame(elem: Any) -> "tuple[float, float, float, float] | None":
    """``(x, y, width, height)`` of *elem* in TOP-LEFT SCREEN coordinates, or ``None``.

    ``AXPosition`` and ``AXSize`` come back as ``AXValue`` boxes rather than plain
    numbers, so each is type-checked (``AXValueGetType``) before it is unboxed into
    the matching struct — reading a ``CGPoint`` box into a ``CGSize`` buffer would
    transpose ``y`` into ``width`` and produce a plausible-looking wrong rect,
    which is the worst failure mode for a coordinate a click is aimed at.

    Returns ``None`` unless BOTH reads succeed. A partial frame is worse than no
    frame: the caller would have to invent the missing half, and every consumer
    (rendering, hit-testing, the click ladder) would then be reasoning about a
    rectangle that does not exist. Many elements legitimately have no geometry
    (a menu bar item of a background app, an off-screen row), so ``None`` is an
    ordinary answer and not an error.

    Top-left screen coordinates: this is the AX convention AND the convention this
    whole package uses, so no flip happens here. The window-relative conversion is
    the caller's job, because only the caller knows which window the element
    belongs to.
    """
    if not elem:
        return None
    point = _ax_value_point(elem, AX_POSITION)
    if point is None:
        return None
    size = _ax_value_size(elem, AX_SIZE)
    if size is None:
        return None
    return (point[0], point[1], size[0], size[1])


def _ax_value_point(elem: Any, name: str) -> "tuple[float, float] | None":
    """Unbox a ``CGPoint``-typed ``AXValue`` attribute, or ``None``."""
    out = CGPoint()
    if not _unbox_ax_value(elem, name, K_AX_VALUE_CG_POINT, out):
        return None
    return (float(out.x), float(out.y))


def _ax_value_size(elem: Any, name: str) -> "tuple[float, float] | None":
    """Unbox a ``CGSize``-typed ``AXValue`` attribute, or ``None``."""
    out = CGSize()
    if not _unbox_ax_value(elem, name, K_AX_VALUE_CG_SIZE, out):
        return None
    return (float(out.width), float(out.height))


def ax_range(elem: Any, name: str) -> "tuple[int, int] | None":
    """Where a ``CFRange``-typed ``AXValue`` attribute starts and its length, or ``None``."""
    out = CFRange()
    if not _unbox_ax_value(elem, name, K_AX_VALUE_CF_RANGE, out):
        return None
    return int(out.location), int(out.length)


def ax_range_length(elem: Any, name: str) -> "int | None":
    """The length of a ``CFRange``-typed ``AXValue`` attribute, or ``None``."""
    found = ax_range(elem, name)
    return None if found is None else found[1]


def _unbox_ax_value(elem: Any, name: str, want_type: int, out: Any) -> bool:
    """Read *name* off *elem* and unbox it into *out*, iff it really is *want_type*.

    Three checks, none of them optional:

    * the attribute read succeeded and returned something;
    * the something is an ``AXValue`` (``cf_is`` — an app may answer with a
      CFNumber or a string, and ``AXValueGetType`` on a non-``AXValue`` is
      undefined behaviour, not an error return);
    * the box's own type matches *want_type*, so the bytes land in the right
      struct fields.

    ``AXValueGetValue`` also returns false when the type disagrees, but relying on
    that alone would mean calling it on a pointer that may not be an ``AXValue``
    at all — the same class of crash ``cf_string_value``'s type guard exists to
    prevent.
    """
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or value is None:
            return False
        if not cf_is(value, type_ids().ax_value):
            return False
        libs = _frameworks()
        if int(libs.ax.AXValueGetType(value)) != want_type:
            return False
        return bool(libs.ax.AXValueGetValue(value, want_type, ctypes.byref(out)))


def ax_children(elem: Any, *, limit: int = 0) -> list[Any]:
    """The element's children as RETAINED references — caller must release.

    See :func:`ax_retained_elements` for why retaining is required rather than
    optional. Every caller passes the result to :func:`release_all` when done; a
    tree walk does so as it pops each node.
    """
    return ax_retained_elements(elem, "AXChildren", limit=limit)


def ax_retained_elements(elem: Any, name: str, *, limit: int = 0) -> list[Any]:
    """Read an element-array attribute (``AXChildren``, ``AXWindows``) as +1 refs.

    Two ownership rules collide here and both have to be honoured:

    * the ARRAY comes from a ``Copy`` call, so we own it and must release it;
    * its ELEMENTS are owned by the array, so they die with it.

    A caller that wants to keep a child after the array is gone must therefore
    ``CFRetain`` it. Verified live: a child read back its ``AXRole`` correctly after
    the parent array was released *because it had been retained* — without the
    retain that is a use-after-free in another process's accessibility client, which
    is a crash rather than an exception.

    So this returns +1 references and the caller MUST call :func:`release_all`.
    Each entry is also type-checked to be an ``AXUIElement``: a malformed app could
    answer with an array of strings, and performing an action on a CFString pointer
    is a segfault. Each one also gets its messaging timeout (:func:`ax_bound`).
    """
    libs = _frameworks()
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS:
            return []
        element_type = type_ids().ax_element
        return [
            ax_bound(libs.cf.CFRetain(item))
            for item in cf_array_items(value, limit=limit)
            if cf_is(item, element_type)
        ]


class AxRun(NamedTuple):
    """The part of an element array, one entry after the other, that is in view."""

    total: int
    start: int
    stop: int


#: The most entries of a list that are looked through for those in view, and the most of those.
MAX_ARRAY_SCAN = 10_000
MAX_ARRAY_PART = 512


def ax_visible_run(elem: Any, name: str, shown: str) -> "AxRun | None":
    """Where in *elem*'s array *name* the entries of its array *shown* stand.

    ``None`` without both, and when they are not one unbroken part of it. The places come
    from the two arrays (``CFEqual``), with no read of an entry.
    """
    with ax_owned_attr(elem, shown) as (seen, _err), ax_owned_attr(elem, name) as (value, _err):
        parts = cf_array_items(seen, limit=MAX_ARRAY_PART + 1)
        items = cf_array_items(value, limit=MAX_ARRAY_SCAN)
        if not 0 < len(parts) <= MAX_ARRAY_PART:
            return None
        start = next((at for at, item in enumerate(items) if same_element(item, parts[0])), None)
        if start is None or len(items) < start + len(parts):
            return None
        if not all(same_element(one, items[start + at]) for at, one in enumerate(parts)):
            return None
        total = int(_frameworks().cf.CFArrayGetCount(value))
        return AxRun(total, start, start + len(parts))


def ax_array_part(elem: Any, name: str, start: int, stop: int) -> "tuple[int, list[Any]]":
    """How long *elem*'s array *name* is, and its entries from *start* to before *stop*.

    They are +1 references, as from :func:`ax_retained_elements`. Fewer than asked for when
    the array ends before, or has an entry that is no element.
    """
    libs = _frameworks()
    with ax_owned_attr(elem, name) as (value, err):
        if err != AX_ERR_SUCCESS or not cf_is(value, type_ids().array):
            return 0, []
        total = int(libs.cf.CFArrayGetCount(value))
        items = (libs.cf.CFArrayGetValueAtIndex(value, at) for at in range(start, min(stop, total)))
        element = type_ids().ax_element
        return total, [ax_bound(libs.cf.CFRetain(item)) for item in items if cf_is(item, element)]


def retain(ref: Any) -> Any:
    """``CFRetain(ref)`` and return it — for a reference that must outlive its owner.

    Used when the walk hands one element back to its caller: the element belongs to
    a parent array the walk is about to release, and using it afterwards without a
    retain is a use-after-free in another process's accessibility client (a crash,
    not an exception). :data:`AX_NOT_GRANTED` is returned as it is: it owns nothing.
    """
    if not ref or ref is AX_NOT_GRANTED:
        return ref
    return _frameworks().cf.CFRetain(ref)


def ax_attr_error(elem: Any, name: str) -> "tuple[bool, int]":
    """``(present, ax_error)`` for an attribute, WITHOUT leaking the value.

    For the caller that only needs to distinguish *why* a read came back empty —
    ``-25204`` ("Electron has not opted in, retry") versus a genuinely absent
    attribute. Releasing here means the diagnostic path cannot become a leak of its
    own.
    """
    with ax_owned_attr(elem, name) as (value, err):
        return bool(value), err


def release_all(refs: "Sequence[Any]") -> None:
    """``CFRelease`` every non-NULL reference in *refs*.

    The counterpart to :func:`ax_retained_elements`. Kept as a named helper so the
    release side of the walk reads as deliberately as the retain side.
    :data:`AX_NOT_GRANTED` is skipped: nothing was created for it.
    """
    libs = _frameworks()
    for ref in refs:
        if ref and ref is not AX_NOT_GRANTED:
            libs.cf.CFRelease(ref)


def ax_actions(elem: Any, *, limit: int = 0) -> tuple[str, ...]:
    """The element's advertised action names, SANITIZED.

    Advisory only. A real ``AXScrollArea`` advertised ``AXScrollDownByPage`` and
    then returned ``-25205`` when asked to perform it, so every caller must try
    the action, check the error and fall back.

    Sanitized at this boundary — see :func:`_sanitize_action` — because an action
    name is arbitrary app-controlled text, not the ``AX*`` identifier one expects.
    ``()`` with no AX call for :data:`AX_NOT_GRANTED`.
    """
    if not elem or elem is AX_NOT_GRANTED or ax_read_timed_out():
        return ()
    libs = _frameworks()
    out = c_void_p()
    err = _timed_call(libs.ax.AXUIElementCopyActionNames, elem, ctypes.byref(out))
    if err != AX_ERR_SUCCESS:
        return ()
    try:
        names = [
            _sanitize_action(cf_string_value(item))
            for item in cf_array_items(out.value, limit=limit)
        ]
    finally:
        # ``Copy`` in the name => Create Rule => we own the array. The name strings
        # are decoded into Python above and belong to the array, so releasing it
        # here is the complete cleanup.
        if out.value:
            libs.cf.CFRelease(out.value)
    return tuple(name for name in names if name)


# Bounds for a sanitized action name. Real identifiers are short (``AXPress``,
# ``AXShowMenu``); the cap only bites on the app-generated descriptions below.
MAX_ACTION_NAME_LEN = 48


def _sanitize_action(name: str) -> str:
    """Collapse whitespace in an action name and clip it.

    **A live-data finding, and a real injection vector.** Action names are NOT
    guaranteed to be ``AX*`` identifiers — macOS Notes advertises
    ``'Name:remove pin\\nTarget:0x0\\nSelector:(null)'`` on its table rows, i.e. an
    app-generated description containing EMBEDDED NEWLINES.

    The rendered tree's structure IS its indentation, and the renderer joins action
    names into the element's line. An embedded newline therefore lets app content
    forge additional tree lines — fabricating elements with indices the model would
    then try to address. Values and titles are already collapsed when rendered;
    actions were not, and the safest place to fix it is here at the boundary that
    produces the data, so no downstream renderer has to remember.

    Clipped as well as collapsed: a 200-character action description crowds out
    the rest of the line for no informational gain.
    """
    flat = " ".join(name.split())
    return flat[:MAX_ACTION_NAME_LEN] if len(flat) > MAX_ACTION_NAME_LEN else flat


def ax_perform(elem: Any, action: str) -> int:
    """Perform a named accessibility action. Returns the raw AX error code.

    The RAW code is returned rather than a bool because the callers branch on it:
    ``-25205`` means "advertised but unsupported — use the fallback", while other
    codes are genuine failures whose number belongs in the error message so a
    support thread is diagnosable. ``-25211`` with no AX call for
    :data:`AX_NOT_GRANTED`.
    """
    if elem is AX_NOT_GRANTED:
        return AX_ERR_API_DISABLED
    if not elem:
        return AX_ERR_CANNOT_COMPLETE
    with cf_string(action) as name:
        if not name:
            return AX_ERR_CANNOT_COMPLETE
        return int(_frameworks().ax.AXUIElementPerformAction(elem, name))


def ax_perform_bounded(
    elem: Any, action: str, *, ask: "Callable[[], None]" = lambda: None
) -> "tuple[int, bool]":
    """Perform *action* under *elem*'s own messaging timeout: ``(ax_error, timed_out)``.

    The messaging timeout belongs to the element object it is set on. An element read
    out of the tree carries it from :func:`ax_bound`; this sets
    :data:`AX_MESSAGING_TIMEOUT_SECS` on *elem* again first, so an element from any other
    source does too, times the action on this module's monotonic clock, and classifies
    the answer with :func:`ax_timed_out`. A set that fails leaves *elem* on whatever timeout it had, and
    the classifier still reads the answer by the time the action took.

    ``timed_out`` means the action was sent and got no answer: the app may still have
    done it, so a caller must not send another one in its place.

    *ask* raises when the action may not be sent any more. It is asked last, once the timeout
    is set.
    """
    return _bounded(elem, lambda: ax_perform(elem, action), ask)


def ax_set_true_bounded(
    elem: Any, name: str, *, ask: "Callable[[], None]" = lambda: None
) -> "tuple[int, bool]":
    """:func:`ax_set_true` under *elem*'s own messaging timeout: ``(ax_error, timed_out)``.

    The write counterpart of :func:`ax_perform_bounded`, with the same *ask* and the same meaning
    of ``timed_out``: the write was sent and got no answer, so the app may still apply it.
    """
    return _bounded(elem, lambda: ax_set_true(elem, name), ask)


def ax_set_only_bounded(
    elem: Any, name: str, item: Any, *, ask: "Callable[[], None]" = lambda: None
) -> "tuple[int, bool]":
    """:func:`ax_set_true_bounded` for *name*, a list of elements: *item* becomes all of it."""

    def send() -> int:
        libs = _frameworks()
        # No callbacks: the array borrows *item*, and is gone before this returns.
        items = (c_void_p * 1)(item)
        array = c_void_p(libs.cf.CFArrayCreate(None, items, 1, None))
        with cf_string(name) as key:
            if not key or not array:
                release_all([array] if array else [])
                return AX_ERR_CANNOT_COMPLETE
            try:
                return int(libs.ax.AXUIElementSetAttributeValue(elem, key, array))
            finally:
                libs.cf.CFRelease(array)

    return _bounded(elem, send, ask)


def _bounded(elem: Any, send: "Callable[[], int]", ask: "Callable[[], None]") -> "tuple[int, bool]":
    """Run *send* under *elem*'s own messaging timeout, timed on this module's clock, and *ask*
    right before it."""
    if elem is AX_NOT_GRANTED:
        return AX_ERR_API_DISABLED, False
    if not elem:
        return AX_ERR_CANNOT_COMPLETE, False
    _frameworks().ax.AXUIElementSetMessagingTimeout(elem, c_float(AX_MESSAGING_TIMEOUT_SECS))
    ask()
    started = time.monotonic()
    err = send()
    return err, ax_timed_out(err, time.monotonic() - started)


def ax_set_str(elem: Any, name: str, value: str) -> int:
    """Set a string-valued AX attribute (the ``set_value`` primitive).

    ``-25211`` with no AX call for :data:`AX_NOT_GRANTED`.
    """
    if elem is AX_NOT_GRANTED:
        return AX_ERR_API_DISABLED
    if not elem:
        return AX_ERR_CANNOT_COMPLETE
    with cf_string(name) as key:
        if not key:
            return AX_ERR_CANNOT_COMPLETE
        with cf_string(value) as payload:
            if not payload:
                return AX_ERR_CANNOT_COMPLETE
            return int(_frameworks().ax.AXUIElementSetAttributeValue(elem, key, payload))


def ax_set_range(elem: Any, name: str, at: int, length: int) -> int:
    """Set a ``CFRange``-typed AX attribute, such as the caret of a text field.

    ``-25211`` with no AX call for :data:`AX_NOT_GRANTED`.
    """
    if elem is AX_NOT_GRANTED:
        return AX_ERR_API_DISABLED
    if not elem:
        return AX_ERR_CANNOT_COMPLETE
    libs = _frameworks()
    span = CFRange(at, length)
    with cf_string(name) as key:
        box = c_void_p(libs.ax.AXValueCreate(K_AX_VALUE_CF_RANGE, ctypes.byref(span)))
        if not key or not box:
            release_all([box] if box else [])
            return AX_ERR_CANNOT_COMPLETE
        try:
            return int(libs.ax.AXUIElementSetAttributeValue(elem, key, box))
        finally:
            libs.cf.CFRelease(box)


def ax_set_true(elem: Any, name: str) -> int:
    """Set a boolean AX attribute to ``kCFBooleanTrue``.

    Used for ``AXManualAccessibility`` (the Electron opt-in) and ``AXFocused``
    (so typed keystrokes land in the addressed field rather than wherever the
    target app last had focus).
    """
    return ax_set_bool(elem, name, True)


def ax_set_bool(elem: Any, name: str, value: bool) -> int:
    """Set a boolean AX attribute. ``-25211`` with no AX call for :data:`AX_NOT_GRANTED`."""
    if elem is AX_NOT_GRANTED:
        return AX_ERR_API_DISABLED
    if not elem:
        return AX_ERR_CANNOT_COMPLETE
    with cf_string(name) as key:
        if not key:
            return AX_ERR_CANNOT_COMPLETE
        flag = cf_true() if value else cf_false()
        return int(_frameworks().ax.AXUIElementSetAttributeValue(elem, key, flag))


def ax_is_process_trusted() -> bool:
    """``AXIsProcessTrusted()``: the grant of the app macOS holds responsible for this process.

    Never prompts: as this process's first trust check it shows nothing and lists the
    app in System Settings > Accessibility, switched off. The send gate's in-process
    read (:func:`accessibility_trusted`) and the advisory probes' read
    (:mod:`permissions`), which nothing gates on.
    """
    return bool(_frameworks().ax.AXIsProcessTrusted())


def ax_window_id(window: Any) -> int:
    """The CoreGraphics window id for an AX window element, or ``0``.

    Correlating the two window namespaces is a CORRECTNESS requirement.
    ``AXWindows`` and the CoreGraphics window list are independently ordered:
    verified live on Notes, ``AXWindows[0]`` was an ``AXDialog`` with an empty
    title exposing 3 nodes, while the frontmost CG window was the real 103-node
    document window. Walking one and capturing the other would hand the model a
    tree and a screenshot of DIFFERENT WINDOWS — a silent, confidently-wrong
    observation, which is worse than an error.

    Returns ``0`` when the private symbol is unavailable or the element is not a
    window (AX answers ``-25201`` for the application element, verified). Callers
    fall back to matching on title/``AXMain``. ``0`` with no call for
    :data:`AX_NOT_GRANTED`.
    """
    if window is AX_NOT_GRANTED:
        return 0
    getter = ax_get_window_function()
    if getter is None or not window or ax_read_timed_out():
        return 0
    out = c_uint32(0)
    if _timed_call(getter, window, ctypes.byref(out)) != AX_ERR_SUCCESS:
        return 0
    return int(out.value)


#: The third part of an element's token: the letters ``coco``, which every app has there.
_TOKEN_MARK = 0x636F636F
#: An app counts its elements up from a small number, its windows among the first.
_TOKEN_NUMBERS = 1000
#: Every number was asked for in 32 to 54 ms with TextEdit, and in 106 ms the first time.
_TOKEN_SECS = 0.1


def ax_windows_by_id(pid: int, window_ids: "Iterable[int]") -> "dict[int, Any]":
    """Windows of *pid* by their CoreGraphics id, also those that its ``AXWindows`` leaves out.

    **CALLER OWNS every element** (:func:`release_all`). The app is asked for its elements by
    number until all of *window_ids* are there, for :data:`_TOKEN_SECS` at most. One counts
    only when it is a window and has the id and the pid that were asked for, so what comes back
    is never another one. Empty without the private symbol, or without the grant.
    """
    libs, make, wanted = _frameworks(), ax_from_token_function(), set(window_ids)
    found: dict[int, Any] = {}
    if make is None or pid <= 0 or not wanted or not _may_send():
        return found
    ends = time.monotonic() + _TOKEN_SECS
    for number in range(_TOKEN_NUMBERS):
        left = ends - time.monotonic()
        if len(found) == len(wanted) or left <= 0 or ax_read_timed_out():
            break
        element = c_void_p(_ax_from_token(libs, make, pid, number))
        if not element:
            continue
        libs.ax.AXUIElementSetMessagingTimeout(element, c_float(left))
        # A control answers with the id of the window it is in, so the role counts too.
        window_id = ax_window_id(element)
        known = window_id in wanted and window_id not in found and ax_pid(element) == pid
        if known:
            left = max(0.001, ends - time.monotonic())  # 0 would mean the default of macOS
            libs.ax.AXUIElementSetMessagingTimeout(element, c_float(left))
        if known and ax_str(element, AX_ROLE) == AX_WINDOW:
            found[window_id] = ax_bound(element)
        else:
            libs.cf.CFRelease(element)
    return found


def _ax_from_token(libs: Any, make: Any, pid: int, number: int) -> Any:
    parts = ((pid, 4), (0, 4), (_TOKEN_MARK, 4), (number, 8))
    raw = b"".join(value.to_bytes(size, "little") for value, size in parts)
    data = c_void_p(libs.cf.CFDataCreate(None, raw, len(raw)))
    if not data:
        return None
    try:
        return make(data)
    finally:
        libs.cf.CFRelease(data)


# ── The system-wide hit test, for the real-pointer guard ──


@dataclass(frozen=True)
class AXHit:
    """What accessibility names at a screen point: the element's pid and its window.

    ``window_id`` is the CoreGraphics id of the element's window. It is ``0`` when the
    element belongs to a pid other than the one asked about (its window is not read),
    when no window can be resolved for it, or when ``_AXUIElementGetWindow`` is
    unavailable, and the guard refuses a grant on ``0``.
    """

    pid: int
    window_id: int = 0


@contextmanager
def ax_system_wide() -> Iterator[Any]:
    """The system-wide ``AXUIElement``, released on exit. **Never given a timeout.**

    ``AXUIElementCreateSystemWide`` is a Create-Rule call (+1), so the element is
    released in ``finally``. No messaging timeout is set on it, deliberately:
    ``AXUIElement.h`` makes a timeout set on the system-wide element the default for
    every element in the process, so setting one here would change the timeout of
    every snapshot read the gateway makes. A hit test therefore runs under the process
    default, while each application element keeps the :data:`AX_MESSAGING_TIMEOUT_SECS`
    that :func:`ax_app_element` sets on it.

    :data:`AX_NOT_GRANTED`, with nothing created, while :func:`_may_send` says no.
    """
    libs = _frameworks()
    if not _may_send():
        yield AX_NOT_GRANTED
        return
    elem = c_void_p(libs.ax.AXUIElementCreateSystemWide())
    try:
        yield elem
    finally:
        if elem:
            libs.cf.CFRelease(elem)


def ax_pid(elem: Any) -> int:
    """The process of *elem*, or 0. The element holds it, so no app is asked."""
    owner = c_int32(0)
    if not elem or elem is AX_NOT_GRANTED:
        return 0
    err = int(_frameworks().ax.AXUIElementGetPid(elem, ctypes.byref(owner)))
    return int(owner.value) if err == AX_ERR_SUCCESS else 0


def ax_element_at(system_wide: Any, x: float, y: float, pid: int) -> "AXHit | None":
    """What accessibility names at screen point ``(x, y)``, or ``None``.

    ``AXUIElementCopyElementAtPosition`` on *system_wide* (from :func:`ax_system_wide`),
    then ``AXUIElementGetPid`` on the element it copies out. ``None`` on any AX error
    or a NULL element: the Dock's edge band answers ``kAXErrorNoValue``, and the guard
    refuses on ``None``. The copied element is Create-Rule (+1) and is released here.

    The element's window is read only when the element belongs to *pid*, so a point over
    another app costs no further call into that app: its ``AXWindow`` attribute, which
    must be an element, then :func:`ax_window_id`. An element without an ``AXWindow``
    is asked for its own window id, which is what a window element answers.
    ``None`` with no AX call for :data:`AX_NOT_GRANTED`, the answer to the
    ``kAXErrorAPIDisabled`` macOS gives a process without the grant.
    """
    element = _copied_at(system_wide, x, y)
    if element is None:
        return None
    libs = _frameworks()
    try:
        owner = c_int32(0)
        if int(libs.ax.AXUIElementGetPid(element, ctypes.byref(owner))) != AX_ERR_SUCCESS:
            return None
        hit_pid = int(owner.value)
        if hit_pid != int(pid):
            return AXHit(pid=hit_pid)
        return AXHit(pid=hit_pid, window_id=_hit_window_id(element))
    finally:
        libs.cf.CFRelease(element)


def ax_app_element_at(elem: Any, x: float, y: float, window_id: int) -> Any:
    """The element of *elem*'s app at screen point ``(x, y)`` as a RETAINED reference.

    ``AXUIElement.h`` restricts a hit test asked of an application element to that
    application, so a window of another app over the point does not answer for it.
    ``None`` when nothing answers, or when the element is not in the window *window_id*:
    the app's own topmost window at the point can be another one.
    """
    element = _copied_at(elem, x, y)
    if element is None:
        return None
    if not window_id or _hit_window_id(element) != window_id:
        release_all([element])
        return None
    return element


def _copied_at(root: Any, x: float, y: float) -> Any:
    """``AXUIElementCopyElementAtPosition`` on *root*: the element, +1 and bound before anything
    is read of it (:func:`ax_bound`), or ``None``."""
    if not root or root is AX_NOT_GRANTED:
        return None
    out = c_void_p()
    # Not through ``_timed_call``, which sets a timeout: on the system-wide element that
    # would be every client's default (:func:`ax_system_wide`).
    err = int(
        _frameworks().ax.AXUIElementCopyElementAtPosition(
            root, c_float(float(x)), c_float(float(y)), ctypes.byref(out)
        )
    )
    return ax_bound(out.value) if err == AX_ERR_SUCCESS and out.value else None


def _hit_window_id(element: Any) -> int:
    """The CoreGraphics id of the window *element* is in, or ``0``.

    Its ``AXWindow`` when it has one, type-checked as an element before it is used; a
    value of any other type answers ``0`` rather than being handed to
    ``_AXUIElementGetWindow``. Without an ``AXWindow``, the element's own id.
    """
    with ax_owned_attr(element, AX_WINDOW) as (window, err):
        if err == AX_ERR_SUCCESS and window:
            if not cf_is(window, type_ids().ax_element):
                return 0
            return ax_window_id(ax_bound(window))
    return ax_window_id(element)
