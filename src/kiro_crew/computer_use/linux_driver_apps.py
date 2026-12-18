"""Listing, resolving and launching the apps the built-in Linux driver addresses.

The ``LinuxBackend`` members here are bound in its one class body in ``linux_driver``,
the import path, which serves every other name as ``linux_driver.<name>`` (see
:mod:`kiro_crew._facade_mirror`). The windows are X11 windows; on route ``wa`` the
AT-SPI frames ``linux_wayland`` lists; and on route ``wx`` both, each process listed
once, under the one id table. The launched program is judged by the file it runs,
never by a name a process can set (:func:`exe_is_trusted`).
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use import enable_state, floors
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.backend import run_launch
from kiro_crew.computer_use.linux_driver_texts import (
    _ERR_LAUNCH_UNREAD,
    _NOTE_WINDOWS_CUT,
    _fail,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    ERR_APP_NOT_FOUND,
    LAUNCH_WINDOW_TIMEOUT_SECS,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    AppRef,
    DriverResult,
    LaunchIdentity,
    WindowRef,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.linux_driver import LinuxBackend
    from kiro_crew.computer_use.linux_session import X11Session
    from kiro_crew.computer_use.linux_wayland import Listing
    from kiro_crew.computer_use.x11_windows import X11Window

logger = logging.getLogger("kiro_crew.computer_use.linux_driver")

#: How long one call may take, read by ``linux_driver`` for every verb; a launch adds the
#: time its window may take to appear.
DISPATCH_DEADLINE_SECS = 30.0
#: How long a launch waits for its new window's accessibility tree. A GTK 4 app
#: maps its window before it publishes the tree, and the launch snapshots at once.
LAUNCH_TREE_WAIT_SECS = 5.0
LAUNCH_TREE_POLL_SECS = 0.2

_MAX_TOOLKIT_CHARS = 32


def _bounds(win: X11Window) -> tuple[float, float, float, float]:
    x, y, w, h = win.bounds
    return (float(x), float(y), float(w), float(h))


def _app_ref(win: X11Window) -> AppRef:
    return AppRef(
        name=win.wm_class or win.wm_instance or win.comm,
        pid=win.pid,
        bundle_id=win.flatpak_id or win.exe_name,
        window_id=win.xid,
        window_title=win.title,
    )


def _per_process(windows: Sequence[AppRef]) -> list[AppRef]:
    """One app per pid, in listing order, each through ``floors.representative_window``.

    The dashboard's name is read once for the whole listing, not once per process.
    """
    grouped: dict[int, list[AppRef]] = {}
    for win in windows:
        grouped.setdefault(win.pid, []).append(win)
    if not grouped:
        return []
    bot_name = enable_state.dashboard_bot_name()
    out: list[AppRef] = []
    for refs in grouped.values():
        chosen = floors.representative_window(refs, bot_name=bot_name)
        if chosen is not None:
            out.append(chosen)
    return out


def _find_in(apps: Sequence[AppRef], query: str) -> AppRef | None:
    """The name ladder every driver resolves an app query with."""
    wanted = query.strip().casefold()
    if not wanted:
        return None
    for match in (
        lambda a: a.name.casefold() == wanted or a.bundle_id.casefold() == wanted,
        lambda a: a.window_title.casefold() == wanted,
        lambda a: a.name.casefold().startswith(wanted),
    ):
        hits = [a for a in apps if match(a)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            # Several apps answer: a denied title wins, so the refusal cannot be dodged.
            return floors.representative_window(hits)
    return None


def _toolkit_label(toolkit: tuple[str, str]) -> str:
    text = " ".join(part.strip() for part in toolkit if part.strip())
    shown = "".join(ch for ch in text if ch.isascii() and ch.isprintable())
    return shown[:_MAX_TOOLKIT_CHARS] or "unknown"


def trusted_program_file(st: os.stat_result) -> bool:
    """Whether a file with this status can only have been written by root."""
    return st.st_uid == 0 and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def exe_is_trusted(exe_link: str) -> bool:
    """Whether the program behind a ``/proc/<pid>/exe`` link is a root-owned file.

    ``os.stat`` follows the link to the file the process runs, also inside a
    sandbox's own mount namespace, so this judges the program, not a name.
    """
    try:
        return trusted_program_file(os.stat(exe_link))
    except OSError:
        return False


# -- apps ----------------------------------------------------------------------


def _apps(self: LinuxBackend, deadline: float) -> tuple[list[AppRef], str]:
    """The apps with a window, one per process, and the note a cut listing carries.

    The note is empty unless some apps could not be read in full (``Listing.cut``,
    routes ``wa`` and ``wx``), so a missing app never reads as one that is closed.
    """
    from kiro_crew.computer_use import linux_session

    if self._frames_lane():
        listing = self._listed_frames(deadline)
    else:
        with self._session(deadline) as sess:
            if sess.route == linux_session.ROUTE_X:
                return _per_process([_app_ref(win) for win in self._list(sess)]), ""
            listing = self._observed(sess, deadline)
    note = _NOTE_WINDOWS_CUT.format(count=listing.cut) if listing.cut else ""
    return _per_process([listed.app for listed in listing.windows]), note


def list_apps(self: LinuxBackend) -> DriverResult:
    def run() -> DriverResult:
        apps, note = self._apps(self._deadline())
        return DriverResult(ok=True, apps=tuple(apps), text=note)

    return _guarded("list_apps", _named("list_apps", run))


def resolve_app(self: LinuxBackend, query: str) -> DriverResult:
    def run() -> DriverResult:
        apps, note = self._apps(self._deadline())
        found = _find_in(apps, query)
        if found is None:
            missing = ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS)
            return _fail(f"{missing} {note}" if note else missing)
        return DriverResult(ok=True, app=found)

    return _guarded("resolve_app", _named("resolve_app", run))


def list_windows(self: LinuxBackend, app: AppRef) -> DriverResult:
    """Every listed window *app*'s process owns, each with its own identity.

    The same windows :func:`_apps` groups by pid before it picks one per process, read
    on the same route, so the two lists agree on what an addressable window is. Only
    the X route reports a rect and the stacking order (topmost first); a window read
    as an AT-SPI frame (routes ``wa`` and ``wx``) is listed without a rect, in the
    frame listing's order (the active frame, then titled ones). When that listing
    could not read the process in full (``Listing.cut_pids``), the result's text is
    :data:`_NOTE_WINDOWS_CUT`, so a short list never reads as every window it has.
    """
    from kiro_crew.computer_use import linux_session

    def run() -> DriverResult:
        deadline = self._deadline()
        if self._frames_lane():
            listing = self._listed_frames(deadline)
        else:
            with self._session(deadline) as sess:
                if sess.route == linux_session.ROUTE_X:
                    return DriverResult(
                        ok=True,
                        windows=tuple(
                            WindowRef(
                                window_id=win.xid,
                                title=win.title,
                                bounds=_bounds(win),
                                app=_app_ref(win),
                            )
                            for win in self._list(sess)
                            if win.pid == app.pid
                        ),
                    )
                listing = self._observed(sess, deadline)
        windows = tuple(
            WindowRef(window_id=listed.app.window_id, title=listed.app.window_title, app=listed.app)
            for listed in listing.windows
            if listed.app.pid == app.pid
        )
        note = _NOTE_WINDOWS_CUT.format(count=1) if app.pid in listing.cut_pids else ""
        return DriverResult(ok=True, windows=windows, text=note)

    return _guarded("list_windows", _named("list_windows", run))


def resolve_window(self: LinuxBackend, app: AppRef, window_id: int) -> DriverResult:
    """*app* narrowed to its window *window_id*, marked ``pinned_window``.

    Only a listed window of *app*'s pid qualifies: X recycles window ids, so the id
    alone proves nothing. A denied title on any window of the process wins, as it does
    in :func:`list_apps` (``floors.representative_window``): that window is returned
    unpinned, and the target policy refuses the process. Every verb already finds its
    window by the ref's xid and pid and refuses when it is gone (``LinuxBackend._window``),
    so a pinned window is never swapped for another one.
    """

    from kiro_crew.computer_use import policy
    from kiro_crew.computer_use.window_pin import ERR_WINDOW_NOT_FOUND

    def run() -> DriverResult:
        with self._session(self._deadline()) as sess:
            windows = [win for win in self._list(sess) if win.pid == app.pid]
        bot_name = enable_state.dashboard_bot_name()
        for win in windows:
            if policy.title_is_denied(win.title, bot_name):
                return DriverResult(
                    ok=True, app=replace(app, window_id=win.xid, window_title=win.title)
                )
        for win in windows:
            if win.xid == int(window_id):
                return DriverResult(
                    ok=True,
                    app=replace(app, window_id=win.xid, window_title=win.title, pinned_window=True),
                )
        return _fail(
            ERR_WINDOW_NOT_FOUND.format(window_id=window_id, app=app.name, tool=TOOL_LIST_WINDOWS)
        )

    return _guarded("resolve_window", _named("resolve_window", run))


def _find_launched(
    self: LinuxBackend,
    listed: Sequence[tuple[AppRef, str, str]],
    who: LaunchIdentity,
    target: str,
) -> AppRef | None:
    """The window of the app a launch resolved to, by its executable or Flatpak id.

    *listed* is each window with its owner's executable name and Flatpak id. The
    executable may carry either name: the one the entry calls it by
    (``who.key``), or, for a program started directly, the vetted file's own
    name, which is what ``/proc`` reports when the entry's name is a link.

    Never by WM_CLASS or title: any process can set those, so a decoy that
    copies them is not taken for the launched app, and ``refuse_launched``
    judges the real one. The name alone is not enough either: a copy of any
    program saved as ``gnome-calculator`` in the user's home has that name, so
    the process must also run a file only root can have written, as the
    catalog requires of the program it launches.
    """
    keys = _launch_keys(who, target)
    hits = [
        app
        for app, exe_name, flatpak_id in listed
        if _runs_launched(self, keys, app.pid, exe_name, flatpak_id)
    ]
    apps = _per_process(hits)
    if not apps:
        return None
    return apps[0] if len(apps) == 1 else floors.representative_window(apps)


def _launch_keys(who: LaunchIdentity, target: str) -> frozenset[str]:
    """The names a process running what a launch resolved to may report, folded."""
    from kiro_crew.computer_use import launch_linux

    keys = {k.strip().casefold() for k in (who.key, launch_linux.executed_name(target))}
    keys.discard("")
    return frozenset(keys)


def _runs_launched(
    backend: LinuxBackend, keys: frozenset[str], pid: int, exe_name: str, flatpak_id: str
) -> bool:
    """Whether process *pid* runs what a launch resolved to, as :meth:`_find_launched` judges."""
    return bool(keys & {exe_name.casefold(), flatpak_id.casefold()}) and backend._exe_trusted(
        os.path.join(backend._proc_root, str(pid), "exe")
    )


def _unread_launched(
    backend: LinuxBackend, listing: Listing, who: LaunchIdentity, target: str
) -> bool:
    """Whether an app *listing* could not read in full runs what a launch resolved to.

    Its window may be among the ones not read, so a launch would start a second copy.
    Only an app whose pid is known counts: an unread registry entry names no program.
    """
    from kiro_crew.computer_use import launch_linux

    keys = _launch_keys(who, target)
    return any(
        _runs_launched(
            backend,
            keys,
            pid,
            launch_linux.exe_name(pid, proc_root=backend._proc_root),
            launch_linux.flatpak_app_id(pid, proc_root=backend._proc_root),
        )
        for pid in sorted(listing.cut_pids)
    )


def launch_app(
    self: LinuxBackend,
    query: str,
    *,
    permit: Callable[[LaunchIdentity], str | None] | None = None,
    refuse_launched: Callable[[AppRef], str | None] | None = None,
) -> DriverResult:
    # ``service.launch_app`` has already refused a query that is not a name.
    def run() -> DriverResult:
        from kiro_crew.computer_use import launch_linux, private_desktop

        env = self._environ()
        spawn_env = launch_linux.spawn_env(env)
        owner = private_desktop.peek_shared() if self._env is None else None
        # While the key is on, or on an environment of the private desktop, its owner
        # starts the app, under a supervisor, and names the cell its first window goes
        # to; a start it refuses (not running, an earlier start) is the launch's answer.
        private = self._env is None and (
            private_desktop.wanted() or (owner is not None and owner.owns(env))
        )
        if private and owner is None:
            owner = private_desktop.get_shared()
        cells: list[tuple[int, int]] = []
        deadline = self._clock() + LAUNCH_WINDOW_TIMEOUT_SECS + DISPATCH_DEADLINE_SECS
        vetted: list[str] = []

        # The last listing a lookup read, on routes ``wa`` and ``wx``: what it could
        # not read in full may hold the app's window.
        last: list[Listing] = []

        def spawn(target: str) -> None:
            if private and owner is not None:
                cells.append(owner.spawn_app(target, env))
            else:
                launch_linux.spawn_detached(target, spawn_env)

        def identity(target: str, display: str) -> LaunchIdentity:
            vetted.append(target)
            return launch_linux.target_identity(target, display)

        def kept(listing: Listing) -> Listing:
            last[:] = [listing]
            return listing

        def running_unread(who: LaunchIdentity) -> str | None:
            if not last or not _unread_launched(self, last[0], who, vetted[-1]):
                return None
            note = _NOTE_WINDOWS_CUT.format(count=last[0].cut)
            return f"{_ERR_LAUNCH_UNREAD.format(app=who.display)} {note}"

        def launch(
            find: Callable[[str], AppRef | None],
            find_launched: Callable[[LaunchIdentity], AppRef | None],
        ) -> DriverResult:
            result = run_launch(
                query,
                resolve=launch_linux.resolve_target,
                identity=identity,
                find=find,
                find_launched=find_launched,
                spawn=spawn,
                permit=permit,
                refuse_launched=refuse_launched,
                running_unread=running_unread,
            )
            if result.ok and result.app is None and last and last[0].cut:
                # No window appeared, and it may be among the ones the listing left out.
                note = _NOTE_WINDOWS_CUT.format(count=last[0].cut)
                return replace(result, text=f"{result.text}. {note}")
            return result

        if self._frames_lane():
            # A listed frame is the window's tree itself, so there is none to wait for.
            return launch(
                lambda name: _find_in(self._apps(deadline)[0], name),
                lambda who: self._find_launched(
                    kept(self._listed_frames(deadline)).windows, who, vetted[-1]
                ),
            )
        from kiro_crew.computer_use import linux_session, linux_wayland

        with self._session(deadline) as sess:
            plain = sess.route == linux_session.ROUTE_X
            if plain:
                result = launch(
                    lambda name: _find_in(
                        _per_process([_app_ref(w) for w in self._list(sess)]), name
                    ),
                    lambda who: self._find_launched(
                        [(_app_ref(w), w.exe_name, w.flatpak_id) for w in self._list(sess)],
                        who,
                        vetted[-1],
                    ),
                )
            else:
                result = launch(
                    lambda name: _find_in(
                        _per_process([w.app for w in self._observed(sess, deadline).windows]),
                        name,
                    ),
                    lambda who: self._find_launched(
                        kept(self._observed(sess, deadline)).windows, who, vetted[-1]
                    ),
                )
            app = result.app
            if cells and plain and result.ok and app is not None and app.window_id:
                _place(sess, app.window_id, cells[-1])
            # Only an X window's tree is looked up after it maps; a frame is its own tree.
            if (
                result.ok
                and app is not None
                and (plain or linux_wayland.x_window_of(self._ids(), app))
            ):
                self._await_tree(sess, app, deadline)
            return result

    return _guarded("launch_app", _named("launch_app", run))


def _place(sess: X11Session, window: int, cell: tuple[int, int]) -> None:
    """Move a launched app's first window to its cell: x and y only, nothing else.

    No size, stacking or pointer change. The launch already succeeded, so a failure
    here only leaves the window where it opened.
    """
    try:
        sess.conn.move_window(window, cell[0], cell[1])
    except Exception as exc:  # noqa: BLE001 - the launch already succeeded
        logger.debug("placing a launched window failed (%s)", type(exc).__name__)


def _await_tree(self: LinuxBackend, sess: X11Session, app: AppRef, deadline: float) -> None:
    """Wait a bounded time for a just-launched window's accessibility frame.

    The launch result is the same either way. An app that never publishes a
    tree costs this wait once, at launch, and its snapshot then says so. A Flatpak
    app's frame is never tied to its window, so it is not waited for.
    """
    from kiro_crew.computer_use.atspi_tree import AtspiNoFrame

    until = min(deadline, self._clock() + LAUNCH_TREE_WAIT_SECS)
    label = _label(app)
    try:
        win = self._window(sess, app)
        if win.flatpak_id:
            return
        while True:
            try:
                with self._client(until, sess.conn) as client:
                    self._find_frame(client, sess, win, deadline=until, label=label)
                return
            except AtspiNoFrame:
                if self._clock() + LAUNCH_TREE_POLL_SECS >= until:
                    return
                self._sleep(LAUNCH_TREE_POLL_SECS)
    except Exception as exc:  # noqa: BLE001 - the launch already succeeded
        logger.debug("launch tree wait ended early (%s)", type(exc).__name__)
