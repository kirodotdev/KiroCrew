"""Whether a nested repository names a driver a git call would run (seam level 81).

A repository can hold another one: a gitlink in its index, with the nested
repository's own ``.git`` in the work tree. ``git add``, ``status`` and a worktree
``diff`` in the outer repository start a child git in each initialized nested one, and
that child reads the nested repository's own config, which whoever edits the tree
writes. A driver that config names by a key it chooses (``filter.<name>.clean``,
``diff.<name>.textconv``, ``hook.<name>.command`` and the rest) is out of reach of a
``-c`` pin. :func:`nested_repo_driver_reason` is the gateway's own probe for that,
``platform.update_governance.nested_repo_exec_driver_reason``, looked up at call time,
so the walk, the key table and the probe's environment are the gateway's.

What this name adds is where the probe's git runs: every one runs inside the gateway's
OS sandbox at the caller's ``mode``, through the chokepoint the hook names use
(``sandbox.sandboxed_spawn_argv``, read at call time), with ``git`` checked as level 70
checks it. The probe runs only ``rev-parse``, ``ls-files``, ``config`` and
``check-attr``, none of which runs a driver, each with the fixed-name exec keys pinned
and the global attributes file pinned to the null device. The top repository's own
config is not read: vet it, and pin its attributes, another way.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable

from kiro_crew import git_config_hooks
from kiro_crew.apps.backend_sdk import _platform, git_hooks
from kiro_crew.apps.backend_sdk.spawn import _checked_mode, _resolved_mode
from kiro_crew.platform import update_governance

__all__ = ["nested_repo_driver_reason"]


def _sandboxed_run(tier: str) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """The ``subprocess.run`` call shape the private probe makes, each git sandboxed at *tier*."""

    def run(
        argv: list[str],
        *,
        cwd: str,
        env: dict[str, str],
        timeout: float,
        capture_output: bool = True,
        input: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        returncode, stdout, stderr = git_config_hooks.run_sandboxed_git(
            git_hooks._prepare,
            list(argv),
            mode=tier,
            env=env,
            cwd=cwd,
            stdin=input,
            timeout=timeout,
        )
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run


def nested_repo_driver_reason(
    repo: str | os.PathLike[str],
    *,
    mode: str = "standard",
    git: str | os.PathLike[str] | None = None,
) -> str:
    """The driver a nested repository under *repo* names, a refusal reason, or ``""`` (level 81).

    Walks every initialized nested repository the index of *repo* records as a gitlink,
    recursively, at most 8 levels and 256 repositories deep. For each it reads the
    ``--local`` config and, with ``extensions.worktreeConfig`` on, the ``--worktree``
    config, includes followed, and any global or system ``filter.<name>.*`` or
    ``diff.<name>.*`` driver that nested repository's attributes bind. The config of
    *repo* itself is not read.

    ``""`` only when every probe finished and found no driver. Otherwise a refusal:
    ``repository declares <key>`` (URL credentials removed, at most 120 characters),
    ``too many nested git repositories to check`` for a walk past its bounds, or
    ``repository could not be fully checked for exec drivers`` for a probe the sandbox did
    not start (with the launcher's line), a probe that timed out, a nested repository or
    an index of *repo* git cannot read, and a work tree this process cannot see. Refuse
    the git call on any answer but ``""``.

    Every probe git runs sandboxed at *mode* (``standard``, ``strict`` or
    ``INSTALL_SANDBOX_MODE``, resolved as the hook names resolve it), and *git* is the
    program, as for :func:`git_hook_disable_args`: ``None`` runs ``git`` by name, else the
    absolute path of an existing regular executable file. The answer holds only for a git
    call run at the same *mode* with the same *git*: ``strict`` hides folders that
    ``standard`` shows, so the two tiers can read different config. A bad *mode* or *git*
    raises ``ValueError`` (``TypeError`` for a *git* that is no path) before a git
    starts. On a host with no sandbox backend the probe goes the way the chokepoint does:
    its git runs unsandboxed when ``agent.sandbox_allow_unsandboxed_exec`` allows it, and
    otherwise :data:`SandboxUnavailableError` is raised with no git run. It blocks on git,
    so call it off the event loop. It writes no Security Event Log row.
    """
    checked = _checked_mode(mode)
    program = git_hooks._checked_git(git)
    _platform.ensure_context()
    tier = _resolved_mode(checked)
    path = os.fspath(repo)
    if not os.path.isabs(path):
        path = os.path.join(os.getcwd(), path)
    try:
        return update_governance.nested_repo_exec_driver_reason(
            path, git=program, run=_sandboxed_run(tier)
        )
    except git_config_hooks.ConfigHookScanError as exc:
        return f"{update_governance._NESTED_REPO_INCOMPLETE}: {str(exc)[:200]}"
