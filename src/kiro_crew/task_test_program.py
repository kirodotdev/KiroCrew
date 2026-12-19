"""How the Task Runner finds the program of its configured test command.

It stats ``PATH`` entries, so ``task_executor.run_tests`` calls it off the event loop.
The Windows batch-file lookup is ``windows_programs.windows_batch_argv``.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.sandbox import _resolve_spawn_target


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
