"""Select a macOS row or cell by accessibility, as a single pointer click does.

A single left click by ``element_index`` on an ``AXRow`` or ``AXCell`` that offers no
``AXPress`` would otherwise go down the press ladder, whose ``AXOpen`` OPENS the item:
on a Finder row that launches the file, where a pointer click only selects it. So
:meth:`MacOSBackend._click_accessibility
<kiro_crew.computer_use.macos_driver.MacOSBackend._click_accessibility>` asks
:func:`routes` first, and a click it routes becomes one write of ``AXSelected``, read
back through the element it wrote. The ladder still runs, as before, for a double
click, a right click, a row that offers ``AXPress``, a row whose ``AXSelected``
accessibility reports cannot be written, and a row on a web page. A fast run
(``structured.guarded``) is held to the selection, so for it nothing runs in the place of
the last two.

The order, inside the caller's ``_addressed`` scope:

1. **Whether it can be selected**: ``AXSelected`` settable, read live.
2. **The surface** (:func:`set_value_macos.surface_of`). A web page hands the click
   back to the ladder with nothing sent. A settable state or a surface that could not
   be read refuses with :data:`ERR_SELECT_UNREAD` and nothing sent: the click may be a
   selection, and the ladder's ``AXOpen`` would open the item instead.
3. **The enabled state**, read live through the driver's own check, refusing a row
   that reports disabled right now as a press is refused.
4. **The state before**: the element's ``AXSelected`` and, when it already reads
   selected, whether its container lists it alone.
5. **The write**: a row becomes the whole selection of its list, where the list lets
   that be set, and else ``AXSelected`` of the element is set to true. Finder's side bar
   shows a row with the second as selected and does not go there. Either goes out under
   its element's own messaging timeout, once the driver's last question (*ask*) let it
   through, with nothing read in between. An error refuses, and nothing is sent in its
   place: opening the item instead would be a different action from the click. A write
   that got no answer before its timeout is an ok result whose Effect reports
   ``timed_out``.
6. **The state after**, with :func:`effect.reread`'s bounded rereads, then **the
   container's selection** (the nearest table, outline, list or browser at most
   :data:`CONTAINER_HOPS` parents up). A pointer click makes the row the whole
   selection, and a write of ``AXSelected`` may add it to the selection instead, so
   only a container that lists the row alone confirms it. Another item listed with it
   is named in the text and leaves the fact inconclusive, and so does a container or
   a list that cannot be read. A row that was already selected reads unchanged only
   when its container listed it alone before the write as well: with other items
   selected too, the write can narrow the selection to the row (an outline does),
   which is a change.

Every read stops at :data:`set_value_macos.READBACK_BUDGET_SECS` on this module's
monotonic clock. A stop, or an unreadable answer, leaves the fact inconclusive and
reads nothing more.
"""

from __future__ import annotations

import time
from typing import Callable

from kiro_crew.computer_use import disabled_target, effect, macos_ffi, set_value_macos
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    AX_ROLE,
    AX_SELECTED,
    MOUSE_BUTTON_LEFT,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    ROW_BEARING_ROLES,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    AppRef,
    DriverResult,
    EffectFact,
    ElementRec,
)

#: The roles a single click selects, and the attribute their container lists the
#: selected ones in.
SELECTION_ATTRIBUTE: dict[str, str] = {"AXRow": "AXSelectedRows", "AXCell": "AXSelectedCells"}
#: A row's container is its parent; a cell's is its row's parent.
CONTAINER_HOPS = 2
#: Two entries are enough to tell "the element alone" from "it and another".
_SELECTION_READ_LIMIT = 2
#: What a refusal of a disabled row names as the action it held back.
SELECT_ACTION = "the selection"
#: Surfaces whose ``AXSelected`` is the control's own state. A document window's is:
#: only an edit of its text goes unregistered, and a selection is not an edit.
_OWN_STATE_SURFACES = (SURFACE_NATIVE, SURFACE_DOCUMENT)
_NEXT_ROUTE = (
    "To open it, click it with click_count 2; to run an action it lists, use "
    "computer_perform_action"
)
#: The write came back with an error. Nothing else was sent in its place, and nothing
#: was read back, so the text does not say what the row holds now.
ERR_SELECT_REFUSED = (
    "element {index} was not selected: the app refused the selection (AX error {err}), "
    "and nothing else was sent in its place. " + _NEXT_ROUTE
)
#: Whether the row can be selected, or whether it sits on a web page, could not be read.
#: Nothing was sent: the click may be a selection, and opening the item is not one.
ERR_SELECT_UNREAD = (
    "element {index} was not selected: accessibility could not tell whether a click "
    "selects it, so nothing was sent. Call computer_get_state and try again. " + _NEXT_ROUTE
)
#: The write answered success, and the element still reads as not selected after the
#: rereads. Finder answers so for a place in its side bar while the Command key is down: it opens
#: the place in a new tab.
ERR_SELECT_NOT_APPLIED = (
    "element {index} was not selected: it still reads as not selected. The app can have done "
    "something else with it, such as open it in a new tab. " + _NEXT_ROUTE
)
OTHERS_SELECTED = "; other items in its list are selected too"


def routes(rec: ElementRec, button: str, count: int) -> bool:
    """True when the click on *rec* is one a pointer would make a selection.

    The record's role and actions are what the model was shown, and ``_addressed``
    has already checked the live element still has that role. Nothing is read here:
    :func:`select` reads the live state, so no other click pays for it.
    """
    return (
        button == MOUSE_BUTTON_LEFT
        and count == 1
        and rec.role in SELECTION_ATTRIBUTE
        and AX_PRESS_ACTION not in rec.actions
    )


def select(
    app: AppRef,
    rec: ElementRec,
    element: object,
    *,
    disabled: Callable[[object], bool],
    ask: Callable[[], None],
) -> "DriverResult | None":
    """Select *element* and read it back, or ``None`` to hand the click to the ladder.

    ``None`` means nothing was sent: accessibility reports that ``AXSelected`` cannot
    be written there, or the row is on a web page. A result is the click's own answer:
    ok with an :class:`EffectFact`, or a refusal. *disabled* is the driver's live
    enabled read, so one function owns that read for every click. *ask* raises when the
    write may not be sent any more.
    """
    deadline = time.monotonic() + set_value_macos.READBACK_BUDGET_SECS
    settable = macos_ffi.ax_settable_opt(element, AX_SELECTED)
    if settable is False:
        return None
    surface = set_value_macos.surface_of(element, deadline)
    if surface == SURFACE_WEB:
        return None
    if settable is None or surface not in _OWN_STATE_SURFACES:
        return DriverResult(ok=False, text=ERR_SELECT_UNREAD.format(index=rec.index), app=app)
    if disabled(element):
        return disabled_target.refusal(app, rec, SELECT_ACTION)
    before = _selected(element, deadline)
    attribute = SELECTION_ATTRIBUTE[rec.role]
    alone_before = _selection_alone(element, attribute, deadline) if before else None
    err, timed_out = _write(rec, element, attribute, deadline, ask)
    if timed_out:
        return DriverResult(ok=True, text=_sent_text(rec.index), app=app, effect=effect.TIMED_OUT)
    if err != macos_ffi.AX_ERR_SUCCESS:
        return DriverResult(
            ok=False, text=ERR_SELECT_REFUSED.format(index=rec.index, err=err), app=app
        )
    if before is None:
        return _ok(app, _sent_text(rec.index), READBACK_INCONCLUSIVE)
    after = effect.reread(lambda: _selected(element, deadline), lambda read: read is not False)
    if after is not True:
        if after is False and before is False:
            return DriverResult(
                ok=False, text=ERR_SELECT_NOT_APPLIED.format(index=rec.index), app=app
            )
        return _ok(app, _sent_text(rec.index), READBACK_INCONCLUSIVE)
    alone = _selection_alone(element, attribute, deadline)
    text = f"selected element {rec.index}" + ("" if alone is not False else OTHERS_SELECTED)
    if alone is not True:
        return _ok(app, text, READBACK_INCONCLUSIVE)
    if before and alone_before is True:
        return _ok(app, text, READBACK_UNCHANGED)
    return _ok(app, text, READBACK_MATCHED)


def _write(
    rec: ElementRec, element: object, attribute: str, deadline: float, ask: Callable[[], None]
) -> "tuple[int, bool]":
    """Make *element* the selection: ``(ax_error, timed_out)``."""
    around = _container(element, deadline) if rec.role == "AXRow" else None
    try:
        if around is not None and macos_ffi.ax_settable_opt(around, attribute):
            return macos_ffi.ax_set_only_bounded(around, attribute, element, ask=ask)
        return macos_ffi.ax_set_true_bounded(element, AX_SELECTED, ask=ask)
    finally:
        macos_ffi.release_all([around])


def _ok(app: AppRef, text: str, readback: str) -> DriverResult:
    """The ok result, read through the element written on a surface it owns."""
    return DriverResult(
        ok=True, text=text, app=app, effect=EffectFact(readback=readback, same_handle=True)
    )


def _sent_text(index: int) -> str:
    """Result prose for a selection the element did not read back as made."""
    return f"sent the selection to element {index}"


def _selected(element: object, deadline: float) -> "bool | None":
    """*element*'s ``AXSelected``, or ``None`` when unreadable or past *deadline*."""
    if time.monotonic() >= deadline:
        return None
    return macos_ffi.ax_bool_opt(element, AX_SELECTED)


def _selection_alone(element: object, attribute: str, deadline: float) -> "bool | None":
    """Whether the container's *attribute* lists *element* and nothing else.

    True when it lists only *element*, False when it lists another element, and
    ``None`` when the container, its list or an entry in it cannot be read, or the
    list does not hold *element*: the selection is then unproven either way.
    """
    container = _container(element, deadline)
    if container is None:
        return None
    try:
        if time.monotonic() >= deadline:
            return None
        element_type = macos_ffi.type_ids().ax_element
        with macos_ffi.ax_owned_attr(container, attribute) as (raw, err):
            if err != macos_ffi.AX_ERR_SUCCESS or raw is None:
                return None
            items = macos_ffi.cf_array_items(raw, limit=_SELECTION_READ_LIMIT)
            listed = [item for item in items if macos_ffi.cf_is(item, element_type)]
            if any(not macos_ffi.same_element(item, element) for item in listed):
                return False
            return True if len(items) == len(listed) == 1 else None
    finally:
        macos_ffi.release_all([container])


def _container(element: object, deadline: float) -> "object | None":
    """The nearest row-bearing ancestor within :data:`CONTAINER_HOPS`, retained, or ``None``.

    Every parent passed on the way is released; the caller releases the one returned.
    """
    passed: list = []
    current = element
    try:
        for _ in range(CONTAINER_HOPS):
            if time.monotonic() >= deadline:
                return None
            parent = macos_ffi.ax_parent(current)
            if parent is None:
                return None
            if macos_ffi.ax_str(parent, AX_ROLE) in ROW_BEARING_ROLES:
                return parent
            passed.append(parent)
            current = parent
        return None
    finally:
        macos_ffi.release_all(passed)


__all__ = [
    "CONTAINER_HOPS",
    "ERR_SELECT_NOT_APPLIED",
    "ERR_SELECT_REFUSED",
    "ERR_SELECT_UNREAD",
    "OTHERS_SELECTED",
    "SELECTION_ATTRIBUTE",
    "SELECT_ACTION",
    "routes",
    "select",
]
