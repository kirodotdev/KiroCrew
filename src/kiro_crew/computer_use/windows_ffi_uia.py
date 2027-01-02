"""UI Automation elements in :mod:`kiro_crew.computer_use.windows_ffi`: reading, acting, walking.

VARIANT and BSTR marshalling and the property reads built on it, including the fail-closed
:func:`is_secure_element`; the control-pattern ladder, keyboard focus and
:func:`element_from_hwnd`; and the bounded walk over a UI Automation cache request
(:func:`create_cache_request`, :func:`walk_bounded`, :func:`cached_prop`) with the budgets
that bound it.

Each write asks ``served_call.check`` right before its native call, after its own reads: a
read can wait for the app, and a person can press Stop meanwhile.

:mod:`kiro_crew.computer_use.windows_ffi` stays the import path and the patch surface for
every name defined here.
"""

from __future__ import annotations

import ctypes
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence

from kiro_crew.computer_use import served_call, walk_stop
from kiro_crew.computer_use.types import ComputerUseError, ComputerUseUnsupported
from kiro_crew.computer_use.windows_ffi_com import (
    E_ACCESSDENIED,
    S_OK,
    UIA_E_TIMEOUT,
    VARIANT,
    VT_ARRAY_I4,
    VT_ARRAY_R8,
    VT_BOOL,
    VT_BSTR,
    VT_EMPTY,
    VT_I2,
    VT_I4,
    VT_I8,
    VT_NULL,
    VT_R8,
    VT_UNKNOWN,
    AutomationElementMode_Full,
    ExpandCollapseState_LeafNode,
    ScrollAmount_NoAmount,
    TreeScope_Subtree,
    UIA_BoundingRectanglePropertyId,
    UIA_ControlTypePropertyId,
    UIA_ExpandCollapseExpandCollapseStatePropertyId,
    UIA_ExpandCollapsePatternId,
    UIA_HasKeyboardFocusPropertyId,
    UIA_InvokePatternId,
    UIA_IsEnabledPropertyId,
    UIA_IsExpandCollapsePatternAvailablePropertyId,
    UIA_IsInvokePatternAvailablePropertyId,
    UIA_IsPasswordPropertyId,
    UIA_IsScrollPatternAvailablePropertyId,
    UIA_IsSelectionItemPatternAvailablePropertyId,
    UIA_IsTogglePatternAvailablePropertyId,
    UIA_LegacyIAccessiblePatternId,
    UIA_NamePropertyId,
    UIA_NativeWindowHandlePropertyId,
    UIA_RuntimeIdPropertyId,
    UIA_ScrollPatternId,
    UIA_ScrollPatternNoScroll,
    UIA_SelectionItemIsSelectedPropertyId,
    UIA_SelectionItemPatternId,
    UIA_TogglePatternId,
    UIA_ToggleToggleStatePropertyId,
    UIA_ValueIsReadOnlyPropertyId,
    UIA_ValuePatternId,
    UIA_ValueValuePropertyId,
    _libraries,
    held_automation,
    logger,
    release,
    release_all,
    vcall,
)

# ── Timeouts ──


class UiaTimedOut(ComputerUseError):
    """A read into a provider got no answer before the client's timeout.

    Only a client with the timeouts (:func:`windows_ffi_com.automation`) returns
    ``UIA_E_TIMEOUT``, so on the ``CUIAutomation`` client nothing raises this.

    Raised by the reads an action or a walk makes BEFORE it sends anything: resolving
    the window, a cache refresh, a live property, a pattern lookup, a point click's hit
    test and its climb, and the read-only, enabled and scroll-position pre-reads. The
    caller refuses the call as not responding, because nothing was sent. The reads after
    an action that can raise it are caught by their callers: a scroll's position after
    its pages, which reports that the app stopped answering, what a drop-down shows after
    a write, and whether a field masks its value once it has the focus. An action's own
    HRESULT is never raised: an action that times out may have landed, so its
    ``UIA_E_TIMEOUT`` is returned like any other verdict.
    """


def _answered(hr: int, what: str) -> int:
    """*hr*, unless it is :data:`UIA_E_TIMEOUT`, which raises :class:`UiaTimedOut`."""
    if hr == UIA_E_TIMEOUT:
        raise UiaTimedOut(f"{what} got no answer within the UI Automation timeout")
    return hr


# ── VARIANT / BSTR ──


def bstr_value(ptr: Any) -> str:
    """Copy a BSTR into a Python ``str``.

    Length comes from ``SysStringLen`` rather than a NUL scan: a BSTR carries its
    length, may contain an embedded NUL, and a scan would silently truncate.
    """
    if not ptr:
        return ""
    libs = _libraries()
    length = int(libs["oleaut32"].SysStringLen(ptr))
    if length <= 0:
        return ""
    return ctypes.wstring_at(ptr, length)


def variant_value(var: VARIANT) -> Any:
    """Decode a VARIANT, copying any string out BEFORE the caller clears it.

    Returns ``None`` for ``VT_EMPTY``/``VT_NULL``. A ``VT_UNKNOWN`` yields the
    raw pointer, which is what the reserved "not supported" sentinel comparison
    needs.
    """
    vt = var.vt
    if vt == VT_BOOL:
        # VARIANT_BOOL TRUE is -1, not 1 — test against zero, never equality.
        return var.u.boolVal != 0
    if vt == VT_I4:
        return int(var.u.lVal)
    if vt == VT_I2:
        return int(var.u.iVal)
    if vt == VT_I8:
        return int(var.u.llVal)
    if vt == VT_R8:
        return float(var.u.dblVal)
    if vt == VT_BSTR:
        return bstr_value(var.u.bstrVal)
    if vt == VT_ARRAY_R8:
        # BoundingRectangle. The SAFEARRAY* lives in the union's pointer slot.
        return _safearray_numbers(var.u.punkVal, ctypes.c_double)
    if vt == VT_ARRAY_I4:
        return _safearray_numbers(var.u.punkVal, ctypes.c_int32)
    if vt == VT_UNKNOWN:
        return var.u.punkVal
    if vt in (VT_EMPTY, VT_NULL):
        return None
    return None


#: The most numbers one property gives. A rectangle has 4, and a runtime id a handful.
MAX_NUMBERS = 64


def _safearray_numbers(arr: Any, kind: Any) -> "list[Any] | None":
    """Copy a ONE-dimensional SAFEARRAY of *kind*, its C number type, into a Python list.

    The array's own RANK and bounds are both queried rather than assumed to be a
    ``[0, 3]`` vector: a provider that returns a differently-shaped array must
    underflow to ``None``, never make ``SafeArrayGetElement`` read past the end
    into the target process's memory.

    The rank check is not redundant with the bounds check, and it is the one that
    guards the read below. ``rgIndices`` must hold one ``LONG`` per DIMENSION, so a
    single ``c_long`` handed to a 2-D array makes the callee read 8 bytes from a
    4-byte object — 4 bytes of adjacent heap, used as the second index. The bounds
    calls do not catch it: they are asked about dimension 1 only and both return
    ``S_OK`` on a 2-D array, so they bound the element COUNT while the RANK is what
    is wrong.

    An array of more than :data:`MAX_NUMBERS` is ``None`` too, before any of it is copied: the
    provider is another program, and what it answers can be kept while a card is open.

    Ownership stays with the VARIANT — ``VariantClear`` frees the array — so nothing
    is released here.
    """
    if not arr:
        return None
    libs = _libraries()
    if int(libs["oleaut32"].SafeArrayGetDim(arr)) != 1:
        return None
    lower, upper = ctypes.c_long(), ctypes.c_long()
    if libs["oleaut32"].SafeArrayGetLBound(arr, 1, ctypes.byref(lower)) != S_OK:
        return None
    if libs["oleaut32"].SafeArrayGetUBound(arr, 1, ctypes.byref(upper)) != S_OK:
        return None
    if upper.value - lower.value >= MAX_NUMBERS:
        return None
    out: list[Any] = []
    value = kind()
    for i in range(lower.value, upper.value + 1):
        index = ctypes.c_long(i)
        if (
            libs["oleaut32"].SafeArrayGetElement(arr, ctypes.byref(index), ctypes.byref(value))
            != S_OK
        ):
            return None
        out.append(value.value)
    return out


@contextmanager
def _variant() -> Iterator[VARIANT]:
    """An initialized VARIANT that is always cleared."""
    libs = _libraries()
    var = VARIANT()
    libs["oleaut32"].VariantInit(ctypes.byref(var))
    try:
        yield var
    finally:
        libs["oleaut32"].VariantClear(ctypes.byref(var))


def prop_value_ex(elem: Any, prop_id: int) -> "tuple[int, int, Any]":
    """Read one live property WITHOUT the default-value substitution.

    Returns ``(hresult, vt, decoded value)``. The plain read folds "this provider
    does not implement the property" into the property's DEFAULT, so an
    unsupported boolean is indistinguishable from ``False``. Only this form can
    tell them apart, by returning the reserved not-supported sentinel — which is
    why the secure decision uses it.

    Raises :class:`UiaTimedOut` when the provider does not answer in time.
    """
    with _variant() as var:
        hr = int(
            vcall(elem, "IUIAutomationElement", "GetCurrentPropertyValueEx")(
                elem, prop_id, True, ctypes.byref(var)
            )
        )
        _answered(hr, "a property read")
        return hr, int(var.vt), (variant_value(var) if hr == S_OK else None)


def runtime_id(elem: Any) -> "tuple[int, ...] | None":
    """What UI Automation tells *elem* from every other element by, now, or ``None``.

    Raises :class:`UiaTimedOut` when the provider does not answer in time.
    """
    _hr, vt, value = prop_value_ex(elem, UIA_RuntimeIdPropertyId)
    return tuple(value) if vt == VT_ARRAY_I4 and value else None


def is_secure_element(elem: Any) -> bool:
    """Whether *elem* is a masked (password) field. **Fails CLOSED.**

    THE security-critical read in this module: three separate floors key off it —
    value redaction, keyboard-input refusal, and whole-window screenshot
    suppression — so a wrong answer defeats all three at once.

    Only an explicit, supported, LIVE ``VARIANT_BOOL`` False is treated as plain.
    Everything else means "the provider did not tell me this is safe", which is
    not "this is safe"::

        read fails                          -> secure
        reserved not-supported sentinel     -> secure
        type is not VT_BOOL                 -> secure
        boolean is true                     -> secure
        supported, explicit False           -> plain

    **Read LIVE, never from a cached walk.** A field can flip from plain to
    password on the application's own timer with no user input, and a cached
    verdict then reports False while the cache still holds the CLEARTEXT.

    A caveat this function cannot fix, stated so a caller does not over-trust it:
    the property means "framework-masked", NOT "holds a secret". A CSS
    ``-webkit-text-security`` input and a ``contenteditable`` div both report
    plain while exposing their contents, so the content-based redaction
    downstream stays mandatory.

    A read that times out raises :class:`UiaTimedOut` rather than answering: the
    caller refuses the whole call as not responding, which sends nothing and so is
    at least as closed as "secure".
    """
    try:
        hr, vt, value = prop_value_ex(elem, UIA_IsPasswordPropertyId)
    except UiaTimedOut:
        raise
    except Exception:
        logger.debug("secure-flag read raised; treating as secure", exc_info=True)
        return True
    if hr != S_OK:
        return True
    if vt == VT_UNKNOWN:
        # The reserved sentinel: the provider does not implement the property.
        return True
    if vt != VT_BOOL:
        return True
    return bool(value)


def element_window_handle(elem: Any) -> "int | None":
    """The window handle *elem* stands for, read LIVE: 0 when it has none, ``None`` unread.

    Masked to 32 bits, the bits a window handle carries, so a handle the property reports
    as a negative ``VT_I4`` compares equal to the same handle read from ``GetAncestor``. A
    provider that does not implement the property answers the not-supported sentinel,
    which means the element has no window of its own.
    """
    try:
        hr, vt, value = prop_value_ex(elem, UIA_NativeWindowHandlePropertyId)
    except Exception:
        logger.debug("window handle read raised", exc_info=True)
        return None
    if hr == S_OK and vt == VT_UNKNOWN:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value & 0xFFFFFFFF


# ── Control patterns: element-addressed input ──


def pattern(elem: Any, pattern_id: int) -> "Any | None":
    """The requested control pattern on *elem*, or ``None`` when unsupported.

    ``None`` for "this element does not implement that pattern" is the normal,
    expected answer — it is what makes the action ladder a ladder — so an
    unsupported pattern is not an error and is not logged as one. The caller owns
    the returned reference and must :func:`release` it.

    A lookup that times out raises :class:`UiaTimedOut` instead. Read as
    "unsupported" it would send the ladder on to a different gesture on a provider
    that never said it lacks this one.
    """
    out = ctypes.c_void_p()
    try:
        hr = int(
            vcall(elem, "IUIAutomationElement", "GetCurrentPattern")(
                elem, pattern_id, ctypes.byref(out)
            )
        )
    except Exception:
        logger.debug("GetCurrentPattern(%d) raised", pattern_id, exc_info=True)
        return None
    _answered(hr, "a pattern lookup")
    if hr != S_OK or not out:
        return None
    return out


def pattern_action(elem: Any, pattern_id: int, iface: str, method: str) -> "int | None":
    """Invoke a no-argument pattern method. Returns its HRESULT, or ``None``.

    ``None`` means the pattern is not supported, which the ladder reads as "try the
    next rung"; an ``int`` means the method RAN and its HRESULT is the verdict. The
    two must not collapse: a failed invoke that looked unsupported would fall
    through and perform a DIFFERENT gesture than the one the caller asked for.

    **The call is bounded by the client's transaction timeout, where the system's
    client supports it.** ctypes releases the GIL for the duration of a C call, so an
    unresponsive target parks the calling worker with no interruption path. There the
    client (``windows_ffi_com.automation``) is ``CUIAutomation8`` asked for
    ``IUIAutomation2`` with ``put_TransactionTimeout`` set, so a provider that stops
    answering returns ``UIA_E_TIMEOUT`` after ``UIA_TRANSACTION_TIMEOUT_MS``; on the
    fallback ``CUIAutomation`` client it holds the worker until it answers. Whether the
    timeout also ends an ``Invoke`` whose provider pumps a modal inside it has not been
    measured; such a call would hold its worker until the dialog closed. The HRESULT
    is returned like any other, never raised: the provider may have performed the
    action before it stopped answering, so the driver reports the call as done and
    unconfirmed rather than refused.

    Do NOT add a watchdog thread that abandons the call: an abandoned COM call still
    holds its apartment, so the thread never returns and the "timeout" would only hide
    the leak.
    """
    pat = pattern(elem, pattern_id)
    if pat is None:
        return None
    try:
        served_call.check()
        return int(vcall(pat, iface, method)(pat))
    finally:
        release(pat)


def invoke_element(elem: Any) -> "int | None":
    """``InvokePattern.Invoke`` — the primary press. Needs no pointer and no focus."""
    return pattern_action(elem, UIA_InvokePatternId, "IUIAutomationInvokePattern", "Invoke")


def toggle_element(elem: Any) -> "int | None":
    """``TogglePattern.Toggle`` — a checkbox/radio press.

    Deliberately NOT a fallback for a failed :func:`invoke_element`: toggling
    flips state relative to whatever it is now, so retrying a toggle whose
    HRESULT was lost can leave the control where it started while reporting
    success. It is a rung reached only when Invoke is UNSUPPORTED.
    """
    return pattern_action(elem, UIA_TogglePatternId, "IUIAutomationTogglePattern", "Toggle")


def select_element(elem: Any) -> "int | None":
    """``SelectionItemPattern.Select`` — select a list/tab/tree item."""
    return pattern_action(
        elem, UIA_SelectionItemPatternId, "IUIAutomationSelectionItemPattern", "Select"
    )


def do_default_action(elem: Any) -> "int | None":
    """``LegacyIAccessiblePattern.DoDefaultAction`` — the ladder's LAST rung.

    Present on nearly every node of a real Win32 tree, which is exactly why it is
    last: it performs whatever the provider calls its default action, which is less
    specific than the pattern rungs above it. Only ``DoDefaultAction`` is reachable
    here — this interface's ``SetValue`` is deliberately unbound, since it would be
    an un-gated write path around ``ValuePattern`` and the secure-field check.
    """
    return pattern_action(
        elem,
        UIA_LegacyIAccessiblePatternId,
        "IUIAutomationLegacyIAccessiblePattern",
        "DoDefaultAction",
    )


def set_element_value(elem: Any, value: str) -> "int | None":
    """``ValuePattern.SetValue`` — write a field WITHOUT focus or the pointer.

    Returns the HRESULT, or ``None`` when the element has no ValuePattern. The
    read-only flag is checked FIRST and reported as a distinct refusal: a
    ``SetValue`` on a read-only field returns a failure the caller cannot
    distinguish from "the provider rejected the text", and a model told only
    "failed" retries the same call.
    """
    pat = pattern(elem, UIA_ValuePatternId)
    if pat is None:
        return None
    try:
        read_only = ctypes.c_int()
        hr = int(
            vcall(pat, "IUIAutomationValuePattern", "get_CurrentIsReadOnly")(
                pat, ctypes.byref(read_only)
            )
        )
        _answered(hr, "the read-only check")
        if hr == S_OK and read_only.value:
            return E_ACCESSDENIED
        # A REAL BSTR, allocated by the OS. ``SetValue`` takes a length-prefixed
        # BSTR, and a bare ``LPCWSTR`` makes a provider's own ``SysStringLen`` read
        # the 4 bytes before the buffer as the length — measured at 282 for an
        # 11-character string, which writes ~540 bytes of adjacent process heap into
        # the field. Freed unconditionally: the callee copies what it needs.
        libs = _libraries()
        bstr = libs["oleaut32"].SysAllocString(value)
        if not bstr:
            raise ComputerUseUnsupported("SysAllocString failed (out of memory)")
        try:
            served_call.check()
            return int(vcall(pat, "IUIAutomationValuePattern", "SetValue")(pat, bstr))
        finally:
            libs["oleaut32"].SysFreeString(bstr)
    finally:
        release(pat)


def expand_collapse_state(elem: Any) -> "int | None":
    """``ExpandCollapseState``, or ``None`` when the pattern is absent."""
    pat = pattern(elem, UIA_ExpandCollapsePatternId)
    if pat is None:
        return None
    try:
        out = ctypes.c_int()
        hr = int(
            vcall(
                pat,
                "IUIAutomationExpandCollapsePattern",
                "get_CurrentExpandCollapseState",
            )(pat, ctypes.byref(out))
        )
        _answered(hr, "the expand state read")
        return int(out.value) if hr == S_OK else None
    finally:
        release(pat)


def expand_element(elem: Any, *, expand: bool) -> "int | None":
    """``ExpandCollapsePattern.Expand``/``Collapse``.

    A ``LeafNode`` is refused rather than attempted: the control cannot expand at
    all, and the provider's own error for that case is indistinguishable from a
    transient failure.
    """
    state = expand_collapse_state(elem)
    if state == ExpandCollapseState_LeafNode:
        return E_ACCESSDENIED
    return pattern_action(
        elem,
        UIA_ExpandCollapsePatternId,
        "IUIAutomationExpandCollapsePattern",
        "Expand" if expand else "Collapse",
    )


def scroll_element(elem: Any, *, horizontal: int, vertical: int) -> "int | None":
    """``ScrollPattern.Scroll`` on one or both axes.

    BOTH axes go in one call, so an axis the caller is not moving must be passed
    :data:`ScrollAmount_NoAmount` — a zero there is ``LargeDecrement`` and would
    scroll the other axis backwards.

    An axis that does not scroll is refused rather than attempted: ``ScrollPercent``
    reports :data:`UIA_ScrollPatternNoScroll` for it, and asking a non-scrolling
    axis to move returns a failure a model reads as "retry".
    """
    pat = pattern(elem, UIA_ScrollPatternId)
    if pat is None:
        return None
    try:
        wanted = "get_CurrentVerticalScrollPercent"
        if horizontal != ScrollAmount_NoAmount:
            wanted = "get_CurrentHorizontalScrollPercent"
        percent = ctypes.c_double()
        hr = int(vcall(pat, "IUIAutomationScrollPattern", wanted)(pat, ctypes.byref(percent)))
        _answered(hr, "the scroll position read")
        if hr == S_OK and percent.value == UIA_ScrollPatternNoScroll:
            return E_ACCESSDENIED
        served_call.check()
        return int(vcall(pat, "IUIAutomationScrollPattern", "Scroll")(pat, horizontal, vertical))
    finally:
        release(pat)


def scroll_percent(elem: Any, *, horizontal: bool) -> "tuple[int, float] | None":
    """``ScrollPattern``'s current percent on one axis, as ``(HRESULT, percent)``.

    ``None`` when *elem* answers that it implements no ``ScrollPattern`` (``S_OK`` with
    no pattern). A pattern fetch that FAILS is a failed read, ``(HRESULT,
    UIA_ScrollPatternNoScroll)``, not "no pattern" as :func:`pattern` reports it: an
    element torn down or timing out says nothing about whether it scrolls, and the
    caller must not pass over a scroller it could not read. The percent is 0 to 100,
    or :data:`UIA_ScrollPatternNoScroll` for an axis that does not scroll, and means
    something only when the HRESULT is ``S_OK``. A read, so it changes nothing. Either
    call timing out raises :class:`UiaTimedOut`.
    """
    pat = ctypes.c_void_p()
    hr = int(
        vcall(elem, "IUIAutomationElement", "GetCurrentPattern")(
            elem, UIA_ScrollPatternId, ctypes.byref(pat)
        )
    )
    _answered(hr, "the scroll pattern lookup")
    if hr != S_OK:
        return hr, UIA_ScrollPatternNoScroll
    if not pat:
        return None
    try:
        wanted = "get_CurrentVerticalScrollPercent"
        if horizontal:
            wanted = "get_CurrentHorizontalScrollPercent"
        percent = ctypes.c_double()
        hr = int(vcall(pat, "IUIAutomationScrollPattern", wanted)(pat, ctypes.byref(percent)))
        _answered(hr, "the scroll position read")
        return hr, float(percent.value)
    finally:
        release(pat)


def element_has_focus(elem: Any) -> bool:
    """Whether *elem* holds keyboard focus RIGHT NOW. **Fails CLOSED.**

    Read live rather than from the walk's cache, and read at all because
    ``SetFocus`` returning ``S_OK`` means the REQUEST was accepted — not that focus
    moved. A container can hand focus to a child, a dialog can pull it back, and both
    answer success.

    Only an explicit, supported ``VARIANT_BOOL`` True counts. Anything else — a failed
    read, the reserved not-supported sentinel, an unexpected type — is "I cannot prove
    this element has focus", which is not "it does". ``SendInput`` follows whatever
    holds focus, so a wrong answer here delivers keystrokes to a control the policy
    check never inspected.

    A read that times out answers False too, and is not raised: this read follows the
    ``SetFocus`` request, which may already have moved focus, so the caller must
    report that rather than a refusal that says nothing was sent.
    """
    try:
        hr, vt, value = prop_value_ex(elem, UIA_HasKeyboardFocusPropertyId)
    except Exception:
        logger.debug("focus read raised; treating as not focused", exc_info=True)
        return False
    if hr != S_OK or vt != VT_BOOL:
        return False
    return bool(value)


def set_element_focus(elem: Any) -> int:
    """``IUIAutomationElement::SetFocus``. Returns the HRESULT.

    **This is the one observation-adjacent call that takes the operator's keyboard
    focus**, so it is never called to "aim" an element-addressed action: the pattern
    rungs above need no focus, and calling this first would move the caret for a
    gesture that did not require it. It exists for the keyboard verbs, which have
    no focus-free route on Windows at all.
    """
    served_call.check()
    return int(vcall(elem, "IUIAutomationElement", "SetFocus")(elem))


def element_from_hwnd(hwnd: int) -> Any:
    """Resolve a top-level window handle to its UIA element.

    The handle crosses as ``c_void_p``: a bare Python int is marshalled as a
    32-bit C int and truncated. A NULL or failed result is a hard error rather
    than a fallback to the desktop root — a desktop-scoped element would walk
    every application's tree while looking like it worked. Where the client has the
    timeouts (:func:`windows_ffi_com.automation`), a window that does not answer ends
    the call at the connection timeout: ``UIA_E_TIMEOUT`` raises :class:`UiaTimedOut`,
    and any other failure (``HRESULT_FROM_WIN32(ERROR_TIMEOUT)`` was also measured)
    raises :class:`ComputerUseUnsupported`. On the ``CUIAutomation`` client the call
    waits until the window answers.
    """
    out = ctypes.c_void_p()
    with held_automation() as auto:
        hr = int(
            vcall(auto, "IUIAutomation", "ElementFromHandle")(
                auto, ctypes.c_void_p(int(hwnd)), ctypes.byref(out)
            )
        )
    _answered(hr, f"window 0x{int(hwnd):X}")
    if hr != S_OK or not out:
        raise ComputerUseUnsupported(
            f"could not resolve window 0x{int(hwnd):X} (0x{hr & 0xFFFFFFFF:08X})"
        )
    return out


#: Aggregate ceiling on ONE :func:`walk_bounded`, the Windows twin of
#: ``snapshot_macos.MAX_WALK_SECS`` and the same value.
#:
#: The node and depth budgets bound how MANY cross-process calls a walk makes, not
#: how long they take, so they cannot bound a wedged provider: measured per-node cost
#: ranges from ~2ms (UWP) to ~20ms (WPF), and at 20ms the shipped 1200-node budget is
#: already 24s of legitimate work — a provider an order of magnitude slower would
#: park a POOLED worker (shared with chat and terminal work) for minutes. This
#: deadline is the only thing that bounds the total.
#:
#: Generous against reality — a real Chrome window reached the 1200-node budget in
#: 630ms, so a healthy application has ~16x headroom and can never hit it. It exists
#: purely to cut a pathological one loose. Kept here beside the other walk budgets
#: rather than in ``types.py`` because it bounds this walk implementation, not the
#: request schema the MCP layer validates.
MAX_WALK_SECS = 10.0

#: Properties the bounded walk registers BEFORE walking. The cache is a snapshot, so
#: ``AddProperty`` cannot backfill it afterwards — and each entry costs a
#: cross-process fetch per node, so every one here is read somewhere.
CACHED_WALK_PROPERTIES: tuple[int, ...] = (
    UIA_ControlTypePropertyId,
    UIA_NamePropertyId,
    UIA_IsEnabledPropertyId,
    UIA_HasKeyboardFocusPropertyId,
    UIA_BoundingRectanglePropertyId,
    UIA_ValueValuePropertyId,
    UIA_ValueIsReadOnlyPropertyId,
    UIA_SelectionItemIsSelectedPropertyId,
    UIA_ExpandCollapseExpandCollapseStatePropertyId,
    UIA_ToggleToggleStatePropertyId,
    UIA_IsInvokePatternAvailablePropertyId,
    UIA_IsTogglePatternAvailablePropertyId,
    UIA_IsSelectionItemPatternAvailablePropertyId,
    UIA_IsExpandCollapsePatternAvailablePropertyId,
    UIA_IsScrollPatternAvailablePropertyId,
)


def create_cache_request(
    prop_ids: "Sequence[int]" = CACHED_WALK_PROPERTIES,
    *,
    scope: int = TreeScope_Subtree,
) -> Any:
    """Build a cache request for *prop_ids*.

    The cache is a SNAPSHOT: every property has to be registered before the walk,
    because ``AddProperty`` on an already-built cache is refused rather than
    extending it. ``AutomationElementMode`` is ``Full`` so the returned elements
    keep a live reference — the secure flag is read live off them, and a
    ``None``-mode element makes every live read fail.

    Caching is not an optimization here. A live per-property read is a
    cross-process RPC at roughly 0.6-1.5ms, so a naive walk of a Chromium window
    measured 4.4s against 0.75s cached for the identical 1294 nodes — and a
    mutating action walks the tree twice.
    """
    out = ctypes.c_void_p()
    with held_automation() as auto:
        hr = int(vcall(auto, "IUIAutomation", "CreateCacheRequest")(auto, ctypes.byref(out)))
    if hr != S_OK or not out:
        raise ComputerUseUnsupported(f"CreateCacheRequest failed (0x{hr & 0xFFFFFFFF:08X})")
    # Every HRESULT here is checked, and a failure RAISES rather than returning a
    # half-configured request. Both settings are load-bearing, and each fails in a
    # way that looks like working code:
    #
    # * a dropped ``AddProperty`` makes ``cached_prop`` return ``None`` for that id,
    #   so the walk reports role=Unknown / no frame / enabled=True over the whole
    #   tree and still answers ``ok=True`` — a wrong-shaped observation a model acts
    #   on;
    # * a dropped ``put_AutomationElementMode`` leaves the mode ``None``, which
    #   makes every LIVE read off a walked element fail, so ``is_secure_element``
    #   fails closed on every text node: every window's screenshot suppressed and
    #   every value redacted, with no reason surfaced anywhere.
    try:
        for prop_id in prop_ids:
            hr = int(vcall(out, "IUIAutomationCacheRequest", "AddProperty")(out, prop_id))
            if hr != S_OK:
                raise ComputerUseUnsupported(
                    f"CacheRequest::AddProperty({prop_id}) failed (0x{hr & 0xFFFFFFFF:08X})"
                )
        hr = int(vcall(out, "IUIAutomationCacheRequest", "put_TreeScope")(out, scope))
        if hr != S_OK:
            raise ComputerUseUnsupported(
                f"CacheRequest::put_TreeScope failed (0x{hr & 0xFFFFFFFF:08X})"
            )
        hr = int(
            vcall(out, "IUIAutomationCacheRequest", "put_AutomationElementMode")(
                out, AutomationElementMode_Full
            )
        )
        if hr != S_OK:
            raise ComputerUseUnsupported(
                f"CacheRequest::put_AutomationElementMode failed (0x{hr & 0xFFFFFFFF:08X})"
            )
    except BaseException:
        # The request is owned by this function until it is returned, so a failure
        # must release it rather than leaking a COM reference on every retry.
        release(out)
        raise
    return out


@dataclass
class WalkResult:
    """One bounded walk: the elements reached, and whether anything was cut off.

    ``truncated`` and ``depth_truncated`` map straight onto the ``Snapshot``
    fields of the same names. They are not diagnostics: a walk that dropped part
    of a tree without saying so let the secure-field scan reflect only the nodes
    it happened to reach, so a password field beyond the cut got the whole window
    captured.
    """

    elements: list[Any]
    truncated: bool = False
    depth_truncated: bool = False
    #: The aggregate :data:`MAX_WALK_SECS` deadline stopped this walk. Reported
    #: separately from ``truncated`` (which it also sets, because the tree really is
    #: incomplete) so a diagnostic can tell "this provider is wedged" apart from "the
    #: model asked for a small budget".
    time_truncated: bool = False
    #: Each element's parent, as its position in ``elements``, or ``None`` for a child
    #: of the walk's root (which is not in ``elements``). Breadth-first, so a parent's
    #: position is always below its child's, and a parent's children keep their order.
    parents: "list[int | None]" = field(default_factory=list)
    #: Each element's place in the app's own tree: which child it is at every level below
    #: the root. In a list past the child cap the walk reads other rows once it is
    #: scrolled, so there a position in ``elements`` does not say which row it was.
    places: "list[tuple[int, ...]]" = field(default_factory=list)
    #: Why the walk was cut, a ``walk_stop`` code, and for a time cut how many
    #: elements had children it never read.
    stop: str = ""
    pending: int = 0


def walk_bounded(
    root: Any,
    cache: Any,
    *,
    max_nodes: int,
    max_depth: int,
    max_children_per_node: int,
    stop: "Callable[[Any], bool] | None" = None,
    spends_depth: "Callable[[Any], bool] | None" = None,
    keeps: "Callable[[Any], bool] | None" = None,
) -> WalkResult:
    """Breadth-first walk of *root*, stopping at the caller's budgets.

    **This is the walk, not one ``FindAllBuildCache`` call, and the difference is the
    whole performance story on Windows.** ``FindAllBuildCache(Subtree)`` is
    all-or-nothing: it materializes every descendant before it returns, so it
    ignores a node budget entirely. Measured on a real Chrome window it built
    2966 nodes in **13.7 seconds**; this function reached the shipped 1200-node
    budget in **630ms** on the same window — 22x — because it stops when the
    budget is met. A mutating action walks twice, so the difference is ~27s
    against ~1.3s per click.

    The traversal is ITERATIVE (an explicit frontier, never recursion): a
    pathological tree must not ``RecursionError`` inside a ctypes call.

    An aggregate :data:`MAX_WALK_SECS` deadline bounds the whole walk, the Windows
    twin of ``snapshot_macos.MAX_WALK_SECS`` and needed MORE here: the node budget
    bounds the COUNT of cross-process calls, not their duration, and per-node cost
    was measured from ~2ms (UWP) to ~20ms (WPF), so a partially-wedged provider can
    park a pooled worker for minutes without any single call being slow enough to
    notice. Hitting it sets ``truncated``, because the tree really is incomplete and
    the screenshot gate must see that.

    ``stop``, when given, is called on each element right after the walk appends it,
    so it sees ``elements`` in order. A True answer ends the walk there: that element
    stays the last one in ``elements``, the rest of its parent's children are
    released, and ``truncated`` is set, because a stopped walk did not reach the whole
    tree and nothing may read it as complete. The walk stays eager rather than
    yielding as it goes, so both truncation flags are final when it returns. A
    ``stop`` that raises, and a cache refresh that times out (:class:`UiaTimedOut`),
    have every reference the walk holds released before the exception leaves, since
    the caller never receives them.

    ``parents`` is filled as children are read, so a caller can follow an element up
    to the window through the walk's own references, with no extra call.

    ``spends_depth``, when given, is called on each element as the walk appends it and
    says whether its children sit one level of ``max_depth`` below it. An element it
    answers False for has its children read at its own level, so a run of empty
    wrappers above a window's controls does not use the depth budget up. Without it
    every element spends a level. It must not raise: the caller's predicate answers
    True when it cannot read the element.

    ``keeps``, when given, is called on each child before the walk appends it and says
    whether it belongs in the walk at all. A child it answers False for is released unread
    with its whole subtree, spends no budget and is no cut: ``snapshot_windows`` leaves out
    another top-level window UIA lists under this one. It must not raise: the caller's
    predicate keeps an element it cannot read.

    ``stop`` names the cut the renderer explains (see :mod:`walk_stop`). An early
    ``stop`` callback records none: only the element lookup passes one, and its walk
    is never rendered.

    Every returned reference is owned by the caller, who must
    :func:`release_all` both ``elements`` and any it adds. Parent handles fetched
    only to reach their children are released here.
    """
    result = WalkResult(elements=[])
    scratch: list[Any] = []
    frontier: list[Any] = [root]
    # Each frontier element's own position in ``elements``, recorded as its children's
    # parent. The root is not in ``elements``.
    frontier_at: "list[int | None]" = [None]
    # The level of ``max_depth`` each frontier element's children are read at. The
    # root's children are at level 1.
    frontier_below: "list[int]" = [1]
    # ``monotonic``, never wall clock: a clock adjustment mid-walk must not
    # retroactively expire or extend the deadline.
    deadline = time.monotonic() + MAX_WALK_SECS
    full = any_capped = any_failed = False
    try:
        while frontier:
            if time.monotonic() >= deadline:
                result.truncated = True
                result.time_truncated = True
                result.pending = len(frontier)
                break
            within = [below <= max_depth for below in frontier_below]
            if not all(within):
                # There is more tree below, and the caller has to know: this is
                # what makes the screenshot suppression honest.
                beyond = [parent for parent, ok in zip(frontier, within) if not ok]
                if not result.depth_truncated and _any_has_children(beyond, cache, scratch):
                    result.depth_truncated = True
                    result.truncated = True
                frontier = [parent for parent, ok in zip(frontier, within) if ok]
                frontier_at = [at for at, ok in zip(frontier_at, within) if ok]
                frontier_below = [below for below, ok in zip(frontier_below, within) if ok]
            next_frontier: list[Any] = []
            next_frontier_at: "list[int | None]" = []
            next_frontier_below: "list[int]" = []
            for read, (parent, parent_at, below) in enumerate(
                zip(frontier, frontier_at, frontier_below)
            ):
                if len(result.elements) >= max_nodes:
                    result.truncated = True
                    full = True
                    break
                # Checked per PARENT, not only per level: one frontier level can hold
                # hundreds of nodes, and a level-only check would let a wedged
                # provider overrun the deadline by that level's whole cost.
                if time.monotonic() >= deadline:
                    result.truncated = True
                    result.time_truncated = True
                    result.pending = len(frontier) - read + len(next_frontier)
                    break
                places: list[int] = []
                children, capped, failed = _cached_children(
                    parent,
                    cache,
                    max_children_per_node,
                    scratch,
                    scan_until=deadline,
                    places=places,
                )
                above = () if parent_at is None else result.places[parent_at]
                left_out = 0
                if capped or failed:
                    # A provider failure means this parent's subtree was never
                    # scanned, so the secure-field scan cannot have covered it.
                    result.truncated = True
                    any_capped = any_capped or capped
                    any_failed = any_failed or failed
                for position, child in enumerate(children):
                    if keeps is not None and not keeps(child):
                        release(child)
                        left_out += 1
                        continue
                    if len(result.elements) >= max_nodes:
                        result.truncated = True
                        full = True
                        # The remaining children of THIS parent are real and
                        # unreported, so release them to avoid leaking their COM
                        # references. Index by the child's position within
                        # ``children`` — a running total across parents (the size
                        # of ``next_frontier``) would slice the wrong element and,
                        # once it exceeds this parent's child count, release
                        # nothing.
                        release_all(children[position:])
                        break
                    result.elements.append(child)
                    result.parents.append(parent_at)
                    result.places.append((*above, places[position] - left_out))
                    next_frontier.append(child)
                    next_frontier_at.append(len(result.elements) - 1)
                    spent = spends_depth is None or spends_depth(child)
                    next_frontier_below.append(below + 1 if spent else below)
                    if stop is None:
                        continue
                    try:
                        halt = stop(child)
                    except BaseException:
                        # ``result.elements`` is released by the handler below.
                        release_all(children[position + 1 :])
                        raise
                    if halt:
                        release_all(children[position + 1 :])
                        result.truncated = True
                        return result
            # A time cut between parents ends the walk here, so its count of unread
            # branches stands.
            if result.time_truncated or (result.truncated and len(result.elements) >= max_nodes):
                break
            frontier, frontier_at = next_frontier, next_frontier_at
            frontier_below = next_frontier_below
    except BaseException:
        release_all(result.elements)
        raise
    finally:
        release_all(scratch)
    result.stop = walk_stop.reason(
        full=full,
        timed_out=result.time_truncated,
        capped=any_capped,
        unread=any_failed,
        depth=result.depth_truncated,
    )
    return result


def _cached_children(
    parent: Any,
    cache: Any,
    limit: int,
    scratch: list[Any],
    *,
    scan_until: "float | None" = None,
    places: "list[int] | None" = None,
) -> "tuple[list[Any], bool, bool]":
    """Children of *parent* via one cached refresh. ``(children, capped, failed)``.

    At most *limit* of them: the first ones, except that with *scan_until* given, a child
    past the limit that is in *parent*'s view takes the place of one that is not
    (:func:`_with_children_in_view`), until ``time.monotonic()`` reaches it. *places*
    gets which child of *parent* each child in the answer is.

    ``capped`` is detected as ``count >= limit`` rather than by re-reading the
    array for a true count: re-reading would reintroduce the cost the cap exists
    to avoid. A node with exactly the cap many children is therefore reported as
    capped too — a false positive costs one suppressed screenshot, a false
    negative is a disclosure.

    ``failed`` distinguishes "this node has no children" from "the provider would
    not tell me its children" — a ``BuildUpdatedCache`` or ``GetCachedChildren``
    that returns an error, which a Chromium/WPF pane does mid-relayout and an
    elevated child does under UIPI. The two must not collapse: a failed read that
    reported "no children AND nothing cut off" would let a subtree that was never
    scanned pass the screenshot gate, so ``walk_bounded`` marks the walk truncated
    on it. The caller fails closed, matching the node/depth caps.

    A refresh the provider does not answer in time raises :class:`UiaTimedOut`
    rather than marking one subtree failed: every later refresh into the same window
    would wait out the same timeout.
    """
    updated = ctypes.c_void_p()
    hr = int(
        vcall(parent, "IUIAutomationElement", "BuildUpdatedCache")(
            parent, cache, ctypes.byref(updated)
        )
    )
    _answered(hr, "a cache refresh")
    if hr != S_OK or not updated:
        return [], False, True
    scratch.append(updated)
    arr = ctypes.c_void_p()
    if (
        int(vcall(updated, "IUIAutomationElement", "GetCachedChildren")(updated, ctypes.byref(arr)))
        != S_OK
    ):
        return [], False, True
    if not arr:
        # A genuine leaf: the call SUCCEEDED and reported no child array. Not a
        # failure — this is the normal terminal case a walk must not flag.
        return [], False, False
    try:
        count = ctypes.c_int()
        # The HRESULT is CHECKED, and that is the whole point of ``failed``. A
        # fresh ``c_int`` is 0, so dropping the return on a failing call yields
        # ``([], False, False)`` — byte-identical to the genuine-leaf return above
        # — and the walk would then report "no children AND nothing cut off" over a
        # subtree it never scanned, opening the screenshot gate on it.
        if (
            int(vcall(arr, "IUIAutomationElementArray", "get_Length")(arr, ctypes.byref(count)))
            != S_OK
        ):
            return [], False, True
        total = int(count.value)
        capped = total >= limit
        out: list[Any] = []
        at: list[int] = []
        # A PER-CHILD failure counts as ``failed`` too. Skipping one silently and
        # still answering ``failed=False`` says "these are all the children" about a
        # list that is missing one — and if the missing node was a password field, the
        # secure scan never sees it, ``has_secure`` stays False, and
        # ``capture_snapshot_image`` photographs the window with the rendered
        # credential in frame. The count came from ``get_Length``, so a short read here
        # is a real discrepancy rather than the normal terminal case.
        missed = False
        for i in range(min(total, limit)):
            child = ctypes.c_void_p()
            if (
                int(
                    vcall(arr, "IUIAutomationElementArray", "GetElement")(
                        arr, i, ctypes.byref(child)
                    )
                )
                == S_OK
                and child
            ):
                out.append(child)
                at.append(i)
            else:
                missed = True
        if scan_until is not None and total > limit:
            out, at = _with_children_in_view(out, at, arr, total, parent, limit, scan_until)
        if places is not None:
            places.extend(at)
        return out, capped, missed
    finally:
        release(arr)


#: How long one read looks for the rows in view of a list past its cap. A row took 0.07 ms,
#: so this reaches about 28,000 rows and leaves the rest of the window its share of
#: :data:`MAX_WALK_SECS`.
_VIEW_SCAN_SECS = 2.0


def _with_children_in_view(
    first: list[Any],
    places: list[int],
    arr: Any,
    total: int,
    parent: Any,
    limit: int,
    until: float,
) -> "tuple[list[Any], list[int]]":
    """*first*, with the children past it that *parent* shows now in place of hidden ones.

    *places* says which child of *parent* each one of *first* is, and the second value
    says it for the answer.

    A list box lists every row it holds, so the first *limit* rows of a long one never
    include those it was scrolled to, and nothing could read or click them. The ones past
    *limit* are read from the cache already fetched, with no call into the app, and
    *parent*'s own rectangle from the cache of the walk's level above, so the window's own
    children, whose parent no level read, stay the first ones. The hidden children given up
    are the last of *first*, so the order stays the app's and the result holds at most
    *limit*. A child that cannot be read is passed over: the caller has the read marked as
    cut already.
    """
    view = cached_prop(parent, UIA_BoundingRectanglePropertyId)
    if not _overlaps(view, view):
        return first, places
    hidden = [
        position
        for position in reversed(range(len(first)))
        if not _overlaps(cached_prop(first[position], UIA_BoundingRectanglePropertyId), view)
    ]
    until = min(until, time.monotonic() + _VIEW_SCAN_SECS)
    shown: list[Any] = []
    shown_at: list[int] = []
    for i in range(limit, total):
        if len(shown) >= len(hidden) or time.monotonic() >= until:
            break
        child = ctypes.c_void_p()
        hr = int(vcall(arr, "IUIAutomationElementArray", "GetElement")(arr, i, ctypes.byref(child)))
        if hr != S_OK or not child:
            continue
        if _overlaps(cached_prop(child, UIA_BoundingRectanglePropertyId), view):
            shown.append(child)
            shown_at.append(i)
        else:
            release(child)
    given_up = set(hidden[: len(shown)])
    release_all([first[position] for position in given_up])
    kept = [position for position in range(len(first)) if position not in given_up]
    return [first[p] for p in kept] + shown, [places[p] for p in kept] + shown_at


def _overlaps(rect: object, view: object) -> bool:
    """Whether UIA's ``[left, top, width, height]`` *rect* has an area inside *view*."""
    if not (isinstance(rect, (list, tuple)) and isinstance(view, (list, tuple))):
        return False
    if len(rect) != 4 or len(view) != 4:
        return False
    left, top, width, height = rect
    x, y, w, h = view
    return (
        min(left + width, x + w) > max(left, x)
        and min(top + height, y + h) > max(top, y)
        and width > 0
        and height > 0
    )


def _any_has_children(frontier: "Sequence[Any]", cache: Any, scratch: list[Any]) -> bool:
    """Whether the depth cap actually cut a subtree off.

    True when any frontier element has a child OR its child read failed — a
    failed read at the depth boundary is unproven-empty, so it counts as "there
    may be more below" and makes the depth truncation honest rather than assuming
    a clean leaf.
    """
    for parent in frontier:
        children, _capped, failed = _cached_children(parent, cache, 1, scratch)
        if children or failed:
            release_all(children)
            return True
    return False


def cached_prop(elem: Any, prop_id: int) -> Any:
    """Read one property from the element's CACHE. Bulk data only.

    Never route the secure flag through here: see :func:`is_secure_element`.
    """
    with _variant() as var:
        hr = int(
            vcall(elem, "IUIAutomationElement", "GetCachedPropertyValue")(
                elem, prop_id, ctypes.byref(var)
            )
        )
        return variant_value(var) if hr == S_OK else None
