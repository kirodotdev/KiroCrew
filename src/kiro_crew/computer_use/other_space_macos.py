"""Windows a macOS app has on another Space: which they are, and how one is reached.

A person parks an app on a second desktop, or in full screen on a Space of its own. The
on-screen window list (``macos_ffi.window_list``) then does not hold its windows, and that
list stays as it is, because the real-pointer guard is built on it: fed a window of another
Space, it would award that window a point over what the person has on the screen now. The
readers that may see such a window ask here instead.

* :func:`windows` lists them: layer 0, drawn, and on a Space that is not the current one by
  ``macos_skylight.on_other_spaces``. The all-windows list also holds windows on no Space, an
  app's hidden helpers and what a background launch made, and those are left out.
* :func:`find` answers for one window id, on the screen or not.
* :func:`handed_out` names those of an app's windows there that accessibility hands out. Many
  apps list only the windows of the current Space in ``AXWindows`` and still answer their
  ``AXFocusedWindow`` and ``AXMainWindow`` with one elsewhere, so ``snapshot_macos`` reads
  those two as well.
* :func:`may_drive` judges a window, on any Space, by the title it has now, and
  :func:`has_keys` says whether the keys of its app go there. What could not be read is no yes.

Without the private read no window counts as elsewhere, which is what a macOS that dropped it
gets.
"""

from __future__ import annotations

import logging
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from typing import Any, Generator, Iterable, Iterator

from kiro_crew.computer_use import enable_state, macos_ffi, policy
from kiro_crew.computer_use.types import (
    AX_FOCUSED_WINDOW,
    AX_MAIN_WINDOW,
    AX_ROLE,
    AX_TITLE,
    AX_WINDOW,
    AX_WINDOWS,
    OMITTED_TITLE,
    PAGE_OFF_SCREEN,
    PAGE_PLACE_UNKNOWN,
    AppRef,
    Snapshot,
)

logger = logging.getLogger(__name__)

#: A smaller window is a helper's, not one to read or act in.
MIN_EDGE_PT = 40.0
#: An app's windows read to match one by its id: as many as ``snapshot_macos`` looks through,
#: so that a window chosen here can be read there.
MAX_AX_WINDOWS = 16
#: Stands in a title of the window list for what it leaves out of a long one.
ELIDED = "…"
_AX_SHEET = "AXSheet"
_AX_PARENT = "AXParent"


def windows(*, titles: bool = True) -> "tuple[macos_ffi.WindowInfo, ...]":
    """Every app window on another Space, in the order macOS lists them. Never raises."""
    from kiro_crew.computer_use import macos_skylight  # it imports ``apps_macos``, which reads us

    try:
        shown = {info.window_id for info in macos_ffi.window_list(titles=False)}
        rest = [
            info
            for info in macos_ffi.all_windows(titles=titles)
            if info.window_id not in shown and _is_app_window(info)
        ]
        elsewhere = macos_skylight.on_other_spaces(info.window_id for info in rest)
        return tuple(info for info in rest if info.window_id in elsewhere)
    except Exception:
        logger.debug("windows of other Spaces could not be read", exc_info=True)
        return ()


def _is_app_window(info: "macos_ffi.WindowInfo") -> bool:
    return (
        info.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL
        and info.pid > 0
        and info.alpha != 0.0
        and info.bounds is not None
        and min(info.bounds[2:]) >= MIN_EDGE_PT
    )


def is_elsewhere(window_id: int) -> bool:
    """Is *window_id* on another Space now? Never raises."""
    return any(info.window_id == int(window_id) for info in windows(titles=False))


def is_shown(window_id: int, pid: int) -> "bool | None":
    """Is *pid*'s window *window_id* on the screen now? ``None`` when that cannot be read."""
    try:
        shown = macos_ffi.window_list(titles=False)
    except Exception:
        logger.debug("the windows on the screen could not be read", exc_info=True)
        return None
    # The desktop itself is a window, so an empty list is no answer.
    return any((w.window_id, w.pid) == (int(window_id), int(pid)) for w in shown) if shown else None


def find(window_id: int, pid: int) -> "macos_ffi.WindowInfo | None":
    """The window *window_id* of *pid* on another Space, or ``None``. Never raises."""
    return next(
        (w for w in windows(titles=False) if w.window_id == int(window_id) and w.pid == int(pid)),
        None,
    )


@contextmanager
def _window_of(element: Any, name: str) -> "Iterator[Any]":
    """The window that *element* names by the attribute *name*, or ``None``; for the block.

    Such a window has no timeout of its own from macOS, so it gets one before its first read.
    """
    with macos_ffi.ax_owned_attr(element, name) as (window, err):
        known = err == macos_ffi.AX_ERR_SUCCESS and macos_ffi.cf_is(
            window, macos_ffi.type_ids().ax_element
        )
        yield macos_ffi.ax_bound(window) if known else None


@contextmanager
def by_attribute(app_elem: Any, window_ids: "Iterable[int]") -> "Iterator[tuple[Any, int]]":
    """The app's focused window, else its main one, when its id is one of *window_ids*.

    ``(element, id)``, the element live for the block, or ``(None, 0)``. Keys posted to an
    app go to its focused window, so that one comes first.
    """
    wanted = set(window_ids)
    with ExitStack() as stack:
        for name in (AX_FOCUSED_WINDOW, AX_MAIN_WINDOW):
            window = stack.enter_context(_window_of(app_elem, name))
            found = 0 if window is None else macos_ffi.ax_window_id(window)
            if found in wanted:
                yield window, found
                return
        yield None, 0


def handed_out(pid: int, window_ids: "Iterable[int]") -> "tuple[tuple[int, str], ...] | None":
    """The first of *window_ids* that accessibility hands out for *pid* with an allowed title.

    As ``((id, title),)``, at once: a later read can wait, and the title be another one by
    then. The focused window is asked for first, then the main one, then those of
    ``AXWindows``. Without an allowed one, those with a refused title; ``None`` when the app
    did not answer everything, so that there can be another. Never raises.
    """
    wanted, refused, unread = set(window_ids), dict[int, str](), False
    try:
        with (
            macos_ffi.ax_read_scope() as scope,
            macos_ffi.ax_application(pid) as app_elem,
            closing(_windows_of(app_elem)) as handed,
        ):
            for window in handed:
                window_id = macos_ffi.ax_window_id(window)
                if window_id not in wanted or window_id in refused:
                    continue
                title = title_now(window)
                if title is None:
                    unread = True
                elif _allowed(title):
                    return ((window_id, title),)
                else:
                    refused[window_id] = title
                if len(refused) == len(wanted):
                    break
            if scope.timed_out or unread:
                return None
    except Exception:
        logger.debug("the windows of pid %s could not be matched", pid, exc_info=True)
    return tuple(refused.items())


def _windows_of(app_elem: Any) -> "Generator[Any, None, None]":
    """The app's focused window, its main one and those it lists, each live for its turn."""
    for name in (AX_FOCUSED_WINDOW, AX_MAIN_WINDOW):
        with _window_of(app_elem, name) as window:
            if window is not None:
                yield window
    listed = macos_ffi.ax_retained_elements(app_elem, AX_WINDOWS, limit=MAX_AX_WINDOWS)
    try:
        yield from listed
    finally:
        macos_ffi.release_all(listed)


def title_now(window: Any) -> "str | None":
    """The title *window* has at this moment: ``""`` without one, ``None`` when not read.

    In a read scope of its own: a timeout earlier in the call would leave it unasked.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_owned_attr(window, AX_TITLE) as (value, err):
        if err in (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED):
            return ""
        if err != macos_ffi.AX_ERR_SUCCESS:
            return None
        known = macos_ffi.cf_is(value, macos_ffi.type_ids().string)
        return macos_ffi.cf_string_value(value) if known else ""


def _allowed(title: "str | None") -> "bool | None":
    if title is None:
        return None
    return not policy.title_is_refused(title, enable_state.load_policy_config())


def may_drive(window: Any) -> "bool | None":
    """May computer use drive *window*, by the title it has at this moment? ``None``: unread.

    The one check for the window that is really read or typed into. A window keeps its id
    when it shows another tab, so an earlier answer for the same id does not hold.
    """
    return _allowed(title_now(window))


def target_may_be_driven(window_id: int, pid: int) -> "bool | None":
    """:func:`may_drive` for the window of *pid* with this id, on any Space. Never raises.

    One that accessibility hands out to nobody goes by its title in the window list, where a
    missing or shortened one says nothing.
    """
    handed = handed_out(pid, (window_id,))
    if handed is None:
        return None
    if handed:
        return _allowed(handed[0][1])
    try:
        listed = (*macos_ffi.window_list(), *windows())
    except Exception:
        logger.debug("the title of window %s could not be read", window_id, exc_info=True)
        return None
    title = next((w.title for w in listed if (w.window_id, w.pid) == (window_id, pid)), "")
    return _allowed(title) if title and ELIDED not in title else None


def owner_may_be_read(element: Any, app: AppRef) -> bool:
    """Is *element* in a window that is known, and may be read?"""
    with _window_of(element, AX_WINDOW) as window:
        title = None if window is None else title_now(window)
        if title:
            return _allowed(title) is True
        return title == "" and macos_ffi.ax_window_id(window) == app.window_id


def has_keys(app: AppRef) -> bool:
    """Do *app*'s keys go to the window of the call, and may it be driven? Asked right now.

    Keys go to the process, which gives them to its focused window, or to a sheet on it, whose
    own title counts too. Only ``AXFocusedWindow`` says which that is: the main window can stand
    behind a panel that has the keys. No answer is a no. It takes about 0.3 ms.
    """
    with (
        macos_ffi.ax_read_scope(),
        macos_ffi.ax_application(app.pid) as app_elem,
        _window_of(app_elem, AX_FOCUSED_WINDOW) as window,
    ):
        if window is None or not app.window_id:
            return False
        if may_drive(window) is not True:
            return False
        if macos_ffi.ax_window_id(window) == app.window_id:
            return True
        if macos_ffi.ax_str(window, AX_ROLE) != _AX_SHEET:
            return False
        with _window_of(window, _AX_PARENT) as parent:
            return (
                parent is not None
                and macos_ffi.ax_window_id(parent) == app.window_id
                and may_drive(parent) is True
            )


def placed(snap: Snapshot, before: "bool | None") -> Snapshot:
    """*snap* with where its window is now, at the end of the walk: on the screen or not.

    Not taken from the app as it was resolved: the person can have changed the desktop since.
    *before* is :func:`is_shown` from the start of the walk. A page that was off the screen
    then can have drawn more since, such as a password field, than the tree has.
    """
    shown = is_shown(snap.app.window_id, snap.app.pid)
    app = snap.app if shown is None else replace(snap.app, other_space=not shown)
    return replace(snap, app=app, page_unseen=_unseen(snap, before) or _unseen(snap, shown))


def picture_checked(snap: Snapshot) -> Snapshot:
    """*snap* as it is, or with the reason why no picture of its window is taken or kept now.

    For both sides of a capture, and for every window: the title it has at that moment may be
    driven, and a web page is on the screen, since it is drawn only there.
    """
    if target_may_be_driven(snap.app.window_id, snap.app.pid) is not True:
        return replace(snap, image_omitted=OMITTED_TITLE)
    if not snap.web_page:
        return snap
    shown = is_shown(snap.app.window_id, snap.app.pid)
    return replace(snap, page_unseen=snap.page_unseen or _unseen(snap, shown))


def _unseen(snap: Snapshot, shown: "bool | None") -> str:
    if shown or not snap.web_page:
        return ""
    return PAGE_PLACE_UNKNOWN if shown is None else PAGE_OFF_SCREEN


__all__ = [
    "ELIDED",
    "MAX_AX_WINDOWS",
    "MIN_EDGE_PT",
    "by_attribute",
    "find",
    "handed_out",
    "has_keys",
    "is_elsewhere",
    "is_shown",
    "may_drive",
    "owner_may_be_read",
    "picture_checked",
    "placed",
    "target_may_be_driven",
    "title_now",
    "windows",
]
