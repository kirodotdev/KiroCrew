"""Which system a command's shell runs on, for the readers that differ on Windows.

The deny readers pick their Windows reading from the gateway's own system
(``platform_compat.IS_WINDOWS``). A command bound for a Windows connected
computer runs under that computer's ``cmd.exe`` whatever the gateway runs, so
the deny-rules tier also judges such a call inside :func:`windows_reading`, and
every reader asks :func:`reads_windows` instead of the gateway flag.

The tier judges the call both ways and refuses when either reading refuses, so
a reader whose Windows branch narrows something cannot loosen the verdict. The
state is a context variable for the calling task or thread only, never a global.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator

from .. import platform_compat

_WINDOWS_GUEST: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "security_windows_guest", default=False
)


@contextlib.contextmanager
def windows_reading(active: bool = True) -> Iterator[None]:
    """Read commands the Windows way inside this block, whatever system the gateway runs."""
    token = _WINDOWS_GUEST.set(bool(active) or _WINDOWS_GUEST.get())
    try:
        yield
    finally:
        _WINDOWS_GUEST.reset(token)


def reads_windows() -> bool:
    """Whether the Windows reading applies: a Windows gateway, or a Windows guest's command."""
    return platform_compat.IS_WINDOWS or _WINDOWS_GUEST.get()


def cmd_escapes_applied(command: str) -> str:
    """*command* as ``cmd.exe`` reads it once its ``^`` escapes are applied.

    Outside double quotes cmd drops each ``^`` and keeps the character after it,
    so ``d^el /s /q C:^\\*`` runs ``del /s /q C:\\*`` and ``ma^in`` names ``main``; a
    ``^`` at the end is dropped. Inside double quotes a ``^`` is literal. Judged
    beside the command as written, so this view can only add refusals.
    """
    out: list[str] = []
    quoted = False
    i = 0
    while i < len(command):
        ch = command[i]
        if ch == '"':
            quoted = not quoted
            out.append(ch)
        elif ch == "^" and not quoted:
            i += 1
            if i < len(command):
                out.append(command[i])
        else:
            out.append(ch)
        i += 1
    return "".join(out)
