"""Windows a macOS app has on another Space: which they are, and how one is reached.

A person parks an app on a second desktop, or in full screen on a Space of its own. The
on-screen window list (``macos_ffi.window_list``) then does not hold its windows, and that
list stays as it is, because the real-pointer guard is built on it: fed a window of another
Space, it would award that window a point over what the person has on the screen now. The
readers that may see such a window ask here instead.

* :func:`windows` lists them: layer 0, drawn, and on a Space that is not the current one by
  ``macos_skylight.on_other_spaces``. The all-windows list also holds windows on no Space, an
  app's hidden helpers and what a background launch made, and those are left out. Every act asks,
  and most of the time none is elsewhere, so the Spaces are asked about first, for all windows at
  once, and nothing else is read then.
* :func:`find` answers for one window id, on the screen or not.
* :func:`handed_out` names those of an app's windows there that accessibility hands out. Many
  apps list only the windows of the current Space in ``AXWindows`` and still answer their
  ``AXFocusedWindow`` and ``AXMainWindow`` with one elsewhere, so ``snapshot_macos`` reads
  those two as well. Any other one there is asked for by its id (:func:`_by_id`).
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
#: What an app answers for an attribute that is not there.
_HAS_NONE = (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED)


def windows(*, titles: bool = True) -> "tuple[macos_ffi.WindowInfo, ...]":
    """Every app window on another Space, in the order macOS lists them. Never raises."""
    from kiro_crew.computer_use import macos_skylight  # it imports ``apps_macos``, which reads us

    try:
        there = macos_ffi.all_windows(titles=titles, among=macos_skylight.on_other_spaces)
        there = [info for info in there if _is_app_window(info)]
        # A second display shows a Space of its own, and only one of the two is the current one.
        shown = {info.window_id for info in macos_ffi.window_list(titles=False)} if there else ()
        return tuple(info for info in there if info.window_id not in shown)
    except Exception:
        logger.debug("windows of other Spaces could not be read", exc_info=True)
        return ()


def app_windows_off_screen(*, titles: bool = True) -> "list[macos_ffi.WindowInfo]":
    """The app windows the screen does not show: elsewhere, hidden, minimized, or a helper."""
    shown = {info.window_id for info in macos_ffi.window_list(titles=False)}
    rest = macos_ffi.all_windows(titles=titles, among=lambda ids: set(ids) - shown)
    return [info for info in rest if _is_app_window(info)]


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
    """The app's focused window, else its main one, when its id is one of *window_ids*, else
    one of them that is on another Space.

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
        for window in stack.enter_context(closing(_by_id(app_elem, wanted))):
            yield window, macos_ffi.ax_window_id(window)
            return
        yield None, 0


def _by_id(
    app_elem: Any, window_ids: "Iterable[int]", *, beside: bool = False
) -> "Generator[Any, None, None]":
    """Those of the app's windows *window_ids* that are on another Space, each live for its turn.

    For what the app hands out nowhere. Only a window that macOS says is there is looked for,
    since each look asks the app some hundred times (``macos_ffi.ax_windows_by_id``), and only
    one whose title in the window list is no refused one now: without a look that title decides.
    Those *beside* a window that is judged are looked for with any title, to be judged too.
    """
    from kiro_crew.computer_use import macos_skylight  # it imports ``apps_macos``, which reads us

    pid, wanted = macos_ffi.ax_pid(app_elem), set(window_ids)
    if not (pid and wanted) or macos_ffi.ax_from_token_function() is None:
        return
    there = macos_skylight.on_other_spaces(wanted)
    if not beside:
        there = frozenset(i for i in there if allowed_title_listed(i, pid) is not None)
    found = macos_ffi.ax_windows_by_id(pid, there)
    try:
        # One with a title first: a panel without one does not stand for the app's document.
        yield from sorted(found.values(), key=lambda window: not _text_now(window, AX_TITLE))
    finally:
        macos_ffi.release_all(list(found.values()))


def allowed_title_listed(window_id: int, pid: int) -> "str | None":
    """The title that the window list has now for *window_id* of *pid*, ``""`` without one.
    ``None`` for a refused title, one that is too long to read and a window that is not there."""
    try:
        now = macos_ffi.window_identity(window_id)
    except macos_ffi.TextTooLong:
        return None
    return now.title if now is not None and now.pid == pid and _allowed(now.title) else None


def handed_out(pid: int, window_ids: "Iterable[int]") -> "tuple[tuple[int, str], ...] | None":
    """The first of *window_ids* that accessibility hands out for *pid* with an allowed title.

    As ``((id, title),)``, at once: a later read can wait, and the title be another one by
    then. The focused window is asked for first, then the main one, then those of
    ``AXWindows``, then any other one by its id. Without an allowed one, those with a refused
    title; ``None`` when the app did not answer everything, so that there can be another.
    Never raises.
    """
    wanted, refused, unread = set(window_ids), dict[int, str](), False
    try:
        with (
            macos_ffi.ax_read_scope() as scope,
            macos_ffi.ax_application(pid) as app_elem,
            closing(handed_windows(app_elem, wanted)) as handed,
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


def handed_windows(app_elem: Any, also: "Iterable[int]" = ()) -> "Generator[Any, None, None]":
    """The app's focused window, its main one and those it lists, then those of the ids *also*
    that are none of these and are on another Space. Each is live for its turn. The caller
    closes it (``contextlib.closing``)."""
    missing = set(also)
    for name in (AX_FOCUSED_WINDOW, AX_MAIN_WINDOW):
        with _window_of(app_elem, name) as window:
            if window is not None:
                missing.discard(macos_ffi.ax_window_id(window))
                yield window
    listed = macos_ffi.ax_retained_elements(app_elem, AX_WINDOWS, limit=MAX_AX_WINDOWS)
    try:
        for window in listed:
            yield window
            if missing:
                missing.discard(macos_ffi.ax_window_id(window))
    finally:
        macos_ffi.release_all(listed)
    if missing:
        yield from _by_id(app_elem, missing)


def title_now(window: Any) -> "str | None":
    """The title *window* has at this moment: ``""`` without one, ``None`` when not known.

    A window without a title of its own is part of another one. A sheet has the title of the
    window it is on, unless its own is a refused one. For any other see :func:`_refused_beside`.
    In a read scope of its own: a timeout earlier in the call would leave it unasked.
    """
    with macos_ffi.ax_read_scope():
        # The title last: a read after it can wait, and the title be another one by then.
        role, own = _text_now(window, AX_ROLE), _text_now(window, AX_TITLE)
        if own is None or role is None:
            return None
        if role != _AX_SHEET:
            return own or _refused_beside(window)
        if _allowed(own) is not True:
            return own
        with _window_of(window, _AX_PARENT) as parent:
            under = None if parent is None else title_now(parent)
        return under if under is None else under or own


def _refused_beside(window: Any) -> "str | None":
    """For *window* without a title: the refused title of another window of its app, or ``""``.

    An alert or a panel does not say which document it belongs to. So it counts as part of the
    refused one when there is one. ``None`` when that is not known: a title that could not be
    read, which ends the look at once, or a list of the app's windows that failed or is longer
    than :data:`MAX_AX_WINDOWS`.
    """
    pid, seen = macos_ffi.ax_pid(window), set[int]()
    if not pid:
        return None
    with macos_ffi.ax_application(pid) as app_elem:
        if not app_elem:
            return None
        for name in (AX_FOCUSED_WINDOW, AX_MAIN_WINDOW, AX_WINDOWS):
            with macos_ffi.ax_owned_attr(app_elem, name) as (value, err):
                if err in _HAS_NONE:
                    continue
                if err != macos_ffi.AX_ERR_SUCCESS:
                    return None
                several = name == AX_WINDOWS
                found = macos_ffi.cf_array_items(value, limit=MAX_AX_WINDOWS + 1)
                if len(found) > MAX_AX_WINDOWS:
                    return None
                for one in found if several else [value]:
                    if not macos_ffi.cf_is(one, macos_ffi.type_ids().ax_element):
                        continue
                    title = _text_now(macos_ffi.ax_bound(one), AX_TITLE)
                    if _allowed(title) is not True:
                        return title
                    seen.add(macos_ffi.ax_window_id(one))
        return _refused_in_the_list(app_elem, pid, seen)


def _refused_in_the_list(app_elem: Any, pid: int, seen: "set[int]") -> "str | None":
    """:func:`_refused_beside` by the window list, for all windows of *pid*: on the screen, on
    another Space, hidden and minimized ones.

    Those on another Space are asked for by their id first (:func:`_by_id`), and judged like the
    ones in *seen*. A title in this list counts also for a window in *seen*, those that
    accessibility named with an allowed one: the two can differ. A missing title counts only for one that is not in
    *seen*, since many apps leave out those on another Space, and only while macOS does not say
    that the window is on no Space: an app's helper, which nobody can have open."""
    from kiro_crew.computer_use import macos_skylight  # it imports ``apps_macos``, which reads us

    try:
        listed = [*macos_ffi.window_list(), *app_windows_off_screen()]
        # Without the Screen Recording grant the list has no titles of other apps.
        titled = macos_ffi.preflight_screen_capture() and any(info.title for info in listed)
    except Exception:
        logger.debug("the windows of pid %s could not be listed", pid, exc_info=True)
        return None
    mine = [info for info in listed if info.pid == pid and _is_app_window(info)]
    for info in mine:
        if _allowed(info.title) is not True:
            return info.title
    shortened = {info.window_id for info in mine if ELIDED in info.title}
    with closing(_by_id(app_elem, {info.window_id for info in mine} - seen, beside=True)) as others:
        for other in others:
            title = _text_now(other, AX_TITLE)
            if _allowed(title) is not True:
                return title
            if title or macos_ffi.ax_window_id(other) not in shortened:
                seen.add(macos_ffi.ax_window_id(other))
    unread: list[int] = []
    for info in mine:
        if info.window_id in seen:
            continue
        if ELIDED in info.title:
            return None  # not all of its title is in the list
        if not (info.title or titled):
            unread.append(info.window_id)
    return "" if set(unread) <= macos_skylight.on_no_space(unread) else None


def _text_now(window: Any, name: str) -> "str | None":
    """The text attribute *name* of *window*: ``""`` without one, ``None`` when not read, also
    for one that is too long to be.

    In a read scope of its own: a timeout earlier in the call would leave it unasked.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_owned_attr(window, name) as (value, err):
        if err in _HAS_NONE:
            return ""
        if err != macos_ffi.AX_ERR_SUCCESS:
            return None
        known = macos_ffi.cf_is(value, macos_ffi.type_ids().string)
        try:
            return macos_ffi.cf_string_value(value) if known else ""
        except macos_ffi.TextTooLong:
            return None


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


def title_of(window_id: int, pid: int) -> "str | None":
    """The whole title of the window of *pid* with this id, on any Space, or ``None`` when it
    cannot be known. Never raises.

    One that accessibility hands out to nobody goes by its title in the window list, where a
    missing or shortened one says nothing.
    """
    handed = handed_out(pid, (window_id,))
    if handed is None:
        return None
    if handed:
        return handed[0][1]
    try:
        listed = (*macos_ffi.window_list(), *windows())
    except Exception:
        logger.debug("the title of window %s could not be read", window_id, exc_info=True)
        return None
    title = next((w.title for w in listed if (w.window_id, w.pid) == (window_id, pid)), "")
    return title if title and ELIDED not in title else None


def target_may_be_driven(window_id: int, pid: int) -> "bool | None":
    """:func:`may_drive` for the window of *pid* with this id, on any Space. Never raises."""
    return _allowed(title_of(window_id, pid))


def owner_may_be_read(element: Any, app: AppRef) -> bool:
    """Is *element* in a window that is known, and may be read? When the call names one window
    of several, in that one."""
    with _window_of(element, AX_WINDOW) as window:
        if app.named and (window is None or macos_ffi.ax_window_id(window) != app.window_id):
            return False
        title = None if window is None else title_now(window)
        if title:
            return _allowed(title) is True
        return title == "" and macos_ffi.ax_window_id(window) == app.window_id


def has_keys(app: AppRef) -> bool:
    """Do *app*'s keys go to the window of the call, and may it be driven? Asked right now.

    Keys go to the process, which gives them to its focused window, or to a sheet on it. Only
    ``AXFocusedWindow`` says which that is: the main window can stand behind a panel that has the
    keys. For a sheet, the window it is on is matched first and then judged itself. The focused
    window is asked for once more at the end, since the titles take a moment. No answer is a no.
    It takes about 0.4 ms.
    """
    with (
        macos_ffi.ax_read_scope(),
        macos_ffi.ax_application(app.pid) as app_elem,
        _window_of(app_elem, AX_FOCUSED_WINDOW) as window,
    ):
        if window is None or not app.window_id:
            return False
        if macos_ffi.ax_window_id(window) == app.window_id:
            may = may_drive(window)
        elif macos_ffi.ax_str(window, AX_ROLE) == _AX_SHEET:
            may = _allowed(_text_now(window, AX_TITLE)) and _is_on(window, app)
        else:
            return False
        if may is not True:
            return False
        with _window_of(app_elem, AX_FOCUSED_WINDOW) as now:
            return now is not None and macos_ffi.same_element(now, window)


def is_key(app: AppRef) -> "bool | None":
    """Is the window of the call itself the one its app gives the keys to, and no sheet on it?
    ``None`` when the app does not say."""
    with (
        macos_ffi.ax_read_scope(),
        macos_ffi.ax_application(app.pid) as app_elem,
        _window_of(app_elem, AX_FOCUSED_WINDOW) as window,
    ):
        found = 0 if window is None else macos_ffi.ax_window_id(window)
        return found == app.window_id if found and app.window_id else None


def keys_elsewhere(app: AppRef) -> bool:
    """Do *app*'s keys surely go to another of its windows? A sheet can be on this one, so it
    counts as this one, and no answer is a no."""
    with (
        macos_ffi.ax_read_scope(),
        macos_ffi.ax_application(app.pid) as app_elem,
        _window_of(app_elem, AX_FOCUSED_WINDOW) as window,
    ):
        found = 0 if window is None else macos_ffi.ax_window_id(window)
        if not found or not app.window_id or found == app.window_id:
            return False
        return macos_ffi.ax_str(window, AX_ROLE) not in ("", _AX_SHEET)


def _is_on(sheet: Any, app: AppRef) -> "bool | None":
    """Is *sheet* on *app*'s window, and may that very window be driven?"""
    with _window_of(sheet, _AX_PARENT) as parent:
        if parent is None or macos_ffi.ax_window_id(parent) != app.window_id:
            return False
        return may_drive(parent)


def placed(snap: Snapshot, before: "bool | None") -> Snapshot:
    """*snap* with where its window is now, at the end of the walk: on the screen or not.

    Not taken from the app as it was resolved: the person can have changed the desktop since.
    *before* is :func:`is_shown` from the start of the walk. A page that was off the screen
    then can have drawn more since, such as a password field, than the tree has.
    """
    shown = is_shown(snap.app.window_id, snap.app.pid)
    app = snap.app
    if shown is not None and not app.off_screen:
        app = replace(app, other_space=not shown)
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
    "allowed_title_listed",
    "app_windows_off_screen",
    "by_attribute",
    "find",
    "handed_out",
    "handed_windows",
    "has_keys",
    "is_elsewhere",
    "is_shown",
    "may_drive",
    "owner_may_be_read",
    "picture_checked",
    "placed",
    "target_may_be_driven",
    "title_now",
    "title_of",
    "windows",
]
