"""How the Task Runner finds the program of its configured test command.

Both helpers stat ``PATH`` entries, so ``task_executor.run_tests`` calls them
off the event loop.
"""

from __future__ import annotations

import ntpath
import os
import shutil
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.sandbox import _resolve_spawn_target

_WINDOWS_BATCH_SUFFIXES = (".cmd", ".bat")


def _test_command_start_problem(test_cmd: list[str], work_dir: Path, env: dict[str, str]) -> str:
    """Why *test_cmd* cannot start in *work_dir*, or "" when nothing says so.

    On POSIX the program is exec'd in the child, by the spawn shim or by a
    sandbox wrapper, where a missing one is only an exit status (the shim's 127).
    So it is resolved here first, the way the child resolves it: a bare name on
    the child's PATH with the spawn's own resolver, a path from the work
    directory. On Windows CreateProcess resolves the program in the parent and
    raises FileNotFoundError itself.
    """
    if not os.path.isdir(work_dir):
        return f"working directory {work_dir} is not a directory"
    if not platform_compat.IS_POSIX:
        return ""
    program = test_cmd[0]
    try:
        _resolve_spawn_target(test_cmd, env, work_dir)  # a bare name; a path comes back as is
    except FileNotFoundError:
        return f"{program!r} is not on PATH"
    if os.sep in program and shutil.which(os.path.join(work_dir, program)) is None:
        return f"{program!r} is not an executable file"
    return ""


def windows_batch_argv(test_cmd: list[str]) -> list[str] | None:
    """*test_cmd* with its bare program replaced by the batch file it names, or None.

    Only an absolute hit counts (an empty or relative ``PATH`` entry makes
    ``which`` answer from the working folder), and only a ``.cmd`` or ``.bat``
    (CreateProcess cannot start a ``.js`` or ``.vbs``).
    """
    program = test_cmd[0]
    if not platform_compat.IS_WINDOWS or ntpath.dirname(program):
        return None
    found = shutil.which(program)
    if found and ntpath.isabs(found) and found.lower().endswith(_WINDOWS_BATCH_SUFFIXES):
        return [found, *test_cmd[1:]]
    return None
