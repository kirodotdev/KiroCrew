"""Git's config-defined hooks, turned off by name for one sandboxed git call (seam level 17).

Git 2.54 and later run a hook a repository names in its config (``hook.<name>.command``),
and ``core.hooksPath`` does not reach it. A repository's ``.git/config`` is written by
whoever edits the tree, so a git call over a tree an agent writes would run that
command. :func:`git_hook_disable_args` is the gateway's own answer
(``kiro_crew.git_config_hooks``): the ``-c hook.<name>.enabled=false`` entries for
every hook name git sees, the initialized submodules' included, then the pins that
stop submodule recursion. Put them before the subcommand.

The names are listed by running git, and that git runs inside the gateway's OS sandbox
at the tier the caller asks for, through the same chokepoint as :func:`run_sandboxed`,
so the scan reaches nothing the real call would not. The private module's ``runner`` and
``spawn_argv`` parameters each choose what runs outside that chokepoint, which is the
gateway's decision for its own calls, so neither is offered here. Its default runner, for
a git the caller runs in its own process, is offered only as
``git_hook_disable_args_unsandboxed`` (seam level 98). ``git`` (seam level 70) is: it
picks only which program the sandboxed listing runs, never where or how, so a caller
whose real call runs a git by absolute path lists the hooks with that same git. It must
be the absolute path of an existing regular executable file. Use these for a git call
you run sandboxed at the same ``mode`` and ``env``, with the same ``git``.
"""

from __future__ import annotations

import asyncio
import os
import stat

from kiro_crew import git_config_hooks, sandbox
from kiro_crew.apps.backend_sdk import _platform
from kiro_crew.apps.backend_sdk.spawn import (
    SpawnPlan,
    _checked_mode,
    _resolved_mode,
    _resolved_mode_off_loop,
)

__all__ = ["GitHookScanError", "git_hook_disable_args", "git_hook_disable_args_async"]

#: Raised when the hook names could not be listed safely (git refused the listing, the
#: sandbox did not start the listing's git, a name cannot be passed as an override, or
#: there are too many names or nested repositories), so the git call must not run.
#: ``git_stderr`` holds the listing's own stderr when it ran and refused: git's, or the
#: sandbox launcher's when the launcher did not start git. The gateway's own class.
GitHookScanError = git_config_hooks.ConfigHookScanError


def _prepare(argv: list[str], *, mode: str, env: dict[str, str] | None) -> SpawnPlan:
    # The chokepoint is read at call time, so a sandbox tightened later wraps the scan too.
    return sandbox.sandboxed_spawn_argv(argv, mode, env=env)


def _checked_git(git: str | os.PathLike[str] | None) -> str:
    """The program the listing runs: ``git`` by name for ``None``, else *git* checked.

    *git* must be a ``str`` or ``os.PathLike`` (``TypeError`` otherwise) naming, by an
    absolute path, an existing regular file this process may execute, followed through a
    link as ``exec`` follows it (``ValueError`` otherwise). The path is passed on as
    given, so the listing runs the spelling the real call runs. It stats the path, so it
    blocks.
    """
    if git is None:
        return "git"
    if not isinstance(git, (str, os.PathLike)):
        raise TypeError(f"git must be a str or os.PathLike path, not {type(git).__name__}")
    path = os.fspath(git)
    if not isinstance(path, str) or not path or "\x00" in path or not os.path.isabs(path):
        raise ValueError("git must be the absolute path of an executable file")
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        raise ValueError(f"git names no file this process can reach: {path}") from None
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        raise ValueError(f"git is not a regular executable file: {path}")
    return path


def git_hook_disable_args(
    cwd: str | os.PathLike[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    git: str | os.PathLike[str] | None = None,
) -> list[str]:
    """The ``-c`` entries that turn off every config-defined hook git sees in *cwd*.

    ``kiro_crew.git_config_hooks.config_hook_disable_args_sandboxed`` with the
    gateway's sandbox chokepoint as the spawner: each listing git runs sandboxed at
    *mode* (``standard``, ``strict`` or ``INSTALL_SANDBOX_MODE``, seam level 69, the
    install's own tier resolved as for ``sandboxed_argv``; anything else raises
    ``ValueError`` before a git starts) with *env* scrubbed. Pass the *mode* and *env*
    your real git call uses. ``INSTALL_SANDBOX_MODE`` is resolved here for the listing
    alone, and your real call resolves it again when it spawns, so an operator's change in
    between can put the two at different tiers. A relative *cwd* is taken from this
    process's working directory, once, so the listing reads the repository your git call
    would. Empty of hook entries when there are none; the submodule recursion pins are
    always there. Raises :data:`GitHookScanError` when the names cannot be listed safely,
    and :data:`SandboxUnavailableError` when the host cannot sandbox the listing; refuse
    the git call on either. A listing the sandbox did not start (its launcher could not
    exec *git*, say), or whose *git* cannot be started where no launcher wraps it (in a
    spawned backend's own sandbox), raises :data:`GitHookScanError` too, never reads as no
    hooks. It blocks on the listing: call it from a worker thread, or use
    :func:`git_hook_disable_args_async` on an event loop.

    *git* (seam level 70) is the git your real call runs, by its absolute path; the
    listing runs that program, still sandboxed at *mode* with *env* through the same
    chokepoint. ``None``, the default, runs ``git`` by name. Anything but the absolute
    path of an existing regular executable file raises ``ValueError`` (``TypeError`` for
    a value that is no path) before a git starts.
    """
    checked = _checked_mode(mode)
    program = _checked_git(git)
    _platform.ensure_context()
    return git_config_hooks.config_hook_disable_args_sandboxed(
        cwd, spawn_argv=_prepare, mode=_resolved_mode(checked), env=env, git=program
    )


async def git_hook_disable_args_async(
    cwd: str | os.PathLike[str],
    *,
    mode: str = "standard",
    env: dict[str, str] | None = None,
    git: str | os.PathLike[str] | None = None,
) -> list[str]:
    """:func:`git_hook_disable_args` for an event loop.

    ``kiro_crew.git_config_hooks.config_hook_disable_args_sandboxed_async``: the
    listing runs on the gateway's subprocess worker pool, and each listing git's
    sandbox launcher is created and removed inside one worker call, so a cancelled
    caller cannot leave one behind. ``INSTALL_SANDBOX_MODE`` is resolved for the listing
    alone, as in the sync form, and *git* is checked as the sync form checks it, its stat
    on a worker thread. Raises as the sync form does.
    """
    checked = _checked_mode(mode)
    program = "git" if git is None else await asyncio.to_thread(_checked_git, git)
    await _platform.ensure_context_off_loop()
    tier = await _resolved_mode_off_loop(checked)
    return await git_config_hooks.config_hook_disable_args_sandboxed_async(
        cwd, spawn_argv=_prepare, mode=tier, env=env, git=program
    )
