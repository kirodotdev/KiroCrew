"""One window of a macOS app, by a name the existing ``app`` argument takes.

``computer_list_apps`` gives each titled window of an app that has several a name, the
app's own and the window's id: ``TextEdit#4312``. Every tool that takes ``app`` takes that
name, so no tool and no argument is added for it.

A name means its window and no other. Once that window is gone the name is refused, and no
other window stands in for it: the id is macOS's own, and one it gave to a window of another
app does not match either, since the app is part of the name.

Which windows there are, and their titles, is what accessibility says at that moment
(``window_state_macos.by_accessibility``), the same as for a window the person does not see.
One whose title is refused or did not come has no name and is not in the list. An app that
did not answer in time has none either. A request by a name gets one answer for all of these.

One of another Space that neither its app nor a look by its id gives
(``other_space_macos``) cannot be read or used, so it has no name: the list says how many there
are, and a request for one says where it is.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, replace
from typing import NamedTuple

from kiro_crew.computer_use import (
    apps_macos,
    enable_state,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    point_guard_macos,
    policy,
    window_state_macos,
)
from kiro_crew.computer_use.types import (
    OFF_MINIMIZED,
    TOOL_LIST_APPS,
    AppRef,
    ComputerUseError,
)
from kiro_crew.validation import sanitize_string

logger = logging.getLogger(__name__)

_MARK = "#"
#: The one answer for a window that cannot be used, whatever the reason: a second one would tell
#: that a refused window is there.
_ERR_NONE = (
    "{app} has no window #{number} that can be used now. It may have been closed. Call {tool} for "
    "the windows there are"
)
_ERR_AWAY = (
    "the window '{query}' is on another desktop, and '{app}' does not let it be used from this "
    "one. Nothing was done, and no other window was used in its place. Ask the user to go to "
    "that desktop, or call {tool} for the windows that can be used now"
)


def name_of(app: AppRef, window_id: int) -> str:
    """The name of *app*'s window *window_id*, on one line. Only :func:`with_windows` gives one
    out, for the list and for the note about a window that an action opened."""
    return f"{' '.join(app.name.split())}{_MARK}{window_id}"


def _can_be_named(window: "macos_ffi.WindowInfo") -> bool:
    """Is *window*, one on the screen, of a kind that has a name? A floating panel has none."""
    normal = window.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL
    return normal or apps_macos.is_modal_panel(window)


def _parts(query: str) -> "tuple[str, int]":
    """The app and the window id in *query*, or ``("", 0)`` when it is no name of a window."""
    name, _, number = query.strip().rpartition(_MARK)
    known = bool(name) and number.isascii() and number.isdecimal()
    return (name.strip(), int(number)) if known else ("", 0)


def app_part(query: str) -> str:
    """The app that the window's name *query* is of, or ``""`` when it is no such name."""
    return _parts(query)[0]


def is_app(app: AppRef, name: str) -> bool:
    """Is *name*, of a window's name, the full name or the bundle id of *app*?"""
    return bool(name) and _plain(name) in (_plain(app.name), app.bundle_id.lower())


def _app_names() -> "frozenset[str]":
    """The full names of the apps that have a window, hidden and refused ones too. A window's
    name that is one of them means that app: see :func:`_is_taken`."""
    return frozenset(_plain(w.owner_name) for w in macos_ffi.all_windows(titles=False))


def _is_taken(name: str, names: "frozenset[str]") -> bool:
    """Is *name*, of a window, one of *names* (:func:`_app_names`)?"""
    return _plain(name) in names


def _plain(name: str) -> str:
    """*name* as a list can show it, on one line with single spaces, and as an argument has it."""
    return sanitize_string(" ".join(name.split())).lower()


@dataclass(frozen=True)
class _Desk:
    """The app windows of the session, read once for every app that is asked about."""

    #: On the screen, front to back, a modal dialog among them.
    shown: "tuple[macos_ffi.WindowInfo, ...]"
    #: On another Space, and those of this one that the screen does not show.
    elsewhere: "tuple[macos_ffi.WindowInfo, ...]"
    here: "tuple[macos_ffi.WindowInfo, ...]"
    #: On no Space, where some versions of macOS put a minimized one. The helpers of apps are
    #: there too: only accessibility tells them apart.
    nowhere: "tuple[macos_ffi.WindowInfo, ...]"
    #: Does macOS give the titles of other apps' windows? Not without Screen Recording.
    titled: bool

    @classmethod
    def read(cls) -> "_Desk":
        shown = [w for w in point_guard_macos.on_screen_windows() if _can_be_named(w)]
        first = {w.window_id for w in shown}  # one can leave the screen between the two reads
        off = [w for w in other_space_macos.app_windows_off_screen() if w.window_id not in first]
        ids = [w.window_id for w in off]
        there = macos_skylight.on_other_spaces(ids)
        here = macos_skylight.on_current_space(ids)
        nowhere = macos_skylight.on_no_space(ids)
        return cls(
            tuple(shown),
            tuple(w for w in off if w.window_id in there),
            tuple(w for w in off if w.window_id in here),
            tuple(w for w in off if w.window_id in nowhere),
            macos_ffi.preflight_screen_capture() and any(w.title for w in shown),
        )


class Windows(NamedTuple):
    """The windows of one app that have a name, and what else the list says."""

    named: "tuple[AppRef, ...]" = ()
    #: Those on another Space that the app does not hand out from here. Only with a whole title
    #: in the window list: any other can be a refused one, and nothing says that it is there.
    away: "frozenset[int]" = frozenset()
    #: Not all of its windows could be looked at: it has more than are read, or did not answer.
    cut: bool = False


def windows_of(app: AppRef, desk: _Desk, number: int = 0) -> Windows:
    """*app*'s titled windows, each named, those on the screen first. BLOCKING, and only for an
    app the target policy allows.

    None of them when a window on the screen has a refused title, which refuses the whole app
    there, or a title that did not come. One off the screen is left out by itself.

    With *number*, for a call that names this one, no other window of another Space is looked
    for by its id. Without, for the list, only those with a title: a look takes a moment, and
    one without is mostly a helper.
    """
    cfg = enable_state.load_policy_config()
    shown, there, here, nowhere = (
        {w.window_id: w.title for w in part if w.pid == app.pid}
        for part in (desk.shown, desk.elsewhere, desk.here, desk.nowhere)
    )
    if any(policy.title_is_refused(title, cfg) for title in shown.values()):
        return Windows()
    listed = {**shown, **there, **here, **nowhere}
    far = {number} & there.keys() if number else {i for i in there if there[i] or not desk.titled}
    plain = replace(app, other_space=False, off_screen="")
    read = window_state_macos.by_accessibility(plain, listed, cfg, far)
    usable = {ref.window_id: ref for ref in read.usable}
    missing = {
        i: title
        for i, title in listed.items()
        if i not in {**usable, **read.refused, **read.unread}
        and not policy.title_is_refused(title, cfg)
    }
    if shown.keys() & read.refused.keys():
        return Windows()
    every: "set[int] | None" = set()
    if read.silent or missing:
        every = None if read.silent else window_state_macos.all_listed(plain)
    away: frozenset[int] = frozenset()
    if every is not None:
        # One of this Space was closed: the window list keeps such a one for a while.
        gone = missing.keys() - every
        away = frozenset(
            i
            for i in gone & there.keys()
            if _is_whole(other_space_macos.allowed_title_listed(i, app.pid) or "")
        )
        missing = {i: title for i, title in missing.items() if i in every}
    # One on the screen that the app did not hand out goes by the title in the window list.
    unseen = shown.keys() & missing.keys()
    blind = any(not _is_whole(shown[i]) and not (desk.titled and not shown[i]) for i in unseen)
    if read.silent or blind or shown.keys() & read.unread.keys():
        return Windows(away=away, cut=True)
    found = [usable[i] for i in shown if i in usable]
    found += [replace(usable[i], other_space=True) for i in there if i in usable]
    # A window of this Space that is neither hidden nor minimized is a tab behind another one.
    found += [usable[i] for i in here if i in usable and usable[i].off_screen]
    found += [usable[i] for i in nowhere if i in usable and usable[i].off_screen == OFF_MINIMIZED]
    named = (replace(ref, named=name_of(ref, ref.window_id)) for ref in found if ref.window_title)
    return Windows(tuple(named), away, every is None)


def _is_whole(title: str) -> bool:
    """Does this *title* of the window list say all? It leaves out the middle of a long one."""
    return bool(title) and other_space_macos.ELIDED not in title


def resolve(query: str, apps: "tuple[AppRef, ...]", known: "tuple[AppRef, ...]") -> "AppRef | None":
    """The window *query* names, or ``None`` when it is no name of a window.

    *apps* are those that can be asked, *known* also the refused ones and those without a
    window. Raises :class:`ComputerUseError` with one answer for each window that cannot be
    used, but for one on another Space that its app does not hand out: that says where it is.
    """
    owner, number = _parts(query)
    # One that has any window at all runs, also when nobody could say more about it.
    runs = any(is_app(app, owner) for app in known) or (owner and _is_taken(owner, _app_names()))
    if not runs:
        return None
    cfg = enable_state.load_policy_config()
    for app in apps:
        if not is_app(app, owner) or not apps_macos.may_be_asked(app, cfg):
            continue
        try:
            windows = windows_of(app, _Desk.read(), number)
        except Exception:
            logger.debug("the windows of an app could not be read", exc_info=True)
            continue
        if number in windows.away:
            text = _ERR_AWAY.format(query=query.strip(), app=owner, tool=TOOL_LIST_APPS)
            raise ComputerUseError(text)
        for window in windows.named:
            if window.window_id == number:
                return window
    raise ComputerUseError(_ERR_NONE.format(app=owner, number=number, tool=TOOL_LIST_APPS))


def with_windows(apps: "tuple[AppRef, ...]") -> "tuple[AppRef, ...]":
    """*apps*, each followed by its windows when it has more than one with a title, or when two
    copies of it run, and with the number of those that have no name from here.

    Never raises. All apps are asked at once (``apps_macos.ask_at_once``), so one that hangs
    is listed without its windows, with a remark, and delays nobody else's.
    """
    try:
        desk = _Desk.read()
        cfg, names = enable_state.load_policy_config(), _app_names()
        everything = (*desk.shown, *desk.elsewhere, *desk.here, *desk.nowhere)
        count = Counter(w.pid for w in everything)
        copies = Counter(_plain(app.name) for app in apps)
        several = [
            app
            for app in apps
            if (count[app.pid] > 1 or copies[_plain(app.name)] > 1)
            and apps_macos.may_be_asked(app, cfg)
        ]

        def ask(app: AppRef) -> "Windows | None":
            try:
                return windows_of(app, desk)
            except Exception:
                logger.debug("the windows of an app could not be read", exc_info=True)
                return None

        answers = apps_macos.ask_at_once(several, ask)
    except Exception:
        logger.debug("the windows could not be read", exc_info=True)
        return apps
    found: list[AppRef] = []
    for app in apps:
        answer = answers.get(app.pid) or Windows(cut=app.pid in answers)
        # One that is another app's full name means that app.
        windows = [w for w in answer.named if not _is_taken(w.named, names)]
        more = len(answer.away)
        alone = {w.window_id for w in windows} <= {app.window_id} and copies[_plain(app.name)] < 2
        row = replace(app, more_away=more, windows_cut=answer.cut)
        found += [row, *(() if alone and not (more or answer.cut) else windows)]
    return tuple(found)


__all__ = [
    "Windows",
    "app_part",
    "is_app",
    "name_of",
    "resolve",
    "with_windows",
]
