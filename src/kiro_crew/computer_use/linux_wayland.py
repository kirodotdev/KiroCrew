"""Routes ``wa`` and ``wx``: the windows of a Wayland session, for the built-in Linux driver.

Nothing here asks the compositor anything. On ``wa`` (no ``DISPLAY``) the
accessibility bus is the whole view of the desktop; on ``wx`` the X server adds
its X clients, read by the X11 lane with no raw input:

* **A window is a frame.** The windows are the showing top-level children (a
  frame, a window, a dialog, an alert, a file chooser, or the filler Qt reports for
  a plain top-level widget) of every application on the AT-SPI registry, read
  through ``atspi_tree.AtspiClient``'s walk API. A
  window's title is its frame's name, so the title floors (the built-in denial
  and the self-window preference) read the words the frame shows. A desktop
  shell's own process (:data:`DESKTOP_SHELL_PROGRAMS`) is not read: its top-level
  children are the session's top bar, panels, overview and title bars, which
  route ``x`` never lists either.
* **On ``wx``, an X client's window is its X window.** :func:`list_observed` lists
  every X window first, then the frames of every application that owns none, so
  one process is never listed twice. An X client with no application on the bus
  (Tk, Java without its accessibility bridge, Wine) is still listed by its X
  window.
* **Ids, never paths.** No D-Bus name or object path reaches the model. Each
  window gets a positive integer from :class:`WindowIds`, the one table a backend
  keeps for both kinds of window, which holds at most :data:`MAX_WINDOW_IDS` and
  never issues an id twice.
* **A cut listing says so.** An application's top-level children are read in
  rounds, hidden ones included, up to ``atspi_tree.MAX_CHILDREN_PER_NODE``, and at
  most :data:`MAX_FRAMES_PER_APP` windows are kept. Each application has
  :data:`APP_LIST_SECS` of the listing's time, so one that answers slowly never
  takes the rest's. An application whose windows could not all be read in that
  time, that a full listing had no room for, or that the listing reached past its
  deadline, is counted in :attr:`Listing.cut` and named in
  :attr:`Listing.cut_pids`, so the driver names the cut instead of the app reading
  as closed, and a launch never starts a second copy of it.
* **Frames are window-relative.** An element's frame is measured from its
  window's corner, which Mutter reports at (0, 0) and another compositor may put
  elsewhere. Nothing knows where the window is on the screen, so the snapshot
  carries no window origin.
* **No pixels.** Kiro Crew has no verified capture route here, so every snapshot
  carries ``OMITTED_NO_CAPTURE_ROUTE``, whatever the window holds and whether or not
  a screenshot was asked for. ``render`` says so when one was, and in place of the
  secure-field note when none was.

Every function takes the shared AT-SPI client its caller holds under the
driver's lock; ``linux_driver`` picks this lane by route.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple

from kiro_crew.computer_use import atspi_text, launch_linux, snapshot_linux
from kiro_crew.computer_use.atspi_tree import (
    CALL_TIMEOUT_SECS,
    IFACE_ACCESSIBLE,
    STATE_ACTIVE,
    WALK_DEADLINE_SECS,
    AtspiAppUnresponsive,
    AtspiClient,
    AtspiFramesCut,
    AtspiNoFrame,
    Node,
    Ref,
    TopLevels,
    WalkRefs,
)
from kiro_crew.computer_use.types import (
    OMITTED_NO_CAPTURE_ROUTE,
    AppRef,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dbus_client import DBusConnectionLost, DBusError

#: Window ids one backend keeps. Past it the window listed longest ago loses its id,
#: and a call naming that id refuses as it does for a closed window. One listing
#: issues at most this many, so it never drops an id it is about to hand out.
MAX_WINDOW_IDS = 1024
#: Showing top-level frames kept per application.
MAX_FRAMES_PER_APP = 32
#: Seconds of one listing an application's windows may take: two per-call bounds.
#: Past it the application is counted as cut, so one that answers every call, only
#: slowly, leaves the listing's time to the applications after it.
APP_LIST_SECS = 2 * CALL_TIMEOUT_SECS
#: Characters of a frame's name kept as its window title, as an X window title keeps:
#: more than any ``text_limit`` shows, so a title is not cut through a credential.
MAX_TITLE_CHARS = 25_000
#: Program files of the desktop shells whose own surfaces are top-level children on
#: the registry: GNOME Shell's stage (a showing ``ROLE_WINDOW``, which holds the top
#: bar, the overview and the shell's own dialogs), the title bars Mutter draws round
#: each X client in a GTK 4 process of its own (``mutter-x11-frames``, one frame per
#: client, titled as the client is), and KDE Plasma's panels and desktop, which Qt
#: reports as frames. KWin, Plasma's compositor, is named with them: it has no app
#: window, so nothing it publishes is one. These are the session's furniture: on X11
#: they are override-redirect, dock, desktop or window-manager frame windows, which
#: the X lane leaves out, so these lanes leave them out too.
DESKTOP_SHELL_PROGRAMS: frozenset[str] = frozenset(
    {"gnome-shell", "mutter-x11-frames", "plasmashell", "kwin_wayland"}
)


@dataclass(frozen=True)
class FrameKey:
    """What one window id stands for: a frame, its application's root, and their pid."""

    pid: int
    root: Ref
    frame: Ref


@dataclass(frozen=True)
class XWindowKey:
    """What one window id stands for on route ``wx`` when the window is an X client's."""

    pid: int
    xid: int


WindowKey = FrameKey | XWindowKey


class WindowIds:
    """The window ids routes ``wa`` and ``wx`` hand out: one table per backend, thread-safe.

    An id is issued the first time a window is listed. Listing the window again keeps
    its id and makes it the most recently listed one. Past :data:`MAX_WINDOW_IDS`
    the least recently listed window's id is dropped, and no id is ever issued
    again, so a dropped or stale id names nothing instead of another window.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids: OrderedDict[WindowKey, int] = OrderedDict()
        self._keys: dict[int, WindowKey] = {}
        self._next = 1

    def issue(self, key: WindowKey) -> int:
        """*key*'s window id, issued now if it has none."""
        with self._lock:
            window_id = self._ids.get(key)
            if window_id is None:
                window_id = self._next
                self._next += 1
                self._keys[window_id] = key
            self._ids[key] = window_id
            self._ids.move_to_end(key)
            while len(self._ids) > MAX_WINDOW_IDS:
                _dropped, old = self._ids.popitem(last=False)
                del self._keys[old]
            return window_id

    def lookup(self, window_id: int) -> WindowKey | None:
        """The window *window_id* was issued for, or ``None`` once it is dropped."""
        with self._lock:
            return self._keys.get(window_id)


class Listed(NamedTuple):
    """One listed window: the app the model sees, and what a launch is matched on."""

    app: AppRef
    exe_name: str
    flatpak_id: str


class Listing(NamedTuple):
    """One listing's windows, and the applications it could not read in full.

    ``cut`` counts them, unread registry entries included; ``cut_pids`` names the
    ones whose pid is known.
    """

    windows: list[Listed]
    cut: int
    cut_pids: frozenset[int] = frozenset()


@dataclass(frozen=True)
class _Shape:
    """A frame as ``snapshot_linux.build_snapshot`` reads a window: title and rectangle."""

    title: str
    bounds: tuple[int, int, int, int]


def _toplevels(client: AtspiClient, root: Ref, deadline: float, app_label: str = "") -> TopLevels:
    """*root* and its showing top-level children. Raises for a hung app or a defunct root."""
    return client.top_levels(
        root, max_windows=MAX_FRAMES_PER_APP, deadline=deadline, app_label=app_label
    )


def _order(node: Node) -> tuple[bool, bool]:
    """The active frame first, then the titled ones, so a process is shown by its window."""
    return (STATE_ACTIVE not in node.states, not node.name)


def list_frames(
    client: AtspiClient,
    ids: WindowIds,
    *,
    deadline: float,
    clock: Callable[[], float],
    proc_root: str,
    skip_pids: frozenset[int] = frozenset(),
    room: int | None = None,
) -> Listing:
    """Every application's showing top-level frames, each with its window id.

    An application whose pid is in *skip_pids*, or whose program file is a desktop
    shell's (:data:`DESKTOP_SHELL_PROGRAMS`), is not read. At most *room* frames
    are listed, :data:`MAX_WINDOW_IDS` by default. An application whose root is
    defunct is left out. Each one is read within :data:`APP_LIST_SECS` and
    *deadline*. One that does not answer in that time, whose windows could not all
    be read, that the listing had no room for, or that is reached past *deadline*,
    is not read in full and counts in :attr:`Listing.cut` and
    :attr:`Listing.cut_pids`, so a short list never reads as every app there is.
    Each registry entry that went unread counts in :attr:`Listing.cut` too.
    """
    limit = MAX_WINDOW_IDS if room is None else room
    registry = client.registry(deadline=deadline)
    out: list[Listed] = []
    cut = registry.cut
    cut_pids: set[int] = set()
    for root, pid in registry.apps:
        if pid in skip_pids:
            continue
        exe = launch_linux.exe_name(pid, proc_root=proc_root)
        if exe in DESKTOP_SHELL_PROGRAMS:
            continue
        if len(out) >= limit:
            cut += 1
            cut_pids.add(pid)
            continue
        try:
            # Past *deadline* this sends nothing and reads as an app that did not answer.
            read = _toplevels(client, root, min(deadline, clock() + APP_LIST_SECS))
        except AtspiAppUnresponsive:
            cut += 1
            cut_pids.add(pid)
            continue
        except AtspiNoFrame:
            continue
        frames = sorted(read.windows, key=_order)
        kept = frames[: limit - len(out)]
        if read.cut or len(kept) < len(frames):
            cut += 1
            cut_pids.add(pid)
        if not kept:
            continue
        flatpak = launch_linux.flatpak_app_id(pid, proc_root=proc_root)
        name = read.root.name[:MAX_TITLE_CHARS] or exe
        for node in kept:
            app = AppRef(
                name=name,
                pid=pid,
                bundle_id=flatpak or exe,
                window_id=ids.issue(FrameKey(pid=pid, root=root, frame=node.ref)),
                window_title=node.name[:MAX_TITLE_CHARS],
            )
            out.append(Listed(app=app, exe_name=exe, flatpak_id=flatpak))
    return Listing(windows=out, cut=cut, cut_pids=frozenset(cut_pids))


def list_observed(
    client: AtspiClient,
    ids: WindowIds,
    x_windows: Sequence[Listed],
    *,
    deadline: float,
    clock: Callable[[], float],
    proc_root: str,
) -> Listing:
    """Route ``wx``'s windows: every X window, then the frames of each app that has none.

    *x_windows* are the X lane's windows, topmost first, each app named by its xid
    as route ``x`` names it. Each gets the id the one table holds for its xid and
    pid instead, so a frame's id and an X window's never meet. The frames of a pid
    that owns an X window are that window's own tree, which the X lane finds, so
    they are not listed again. One listing issues at most :data:`MAX_WINDOW_IDS`;
    each process whose X windows are past it counts in :attr:`Listing.cut`.
    """
    shown = x_windows[:MAX_WINDOW_IDS]
    out = [
        x._replace(
            app=replace(x.app, window_id=ids.issue(XWindowKey(pid=x.app.pid, xid=x.app.window_id)))
        )
        for x in shown
    ]
    dropped = {x.app.pid for x in x_windows[MAX_WINDOW_IDS:]} - {x.app.pid for x in shown}
    frames = list_frames(
        client,
        ids,
        deadline=deadline,
        clock=clock,
        proc_root=proc_root,
        skip_pids=frozenset(x.app.pid for x in x_windows),
        room=MAX_WINDOW_IDS - len(out),
    )
    return Listing(
        windows=out + frames.windows,
        cut=len(dropped) + frames.cut,
        cut_pids=frozenset(dropped) | frames.cut_pids,
    )


def x_window_of(ids: WindowIds, app: AppRef) -> int:
    """The xid *app*'s window id names on route ``wx``, or 0 when it names no X window.

    0 is a dropped id, an id issued for another pid, or a frame's id. No X window
    has xid 0, so a lookup by it finds nothing and the call refuses.
    """
    key = ids.lookup(app.window_id)
    return key.xid if isinstance(key, XWindowKey) and key.pid == app.pid else 0


def live_frame(
    client: AtspiClient, ids: WindowIds, app: AppRef, *, deadline: float, app_label: str = ""
) -> Ref | None:
    """The frame *app*'s window id names, while it is a showing top-level frame of its pid.

    ``None`` once the id is dropped, names another pid or an X window, or its frame
    is gone, so the caller refuses: a call never moves to another window of the app.
    Raises ``AtspiFramesCut`` when the frame was not found and some of the
    application's top-level children went unread, since it may be among them.
    """
    key = ids.lookup(app.window_id)
    if not isinstance(key, FrameKey) or key.pid != app.pid:
        return None
    try:
        read = _toplevels(client, key.root, deadline, app_label)
    except AtspiNoFrame:
        return None
    if any(n.ref == key.frame for n in read.windows):
        return key.frame
    if read.cut:
        raise AtspiFramesCut(app_label)
    return None


def _name_now(client: AtspiClient, frame: Ref, deadline: float) -> str:
    """The name that *frame* has at this moment, or ``""`` when it did not say."""
    try:
        name = client.get_property(frame, IFACE_ACCESSIBLE, "Name", deadline=deadline)
    except DBusConnectionLost:
        raise
    except DBusError:
        return ""
    # As the list of the apps and the walk have it, which the target policy was asked about.
    return atspi_text.name(name) if isinstance(name, str) else ""


def snapshot(
    client: AtspiClient,
    frame: Ref,
    app: AppRef,
    req: SnapshotRequest,
    *,
    deadline: float,
    clock: Callable[[], float],
    app_label: str,
) -> tuple[Snapshot, WalkRefs]:
    """The snapshot of *frame*, and the refs a later action re-checks against.

    Element frames are measured from the frame's own extents. When those cannot be
    read no element gets a frame, since the window's corner is then unknown.
    """
    walk = client.walk(
        frame,
        max_nodes=req.max_nodes,
        max_depth=req.max_depth,
        text_limit=req.text_limit,
        deadline=min(deadline, clock() + WALK_DEADLINE_SECS),
        app_label=app_label,
    )
    root = walk.nodes[0]
    # Read last: the target policy is asked about it, for these rows.
    title = _name_now(client, frame, deadline) or root.name
    shape = _Shape(title=title[:MAX_TITLE_CHARS], bounds=root.extents or (0, 0, 0, 0))
    snap, refs = snapshot_linux.build_snapshot(app, shape, walk, req, captured_at=clock())
    if root.extents is None:
        snap = replace(snap, elements=tuple(replace(rec, frame=None) for rec in snap.elements))
    # Whatever the window holds and whatever was asked: no capture runs here.
    snap = replace(snap, window_bounds=None, image_omitted=OMITTED_NO_CAPTURE_ROUTE)
    return replace(snap, walked_title=root.name[:MAX_TITLE_CHARS]), refs


__all__ = [
    "DESKTOP_SHELL_PROGRAMS",
    "MAX_FRAMES_PER_APP",
    "MAX_TITLE_CHARS",
    "MAX_WINDOW_IDS",
    "FrameKey",
    "Listed",
    "Listing",
    "WindowIds",
    "WindowKey",
    "XWindowKey",
    "list_frames",
    "list_observed",
    "live_frame",
    "snapshot",
    "x_window_of",
]
