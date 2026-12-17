"""Git in a repository the app does not trust, at the strict tier only (seam level 77).

:func:`run_git_isolated` is the gateway's own runner for git in an agent-selected
repository, ``dashboard.handlers.worktree._run_git``, looked up at call time, so nothing
here is a copy of it. Every guard is that function's: the strict sandbox through the
``sandboxed_spawn_argv`` chokepoint, the ``-c core.hooksPath=<null device>`` and
``-c core.fsmonitor=false`` pair (``_git_no_repo_code``) ahead of the caller's arguments,
the repository's config-defined hooks listed inside the same sandbox and switched off by
name, the resource-limit ceiling of ``run_limited``, its wall-clock timeout and
``GIT_TERMINAL_PROMPT=0``.

What this name adds is what makes the tier fixed rather than hoped for. It takes no
``mode``. It runs the git from the fixed system directories (``trusted_git_bin``) by its
absolute path, and the hook listing runs that same program. It refuses, with
:data:`SandboxUnavailableError` and no git started, wherever a git here would not run in a
strict sandbox: a host with no sandbox backend, even where
``agent.sandbox_allow_unsandboxed_exec`` would let the gateway's own call run git bare, and
a process already inside a sandbox at a looser tier, which a child cannot leave.

And the environment git starts from, the caller's ``env`` or this process's own, cannot
carry a value the gateway sets for this run, or one that would make the hook listing read
other config than the call. Dropped from it:

* ``GIT_CONFIG_PARAMETERS``, ``GIT_CONFIG_COUNT``, ``GIT_CONFIG_KEY_<n>`` and
  ``GIT_CONFIG_VALUE_<n>``: git's command-line config, where the pair and the hook
  switches travel;
* ``GIT_TERMINAL_PROMPT``, and every ``KIROCREW_`` / ``_KIROCREW_`` name (the sandbox's own
  markers);
* ``GIT_CONFIG``, which only ``git config`` reads: the listing would read that one file
  while the call reads the repository's;
* ``GIT_DIR``, ``GIT_COMMON_DIR``, ``GIT_WORK_TREE`` and ``GIT_INDEX_FILE``, which bind git
  to a repository other than the one found from *cwd*. Git clears them when it runs git in
  a submodule, and the listing's reads of each submodule would not, so the repository is
  always the one at *cwd*.

Kept: ``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_SYSTEM`` and ``GIT_CONFIG_NOSYSTEM``, which pick
the config files every git command reads alike, a submodule's included. The caller or the
gateway's own environment picks them, never the repository. Git reads every file before
the command line, so the pair and the switches outrank a file for the keys they set, and
the hook listing reads the same files, so a hook one defines is switched off by name. Any other key such a file sets that starts a program
(an ``!`` alias, ``core.pager``, ``core.editor``, ``core.sshCommand``, ``core.askPass``,
``credential.helper``, ``gpg.program``, ``diff.external``, a diff, filter or merge
driver, ``remote.<name>.uploadpack``, an ``include.path``) names the caller's own
program, as that key passed with ``-c`` in *args* would, and it runs in the strict
sandbox; the repository's ``.gitattributes`` can pick which of those drivers applies to a
path, never the program. Dropping the file names would stop nothing: ``-c include.path``
or ``HOME`` reaches the same file.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps.backend_sdk import _platform
from kiro_crew.apps.backend_sdk.spawn import (
    SandboxUnavailableError,
    _enclosing_holds,
    _looser_enclosing_refusal,
)
from kiro_crew.apps.backend_sdk.tools import trusted_git_bin

__all__ = ["run_git_isolated"]

#: The one tier this runner asks the chokepoint for; there is no argument to change it.
_TIER = "strict"

#: Names the environment git starts from may not carry, compared folded on Windows. Git reads
#: command-line config (``git -c``) from ``GIT_CONFIG_PARAMETERS`` and from the
#: ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_<n>`` / ``GIT_CONFIG_VALUE_<n>`` set, which is
#: where the pair and the hook switches are passed. ``GIT_TERMINAL_PROMPT`` is set to ``0``
#: for every run. Every ``KIROCREW_`` name, and the chokepoint's ``_KIROCREW_`` one, is a
#: value the sandbox layer stamps for itself. ``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_SYSTEM`` and
#: ``GIT_CONFIG_NOSYSTEM`` are not here: they pick config files, which ``-c`` outranks.
_GATEWAY_ENV_NAMES = frozenset({"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_TERMINAL_PROMPT"})
_GATEWAY_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "KIROCREW_", "_KIROCREW_")

#: Names that would make the hook listing read other config than the call: ``GIT_CONFIG`` is
#: read by ``git config`` alone, and the rest bind git to a repository git itself unbinds when
#: it runs git in a submodule, which the listing's per-submodule reads do not.
_LISTING_ENV_NAMES = frozenset(
    {"GIT_CONFIG", "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}
)


def _checked_args(args: Sequence[str]) -> list[str]:
    """*args* as a new list of ``str``, or ``TypeError`` / ``ValueError``."""
    if isinstance(args, (str, bytes)) or not isinstance(args, Sequence):
        raise TypeError("args takes a list of str arguments, not one string")
    checked: list[str] = []
    for arg in args:
        if not isinstance(arg, str):
            raise TypeError(f"each git argument must be a str, not {type(arg).__name__}")
        if "\x00" in arg:
            raise ValueError("a git argument may not hold a NUL")
        checked.append(arg)
    return checked


def _checked_cwd(cwd: str | os.PathLike[str]) -> str:
    """*cwd* as one absolute path, joined to this process's working directory once."""
    if not isinstance(cwd, (str, os.PathLike)):
        raise TypeError(f"cwd must be a str or os.PathLike path, not {type(cwd).__name__}")
    path = os.fspath(cwd)
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError("cwd must be a non-empty str path with no NUL")
    return path if os.path.isabs(path) else os.path.join(os.getcwd(), path)


def _dropped_from_git_env(name: str) -> bool:
    folded = name.upper() if platform_compat.IS_WINDOWS else name
    return (
        folded in _GATEWAY_ENV_NAMES
        or folded in _LISTING_ENV_NAMES
        or folded.startswith(_GATEWAY_ENV_PREFIXES)
    )


def _git_env(env: Mapping[str, str] | None) -> dict[str, str]:
    """*env*, or this process's environment when ``None``, without the dropped names.

    The process's own is filtered too: an inherited ``GIT_CONFIG_COUNT`` set is as much a
    value git would read as one the caller passes.
    """
    if env is not None and not isinstance(env, Mapping):
        raise TypeError(f"env must be a mapping of str to str, not {type(env).__name__}")
    kept: dict[str, str] = {}
    for key, value in (os.environ if env is None else env).items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("env must map str names to str values")
        if not _dropped_from_git_env(key):
            kept[key] = value
    return kept


def _require_strict_sandbox() -> None:
    """Refuse unless a git started here runs in a strict sandbox. It probes, so it blocks.

    Already inside a Kiro Crew sandbox, a child is not wrapped again and runs at that
    sandbox's tier, so that tier must hold ``strict``. Otherwise the host needs a backend:
    ``sandbox.credential_mask_applies`` answers that without reading the unsandboxed-exec
    opt-in, and a backend it finds stays cached for the process, so the chokepoint wraps
    the git this check cleared.
    """
    enclosing = sandbox.enclosing_sandbox_tier()
    if enclosing is not None:
        if _enclosing_holds(enclosing, _TIER):
            return
        raise _looser_enclosing_refusal(
            enclosing, "the strict tier", f"enclosing sandbox tier {enclosing}, git tier {_TIER}"
        )
    if sandbox.credential_mask_applies(_TIER):
        return
    raise SandboxUnavailableError(
        "this host has no OS sandbox backend to run git in at the strict tier, so no git "
        "was run",
        kind=sandbox.unavailable_kind() or "no_backend",
        detail="no sandbox backend for the strict tier",
        remedy=sandbox.unavailable_remedy(),
    )


def _worktree_refusal(exc: BaseException) -> sandbox.SandboxUnavailableError:
    """The SDK's class for the worktree runner's own ``SandboxUnavailable`` *exc*.

    The chokepoint's kind, detail and remedy when it raised underneath, and otherwise
    ``no_backend`` with *exc*'s text: a launcher that could not build the sandbox in the
    child raises with no cause. ``checkout_filter_reason`` maps its refusal here too.
    """
    cause = exc.__cause__
    if isinstance(cause, sandbox.SandboxUnavailableError):
        return SandboxUnavailableError(str(exc), cause.kind, cause.detail, cause.remedy)
    return SandboxUnavailableError(str(exc), "no_backend", str(exc), "")


def run_git_isolated(
    args: Sequence[str],
    cwd: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    scan_git_stderr: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run ``git <args>`` in *cwd* at the strict tier, with the repository's hooks off.

    *args* are git's arguments, global options first as on a command line, as a list of
    ``str`` (never one string, and never through a shell); they follow the pair and the
    hook switches, so they are the caller's own command. A program the repository's config
    names for one command (a checkout filter, ``diff.external``, a textconv driver) still
    runs, inside the sandbox: ask ``checkout_filter_reason`` before a checkout, and pass
    ``--no-ext-diff --no-textconv`` to a diff. The repository is the one at *cwd*, the one
    the hook listing reads: a ``-C`` or ``--git-dir`` in *args* points git at another, whose
    config hooks the listing did not read. A relative *cwd* is joined to this process's
    working directory once, so the listing and the call read one repository. *env* is the
    environment the chokepoint's credential scrub starts from, this process's own when
    ``None``; either way the names the module docstring lists are dropped from it. *stdin*
    is written to git's standard input.

    Returns the finished ``subprocess.CompletedProcess`` with ``stdout`` and ``stderr``
    decoded as UTF-8; a non-zero exit is git's own and is not raised. A listing of the
    repository's config-defined hooks that fails reads as exit 128 with the listing's
    one-line error as ``stderr``; ``scan_git_stderr=True`` asks for the listing git's own
    ``stderr`` there instead, when that git ran and refused.

    Raises :data:`SandboxUnavailableError` with no git started when a git here would not
    run in a strict sandbox (no backend, whatever the unsandboxed-exec opt-in says, or an
    enclosing sandbox at a looser tier), and when the sandbox launcher refuses the listing
    or the call. Raises ``FileNotFoundError`` when no git is in the fixed system
    directories, ``subprocess.TimeoutExpired`` past the gateway's git timeout (120
    seconds), once the child is killed, ``TypeError`` or ``ValueError`` for an argument of
    the wrong shape, before anything runs. It blocks on git: call it off the event loop
    (``asyncio.to_thread``). In a spawned backend the platform context is resolved first,
    as for the spawn names, and a spawned backend's own sandbox runs at ``standard`` unless
    a governed floor raises it, so there it refuses unless that floor is ``strict``.
    """
    argv = _checked_args(args)
    where = _checked_cwd(cwd)
    base = _git_env(env)
    if stdin is not None and not isinstance(stdin, bytes):
        raise TypeError(f"stdin must be bytes or None, not {type(stdin).__name__}")
    if not isinstance(scan_git_stderr, bool):
        raise TypeError(f"scan_git_stderr must be a bool, not {type(scan_git_stderr).__name__}")
    _platform.ensure_context()
    _require_strict_sandbox()
    git = trusted_git_bin()
    if git is None:
        raise FileNotFoundError("no git in the fixed system directories, so no git was run")
    # Imported here: the worktree route module is loaded only by a caller that runs git.
    from kiro_crew.dashboard.handlers import worktree

    # The runner hands the chokepoint its own tier, not ours: a runner at any other tier
    # would make this name a looser one, so that refuses as a missing backend does.
    runner_tier = worktree._SANDBOX_MODE
    if runner_tier != _TIER:
        raise SandboxUnavailableError(
            f"the gateway's git runner runs at the {runner_tier} tier, not {_TIER}, so no "
            "git was run",
            kind="no_backend",
            detail=f"git runner tier {runner_tier}",
        )
    try:
        return worktree._run_git(
            argv, where, env=base, stdin=stdin, scan_git_stderr=scan_git_stderr, git=git
        )
    except worktree.SandboxUnavailable as exc:
        raise _worktree_refusal(exc) from exc
