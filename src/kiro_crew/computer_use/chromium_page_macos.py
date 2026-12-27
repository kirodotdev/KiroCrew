"""Make a page in a Chromium browser or an Electron app take accessibility actions.

Chromium shows a page's tree to any client that reads it, in a basic mode. In that mode
no element has a default action, so ``AXPress`` returns at once, the page hears nothing,
and macOS still answers success. Its complete mode takes actions. Measured on macOS 26
with Chrome 159 and Electron 44: of the presses on a button, a check box and a link none
reached the page in the basic mode, and all did in the complete one.

:func:`ready` switches the complete mode on before a press and waits until it holds.
``AXEnhancedUserInterface`` does it, two seconds after the write (``kTwoSecondDelay`` in
Chromium's ``chrome_browser_application_mac.mm``, which Electron copies). What decides is
never the write's answer, which is an error although it works, but the live element:

* It has a language in the complete mode only (:func:`takes_presses`), in Chrome and in
  Electron, also on a page that names none.
* In Chrome a control lists ``AXPress`` in the complete mode only. Electron lists it in both.

The mode stays on until the app quits. Switching it back would cost the wait at each press,
and could take it from a screen reader that asked for it too. While it is on, the app keeps
the tree of each open page up to date, which costs it some work.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Final

from kiro_crew.computer_use import macos_ffi, snapshot_macos, stuck_windows
from kiro_crew.computer_use.types import AX_PRESS_ACTION, AppRef

#: Every element of a Chromium page answers it, and no element of another engine does.
_NODE_ID: Final = "ChromeAXNodeId"
_LANGUAGE: Final = "AXLanguage"
#: What an element answers for an attribute it does not have. Any other error is no answer.
_ABSENT: Final = (macos_ffi.AX_ERR_NO_VALUE, macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED)
#: The delay before the switch, and time for the pages to send their trees again.
SWITCH_SECS: Final = 4.0
_POLL_SECS: Final = 0.25

#: One switch at a time, so that a second press waits for the first one's.
_switching = threading.Lock()
#: App processes whose switch reads as on and that never confirmed it, a wait long.
_UNCONFIRMED: set[tuple[int, "str | None"]] = set()


def is_page_element(app: AppRef, element: Any) -> bool:
    """Is *element* part of a page that Chromium draws? Raises when *app* does not say."""
    present, err = macos_ffi.ax_attr_error(element, _NODE_ID)
    if err != macos_ffi.AX_ERR_SUCCESS and err not in _ABSENT:
        raise stuck_windows.not_responding(app.name)
    return present


def lists_press(element: Any) -> bool:
    """Does the live *element* list ``AXPress`` now?"""
    return AX_PRESS_ACTION in macos_ffi.ax_actions(element)


def takes_presses(app: AppRef, element: Any) -> bool:
    """Does the page of the live *element* take a press now, as far as it can be read?"""
    if macos_ffi.ax_str(element, _LANGUAGE):
        return True
    return app.bundle_id in snapshot_macos.CHROMIUM_BROWSER_BUNDLE_IDS and lists_press(element)


def needs_switch(app: AppRef, element: Any) -> bool:
    """Would :func:`ready` switch *app* now? Changes nothing."""
    if takes_presses(app, element):
        return False
    return snapshot_macos._browser_process(app.pid) not in _UNCONFIRMED or not _reads_on(app)


def ready(app: AppRef, element: Any) -> None:
    """Wait until *app*'s pages take a press, for a page *element* of it, if they do not yet.

    At most :data:`SWITCH_SECS`, after the switch another call is making. The caller looks
    the element up again, since the page went on meanwhile, and asks :func:`takes_presses`.
    """
    with _switching:
        if not needs_switch(app, element):
            return
        with macos_ffi.ax_application(app.pid) as app_elem:
            if not app_elem:
                return
            macos_ffi.ax_set_true(app_elem, snapshot_macos.AX_ENHANCED_USER_INTERFACE)
        ends = time.monotonic() + SWITCH_SECS
        while time.monotonic() < ends:
            time.sleep(_POLL_SECS)
            if takes_presses(app, element):
                return
        if _reads_on(app):
            _UNCONFIRMED.add(snapshot_macos._browser_process(app.pid))


def _reads_on(app: AppRef) -> bool:
    """Is the switch on, as *app* itself has it?"""
    with macos_ffi.ax_application(app.pid) as app_elem:
        return bool(app_elem) and macos_ffi.ax_bool(
            app_elem, snapshot_macos.AX_ENHANCED_USER_INTERFACE, default=False
        )


__all__ = [
    "SWITCH_SECS",
    "is_page_element",
    "lists_press",
    "needs_switch",
    "ready",
    "takes_presses",
]
