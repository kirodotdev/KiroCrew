"""The Windows desktop-session facts: which session this process runs in, and whether
that session's desktop is the one taking input.

The one owner of both. A service, or a process started over SSH, runs in Session 0,
which has no desktop: the window list there is empty and nothing the agent sends
reaches a screen anyone sees. Session 1 and above are signed-in desktop sessions. An
id that cannot be read is treated as no desktop, so the answer fails closed.

Two readers ask the session fact, so both drivers refuse on the same fact in the same
words: ``windows_driver.WindowsBackend.session_refusal`` (the dispatch chokepoint asks
it before any desktop read) and ``desktop_session.detect_windows`` (setup, and the
downloaded driver's own refusal). Outside computer use, the file manager check
(``platform_compat_trust.desktop_launcher_available``) and ``kirocrew open``
(``cli_open.open_url``) ask :func:`refusal_reason` too, so a Session 0 gateway offers
no file manager and ``kirocrew open`` names the missing desktop.

A signed-in session can still be one Windows takes no input for: the screen is locked,
the session is disconnected, or a sign-in or elevation prompt holds the secure
desktop. Measured in Session 1 under ``LockWorkStation`` and ``tsdiscon``,
``OpenInputDesktop`` fails with error 5 and ``SendInput`` inserts none of its records
with error 5, while UI Automation and window capture keep working. So that fact never
refuses a call at dispatch. :func:`input_desktop_reachable` is asked by the native
driver only where the answer decides what is sent or what a refusal names: before a
focus write and after a refused one (``windows_driver.WindowsBackend._focus``, behind
``type_text`` and ``press_key`` by element), once a point was refused as not the
window's (``windows_driver._point_refusal``), and after Windows accepted none of a
gesture (:func:`refused_input_reason`).

**Read fresh on every call, never memoized.** One kernel call is cheap, the session id
never changes for the life of the process while the input desktop changes whenever the
screen locks, and a module memo would be one more process cache that every test must
reset. ``kernel32`` and ``user32`` are loaded on each call for the same reason, and
because ``WinDLL`` returns a distinct object each time, the ``argtypes`` set here
belong to this read alone. Importing this module loads nothing, so it imports on macOS
and Linux, where both reads answer ``None`` without touching ``ctypes``.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import platform_compat

#: Why a call from Session 0 is refused.
SESSION0_REASON = (
    "Kiro Crew is running in Windows Session 0, which has no desktop; start it "
    "from a signed-in desktop session (not as a service or over SSH)"
)
#: Why a call is refused when the session id could not be read at all.
UNREADABLE_REASON = (
    "Kiro Crew could not read which Windows session it runs in, so it cannot tell "
    "whether a desktop is there; start it from a signed-in desktop session"
)
#: Why Windows takes no input for this session: what every refusal the answer decides
#: says when :func:`input_desktop_reachable` reads False.
INPUT_DESKTOP_REASON = (
    "Windows is not taking input for this session: the screen is locked, the session "
    "is disconnected, or a sign-in or elevation prompt is showing. Unlock the session, "
    "reconnect it, or close the sign-in or elevation prompt, then try again"
)
#: Why Windows accepted none of a gesture's input while this session's desktop is still
#: the input desktop (or that could not be read): a window with higher rights blocks
#: input from a process without them, and leaves the input desktop as it was.
UIPI_REASON = "Windows may be blocking input to a window running with higher rights (UIPI)"

#: ``ERROR_ACCESS_DENIED``, what ``OpenInputDesktop`` sets while the session is locked,
#: disconnected or behind a secure prompt.
_ERROR_ACCESS_DENIED = 5
#: The least access that lets ``GetUserObjectInformationW`` read the desktop's name.
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
#: Room for a desktop name. A longer one fails the read, which answers ``None``.
_NAME_CHARS = 256


def session_id() -> "int | None":
    """This process's Windows session id, or ``None`` when it cannot be read.

    ``None`` off Windows, on a FALSE return from ``ProcessIdToSessionId`` and on any
    exception (a loader failure, a missing export), so no caller has to guard it.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        current_pid = kernel32.GetCurrentProcessId
        current_pid.argtypes = []
        current_pid.restype = wintypes.DWORD
        to_session = kernel32.ProcessIdToSessionId
        to_session.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        to_session.restype = wintypes.BOOL
        session = wintypes.DWORD(0)
        if not to_session(current_pid(), ctypes.byref(session)):
            return None
        return int(session.value)
    except Exception:
        return None


def refusal_reason(session: "int | None") -> "str | None":
    """Why *session* has no desktop to drive, or ``None`` when it is a signed-in one.

    ``None`` for session 1 and above, :data:`SESSION0_REASON` for 0 and
    :data:`UNREADABLE_REASON` for an id that could not be read. The text is final
    prose: the model reads it in the refusal and Settings shows it as the reason.
    """
    if session is None:
        return UNREADABLE_REASON
    if session == 0:
        return SESSION0_REASON
    return None


def input_desktop_reachable() -> "bool | None":
    """Whether the desktop taking input is this thread's own, so ``SendInput`` can reach it.

    Opens the input desktop with ``OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS)`` and
    compares its ``UOI_NAME`` with that of ``GetThreadDesktop(GetCurrentThreadId())``.

    * ``False`` when the open fails with error 5 (the measured locked and disconnected
      answer), or when the two names differ: another desktop is taking input.
    * ``True`` when the names match.
    * ``None`` off Windows, when the open fails with any other error, when a name or the
      thread's desktop cannot be read, and on any exception, so no caller has to guard
      it and an unreadable answer never refuses anything.

    The last error is cleared before the open, so a failure reads the open's own error
    rather than one an earlier call left behind. Only the handle ``OpenInputDesktop``
    returned is closed, on every path: the ``GetThreadDesktop`` handle belongs to the
    thread and must not be closed.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        open_input = user32.OpenInputDesktop
        open_input.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_input.restype = wintypes.HANDLE
        close = user32.CloseDesktop
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        thread_desktop = user32.GetThreadDesktop
        thread_desktop.argtypes = [wintypes.DWORD]
        thread_desktop.restype = wintypes.HANDLE
        read_info = user32.GetUserObjectInformationW
        read_info.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        read_info.restype = wintypes.BOOL
        thread_id = kernel32.GetCurrentThreadId
        thread_id.argtypes = []
        thread_id.restype = wintypes.DWORD

        def name_of(desktop: Any) -> "str | None":
            """*desktop*'s ``UOI_NAME``, or ``None`` when the read fails."""
            name = ctypes.create_unicode_buffer(_NAME_CHARS)
            needed = wintypes.DWORD(0)
            if not read_info(desktop, _UOI_NAME, name, ctypes.sizeof(name), ctypes.byref(needed)):
                return None
            return str(name.value)

        ctypes.set_last_error(0)  # type: ignore[attr-defined]
        handle = open_input(0, False, _DESKTOP_READOBJECTS)
        if not handle:
            error = ctypes.get_last_error()  # type: ignore[attr-defined]
            return False if error == _ERROR_ACCESS_DENIED else None
        try:
            taking_input = name_of(handle)
        finally:
            close(handle)
        own = thread_desktop(thread_id())
        if not own:
            return None
        own_name = name_of(own)
        if taking_input is None or own_name is None:
            return None
        return taking_input == own_name
    except Exception:
        return None


def refused_input_reason() -> str:
    """Why Windows accepted none of a gesture's input, read once it has refused it.

    :data:`INPUT_DESKTOP_REASON` when :func:`input_desktop_reachable` reads False, and
    :data:`UIPI_REASON` when it reads True or ``None``: UIPI leaves the input desktop as
    it was, so it is the cause left when the desktop is this session's own.
    """
    if input_desktop_reachable() is False:
        return INPUT_DESKTOP_REASON
    return UIPI_REASON


__all__ = [
    "INPUT_DESKTOP_REASON",
    "SESSION0_REASON",
    "UIPI_REASON",
    "UNREADABLE_REASON",
    "input_desktop_reachable",
    "refusal_reason",
    "refused_input_reason",
    "session_id",
]
