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
    AppRef,
    DriverResult,
    LaunchIdentity,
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


def _find_launched(
    self: LinuxBackend,
    listed: Sequence[tuple[AppRef, str, str]],
    who: LaunchIdentity,
    target: str,
    sessions: Sequence[tuple[int, int]] = (),
    started_at: float | None = None,
    refuse: Callable[[AppRef], str | None] | None = None,
) -> AppRef | None:
    """The window of the app a launch resolved to, by its executable or Flatpak id.

    *listed* is each window with its owner's executable name and Flatpak id. The
    executable may carry either name: the one the entry calls it by
    (``who.key``), or, for a program started directly, the vetted file's own
    name, which is what ``/proc`` reports when the entry's name is a link. A script's
    process reports its interpreter instead, so it is known by the script its command
    line names (``who.script``), never by the interpreter alone.

    Never by WM_CLASS or title: any process can set those, so a decoy that
    copies them is not taken for the launched app, and ``refuse_launched``
    judges the real one. The name alone is not enough either: a copy of any
    program saved as ``gnome-calculator`` in the user's home has that name, so
    the process must also run a file only root can have written, as the
    catalog requires of the program it launches.

    *sessions* are the sessions this launch's own start created
    (:func:`launch_linux.spawned_session`). For a launch no name or script may find
    (:func:`launch_linux.identified_only_by_session`: a shell wrapper that execs the
    program, an entry that runs a module or a class), when nothing matched by name or
    script, a process in one that runs a trusted file is the launched app, in the last
    poll of the wait after the start (*started_at*, :func:`launch_linux.session_match_due`)
    only: until then the name or script may still find the window. Only this call's
    start is known, so a copy started earlier is not found that way.
    """
    keys = _launch_keys(who, target)
    hits = [
        app
        for app, exe_name, flatpak_id in listed
        if _runs_launched(self, who, keys, app.pid, exe_name, flatpak_id)
    ]
    if not hits and sessions and _session_match_due(who, started_at):
        # Only when no name or script matched, for a launch they may never match, so
        # every launch they find takes the same window, and gets the same refusal. A
        # process the policy would refuse is left out, so the session never turns
        # "no window appeared" into a refusal; it is judged by the window that stands
        # for it, as run_launch judges one, so it is dropped whole, never one window.
        from kiro_crew.computer_use import launch_linux

        in_session = [
            app for app, _exe, _flatpak in listed if _in_launched_session(self, app.pid, sessions)
        ]
        own = launch_linux.launched_session_windows(in_session, {pid for pid, _ in sessions})
        apps = [app for app in _per_process(own) if refuse is None or not refuse(app)]
    else:
        apps = _per_process(hits)
    if not apps:
        return None
    return apps[0] if len(apps) == 1 else floors.representative_window(apps)


def _launch_keys(who: LaunchIdentity, target: str) -> frozenset[str]:
    """The names a process running what a launch resolved to may report, folded.

    None when the entry starts an interpreter: every app it runs reports its name.
    """
    from kiro_crew.computer_use import launch_linux

    if who.script is not None and who.script.interpreter_led:
        return frozenset()
    keys = {k.strip().casefold() for k in (who.key, launch_linux.executed_name(target))}
    keys.discard("")
    return frozenset(keys)


def _runs_launched(
    backend: LinuxBackend,
    who: LaunchIdentity,
    keys: frozenset[str],
    pid: int,
    exe_name: str,
    flatpak_id: str,
) -> bool:
    """Whether process *pid* runs what a launch resolved to, as :meth:`_find_launched` judges."""
    # Deferred: it loads x11_wire, which test_computer_use_linux_native_pins.py forbids here.
    from kiro_crew.computer_use import launch_linux

    return (
        bool(keys & {exe_name.casefold(), flatpak_id.casefold()})
        or launch_linux.runs_script(who.script, pid, proc_root=backend._proc_root)
    ) and backend._exe_trusted(os.path.join(backend._proc_root, str(pid), "exe"))


def _session_match_due(who: LaunchIdentity, started_at: float | None) -> bool:
    """Whether a launch's session may be asked now: see :meth:`_find_launched`."""
    from kiro_crew.computer_use import launch_linux

    return (
        started_at is not None
        and launch_linux.identified_only_by_session(who.script)
        and launch_linux.session_match_due(started_at)
    )


def _in_launched_session(
    backend: LinuxBackend, pid: int, sessions: Sequence[tuple[int, int]]
) -> bool:
    """Whether process *pid* is in a session this launch's start led, and runs a trusted file."""
    from kiro_crew.computer_use import launch_linux

    return launch_linux.in_spawned_session(
        pid, sessions, proc_root=backend._proc_root
    ) and backend._exe_trusted(os.path.join(backend._proc_root, str(pid), "exe"))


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
            who,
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
        # The session this call's own start led (one per start), for the wait after it,
        # and the started process, held so its exited leader stays unreaped until then.
        spawned: list[tuple[int, int]] = []
        started: list[float] = []
        held: list[object] = []

        # The last listing a lookup read, on routes ``wa`` and ``wx``: what it could
        # not read in full may hold the app's window.
        last: list[Listing] = []

        def spawn(target: str) -> None:
            if private and owner is not None:
                cells.append(owner.spawn_app(target, env))
            else:
                child = launch_linux.spawn_detached(target, spawn_env)
                held.append(child)
                pid: object = getattr(child, "pid", child)
                session = (
                    launch_linux.spawned_session(pid, proc_root=self._proc_root)
                    if isinstance(pid, int)
                    else None
                )
                if session is not None:
                    spawned.append(session)
                    started.append(launch_linux._monotonic())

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
                    kept(self._listed_frames(deadline)).windows,
                    who,
                    vetted[-1],
                    spawned,
                    started[-1] if started else None,
                    refuse_launched,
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
                        spawned,
                        started[-1] if started else None,
                        refuse_launched,
                    ),
                )
            else:
                result = launch(
                    lambda name: _find_in(
                        _per_process([w.app for w in self._observed(sess, deadline).windows]),
                        name,
                    ),
                    lambda who: self._find_launched(
                        kept(self._observed(sess, deadline)).windows,
                        who,
                        vetted[-1],
                        spawned,
                        started[-1] if started else None,
                        refuse_launched,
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
