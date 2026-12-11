"""Where the host's tools are: the gateway's own lookups for the binaries it trusts.

Each name answers with a path, or ``None``, from the lookup the gateway runs for its
own children, looked up at call time so a lookup tightened later reaches the app with
the wheel. They run in the caller's process and read only what that process can
already read (a few ``stat`` calls on fixed directories, the caller's own ``PATH`` and
home directory), so none of them adds reach; they only stop an app from running a
tool that a planted ``PATH`` entry chose. The Node lookups and the argv for a Python
child of the gateway's own interpreter are here too (seam level 22); the argv is a list
the caller runs, and building it starts nothing; the Node search walks again on request
after a Node install (seam level 72). So is the gateway's provenance check
of an executable the caller already found (seam level 46), which only refuses, and,
for an app that runs a provider CLI (``glab``, ``az``) itself, the gateway's list of
the places to look for one and the session-bus pin it gives such a child's
environment (seam level 52), neither of which runs anything. The ``aws`` CLI's lookup
(seam level 60) answers the same place the gateway's own ``aws`` spawns start from.
"""

from __future__ import annotations

import os

from kiro_crew import constants, env, github_runner, platform_compat, provider_check_settings

__all__ = [
    "agent_template_host_values",
    "apply_session_bus_address",
    "aws_executable",
    "find_node_tool",
    "isolated_python_argv",
    "node_bin_dirs",
    "nvm_version_bin_dirs",
    "provider_executable_candidates",
    "trusted_git_bin",
    "trusted_system_bin",
    "uv_executable",
    "vetted_executable",
]


def trusted_git_bin() -> str | None:
    """The ``git`` executable from the fixed system directories, or ``None`` (level 18).

    ``kiro_crew.platform_compat.trusted_git_bin``: ``trusted_system_bin("git")``, plus
    Git for Windows' fixed install roots. ``PATH`` is never read to choose it, so a
    shim planted on ``PATH`` is not what runs. Treat ``None`` as "do not run git":
    falling back to a bare ``"git"`` restores the hazard the lookup exists to close.
    """
    found = platform_compat.trusted_git_bin()
    return found if isinstance(found, str) and found else None


def trusted_system_bin(name: str) -> str | None:
    """*name* resolved from the fixed system directories only, or ``None`` (level 18).

    ``kiro_crew.platform_compat.trusted_system_bin``: the directories the gateway
    trusts for the tools it runs for OS introspection (``lsof``, ``osascript`` and the
    like), never ``PATH``. A miss is logged once per name, naming where ``PATH`` holds
    the tool, and is ``None``: treat it as "unavailable".
    """
    found = platform_compat.trusted_system_bin(name)
    return found if isinstance(found, str) and found else None


def uv_executable() -> str | None:
    """The absolute path of a usable ``uv``, or ``None`` (level 18).

    ``kiro_crew.env.resolve_uv``: the ``uv`` wheel's own locator first (a gateway
    started as a service has a minimal ``PATH`` without the venv's scripts directory),
    then an absolute ``PATH`` hit; a hit through a relative ``PATH`` entry is skipped.
    It is the ``uv`` the gateway renders into an agent template's ``{UV_BIN}``. Never
    raises.
    """
    found = env.resolve_uv()
    return found if isinstance(found, str) and found else None


def aws_executable() -> str | None:
    """The absolute path of the ``aws`` CLI the gateway would run, or ``None`` (level 60).

    ``kiro_crew.deploy.engine.resolve_aws_bin``, the one ``aws`` lookup every gateway
    spawn of it shares: the caller's ``PATH`` first, then the well-known install
    directories, where a hit only those directories find must pass the gateway's
    executable provenance check, so a shim planted in a user-writable install
    directory is refused. Where that lookup falls back to the bare name (nothing
    found, or every candidate refused), and for a hit through a relative ``PATH``
    entry, this answers ``None``: treat it as "not installed". It runs nothing.
    """
    from kiro_crew.deploy import engine

    found = engine.resolve_aws_bin()
    return found if isinstance(found, str) and os.path.isabs(found) else None


def nvm_version_bin_dirs() -> tuple[str, ...]:
    """Every existing nvm version ``bin`` directory, newest first per root (level 18).

    ``kiro_crew.env.nvm_version_bin_dirs``: the nvm share of the gateway's own Node
    search, across ``~/.nvm`` and the XDG config root, for an app that keeps its own
    Node search list.
    """
    return tuple(env.nvm_version_bin_dirs())


def node_bin_dirs(*, refresh: bool = False) -> tuple[str, ...]:
    """Every folder holding a version-manager-installed ``node``, best first (level 22).

    ``kiro_crew.env.node_bin_dirs``, looked up at call time: the operator's
    ``KIROCREW_NODE_BIN_DIR`` override, then the folder the gateway's own Node setup
    recorded in the data home, then the newest version under each version manager (mise,
    asdf, nvm, fnm, and Volta and the nodejs.org installer on Windows), then the
    standalone Node trees. It walks the filesystem once per process and keeps the
    answer, so call it off the event loop.

    ``refresh=True`` (level 72) drops the kept answer first and walks again, so a Node
    installed since the first walk (``ensure-node.sh`` recording the folder it chose) is
    found without a restart. The new answer is kept for every later call in this process,
    :func:`find_node_tool` and, in a hooks backend, the gateway's own lookups included.
    Pass it after a Node install, not on every call: each refresh walks the filesystem
    again. ``refresh`` must be a ``bool`` (``TypeError`` otherwise).
    """
    if not isinstance(refresh, bool):
        raise TypeError(f"refresh must be a bool, not {type(refresh).__name__}")
    if refresh:
        env.node_bin_dirs.cache_clear()
    return tuple(env.node_bin_dirs())


def find_node_tool(name: str, base_path: str | None = None) -> str | None:
    """The absolute path of a Node tool (``node``, ``npm``, ``npx``), or ``None`` (level 22).

    ``kiro_crew.env.find_node_tool``, looked up at call time: :func:`node_bin_dirs`
    first, then *base_path* (the caller's ``PATH`` when ``None``). Absolute because
    on Windows ``npm`` is ``npm.CMD``, which a child cannot be started from by its
    bare name. Treat ``None`` as "Node is not installed" and say so.
    """
    found = env.find_node_tool(name, base_path)
    return found if isinstance(found, str) and found else None


def vetted_executable(path: str) -> str | None:
    """``None`` when the gateway would refuse to run the executable at *path* (level 46).

    ``kiro_crew.github_runner.validate_provider_executable``, looked up at call time
    with the path: the provenance check the gateway's own file search runs on
    the ``rg`` it found before it starts it. ``None`` for a path that is not absolute,
    does not exist, is not a regular executable file, sits inside the tree the agent
    writes (the project checkout or the workspace root), or that is owned by another
    account or writable by every account, the file or any directory above it (a
    sticky directory excepted; on Windows, read from the access lists); for a gateway
    running as root on POSIX; and for every path the operator's strict provider-binary
    mode refuses. Otherwise the spelling the gateway itself would launch the same file
    by, usually its resolved path.

    The strict mode and the agent's roots are read from the environment. A spawned
    backend starts with the gateway's, each path resolved there and sent fully
    qualified (``apps.backend_settings_env``), so it refuses there what the gateway
    refuses. Inside the Linux sandbox, which maps only the gateway's own account, a
    file or folder root owns reads as another account's, so it answers ``None`` for
    every path there. A process Kiro Crew started (``KIROCREW_SPAWNED``) that carries no
    strict-mode value, no fully qualified workspace root that is an existing folder, or a
    project checkout that is not fully qualified was not told what the gateway checks
    against, so the strict rule applies to it (``require_protected``): an unknown
    setting never reads as relaxed.

    It only refuses. It looks nothing up on ``PATH``, so the caller names the file it
    found (``shutil.which``); it starts nothing, and a file it accepts runs only
    through a spawn the caller makes, under that spawn's own sandbox
    (``run_sandboxed``). No option relaxes the check. Blocking (it stats every
    parent): call it off the event loop.
    """
    if not isinstance(path, str):
        return None
    try:
        if _check_settings_unknown():
            vetted = github_runner.validate_provider_executable(path, require_protected=True)
        else:
            vetted = github_runner.validate_provider_executable(path)
    except (OSError, RuntimeError, ValueError):
        return None
    return vetted if isinstance(vetted, str) and vetted else None


def provider_executable_candidates(executable: str) -> tuple[str, ...]:
    """The absolute paths to try for the provider CLI *executable*, in order (level 52).

    ``kiro_crew.github_runner.provider_executable_candidates``, looked up at call time:
    the list the gateway walks for its own ``gh``, ``glab`` and ``az``. The well-known
    install paths come first: on POSIX the name in Kiro Crew's own ``libexec`` folders,
    Homebrew's and the system ``bin`` folders, listed whether or not a file is there; on
    Windows each machine-wide install folder under the Program Files roots that holds it.
    Then each ``PATH`` folder that holds the name, every hit required to lie in the
    folder it was found in, so a copy in the working directory is never picked on
    Windows. ``PATH`` is not read when the operator's strict provider-binary mode is on.

    It only lists: nothing on the list has been judged. Hand each path to
    :func:`vetted_executable` and run the first one it accepts, as the gateway does; a
    ``PATH`` hit the strict rule refuses is refused there, in a process Kiro Crew
    started that was not told the strict mode too. It starts nothing. *executable* is a
    bare name such as ``"glab"``; an empty one, or one holding a ``/`` or ``\\``, lists
    nothing. It stats folders: call it off the event loop.
    """
    if not isinstance(executable, str):
        raise TypeError("executable must be a str")
    if not executable or "/" in executable or "\\" in executable:
        return ()
    return tuple(str(path) for path in github_runner.provider_executable_candidates(executable))


def apply_session_bus_address(env: dict[str, str]) -> dict[str, str]:
    """Pin ``DBUS_SESSION_BUS_ADDRESS`` on the provider CLI environment *env* (level 52).

    ``kiro_crew.github_runner.apply_session_bus_address``, looked up at call time: what
    the gateway does to every environment it builds from an allowlist for a provider
    CLI. ``gh``, ``glab`` and ``az`` ask the desktop keyring for a stored login over the
    user's D-Bus session bus, and a child handed no bus address goes looking for one
    and, failing that, starts a private bus and keyring daemon that do not exit with
    it, one pair per call. So the variable is set to the user's own bus socket when one
    is there (``$XDG_RUNTIME_DIR/bus``, then ``/run/user/<uid>/bus``) and to the inert
    ``disabled:`` address otherwise, replacing any value already in *env*, since an
    allowlist never carries it. On Windows, with no uid to derive a path from, the
    variable is removed. *env* is changed in place and returned. Inside a Linux
    namespace sandbox the runtime directory is hidden, so a sandboxed backend always
    gets ``disabled:`` and its provider CLI reads a file or environment login, not the
    keyring.

    Call it on the environment you built (``minimal_env`` plus the CLI's own variables)
    right before the spawn. The address comes from this process's ``XDG_RUNTIME_DIR``
    and uid, never from its own ``DBUS_SESSION_BUS_ADDRESS``; nothing else is copied
    into *env*, and it starts nothing: a ``stat`` per candidate socket is all it does.
    """
    if not isinstance(env, dict):
        raise TypeError("env must be a dict")
    return github_runner.apply_session_bus_address(env)


def _check_settings_unknown() -> bool:
    """Whether this process was started by Kiro Crew without the settings the check reads.

    The gateway's own process reads the operator's settings from its environment, where
    an absent strict mode is the relaxed default. A child is told the mode as ``"1"`` or
    ``"0"``, the workspace root in use there and the checkout fully qualified; in a child,
    an absent mode, a workspace root that is absent or is not an existing folder, or a
    root another directory or drive would read differently says nothing about what the
    gateway checks against, so it is unknown.
    """
    if os.environ.get(constants.KIROCREW_SPAWNED_ENV) != constants.KIROCREW_SPAWNED_VALUE:
        return False
    if not os.environ.get(github_runner.STRICT_PROVIDER_BIN_ENV, "").strip():
        return True
    workspace = os.environ.get("KIROCREW_WORKSPACE", "")
    # A root the child cannot use is dropped by the check without a word, so it is as
    # good as untold.
    if not provider_check_settings.is_fully_qualified(workspace) or not os.path.isdir(workspace):
        return True
    project = os.environ.get("KIROCREW_PROJECT_DIR", "")
    return bool(project) and not provider_check_settings.is_fully_qualified(project)


def isolated_python_argv(
    *args: str,
    executable: str | os.PathLike[str] | None = None,
    force_isolation: bool = False,
) -> list[str]:
    """The argv for a Python child of the gateway's own interpreter, user site off (level 22).

    ``kiro_crew.platform_compat.isolated_python_argv``, looked up at call time:
    ``[sys.executable, "-s", *args]`` (or *executable*), so a package in the
    user's own site directory cannot shadow one the child imports. ``-s`` keeps
    ``PYTHONPATH`` and the working-directory import path; an argv that already
    carries ``-s`` or ``-I`` is kept as it is. On an interpreter that is not the
    bundled one and that allows the user site, ``-s`` is added only with
    ``force_isolation``, since the gateway itself may be installed there; pass it
    only when the child's import path comes from ``PYTHONPATH`` or a script path.
    It builds a list and starts nothing.
    """
    return list(
        platform_compat.isolated_python_argv(
            *args, executable=executable, force_isolation=force_isolation
        )
    )


def agent_template_host_values() -> dict[str, str]:
    """The values the gateway renders for the host placeholders that name no app (level 18).

    ``kiro_crew.apps.agent_template_values.host_values``, the same function the
    gateway's agent-template renderer calls: ``{"{UV_BIN}": ..., "{HOST_PATH}": ...,
    "{PATH_SEP}": ...}``, keyed by the placeholder as a template spells it. A value
    the host cannot compute is left out, as the renderer leaves it out. ``{APP_ROOT}``
    and ``{APP_DATA}`` are not in it: they name one app's directories, which the app
    already holds (its own checkout, ``ctx.data_dir``). Computed in the calling
    process, from its environment, which for a spawned backend carries the gateway's
    ``PATH``.
    """
    # Imported here: the module loads the app manager, which a spawned backend asking
    # for one binary does not need.
    from kiro_crew.apps import agent_template_values

    return dict(agent_template_values.host_values())
