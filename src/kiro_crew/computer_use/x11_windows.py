"""Top-level X11 windows, who owns them, and what covers them.

The native Linux driver lists an app by its windows, so this module decides
which windows are an app's own, which process made each one, and where each one
sits in the stacking order. Every read goes through one
:class:`~kiro_crew.computer_use.x11_wire.X11Connection`, and nothing is kept
past the call: atoms are interned per call because a restarted server numbers
them anew.

Candidates come from the window manager's lists when it publishes them
(EWMH ``_NET_CLIENT_LIST_STACKING``, then ``_NET_CLIENT_LIST``), else from the
root window's children, which is the only source on a host with no window
manager.

The owner rule fails closed. The X server learns a client's pid from its socket
peer credentials, so the X-Resource answer is the owner, and a pid a client
writes into ``_NET_WM_PID`` is only a cross-check. A window is left out when the
server reports no pid or several, when it belongs to the server itself (client
base 0), when ``WM_CLIENT_MACHINE`` names another host (a forwarded client
whose socket peer is the local ssh), or when ``_NET_WM_PID`` disagrees with the
X-Resource pid and with that pid's innermost namespace pid. The namespace pid
is what a Flatpak app sees and writes there.
"""

from __future__ import annotations

import functools
import logging
import os
import socket
import struct
from dataclasses import dataclass
from typing import Callable, Sequence

from kiro_crew.bounded_read import bounded_read
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.x11_wire import PropertyReply, X11Connection, X11RequestError

logger = logging.getLogger(__name__)

#: Window types that are an application's own window. An absent type is a
#: normal window. Desktop, dock, menu, tooltip and notification windows are
#: shell furniture or transient decoration, never an app the model may drive.
APP_WINDOW_TYPES = (
    "",
    "_NET_WM_WINDOW_TYPE_NORMAL",
    "_NET_WM_WINDOW_TYPE_DIALOG",
    "_NET_WM_WINDOW_TYPE_UTILITY",
)
#: More than any ``text_limit`` shows, so a title is not cut through a credential.
MAX_TITLE_CHARS = 25_000
#: ``_NET_WM_DESKTOP``'s value for a window shown on every workspace (EWMH).
ALL_DESKTOPS = 0xFFFFFFFF
#: Parent hops from a client window to the root. Window managers nest a client
#: two or three levels deep; a longer chain is a broken or hostile tree.
MAX_TOPLEVEL_HOPS = 16
#: Child hops when aiming a posted event at the deepest window under a point.
MAX_POST_HOPS = 32
#: Candidate windows considered per listing. A real desktop has tens; the cap
#: bounds the round trips a hostile window list can cost.
MAX_CANDIDATES = 4096
#: Windows below one app window read when looking for a window another client
#: embedded there. A GTK, Qt or Chromium window has a handful; past the cap the
#: walk stops and counts as having found one.
MAX_SUBTREE_WINDOWS = 512

ERR_NO_XRES = "the X server has no X-Resource extension"
ERR_OLD_XRES = "the X server has X-Resource {major}.{minor}, and 1.2 is needed"
ERR_OWN_PID = "the X server reports a different process for Kiro Crew's own connection"

_XRES_MIN_VERSION = (1, 2)
#: Property lengths, in 32-bit units. A title of MAX_TITLE_CHARS needs at most
#: four bytes a character; a host name is at most 255 bytes.
_TITLE_LONGS = MAX_TITLE_CHARS
_CLASS_LONGS = 256
_MACHINE_LONGS = 64
_SHORT_LIST_LONGS = 64
_WINDOW_LIST_LONGS = MAX_CANDIDATES
#: A process id the kernel can hand out fits a signed 32-bit int.
_MAX_PID = (1 << 31) - 1
#: /proc/<pid>/status is a couple of kilobytes; comm is at most 16 bytes.
_STATUS_BYTES = 16 * 1024
_COMM_BYTES = 64
_NSPID_PREFIX = "NSpid:"

Rect = tuple[int, int, int, int]


class OwnerUnprovable(xw.X11Error):
    """The X server cannot prove which process owns a window. ``str`` is one sentence."""


@dataclass(frozen=True)
class X11Window:
    """One application window, as listed for one dispatch.

    ``frame`` is the ancestor that is a child of the root, which is ``xid``
    itself when no window manager reparents. ``bounds`` is the client window's
    inside (x, y, width, height) in root coordinates. ``stack_index`` 0 is the
    topmost listed window. ``exe_name`` is the basename of ``/proc/<pid>/exe``.
    """

    xid: int
    frame: int
    pid: int
    title: str
    wm_instance: str
    wm_class: str
    comm: str
    exe_name: str
    flatpak_id: str
    bounds: Rect
    viewable: bool
    hidden: bool
    stack_index: int
    # ``False`` when ``_NET_WM_NAME`` is there and gave no text, whatever ``WM_NAME``
    # gives; when there is no ``_NET_WM_NAME``, or an empty one, and ``WM_NAME`` is there
    # and gave no text; or when the title comes from a value that gave only part of it
    # (see :func:`_title`). ``WM_NAME`` is not read when ``_NET_WM_NAME`` gives text.
    # ``title`` is then what was read, which the target policy cannot judge as the
    # window's title. "" there is unknown, not untitled.
    title_read: bool = True


class _Atoms:
    """Atoms looked up for one call, never created and never kept past it."""

    def __init__(self, conn: X11Connection) -> None:
        self._conn = conn
        self._known: dict[str, int] = {}

    def __call__(self, name: str) -> int:
        atom = self._known.get(name)
        if atom is None:
            atom = self._known[name] = self._conn.intern_atom(name)
        return atom


def client_base(conn: X11Connection, xid: int) -> int:
    """The resource-id base of the client that created *xid*. 0 is the server."""
    return xid & ~conn.setup.resource_id_mask


def prove_owner_channel(conn: X11Connection, *, own_pid: int | None = None) -> int:
    """Check that X-Resource names owners truthfully here; return its major opcode.

    The server must report this process for this connection. That proves the
    driver is a local client in the server's pid namespace, so the pids it
    reports for other clients are pids this process can look up in /proc.
    """
    expected = os.getpid() if own_pid is None else own_pid
    info = conn.query_extension(xw.EXT_XRES)
    if not info.present:
        raise OwnerUnprovable(ERR_NO_XRES)
    major, minor = conn.xres_query_version(info.major_opcode)
    if (major, minor) < _XRES_MIN_VERSION:
        raise OwnerUnprovable(ERR_OLD_XRES.format(major=major, minor=minor))
    if conn.xres_client_pids(info.major_opcode, conn.setup.resource_id_base) != (expected,):
        raise OwnerUnprovable(ERR_OWN_PID)
    return info.major_opcode


# Property decoding.


def _values32(reply: PropertyReply | None, type_atom: int) -> tuple[int, ...] | None:
    """The format-32 values of *reply* when it has type *type_atom*, else None."""
    if reply is None or not type_atom or reply.type != type_atom or reply.format != 32:
        return None
    count = len(reply.value) // 4
    return struct.unpack_from(f"<{count}I", reply.value, 0)


def _read(conn: X11Connection, window: int, prop: int, *, long_length: int) -> PropertyReply | None:
    if not prop:
        return None
    return conn.get_property(window, prop, long_length=long_length)


def _text(raw: bytes, *, utf8: bool) -> str:
    head = raw.split(b"\0", 1)[0]
    return head.decode("utf-8", errors="replace") if utf8 else head.decode("latin-1")


def _window_list(conn: X11Connection, atoms: _Atoms, name: str) -> list[int]:
    reply = _read(conn, conn.root, atoms(name), long_length=_WINDOW_LIST_LONGS)
    return list(_values32(reply, xw.ATOM_WINDOW) or ())


def _title(conn: X11Connection, atoms: _Atoms, xid: int) -> tuple[str, bool]:
    """The window's title, and whether it was read in full.

    Not read when ``_NET_WM_NAME`` is there and gives no text (a type or format this does
    not decode, or a value that begins with a NUL), whatever ``WM_NAME`` gives; when there
    is no ``_NET_WM_NAME``, or an empty one, and ``WM_NAME`` is there and gives no text; or
    when the title comes from a value that gives only part of it (:func:`_whole`).
    ``WM_NAME`` is not read when ``_NET_WM_NAME`` gives text. A window has no title,
    which is read, when neither property gives text and each one it has is an empty value
    this decodes (a ``_NET_WM_NAME`` of type ``UTF8_STRING`` in format 8, a ``WM_NAME`` in
    format 8), and when it has neither property. An empty ``_NET_WM_NAME`` of another type
    or format is not read, whatever ``WM_NAME`` gives; an empty ``WM_NAME`` in another
    format is not read either, so that window is left out where there is no
    ``_NET_WM_NAME`` text.
    """
    utf8_string = atoms("UTF8_STRING")
    reply = _read(conn, xid, atoms("_NET_WM_NAME"), long_length=_TITLE_LONGS)
    unread = reply is not None and reply.type != 0
    if reply is not None and utf8_string and reply.type == utf8_string and reply.format == 8:
        title = _text(reply.value, utf8=True)
        if title:
            return title[:MAX_TITLE_CHARS], _whole(reply, title)
        unread = bool(reply.value)
    reply = _read(conn, xid, xw.ATOM_WM_NAME, long_length=_TITLE_LONGS)
    if reply is None or reply.format != 8:
        return "", not (unread or (reply is not None and reply.type != 0))
    utf8 = bool(utf8_string) and reply.type == utf8_string
    text = _text(reply.value, utf8=utf8)
    if text:
        return text[:MAX_TITLE_CHARS], _whole(reply, text) and not unread
    return "", not (unread or reply.value)


def _whole(reply: PropertyReply, text: str) -> bool:
    """Whether *text*, the title decoded from *reply*, is all of the name.

    Not when the value holds a NUL, where the text stops, wherever it is; nor when the
    read or :data:`MAX_TITLE_CHARS` cut it. The title kept is the same either way.
    """
    return b"\0" not in reply.value and not reply.bytes_after and len(text) <= MAX_TITLE_CHARS


def _wm_class(conn: X11Connection, xid: int) -> tuple[str, str] | None:
    """``(instance, class)`` from WM_CLASS, or None when the window has none."""
    reply = _read(conn, xid, xw.ATOM_WM_CLASS, long_length=_CLASS_LONGS)
    if reply is None or reply.format != 8:
        return None
    parts = reply.value.split(b"\0")
    names: list[str] = []
    for raw in (parts[0], parts[1] if len(parts) > 1 else b""):
        # ICCCM says STRING (Latin-1); toolkits write their UTF-8 program name.
        try:
            names.append(raw.decode("utf-8"))
        except UnicodeDecodeError:
            names.append(raw.decode("latin-1"))
    return names[0], names[1]


def _window_type_allowed(conn: X11Connection, atoms: _Atoms, xid: int) -> bool:
    reply = _read(conn, xid, atoms("_NET_WM_WINDOW_TYPE"), long_length=_SHORT_LIST_LONGS)
    if reply is None:
        return True
    types = _values32(reply, xw.ATOM_ATOM)
    if types is None:
        return False
    if not types:
        return True
    allowed = {atoms(name) for name in APP_WINDOW_TYPES if name}
    allowed.discard(0)
    return types[0] in allowed


def _hidden(conn: X11Connection, atoms: _Atoms, xid: int) -> bool:
    hidden_atom = atoms("_NET_WM_STATE_HIDDEN")
    if not hidden_atom:
        return False
    reply = _read(conn, xid, atoms("_NET_WM_STATE"), long_length=_SHORT_LIST_LONGS)
    return hidden_atom in (_values32(reply, xw.ATOM_ATOM) or ())


# The owner.


def _machine_is_local(machine: str, hostname: str) -> bool:
    """Whether WM_CLIENT_MACHINE names this host. Empty is a client that did not say."""
    name = machine.strip().casefold()
    if not name:
        return True
    host = hostname.strip().casefold()
    if not host:
        return False
    return name in (host, host.split(".", 1)[0]) or name.split(".", 1)[0] == host


def _innermost_pid(proc_root: str, pid: int) -> int:
    """The last ``NSpid`` entry of *pid*: its pid inside its own pid namespace."""
    try:
        with open(os.path.join(proc_root, str(pid), "status"), "rb") as handle:
            data = bounded_read(handle, _STATUS_BYTES)
    except OSError:
        return -1
    for line in data.decode("latin-1").splitlines():
        if line.startswith(_NSPID_PREFIX):
            fields = line[len(_NSPID_PREFIX) :].split()
            if fields and fields[-1].isascii() and fields[-1].isdecimal():
                return int(fields[-1])
    return -1


def _owner_pid(
    conn: X11Connection,
    atoms: _Atoms,
    xid: int,
    *,
    xres_opcode: int,
    proc_root: str,
    hostname: str,
) -> int | None:
    pids = conn.xres_client_pids(xres_opcode, xid)
    if len(pids) != 1:
        return None
    pid = pids[0]
    if not 0 < pid <= _MAX_PID or not os.path.isdir(os.path.join(proc_root, str(pid))):
        return None
    machine = _read(conn, xid, xw.ATOM_WM_CLIENT_MACHINE, long_length=_MACHINE_LONGS)
    if machine is not None:
        if machine.format != 8:
            return None
        if not _machine_is_local(_text(machine.value, utf8=False), hostname):
            return None
    claimed = _read(conn, xid, atoms("_NET_WM_PID"), long_length=1)
    if claimed is not None:
        values = _values32(claimed, xw.ATOM_CARDINAL)
        if not values:
            return None
        if values[0] != pid and values[0] != _innermost_pid(proc_root, pid):
            return None
    return pid


def _proc_text(proc_root: str, pid: int, name: str) -> str:
    try:
        with open(os.path.join(proc_root, str(pid), name), "rb") as handle:
            data = bounded_read(handle, _COMM_BYTES)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


# Geometry and stacking.


def toplevel_of(conn: X11Connection, xid: int, *, max_hops: int = MAX_TOPLEVEL_HOPS) -> int:
    """The child of the root that contains *xid*, or 0 when none is found."""
    current = xid
    for _ in range(max_hops):
        if current == conn.root:
            return 0
        parent = conn.query_tree(current).parent
        if not parent:
            return 0
        if parent == conn.root:
            return current
        current = parent
    return 0


def client_bounds(conn: X11Connection, xid: int) -> Rect:
    """*xid*'s inside, ``(x, y, width, height)``, in root coordinates."""
    origin = conn.translate_coordinates(xid, conn.root, 0, 0)
    geometry = conn.get_geometry(xid)
    return origin.x, origin.y, geometry.width, geometry.height


def gtk_frame_extents(conn: X11Connection, xid: int) -> tuple[int, int, int, int] | None:
    """*xid*'s ``_GTK_FRAME_EXTENTS`` as ``(left, right, top, bottom)``, or None.

    A GTK window that draws its own shadow publishes how far its X window reaches
    past the window it draws. None when the property is absent or malformed.
    """
    reply = _read(conn, xid, _Atoms(conn)("_GTK_FRAME_EXTENTS"), long_length=4)
    values = _values32(reply, xw.ATOM_CARDINAL)
    if values is None or len(values) != 4:
        return None
    left, right, top, bottom = values
    return left, right, top, bottom


def stacking_toplevels(
    conn: X11Connection, *, input_only: bool = False
) -> tuple[tuple[int, Rect], ...]:
    """Viewable children of the root, topmost first, with outer rects.

    InputOutput windows only by default: they are what draws. With *input_only*
    an InputOnly window is listed too, because it draws nothing but takes the
    pointer events over its area. Override-redirect windows (menus, tooltips)
    are included: they sit over whatever is beneath them. A child that vanishes
    while it is read is skipped.
    """
    out: list[tuple[int, Rect]] = []
    for child in reversed(conn.query_tree(conn.root).children):
        try:
            attrs = conn.get_window_attributes(child)
            if attrs.map_state != xw.MAP_VIEWABLE:
                continue
            if attrs.klass != xw.CLASS_INPUT_OUTPUT and not (
                input_only and attrs.klass == xw.CLASS_INPUT_ONLY
            ):
                continue
            g = conn.get_geometry(child)
        except X11RequestError:
            continue
        border = 2 * g.border_width
        out.append((child, (g.x, g.y, g.width + border, g.height + border)))
    return tuple(out)


def _contains(rect: Rect, x: float, y: float) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def _intersects(a: Rect, b: Rect) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def drawn_bounds(conn: X11Connection, win: X11Window) -> Rect:
    """*win*'s bounds less the shadow a GTK window draws around itself.

    GTK takes ``_GTK_FRAME_EXTENTS`` out of the window's input shape, so a real
    pointer event in that band goes to the window beneath. Absent or malformed
    extents, or extents wider than the window, leave the bounds as they are.
    """
    x, y, w, h = win.bounds
    extents = gtk_frame_extents(conn, win.xid)
    if extents is None:
        return win.bounds
    left, right, top, bottom = extents
    if left + right >= w or top + bottom >= h:
        return win.bounds
    return x + left, y + top, w - left - right, h - top - bottom


def _own_popup(conn: X11Connection, window: int, base: int) -> bool:
    """Whether *window* is an override-redirect window the client at *base* created.

    A menu, tooltip or drop-down of the app is one, and is never listed as a
    window of its own. A normal window of the same client is listed, and the
    policy judges it apart from the window a call names, so it is not one. A
    window that vanishes while it is read is not one either.
    """
    if client_base(conn, window) != base:
        return False
    try:
        return conn.get_window_attributes(window).override_redirect
    except X11RequestError:
        return False


def owns_point(conn: X11Connection, win: X11Window, x: int, y: int) -> bool:
    """Whether a real pointer event at root (*x*, *y*) would land on *win*'s app.

    The point must be on the root window, because the X server clamps a motion
    past the screen's edge and the press then lands at the edge, on whatever is
    there; ``TranslateCoordinates`` does not clip, so it would still name a
    window that reaches past the edge. The point must be inside the client area
    less any GTK shadow: a window
    manager's title bar and buttons are not the app's. Then the X server's own
    hit test decides: ``TranslateCoordinates`` finds the child under a point the
    way the server routes pointer events, so an InputOnly window and every input
    shape count. The toplevel it finds must be the window's own frame or a
    popup its client created (:func:`_own_popup`), and the deepest window under
    the point must be the app's, never a child another client embedded. Windows
    are compared by client, never by pid, so naming an allowed app while
    pointing at a denied one is refused.
    """
    if not (0 <= x < conn.screen.width and 0 <= y < conn.screen.height):
        return False
    if not _contains(drawn_bounds(conn, win), x, y):
        return False
    base = client_base(conn, win.xid)
    top = conn.translate_coordinates(conn.root, conn.root, x, y).child
    if not top or (top != win.frame and not _own_popup(conn, top, base)):
        return False
    current = top
    for _ in range(MAX_POST_HOPS):
        child = conn.translate_coordinates(conn.root, current, x, y).child
        if not child:
            return client_base(conn, current) == base
        current = child
    return False


def _sibling_above_overlaps(conn: X11Connection, parent: int, child: int, bounds: Rect) -> bool:
    """Whether a viewable drawn child of *parent* stacked above *child* meets *bounds*.

    *bounds* is in root coordinates. A *child* that is not among *parent*'s
    children counts as overlapped: the tree changed while it was read.
    """
    origin = conn.translate_coordinates(parent, conn.root, 0, 0)
    for sibling in reversed(conn.query_tree(parent).children):
        if sibling == child:
            return False
        attrs = conn.get_window_attributes(sibling)
        if attrs.map_state != xw.MAP_VIEWABLE or attrs.klass != xw.CLASS_INPUT_OUTPUT:
            continue
        g = conn.get_geometry(sibling)
        border = 2 * g.border_width
        rect = (origin.x + g.x, origin.y + g.y, g.width + border, g.height + border)
        if _intersects(rect, bounds):
            return True
    return True


def _obscured_inside_frame(conn: X11Connection, win: X11Window) -> bool:
    """Whether a window inside *win*'s own root child is drawn over its client area.

    A window manager with a virtual root puts every app's frame inside one
    child of the root, so the root's children say nothing about which app is
    on top. This walks from *win* up to its root child, and at each level a
    viewable drawn sibling stacked above the walked window that meets *win*'s
    bounds covers it. A frame that holds only *win*'s own chain has no such
    sibling. Any X error on the walk, or a walk that never reaches
    ``win.frame``, counts as covered: a walk that did not finish cannot say no.
    """
    if win.xid == win.frame:
        return False
    try:
        child = win.xid
        for _ in range(MAX_TOPLEVEL_HOPS):
            parent = conn.query_tree(child).parent
            if not parent or parent == conn.root:
                return True
            if _sibling_above_overlaps(conn, parent, child, win.bounds):
                return True
            if parent == win.frame:
                return False
            child = parent
    except X11RequestError:
        return True
    return True


def is_obscured(conn: X11Connection, win: X11Window) -> bool:
    """Whether any window stacked above *win* overlaps its client area.

    Toplevels above *win*'s frame count, and so do windows above it inside
    that frame (:func:`_obscured_inside_frame`). The app's own windows count
    too. A dialog it opened over its main window is not in the main window's
    accessibility tree, so that tree's secure check says nothing about the
    dialog's pixels. A window that is not among the viewable toplevels counts
    as obscured, so a caller that captures pixels fails closed.
    """
    for window, rect in stacking_toplevels(conn):
        if window == win.frame:
            return _obscured_inside_frame(conn, win)
        if _intersects(rect, win.bounds):
            return True
    return True


def has_foreign_child(
    conn: X11Connection, win: X11Window, *, limit: int = MAX_SUBTREE_WINDOWS
) -> bool:
    """Whether a viewable window another client created sits inside *win*.

    XEmbed lets one client put its window inside another's. GetImage of *win*
    returns that window's pixels, and a key sent while the real pointer rests on
    it goes to it, yet no check of *win*'s app has seen that client. The walk
    descends only through *win*'s own client's windows: a foreign one is judged
    by its own map state, and a window inside an unmapped one is never viewable.
    A window that vanishes during the walk draws nothing and is skipped. A
    subtree past *limit* windows counts as holding one, because a walk that did
    not finish cannot say no.
    """
    base = client_base(conn, win.xid)
    pending = [win.xid]
    seen = 0
    while pending:
        try:
            children = conn.query_tree(pending.pop()).children
        except X11RequestError:
            continue
        for child in children:
            seen += 1
            if seen > limit:
                return True
            if client_base(conn, child) == base:
                pending.append(child)
                continue
            try:
                if conn.get_window_attributes(child).map_state == xw.MAP_VIEWABLE:
                    return True
            except X11RequestError:
                continue
    return False


def post_target(conn: X11Connection, win: X11Window, x: int, y: int) -> tuple[int, int, int]:
    """The window a posted pointer event at root (*x*, *y*) goes to, and its local point.

    A popup the app's client created above its window (:func:`_own_popup`)
    takes the event when the point is on it, as it would for a real click.
    Another normal window of the app never does. From there the event descends
    to the deepest child under the point, but never into a child another client
    created (an embedded window), because a posted event must reach only the
    addressed app.
    """
    base = client_base(conn, win.xid)
    start = win.xid
    for window, rect in stacking_toplevels(conn):
        if window == win.frame:
            break
        if _contains(rect, x, y) and _own_popup(conn, window, base):
            start = window
            break
    current = start
    hit = conn.translate_coordinates(conn.root, current, x, y)
    for _ in range(MAX_POST_HOPS):
        if not hit.child or client_base(conn, hit.child) != base:
            break
        current = hit.child
        hit = conn.translate_coordinates(conn.root, current, x, y)
    return current, hit.x, hit.y


# The listing.


def _candidates(conn: X11Connection, atoms: _Atoms) -> tuple[list[tuple[int, int]], bool]:
    """``(xid, frame or 0)`` pairs, topmost first, and whether they are root children.

    Root children are the fallback with no window manager, and they carry no
    promise of being app windows, so the caller filters them harder.
    """
    stacking = _window_list(conn, atoms, "_NET_CLIENT_LIST_STACKING")
    if stacking:
        return [(xid, 0) for xid in reversed(stacking)], False
    clients = _window_list(conn, atoms, "_NET_CLIENT_LIST")
    tree = conn.query_tree(conn.root).children
    if clients:
        position = {child: i for i, child in enumerate(tree)}
        framed: list[tuple[int, int]] = []
        for xid in clients:
            try:
                frame = toplevel_of(conn, xid)
            except X11RequestError:
                frame = 0
            framed.append((xid, frame))
        framed.sort(key=lambda pair: position.get(pair[1], -1), reverse=True)
        return framed, False
    return [(xid, xid) for xid in reversed(tree)], True


def _read_window(
    conn: X11Connection,
    atoms: _Atoms,
    xid: int,
    frame: int,
    *,
    from_tree: bool,
    xres_opcode: int,
    proc_root: str,
    hostname: str,
    flatpak_id: Callable[[int], str],
    stack_index: int,
) -> X11Window | None:
    if not xid or not client_base(conn, xid):
        return None
    attrs = conn.get_window_attributes(xid)
    if attrs.override_redirect or attrs.klass != xw.CLASS_INPUT_OUTPUT:
        return None
    viewable = attrs.map_state == xw.MAP_VIEWABLE
    if from_tree and not viewable:
        return None
    wm_class = _wm_class(conn, xid)
    if from_tree and wm_class is None:
        return None
    if not _window_type_allowed(conn, atoms, xid):
        return None
    pid = _owner_pid(
        conn, atoms, xid, xres_opcode=xres_opcode, proc_root=proc_root, hostname=hostname
    )
    if pid is None:
        logger.debug("X11 window 0x%x left out: its owner is not proven", xid)
        return None
    frame = frame or toplevel_of(conn, xid)
    if not frame:
        return None
    instance, klass = wm_class or ("", "")
    title, title_read = _title(conn, atoms, xid)
    return X11Window(
        xid=xid,
        frame=frame,
        pid=pid,
        title=title,
        wm_instance=instance,
        wm_class=klass,
        comm=_proc_text(proc_root, pid, "comm"),
        exe_name=launch_linux.exe_name(pid, proc_root=proc_root),
        flatpak_id=flatpak_id(pid),
        bounds=client_bounds(conn, xid),
        viewable=viewable,
        hidden=_hidden(conn, atoms, xid),
        stack_index=stack_index,
        title_read=title_read,
    )


def on_other_desktops(conn: X11Connection, xids: Sequence[int]) -> frozenset[int]:
    """The windows of *xids* whose ``_NET_WM_DESKTOP`` names a workspace other than the
    root window's ``_NET_CURRENT_DESKTOP``.

    A window with no ``_NET_WM_DESKTOP``, with :data:`ALL_DESKTOPS`, or with a value that
    is not one ``CARDINAL`` is not among them, and none is when the root's value is
    absent or not one ``CARDINAL``. A window that vanishes or answers with a protocol
    error while it is read is among them: it is not there to list. Two atom lookups
    (never creating one) and one read of the root, then one read per window.
    """
    atoms = _Atoms(conn)
    current = _one_cardinal(_read(conn, conn.root, atoms("_NET_CURRENT_DESKTOP"), long_length=1))
    if current is None:
        return frozenset()
    prop = atoms("_NET_WM_DESKTOP")
    out: set[int] = set()
    for xid in xids:
        try:
            desktop = _one_cardinal(_read(conn, xid, prop, long_length=1))
        except X11RequestError:
            out.add(xid)
            continue
        if desktop is not None and desktop not in (ALL_DESKTOPS, current):
            out.add(xid)
    return frozenset(out)


def _one_cardinal(reply: PropertyReply | None) -> int | None:
    values = _values32(reply, xw.ATOM_CARDINAL)
    if reply is None or values is None or len(values) != 1 or reply.bytes_after:
        return None
    return values[0]


def list_windows(
    conn: X11Connection,
    *,
    xres_opcode: int,
    proc_root: str = "/proc",
    hostname: str | None = None,
    flatpak_id: Callable[[int], str] | None = None,
) -> tuple[X11Window, ...]:
    """The app windows on this screen, topmost first, each with a proven owner.

    A window that vanishes or answers with a protocol error while it is read is
    left out, and the rest are still listed. A timeout or a lost connection is
    raised: nothing more can be read, and a silently short list would read as
    "these are all the apps".
    """
    if flatpak_id is None:
        flatpak_id = functools.partial(launch_linux.flatpak_app_id, proc_root=proc_root)
    host = socket.gethostname() if hostname is None else hostname
    atoms = _Atoms(conn)
    candidates, from_tree = _candidates(conn, atoms)
    out: list[X11Window] = []
    seen: set[int] = set()
    for xid, frame in candidates[:MAX_CANDIDATES]:
        if xid in seen:
            continue
        seen.add(xid)
        try:
            win = _read_window(
                conn,
                atoms,
                xid,
                frame,
                from_tree=from_tree,
                xres_opcode=xres_opcode,
                proc_root=proc_root,
                hostname=host,
                flatpak_id=flatpak_id,
                stack_index=len(out),
            )
        except X11RequestError as exc:
            logger.debug("X11 window 0x%x left out: %s", xid, exc.name)
            continue
        if win is not None:
            out.append(win)
    return tuple(out)


__all__ = [
    "ALL_DESKTOPS",
    "APP_WINDOW_TYPES",
    "MAX_SUBTREE_WINDOWS",
    "MAX_TITLE_CHARS",
    "OwnerUnprovable",
    "X11Window",
    "client_base",
    "client_bounds",
    "drawn_bounds",
    "gtk_frame_extents",
    "has_foreign_child",
    "is_obscured",
    "list_windows",
    "on_other_desktops",
    "owns_point",
    "post_target",
    "prove_owner_channel",
    "stacking_toplevels",
    "toplevel_of",
]
