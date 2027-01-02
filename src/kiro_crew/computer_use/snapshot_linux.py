"""Assembles a :class:`Snapshot` from one AT-SPI walk and the window it walked.

The window is an X11 window, or on a Wayland session with no X server
(``linux_wayland``) the walked frame itself, measured by its own extents.

The walk (``atspi_tree.AtspiClient.walk``) has already decided what is secure;
this module only shapes the result for the renderer and the index:

* **Structure without noise.** A wrapper role (panel, filler, section and the
  like) with no name, no action, no text and no value is dropped, and its
  children take its depth, so the tree the model reads is the controls. The
  frame and every secure node are always kept: a dropped secure node would hide
  why the screenshot is withheld.
* **Dense indices in pre-order.** Index ``i`` of the snapshot is entry ``i`` of
  the :class:`WalkRefs`, which is how a later action finds the same accessible
  and re-checks it by role and name. Its surface is web when the node or any
  ancestor is a ``document web``, whose readback echoes a write (``effect``).
* **A secure node shows nothing of itself** but its kind: no name, no value, no
  actions, no geometry. It keeps ``focused`` and ``enabled``, which say where
  typing would go without saying what is there.
* **Frames are window-local**, relative to the window's client area, which is
  what ``window_bounds`` publishes and what a screenshot crops. A GTK 4 walk is read
  in GTK's own window coordinates, which measure from the window widget's origin
  rather than the X window's corner: the frame's own extents give that offset,
  ``_GTK_FRAME_EXTENTS`` the shadow around it, and when the frame's size does not
  then match the X window, every frame is withheld rather than guessed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from kiro_crew.computer_use.atspi_actions import says_disabled, vocabulary
from kiro_crew.computer_use.atspi_tree import (
    CONDITIONAL_TEXT_ROLES,
    ELIDABLE_ROLES,
    FIELD_ROLES,
    IFACE_EDITABLE_TEXT,
    IFACE_TEXT,
    ROLE_ALERT,
    ROLE_CHECK_BOX,
    ROLE_CHECK_MENU_ITEM,
    ROLE_COLUMN_HEADER,
    ROLE_COMBO_BOX,
    ROLE_DIALOG,
    ROLE_DOCUMENT_FRAME,
    ROLE_DOCUMENT_WEB,
    ROLE_ENTRY,
    ROLE_FRAME,
    ROLE_HEADING,
    ROLE_IMAGE,
    ROLE_LABEL,
    ROLE_LINK,
    ROLE_LIST,
    ROLE_LIST_BOX,
    ROLE_LIST_ITEM,
    ROLE_MENU,
    ROLE_MENU_BAR,
    ROLE_MENU_ITEM,
    ROLE_PAGE_TAB,
    ROLE_PAGE_TAB_LIST,
    ROLE_PARAGRAPH,
    ROLE_PASSWORD_TEXT,
    ROLE_POPUP_MENU,
    ROLE_PROGRESS_BAR,
    ROLE_PUSH_BUTTON,
    ROLE_PUSH_BUTTON_MENU,
    ROLE_RADIO_BUTTON,
    ROLE_RADIO_MENU_ITEM,
    ROLE_SCROLL_BAR,
    ROLE_SCROLL_PANE,
    ROLE_SLIDER,
    ROLE_SPIN_BUTTON,
    ROLE_SPLIT_PANE,
    ROLE_STATUS_BAR,
    ROLE_SWITCH,
    ROLE_TABLE_CELL,
    ROLE_TABLE_COLUMN_HEADER,
    ROLE_TABLE_ROW,
    ROLE_TEXT,
    ROLE_TOGGLE_BUTTON,
    ROLE_TOOL_BAR,
    ROLE_TREE,
    ROLE_TREE_ITEM,
    ROLE_TREE_TABLE,
    ROLE_WINDOW,
    STATE_CHECKED,
    STATE_EDITABLE,
    STATE_EXPANDED,
    STATE_FOCUSED,
    STATE_PRESSED,
    STATE_READ_ONLY,
    STATE_SELECTED,
    TEXT_INPUT_ROLES,
    Node,
    Walk,
    WalkRefs,
    extents_are_window_relative,
    takes_typing,
)
from kiro_crew.computer_use.types import (
    SURFACE_NATIVE,
    SURFACE_WEB,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.computer_use.x11_capture import CaptureResult

#: AT-SPI role number to the compact role the renderer prints. A role not here
#: prints as its AT-SPI name with the spaces taken out.
ROLE_COMPACT: dict[int, str] = {
    ROLE_FRAME: "window",
    ROLE_WINDOW: "window",
    ROLE_DIALOG: "dialog",
    ROLE_ALERT: "alert",
    ROLE_PUSH_BUTTON: "button",
    ROLE_PUSH_BUTTON_MENU: "menubutton",
    ROLE_TOGGLE_BUTTON: "togglebutton",
    ROLE_CHECK_BOX: "checkbox",
    ROLE_RADIO_BUTTON: "radiobutton",
    ROLE_CHECK_MENU_ITEM: "menuitem",
    ROLE_RADIO_MENU_ITEM: "menuitem",
    ROLE_MENU_ITEM: "menuitem",
    ROLE_MENU_BAR: "menubar",
    ROLE_POPUP_MENU: "menu",
    ROLE_MENU: "menu",
    ROLE_TOOL_BAR: "toolbar",
    ROLE_PAGE_TAB: "tab",
    ROLE_PAGE_TAB_LIST: "tablist",
    ROLE_COMBO_BOX: "combobox",
    ROLE_SPIN_BUTTON: "spinbutton",
    ROLE_TEXT: "textfield",
    ROLE_ENTRY: "textfield",
    ROLE_PASSWORD_TEXT: "textfield",
    ROLE_TABLE_CELL: "cell",
    ROLE_TABLE_ROW: "row",
    ROLE_COLUMN_HEADER: "columnheader",
    ROLE_TABLE_COLUMN_HEADER: "columnheader",
    ROLE_LIST_ITEM: "listitem",
    ROLE_LIST_BOX: "list",
    ROLE_LIST: "list",
    ROLE_TREE_ITEM: "treeitem",
    ROLE_TREE_TABLE: "treetable",
    ROLE_TREE: "tree",
    ROLE_SCROLL_PANE: "scrollarea",
    ROLE_SCROLL_BAR: "scrollbar",
    ROLE_SPLIT_PANE: "splitgroup",
    ROLE_STATUS_BAR: "statusbar",
    ROLE_DOCUMENT_WEB: "webarea",
    ROLE_DOCUMENT_FRAME: "document",
    ROLE_LINK: "link",
    ROLE_LABEL: "label",
    ROLE_SLIDER: "slider",
    ROLE_SWITCH: "switch",
    ROLE_PROGRESS_BAR: "progressbar",
    ROLE_IMAGE: "image",
    ROLE_HEADING: "heading",
    ROLE_PARAGRAPH: "paragraph",
}

#: ``ATSPI_STATE_INDETERMINATE``, which only this walk reads.
STATE_INDETERMINATE = 32
#: Where GTK 3 says a part is that it takes to be out of view.
NO_PLACE = -(2**31)

#: Roles whose value is their on or off state.
TOGGLE_ROLES: frozenset[int] = frozenset(
    {
        ROLE_CHECK_BOX,
        ROLE_RADIO_BUTTON,
        ROLE_TOGGLE_BUTTON,
        ROLE_CHECK_MENU_ITEM,
        ROLE_RADIO_MENU_ITEM,
        ROLE_SWITCH,
    }
)

#: A role name that is not in the table comes from the app (``GetRoleName``), so
#: it is cut to a short run of letters and digits before it is printed.
_MAX_ROLE_CHARS = 32
_UNKNOWN_ROLE = "unknown"


def compact_role(node: Node) -> str:
    """The role the renderer prints for *node*."""
    compact = ROLE_COMPACT.get(node.role)
    if compact:
        return compact
    name = "".join(ch for ch in node.role_name.lower() if ch.isascii() and ch.isalnum())
    return name[:_MAX_ROLE_CHARS] or _UNKNOWN_ROLE


def _elidable(node: Node) -> bool:
    return (
        node.role in ELIDABLE_ROLES
        and not node.name
        and not node.text
        and node.value is None
        and not node.secure
        and not vocabulary(node)
    )


def _mixed(node: Node) -> bool:
    """A box that is ticked in part is neither on nor off, whatever else it says."""
    return node.role in TOGGLE_ROLES and STATE_INDETERMINATE in node.states


def _value(node: Node) -> str:
    if _mixed(node):
        return ""
    if node.role in TOGGLE_ROLES:
        return "1" if node.states & {STATE_CHECKED, STATE_PRESSED} else "0"
    if node.text:
        return node.text
    if node.value is not None:
        return f"{node.value:g}"
    return ""


def _traits(node: Node) -> tuple[str, ...]:
    states = node.states
    traits: list[str] = []
    if STATE_SELECTED in states:
        traits.append(TRAIT_SELECTED)
    if STATE_EXPANDED in states:
        traits.append(TRAIT_EXPANDED)
    if (
        STATE_EDITABLE in states
        and STATE_READ_ONLY not in states
        and (node.role in TEXT_INPUT_ROLES or node.role in CONDITIONAL_TEXT_ROLES)
    ):
        traits.append(TRAIT_EDITABLE)
    return tuple(traits)


#: How far, in pixels, a GTK 4 frame's size may differ from its X window's (less the
#: shadow) and still be taken for the window the X window holds. GTK floors each level.
FRAME_SIZE_SLACK_PX = 2

Frame = tuple[float, float, float, float]


class Window(Protocol):
    """What a snapshot reads of its window: the title, and the rectangle frames measure from."""

    @property
    def title(self) -> str: ...

    @property
    def bounds(self) -> tuple[int, int, int, int]: ...


def _frame(node: Node, origin: tuple[int, int]) -> Frame | None:
    if node.extents is None:
        return None
    ex, ey, ew, eh = node.extents
    if ew <= 0 or eh <= 0 or ex == NO_PLACE:
        return None
    return (float(ex - origin[0]), float(ey - origin[1]), float(ew), float(eh))


def _placement(
    win: Window, walk: Walk, frame_extents: tuple[int, int, int, int] | None
) -> Callable[[Node], Frame | None]:
    """How a node's extents become a window-local frame, for this walk in this window.

    GTK 4 window coordinates add up every ancestor's bounds, the window widget's
    own included, and those are measured from the widget's origin: the frame's own
    extents ``(fx, fy)`` are the X window's corner in that system, negated. So the
    frame itself sits at the shadow's ``(left, top)``, and a descendant at
    ``x - 2 * fx + left``. The frame's size is the check: it must be the X window's
    less the shadow, or the offset is not known and no node gets a frame.
    """
    bx, by, bw, bh = win.bounds
    if not extents_are_window_relative(walk.toolkit):
        return lambda node: _frame(node, (bx, by))
    root = walk.nodes[0].extents if walk.nodes else None
    left, right, top, bottom = frame_extents or (0, 0, 0, 0)
    if (
        root is None
        or abs(root[2] - (bw - left - right)) > FRAME_SIZE_SLACK_PX
        or abs(root[3] - (bh - top - bottom)) > FRAME_SIZE_SLACK_PX
    ):
        return lambda node: None
    fx, fy = root[0], root[1]
    own = (fx - left, fy - top)
    inner = (2 * fx - left, 2 * fy - top)
    return lambda node: _frame(node, own if node.parent < 0 else inner)


def _record(
    node: Node,
    index: int,
    depth: int,
    *,
    toolkit: tuple[str, str],
    focused: bool,
    place: Callable[[Node], Frame | None],
) -> ElementRec:
    enabled = not says_disabled(node.states, toolkit)
    role = compact_role(node)
    if node.secure:
        return ElementRec(
            index=index,
            role=role,
            subrole=node.secure_reason,
            depth=depth,
            secure=True,
            enabled=enabled,
            focused=focused,
        )
    value = _value(node)
    typed_in = takes_typing(node)
    # What can be edited can have its contents as its name. Only a text that was read tells the
    # two apart, and only of a field is the name read again after it.
    editable = STATE_EDITABLE in node.states or IFACE_EDITABLE_TEXT in node.interfaces
    unread = node.text_unread if typed_in and IFACE_TEXT in node.interfaces else editable
    # A label whose text is its name would print the same words twice. What takes
    # typed text keeps it: there the text is what it holds.
    if node.text and value == node.name and not typed_in and node.role not in TOGGLE_ROLES:
        value = ""
    return ElementRec(
        index=index,
        role=role,
        subrole=node.role_name,
        title=node.name,
        value=value,
        mixed=_mixed(node),
        actions=vocabulary(node),
        depth=depth,
        enabled=enabled,
        frame=place(node),
        traits=_traits(node),
        focused=focused,
        unread=unread or (typed_in and node.text_unread),
    )


def build_snapshot(
    app: AppRef,
    win: Window,
    walk: Walk,
    req: SnapshotRequest,
    *,
    captured_at: float,
    frame_extents: tuple[int, int, int, int] | None = None,
) -> tuple[Snapshot, WalkRefs]:
    """The snapshot of *walk* in *win*, and the refs a later action re-checks against.

    *frame_extents* is the window's ``_GTK_FRAME_EXTENTS`` ``(left, right, top,
    bottom)``, read only for a walk in window coordinates.
    """
    nodes = walk.nodes
    depths: list[int] = []
    dropped: list[bool] = []
    webs: list[bool] = []
    kept: list[tuple[Node, int]] = []
    surfaces: list[str] = []
    for i, node in enumerate(nodes):
        parent = node.parent
        if 0 <= parent < i:
            depth = depths[parent] + (0 if dropped[parent] else 1)
        else:
            depth = 0
        depths.append(depth)
        web = node.role == ROLE_DOCUMENT_WEB or (0 <= parent < i and webs[parent])
        webs.append(web)
        drop = i > 0 and _elidable(node)
        dropped.append(drop)
        if not drop:
            kept.append((node, depth))
            surfaces.append(SURFACE_WEB if web else SURFACE_NATIVE)
    # At most one record is the focused one; the deepest focused node is the
    # specific control, where a container may also report FOCUSED.
    focus_at = -1
    for at, (node, _depth) in enumerate(kept):
        if STATE_FOCUSED in node.states:
            focus_at = at
    place = _placement(win, walk, frame_extents)
    elements = tuple(
        _record(node, at, depth, toolkit=walk.toolkit, focused=at == focus_at, place=place)
        for at, (node, depth) in enumerate(kept)
    )
    # What is selected in a field that hides its text, or that did not give it, is not told.
    at_focus = kept[focus_at][0] if focus_at >= 0 else None
    untold = at_focus is not None and (
        at_focus.secure or (at_focus.role in FIELD_ROLES and at_focus.text_unread)
    )
    bx, by, bw, bh = win.bounds
    snap = Snapshot(
        app=app,
        elements=elements,
        window_title=win.title,
        captured_at=captured_at,
        truncated=walk.truncated or bool(walk.stop),
        depth_truncated=walk.depth_truncated,
        walk_stop=walk.stop,
        has_secure=walk.saw_secure or any(rec.secure for rec in elements),
        window_bounds=(float(bx), float(by), float(bw), float(bh)),
        selected_text="" if untold else walk.selected_text,
        selected_from="" if untold else walk.selected_from,
        walk_budget=req,
    )
    refs = WalkRefs(
        window_key=app.window_key,
        refs=tuple(node.ref for node, _depth in kept),
        roles=tuple(node.role for node, _depth in kept),
        names=tuple(node.name for node, _depth in kept),
        surfaces=tuple(surfaces),
        toolkit=walk.toolkit,
        captured_at=captured_at,
    )
    return snap, refs


def attach_capture(snap: Snapshot, cap: CaptureResult) -> Snapshot:
    """*snap* with the capture's JPEG, or with the reason there is none."""
    if cap.jpeg:
        return replace(snap, image_jpeg=cap.jpeg, image_width=cap.width, image_height=cap.height)
    return replace(snap, image_omitted=cap.omitted)


__all__ = [
    "FRAME_SIZE_SLACK_PX",
    "ROLE_COMPACT",
    "TOGGLE_ROLES",
    "Window",
    "attach_capture",
    "build_snapshot",
    "compact_role",
]
