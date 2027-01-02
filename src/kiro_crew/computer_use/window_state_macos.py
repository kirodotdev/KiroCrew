"""macOS apps that have no window to see: hidden, minimized, or running without one.

What was measured on macOS 26 with TextEdit, PowerPoint, Chrome and Electron, another app
in front (``computer-use.md``, "A hidden or minimized window"):

* Accessibility hands out the whole tree of a hidden app and of a minimized window, and an
  element action or a value written there arrives. A hidden app takes keys too.
* A click at a point never arrives, there is no picture, and keys to a minimized window are
  lost, while every call answers success. For a click or keys the window has to be shown.
* Writing ``AXHidden`` or ``AXMinimized`` false shows it without bringing its app forward.
  Written to an app that is visible already, ``AXHidden`` false DOES bring it forward, so
  the state is read right before every write.
* An action can show the window by itself: PowerPoint does on Save.

:func:`parked` finds such windows for ``apps_macos.list_apps``. :func:`as_it_was` runs one
action and leaves the window in the state it had. Neither decides whether an app may be
driven: the target policy has said so before an action comes here, and :func:`parked` asks
it before it reads anything of a process.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from typing import Any, Callable, Collection, Final, Iterator, NamedTuple

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    floors,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    policy,
    served_call,
)
from kiro_crew.computer_use.types import (
    OFF_HIDDEN,
    OFF_MINIMIZED,
    OFF_NO_WINDOW,
    AppRef,
    ComputerUseError,
    PolicyConfig,
)
from kiro_crew.computer_use.work_interval_macos import pause, working

logger = logging.getLogger(__name__)

_AX_HIDDEN: Final = "AXHidden"
_AX_MINIMIZED: Final = "AXMinimized"
#: How long a window may take to be on the screen and to stand still there.
SHOW_WAIT_SECS: Final = 3.0
_POLL_SECS: Final = 0.1
#: Time for the app to draw what was off the screen.
_DRAW_SECS: Final = 0.3
#: Time for the app to work through the action, before its state is read again.
_WORK_SECS: Final = 0.4

_ERR_NOT_SHOWN: Final = (
    "nothing was sent: this needs the window of '{app}' on the screen, and it did not come up. "
    "Ask the user to open it"
)
_ERR_SILENT: Final = (
    "nothing was sent: '{app}' did not say whether its window is on the screen. Wait a moment and "
    "call computer_get_state again"
)
_ERR_MOVED: Final = (
    "nothing was sent: the window of '{app}' came up in another place than the last "
    "computer_get_state read. Call computer_get_state again and take the point from there"
)
_PUT_BACK: Final = "; its window was shown for this and is {state} again"
_PUT_BACK_ITS_OWN: Final = "; the app showed its window by itself, and it is {state} again"
_LEFT: Final = (
    "; its window was {state} before and is on the user's screen now, because {why}. Tell the user"
)
_CLOSED: Final = "; that closed the window, and the app is hidden again"
_CLOSED_LEFT: Final = (
    "; that closed the window, and the app, which was hidden before, is on the user's screen now, "
    "because {why}. Tell the user"
)
_WHY_IN_FRONT: Final = "the user may be working in it"
_WHY_REFUSED: Final = "the app did not take it back"

#: One at a time: a call that puts a window back must not take it from another one.
_lock = threading.Lock()
#: Of the call that holds the lock.
_current: "list[Shown]" = []


class Found(NamedTuple):
    """Apps with no window to see, and those of them that are no target."""

    apps: "tuple[AppRef, ...]" = ()
    #: Named so that a request for one is refused and not met by another app. No list has them.
    refused: "tuple[AppRef, ...]" = ()


@dataclass
class Shown:
    """What :func:`as_it_was` did."""

    #: What to add to the result, set once the block has ended.
    note: str = ""
    #: The window was put on the screen for the call, not by its app.
    asked: bool = False


@working()
def parked(
    represented: "Collection[int]", meant: "Callable[[AppRef], bool]" = lambda _app: True
) -> Found:
    """The hidden and minimized apps not *represented* yet, each by one window. Never raises.

    Only an app that can be *meant* is asked for its windows.

    A window with a title is chosen before one without. Its title is the one accessibility
    gives now, as for a window on another Space. One with a refused title, by accessibility
    or by the window list, is left out by itself, and so is one whose title did not come; an
    app with no other is refused. So is one the target policy refuses, with nothing asked of it,
    if it has a window here that is off the screen. Only a window on the Space the
    person has now, or a minimized one on none, is read here: one elsewhere is
    ``other_space_macos``'s.
    """
    found: list[AppRef] = []
    refused: list[AppRef] = []
    try:
        off = [w for w in other_space_macos.app_windows_off_screen() if w.pid not in represented]
        here = macos_skylight.on_current_space(w.window_id for w in off)
        # Some versions of macOS put a minimized window on no Space. The helpers of apps are
        # there too, mostly without a title and of processes that are not in the Dock.
        nowhere = macos_skylight.on_no_space(
            w.window_id for w in off if w.title or apps_macos.has_dock_icon(w.pid)
        )
        titles: dict[int, dict[int, str]] = {}
        names: dict[int, str] = {}
        for window in off:
            if window.window_id in here | nowhere and window.owner_name:
                titles.setdefault(window.pid, {})[window.window_id] = window.title
                names[window.pid] = window.owner_name
        cfg = enable_state.load_policy_config()
        for pid, wanted in titles.items():
            app = apps_macos.identified(AppRef(name=names[pid], pid=pid))
            if not meant(app):
                continue
            if policy.check_app(app, cfg, verify_anchor=lambda _app: None) is not None:
                refused.append(app)
                continue
            read = by_accessibility(app, wanted, cfg)
            windows = [
                ref
                for ref in read.usable
                if ref.off_screen and (ref.window_id in here or ref.off_screen == OFF_MINIMIZED)
            ]
            found += sorted(windows, key=lambda ref: not ref.window_title)[:1]
            unread = read.silent or any(read.unread.values())
            # What did not answer in time may be one that may not be used.
            if not windows and (unread or any(read.refused.values())):
                refused.append(app)
    except Exception:
        logger.debug("hidden and minimized windows could not be read", exc_info=True)
    return Found(tuple(found), tuple(refused))


class Handed(NamedTuple):
    """What accessibility says now about windows of one app."""

    #: Those whose title came and is allowed, each with the state it is in.
    usable: "tuple[AppRef, ...]"
    #: Those whose title is refused, by id, with the state they are in.
    refused: "dict[int, str]"
    #: The same for those whose title did not come: they are not known to be allowed.
    unread: "dict[int, str]"
    #: Something did not answer in time, so there can be more to know.
    silent: bool


def by_accessibility(
    app: AppRef, titles: "dict[int, str]", cfg: PolicyConfig, far: "Collection[int]" = ()
) -> Handed:
    """The windows of *app* that it hands out, of those in *titles*, which has the title that
    the window list gives each. Those of the ids *far*, on another Space, are looked for when the
    app does not hand them out. BLOCKING, so only for an app the target policy allows."""
    usable: dict[int, AppRef] = {}
    refused: dict[int, str] = {}
    unread: dict[int, str] = {}
    with (
        macos_ffi.ax_read_scope() as scope,
        macos_ffi.ax_application(app.pid) as app_elem,
        closing(other_space_macos.handed_windows(app_elem, far)) as windows,
    ):
        hidden = macos_ffi.ax_bool_opt(app_elem, _AX_HIDDEN) is True
        for window in windows:
            window_id = macos_ffi.ax_window_id(window)
            minimized = macos_ffi.ax_bool_opt(window, _AX_MINIMIZED) is True
            if window_id not in titles or window_id in {**usable, **refused, **unread}:
                continue
            # Minimized says more: it takes no keys, and it comes up over everything.
            state = OFF_MINIMIZED if minimized else OFF_HIDDEN if hidden else ""
            now = other_space_macos.title_now(window)
            both = (titles[window_id], now or "")
            if any(policy.title_is_refused(title, cfg) for title in both):
                refused[window_id] = state
                continue
            # A title the window list shortened says nothing about what it leaves out.
            if now is None or (not now and other_space_macos.ELIDED in titles[window_id]):
                unread[window_id] = state
                continue
            title = both[1] or both[0]
            usable[window_id] = replace(
                app, window_id=window_id, window_title=title, off_screen=state
            )
        silent = bool(scope.timed_out)
    return Handed(tuple(usable.values()), refused, unread, silent)


def await_put_back() -> None:
    """Wait, for as long as a call waits for its turn, while a window is shown for another.

    An app is looked up after this, so that a window shown for a moment does not pass for
    one that is on the screen.
    """
    if _lock.acquire(timeout=served_call.TURN_WAIT_SECS):
        _lock.release()


def is_hidden(pid: int) -> "bool | None":
    """Does *pid* say that it is hidden? BLOCKING, and ``None`` when it does not answer in time."""
    with macos_ffi.ax_read_scope() as scope, macos_ffi.ax_application(pid) as app_elem:
        hidden = macos_ffi.ax_bool_opt(app_elem, _AX_HIDDEN) is True
        return None if scope.timed_out else hidden


@working()
def without_window(
    represented: "Collection[int]", meant: "Callable[[AppRef], bool]" = lambda _app: True
) -> Found:
    """The apps that run with no window at all. Never raises.

    Of the processes the window list names, an application with a place in the Dock whose
    accessibility answers and hands out no window. One that hands out any, a denied one
    say, is not among them. One the target policy refuses is refused, with nothing asked of it.
    """
    found: list[AppRef] = []
    refused: list[AppRef] = []
    asked: list[AppRef] = []
    try:
        cfg = enable_state.load_policy_config()
        names = {w.pid: w.owner_name for w in macos_ffi.all_windows(titles=False) if w.owner_name}
        for pid, name in names.items():
            if pid in represented or not apps_macos.has_dock_icon(pid):
                continue
            app = apps_macos.identified(AppRef(name=name, pid=pid, off_screen=OFF_NO_WINDOW))
            if not meant(app):
                continue
            if policy.check_app(app, cfg, verify_anchor=lambda _app: None) is not None:
                refused.append(app)
            else:
                asked.append(app)
        pause()
        # All at once: one that hangs does not hold up the list for its whole limit.
        bare = apps_macos.ask_at_once(asked, lambda app: _bare(app.pid))
        found = [app for app in asked if bare[app.pid]]
    except Exception:
        logger.debug("apps without a window could not be read", exc_info=True)
    return Found(tuple(found), tuple(refused))


def _bare(pid: int) -> bool:
    with macos_ffi.ax_read_scope() as scope, macos_ffi.ax_application(pid) as app_elem:
        with closing(other_space_macos.handed_windows(app_elem)) as windows:
            if next(windows, None) is not None:
                return False
        _present, err = macos_ffi.ax_attr_error(app_elem, other_space_macos.AX_WINDOWS)
        return err == macos_ffi.AX_ERR_SUCCESS and not scope.timed_out


def frame(app: AppRef) -> "tuple[float, float, float, float] | None":
    """The rect of *app*'s window by accessibility, which has it in every state."""
    with macos_ffi.ax_read_scope(), _target(app) as (_app_elem, window):
        return None if window is None else macos_ffi.ax_frame(window)


@contextmanager
def as_it_was(
    app: AppRef, done: Shown, *, show: bool = False, at_point: bool = False
) -> "Iterator[None]":
    """Run the block with *app*'s window on the screen when *show*, and put it back after.

    *done* says what was done once the block has ended, however it ended. A no-op for a
    window that was on the screen or on another Space when the call resolved
    it. The window goes back to the state read here, also when the app showed it by itself,
    when the block raised and when the person pressed Stop; it stays when its app came to
    the front meanwhile, since the person may have taken it. Raises, with nothing sent, when the
    app does not say in which state it is, when the window does not come up, and with *at_point*
    when it comes up in another place.
    """
    if not app.off_screen:
        yield
        return
    with served_call.turn(_lock):
        was = _states(app)
        if was is None:
            raise ComputerUseError(_ERR_SILENT.format(app=app.name))
        before = frame(app) if at_point else None
        behind = apps_macos.is_frontmost(app.pid) is not True
        _current.append(done)
        try:
            if show and was:
                bounds = _show(app, was)
                if at_point and (before is None or not floors.same_frame(before, bounds)):
                    raise ComputerUseError(_ERR_MOVED.format(app=app.name))
                served_call.check()
            yield
        finally:
            _current.clear()
            if was:
                done.note = _put_back(app, was, shown=done.asked, behind=behind)


def _runs(pid: int) -> bool:
    """Is *pid* a process that has not ended? One that ended and was not collected yet still has
    its pid."""
    return platform_compat.pid_exists(pid) and platform_compat.pid_is_zombie(pid) is not True


def show_now(app: AppRef) -> None:
    """Show *app*'s window inside :func:`as_it_was`, which puts it back at its end.

    For what turns out to need it: a page keeps its basic tree until it was drawn once.
    """
    if was := _states(app):
        _show(app, was)


def show_to_stay(app: AppRef) -> None:
    """Take *app*'s window out of the Dock, and *app* out of hiding, for a person who asked to
    see it. Nothing puts it back."""
    with served_call.turn(_lock):
        for state in _states(app) or ():
            _write(app, state, False, may=served_call.check)


def is_shown(app: AppRef) -> bool:
    """Does *app* say now that nothing keeps its window off the screen?"""
    return _states(app) == ()


def as_shown_now(app: AppRef) -> AppRef:
    """*app* with what keeps its window off the screen now. Unchanged when it does not say."""
    try:
        states = _states(app)
    except Exception:
        logger.debug("the state of a window could not be read", exc_info=True)
        return app
    return app if states is None else replace(app, off_screen=next(iter(states), ""))


@contextmanager
def _target(app: AppRef) -> "Iterator[tuple[Any, Any]]":
    """The app's element and the one of its window, or ``None`` for one not handed out."""
    with macos_ffi.ax_application(app.pid) as app_elem:
        also = (app.window_id,)
        with closing(other_space_macos.handed_windows(app_elem, also)) as windows:
            yield app_elem, next(
                (w for w in windows if macos_ffi.ax_window_id(w) == app.window_id), None
            )


def _states(app: AppRef) -> "tuple[str, ...] | None":
    """What keeps *app*'s window off the screen now, the app's own state first, or ``None``
    when the app did not answer in time."""
    with macos_ffi.ax_read_scope() as scope, _target(app) as (app_elem, window):
        states = ((OFF_HIDDEN, app_elem, _AX_HIDDEN), (OFF_MINIMIZED, window, _AX_MINIMIZED))
        found = tuple(
            state
            for state, element, name in states
            if element is not None and macos_ffi.ax_bool_opt(element, name) is True
        )
        return None if scope.timed_out else found


def _closed(app: AppRef) -> bool:
    """Is *app*'s window gone? Only when the app has named all its windows and it is none of
    them. A list that did not come, one that is longer than what is read, and a window that
    does not give its id leave that open."""
    with macos_ffi.ax_read_scope() as scope, _target(app) as (app_elem, window):
        if window is not None:
            return False
        ids = _ids_listed(app_elem)
        return ids is not None and app.window_id not in ids and not scope.timed_out


def _ids_listed(app_elem: Any) -> "set[int] | None":
    """The ids of all windows the app lists, or ``None`` when that may not be all of them."""
    most = other_space_macos.MAX_AX_WINDOWS
    with macos_ffi.ax_owned_attr(app_elem, other_space_macos.AX_WINDOWS) as (value, err):
        if err != macos_ffi.AX_ERR_SUCCESS:
            return None
        listed = macos_ffi.cf_array_items(value, limit=most + 1)
        ids = {macos_ffi.ax_window_id(macos_ffi.ax_bound(one)) for one in listed}
    return ids if len(listed) <= most and 0 not in ids else None


def all_listed(app: AppRef) -> "set[int] | None":
    """The ids of all windows *app* lists, or ``None`` when that may not be all of them. One of
    this Space that is not among them is closed, or a tab behind another one. BLOCKING."""
    with macos_ffi.ax_read_scope() as scope, macos_ffi.ax_application(app.pid) as app_elem:
        ids = _ids_listed(app_elem)
        return None if scope.timed_out else ids


def _write(
    app: AppRef, state: str, value: bool, *, may: "Callable[[], None]" = lambda: None
) -> bool:
    """Write one state, unless the app has it already: see the module's third fact. Was it sent?

    *may* raises, right before the write, when it must not be sent any more."""
    with _target(app) as (app_elem, window):
        element, name = (app_elem, _AX_HIDDEN) if state == OFF_HIDDEN else (window, _AX_MINIMIZED)
        if element is None or macos_ffi.ax_bool_opt(element, name) is not (not value):
            return False
        may()
        err = macos_ffi.ax_set_bool(element, name, value)
        logger.debug("%s of pid %s set to %s answered %s", name, app.pid, value, err)
        return True


def _show(app: AppRef, was: "tuple[str, ...]") -> "tuple[float, float, float, float]":
    served_call.check()
    _current[0].asked = True
    for state in was:
        _write(app, state, False, may=served_call.check)
    ends, last = time.monotonic() + SHOW_WAIT_SECS, None
    while time.monotonic() < ends:
        time.sleep(_POLL_SECS)
        bounds = None if _states(app) != () else apps_macos.window_bounds(app.window_id, app.pid)
        if bounds is not None and bounds == last:
            time.sleep(_DRAW_SECS)
            if apps_macos.window_bounds(app.window_id, app.pid) == bounds:
                return bounds
        last = bounds
    raise ComputerUseError(_ERR_NOT_SHOWN.format(app=app.name))


def _put_back(app: AppRef, was: "tuple[str, ...]", *, shown: bool, behind: bool) -> str:
    """Give the window the states it had. What to add to the result, or ``""``. Never raises.

    When the action closed the window, the app still goes back to hidden, with the other
    windows that came up with this one. A read that fails says nothing about the window, so
    everything is tried again for :data:`SHOW_WAIT_SECS`. Of an app that quit nothing is said.
    """
    state, why, wrote, closed = app.off_screen, _WHY_REFUSED, False, False
    try:
        time.sleep(_WORK_SECS)
        ends = time.monotonic() + SHOW_WAIT_SECS
        while _runs(app.pid):
            if not closed and _closed(app):
                closed, was = True, tuple(name for name in was if name == OFF_HIDDEN)
            lost = [name for name in was if name not in (_states(app) or ())]
            if not lost:
                again = _CLOSED if closed else _PUT_BACK if shown else _PUT_BACK_ITS_OWN
                return again.format(state=state) if wrote else ""
            front = apps_macos.is_frontmost(app.pid) if behind else False
            why = _WHY_REFUSED if front is False else _WHY_IN_FRONT
            if front is True or time.monotonic() >= ends:
                break
            if front is False:
                for name in reversed(lost):
                    wrote = _write(app, name, True) or wrote
            time.sleep(_POLL_SECS)
        else:
            return ""
    except Exception:
        logger.warning("a window that was shown could not be put back", exc_info=True)
    return (_CLOSED_LEFT if closed else _LEFT).format(state=state, why=why)


__all__ = [
    "Found",
    "Handed",
    "SHOW_WAIT_SECS",
    "Shown",
    "all_listed",
    "as_it_was",
    "as_shown_now",
    "await_put_back",
    "by_accessibility",
    "frame",
    "is_hidden",
    "is_shown",
    "parked",
    "show_now",
    "show_to_stay",
    "without_window",
]
