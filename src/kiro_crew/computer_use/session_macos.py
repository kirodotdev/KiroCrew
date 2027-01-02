"""The macOS desktop-session facts: whether this process can reach the Mac's desktop.

The one owner of them. Two inputs decide whether a call can reach the desktop at all,
both read fresh on every call because either can change while the process runs:

* **Who owns** ``/dev/console``. ``root`` owns it at the login window, so nobody is
  signed in; another uid owns it when another user is at the Mac (fast user
  switching); this process's uid owns it when its user is at the Mac. An owner that
  cannot be read counts as nobody signed in.
* **Whether CoreGraphics gives this process a GUI session dictionary**
  (``macos_ffi.session_dictionary_present``). ``CGSessionCopyCurrentDictionary`` is
  NULL for a caller outside a Quartz GUI session: a gateway started over SSH, for
  one. Such a process sees no window and reaches none, whoever is at the console. A
  process inside a GUI session still gets its dictionary while its user is switched
  out (``CGSession.h`` gives the dictionary a key for whether the session is on the
  console), so a NULL one is a process outside every GUI session, and switching users
  does not change it. A macOS without the symbol, or frameworks that will not load,
  read as unknown, and unknown refuses nothing.

The answers are a closed set of cause codes, the keys of :data:`CAUSE_TEXT`, each with
its own sentence. Two readers:

* setup, through ``desktop_session.detect_macos``: either input refuses, so the
  setup document never reads ready for a session no call can use, and the cause
  code travels as the document's ``session.cause``, from which the dialog picks
  its own words;
* ``macos_driver.MacOSBackend.session_refusal``, which the dispatch chokepoint asks
  before any window is listed. It refuses only when the window server answers no
  session (:func:`dispatch_cause`): with no session no window list, tree, capture or
  input reaches the desktop.

When the window server answers no session, both readers name
:data:`CAUSE_OUTSIDE_WINDOW_SERVER` unless nobody is signed in: another user at the
console is not what keeps this process out, so switching back would not help.

A third fact, read the same way, is whether the session's screen is locked
(:func:`screen_locked`). While it is, macOS shows no app's windows, so ``snapshot_macos``
asks it when a window read comes back empty and names the lock (:data:`SCREEN_LOCKED_TEXT`)
instead of the launch hint, and the live view refuses a frame. The dispatch chokepoint
asks it too, through :class:`LockCheck`, but only for a tool in
:data:`SCREEN_LOCK_REFUSAL_TOOLS`. Only a definite yes counts: an unknown read changes no
message and refuses nothing.

No ctypes here: the CoreGraphics reads live in ``macos_ffi_window``, and the
``macos_ffi`` family loads no framework at import, so this module imports on every
platform.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from kiro_crew.computer_use import macos_ffi

# ``LockCheck`` is a mixin: a backend to the type checker, so its calls on ``self``
# resolve, and a plain class at run time, so this module imports no driver code.
if TYPE_CHECKING:
    from kiro_crew.computer_use.backend import ComputerUseBackend as _Backend
else:
    _Backend = object

logger = logging.getLogger(__name__)

CAUSE_NOBODY_SIGNED_IN = "nobody_signed_in"
CAUSE_OTHER_USER_AT_CONSOLE = "other_user_at_console"
CAUSE_OUTSIDE_WINDOW_SERVER = "outside_window_server"

#: What each cause tells the operator: the setup reason and the refusal's reason. Its
#: keys are every cause this module answers, and nothing else.
CAUSE_TEXT: dict[str, str] = {
    CAUSE_NOBODY_SIGNED_IN: "sign in at the Mac's login window, then start Kiro Crew there",
    CAUSE_OTHER_USER_AT_CONSOLE: (
        "another user is signed in at the Mac; switch back to your user at the Mac, "
        "then try again"
    ),
    CAUSE_OUTSIDE_WINDOW_SERVER: (
        "Kiro Crew is running outside the Mac's desktop session (for example over "
        "SSH), so it cannot see or reach any window; start Kiro Crew from Terminal at "
        "the Mac's desktop, or, for the login service, run `kirocrew service install` "
        "again while signed in at the Mac"
    ),
}

#: The setup document's one-line session detail for each cause.
CAUSE_DETAIL: dict[str, str] = {
    CAUSE_NOBODY_SIGNED_IN: "no logged-in macOS desktop session for this user",
    CAUSE_OTHER_USER_AT_CONSOLE: "another user is at this Mac's desktop",
    CAUSE_OUTSIDE_WINDOW_SERVER: "this process is outside the macOS desktop session",
}


#: Why a window read found nothing while the screen is locked, for the agent's error.
SCREEN_LOCKED_TEXT = (
    "the Mac's screen is locked, and macOS shows no app's windows while it is; they "
    "come back once someone unlocks the Mac"
)


def console_owner() -> int:
    """The uid that owns ``/dev/console``, or ``-1`` when it cannot be read."""
    try:
        return os.stat("/dev/console").st_uid
    except OSError:
        return -1


def console_cause(console_uid: "int | None" = None) -> "str | None":
    """Why ``/dev/console``'s owner says this user is not at the Mac, or ``None``.

    *console_uid* replaces the read, for tests.
    """
    if console_uid is None:
        console_uid = console_owner()
    if console_uid <= 0:
        # root owns /dev/console only at the login window: no user is signed in.
        return CAUSE_NOBODY_SIGNED_IN
    getuid = getattr(os, "getuid", None)
    if getuid is None or console_uid != getuid():
        return CAUSE_OTHER_USER_AT_CONSOLE
    return None


def window_server_session() -> "bool | None":
    """Whether this process is inside a GUI session: ``True``, ``False``, or ``None`` unknown.

    Never raises: a fault in the read is unknown, which refuses nothing.
    """
    try:
        return macos_ffi.session_dictionary_present()
    except Exception:
        logger.debug("reading the macOS session dictionary failed", exc_info=True)
        return None


def screen_locked() -> bool:
    """Whether the Mac's screen is locked, read fresh on every call.

    Only a definite yes is ``True``: no session dictionary, a value of another type, or
    a fault in the read all answer ``False``, so a wrong read can only cost a message
    its lock wording. Never raises.
    """
    try:
        return macos_ffi.session_screen_locked() is True
    except Exception:
        logger.debug("reading the macOS screen-lock state failed", exc_info=True)
        return False


#: The tools refused at the dispatch chokepoint while the screen is locked: each one a
#: locked run of every tool shows failing or misdirected there, and nothing else, so a
#: tool that works on a locked Mac is never taken away. Empty until that run is recorded:
#: the one locked read on record is a window read of an app started under the lock (the
#: spec's "The macOS desktop session").
SCREEN_LOCK_REFUSAL_TOOLS: frozenset[str] = frozenset()

#: The refusal for a tool in :data:`SCREEN_LOCK_REFUSAL_TOOLS` while the screen is locked.
REFUSAL_SCREEN_LOCKED = (
    "The Mac's screen is locked, so {tool} was not sent and nothing was done. Ask the "
    "owner to unlock the Mac, then call it again."
)


def lock_refusal(tool_name: str) -> "str | None":
    """:data:`REFUSAL_SCREEN_LOCKED` for *tool_name* while the screen reads locked.

    A tool outside :data:`SCREEN_LOCK_REFUSAL_TOOLS` is not read at all, and only a
    definite locked read refuses: an unknown read refuses nothing.
    """
    if tool_name not in SCREEN_LOCK_REFUSAL_TOOLS or not screen_locked():
        return None
    return REFUSAL_SCREEN_LOCKED.format(tool=tool_name)


class LockCheck(_Backend):
    """``MacOSBackend``'s answer for a tool: its answer for a call, then the lock refusal."""

    def session_refusal_for_tool(self, tool_name: str) -> "str | None":
        refusal = self.session_refusal_for_call()
        return refusal if refusal is not None else lock_refusal(tool_name)


def refusal_cause(console_uid: "int | None" = None) -> "str | None":
    """The setup reader's cause: nobody signed in, else the window server's, else the console's.

    The window server is not asked when nobody is signed in, whose sentence already
    names the first step.
    """
    console = console_cause(console_uid)
    if console != CAUSE_NOBODY_SIGNED_IN and window_server_session() is False:
        return CAUSE_OUTSIDE_WINDOW_SERVER
    return console


def dispatch_cause() -> "str | None":
    """The dispatch reader's cause: set only when the window server answers no session."""
    if window_server_session() is not False:
        return None
    if console_cause() == CAUSE_NOBODY_SIGNED_IN:
        return CAUSE_NOBODY_SIGNED_IN
    return CAUSE_OUTSIDE_WINDOW_SERVER


__all__ = [
    "CAUSE_DETAIL",
    "CAUSE_NOBODY_SIGNED_IN",
    "CAUSE_OTHER_USER_AT_CONSOLE",
    "CAUSE_OUTSIDE_WINDOW_SERVER",
    "CAUSE_TEXT",
    "LockCheck",
    "REFUSAL_SCREEN_LOCKED",
    "SCREEN_LOCKED_TEXT",
    "SCREEN_LOCK_REFUSAL_TOOLS",
    "console_cause",
    "console_owner",
    "dispatch_cause",
    "lock_refusal",
    "refusal_cause",
    "screen_locked",
    "window_server_session",
]
