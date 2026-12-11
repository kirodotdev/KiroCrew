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
from typing import TYPE_CHECKING

from kiro_crew.computer_use import enable_state, floors
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.backend import run_launch
from kiro_crew.computer_use.linux_driver_texts import _fail, _label, _named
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


def _apps(self: LinuxBackend, deadline: float) -> list[AppRef]:
    from kiro_crew.computer_use import linux_session

    if self._frames_lane():
        return _per_process([frame.app for frame in self._listed_frames(deadline)])
    with self._session(deadline) as sess:
        if sess.route != linux_session.ROUTE_X:
            return _per_process([listed.app for listed in self._observed(sess, deadline)])
        return _per_process([_app_ref(win) for win in self._list(sess)])


def list_apps(self: LinuxBackend) -> DriverResult:
    def run() -> DriverResult:
        return DriverResult(ok=True, apps=tuple(self._apps(self._deadline())))

    return _guarded("list_apps", _named("list_apps", run))


def resolve_app(self: LinuxBackend, query: str) -> DriverResult:
    def run() -> DriverResult:
        found = _find_in(self._apps(self._deadline()), query)
        if found is None:
            return _fail(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))
        return DriverResult(ok=True, app=found)

    return _guarded("resolve_app", _named("resolve_app", run))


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
    from kiro_crew.computer_use import launch_linux

    keys = {k.strip().casefold() for k in (who.key, launch_linux.executed_name(target))}
    keys.discard("")
    if not keys:
        return None
    hits = [
        app
        for app, exe_name, flatpak_id in listed
        if keys & {exe_name.casefold(), flatpak_id.casefold()}
        and self._exe_trusted(os.path.join(self._proc_root, str(app.pid), "exe"))
    ]
    apps = _per_process(hits)
    if not apps:
        return None
    return apps[0] if len(apps) == 1 else floors.representative_window(apps)


def launch_app(
    self: LinuxBackend,
    query: str,
    *,
    permit: Callable[[LaunchIdentity], str | None] | None = None,
    refuse_launched: Callable[[AppRef], str | None] | None = None,
) -> DriverResult:
    # ``service.launch_app`` has already refused a query that is not a name.
    def run() -> DriverResult:
        from kiro_crew.computer_use import launch_linux

        spawn_env = launch_linux.spawn_env(self._environ())
        deadline = self._clock() + LAUNCH_WINDOW_TIMEOUT_SECS + DISPATCH_DEADLINE_SECS
        vetted: list[str] = []

        def identity(target: str, display: str) -> LaunchIdentity:
            vetted.append(target)
            return launch_linux.target_identity(target, display)

        def launch(
            find: Callable[[str], AppRef | None],
            find_launched: Callable[[LaunchIdentity], AppRef | None],
        ) -> DriverResult:
            return run_launch(
                query,
                resolve=launch_linux.resolve_target,
                identity=identity,
                find=find,
                find_launched=find_launched,
                spawn=lambda target: launch_linux.spawn_detached(target, spawn_env),
                permit=permit,
                refuse_launched=refuse_launched,
            )

        if self._frames_lane():
            # A listed frame is the window's tree itself, so there is none to wait for.
            return launch(
                lambda name: _find_in(self._apps(deadline), name),
                lambda who: self._find_launched(self._listed_frames(deadline), who, vetted[-1]),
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
                        _per_process([w.app for w in self._observed(sess, deadline)]), name
                    ),
                    lambda who: self._find_launched(
                        self._observed(sess, deadline), who, vetted[-1]
                    ),
                )
            app = result.app
            # Only an X window's tree is looked up after it maps; a frame is its own tree.
            if (
                result.ok
                and app is not None
                and (plain or linux_wayland.x_window_of(self._ids(), app))
            ):
                self._await_tree(sess, app, deadline)
            return result

    return _guarded("launch_app", _named("launch_app", run))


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
