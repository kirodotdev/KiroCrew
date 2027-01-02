"""The Windows UI Automation tree walk: one window into an indexed element tree.

The counterpart of :mod:`snapshot_macos`. Everything platform-specific about
*reaching* the tree lives in :mod:`windows_ffi`; this module owns the shape of
the result — which nodes get an index, what a role is called, and which of the
walk's own limits have to be reported to the caller.

Three properties are inherited from the macOS walk because the layers above
depend on them, not because they are stylistic:

* **The walk is ITERATIVE.** A pathological tree must not ``RecursionError``
  inside a ctypes call, where the failure is not a clean Python exception.
* **Indices are DENSE.** Structural containers that carry no information of their
  own are dropped WITHOUT consuming an index, so the numbering a model addresses
  stays compact. ``index.resolve`` looks a record up by its ``index`` field
  rather than by list position, so the two are not interchangeable.
* **Elements are listed in containment order.** The walk is breadth-first, so a
  cut tree keeps the controls nearest the window, but each element is listed under
  its container and before that container's next child, and its depth counts only
  the containers that are listed. The indentation is then containment, as on macOS.
* **A cut-off walk says so.** ``truncated`` / ``depth_truncated`` are not
  diagnostics: the capture gate refuses a screenshot when either is set, because
  a walk that silently dropped a subtree would let the secure-field scan reflect
  only the nodes it reached — and a password field past the cut would get the
  whole window photographed.

A walk and a lookup never wait on a window that has stopped answering
(:func:`_answering`): each holds the window's entry in :mod:`stuck_windows`, refuses a
window whose thread lets one ``WM_NULL`` time out before the first UI Automation call,
and turns a UI Automation read that timed out into the same refusal. That refusal says
nothing was sent, and every check runs before the caller sends anything.

Frames are WINDOW-LOCAL, with ``Snapshot.window_bounds`` publishing the origin
they are relative to. UIA reports a screen rectangle, so this module subtracts
the window origin: a screen-absolute rect could not be related to the screenshot
the model may also be reading (which is a crop of the window), and a
window-local frame survives the user dragging the window between turns.
"""

from __future__ import annotations

import itertools
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Iterator

from kiro_crew.computer_use import (
    credential_fields,
    lookup_drift,
    render,
    stuck_windows,
    windows_ffi,
)
from kiro_crew.computer_use.types import (
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    WINDOWS_ACTION_PRESS,
    WINDOWS_ACTION_SELECT,
    WINDOWS_ACTION_TOGGLE,
    AppRef,
    ComputerUseError,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

#: Per-node child cap, the Windows twin of ``snapshot_macos.MAX_CHILDREN_PER_NODE``
#: and the same value for the same reason: it bounds ONE pathological container (a
#: data grid with 100k rows) before the global node budget notices, so a single
#: element cannot make one walk materialise a huge list of COM pointers. Of a longer
#: list the walk takes the first children and the ones in view, wherever it is scrolled.
#:
#: Declared here rather than imported from the macOS module: importing that module
#: on Windows would pull in the whole Accessibility surface, and the two walks are
#: free to diverge if measurement ever says they should.
MAX_CHILDREN_PER_NODE = 512

#: UIA ``ControlType`` id -> role name. Deliberately UIA's own vocabulary rather
#: than the ``AX*`` spellings: a shared name would imply a shared meaning that
#: does not hold (a UIA ``Pane`` is not an ``AXGroup``), and
#: ``ElementRec.short_role`` already lowercases these for rendering, so a model
#: sees ``button`` / ``edit`` / ``listitem`` on both platforms.
CONTROL_TYPE_ROLES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
    50039: "SemanticZoom",
    50040: "AppBar",
}

#: Roles with no information of their own: elided when they carry no name and no
#: value, without consuming an index. The Windows analogue of
#: ``types.ELIDABLE_ROLES``. ``Pane`` and ``Group`` are the structural wrappers
#: every framework nests several deep; ``Custom`` is what a framework reports when
#: it has declined to describe a control at all, so an unnamed one tells a model
#: nothing it can act on.
ELIDABLE_WINDOWS_ROLES: frozenset[str] = frozenset({"Pane", "Group", "Custom", "Thumb"})

#: Fallback when a control type is absent from the table above. Named rather than
#: empty so a tree line is never blank, and distinct from ``Custom`` so an
#: unmapped id is visible as OUR gap rather than the framework's.
_UNKNOWN_ROLE = "Unknown"

#: The role of a top-level window's element, the only role :meth:`_WalkReads.keeps` reads
#: a window handle for.
_WINDOW_ROLE = "Window"

#: Roles where an INCONCLUSIVE secure read must fail CLOSED (treated as secure).
#: These are the roles that can hold a MASKED value, plus the roles we cannot
#: identify — the only places a hidden password field can actually be:
#:
#: * ``Edit`` — the classic password box; a WPF ``PasswordBox`` reports as Edit.
#: * ``ComboBox`` / ``Document`` — an editable combo and a rich-edit surface can
#:   both mask input.
#: * ``Custom`` — a custom-drawn control is unknowable, and a framework masking a
#:   value without implementing ``IsPassword`` would appear here, so an
#:   inconclusive read must not be trusted.
#: * ``Unknown`` — an unmapped control type is OUR gap; guessing "that cannot hold
#:   a secret" about a control we failed to identify is the wrong way to fail.
#:
#: A definite ``True`` is honoured for ANY role (see :func:`_secure_for_role`), so
#: this set changes only the INCONCLUSIVE case. It deliberately excludes display
#: roles — ``Text``, ``TreeItem``, ``DataItem`` — whose value IS their visible
#: label rather than a masked secret. That exclusion is what stops an ordinary
#: File Explorer window from suppressing its screenshot: Explorer's tree provider
#: does not implement ``IsPassword``, so 11 of its ``TreeItem`` nodes read
#: inconclusive, and treating those as secure photographed nothing that could
#: leak while blocking a legitimate capture.
_SECURE_QUESTION_APPLIES: frozenset[str] = frozenset(
    {"Edit", "ComboBox", "Document", "Custom", _UNKNOWN_ROLE}
)

#: Roles that accept typed input, and therefore the only roles where an
#: ``editable`` trait is meaningful. A cached ``ValueIsReadOnly`` is ``False`` by
#: DEFAULT on a provider that does not implement ValuePattern, so without this
#: gate a ``Button`` or ``TitleBar`` advertises ``editable``.
_EDITABLE_ROLES: frozenset[str] = frozenset({"Edit", "ComboBox", "Document"})

_ERR_WINDOW_GONE = "the window for '{app}' is no longer on screen. Call computer_list_apps again"
#: Refusal for a write aimed at a masked field. Names the ROLE rather than a
#: subrole: UIA has no subrole, so the role is the most specific thing there is.
_ERR_SECURE_TARGET = (
    "refusing to write to element {index} of '{app}': it is a secure ({role}) field "
    "that masks its value"
)


def _role_for(control_type: object) -> str:
    """Role name for a cached ``ControlType`` value."""
    if isinstance(control_type, int):
        return CONTROL_TYPE_ROLES.get(control_type, _UNKNOWN_ROLE)
    return _UNKNOWN_ROLE


def _text(value: object) -> str:
    """A cached string property as the app gave it, ``""`` for one with nothing to read.

    With its line breaks, and whole but for the middle of a very long one: the renderer takes a credential out of it before it
    cuts it and puts it on one line, and two names are compared as they are.
    """
    return credential_fields.ends(value) if isinstance(value, str) and value.strip() else ""


def _local_frame(
    rect: object, origin: "tuple[float, float, float, float] | None"
) -> "tuple[float, float, float, float] | None":
    """Convert UIA's SCREEN rect to a window-local ``(x, y, w, h)``.

    UIA hands back ``[left, top, WIDTH, HEIGHT]`` as a SAFEARRAY of doubles —
    verified against ``GetWindowRect`` on a real window; it is NOT
    ``[left, top, right, bottom]``. Reading it as right/bottom and subtracting
    yields a negative height on any element positioned below its parent's origin,
    which the guard below then silently discards, and a plausible-but-wrong size
    on the rest — the exact "worse than no rect" hazard, because a model acts on
    it. A malformed array yields ``None`` rather than a partial rectangle.

    **No origin means NO FRAME**, matching ``snapshot_macos._local_frame``, for the
    two reasons it gives: an unlabelled coordinate is worse than no coordinate,
    because a consumer cannot tell a window-local ``(12, 40)`` from a
    screen-absolute one and the difference is the whole position of the window; and
    the screenshot the model may also be reading is a CROP of this window, so a
    screen-absolute number relates to no pixel it can see. ``window_bounds`` is
    ``None`` exactly when the origin is unavailable (a window closing mid-walk,
    minimized, or UIPI-restricted), so the model would have neither the origin nor
    any way to know the numbers had changed meaning.
    """
    if origin is None:
        return None
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        left, top, width, height = (float(v) for v in rect)
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        # An off-screen or collapsed element. Reporting a zero-area rect would
        # invite a coordinate click at a point that cannot receive one.
        return None
    return (left - origin[0], top - origin[1], width, height)


#: ``Is<Pattern>PatternAvailable`` property -> the ``perform_action`` name it enables.
#: Deliberately the DRIVER's vocabulary rather than UIA's pattern names: this list is
#: what the model reads before choosing a call, so publishing "InvokePattern" would
#: advertise a word ``perform_action`` refuses. ``expand`` and ``collapse`` come from
#: the same property because one pattern serves both directions; which one is
#: applicable is the ``expanded`` trait's job, not this list's.
_PATTERN_ACTIONS: "tuple[tuple[int, tuple[str, ...]], ...]" = (
    (windows_ffi.UIA_IsInvokePatternAvailablePropertyId, (WINDOWS_ACTION_PRESS,)),
    (windows_ffi.UIA_IsTogglePatternAvailablePropertyId, (WINDOWS_ACTION_TOGGLE,)),
    (windows_ffi.UIA_IsSelectionItemPatternAvailablePropertyId, (WINDOWS_ACTION_SELECT,)),
    (
        windows_ffi.UIA_IsExpandCollapsePatternAvailablePropertyId,
        (WINDOWS_ACTION_EXPAND, WINDOWS_ACTION_COLLAPSE),
    ),
)


def _actions(element: object, *, secure: bool) -> tuple[str, ...]:
    """The ``perform_action`` names this element can actually serve.

    The shipped computer-use skill tells the model to read this list before choosing
    a call, so leaving it empty made that channel dead on Windows while it worked on
    macOS: the model had to attempt a verb to discover whether the element supports
    it, and a refusal is indistinguishable from a wrong element.

    Sourced from the cached ``Is<Pattern>PatternAvailable`` properties, NOT from a
    live ``GetCurrentPattern`` probe — that is a cross-process round trip per element,
    which is the cost the cached walk exists to avoid, while these ride along in the
    walk that already happened.

    Read TRI-STATE, only a definite ``True``: a provider that does not implement the
    property answers the reserved not-supported sentinel, and treating that as False
    is harmless while treating it as True would advertise a verb the element refuses.

    A secure element advertises NOTHING, for the same reason it carries no traits:
    ``press`` on a masked field would confirm the control is interactive, which is
    part of what the redaction exists to withhold.

    An element whose cached ``ExpandCollapseState`` is ``LeafNode`` lists neither
    ``expand`` nor ``collapse``, although it has the pattern: a tree item with no
    children reports it, and ``perform_action`` refuses both verbs on it, so listing
    them would invite a refusal. The state rides in the same cached walk.
    """
    if secure:
        return ()
    out: list[str] = []
    for prop_id, names in _PATTERN_ACTIONS:
        if windows_ffi.cached_prop(element, prop_id) is not True:
            continue
        if prop_id == windows_ffi.UIA_IsExpandCollapsePatternAvailablePropertyId and _is_leaf(
            element
        ):
            continue
        out.extend(names)
    return tuple(out)


def _is_leaf(element: object) -> bool:
    """Whether *element*'s cached ``ExpandCollapseState`` is ``LeafNode``: it cannot expand."""
    state = windows_ffi.cached_prop(
        element, windows_ffi.UIA_ExpandCollapseExpandCollapseStatePropertyId
    )
    return state == windows_ffi.ExpandCollapseState_LeafNode


def _traits(element: object, role: str, *, secure: bool) -> tuple[str, ...]:
    """Trait words for one element.

    ``editable`` comes from ``ValueIsReadOnly`` rather than ``IsEnabled``, because
    those answer different questions: a read-only text field reports enabled with a
    readable value, so a model would type into it, get an ``ok`` result, and watch
    the text go nowhere. Settability is the only signal that separates them.

    But the read is GATED on a text-bearing role. A cached ``ValueIsReadOnly`` read
    folds "this provider does not implement ValuePattern" into its default of
    ``False`` — the same default hazard the secure read avoids with the ``Ex``
    form — so a ``TitleBar`` or a ``Button`` reads as ``editable`` and a model
    wastes a turn on ``computer_type_text``. Restricting the trait to roles that
    actually accept typed input turns that false positive off, and the role is
    already the module's authority for every other value-sensitive decision.

    ``selected`` comes from ``SelectionItem.IsSelected``, NOT from
    ``HasKeyboardFocus``. ``types.TRAIT_SELECTED`` means list/table selection — what
    the operator has highlighted — and focus is already reported separately as
    ``ElementRec.focused`` and the ``<focused>`` marker. Deriving it from focus
    published one signal twice under two names while a genuinely selected but
    unfocused row carried no trait at all, so "which row is selected?" always named
    the element holding the caret.

    ``expanded`` comes from ``ExpandCollapseState``, the counterpart of the macOS
    walk's ``AXDisclosing`` read — without it a model cannot tell an open tree node
    from a closed one and spends a turn expanding something already open. Only an
    explicit ``Expanded`` publishes it: ``PartiallyExpanded`` is not open, and
    ``LeafNode`` means the control cannot expand at all, so either would misdescribe
    what a collapse would do.

    A secure element contributes NO traits: ``editable`` would confirm the
    password box accepts input, which is the same disclosure the value redaction
    exists to prevent.
    """
    if secure:
        return ()
    out: list[str] = []
    if role in _EDITABLE_ROLES:
        read_only = windows_ffi.cached_prop(element, windows_ffi.UIA_ValueIsReadOnlyPropertyId)
        if read_only is False:
            out.append(TRAIT_EDITABLE)
    selected = windows_ffi.cached_prop(element, windows_ffi.UIA_SelectionItemIsSelectedPropertyId)
    # Only a definite True: a provider without SelectionItemPattern reads as the
    # property's default, and the tri-state check is what keeps that from becoming a
    # trait on every node.
    if selected is True:
        out.append(TRAIT_SELECTED)
    state = windows_ffi.cached_prop(
        element, windows_ffi.UIA_ExpandCollapseExpandCollapseStatePropertyId
    )
    # Only ``Expanded``. ``PartiallyExpanded`` is not "open" (a tree node whose
    # children are partly realized), and ``LeafNode`` means the control cannot expand
    # at all, so publishing either would tell the model something untrue about what a
    # collapse would do. For an element without the pattern the cache has ``LeafNode`` too,
    # the property's default.
    if state == windows_ffi.ExpandCollapseState_Expanded:
        out.append(TRAIT_EXPANDED)
    return tuple(out)


def _secure_for_role(element: object, role: str) -> bool:
    """The secure verdict for one element, narrowed by whether it can hold text.

    ``windows_ffi.is_secure_element`` fails CLOSED, which is right for anything
    that could hold a secret and wrong for a tree item: a provider that does not
    implement ``IsPassword`` makes every one of its nodes inconclusive, and
    treating those as secure suppressed the screenshot of an ordinary File Explorer
    window (13 of 87 nodes returned the not-supported sentinel).

    So the strict rule applies to text-bearing roles and the rest resolve to plain
    unless the provider says otherwise. A definite True is still honoured for ANY
    role — a framework that reports a masked non-text control is believed — so this
    narrows only the inconclusive case, and only where there is no value to leak.

    **The narrowing covers "the provider does not implement this", NOT "the read
    failed".** Those are different answers and only the first is evidence of
    anything. A provider that answers with the reserved not-supported sentinel has
    told us it has no opinion, and on a display role whose value is its visible
    label that resolves plain. A read that RAISES, or returns a failure
    ``HRESULT``, or returns an unexpected type has told us nothing at all — a dead
    provider, a UIPI-blocked elevated window, an element torn down mid-relayout —
    so it falls back to the same fail-CLOSED posture
    :func:`windows_ffi.is_secure_element` takes. Recording a hard failure as
    "definitely not secure" would photograph a masked field's rendered glyphs with
    a debug line as the only trace.
    """
    if role in _SECURE_QUESTION_APPLIES:
        return windows_ffi.is_secure_element(element)
    try:
        hr, vt, value = windows_ffi.prop_value_ex(element, windows_ffi.UIA_IsPasswordPropertyId)
    except windows_ffi.UiaTimedOut:
        # Not an answer at all: the caller refuses the whole walk as not responding.
        raise
    except Exception:
        logger.debug("secure-flag read raised on role %s; treating as secure", role, exc_info=True)
        return True
    if hr != windows_ffi.S_OK:
        # Not the unsupported answer — that arrives as S_OK plus the sentinel.
        # This is the provider failing, which is not a safety guarantee.
        return True
    if vt == windows_ffi.VT_UNKNOWN:
        # The reserved not-supported sentinel: the provider has no opinion, and on
        # a display role there is no masked value to protect. THIS is the case the
        # role narrowing exists for.
        return False
    if vt != windows_ffi.VT_BOOL:
        # A type we cannot interpret is not a False.
        return True
    return bool(value)


def _is_elidable(role: str, title: str, value: str, *, secure: bool = False) -> bool:
    """Whether a node is a structural wrapper worth dropping from the numbering.

    **A SECURE node is never elided**, even when it is otherwise an empty wrapper, and
    that is the difference between a stated refusal and a silent dead end. ``secure``
    flips ``has_secure``, which suppresses the whole-window screenshot; eliding the
    node as well left a window with NO tree and NO pixels, explained only as "this
    window contains a secure (password) field".

    That combination is reachable without any password at all. ``Custom`` is both an
    elidable role and one where an INCONCLUSIVE secure read fails closed, so a
    provider that does not implement ``IsPassword`` — a bridge-less Java or Qt app, a
    custom-drawn game canvas — produces exactly it: reproduced with a single unnamed
    ``Custom`` node over the not-supported sentinel, giving ``elements=0`` and
    ``has_secure=True``. The model is then told a game canvas holds a password, and
    the skill's documented response to that message is to ask the user to type it
    themselves, so it cannot recover.

    Keeping the node visible fixes the honesty without weakening the floor: the
    fail-closed read is unchanged and the screenshot is still suppressed (an unnamed
    ``Custom`` with no ``IsPassword`` genuinely is indistinguishable from a masked
    field), but the tree now shows a ``<secure>`` node, so the suppression has a
    visible cause and the model can address a parent or child instead of concluding
    the window is empty.
    """
    if secure:
        return False
    return role in ELIDABLE_WINDOWS_ROLES and not title and not value


class SecureTargetError(ComputerUseError):
    """A write was aimed at a field that masks its value.

    Its own type rather than a bare ``ComputerUseError`` so the driver can let it
    reach the model verbatim while still distinguishing it from a provider failure —
    the two need different next moves ("this field is off limits" versus "retry").
    """


def _role_and_name(element: Any, reads: "_WalkReads") -> "tuple[str, str]":
    """*element*'s role and its name.

    As the walk read them (:class:`_WalkReads`), or from the cache when it did not.
    """
    named = reads.named(element)
    if named is None:
        named = (
            _role_for(windows_ffi.cached_prop(element, windows_ffi.UIA_ControlTypePropertyId)),
            windows_ffi.cached_prop(element, windows_ffi.UIA_NamePropertyId),
        )
    role, name = named
    return role, _text(name)


def _read(element: Any, reads: "_WalkReads") -> "tuple[str, str, str, bool, int]":
    """*element*'s role, name, value, secure verdict and :func:`_toggle_state`, as
    :func:`build_snapshot` reads them.

    The secure flag is read LIVE, never from the cache (see the module docstring and
    ``windows_ffi.is_secure_element``), and a secure element's value is never read.
    """
    role, name = _role_and_name(element, reads)
    secure = _secure_for_role(element, role)
    if secure:
        return role, name, "", True, -1
    value = _text(windows_ffi.cached_prop(element, windows_ffi.UIA_ValueValuePropertyId))
    state = _toggle_state(element)
    return role, name, value or _TOGGLE_VALUES.get(state, ""), False, state


#: ``ToggleState`` -> the value a check box or toggle switch shows on its row: ``1`` on,
#: ``0`` off, as the macOS walk shows ``AXValue`` on a check box. ``Indeterminate`` is
#: neither, so a mixed tri-state check box shows no value.
_TOGGLE_VALUES: "dict[int, str]" = {
    windows_ffi.ToggleState_Off: "0",
    windows_ffi.ToggleState_On: "1",
}


def _toggle_state(element: Any) -> int:
    """*element*'s ``ToggleState`` from the walk's cache, ``-1`` when it is no state.

    Without it a Windows check box or toggle switch showed no state, so a model had to
    toggle it and read it back, and a second toggle undid the first. For an element
    without ``TogglePattern`` the cache has the property's default, ``Indeterminate``, so
    :func:`build_snapshot` takes the state only of a row that offers ``toggle``.
    """
    state = windows_ffi.cached_prop(element, windows_ffi.UIA_ToggleToggleStatePropertyId)
    return state if type(state) is int else -1


def _switch(state: int, value: str) -> "tuple[bool | None, bool]":
    """``ElementRec.on`` and ``mixed`` of the row that shows *value*, by its ``ToggleState``.

    Only what *value* does not say: a control can show a value of its own there, which is no
    sign of its state and can even look like another one.
    """
    if state == windows_ffi.ToggleState_Indeterminate:
        return None, True
    says = _TOGGLE_VALUES.get(state, value)
    return (None if says == value else state == windows_ffi.ToggleState_On), False


class _WalkReads:
    """The walk's ``keeps`` and ``spends_depth`` for the window *hwnd*, and what they read.

    Each element's role and name are read from the walk's cache once, and its record and
    the lookup take them from here (:meth:`named`). ``walk_bounded`` asks ``keeps`` about
    a child, appends it, then asks ``spends_depth`` about it, so ``keeps`` hands the role
    it read on to ``spends_depth``. Both walks pass both, so they reach the same elements
    in the same order.
    """

    def __init__(self, hwnd: int) -> None:
        self._own = int(hwnd) & 0xFFFFFFFF
        #: The element ``keeps`` last read the role of, and that role.
        self._kept: "tuple[Any, str] | None" = None
        #: ``id`` of each element ``spends_depth`` read -> the element, its role and its
        #: raw name. The entry holds the element, so no other object takes its ``id``.
        self._read: "dict[int, tuple[Any, str, object]]" = {}

    def named(self, element: Any) -> "tuple[str, object] | None":
        """*element*'s role and raw name as the walk read them; ``None`` when it did not."""
        entry = self._read.get(id(element))
        return None if entry is None else (entry[1], entry[2])

    def keeps(self, element: Any) -> bool:
        """Whether *element* is part of the window: the walk's ``keeps``.

        UIA lists a window's owned top-level windows, a Save As dialog or a message box,
        among its children, so a walk of a window with a dialog open read the whole dialog
        as its own: its controls came first and renumbered the window's, and a dialog the
        target policy refuses was read through the window that owns it. An element is left
        out, with its subtree, when its role is ``Window`` and it stands for a top-level
        window other than *hwnd*, one that is its own root. Only a ``Window`` element costs
        a live read, so the walk of every other element is unchanged. An element it cannot
        read is kept, as every element was: leaving it out would hide what it holds from
        the secure-field scan of a window that may show it. One left out is not in the
        screenshot either, which is ``PrintWindow`` of *hwnd* alone.
        """
        self._kept = None
        try:
            role = _role_for(
                windows_ffi.cached_prop(element, windows_ffi.UIA_ControlTypePropertyId)
            )
            self._kept = (element, role)
            if role != _WINDOW_ROLE:
                return True
            handle = windows_ffi.element_window_handle(element)
            if handle is None or handle in (0, self._own):
                return True
            # 0, the call failing, is never the handle, so a window it cannot read is kept.
            return windows_ffi.window_top_level(handle) & 0xFFFFFFFF != handle
        except Exception:
            logger.debug("window read raised; the element is kept", exc_info=True)
            return True

    def spends_depth(self, element: Any) -> bool:
        """Whether *element*'s children sit a level of ``max_depth`` below it in the walk.

        An unnamed wrapper (an :data:`ELIDABLE_WINDOWS_ROLES` role with no name) spends no
        level: the tree lists its children in its place, and a page that nested its
        buttons under dozens of plain containers lost them past the default depth of 64.
        Read from the walk's cache, role and name only: the value is not read, since a
        secure field's value never is. A read that raises spends a level, as every element
        did before, and leaves the element for its record to read.
        """
        kept, self._kept = self._kept, None
        try:
            if kept is not None and kept[0] is element:
                role = kept[1]
            else:
                role = _role_for(
                    windows_ffi.cached_prop(element, windows_ffi.UIA_ControlTypePropertyId)
                )
            name = windows_ffi.cached_prop(element, windows_ffi.UIA_NamePropertyId)
        except Exception:
            logger.debug("depth read raised; the element spends a level", exc_info=True)
            return True
        self._read[id(element)] = (element, role, name)
        return role not in ELIDABLE_WINDOWS_ROLES or bool(_text(name))


def _containment_order(parents: "list[int | None]") -> list[int]:
    """The walk's positions in containment order: each element, then what it contains.

    The walk is breadth-first, but it reads each parent's children in their own order
    and records every element's parent, so one depth-first pass over those links lists
    the window the way it nests. Iterative, like the walk.
    """
    children: "dict[int | None, list[int]]" = {}
    for at, parent in enumerate(parents):
        children.setdefault(parent, []).append(at)
    order: list[int] = []
    stack = children.get(None, [])[::-1]
    while stack:
        at = stack.pop()
        order.append(at)
        stack.extend(children.get(at, [])[::-1])
    return order


@dataclass(frozen=True)
class ChainElement:
    """One element on the path from an addressed element up to its window.

    Read off the lookup's own walk by :func:`addressed_chain`, so ``element`` is a
    reference the walk holds: live inside that block, never released by the caller.
    ``index`` is the number :func:`build_snapshot` gives the element, or None for a
    structural wrapper it elides. Such a wrapper has no name or value (that is why it
    is elided), so its ``role`` is all there is to name it by. ``secure`` is the
    verdict the lookup read live.
    """

    element: Any
    index: "int | None"
    role: str
    secure: bool


def _chain(
    walk: "windows_ffi.WalkResult",
    reads: _WalkReads,
    rec: ElementRec,
    secure: bool,
) -> "tuple[ChainElement, ...]":
    """The element at ``rec.walk_position``, then each container up to the window.

    Nearest first. A container :func:`build_snapshot` lists takes its index from
    ``rec.containers`` in turn, and one it elides takes none, by the same rule, so
    each container carries the index the model was shown. Empty when the containers
    listed here are not as many as the model's walk listed: the window changed above
    the element, and an index read off the path would name another control.
    """
    links = [ChainElement(walk.elements[rec.walk_position], rec.index, rec.role, secure)]
    shown = iter(rec.containers)
    at = walk.parents[rec.walk_position]
    while at is not None:
        element = walk.elements[at]
        role, name, value, live, _state = _read(element, reads)
        index = None
        # ``secure=`` as in :func:`build_snapshot`: a secure container is listed there.
        if not _is_elidable(role, name, value, secure=live):
            index = next(shown, None)
            if index is None:
                return ()
        links.append(ChainElement(element, index, role, live))
        at = walk.parents[at]
    if next(shown, None) is not None:
        return ()
    return tuple(links)


@contextmanager
def _answering(app: AppRef) -> Iterator[None]:
    """Run a walk or a lookup of *app*'s window only while the window answers.

    In order, before the block sends anything:

    * the window's :mod:`stuck_windows` entry is held for the whole block, so a call
      into a window an earlier call is stuck in is refused at once;
    * a window that is gone is refused as gone;
    * ``windows_ffi.window_responds`` sends the window's thread one ``WM_NULL``, and a
      window that does not answer it (the send waits out ``RESPONSE_PROBE_MS``, the UI
      Automation connection timeout, or returns at once for a thread the system counts
      as hung) is refused with no UI Automation call at all; a send that fails any
      other way goes on to the block.

    A UI Automation read that times out inside the block (``windows_ffi.UiaTimedOut``)
    becomes the same refusal. Every read that can raise it comes before the call's
    action, and the verbs that read again after sending (a scroll, between its pages and
    after the last, and a write to a drop-down) handle a timeout themselves, so the
    refusal's "nothing was sent" holds.
    """
    label = app.bundle_id or app.name
    with stuck_windows.hold(app.window_id, label):
        if not windows_ffi.window_is_live(app.window_id):
            raise ComputerUseError(_ERR_WINDOW_GONE.format(app=label))
        if not windows_ffi.window_responds(app.window_id):
            raise stuck_windows.not_responding(label)
        try:
            yield
        except windows_ffi.UiaTimedOut as exc:
            raise stuck_windows.not_responding(label) from exc


def secure_refusal(app: AppRef, rec: ElementRec, element: Any) -> "str | None":
    """The refusal of a write to *element*, which *rec* names, while it masks its value, read
    LIVE; ``None`` when it does not."""
    if not _secure_for_role(element, rec.role):
        return None
    return _ERR_SECURE_TARGET.format(index=rec.index, app=app.bundle_id or app.name, role=rec.role)


@contextmanager
def addressed(
    app: AppRef, rec: ElementRec, req: SnapshotRequest, *, for_write: bool = False
) -> "Iterator[Any | DriverResult]":
    """Yield the live UIA element ``rec`` names, or the drift refusal, then release it.

    ``for_write`` re-reads the SECURE flag off the resolved element and raises
    :class:`SecureTargetError` when it is masked. That check exists at the dispatch
    chokepoint too, and duplicating it here is deliberate on both counts:

    * the chokepoint judges the ``ElementRec`` from the walk the MODEL was shown, and
      a field can flip plain to password on the application's own timer in between —
      so that record can honestly report ``secure=False`` over a control that now
      masks its value. This read is live, against the element about to be written;
    * this module is reachable without the chokepoint (``kirocrew computer call`` is
      a debug harness, and a future caller need not route through ``tools._perform``),
      and a floor that exists at exactly one call site is not a floor.

    Fails CLOSED, because :func:`_secure_for_role` does: a read that fails or a
    provider that will not answer is treated as secure, so an unreadable field cannot
    get a write through.

    An action cannot reuse the walk that produced the model's tree, since that walk
    released every reference it returned, so it walks again, to the position the
    model's walk reached the element at (``rec.walk_position``). The driver passes its
    ceiling node and depth caps here, not the ones the model's tree was walked at, and
    the position still holds: the walk is breadth-first, so a larger node or depth
    budget only adds nodes after every node a smaller one reached. The index could not
    be found that way: the tree lists elements in containment order, so a larger walk
    lists more of them between two the model was shown.

    The walk stops at that position, through its ``stop`` callback, so the ceiling
    costs nothing past the addressed element: no later parent has its children read.
    Only the addressed element has its role and name read, and its secure flag only
    for a write (and, for :func:`addressed_chain`, the path's).

    **This is the drift check** for the Windows driver (``lookup_checks_drift``): the
    service makes no walk of its own. ``render.fingerprint`` of the element at that
    position must equal the addressed record's before the caller acts. When it does
    not, when the walk does not reach that position now, or for a record no Windows
    walk produced (``walk_position`` is -1), the caller gets ``lookup_drift.refused``
    (``isinstance(element, DriverResult)``) and returns it, having performed nothing;
    the service turns it into the drift refusal and drops the snapshot. The check is
    made on the element the action would reach, so an index and the element it acts
    on cannot part ways between a check and the action.

    The role AND the name are compared (UIA has no subrole). Both are needed, and the
    reason is data loss rather than tidiness: a toolbar that swapped Save for Delete
    leaves both as ``Button`` at the same position, so a role-only check accepts
    Delete and the action presses it. The name is what separates them.

    The lookup and the caller's block both run inside :func:`_answering`.
    """
    with _lookup(app, rec, req, for_write=for_write, chain=False) as (found, _links):
        yield found


@contextmanager
def addressed_chain(
    app: AppRef, rec: ElementRec, req: SnapshotRequest
) -> "Iterator[tuple[ChainElement, ...] | DriverResult]":
    """:func:`addressed` for a scroll: the element, then each container up to the window.

    Nearest first, from the same walk (see :func:`_chain`), so a container's index is
    the one the model was shown. The drift refusal when :func:`addressed` would yield
    it, and empty when the containers above the element changed. Every reference
    stays the walk's, released when the block exits. There is no ``for_write``: a
    scroll writes no value.
    """
    with _lookup(app, rec, req, for_write=False, chain=True) as (found, links):
        yield found if isinstance(found, DriverResult) else links


@contextmanager
def _lookup(
    app: AppRef, rec: ElementRec, req: SnapshotRequest, *, for_write: bool, chain: bool
) -> "Iterator[tuple[Any | DriverResult, tuple[ChainElement, ...]]]":
    """The walk behind :func:`addressed` and :func:`addressed_chain` (see :func:`addressed`).

    Yields the AddRef'd element, or the drift refusal, and the path :func:`_chain` reads
    when *chain* is asked for (empty otherwise, or when the element is not found). The
    walk and the caller's block run inside :func:`_answering`. A walk the time limit
    ended before the position raises ``stuck_windows.not_responding``, as a UI Automation
    timeout does.
    """
    with windows_ffi.dpi_awareness_scope(), _answering(app):
        if rec.walk_position < 0:
            yield lookup_drift.refused(rec.index, None), ()
            return
        root = windows_ffi.element_from_hwnd(app.window_id)
        with windows_ffi.owned(root):
            cache = windows_ffi.create_cache_request(scope=windows_ffi.TreeScope_Children)
            with windows_ffi.owned(cache):
                walked = itertools.count()
                reads = _WalkReads(app.window_id)
                walk = windows_ffi.walk_bounded(
                    root,
                    cache,
                    max_nodes=req.max_nodes,
                    max_depth=req.max_depth,
                    max_children_per_node=MAX_CHILDREN_PER_NODE,
                    stop=lambda element: next(walked) == rec.walk_position,
                    spends_depth=reads.spends_depth,
                    keeps=reads.keeps,
                )
                found: Any = None
                drift = lookup_drift.refused(rec.index, None)
                links: "tuple[ChainElement, ...]" = ()
                try:
                    if rec.walk_position >= len(walk.elements) and walk.time_truncated:
                        # Stopped short of the position by the time limit: nothing is
                        # known about the element there, so this is no drift.
                        raise stuck_windows.not_responding(app.bundle_id or app.name)
                    if rec.walk_position < len(walk.elements):
                        element = walk.elements[rec.walk_position]
                        now = _now(element, rec.index, reads)
                        # Role AND name: a toolbar that swapped Save for Delete leaves both
                        # as ``Button`` at this position, so a role-only check would accept
                        # Delete and press it.
                        # In a long list, two rows of one name can take turns at a
                        # position as it is scrolled, so a known place is compared too.
                        if render.fingerprint(now) != render.fingerprint(rec) or (
                            rec.walk_place and walk.places[rec.walk_position] != rec.walk_place
                        ):
                            drift = lookup_drift.refused(rec.index, _secured(element, now))
                        else:
                            if for_write and (refusal := secure_refusal(app, rec, element)):
                                # Read LIVE off this element, not from ``rec``: the field
                                # may have started masking since the model saw it. Raised
                                # rather than yielded so it cannot be confused with drift.
                                raise SecureTargetError(refusal)
                            secure = chain and _secure_for_role(element, now.role)
                            # AddRef so the yielded reference outlives the walk's own
                            # release in the ``finally`` below. ``add_ref`` returns None,
                            # so the pointer itself is what we keep.
                            windows_ffi.add_ref(element)
                            found = element
                            if chain:
                                links = _chain(walk, reads, rec, secure)
                    try:
                        yield (drift if found is None else found), links
                    finally:
                        windows_ffi.release(found)
                finally:
                    windows_ffi.release_all(walk.elements)


def _now(element: Any, index: int, reads: _WalkReads) -> ElementRec:
    """The record the lookup compares: *element*'s role and name, as the walk read them."""
    role, name = _role_and_name(element, reads)
    # UIA has no subrole, as in :func:`build_snapshot`.
    return ElementRec(index=index, role=role, subrole="", title=name)


def _secured(element: Any, now: ElementRec) -> ElementRec:
    """*now* with its secure verdict, read live, so the refusal names it as a snapshot would.

    Read only for a refusal, where the record is described to the model: a secure
    control is named by its role, never its title (``render.describe_record``).
    """
    return replace(now, secure=_secure_for_role(element, now.role))


def build_snapshot(app: AppRef, req: SnapshotRequest) -> Snapshot:
    """Walk *app*'s window into a :class:`Snapshot`, honouring every budget.

    One bounded cached walk (see :func:`windows_ffi.walk_bounded` for why the
    unbounded subtree build is unusable here), then one pass turning elements into
    records, in containment order (see :func:`_containment_order`). The secure flag is read LIVE per element rather than from the cache,
    because a field can flip plain to password on the application's own timer and
    a cached verdict would report False over the cleartext.

    Raises :class:`ComputerUseError` when the window is gone or does not answer
    (:func:`_answering`), which the driver converts into a refusal; every other
    failure degrades to the tree it managed to read.
    """
    with windows_ffi.dpi_awareness_scope(), _answering(app):
        origin = windows_ffi.window_bounds(app.window_id)
        title = windows_ffi.window_text(app.window_id) or app.window_title

        root = windows_ffi.element_from_hwnd(app.window_id)
        records: list[ElementRec] = []
        saw_secure = False
        with windows_ffi.owned(root):
            cache = windows_ffi.create_cache_request(scope=windows_ffi.TreeScope_Children)
            with windows_ffi.owned(cache):
                reads = _WalkReads(app.window_id)
                walk = windows_ffi.walk_bounded(
                    root,
                    cache,
                    max_nodes=req.max_nodes,
                    max_depth=req.max_depth,
                    max_children_per_node=MAX_CHILDREN_PER_NODE,
                    spends_depth=reads.spends_depth,
                    keeps=reads.keeps,
                )
                try:
                    index = 0
                    # Per walk position, the listed containers its children sit in,
                    # nearest first. Containment order reaches a parent before its
                    # children, so a child always finds its parent's entry filled.
                    inner: "list[tuple[int, ...]]" = [()] * len(walk.elements)
                    for at in _containment_order(walk.parents):
                        element = walk.elements[at]
                        parent = walk.parents[at]
                        containers = () if parent is None else inner[parent]
                        role, name, value, secure, state = _read(element, reads)
                        if secure:
                            saw_secure = True
                        if _is_elidable(role, name, value, secure=secure):
                            # Dropped WITHOUT consuming an index or a level: its
                            # children are listed in its place. A secure node is never
                            # dropped — see :func:`_is_elidable`.
                            inner[at] = containers
                            continue
                        inner[at] = (index, *containers)
                        actions = _actions(element, secure=secure)
                        on, mixed = _switch(
                            state if WINDOWS_ACTION_TOGGLE in actions else -1, value
                        )
                        enabled = windows_ffi.cached_prop(
                            element, windows_ffi.UIA_IsEnabledPropertyId
                        )
                        records.append(
                            ElementRec(
                                index=index,
                                role=role,
                                # UIA has no subrole. Left empty rather than
                                # synthesized: ``render.fingerprint`` includes it, so
                                # a fabricated value would make drift detection
                                # depend on our own invention.
                                subrole="",
                                title=name,
                                value=value,
                                on=on,
                                mixed=mixed,
                                actions=actions,
                                depth=1 + len(containers),
                                secure=secure,
                                enabled=enabled is not False,
                                frame=(
                                    None
                                    if secure
                                    else _local_frame(
                                        windows_ffi.cached_prop(
                                            element,
                                            windows_ffi.UIA_BoundingRectanglePropertyId,
                                        ),
                                        origin,
                                    )
                                ),
                                traits=_traits(element, role, secure=secure),
                                focused=windows_ffi.cached_prop(
                                    element, windows_ffi.UIA_HasKeyboardFocusPropertyId
                                )
                                is True,
                                walk_position=at,
                                walk_place=walk.places[at],
                                containers=containers,
                            )
                        )
                        index += 1
                finally:
                    windows_ffi.release_all(walk.elements)

    return Snapshot(
        app=app,
        elements=tuple(records),
        window_title=title,
        # ``time.monotonic``, never wall clock: a clock adjustment must not make a
        # stale snapshot look fresh.
        captured_at=time.monotonic(),
        truncated=walk.truncated,
        depth_truncated=walk.depth_truncated,
        walk_stop=walk.stop,
        walk_pending=walk.pending,
        has_secure=saw_secure,
        window_bounds=origin,
        walk_budget=req,
    )


def refresh_fingerprints(app: AppRef, req: SnapshotRequest) -> Snapshot:
    """Re-walk *app* for the pre-action drift check.

    A full walk rather than a targeted read: an index only means anything relative
    to a complete walk, so verifying "index 7 is still the Save button" requires
    reproducing the numbering that produced index 7.

    This is the expensive half of a mutating action on Windows — the tree is
    walked twice per action, and a cached walk of a large Chromium window is
    hundreds of milliseconds even at the node budget. ``want_image`` is ignored;
    the verification walk never captures pixels.
    """
    return build_snapshot(app, req)


__all__ = [
    "CONTROL_TYPE_ROLES",
    "ChainElement",
    "SecureTargetError",
    "MAX_CHILDREN_PER_NODE",
    "ELIDABLE_WINDOWS_ROLES",
    "addressed",
    "addressed_chain",
    "build_snapshot",
    "refresh_fingerprints",
    "secure_refusal",
]
