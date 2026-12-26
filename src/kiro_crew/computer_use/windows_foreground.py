"""Which top-level window holds the Windows foreground: the read ``focus_guard`` needs.

:func:`foreground_root` is the ``GA_ROOT`` ancestor of ``GetForegroundWindow()``, the
window the user's keystrokes go to. The Windows driver compares it with the target's
``AppRef.window_id``, which holds the same kind of handle, so the take report keys on a
window and never on a pid: one broker process fronts many packaged apps here.

It answers ``None`` off Windows, on a NULL return, and on any exception, so no caller has
to guard it and an unreadable answer claims nothing. It is read fresh on every call,
never memoized, and ``user32`` is loaded on each call, as in ``windows_desktop``:
``WinDLL`` returns a distinct object each time, so the ``argtypes`` set here belong to
this read alone. Importing this module loads no library.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from kiro_crew import platform_compat
from kiro_crew.computer_use import windows_ffi


def foreground_root() -> "int | None":
    """The top-level window holding the foreground, as an ``int`` handle, or ``None``.

    ``None`` off Windows, when no window holds the foreground (a NULL handle, which
    Windows reports while activation is changing), when ``GetAncestor`` answers NULL,
    and on any exception.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        foreground = user32.GetForegroundWindow
        foreground.argtypes = []
        foreground.restype = ctypes.c_void_p
        ancestor = user32.GetAncestor
        ancestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
        ancestor.restype = ctypes.c_void_p
        hwnd = foreground()
        if not hwnd:
            return None
        root = ancestor(ctypes.c_void_p(hwnd), windows_ffi.GA_ROOT)
        return int(root) if root else None
    except Exception:
        return None


__all__ = ["foreground_root"]
