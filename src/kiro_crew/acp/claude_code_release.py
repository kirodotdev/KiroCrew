"""Whether the Claude Code a session runs reads a path rule as covering what is below it.

Claude Code matches ``Tool(//path)`` against the path and everything under it
(measured on Claude Code 2.1.347: ``Read(//dir)`` and ``Edit(//dir)`` ask for
``dir/deep/file``, ``Read(//di)`` does not). The short form of Crew's own file asks
relies on that, so it is taken only for a release at or above the one measured.

Its own module, apart from the ``client_*`` owner modules: the version check is a short
tool child started through the sandbox chokepoint, not the session leader those
modules start through the wrap.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient

#: The first Claude Code release measured to apply ``Tool(//path)`` to everything under
#: the path, which the short form of Crew's own file asks relies on.
_CLAUDE_CODE_RULE_COVERS_BELOW_MIN_VERSION = (2, 1, 347)

#: How long ``claude --version`` may take before its release reads as unknown.
_CLAUDE_CODE_VERSION_TIMEOUT_S = 5.0

_RELEASE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _claude_code_covers_paths_below_rules(client: ClaudeAcpClient) -> bool:
    """Whether the Claude Code *client* runs applies ``Tool(//path)`` below the path.

    Reads the first ``X.Y.Z`` that ``<executable> --version`` prints, for the build a
    required run pins or else the one ``CLAUDE_CODE_EXECUTABLE`` resolution finds, and
    compares it with :data:`_CLAUDE_CODE_RULE_COVERS_BELOW_MIN_VERSION`. No executable,
    no sandbox, a failure, a timeout or no release in the output reads as not. Blocking.

    The executable can come from ``PATH`` or a version manager, so it runs the way an
    agent-influenced command does: through the sandbox chokepoint at the session's own
    tier, with a credential-scrubbed environment on the launch's augmented ``PATH`` and
    the kernel resource ceiling.
    """
    from kiro_crew import sandbox
    from kiro_crew.acp.client import augmented_path
    from kiro_crew.acp.harness.claude import _resolve_claude_code_executable

    executable = getattr(client, "_claude_code_pinned", None) or _resolve_claude_code_executable()
    if not executable:
        return False
    # The search path the launch gives the adapter, so a ``claude`` launcher whose Node
    # only a version manager's directory holds starts here as it does there.
    search_env = {**os.environ, "PATH": augmented_path(os.environ.get("PATH", ""))}
    try:
        argv, env, cleanup = sandbox.sandboxed_spawn_argv(
            [executable, "--version"], client.sandbox_mode, env=search_env, strip_python_env=True
        )
    except (RuntimeError, OSError):
        return False
    try:
        result = sandbox.run_limited(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_CLAUDE_CODE_VERSION_TIMEOUT_S,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    found = _RELEASE.search(result.stdout or "")
    if found is None:
        return False
    release = tuple(int(part) for part in found.groups())
    return release >= _CLAUDE_CODE_RULE_COVERS_BELOW_MIN_VERSION
