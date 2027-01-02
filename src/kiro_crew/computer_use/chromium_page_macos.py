"""Make a Chromium browser show its page, and a page take accessibility actions.

One switch does both, ``AXEnhancedUserInterface``, and only this module writes it.

**A browser without its page.** On macOS 14+ a client that merely reads from Chrome gets
the browser's own tabs, toolbar and bookmarks with no page in the tree at all. That window
is far above the stub threshold of :mod:`snapshot_macos`, so the ``AXManualAccessibility``
retry never runs; the browser opt-in keys on the missing page root instead
(:func:`needs_web_content`) and sets the switch, which Chrome's own
``accessibilitySetValue:forAttribute:`` handles (:func:`expose_web_content`).

**A page that takes no press**, in a Chromium browser or an Electron app. Chromium shows a
page's tree to any client that reads it, in a basic mode. In that mode no element has a
default action, so ``AXPress`` returns at once, the page hears nothing, and macOS still
answers success. Its complete mode takes actions. Measured on macOS 26 with Chrome 159 and
Electron 44: of the presses on a button, a check box and a link none reached the page in the
basic mode, and all did in the complete one.

:func:`ready` switches the complete mode on before a press and waits until it holds.
``AXEnhancedUserInterface`` does it, two seconds after the write (``kTwoSecondDelay`` in
Chromium's ``chrome_browser_application_mac.mm``, which Electron copies). What decides is
never the write's answer, which is an error although it works, but the live element:

* It has a language in the complete mode only (:func:`takes_presses`), in Chrome and in
  Electron, also on a page that names none.
* In Chrome a control lists ``AXPress`` in the complete mode only. Electron lists it in both.

A page that is not drawn, as on another Space, keeps its basic tree although the mode is on,
until it was on the screen once. A wait there is for nothing (:func:`switch_on`).

The mode stays on until the app quits. Switching it back would cost the wait at each press,
and could take it from a screen reader that asked for it too. While it is on, the app keeps
the tree of each open page up to date, which costs it some work.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Final

from kiro_crew import platform_compat
from kiro_crew.computer_use import macos_ffi, structured, stuck_windows, work_interval_macos
from kiro_crew.computer_use.types import AX_PRESS_ACTION, AppRef, ElementRec

if TYPE_CHECKING:
    from kiro_crew.computer_use.snapshot_macos import WalkStats

logger = logging.getLogger(__name__)

# The opt-in that exposes a Chromium browser's page: ``accessibilitySetValue:
# forAttribute:`` in Chrome's ``chrome_browser_application_mac.mm`` handles it.
AX_ENHANCED_USER_INTERFACE = "AXEnhancedUserInterface"
# Bundle ids that get the browser opt-in: Google Chrome's channels and Chromium,
# which all build that file. It is a screen-reader-level switch, so other Chromium
# browsers stay off the list until someone checks that they handle it the same way.
CHROMIUM_BROWSER_BUNDLE_IDS = frozenset(
    {
        "com.google.Chrome",
        "com.google.Chrome.beta",
        "com.google.Chrome.dev",
        "com.google.Chrome.canary",
        "org.chromium.Chromium",
    }
)
# Chrome turns page content on only once the attribute has held still for two
# seconds (its ``kTwoSecondDelay`` debounce), so a walk any sooner can only see
# the browser UI again.
CHROMIUM_OPT_IN_DEBOUNCE_SECS = 2.0
# After the debounce, how long each renderer gets to send its tree.
CHROMIUM_OPT_IN_WAIT_SECS = 2.0
CHROMIUM_OPT_IN_POLL_SECS = 0.25
# After an opt-in whose write failed and that never showed a page, how long before
# the next snapshot of that browser tries again. A failed write may be transient, and
# retrying on every snapshot would add the wait to every pre-action fingerprint walk.
CHROMIUM_OPT_IN_RETRY_SECS = 60.0
# Browser process -> the ``time.monotonic()`` after which it may be opted in again.
# An accepted write or a page seen pins it at infinity: Chrome keeps the mode on, so a
# window with no page after that (Task Manager, picture-in-picture) really has none.
# A page seen with no write of ours is 0: whoever turned the mode on can turn it off.
# Keyed by pid AND start identity, so a new browser that reuses a recorded pid is a
# new key and gets its own opt-in.
_CHROMIUM_OPT_IN_RETRY_AT: dict[tuple[int, str | None], float] = {}

#: Every element of a Chromium page answers it, and no element of another engine does.
_NODE_ID: Final = "ChromeAXNodeId"
_LANGUAGE: Final = "AXLanguage"
#: What an element answers for an attribute it does not have. Any other error is no answer.
_ABSENT: Final = (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED)
#: The delay before the switch, and time for the pages to send their trees again.
SWITCH_SECS: Final = 4.0
_POLL_SECS: Final = 0.25

#: What an element answers once the page has taken it out.
_ERR_ELEMENT_GONE: Final = -25202


def browser_process(pid: int) -> tuple[int, str | None]:
    """The opt-in records' key: *pid* plus its start identity (``None`` if unknown)."""
    return (pid, platform_compat.get_process_start_id(pid))


def needs_web_content(app: AppRef, window: "object | None", stats: WalkStats) -> bool:
    """True when a Chromium browser's window walked without its page.

    The browser UI alone is hundreds of nodes, so the Electron opt-in sees a healthy
    tree. Only the missing page root tells the two apart, and only for a known browser: a
    native app has no page root to miss. A walk cut short by its time budget may simply
    not have reached the page, and re-walking an app that slow would only cost another
    budget.
    """
    if window is None or app.bundle_id not in CHROMIUM_BROWSER_BUNDLE_IDS:
        return False
    browser = browser_process(app.pid)
    if stats.saw_web_area:
        _CHROMIUM_OPT_IN_RETRY_AT.setdefault(browser, 0.0)
        return False
    again_at = _CHROMIUM_OPT_IN_RETRY_AT.get(browser, 0.0)
    return time.monotonic() >= again_at and not stats.time_truncated


def expose_web_content(
    app_elem: object,
    app: AppRef,
    walk_again: "Callable[[], tuple[object | None, int, tuple[ElementRec, ...], WalkStats]]",
    *,
    saw_secure: bool = False,
) -> "tuple[object, tuple[ElementRec, ...], WalkStats] | None":
    """Set ``AXEnhancedUserInterface``, then re-walk until the page is in the tree.

    *walk_again* is ``snapshot_macos._walk_again`` for this call.
    Returns ``(window, elements, stats)`` from the first walk that saw a page root,
    with *window* a +1 reference the caller releases. When the page never appeared it
    returns the last re-walk instead, so a secure field that showed up during the wait
    still reaches ``has_secure`` and suppresses the screenshot; the browser UI is a
    correct answer about that window. ``None`` means no re-walk found the window, and
    the caller keeps the walk it already had.

    The returned ``saw_secure`` covers every walk, not only the returned one: a
    password field that the caller's first walk (*saw_secure*) or an earlier re-walk
    saw must still suppress the screenshot.

    Runs once per browser process when the write is accepted or the page appears
    (:data:`_CHROMIUM_OPT_IN_RETRY_AT`). Chrome keeps the mode on until the attribute
    is set back to false or VoiceOver is toggled, so only the first snapshot of a
    running browser pays the wait; after a VoiceOver toggle the page stays out of the
    tree until the browser restarts. The cost is that the browser keeps building page
    trees for as long as it runs.

    A failed set is not fatal: the attribute is undocumented, so its return code is
    not a reliable signal, and the re-walk is what decides. A failed set that never
    shows a page is retried after :data:`CHROMIUM_OPT_IN_RETRY_SECS`.
    """
    structured.as_it_is()
    browser = browser_process(app.pid)
    set_err = macos_ffi.ax_set_true(app_elem, AX_ENHANCED_USER_INTERFACE)
    if set_err == macos_ffi.AX_ERR_SUCCESS:
        _CHROMIUM_OPT_IN_RETRY_AT[browser] = math.inf
    else:
        logger.debug("AXEnhancedUserInterface not settable (AX error %s)", set_err)
        _CHROMIUM_OPT_IN_RETRY_AT[browser] = time.monotonic() + CHROMIUM_OPT_IN_RETRY_SECS

    work_interval_macos.pause()
    time.sleep(CHROMIUM_OPT_IN_DEBOUNCE_SECS)
    deadline = time.monotonic() + CHROMIUM_OPT_IN_WAIT_SECS
    latest: "tuple[object, tuple[ElementRec, ...], WalkStats] | None" = None
    while True:
        window, _, elements, stats = walk_again()
        if window is not None:
            saw_secure = saw_secure or stats.saw_secure
            if latest is not None:
                macos_ffi.release_all([latest[0]])
            latest = (window, elements, replace(stats, saw_secure=saw_secure))
            if stats.saw_web_area:
                _CHROMIUM_OPT_IN_RETRY_AT[browser] = math.inf
                return latest
        if time.monotonic() >= deadline:
            return latest
        work_interval_macos.pause()
        time.sleep(CHROMIUM_OPT_IN_POLL_SECS)


class _Process:
    """One app process: its switch in progress, and whether one never confirmed itself."""

    def __init__(self) -> None:
        self.switching = threading.Lock()
        self.unconfirmed = False


#: The app processes switched last. One that falls out is only asked again.
MAX_PROCESSES: Final = 32
_processes: "OrderedDict[tuple[int, str | None], _Process]" = OrderedDict()
_table = threading.Lock()


def _process_of(app: AppRef) -> _Process:
    key = browser_process(app.pid)
    with _table:
        process = _processes.setdefault(key, _Process())
        _processes.move_to_end(key)
        while len(_processes) > MAX_PROCESSES:
            _processes.popitem(last=False)
        return process


def is_page_element(app: AppRef, element: Any) -> "bool | None":
    """Is *element* part of a page that Chromium draws? ``None`` when it is gone.

    Raises when *app* does not answer.
    """
    present, err = macos_ffi.ax_attr_error(element, _NODE_ID)
    if err == _ERR_ELEMENT_GONE:
        return None
    if err != macos_ffi.AX_ERR_SUCCESS and err not in _ABSENT:
        raise stuck_windows.not_responding(app.name)
    return present


def live_actions(app: AppRef, element: Any) -> "set[str]":
    """The actions the live *element* lists. Raises when *app* does not answer."""
    actions = set(macos_ffi.ax_actions(element))
    if macos_ffi.ax_read_timed_out():
        raise stuck_windows.not_responding(app.name)
    return actions


def lists_press(app: AppRef, element: Any) -> bool:
    """Does the live *element* list ``AXPress`` now? Raises as :func:`live_actions` does."""
    return AX_PRESS_ACTION in live_actions(app, element)


def takes_presses(app: AppRef, element: Any) -> bool:
    """Does the page of the live *element* take a press now, as far as it can be read?"""
    if macos_ffi.ax_str(element, _LANGUAGE):
        return True
    if app.bundle_id in CHROMIUM_BROWSER_BUNDLE_IDS:
        return lists_press(app, element)
    if macos_ffi.ax_read_timed_out():
        raise stuck_windows.not_responding(app.name)
    return False


def needs_switch(app: AppRef, element: Any) -> bool:
    """Would :func:`ready` switch *app* now? Changes nothing."""
    if takes_presses(app, element):
        return False
    return not _process_of(app).unconfirmed or not _reads_on(app)


def switch_on(app: AppRef) -> None:
    """Write the switch, without a wait. It holds seconds later, for the pages then drawn."""
    with macos_ffi.ax_application(app.pid) as app_elem:
        if app_elem:
            macos_ffi.ax_set_true(app_elem, AX_ENHANCED_USER_INTERFACE)


def ready(app: AppRef, element: Any) -> None:
    """Wait until *app*'s pages take a press, for a page *element* of it, if they do not yet.

    At most :data:`SWITCH_SECS`, after the switch another call is making in the same app.
    The caller looks the element up again, since the page went on meanwhile, and asks
    :func:`takes_presses`.
    """
    process = _process_of(app)
    with process.switching:
        if not needs_switch(app, element):
            return
        process.unconfirmed = False
        switch_on(app)
        ends = time.monotonic() + SWITCH_SECS
        while time.monotonic() < ends:
            time.sleep(_POLL_SECS)
            # A fast run that is over presses nothing any more, and nothing waits for it.
            if not structured.may_go_on() or takes_presses(app, element):
                return
        process.unconfirmed = _reads_on(app)


def _reads_on(app: AppRef) -> bool:
    """Is the switch on, as *app* itself has it?"""
    with macos_ffi.ax_application(app.pid) as app_elem:
        return bool(app_elem) and macos_ffi.ax_bool(
            app_elem, AX_ENHANCED_USER_INTERFACE, default=False
        )


__all__ = [
    "CHROMIUM_BROWSER_BUNDLE_IDS",
    "MAX_PROCESSES",
    "SWITCH_SECS",
    "browser_process",
    "expose_web_content",
    "is_page_element",
    "live_actions",
    "lists_press",
    "needs_switch",
    "needs_web_content",
    "ready",
    "switch_on",
    "takes_presses",
]
