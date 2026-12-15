"""Git's config hooks and nested-repo drivers, for a git this process runs (seam level 98).

The level-17 hook names and the level-81 nested-repo probe run their git inside the
gateway's OS sandbox at the caller's ``mode``, so each answer is for a git that sees what
that sandbox sees. A git this process starts outside the sandbox can read files the
sandbox hides, so those answers do not hold for it. These two names are the gateway's own
answers for such a call: the private owners, looked up at call time, with no runner and no
``run=``, so every git they start runs in this process, at this process's own confinement,
where the caller's own git runs.

:func:`git_hook_disable_args_unsandboxed` is
``kiro_crew.git_config_hooks.config_hook_disable_args`` with its default runner, and
:func:`nested_repo_driver_reason_unsandboxed` is
``kiro_crew.platform.update_governance.nested_repo_exec_driver_reason`` with no ``run=``.
``git`` is checked as level 70 checks it, so both run the program the caller's own call
runs. Neither takes a ``mode``, since no sandbox tier is involved, and neither resolves the
platform context, since neither owner reads it. Use them only for a git call this process
runs itself; for a call you run with ``run_sandboxed``, use the level-17 and level-81 names
at that call's ``mode``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from kiro_crew import git_config_hooks
from kiro_crew.apps.backend_sdk import git_hooks
from kiro_crew.platform import update_governance

__all__ = ["git_hook_disable_args_unsandboxed", "nested_repo_driver_reason_unsandboxed"]


def git_hook_disable_args_unsandboxed(
    cwd: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    git: str | os.PathLike[str] | None = None,
) -> list[str]:
    """The ``-c`` entries that turn off every config-defined hook git sees in *cwd* (level 98).

    ``kiro_crew.git_config_hooks.config_hook_disable_args``, looked up at call time, with
    its default runner: each listing git runs in this process with *env* (this process's
    own environment when ``None``), never in the sandbox. Pass the *env* and *git* your
    real call uses. The answer is one ``-c hook.<name>.enabled=false`` per name git lists in
    *cwd*, every scope and include, and in each initialized submodule, recursively, then the
    pins that stop submodule recursion; put them before the subcommand. It is the pins alone
    when *cwd* is not a directory or the program cannot be found, where your call cannot run
    either. Raises :data:`GitHookScanError` when the names cannot be listed safely: git
    refused the listing of *cwd* or did not answer in time, a name cannot be passed as an
    override, or there are more than 256 names or 256 submodule repositories. Refuse the git
    call on a raise.

    *git* is checked as :func:`git_hook_disable_args` checks it: ``None`` runs ``git`` by
    name, and anything but the absolute path of an existing regular executable file raises
    ``ValueError`` (``TypeError`` for a value that is no path) before a git starts. It
    blocks on git, so call it off the event loop.
    """
    program = git_hooks._checked_git(git)
    return git_config_hooks.config_hook_disable_args(cwd, git=program, env=env)


def nested_repo_driver_reason_unsandboxed(
    repo: str | os.PathLike[str],
    *,
    git: str | os.PathLike[str] | None = None,
) -> str:
    """The driver a nested repository under *repo* names, for a git this process runs (level 98).

    ``kiro_crew.platform.update_governance.nested_repo_exec_driver_reason``, looked up at
    call time, with no ``run=``: every probe git runs in this process, never in the sandbox,
    with the gateway's probe environment (global config visible, the fixed-name exec keys
    pinned, the global attributes file the null device). The walk is
    :func:`nested_repo_driver_reason`'s: every initialized nested repository the index of
    *repo* records as a gitlink, recursively, at most 8 levels and 256 repositories, each
    one's ``--local`` and, with ``extensions.worktreeConfig`` on, ``--worktree`` config with
    includes followed, and any global or system ``filter`` or ``diff`` driver its attributes
    bind. The config of *repo* itself is not read: vet it, and pin its attributes, yourself.

    ``""`` when every probe finished and found no driver, and when git cannot list *repo*
    itself (not a repository, or an index git cannot read): your call runs the same git
    there, so it starts no child either. Otherwise a refusal: ``repository declares <key>``
    (URL credentials removed, at most 120 characters), ``too many nested git repositories
    to check`` for a walk past its bounds, or ``repository could not be fully checked for
    exec drivers`` for a probe that timed out and a nested repository git cannot read.
    Refuse the git call on any answer but ``""``.

    *git* is checked as :func:`git_hook_disable_args` checks it, and the probe runs that
    program: ``None`` runs ``git`` by name. A bad *git* raises ``ValueError`` (``TypeError``
    for a value that is no path) before a git starts. It blocks on git, so call it off the
    event loop. It writes no Security Event Log row.
    """
    program = git_hooks._checked_git(git)
    return update_governance.nested_repo_exec_driver_reason(os.fspath(repo), git=program)
