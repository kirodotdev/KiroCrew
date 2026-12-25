"""Starting a program someone chose on Windows, where ``CreateProcess`` finds only ``.exe``.

The task runner's test command and ``kirocrew config edit``'s editor use it.
"""

from __future__ import annotations

import ntpath
import shutil
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.shell_quoting import WindowsCommandLine

_WINDOWS_BATCH_SUFFIXES = (".cmd", ".bat")


def windows_batch_argv(argv: list[str]) -> list[str] | None:
    """*argv* with its bare program replaced by the batch file it names, or None.

    Only an absolute hit counts (an empty or relative ``PATH`` entry makes
    ``which`` answer from the working folder), and only a ``.cmd`` or ``.bat``
    (CreateProcess cannot start a ``.js`` or ``.vbs``).
    """
    program = argv[0]
    if not platform_compat.IS_WINDOWS or ntpath.dirname(program):
        return None
    found = shutil.which(program)
    if found and ntpath.isabs(found) and found.lower().endswith(_WINDOWS_BATCH_SUFFIXES):
        return [found, *argv[1:]]
    return None


def editor_launch(editor: str, path: Path) -> list[str] | WindowsCommandLine:
    """What starts *editor* on the file at *path*: its argv, or one ``cmd.exe`` line.

    On Windows a bare name that ``PATH`` resolves to a ``.cmd`` or ``.bat`` starts by its
    absolute path, so a launcher such as ``code`` is found. ``cmd.exe`` runs a batch file
    and parses its command line again, so that argv, or an editor named with a folder, goes
    through :func:`~kiro_crew.deploy.engine.aws_spawn_command`, the one owner of that rule:
    a batch head gets the system ``cmd.exe`` line, which hands the path on as given. Any
    other bare name, an ``.exe``, a host with no system ``cmd.exe`` and every other
    platform get the argv.
    """
    argv = [editor, str(path)]
    if not platform_compat.IS_WINDOWS:
        return argv
    resolved = windows_batch_argv(argv)
    if resolved is None and not ntpath.dirname(editor):
        return argv
    # Imported at call time, so importing this module (cli_config and the task runner do)
    # does not import the deploy engine.
    from kiro_crew.deploy.engine import aws_spawn_command

    return aws_spawn_command(resolved or argv)
