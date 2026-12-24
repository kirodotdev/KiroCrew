"""The windowless launcher a Windows pod's scheduled task runs.

A pod's task runs in the user's logon session (``InteractiveToken``). A task whose
action is the generated ``.cmd`` wrapper gives that ``cmd.exe`` a console window,
and the boot and the gateway share it, so the pod shows a window for as long as it
runs, and closing it sends ``CTRL_CLOSE_EVENT`` to every attached process, the
gateway included. So the action is ``pythonw.exe``, which has no console, and it
starts the wrapper through ``cmd.exe`` with ``CREATE_NO_WINDOW``: ``cmd.exe`` gets a
console with no window, and the boot and the gateway inherit that hidden console
(:func:`kiro_crew.pod.windows.supervise_gateway` asks for no console of its own).
The wrapper's redirections still fill the pod's log files.
"""

from __future__ import annotations

import html
import logging
import subprocess
import sys
from pathlib import Path

from kiro_crew.platform_compat import IS_WINDOWS, trusted_system_bin

logger = logging.getLogger(__name__)

#: Win32 ``CREATE_NO_WINDOW``, spelled out because :data:`LAUNCHER_PROGRAM` runs in
#: its own interpreter and ``platform_compat._SUBPROCESS_NO_WINDOW`` is 0 on the
#: POSIX hosts that render the task definition in tests.
CREATE_NO_WINDOW = 0x08000000

#: The action's program, run by ``pythonw.exe -I -c`` with ``cmd.exe`` and the
#: wrapper as its two arguments. ``/d`` skips the AutoRun commands, ``/v:off`` keeps
#: a ``!`` in the path literal, and ``/s`` with the doubled quotes keeps the path
#: whole whatever characters it holds. The wrapper's exit code becomes the
#: launcher's, as it was the task's before. Standard library only, and with no
#: double quote, backslash or ``%`` in it, so the task's command line carries it
#: unchanged (Task Scheduler expands ``%NAME%`` in the arguments).
LAUNCHER_PROGRAM = (
    "import subprocess,sys;c,s=sys.argv[1:];q=chr(34);"
    "sys.exit(subprocess.call(q+c+q+' /d /v:off /s /c '+q+q+s+q+q,"
    f"executable=c,creationflags={CREATE_NO_WINDOW}))"
)


def windowless_launcher() -> tuple[str, str] | None:
    """``(pythonw.exe, cmd.exe)`` for the action, or ``None`` off Windows or when
    either is missing.

    ``pythonw.exe`` is the GUI-subsystem twin beside the interpreter running
    ``pod up`` (a python.org install, the desktop app's bundled Python, a venv's
    ``Scripts``), so it is the same Python, and the program imports only the
    standard library under ``-I``. ``cmd.exe`` comes from the system directory,
    never from ``PATH``.

    Neither path may hold a ``%``: Task Scheduler expands ``%NAME%`` in an action's
    command and arguments and has no escape for it, so a venv named ``%TEMP%`` would
    start a program at another path, or none. ``None`` then, and the action is the
    wrapper, whose batch file doubles each ``%`` it carries.
    """
    if not IS_WINDOWS:
        return None
    interpreter = Path(sys.executable)
    pythonw = (
        interpreter
        if interpreter.name.lower() == "pythonw.exe"
        else interpreter.with_name("pythonw.exe")
    )
    if not pythonw.is_file():
        return None
    cmd = trusted_system_bin("cmd")
    if cmd is None:
        return None
    if "%" in str(pythonw) or "%" in cmd:
        return None
    return str(pythonw), cmd


def exec_action(script: Path) -> str:
    """The content of the task's ``<Exec>`` element for the wrapper at *script*.

    The windowless launcher when :func:`windowless_launcher` finds one. Otherwise
    the wrapper itself, as before, and on Windows a warning that the pod will show
    a console window.
    """
    launcher = windowless_launcher()
    if launcher is None:
        if IS_WINDOWS:
            logger.warning(
                "no windowless launcher for %s (no pythonw.exe beside it, no cmd.exe "
                "in the system directory, or a %% in either path, which Task "
                "Scheduler would expand): the pod's task runs its wrapper in a "
                "visible console window, and closing that window stops the pod",
                sys.executable,
            )
        return f"<Command>{_text(str(script))}</Command>"
    pythonw, cmd = launcher
    arguments = subprocess.list2cmdline(["-I", "-c", LAUNCHER_PROGRAM, cmd, str(script)])
    return f"<Command>{_text(pythonw)}</Command><Arguments>{_text(arguments)}</Arguments>"


def _text(value: str) -> str:
    """XML element text: ``&``, ``<`` and ``>`` are the only characters to escape."""
    return html.escape(value, quote=False)
