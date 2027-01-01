"""Bringing an app and its window to the front on macOS, for a person who asked to see it.

:func:`raise_window` is what ``AXRaise`` on a window does (``computer_perform_action``), and
:func:`bring_forward` the app's part of it. No other step comes here: every other verb leaves
the window where it is. ``test_computer_use_to_the_front_macos.py`` pins these.
"""

from __future__ import annotations

import time
from contextlib import ExitStack
from dataclasses import replace
from typing import ContextManager

from kiro_crew.computer_use import (
    apps_macos,
    effect,
    macos_ffi,
    macos_skylight,
    other_space_macos,
    served_call,
    snapshot_macos,
    type_text_macos,
    window_state_macos,
)
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.types import AX_RAISE_ACTION, AppRef, DriverResult

#: How long an app may take to be in front once it was asked to, and how often it is read.
_FRONT_WAIT_SECS = 2.0
_FRONT_POLL_SECS = 0.05
#: The time its last reading may take, which is begun when that wait is over.
_LAST_READ_SECS = 0.5
#: How long the window may take to have the keys once its app is in front.
_WINDOW_WAIT_SECS = 0.5
#: The role whose ``AXRaise`` is :func:`raise_window`; on any other it is an ordinary action.
WINDOW_ROLE = "AXWindow"

OTHER_WINDOW_TOP = (
    "'{app}' was asked to come to the front, and it is not confirmed that this window is the one "
    "on top: a dialog on it, another window or another app may be. Look before you tell the user "
    "that they see it"
)
ERR_FRONT_UNKNOWN = (
    "'{app}' was asked to come to the front and is too busy to say whether it is there. Wait a "
    "moment and look before you try again"
)
ERR_NOT_IN_FRONT = (
    "'{app}' was asked to come to the front and is not there. Ask the user to click its icon in "
    "the Dock"
)


def bring_forward(app: AppRef) -> DriverResult:
    """The app's own ``AXFrontmost``, set as a click on its Dock icon has macOS do, and
    read back."""

    def run() -> DriverResult:
        with macos_ffi.ax_application(app.pid) as element:
            served_call.check()
            macos_ffi.ax_set_true_bounded(element, apps_macos.AX_FRONTMOST)
        ends = time.monotonic() + _FRONT_WAIT_SECS
        while True:
            over = time.monotonic() >= ends
            with macos_ffi.ax_read_scope(ends + _LAST_READ_SECS):
                front = apps_macos.is_frontmost(app.pid)
            if front is True:
                break
            if over:
                # Too busy to say, it can be there.
                why = ERR_FRONT_UNKNOWN if front is None else ERR_NOT_IN_FRONT
                return DriverResult(ok=False, text=why.format(app=app.name))
            time.sleep(_FRONT_POLL_SECS)
        return DriverResult(
            ok=True, text=f"'{app.name}' is in front now", app=app, effect=effect.READ_BACK
        )

    return run_guarded("bring_forward", run)


def raise_window(app: AppRef, at: "ContextManager[object | DriverResult]") -> DriverResult:
    """Bring a window and its app to the front, for a person who asked to see it. *at* yields
    the window's live element, or the refusal when another one is there by now.

    ``AXRaise`` alone orders the window among those of its own app, and some apps refuse
    it: Calculator lists it and answers -25205. So its answer decides nothing, and what
    counts is that the app reads as in front and gives its keys to this very window. When
    only the app came, the result says so and confirms nothing. A hidden or minimized
    window comes up and stays. macOS shows the desktop the window is on.

    Each write asks first whether the call may go on: the reads between them can wait,
    and the person can press Stop meanwhile.
    """

    sent = came = False
    #: Before the call: was the app in front, and had this window its keys.
    front: "bool | None" = None
    own: "bool | None" = None

    def seen() -> "tuple[bool, bool | None, bool | None]":
        """Is the window up on this desktop, has it the keys of its app, and is the app in
        front. That last: the person can have turned to another app meanwhile."""
        up = window_state_macos.is_shown(app)
        up = up and other_space_macos.is_shown(app.window_id, app.pid) is True
        return up, other_space_macos.is_key(app), apps_macos.is_frontmost(app.pid)

    def run(held: "ExitStack") -> DriverResult:
        nonlocal sent, came, front, own
        front, own = apps_macos.is_frontmost(app.pid), other_space_macos.is_key(app)
        with at as element:
            if isinstance(element, DriverResult):
                return element
            sent = True
            window_state_macos.show_to_stay(app)
            # A click into a window behind gives it a focus and takes that back at its end.
            # Taken after the window's own turn, as a click there takes the two.
            held.enter_context(served_call.turn(macos_skylight._dispatch_lock))
            served_call.check()
            macos_ffi.ax_set_true_bounded(element, snapshot_macos.AX_MAIN)
            served_call.check()
            macos_ffi.ax_perform_bounded(element, AX_RAISE_ACTION)
        result = bring_forward(app)
        came = result.ok
        if not result.ok:
            return result
        ends = time.monotonic() + _WINDOW_WAIT_SECS
        with macos_ffi.ax_read_scope(ends):
            while not all(seen()) and time.monotonic() < ends:
                time.sleep(_FRONT_POLL_SECS)
        return result

    def took(key: "bool | None", now: "bool | None") -> "bool | None":
        """Did the user's keys come to this app or window? Read at the end, since the note
        says where the next ones go. ``None``: it cannot be told, or they came and went."""
        if now is not True:
            return None if came or now is None else False
        if front is not True:
            return True if front is False else None
        return None if None in (key, own) else key and not own

    def turn() -> DriverResult:
        with ExitStack() as held:
            result = run_guarded("perform_action", lambda: run(held))
            if not sent:
                return result
            with macos_ffi.ax_read_scope(time.monotonic() + _WINDOW_WAIT_SECS):
                up, key, now = seen()
            if result.ok and not (up and key and now):
                text = OTHER_WINDOW_TOP.format(app=app.name)
                result = replace(result, text=text, effect=None)
            return replace(result, took_focus=took(key, now))

    # In turn: a keyboard call may have the keys of a window borrowed.
    return run_guarded("perform_action", lambda: type_text_macos.in_turn(turn))
