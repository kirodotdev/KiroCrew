"""Starting an ACP host process: the one launch tail, and what hosts share to get there.

Both drivers start their child here. ``AcpRuntime`` (one process, many sessions) and
``AcpClient`` (one process per session) each resolve a :class:`SpawnPlan` from their
host's adapter -- a :class:`~kiro_crew.acp.harness.base.HarnessAdapter` on the
runtime, a :class:`~kiro_crew.acp.harness.base.ProcessAdapter` or kiro-cli's own arm
on the client -- and hand it to :func:`launch`, which owns everything from there to
a created, still-suspended process:

1. the pod bundle swap and the sandbox-delegation verdict;
2. the per-process scratch window, joined to the session tree's when one exists;
3. the OS sandbox wrap with the host's credential mask, and the cgroup scope;
4. the child's environment, assembled in one fixed order around each driver's own
   steps (session identity on the client, the spawn instance on the runtime);
5. the macOS workspace binding and the suspended spawn itself.

What a driver does AFTER the process exists -- resuming it, recording its identity,
tracking its pids, draining its stderr -- stays with that driver, because the two
reap a failed start differently on purpose.

The OS-facing collaborators arrive as :class:`LaunchTools`, which each driver builds
from its OWN module's bindings at the moment it launches. That is what keeps a test
that rebinds ``kiro_crew.acp.client.wrap_argv`` (or the runtime's) reaching the
launch it drives, and it is the seam a test of this module fills with fakes.

The rest of this module is what several per-process hosts share before the tail:
the Node-adapter resolution ladder (claude-agent-acp, codex-acp, pi-acp) and the
reader of such an adapter's npm manifest version, the self-served binary ladder
(opencode, goose, DeepSeek Harness), the per-gateway resolution caches' generation fence, the enforced-host credential-mask preflight,
and the plumbing of a host's read-back child. A host's own knowledge lives in its
adapter module under :mod:`kiro_crew.acp.harness`; nothing here names one host.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import importlib
import json
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Awaitable, Callable, Iterator, Mapping, Protocol, Sequence

from kiro_crew import _facade_mirror, acp_tool_gate, platform_compat
from kiro_crew.acp.mcp_relay_note import NOTES_ENV, STAND_IN_BACKENDS
from kiro_crew.acp.npm_windows_shim import _npm_windows_shim_target  # noqa: F401
from kiro_crew.acp.spawn_blocked import SPAWN_BLOCKED_BINARY_ATTR, is_windows_spawn_blocked
from kiro_crew.acp.spawn_env_record import log_spawn_env
from kiro_crew.acp.transport_errors import AcpError, AcpToolGateUnroutable
from kiro_crew.acp.transport_framing import _STDOUT_BUFFER_LIMIT
from kiro_crew.agent_sdk.backends import launch_for
from kiro_crew.constants import (
    KIROCREW_SPAWN_INSTANCE_ENV,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.env import (
    _node_version_key,
    _validated_bin_dir,
    append_mcp_path_dirs,
    describe_search_path,
    fit_child_path,
    mise_data_dir,
    mise_data_dirs,
)
from kiro_crew.mcp_gateway.runtime_confinement import stricter_tier
from kiro_crew.platform.interfaces import SpawnIdentity

# Re-exported: the launcher was these helpers' first home, and their callers and
# tests still import them from here (``acp.kas_app_identity`` reads the port gate).
# They live in port_resolution now so the MCP gateway daemon can apply them
# without importing the launcher.
from kiro_crew.port_resolution import _well_formed_port, drop_foreign_inherited_port  # noqa: F401
from kiro_crew.sandbox import (
    RLIMIT_PROFILE_SESSION_HOST,
    RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
    RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST,
    kiro_internal_sandbox_enabled,
    shielded_prepare_off_loop,
    ssh_auth_sock_consent_notice,
)
from kiro_crew.unscoped_agents import remember_unscoped_agent

# The client's logger name, because the helpers below were the client's and every
# log line they emit has always been filed there. The launch tail itself logs under
# the DRIVER's logger, handed in with its tools, for the same reason.
logger = logging.getLogger("kiro_crew.acp.client")

__all__ = [
    "ACP_SDK_DEP_MARKER",
    "LaunchHost",
    "LaunchRequest",
    "LaunchTools",
    "LaunchedProcess",
    "bump_resolution_generation",
    "launch",
    "resolve_self_served_launch",
]

#: A direct runtime dependency of every Node ACP adapter (claude-agent-acp, codex-acp,
#: pi-acp). Its reachability is a cheap completeness check: a copy that cannot import
#: it would crash at import with ``ERR_MODULE_NOT_FOUND: @agentclientprotocol/sdk`` --
#: after the spawn -- so such a copy is rejected and the ladder moves to the next
#: candidate. "Reachable" means what it means to Node: present in some
#: ``node_modules`` on the walk UP from the entry script's REAL path
#: (:func:`_vendored_adapter_entry`). An ordinary ``npm install`` hoists the
#: dependency flat into the same root as the adapter; a ``file:`` / ``npm link``
#: install is a symlink whose dependencies sit under the link target's own
#: ``node_modules`` and hoists nothing, so a check pinned to the hoisted root alone
#: would reject every linked adapter as incomplete.
ACP_SDK_DEP_MARKER = Path("@agentclientprotocol") / "sdk"


# ── Executable resolution: the Node-adapter ladder ──


# Launchers that carry the adapter's entry script as their next argument.  A
# label taken from argv[0] alone would read "node" for every adapter resolved
# to a script rather than a native binary.
_ADAPTER_INTERPRETERS = frozenset({"node", "node.exe"})


def _is_adapter_package_entry(program: str, pkg_entry: Path) -> bool:
    """Whether *program* is *pkg_entry* sitting under some node_modules root."""
    parts = Path(program).parts
    wanted = pkg_entry.parts
    if len(parts) < len(wanted):
        return False
    return [p.casefold() for p in parts[-len(wanted) :]] == [p.casefold() for p in wanted]


def _named_by_override(program: str, override_env: str | None) -> bool:
    """Whether the operator's override is what supplied *program*.

    The resolution ladder takes the override as its first candidate verbatim, so
    an equality test against the resolved program is what separates a deliberate
    override from the adapter's own installed entry.
    """
    if not override_env:
        return False
    override = os.environ.get(override_env, "").strip()
    if not override:
        return False
    return os.path.normpath(os.path.expanduser(override)) == os.path.normpath(program)


def _adapter_spawn_label(
    argv: Sequence[str],
    seam: str,
    *,
    pkg_entry: Path | None = None,
    override_env: str | None = None,
) -> str:
    """Keep a stable seam label while identifying the resolved program.

    Both ACP seams resolve their binary through a documented environment
    override (``CLAUDE_AGENT_ACP_BIN``, ``CODEX_ACP_BIN``), and either may point
    at a dispatch shim or a vendored build that is not the seam's own adapter.
    The seam is useful to existing log parsers, while the resolved program proves
    which adapter command that seam actually launched.
    """
    if not argv:
        return seam
    program = argv[0]
    if Path(program).name.casefold() in _ADAPTER_INTERPRETERS:
        # A bare interpreter identifies no adapter at all.
        if len(argv) <= 1:
            return seam
        program = argv[1]
        # An adapter installed as a Node package resolves to its own
        # `dist/index.js`, whose basename names the packaging rather than the
        # adapter, so the seam alone is the useful identity there. That shortcut
        # is only honest for the package's OWN entry under its own scope: a
        # script the operator's override supplied, or any other `index.js`, is
        # the one record of which build actually launched, so its path stays.
        if (
            pkg_entry is not None
            and not _named_by_override(program, override_env)
            and _is_adapter_package_entry(program, pkg_entry)
        ):
            return seam
    return f"{seam} via {program}" if program else seam


def _normalize_exe_casing(path: str | None) -> str | None:
    """On Windows, return *path* with its TRUE on-disk casing (via realpath).

    Some Windows multiplexer launchers derive which tool to run from their own
    ``argv[0]`` basename, CASE-SENSITIVELY. But ``shutil.which`` builds the
    resolved name's extension from ``PATHEXT``, which may list ``.EXE`` upper-
    case — so it can return ``...\\kiro-cli.EXE`` even though the file on disk
    is ``kiro-cli.exe``. Spawned under the wrong casing, such a launcher can fail
    to dispatch and exit immediately, breaking the ACP pipe. ``os.path.realpath``
    restores the true directory-entry casing. No-op on POSIX (case-sensitive FS;
    realpath only follows symlinks). Returns None unchanged.
    """
    if path is None or not platform_compat.IS_WINDOWS:
        return path
    try:
        return os.path.realpath(path)
    except OSError:
        return path


def _absolute_exe(path: str) -> str:
    """*path* with its true casing, made absolute against the gateway's directory: a cached
    relative name would name another file to a child started elsewhere."""
    return str(Path(_normalize_exe_casing(path) or path).absolute())


def _mise_node_installs_dir() -> Path:
    """Canonical path to mise's Node installs directory.

    The data root comes from :func:`kiro_crew.env.mise_data_dir` so that
    ``MISE_DATA_DIR`` and ``XDG_DATA_HOME`` are honoured — the previous
    hardcoded ``~/.local/share/mise`` silently missed installs on any host
    with a relocated mise data dir, while the env helper already resolved the
    same root correctly for the build toolchain.
    """
    return Path(mise_data_dir(str(Path.home()))) / "installs" / "node"


def _mise_node_installs_dirs() -> tuple[Path, ...]:
    """Every mise Node installs dir, :func:`_mise_node_installs_dir` first.

    The others come from :func:`kiro_crew.env.mise_data_dirs`: on Windows without
    ``MISE_DATA_DIR`` / ``XDG_DATA_HOME``, the folder mise used there before
    ``%LOCALAPPDATA%\\mise``.
    """
    older = mise_data_dirs(str(Path.home()))[1:]
    return (_mise_node_installs_dir(), *(Path(d) / "installs" / "node" for d in older))


def _resolve_node_for_script(script_path: str) -> str | None:
    """Derive the correct node binary for a script installed under mise.

    If *script_path* lives under one of mise's Node installs dirs (see
    :func:`_mise_node_installs_dirs` — honours ``MISE_DATA_DIR`` /
    ``XDG_DATA_HOME``), return the co-located ``bin/node``, or on Windows the
    version folder's own ``node.exe``.  This avoids reliance on shim
    resolution which requires mise global config and a cooperative cwd.

    On Windows a file there with a runnable suffix (a ``.cmd`` launcher, say;
    see ``platform_compat.is_executable_file``) gets ``None``: node cannot run it.

    Resolves both $HOME and the script path to real paths to handle
    a home directory reached through a symlink (a home under a mounted volume).
    """
    resolved = Path(script_path).resolve()
    for installs in _mise_node_installs_dirs():
        mise_installs = installs.resolve()
        try:
            version_dir = mise_installs / resolved.relative_to(mise_installs).parts[0]
            break
        except (ValueError, IndexError):
            continue
    else:
        return None
    if platform_compat.IS_WINDOWS:
        if platform_compat.is_executable_file(resolved, platform_name="win32"):
            return None
        node_exe = version_dir / "node.exe"
        if platform_compat.is_executable_file(node_exe, platform_name="win32"):
            return str(node_exe)
        return None
    node_bin = version_dir / "bin" / "node"
    if platform_compat.is_executable_file(node_bin):
        return str(node_bin)
    return None


def _npm_windows_shim_argv(
    shim: str, bin_name: str, package_entry: Path, search_path: str, *, node_name: str
) -> list[str] | None:
    """The argv that runs what an npm Windows ``.cmd`` shim launches, without the shim.

    ``None`` off Windows and when *shim* is not a ``.cmd``/``.bat`` npm wrote for
    *bin_name* (:func:`_npm_windows_shim_target`). Otherwise a ``.exe`` target runs as
    it is, and a script target runs under the ``node.exe`` beside the shim, as the
    shim itself would pick, else the *node_name* Crew's own PATH lookup finds
    (*search_path*), made absolute; ``[]`` when there is none. ``self_served_command``
    asks for ``node.exe``, never a ``node.cmd``; the Node-adapter ladder asks for
    ``node``. Every path returned is absolute. Blocking (stats files).
    """
    if not platform_compat.IS_WINDOWS or Path(shim).suffix.casefold() not in (".cmd", ".bat"):
        return None
    target = _npm_windows_shim_target(shim, bin_name, package_entry)
    if target is None:
        return None
    resolved = str(Path(target).resolve())
    if Path(resolved).suffix.casefold() == ".exe":
        return [resolved]
    beside = Path(shim).parent / "node.exe"
    node = str(beside) if beside.is_file() else shutil.which(node_name, path=search_path)
    return [os.path.abspath(node), resolved] if node else []


class AcpNodeMissing(AcpError):  # noqa: N818
    """An npm-installed harness's entry is a Node script and no node.exe was found.

    Non-retryable: a respawn finds the same missing Node, so ``ensure_ready`` refuses
    once. ``transient`` is fixed False, and the message is Crew's own wording.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False, user_worded=True)


def self_served_command(backend: str, binary: str, extra_env: Mapping[str, str]) -> list[str]:
    """The argv prefix that runs *backend*'s resolved *binary* without its npm ``.cmd`` shim.

    On Windows ``npm i -g`` installs the harness as a ``.cmd`` shim, and
    ``CreateProcess`` starts a ``.cmd`` through ``cmd.exe``. ``cmd.exe`` cannot keep a
    UNC working directory: it runs in ``%SystemRoot%`` instead, so a config read-back
    started there resolves no project layer for a mapped-drive project. For a row with
    ``npm_bin_entries``, such a shim becomes the file it launches
    (:func:`_npm_windows_shim_argv`).

    ``[binary]`` off Windows and for anything that is not such a shim. A script entry
    with no node.exe found raises :class:`AcpNodeMissing` instead of starting the shim. The
    node.exe lookup searches the ``PATH`` the session overlay *extra_env* sets, else the
    gateway's. Blocking (stats files); callers run it off the loop.
    """
    # Function-local: this module binds no ``augmented_path`` of its own, so the
    # ladders' reads of the client's one stay the only ones.
    from kiro_crew.env import augmented_path

    launch = launch_for(backend)
    search_path = augmented_path(extra_env.get("PATH", os.environ.get("PATH", "")))
    for entry in launch.npm_bin_entries:
        argv = _npm_windows_shim_argv(
            binary, launch.binary, Path(entry), search_path, node_name="node.exe"
        )
        if argv == []:
            # The chat gets the remedy; the paths, which can name the user, go to the log.
            logger.warning(
                "%s at %s runs a Node script, but no node.exe was found (%s)",
                launch.binary,
                binary,
                describe_search_path(search_path),
            )
            raise AcpNodeMissing(
                f"{launch.binary} needs Node.js, but no node.exe was found. Install "
                "Node.js, then start a new chat."
            )
        if argv is not None:
            return argv
    return [binary]


#: Sentinel for "not yet resolved": every host's cached resolution starts here, and the
#: install probe compares a cache against this one object by identity.
_UNRESOLVED: object = object()


def _vendored_acp_roots(pkg_dir: Path | None = None) -> list[Path]:
    """Directories that may contain a project-local ``node_modules`` copy of a
    Node ACP adapter.

    Harness-neutral: the roots are plain ``node_modules`` directories, and each
    adapter resolver joins its own package path onto them, so this is shared by
    the claude and codex resolvers rather than duplicated per harness.

    A project-local install (``npm i @agentclientprotocol/<adapter>`` in the
    repo, or a copy bundled next to the installed package) lets the gateway run
    without a global npm install — useful in non-login launchd/systemd contexts
    with a minimal PATH.  Resolution still falls back to global / PATH installs
    in each ``_resolve_*_acp_bin``; these roots are just preferred.

    *pkg_dir* (the installed ``kiro_crew`` package directory) defaults to this
    module's location; it is a parameter so tests can inject a fake layout.
    """
    roots: list[Path] = []

    # 1. Bundled alongside the installed package (optional vendored copy).
    if pkg_dir is None:
        pkg_dir = Path(__file__).resolve().parent.parent  # .../kiro_crew
    roots.append(pkg_dir / "_vendor" / "node_modules")

    # 2. Explicit project dir (KIROCREW_PROJECT_DIR points at the repo root):
    #    its ``node_modules`` from a local ``npm install``.
    proj = os.environ.get("KIROCREW_PROJECT_DIR", "")
    if proj:
        roots.append(Path(proj) / "node_modules")

    return roots


def _resolve_node_adapter_argv(
    *,
    bin_name: str,
    override_env: str,
    vendored_entry: Callable[[], str | None],
    package_entry: Path,
) -> tuple[list[str] | None, str]:
    """Find a Node stdio adapter's entry and the PATH searched for it.

    ONE ladder for every adapter published as an npm package -- claude-agent-acp,
    codex-acp and pi-acp today -- so an operator debugging one is debugging all of
    them, and a harness added later is one call with four arguments rather than a
    fourth copy. *package_entry* is the adapter's entry script inside its package
    (``<package>/dist/index.js``). The first item is argv suitable for subprocess use
    (``["node", "script.js"]`` or ``["/path/to/binary"]``), or ``None`` when nothing
    was found; the second is the PATH searched at the last rung. Node is resolved
    explicitly rather than left to a ``#!/usr/bin/env node`` shebang, which fails
    in non-interactive daemon contexts (mise shims need a cwd with ``.mise.toml``
    or a working global config).

    Resolution order:
      1. *override_env* (explicit override; need not be executable -- a
         non-executable script is auto-wrapped with node).
      2. *vendored_entry*: a project-local ``node_modules`` copy (from ``npm
         install`` in the repo, a ``file:`` / ``npm link`` install, or a copy
         bundled next to the package), accepted only when Node could import the
         adapter's dependency from the entry's real path -- no global install
         required, and no ESM import crash after the spawn. A copy that is
         skipped is logged, so the fall-through to a global copy is never silent.
      3. ``mise which <bin_name>`` (respects all mise config).
      4. Direct glob under mise installs (fallback if mise exec fails), the
         highest numbered Node version first.
      5. Augmented PATH (includes mise shims, nvm, fnm, volta, npm -g).

    On Windows a candidate that is the ``.cmd`` shim ``npm i -g`` wrote for the
    adapter is never returned (:func:`_npm_windows_shim_argv`): the argv is the
    script it launches under the ``node.exe`` beside it, as the shim itself would
    pick, else under the ``node`` Crew finds on PATH, made absolute. With no node,
    the candidate is skipped.
    """
    # Read through the client at call time: its unit tests rebind
    # ``kiro_crew.acp.client.subprocess_mod`` under ``_mise_which``, and that rebind has
    # to reach every ladder that asks mise; a rebind of the client's ``augmented_path``
    # has to reach the directory list this ladder searches and reports.
    from kiro_crew.acp.client import _mise_which, augmented_path

    candidates: list[str] = []

    override = os.environ.get(override_env)
    if override and Path(override).is_file():
        candidates.append(override)

    # Project-local node_modules copy. Preferred over PATH-based resolution
    # because it needs no global install and works in non-login gateway
    # contexts (launchd/systemd) with a minimal PATH.
    vendored = vendored_entry()
    if vendored:
        candidates.append(vendored)

    # Preferred: ask mise directly -- respects MISE_DATA_DIR, global config,
    # and .mise.toml regardless of the user's installation layout.
    mise_resolved = _mise_which(bin_name)
    if mise_resolved:
        candidates.append(mise_resolved)

    # Fallback: search mise installs directory directly (handles case where
    # `mise which` fails due to missing global config in daemon context).
    # Highest numbered version first (``env._node_version_key``), an alias
    # folder such as ``lts-iron`` below every numbered one; one per installs dir.
    for mise_installs in _mise_node_installs_dirs():
        if not mise_installs.is_dir():
            continue
        for bin_path in sorted(
            mise_installs.glob("*/bin/" + bin_name),
            key=lambda p: _node_version_key(p.parent.parent.name),
            reverse=True,
        ):
            if bin_path.is_file():
                candidates.append(str(bin_path))
                break

    # Also search augmented PATH (includes mise shims) as fallback.
    # Covers nvm, fnm, volta, and plain `npm i -g` installations.
    search_path = augmented_path(os.environ.get("PATH", ""))
    on_path = shutil.which(bin_name, path=search_path)
    if on_path:
        candidates.append(on_path)

    for script in candidates:
        shim_argv = _npm_windows_shim_argv(
            script, bin_name, package_entry, search_path, node_name="node"
        )
        if shim_argv is not None:
            if shim_argv:
                return shim_argv, search_path
            continue
        resolved = str(Path(script).resolve())
        node = _resolve_node_for_script(resolved)
        if node:
            return [node, resolved], search_path
        # Directly runnable (a real executable on POSIX; a .exe/.cmd/etc. on
        # Windows)? Run it as-is. A bare .js is NOT directly runnable on Windows
        # (is_executable_file excludes it), so it correctly falls through to be
        # wrapped with node below -- matching the POSIX no-x-bit behavior.
        # Casing-normalize (Windows): a `which`-resolved .EXE must reach a
        # launcher-style shim with its true on-disk name (see _normalize_exe_casing).
        if platform_compat.is_executable_file(script):
            return [_absolute_exe(script)], search_path
        node_on_path = shutil.which("node", path=search_path)
        if node_on_path:
            return [str(Path(node_on_path).absolute()), resolved], search_path

    return None, search_path


def _node_module_search_dirs(start: Path) -> Iterator[Path]:
    """The ``node_modules`` directories Node searches for a bare import from *start*.

    Node's ``NODE_MODULES_PATHS``: every ancestor of *start* (itself included)
    contributes ``<ancestor>/node_modules``, except an ancestor that IS a
    ``node_modules`` directory, from the innermost outward to the filesystem root.
    *start* must already be a REAL path: Node resolves a module's symlinks before
    looking for that module's imports (``--preserve-symlinks`` is off by default),
    which is why a ``file:`` / ``npm link`` install finds its dependencies beside
    the link TARGET rather than at the hoisted root it is linked from.
    """
    for ancestor in (start, *start.parents):
        if ancestor.name == "node_modules":
            continue
        yield ancestor / "node_modules"


def _vendored_adapter_entry(
    pkg_entry: Path, dep_marker: Path, pkg_dir: Path | None = None
) -> str | None:
    """The first project-local copy of a Node ACP adapter that Node itself could run.

    ONE check for the three adapter resolvers (claude-agent-acp, codex-acp,
    pi-acp): each joins its own package entry and dependency marker onto the
    shared roots (:func:`_vendored_acp_roots`), so there is no per-harness copy of
    the completeness rule to drift. The helper is harness-neutral and adds nothing
    to the Kiro path (H13).

    A copy is accepted when its dependency marker is reachable the way Node
    resolves a bare import from the ENTRY'S REAL PATH -- some ``node_modules`` on
    the walk up from where the entry script really lives holds it. An ordinary
    ``npm install`` satisfies that at the hoisted root; a ``file:`` / ``npm link``
    install is a symlink that hoists nothing and satisfies it under the link
    target's own ``node_modules``, which a check pinned to the hoisted root alone
    cannot see. An entry whose dependency is reachable nowhere would die at ESM
    import -- after the spawn -- so it is refused, and the refusal is logged: a
    silent fall-through to a global copy on PATH is how a locally patched adapter
    runs as the unpatched global build with nothing to say so.
    """
    for root in _vendored_acp_roots(pkg_dir):
        entry = root / pkg_entry
        if not entry.is_file():
            continue
        real_entry = Path(os.path.realpath(entry))
        for node_modules in _node_module_search_dirs(real_entry.parent):
            if (node_modules / dep_marker).is_dir():
                return str(entry)
        logger.warning(
            "Skipping project-local ACP adapter %s: %s is not importable from its real "
            "location %s (no node_modules on the walk up from there holds it); the next "
            "candidate on the ladder that resolves, if any, is used instead. For a file: "
            "or npm link install, run npm install inside the linked checkout.",
            entry,
            dep_marker.as_posix(),
            real_entry.parent,
        )
    return None


def _volta_package_manifests(shim: str, package: str) -> list[Path]:
    """Where *package*'s ``package.json`` sits when *shim* is a Volta shim for it.

    Volta keeps its shims in its own ``bin`` folder and installs a global package
    into an npm prefix beside it, ``tools/image/packages/<package>``, in npm's
    Windows (``node_modules``) or POSIX (``lib/node_modules``) layout. Taken from
    the shim's own folder, unresolved: a POSIX shim links to Volta's ``volta-shim``,
    which need not live in the Volta home. Empty when *shim* is not in a ``bin``
    folder. Pure (no file is read).
    """
    shims = Path(shim).parent
    if shims.name != "bin":
        return []
    image = shims.parent / "tools" / "image" / "packages" / package
    return [
        image / "node_modules" / package / "package.json",
        image / "lib" / "node_modules" / package / "package.json",
    ]


def _node_adapter_manifest_version(argv: list[str], package: str) -> str:
    """The ``version`` in the npm manifest of *package* that *argv* runs, or ``""``.

    One reader for the Node adapters whose version is read off disk, never by
    running the adapter, which enters stdio-server mode on any argv. Each argv
    element that is a file is followed to its real path. The manifest is looked for
    in a Windows ``.cmd`` shim's ``node_modules`` (the npm prefix, or beside the
    package from ``node_modules/.bin``), in the Volta package image when the last
    element (the adapter's entry) is a Volta shim, and in the four directories above
    the element. Only a manifest named *package* counts, so a wrapper script or an
    override that names some other file answers ``""``. Blocking (small file reads).
    """
    for element in argv:
        try:
            here = Path(os.path.realpath(element))
        except (OSError, ValueError):
            continue
        if not here.is_file():
            continue
        shim_roots = [here.parent / "node_modules"]
        if here.parent.name == ".bin":
            shim_roots.append(here.parent.parent)
        candidates = [root / package / "package.json" for root in shim_roots]
        # Not for a ``node`` before the entry: a Volta ``node`` shim sits in Volta's
        # ``bin`` too, and that image can hold a copy other than the entry argv runs.
        if element == argv[-1]:
            candidates += _volta_package_manifests(element, package)
        candidates += [d / "package.json" for d in list(here.parents)[:4]]
        for manifest in candidates:
            try:
                if manifest.stat().st_size > 1 << 20:
                    continue
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError):
                continue
            if isinstance(data, dict) and data.get("name") == package:
                version = data.get("version")
                return version.strip() if isinstance(version, str) else ""
    return ""


# ── The per-gateway resolution caches' generation fence, and the self-served ladder ──


#: Resolved binary per self-served harness, keyed by backend id. ONE mapping rather
#: than one module global each: the resolution is the same three rungs for every
#: member, so a per-harness global would be three copies of one cache. Read and
#: written only through :func:`_resolve_self_served_bin` and the driver's
#: cached-negative seam, which is why an absent key means "not looked at yet" and a
#: ``(None, path)`` value means "looked, and it is not here".
_self_served_bin_caches: dict[str, tuple[str | None, str]] = {}


#: Per-backend resolution generation, bumped by every deliberate cache clear.
#:
#: The caches above are all written AFTER an ``await``: a site checks the sentinel,
#: offloads the resolve, and only then assigns. So a resolution that began before an
#: operator installed a component can complete after a re-check cleared the cache, and
#: its assignment would stamp that stale miss back over the cleared sentinel -- the
#: panel having already reported the harness ready, and the next spawn failing on the
#: revived miss.
#:
#: A resolution captures the generation before it awaits and publishes only if the
#: generation is still current. Keyed by BACKEND rather than by cache name because a
#: clear is per harness and pi keeps two caches under one id, so one bump has to fence
#: both.
_resolution_generation: dict[str, int] = {}  # process-cache-ok: a fence; a clear revives old ones


def _resolution_epoch(backend: str) -> int:
    """The generation a resolution should capture before it awaits."""
    return _resolution_generation.get(backend, 0)


def bump_resolution_generation(backend: str) -> None:
    """Invalidate every resolution currently in flight for *backend*.

    Called by ``agent_sdk.drivers.acp.forget_cached_resolution`` alongside the sentinel
    reset. The sentinel is what makes the NEXT spawn resolve; this is what stops an
    OLDER one from publishing over it.
    """
    _resolution_generation[backend] = _resolution_generation.get(backend, 0) + 1


def resolution_gone(cached: object) -> bool:
    """Whether a cached ``(found, searched)`` names a file that does not exist.

    *found* is a path or an argv. A harness moved while the gateway runs leaves its old
    path cached, so a spawn asks this and resolves again. It keeps the old answer when
    that finds nothing: a miss published over it would outlive a reinstall. A cached
    miss is not "gone". Blocking (stats files).
    """
    found = cached[0] if isinstance(cached, tuple) and cached else None
    paths = [found] if isinstance(found, str) else found if isinstance(found, list) else []
    return any(not os.path.isfile(p) for p in paths)


def _resolve_self_served_bin(backend: str) -> tuple[str | None, str]:
    """Find *backend*'s own executable and the PATH searched for it.

    Three rungs, the plain-binary ladder: explicit override, then mise, then the
    augmented PATH with the record's ``install_dirs`` behind it, so an install made
    while the gateway runs resolves on the next probe. On Windows a record that
    installs with ``npm i -g`` also has npm's default global folder (``%APPDATA%\\npm``)
    behind those, for the same reason: npm puts it on PATH for new shells only, and
    the gateway's PATH is the one it started with. No ``node_modules`` rung and no
    node resolution, because every harness this serves is a binary that speaks ACP
    itself rather than a Node entry script -- which is exactly what membership in
    ``ACP_BACKEND_LAUNCH`` asserts. The one exception is after this ladder: on Windows
    an npm ``.cmd`` shim it finds may be started as the file it launches, a Node
    script among them (:func:`self_served_command`).

    The binary name and the override variable come from that record, so a harness is
    resolved by its row rather than by a function of its own.

    Returns ``(None, search_path)`` when it is absent, so the caller reports what was
    searched rather than raising from inside the resolver.
    """
    # Read through the client at call time: its unit tests rebind
    # ``kiro_crew.acp.client.subprocess_mod`` under ``_mise_which``, and that rebind has
    # to reach every ladder that asks mise; a rebind of the client's ``augmented_path``
    # has to reach the directory list this ladder searches and reports.
    from kiro_crew import env_node_windows
    from kiro_crew.acp.client import _mise_which, augmented_path

    launch = launch_for(backend)
    home = os.path.expanduser("~")
    # Absolute-only, so a home that does not expand adds no cwd-relative entry.
    install_dirs = [
        _validated_bin_dir(os.path.normpath(d.format(home=home))) for d in launch.install_dirs
    ]
    # Empty off Windows; each entry passes the same absolute, no-separator, no-NUL
    # test as ``_validated_bin_dir``.
    npm_dirs = env_node_windows.npm_global_dirs(home) if launch.installs_with_npm_global else []
    search_path = os.pathsep.join(
        p for p in (augmented_path(os.environ.get("PATH", "")), *install_dirs, *npm_dirs) if p
    )

    override = os.environ.get(launch.bin_env_var)
    if override and platform_compat.is_executable_file(override):
        return _absolute_exe(override), search_path

    mise_resolved = _mise_which(launch.binary)
    if mise_resolved:
        return mise_resolved, search_path

    on_path = shutil.which(launch.binary, path=search_path)
    if on_path:
        return _absolute_exe(on_path), search_path

    return None, search_path


# ── The enforced-host credential-mask preflight ──


# The enforced-adapter preflight (sandbox-backend probe + credential-mask
# resolution) is blocking filesystem work run off the loop; this bounds the
# wait for it. Sized for a cold sandbox probe (its own subprocess budget is
# 20 s) plus canonical resolution of the home and override roots on a slow
# disk, with headroom. On expiry the adapter is REFUSED, never started with
# its mask missing.
_SANDBOX_PREFLIGHT_TIMEOUT = 60.0


def _sandbox_preflight(backend: str, mode: str) -> tuple[str, ...]:
    """Refuse an unmasked enforced adapter, then resolve its credential mask.

    One function so the caller pays ONE ``asyncio.to_thread`` hop for both steps:
    ``enforce_sandbox_floor`` probes for a sandbox backend and
    ``adapter_hidden_credential_dirs`` resolves the home and every env-override root,
    and both are blocking filesystem work that must not run on the event loop.

    Raises :class:`AcpToolGateUnroutable` when this session would spawn the adapter
    with its mask dropped; returns the mask otherwise (empty for a harness this core
    does not enforce, so their spawn arguments stay byte-identical).
    """
    try:
        acp_tool_gate.enforce_sandbox_floor(backend, mode)
        return acp_tool_gate.adapter_hidden_credential_dirs(backend)
    except acp_tool_gate.ToolGateUnroutable as exc:
        # Translate at the boundary, exactly as the session-routing path does.
        # ``acp_tool_gate`` is a LEAF that cannot import this module, so its
        # ToolGateUnroutable is a plain ``Exception``: it is neither an
        # ``AcpError`` (so the transport ladder in ``ensure_ready`` cannot see
        # it) nor the ``AcpToolGateUnroutable`` the dedicated non-retrying
        # handler names (an unrelated class). Raised raw, a sandbox-floor
        # refusal therefore escaped ``ensure_ready`` uncaught and skipped the
        # cleanup every other refusal path runs. ``from None`` because the
        # wrapper carries the whole actionable message already.
        raise AcpToolGateUnroutable(str(exc)) from None


async def _run_preflight_bounded(
    preflight: Callable[[str, str], tuple[str, ...]], backend: str, mode: str
) -> tuple[str, ...]:
    """Run *preflight* off the loop and give up after ``_SANDBOX_PREFLIGHT_TIMEOUT``.

    The mask half of the preflight canonicalizes the home and every override root
    on disk, and on a stalled mount that wait has no natural end: nothing else on
    the spawn path bounds it (``ensure_ready`` times the ACP handshake, which comes
    AFTER the spawn), so without this the only backstop was the subagent startup
    watchdog. Expiry raises :class:`AcpError`, the retryable kind: a stall is a
    transient fact about the disk, not a configuration fact like
    :class:`AcpToolGateUnroutable`, so the one retry ``ensure_ready`` grants is
    the right shape. The adapter is never started without its mask.

    Takes the preflight as a parameter so the deadline is testable without a
    spawn; each enforced host's adapter passes :func:`_sandbox_preflight`.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(preflight, backend, mode), timeout=_SANDBOX_PREFLIGHT_TIMEOUT
        )
    except asyncio.TimeoutError:
        raise AcpError(
            f"Could not start the {backend} adapter: computing its sandbox credential "
            "mask needs the home and credential roots resolved on disk, and that did "
            f"not finish within {_SANDBOX_PREFLIGHT_TIMEOUT:.0f} s (a stalled or very "
            "slow filesystem). The adapter is not started without its mask; retry "
            "once the disk responds."
        ) from None


# ── The Windows harness mask ──


def _windows_mask_argv(
    backend: str,
    argv: list[str],
    mode: str,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
    write: tuple[str, ...],
    grant: tuple[str, ...],
    project: str,
) -> tuple[list[str], str | None] | None:
    """The Windows-mask launcher argv for one child of *backend*, or ``None``.

    ``None`` whenever the Windows harness mask is not what masks this harness here
    (``tool_gate.windows_mask_state``): off Windows, an unlisted harness, or a host
    where a sandbox backend applies the mask itself. Blocking.
    """
    from kiro_crew import sandbox_windows
    from kiro_crew.agent_sdk import tool_gate

    state = tool_gate.windows_mask_state(backend, mode)
    if state is None:
        return None
    own_spellings: tuple = ()
    if backend in tool_gate.WINDOWS_MASK_HIDDEN_OWN_LEAVES:
        from kiro_crew.security import sandbox_credential_targets

        own = tool_gate.ADAPTER_OWN_CREDENTIAL_LEAVES.get(backend, ())
        floor = set(sandbox_credential_targets())
        own_spellings = tuple(sorted(floor - set(sandbox_credential_targets(own))))
    goose_root = os.environ.get("GOOSE_PATH_ROOT", "")
    goose_key = (
        (os.path.join(goose_root, "config", "secrets.yaml"),) if os.path.isabs(goose_root) else ()
    )
    return sandbox_windows.mask_argv(
        argv,
        mode=mode,
        hidden=(*tool_gate.windows_mask_hidden(hidden), *own_spellings, *goose_key),
        expose=tool_gate.windows_mask_expose_files(backend, hidden, expose),
        state=state,
        other_state=tool_gate.windows_mask_other_state(backend),
        write=write,
        grant=grant,
        project=project,
    )


async def wrap_harness_child(
    wrap: Callable[..., Awaitable[tuple[list[str], str | None]]],
    backend: str,
    argv: list[str],
    *,
    mode: str,
    write: tuple[str, ...] = (),
    grant: tuple[str, ...] = (),
    project: str = "",
    **options: Any,
) -> tuple[list[str], str | None]:
    """Wrap one child of a harness the Windows harness mask covers.

    Called by that harness's own adapter for every child it starts: the session host
    (:func:`wrap_harness_session`, its ``SpawnPlan.wrap_child``), and the version and
    read-back children it starts before it. On native Windows the child is started
    through the mask's launcher (``sandbox_windows.mask_argv``), with *write* and
    *grant* naming the session's own folders and *project* the folder it works in.
    Everywhere else this is exactly ``wrap(argv, mode=mode, **options)``.

    One function decides, so an adapter cannot mask its session and leave the child
    it starts first unmasked. A caller that hands over no hidden path does not reach
    the plain wrap either: the launcher refuses a plan that hides nothing. No other
    host's spawn comes through here.
    """
    hidden = tuple(options.get("extra_hidden_dirs", ()))
    if platform_compat.IS_WINDOWS:

        def prepare() -> tuple[list[str], dict[str, str], str | None]:
            masked = _windows_mask_argv(
                backend,
                list(argv),
                mode,
                hidden,
                tuple(options.get("extra_expose_files", ())),
                write,
                grant,
                project,
            )
            return ([], {}, None) if masked is None else (masked[0], {}, masked[1])

        # Shielded: the worker writes the plan, and a plan left behind by a cancelled
        # start would keep its exposed files readable to every other masked harness.
        masked_argv, _env, plan = await shielded_prepare_off_loop(prepare)
        if plan is not None:
            return masked_argv, plan
    return await wrap(argv, mode=mode, **options)


def wrap_harness_session(
    backend: str,
    wrap: Callable[..., Awaitable[tuple[list[str], str | None]]],
    argv: list[str],
    *,
    mode: str,
    **options: Any,
) -> Awaitable[tuple[list[str], str | None]]:
    """The session child of *backend*, through :func:`wrap_harness_child`.

    An adapter the Windows harness mask covers hands this over, bound to its backend,
    as its ``SpawnPlan.wrap_child``. The folders the launcher labels are read off what
    the launch tail hands every wrap: the session's own folder, and the scratch
    windows made for this process.
    """
    project = str(options.get("project_folder") or "")
    scratch = tuple(options.get("extra_private_dirs", ()))
    return wrap_harness_child(
        wrap,
        backend,
        argv,
        mode=mode,
        # A Low-integrity child writes only where a folder is labelled for it. The
        # scratch windows are folders Kiro Crew made, which an elevated gateway
        # creates for administrators only.
        write=tuple(p for p in (project, *scratch) if p),
        grant=scratch,
        project=project,
        **options,
    )


def _wrap_as_is(
    wrap: Callable[..., Awaitable[tuple[list[str], str | None]]], argv: list[str], **options: Any
) -> Awaitable[tuple[list[str], str | None]]:
    return wrap(argv, **options)


# ── A host's read-back child ──


def _unlink_readback_launcher(path: str) -> None:
    """Remove a sandbox launcher artifact whose child has already exited."""
    try:
        os.remove(path)
    except OSError:
        pass


#: How much of a refused read-back child's stderr is examined at all.
#: A harness is free to write a screenful of banner, or a hundred megabytes, and
#: this only ever needs the tail, where a launcher puts its verdict. Bounding the
#: scan bounds the matching work; nothing outside the window is read.
_READBACK_STDERR_SCAN_CHARS = 3200


#: How many recognised fault shapes one refusal reports, most specific first.
#: A shebang fault spells two at once (``bad interpreter: No such file or
#: directory``) and both halves are worth having; past that a refusal is being
#: padded rather than explained.
_READBACK_FAULT_MAX_SHAPES = 2


#: The CLOSED vocabulary of exec-failure shapes a refused read-back can report.
#:
#: Each entry pairs a pattern matched against the child's stderr with the phrase
#: THIS MODULE publishes when it matches, so published text is always a literal
#: written here and never a byte the child wrote. That is the point rather than a
#: side effect. The child is a foreign harness binary and its stderr can hold
#: whatever the operator's environment put in front of it, a credential included;
#: any scheme that ECHOES those bytes has to prove no credential survives, which
#: means proving a negative about arbitrary bytes against redactor patterns that
#: need contiguity and label anchors. One inserted byte -- a line wrap, an SGR
#: colour code -- breaks the anchor while leaving every character of the secret
#: sitting in the text. With an SGR colour code inside a ``glpat-`` token body, 530
#: of 700 splices leave the whole token readable that way: rejoining the run
#: destroys the ``-`` the pattern anchors on, and not rejoining leaves the ``[31m``
#: residue inside it. Reporting a MATCH removes the question instead of answering
#: it -- there is no path from a child byte to published text, so there is nothing
#: left to prove about the bytes.
#:
#: Covers what BOTH read-backs hit, which is why it reaches past exec failures: the
#: pi read-back's launcher refuses an exec, while the opencode read-back parses a
#: config document and can reject the flags it was handed. A shape neither of them
#: produces is not worth carrying.
#:
#: Ordered most specific first, because the shapes overlap: a shebang fault reads
#: ``bad interpreter: No such file or directory``, where the interpreter is the
#: cause and the missing file only its symptom.
#:
#: What this deliberately drops is the DETAIL inside a recognised message -- which
#: line of the config failed to parse, which path the OS refused. A capture would
#: put child bytes back in the output and reopen the whole question for the sake of
#: a number the harness repeats the moment the operator runs it themselves.
#:
#: Case-insensitive, and matched as substrings rather than whole lines, because the
#: launcher's wording differs by platform -- ``/bin/sh``, ``dyld``, ``cmd.exe`` and
#: Node each frame these differently -- while the fault underneath does not.
_READBACK_FAULT_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"bad interpreter", re.IGNORECASE),
        "its shebang interpreter could not be run",
    ),
    (
        re.compile(
            r"bad CPU type|Exec format error|ENOEXEC|cannot execute binary file",
            re.IGNORECASE,
        ),
        "it is built for a different CPU or executable format",
    ),
    (
        re.compile(r"code ?signature|Killed: ?9", re.IGNORECASE),
        "the OS killed it over its code signature",
    ),
    (
        re.compile(r"Library not loaded|image not found|shared object file", re.IGNORECASE),
        "a shared library it needs is missing",
    ),
    (
        re.compile(r"unknown (?:flag|option|argument)|unrecognized (?:option|argument)", re.I),
        "the gateway passed it a flag this harness version does not accept",
    ),
    (
        re.compile(
            r"cannot parse|parse error|syntax ?error|unexpected token|unexpected end of"
            r"|invalid JSON|JSONDecodeError|YAMLException",
            re.IGNORECASE,
        ),
        "its configuration could not be parsed",
    ),
    (
        re.compile(r"Operation not permitted|EPERM", re.IGNORECASE),
        "the OS denied the operation, as a sandbox, quarantine or privacy policy does",
    ),
    (
        re.compile(r"Permission denied|EACCES", re.IGNORECASE),
        "the OS refused to execute it",
    ),
    (
        re.compile(r"Text file busy", re.IGNORECASE),
        "the file was still being written",
    ),
    (
        re.compile(r"Is a directory", re.IGNORECASE),
        "the path is a directory, not a program",
    ),
    (
        re.compile(r"Too many levels of symbolic links", re.IGNORECASE),
        "its path loops through symlinks",
    ),
    (
        re.compile(r"No such file or directory|ENOENT|not found", re.IGNORECASE),
        "the path does not exist",
    ),
)


def _readback_stderr_diagnosis(stderr: object) -> str:
    """What a refused read-back child's stderr says went wrong, in this module's words.

    A gate read-back that fails reports its child's exit code, and that code alone
    names a verdict without a cause: on the pi read-back the launcher is ``/bin/sh``
    exec'ing the resolved harness binary, so ``exit 126`` is the shell refusing the
    exec, and an exec the OS denied (``Permission denied``), a shebang it cannot
    resolve (``bad interpreter``) and a binary built for another architecture
    (``Bad CPU type in executable``) are three different faults with three different
    fixes. Only the child knows which one happened, so the refusal that reaches the
    operator carries it.

    What the refusal does NOT carry is the child's own bytes. The stderr is matched
    against :data:`_READBACK_FAULT_SHAPES` and the phrase written there for the
    matching shape is what gets published, so the output is drawn from a closed
    vocabulary defined in this module. Nothing has to be proved about the child's
    bytes because none of them are published -- see that constant for the measured
    reason echoing the bytes cannot offer the same guarantee.

    An unrecognised stderr answers ``""``, and the caller then reports the bare exit
    code with no diagnosis. The caller still separates that from a SILENT child, so
    "said something we do not recognise" and "said nothing at all" stay different
    answers to the operator.

    Non-strings and blank stderr answer ``""``.
    """
    if not isinstance(stderr, str) or not stderr:
        return ""
    window = stderr[-_READBACK_STDERR_SCAN_CHARS:]
    matched: list[str] = []
    for pattern, phrase in _READBACK_FAULT_SHAPES:
        if pattern.search(window) and phrase not in matched:
            matched.append(phrase)
            if len(matched) == _READBACK_FAULT_MAX_SHAPES:
                break
    return "; ".join(matched)


def _readback_detail_with_diagnosis(detail: str, stderr: object) -> str:
    """*detail* plus what the child said about its own failure, when that is known.

    Three outcomes, and the operator needs them apart. A recognised fault appends
    the vocabulary phrase. Stderr holding something unrecognised says so without
    quoting it, because "the harness explained itself and we could not read the
    explanation" points at this vocabulary needing a shape, while a SILENT child
    points at the harness. Nothing on stderr leaves *detail* alone.
    """
    diagnosis = _readback_stderr_diagnosis(stderr)
    if diagnosis:
        return f"{detail}: {diagnosis}"
    if isinstance(stderr, str) and stderr.strip():
        return f"{detail}, and its stderr holds no message this gateway recognises"
    return detail


async def resolve_self_served_launch(backend: str) -> tuple[str, list[str], str, str]:
    """The binary, argv, spawn label and stderr label for a self-served harness.

    ONE resolution for every member of ``ACP_BACKEND_LAUNCH``, because for those
    harnesses all four answers are values their row already holds: the binary that
    serves ACP, the args that follow it, and the two labels derived from the same
    pair. A harness whose argv needs a decision is not a member and does not call
    this.

    Off-loop, like the per-harness resolutions it replaces: the ladder reads the
    environment and stats candidate paths. Cached per backend until the cached file
    is gone (:func:`resolution_gone`) or OpenCode's version is refused. A cached miss
    stays for the gateway's life, which is what the install probe's ``restart_required``
    answer reports on.

    Kiro-cli does not reach here and neither do the three Node adapters, so this
    adds no step and no conditional to their construction paths (harness-parity
    H13).
    """
    launch = launch_for(backend)
    cached = _self_served_bin_caches.get(backend)
    if cached is not None and not await asyncio.to_thread(resolution_gone, cached):
        binary, search_path = cached
    else:
        epoch = _resolution_epoch(backend)
        resolved = await asyncio.to_thread(_resolve_self_served_bin, backend)
        # Publish only under the generation this resolve started in. A clear that
        # landed while it ran means the answer predates an install, so writing it
        # would undo the clear -- see ``_resolution_generation``. This session still
        # uses its own answer: it began before the install and that verdict is
        # honest for itself. Reading the local rather than re-subscripting keeps a
        # concurrent pop from raising ``KeyError`` here.
        if _resolution_epoch(backend) == epoch and (cached is None or resolved[0]):
            _self_served_bin_caches[backend] = resolved
        binary, search_path = resolved
    if not binary:
        raise AcpError(
            f"{launch.binary} not found "
            f"({describe_search_path(search_path)}). Install it with "
            f"'{launch.install_command}', or set {launch.bin_env_var} to the "
            f"executable. {launch.missing_hint}"
        )
    return binary, [binary, *launch.acp_args], launch.spawn_label, launch.binary


# ── The launch tail ──


class LaunchHost(Protocol):
    """The driver state :func:`launch` writes while it runs, and the driver's helpers.

    Both drivers carry these under the same names, and every one of them is read by
    the driver's own teardown and reset paths, so the tail writes them at exactly
    the points the drivers always have: a reset that lands mid-launch finds the
    sandbox launcher and the scratch window it has to reclaim.
    """

    _work_dir: Path
    _scratch_dir: Path | None
    _shared_scratch: Path | None
    _sandbox_cleanup: str | None
    _sandbox_wrapped_by_crew: bool
    _sandbox_hidden_dirs: tuple[str, ...]
    _spawn_write_dirs: tuple[str, ...]
    _spawn_sandbox_tier: str
    _applied_sandbox_tier: str
    _ssh_auth_sock_forwarded: bool
    _child_env_names: frozenset[str]
    _spawn_work_dir: str
    _bound_workspace_fd: int | None

    async def _discard_bound_workspace(self) -> None: ...

    def _discard_sandbox_cleanup(self) -> None: ...

    async def _to_thread_guarding_sandbox(
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> Any: ...


def _hard_limits_on() -> bool:
    """``shared_crew.containment.hard_limits_on``, imported at call time (heavy)."""
    from kiro_crew.shared_crew.containment import hard_limits_on

    return hard_limits_on()


@dataclass(frozen=True)
class LaunchTools:
    """The OS-facing collaborators the tail calls, as one driver's module binds them.

    The production values are the driver module's own names, read when it launches,
    so a patch of ``kiro_crew.acp.client.<name>`` or ``kiro_crew.acp.runtime.<name>``
    reaches the launch that driver starts. A test of :func:`launch` hands in fakes.
    """

    logger: logging.Logger
    platform_compat: ModuleType
    agent_scratch: ModuleType
    apply_pod_bundle_spawn: Callable[..., tuple[list[str], bool]]
    forward_ssh_auth_sock: Callable[[str, tuple[str, ...]], bool]
    wrap_argv_async: Callable[..., Awaitable[tuple[list[str], str | None]]]
    wrap_argv: Callable[..., Any]
    wrapped_by_crew_sandbox: Callable[[Sequence[str]], bool]
    cgroup_scope_argv: Callable[[list[str]], list[str]]
    augmented_path: Callable[[str], str]
    scrub_agent_subprocess_env: Callable[..., dict[str, str]]
    apply_pod_home_remap: Callable[..., dict[str, str]]
    inject_xdist_auto_cap: Callable[[dict[str, str]], Any]
    bind_voice_safe_agent_workspace_async: Callable[[Any], Awaitable[tuple[str, int | None]]]
    create_subprocess_limited: Callable[..., Awaitable[asyncio.subprocess.Process]]
    retrying_spawn_factory: Callable[..., Awaitable[asyncio.subprocess.Process]] | None = None
    #: ``agent.env`` (``acp.agent_env.agent_env_overlay``); blocking, run off-loop.
    agent_env_overlay: Callable[[], dict[str, str]] = field(default=dict)
    #: ``sandbox.ssh_auth_sock_consent_notice``; blocking (tier floor + consent
    #: leaf), run off-loop. Diagnostic only: the forward verdict is
    #: ``forward_ssh_auth_sock``'s, as the sandbox wrap re-judged it.
    ssh_auth_sock_consent_notice: Callable[[str, str, tuple[str, ...]], str] = field(
        default=ssh_auth_sock_consent_notice
    )
    #: ``sandbox.remember_namespace_launcher``; non-blocking ``/proc`` reads, never raises.
    remember_namespace_launcher: Callable[[int, Sequence[str], str | None], None] = field(
        default_factory=lambda: _remember_namespace_launcher
    )
    #: The tier ``wrap_argv`` applies for a mode (``_effective_tier``); blocking
    #: (the governance floor), run off-loop.
    effective_sandbox_tier: Callable[[str], str] = field(default_factory=lambda: _effective_tier)


def _remember_namespace_launcher(
    pid: int, wrapped_argv: Sequence[str], launcher_script: str | None
) -> None:
    from kiro_crew.sandbox import remember_namespace_launcher

    remember_namespace_launcher(pid, wrapped_argv, launcher_script)


def _unscoped(argv: list[str]) -> tuple[list[str], str]:
    return argv, ""


def _no_env_step(env: dict[str, str]) -> None:
    return None


@dataclass(frozen=True)
class LaunchRequest:
    """One launch: the host's plan, the driver's facts, and the driver's own steps.

    The steps are the points where the two drivers genuinely differ, each called
    at one fixed position in the tail so the order of the child's environment is
    the same for every host on a driver:

    * ``env_before_scrub`` -- after the base environment and before the scrub:
      session identity and credential repair on the client, the harness's own
      variables on the runtime. It may hop off the loop, through the guarded hop.
    * ``env_after_scrub`` -- after ``KIROCREW_RUNTIME_PYTHON``.
    * ``env_after_marker`` -- after the orphan-sweep marker: the runtime's spawn
      instance and data home.
    * ``env_after_scratch`` -- after the scratch variables: the runtime's
      private-state directory.
    * ``scope_argv`` -- after the cgroup wrap: the runtime names its scope.
    """

    argv: list[str]
    backend: str
    sandbox_mode: str
    extra_env: Mapping[str, str]
    scratch_label: str
    env_before_scrub: Callable[[dict[str, str], str | None], Awaitable[dict[str, str]]]
    extra_hidden_dirs: tuple[str, ...] = ()
    extra_expose_files: tuple[str, ...] = ()
    #: More windows into the masked scratch root for this process alone: the
    #: runtime's private-state directory.
    extra_private_dirs: tuple[str, ...] = ()
    internal_sandbox: bool = False
    pod_home_remap: bool = False
    #: The session whose conversation working directory, if it has one, is checked
    #: again at the process handoff (``refuse_moved_workspace``).
    workspace_session: str | None = None
    #: The runtime allocates scratch through its guarded hop; the client never has.
    guard_scratch_hops: bool = False
    #: A frozen SSH_AUTH_SOCK-forward request the caller resolved earlier (the
    #: chat-sharing placement keys on it before it spawns). ``None`` means resolve
    #: it here via ``tools.forward_ssh_auth_sock`` like every other launch.
    forward_ssh_auth_sock_override: bool | None = None
    env_after_scrub: Callable[[dict[str, str]], None] = field(default=_no_env_step)
    env_after_marker: Callable[[dict[str, str]], None] = field(default=_no_env_step)
    env_after_scratch: Callable[[dict[str, str]], None] = field(default=_no_env_step)
    scope_argv: Callable[[list[str]], tuple[list[str], str]] = field(default=_unscoped)
    #: How the child's argv reaches the sandbox wrap (``SpawnPlan.wrap_child``). The
    #: default hands the wrap its arguments as they are.
    wrap_child: Callable[..., Awaitable[tuple[list[str], str | None]]] = field(default=_wrap_as_is)
    #: ``agent.env`` as the driver already read it for this spawn, or ``None`` to
    #: read it here. A driver whose harness verifies its config before the spawn
    #: passes the snapshot that verification used, so both see the same values.
    agent_env: Mapping[str, str] | None = None
    #: Who this process is spawned for, as the edition's ``SandboxPolicy.session_masks``
    #: is asked (:func:`resolve_session_masks`). The default names no session.
    identity: SpawnIdentity = field(default_factory=SpawnIdentity)


class SessionMaskRefused(RuntimeError):
    """The edition asked for session masks this spawn cannot honour, so nothing starts."""


def resolve_session_masks(
    identity: SpawnIdentity, mode: str, harness_hidden: tuple[str, ...] = ()
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The edition's ``(hidden_dirs, readonly_dirs)`` for the process spawned for *identity*.

    Blocking: the edition may read the filesystem, and whether the tier applies a mask
    is a backend probe. Fails closed. An edition that raises, or names a hidden path
    that is not absolute or does not exist, refuses the spawn rather than starting it
    with less hidden than it asked for. The edition creates its folders before spawning:
    a Linux bind mask cannot hide a name created later. A non-empty answer on a tier
    that would drop every mask (``off``, or no sandbox backend) is also refused. All
    paths and containment checks use canonical spellings, so symlinked layouts work
    on Seatbelt too. A read-only directory outside the session's hidden ones, or
    overlapping a harness mask, is dropped because it would widen the sandbox, not narrow
    a mask.
    A companion that predates the method has asked for nothing.
    """
    from kiro_crew.platform.context import PlatformCompositionError, current_context
    from kiro_crew.sandbox import credential_mask_applies

    ask = getattr(current_context().sandbox, "session_masks", None)
    if ask is None:
        return (), ()
    try:
        masks = ask(identity)
        hidden_in, readonly_in = tuple(masks.hidden_dirs), tuple(masks.readonly_dirs)
    except PlatformCompositionError:
        raise
    except Exception as exc:
        raise SessionMaskRefused(
            "the sandbox policy could not say what to hide from this session, so it "
            "was not started"
        ) from exc
    if not all(isinstance(p, str) and os.path.isabs(p) for p in hidden_in):
        raise SessionMaskRefused(
            "the sandbox policy named a hidden path for this session that is not "
            "absolute, so it was not started"
        )
    if not all(os.path.lexists(p) for p in hidden_in):
        raise SessionMaskRefused(
            "the sandbox policy named a hidden path for this session that does not "
            "exist, so it was not started; create its folders before spawning"
        )
    hidden = tuple(dict.fromkeys(os.path.realpath(p) for p in hidden_in))
    if not all(os.path.lexists(p) for p in hidden):
        raise SessionMaskRefused(
            "the sandbox policy named a hidden path for this session whose target does "
            "not exist, so it was not started; create its folders before spawning"
        )
    harness_masks = tuple(os.path.realpath(p) for p in harness_hidden)
    readonly = []
    for raw in readonly_in:
        path = (
            os.path.realpath(raw)
            if isinstance(raw, str) and os.path.isabs(raw) and os.path.lexists(raw)
            else ""
        )
        if (
            path
            and os.path.lexists(path)
            and any(path.startswith(h.rstrip(os.sep) + os.sep) for h in hidden)
            and not any(
                path == h
                or path.startswith(h.rstrip(os.sep) + os.sep)
                or h.startswith(path.rstrip(os.sep) + os.sep)
                for h in harness_masks
            )
        ):
            readonly.append(path)
        else:
            logger.warning(
                "not re-exposing %r for this session: it is not an existing directory "
                "inside the session's mask without overlapping a harness mask",
                raw,
            )
    if hidden and not credential_mask_applies(mode):
        raise SessionMaskRefused(
            "this session must run with some folders hidden, but its sandbox cannot hide "
            "them (agent.sandbox is 'off', this host has no sandbox backend, or the "
            "gateway already runs inside a Kiro Crew sandbox), so it was not started"
        )
    return hidden, tuple(dict.fromkeys(readonly))


def refuse_moved_workspace(
    session_key: str | None, work_dir: str | os.PathLike[str] | None = None
) -> None:
    """Refuse a bound session's spawn when its working directory is missing or is
    another folder than the one its turn admitted (``session_mounts.refuse_moved``),
    or when *work_dir*, the directory its process is about to run in, is not that
    working directory. Blocking. Each driver runs it first, before it makes the
    working directory or writes a setting there.
    """
    from kiro_crew import session_mounts

    try:
        session_mounts.refuse_moved(session_key, work_dir)
    except session_mounts.WorkspaceRefused as exc:
        raise SessionMaskRefused(
            f"this conversation's working directory cannot be used ({exc.message}), so it "
            "was not started"
        ) from exc


async def refuse_moved_workspace_on_open(method: str, session_key: str | None) -> None:
    """Run :func:`refuse_moved_workspace` off the event loop when *method* opens a
    session (new, load, resume, fork) for a conversation bound to a working
    directory. Both front ends call it as each request frame goes out, so every
    send of a cwd, a retry or a send after a start-permit wait included, checks the
    folder last.
    """
    from kiro_crew import session_mounts
    from kiro_crew.acp.types import (
        METHOD_SESSION_FORK,
        METHOD_SESSION_LOAD,
        METHOD_SESSION_NEW,
        METHOD_SESSION_RESUME,
    )

    if method not in (
        METHOD_SESSION_NEW,
        METHOD_SESSION_LOAD,
        METHOD_SESSION_RESUME,
        METHOD_SESSION_FORK,
    ):
        return
    if session_mounts.confined(session_key):
        await asyncio.to_thread(refuse_moved_workspace, session_key)


@dataclass(frozen=True)
class LaunchedProcess:
    """A created, still-suspended host process, and what its launch decided."""

    process: asyncio.subprocess.Process
    scope_unit: str = ""


#: Harnesses this process has already named in the ssh-agent consent notice. The
#: notice is a remedy, not an event log: one line per harness per gateway run is
#: enough for an operator to find it, and a respawn loop must not flood the log.
_SSH_AUTH_SOCK_NOTICE_LOGGED: set[str] = set()


async def _note_ssh_auth_sock_withheld(
    host: LaunchHost, tools: LaunchTools, request: LaunchRequest
) -> None:
    """Log, once per harness, why this child starts without the ssh-agent socket.

    Called only when the parent had a socket and the forward verdict scrubbed it.
    The notice says something only when the verdict came from the consent route
    with consent not granted (see ``sandbox.ssh_auth_sock_consent_notice``), and
    then names the consent and how to grant it. It never changes the verdict, the
    child's environment or its sandbox, and a failure to compute it is ignored:
    the spawn proceeds exactly as it would have without it.
    """
    if request.backend in _SSH_AUTH_SOCK_NOTICE_LOGGED:
        return
    # Claimed BEFORE the hop: two spawns of one harness in flight cannot both
    # log, and a harness whose notice cannot be computed is not re-read on every
    # respawn. One attempt per harness per gateway process.
    _SSH_AUTH_SOCK_NOTICE_LOGGED.add(request.backend)

    def _compute() -> str:
        # Swallowed INSIDE the thread: the guarded hop discards the sandbox
        # launcher on any exception it sees, and this spawn still needs it.
        try:
            return tools.ssh_auth_sock_consent_notice(
                request.backend, request.sandbox_mode, tuple(request.extra_hidden_dirs)
            )
        except Exception:
            tools.logger.debug("ssh-agent consent notice could not be computed", exc_info=True)
            return ""

    # Guarded so a cancellation here still reclaims the launcher the wrap wrote.
    notice = await host._to_thread_guarding_sandbox(_compute)
    if not notice:
        return
    tools.logger.warning("%s", notice)


def process_directory(host: LaunchHost) -> tuple[str, int | None]:
    """The directory the host process is created in, and the descriptor that enters it.

    An app agent's launch copy on kiro-cli must START in its empty, read-only launch
    directory (``apps.agent_launch.launch_process_cwd``): kiro-cli takes project agents
    from its process directory, so no checkout spec is read, while its sessions still
    name ``host._work_dir``. Crew's Linux launcher enters that directory itself, after
    its seals (:func:`exec_cwd_options`), so it is created in the workspace like any
    other host: a process created inside the directory would keep the writable mount
    under the seal, and the launcher's hardlinked-credential scan walks the directory it
    was created in. Every other launch copy spawn (no Crew launcher) is created in the
    directory directly. Every other host starts in its workspace.
    """
    process_cwd = getattr(host, "_launch_process_cwd", "")
    if process_cwd and not _launcher_enters_exec_cwd(host):
        return process_cwd, None
    return host._spawn_work_dir, host._bound_workspace_fd


def _effective_tier(mode: str) -> str:
    """The tier ``wrap_argv`` applies for *mode*, or ``"strict"`` when it cannot be read."""
    from kiro_crew.sandbox_tiers import effective_sandbox_mode

    try:
        return effective_sandbox_mode(mode)
    except Exception:  # fail closed: an unreadable floor records the strictest tier
        return "strict"


def exec_cwd_options(host: LaunchHost) -> dict[str, str]:
    """The sandbox wrap's ``exec_cwd`` for a launch copy, as keyword arguments."""
    process_cwd = getattr(host, "_launch_process_cwd", "")
    return {"exec_cwd": process_cwd} if process_cwd else {}


def _launcher_enters_exec_cwd(host: LaunchHost) -> bool:
    """Whether the wrap put the spawn behind Crew's Linux launcher, which takes ``exec_cwd``.

    Read off the wrap's own record (``_sandbox_wrapped_by_crew``): on Linux Crew's only
    wrapper is that launcher. Crew's macOS Seatbelt wrap takes no working directory.
    """
    return bool(getattr(host, "_sandbox_wrapped_by_crew", False)) and sys.platform.startswith(
        "linux"
    )


async def launch(host: LaunchHost, request: LaunchRequest, tools: LaunchTools) -> LaunchedProcess:
    """Start *request*'s host process for *host*, suspended, through the shared tail.

    Writes the driver's scratch, sandbox and workspace state as it goes (see
    :class:`LaunchHost`). Every off-loop step between the sandbox wrap and the
    workspace binding goes through the driver's guarded hop, so the launcher the wrap
    wrote is reclaimed if one of them raises, a cancellation included; a failed spawn
    releases the launcher and the bound workspace. Raises whatever the failing step
    raised.
    """
    # OS-level sandbox: wrap the command to hide sensitive paths.
    # strip_python_env keeps the host PYTHONPATH/PYTHONHOME out of kiro-cli's
    # foreign MCP subprocesses (which bundle their own interpreter + deps).
    # is_kiro_cli is the driver's request.internal_sandbox, the positive verdict
    # of spawn_delegates_to_internal_sandbox (harness-parity H7), not "not
    # claude": the flag makes wrap_argv SKIP Crew's seatbelt on macOS and
    # grants Windows's Kiro-only delegation in
    # favour of the harness's own internal sandbox, so a harness without one
    # must never be granted it by the absence of another harness.
    #
    # Inside a pod both answers come from apply_pod_bundle_spawn, which is
    # where the ONE reason lives: the pod HOME remap breaks the toolbox shim's
    # own sandbox, so the child runs the bundle binary and Crew's launcher
    # wraps it. Off-loop because the resolution stats the candidate path.
    argv, delegate_internal_sandbox = await asyncio.to_thread(
        functools.partial(
            tools.apply_pod_bundle_spawn,
            request.argv,
            backend=request.backend,
            internal_sandbox=request.internal_sandbox,
        )
    )
    spawned_binary = argv[0] if argv else None
    # The edition's masks for the session this process is spawned for join the
    # harness's own, so every reader below -- the SSH forward verdict, the wrap, the
    # recorded mask set a sandbox-refusal diagnosis re-runs -- sees one mask list.
    # Resolved before anything is allocated: a refusal here leaves nothing to reclaim.
    session_hidden, session_readonly = await asyncio.to_thread(
        resolve_session_masks,
        request.identity,
        request.sandbox_mode,
        tuple(request.extra_hidden_dirs),
    )
    if (
        session_hidden
        and sys.platform == "darwin"
        and delegate_internal_sandbox
        and await asyncio.to_thread(kiro_internal_sandbox_enabled)
    ):
        # kiro-cli's sandbox cannot initialize inside Crew's Seatbelt.
        raise SessionMaskRefused(
            "this session must run with some folders hidden, which needs Kiro Crew's "
            "sandbox, but kiro-cli's own sandbox is on and the two cannot nest; turn "
            "kiro-cli's sandbox off so Kiro Crew's sandbox owns isolation, then start "
            "the session again"
        )
    if session_hidden:
        request = dataclasses.replace(
            request,
            extra_hidden_dirs=tuple(dict.fromkeys((*request.extra_hidden_dirs, *session_hidden))),
        )
    # Per-process scratch containment. Allocated BEFORE the sandbox is built:
    # the scratch ROOT is masked for every sandboxed process
    # (``sandbox._CREW_HIDDEN_LEAVES``), so this child's own directory is
    # re-exposed as a PRIVATE window (siblings stay hidden). Fail-open; owner
    # recorded after spawn; reclamation is liveness-keyed, never age-keyed.
    scratch_hop = (
        host._to_thread_guarding_sandbox if request.guard_scratch_hops else asyncio.to_thread
    )
    respawn = _child_stop()._is_a_respawn(host)
    if host._shared_scratch is None and host._scratch_dir is not None:
        # A respawn: the directory the previous process exposed IS this
        # session's tree -- the children it spawned mounted it, and the work it
        # staged is there -- so the new process joins it instead of starting an
        # empty one that hides that work until the old directory is reclaimed.
        # Validated and adopted below like any inherited tree; dropped if it was
        # swept meanwhile.
        host._shared_scratch = host._scratch_dir
    host._scratch_dir = None
    try:
        host._scratch_dir = await scratch_hop(
            tools.agent_scratch.allocate_scratch, request.scratch_label
        )
    except (OSError, tools.agent_scratch.ScratchBoundaryError):
        # The boundary refusal joins OSError HERE and deliberately not at
        # record_owner after the spawn: no child exists yet, so there is nothing
        # to stop, and scratch is hygiene rather than a spawn prerequisite.
        tools.logger.warning(
            "agent-scratch: could not allocate; spawning with inherited temp",
            exc_info=True,
        )
    scratch_window = (str(host._scratch_dir),) if host._scratch_dir is not None else ()
    # The session tree's work directory, when this process is not the tree's
    # first: a second window into the masked root, re-validated now because the
    # allocation it names may have been swept since it was recorded, and dropped
    # -- not re-created -- if so.
    if host._shared_scratch is not None:
        host._shared_scratch = await scratch_hop(
            tools.agent_scratch.shared_scratch_window, host._shared_scratch
        )
    await _child_stop()._drop_a_refused_shared_scratch(
        host, request, respawn, scratch_hop, tools.logger
    )
    if host._shared_scratch is not None:
        scratch_window = (*scratch_window, str(host._shared_scratch))
    scratch_window = (*scratch_window, *request.extra_private_dirs)
    # Resolve the SSH_AUTH_SOCK forward OFF the event loop (the governance
    # floor and the consent leaf are filesystem reads) ONCE, then pass the
    # resolved boolean into the sandbox wrap below, so nothing reads config
    # synchronously on the loop. The wrap re-judges it on the tier it applies
    # and appends the verdict it applied, which the parent-side scrub and the
    # host record further down use. The tier and this spawn's credential mask
    # decide whether ~/.ssh is readable to the child, which is what makes the
    # forward a default rather than a consent. Scoped to this agent spawn:
    # generic launchers default the flag off and keep scrubbing the socket.
    #
    # A frozen request (the chat-sharing placement, which read the consent
    # before it keyed on it) is used as the request; the wrap still judges it on
    # the tier it applies. Every other caller resolves it here.
    if request.forward_ssh_auth_sock_override is not None:
        forward_ssh_auth_sock = request.forward_ssh_auth_sock_override
    else:
        forward_ssh_auth_sock = await asyncio.to_thread(
            tools.forward_ssh_auth_sock, request.sandbox_mode, tuple(request.extra_hidden_dirs)
        )
    forward_applied = [forward_ssh_auth_sock]
    # The tier this process is wrapped at, for the MCP gateway's confinement
    # check (``runtime_confinement.confinement_mode``). Read on both sides of the
    # wrap, which reads the governance floor itself, keeping the stricter, so a
    # floor change racing the wrap cannot record a tier looser than the one it
    # applied.
    tier_before = await asyncio.to_thread(tools.effective_sandbox_tier, request.sandbox_mode)
    applied: list[str] = []
    argv, host._sandbox_cleanup = await request.wrap_child(
        tools.wrap_argv_async,
        argv,
        mode=request.sandbox_mode,
        strip_python_env=True,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        forward_ssh_auth_sock_out=forward_applied,
        applied_tier_out=applied,
        # Credential homes the standard tier exposes for kiro-cli's sake and that
        # an enforced host has no claim on. Empty for every harness this core does
        # not enforce, so their spawn arguments are unchanged.
        extra_hidden_dirs=request.extra_hidden_dirs,
        extra_private_dirs=scratch_window,
        extra_readonly_windows=session_readonly,
        extra_expose_files=request.extra_expose_files,
        **exec_cwd_options(host),
        # The session's own folder: its project MCP files are sealed read-only, so
        # only a ``request_server`` card adds a server there.
        project_folder=str(getattr(host, "_spawn_work_dir", "") or ""),
        is_kiro_cli=delegate_internal_sandbox,
        _prepare=tools.wrap_argv,
    )
    # Which isolation layer this spawn actually got, recorded HERE from the argv
    # the wrap returned -- the wrap's own record of the branch it took, which no
    # later re-derivation from mode + platform + settings can match (see
    # ``sandbox.wrapped_by_crew_sandbox``). Read back only when a sandbox-init
    # refusal has to name the layer to turn off; the cgroup scope below prepends
    # its own tokens, so the read happens before it.
    host._sandbox_wrapped_by_crew = tools.wrapped_by_crew_sandbox(argv)
    if session_hidden and not host._sandbox_wrapped_by_crew:
        # The governance floor can move between resolution and the wrap; only the
        # returned argv proves that this spawn kept the masks it requires.
        host._discard_sandbox_cleanup()
        raise SessionMaskRefused(
            "this session must run with some folders hidden, but its sandbox wrap did "
            "not apply Kiro Crew's sandbox, so it was not started"
        )
    # Guarded: the wrap above allocated the sandbox temp file, so a cancellation
    # here must not orphan it.
    tier_after = await host._to_thread_guarding_sandbox(
        tools.effective_sandbox_tier, request.sandbox_mode
    )
    host._spawn_sandbox_tier = stricter_tier(tier_before, tier_after)
    host._applied_sandbox_tier = applied[-1] if applied else ""
    sandbox_wrapped_argv = tuple(argv)
    host._sandbox_hidden_dirs = tuple(request.extra_hidden_dirs)
    # The folders this spawn handed the wrap as its own: the ones the Windows
    # harness mask labels writable, once (``wrap_harness_session``). A session
    # opened later on this process in another folder cannot write there, so the
    # sub-agent placement reads this before it shares the process.
    spawn_project = str(getattr(host, "_spawn_work_dir", "") or "")
    host._spawn_write_dirs = tuple(p for p in (spawn_project, *scratch_window) if p)
    # The verdict this child's environment is built with -- the wrap's own, so a
    # socket the wrap dropped stays dropped -- so a server the engine starts later
    # is judged on it, not on a later config or floor.
    forward_ssh_auth_sock = forward_applied[-1]
    host._ssh_auth_sock_forwarded = forward_ssh_auth_sock
    # cgroup v2 scope (OUTERMOST): bound this agent + all its MCP-server / tool
    # descendants with pids.max (fork bomb) + memory.max (RSS balloon). No-op +
    # loud warning where cgroup delegation is unavailable. --scope execs into the
    # target, so the pid the driver records is still the real child. Off-loop:
    # the first call probes /proc + /sys and the config read touches the config
    # dir. Guarded: the wrap above allocated the sandbox temp file, so a
    # cancellation here must not orphan it.
    unscoped_argv = argv
    argv = await host._to_thread_guarding_sandbox(tools.cgroup_scope_argv, argv)
    if argv == unscoped_argv and await host._to_thread_guarding_sandbox(_hard_limits_on):
        # Shared Crew hard mode: no agent starts without its cgroup ceilings, checked
        # on the argv itself, so a manager that went away after any earlier check
        # cannot turn this start into an unscoped one.
        from kiro_crew.shared_crew.containment import ContainmentUnavailable

        host._discard_sandbox_cleanup()
        raise ContainmentUnavailable("hard_limits: this start would run without a cgroup scope")
    # No scope means no memory.max over this tree, so the host OOM killer is its
    # only ceiling: bias the tree so that killer takes an agent, not the gateway.
    # A scope without CPUWeight (cpu controller not delegated) sets no CPU share,
    # so that tree is lowered by nice instead, like an unscoped one.
    scope_prefix = argv[: len(argv) - len(unscoped_argv)]
    unscoped = argv == unscoped_argv
    if unscoped:
        session_host_profile = RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST
    elif any(arg.startswith("CPUWeight=") for arg in scope_prefix):
        session_host_profile = RLIMIT_PROFILE_SESSION_HOST
    else:
        session_host_profile = RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST
    argv, scope_unit = request.scope_argv(argv)

    env = {**os.environ}
    # Before any configured layer: only the INHERITED value can be foreign.
    drop_foreign_inherited_port(env)
    # Likewise the scratch exports of the agent shell that started this gateway:
    # they name a tree another process owns and the sweep reclaims, and a spawn
    # whose own allocation failed above would otherwise hand them to the child
    # as its temp (``agent_scratch.drop_inherited_scratch_env``).
    dropped_scratch = tools.agent_scratch.drop_inherited_scratch_env(env)
    if dropped_scratch:
        tools.logger.debug(
            "agent-scratch: dropped inherited %s naming another process's scratch",
            ",".join(dropped_scratch),
        )
    # ``agent.env``: the operator's variables for everything the agent runs, over
    # the inherited gateway environment and under everything below -- the
    # driver's ``extra_env``, its session identity and credential repair, and the
    # scrub, which still removes any denied name. Off-loop (reads config);
    # guarded because the sandbox launcher above is live. A driver that already
    # read it for this spawn hands that snapshot over instead.
    agent_env = request.agent_env
    if agent_env is None:
        agent_env = await host._to_thread_guarding_sandbox(tools.agent_env_overlay)
    env.update(agent_env)
    if request.extra_env:
        env.update(request.extra_env)
    # The contributed MCP launcher dirs go LAST, after everything the gateway's
    # PATH already resolves, so a bare-name MCP server kiro-cli starts is found
    # even when the gateway itself was started without them (a service installed
    # from a non-login shell). Read from the snapshot the config load above just
    # refreshed, and never persisted: see ``env.append_mcp_path_dirs``. Off-loop:
    # validating a ``~user`` entry expands it through a directory-service lookup.
    inherited = env.get("PATH", "")
    env["PATH"] = fit_child_path(
        await host._to_thread_guarding_sandbox(
            append_mcp_path_dirs, tools.augmented_path(inherited)
        ),
        inherited,
    )
    env = await request.env_before_scrub(env, spawned_binary)
    # Whether the child would have had an agent socket before the scrub, read
    # here because the driver's credential repair above may have just found one.
    had_ssh_auth_sock = bool(env.get("SSH_AUTH_SOCK"))
    # Match the OS launchers' sensitive + Python env scrub in the parent. Windows
    # Kiro delegation has no POSIX `env -u` wrapper, so this is the enforcement
    # point there. Kept after the driver's credential repair so no resolver can
    # reintroduce a denied variable. forward_ssh_auth_sock is the verdict the wrap
    # applied, handed back above.
    before_scrub = frozenset(env)
    env = tools.scrub_agent_subprocess_env(env, forward_ssh_auth_sock=forward_ssh_auth_sock)
    scrubbed = len(before_scrub - frozenset(env))
    if had_ssh_auth_sock and not forward_ssh_auth_sock:
        await _note_ssh_auth_sock_withheld(host, tools, request)
    # ACP harnesses can start their own managed MCP children, which boot an
    # independent platform context. When this gateway installed its ceiling
    # from central distribution, let those children inherit the verified local
    # cache without exposing the control-plane URL or headers that the scrub
    # above deliberately removed. The wrap above already showed this tree the
    # cache read-only (``sandbox_tiers.enterprise_policy_cache_view``).
    from kiro_crew.agent import policy_cache_only_env

    env.update(policy_cache_only_env())
    # Bundled skill scripts must not depend on a system ``python`` name. The
    # desktop bundles carry their interpreter outside the user's PATH, while this
    # path is already running under the exact environment that can import
    # ``kiro_crew``. Overwritten after the scrub and after ``extra_env`` so agent
    # configuration cannot redirect the trusted read gate to a foreign interpreter.
    env["KIROCREW_RUNTIME_PYTHON"] = sys.executable
    request.env_after_scrub(env)
    # Pod-scoped kiro-cli children write their OWN MCP OAuth grants, confined to
    # the pod's tree instead of the real host's -- see
    # ``acp.client._apply_pod_home_remap``. No-op outside a pod (KIROCREW_POD is
    # not exactly "1") and for every harness outside ACP_BACKENDS_POD_HOME_REMAP,
    # which is deliberately its own set rather than the internal-sandbox one (H6).
    env = tools.apply_pod_home_remap(env, pod_home_remap=request.pod_home_remap)
    # Positive-identity marker for the orphan sweep: kiro-cli and every MCP server
    # it spawns inherit this, so escaped launcher trees (``npx @playwright/mcp`` ->
    # node) are identifiable as ours.
    env[KIROCREW_SPAWNED_ENV] = KIROCREW_SPAWNED_VALUE
    request.env_after_marker(env)
    # The scratch dir was allocated before the sandbox wrap (carved out of the
    # masked root there); hand it to the child as its temp.
    if host._scratch_dir is not None:
        env.update(tools.agent_scratch.scratch_env(host._scratch_dir, shared=host._shared_scratch))
    elif host._shared_scratch is not None:
        # Own allocation failed (inherited temp) but the tree's work directory is
        # mounted: the prompt-visible name still points there.
        env["KIROCREW_SCRATCH"] = str(host._shared_scratch)
    if request.backend in STAND_IN_BACKENDS:
        # Where a relay in front of one of its servers says why it stood in for it.
        env[NOTES_ENV] = str(host._scratch_dir or "")
    request.env_after_scratch(env)
    # AWS hand-out wiring (``aws_vend.wiring``): a bearer, and the session's AWS
    # config in its scratch folder. No AWS variable is set. Off-loop (writes two
    # small files); guarded: the sandbox temp file is live. It never fails a spawn.
    from kiro_crew.aws_vend import wiring as aws_wiring

    await host._to_thread_guarding_sandbox(functools.partial(aws_wiring.apply, host, env))
    # Memory-aware cap for pytest-xdist's ``-n auto``: xdist sizes auto to the CPU
    # count, ignoring memory, so a full-suite run in an agent turn can spawn
    # cpu_count workers x ~1 GB each and exhaust the host. xdist honors
    # PYTEST_XDIST_AUTO_NUM_WORKERS when resolving auto, so seeding it here bounds
    # ONLY auto resolution -- explicit ``-n N``, non-xdist runs, and venvs without
    # xdist are unaffected. Respects a value already present in the env; see
    # resource_status.inject_xdist_auto_cap. Off-loop: resolving the cap reads the
    # raw config. Guarded: the sandbox temp file is live.
    await host._to_thread_guarding_sandbox(tools.inject_xdist_auto_cap, env)
    # Names only, never values: what a ``${NAME}`` the child expands itself can
    # resolve to (``mcp_ref_guard.warn_unset_env_placeholders``).
    host._child_env_names = frozenset(env)

    # Checked again just before the process starts: the driver's own check ran before
    # the preparation above, which awaits, and a folder put at the name since must not
    # become the child's working directory. The engine's working directory
    # (``host._work_dir``) is checked too: a bound session runs in its own working
    # directory or not at all. Guarded: the sandbox temp file is live.
    # shortcut: the name is still entered by path, so a swap in the microseconds
    # between this check and the spawn is not caught; entering the admitted folder by
    # its descriptor (``chdir_fd``) would close it.
    await host._to_thread_guarding_sandbox(
        functools.partial(refuse_moved_workspace, request.workspace_session, host._work_dir)
    )
    await host._discard_bound_workspace()
    if request.internal_sandbox:
        host._spawn_work_dir, host._bound_workspace_fd = (
            await tools.bind_voice_safe_agent_workspace_async(host._work_dir)
        )
    # Process-group isolation for clean tree-kill. Both flags explicit (NOT via
    # **dict unpack -- that breaks mypy's Popen overload resolution on the build
    # fleet). POSIX: start_new_session=True calls setsid so a kill can killpg the
    # whole group; creationflags resolves to 0. Windows: no setsid, so
    # CREATE_NEW_PROCESS_GROUP makes the child tree taskkill /T-reapable and stops
    # an inherited Ctrl-C propagating into the gateway; CREATE_NO_WINDOW suppresses
    # the console window a windowless gateway would otherwise pop. The child starts
    # SUSPENDED so its resource ceiling is applied before it runs a single
    # instruction; the driver resumes it.
    factory: Callable[..., Awaitable[asyncio.subprocess.Process]] = functools.partial(
        tools.create_subprocess_limited,
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=process_directory(host)[0],
        limit=_STDOUT_BUFFER_LIMIT,
        env=env,
        start_new_session=tools.platform_compat.IS_POSIX,
        creationflags=(
            tools.platform_compat.CREATE_NEW_PROCESS_GROUP
            | tools.platform_compat._SUBPROCESS_NO_WINDOW
            | tools.platform_compat.CREATE_SUSPENDED
        ),
        # None off macOS, where nothing binds. When set, the child enters the
        # workspace through this verified descriptor instead of resolving
        # ``cwd``'s pathname, which a same-UID symlink retarget could aim elsewhere
        # in between; ``cwd`` stays the same directory by name.
        chdir_fd=process_directory(host)[1],
        profile=session_host_profile,
    )
    spawn = factory

    # Keeps ``args``: a refused spawn is named by its argv[0] (``_spawn_binary``).
    @functools.wraps(spawn, assigned=("args",))
    async def spawn_in_admitted_workspace(**kwargs: Any) -> asyncio.subprocess.Process:
        # Every creation attempt checks the working directory first: a retry after a
        # failed creation waits, and a folder put at the name in that wait must not
        # become the child's working directory either.
        await host._to_thread_guarding_sandbox(
            functools.partial(refuse_moved_workspace, request.workspace_session, host._work_dir)
        )
        return await spawn(**kwargs)

    factory = spawn_in_admitted_workspace
    if tools.retrying_spawn_factory is not None:
        factory = functools.partial(tools.retrying_spawn_factory, factory)
    try:
        log_spawn_env(
            tools.logger,
            env,
            scrubbed=scrubbed,
            from_agent_env=len(agent_env),
            from_extra_env=len(request.extra_env or {}),
            fold_case=not tools.platform_compat.IS_POSIX,
        )
        process = await tools.platform_compat.create_windows_cleanup_owned_process(factory)
    except BaseException as exc:
        if is_windows_spawn_blocked(exc):
            # Marked here, at process creation, so the client reads only this
            # refusal as a policy block, never a later access denied (a cleanup).
            setattr(exc, SPAWN_BLOCKED_BINARY_ATTR, getattr(exc, "filename", None) or argv[0])
        await host._discard_bound_workspace()
        host._discard_sandbox_cleanup()
        raise
    token = env.get(KIROCREW_SPAWN_INSTANCE_ENV, "")
    await _child_stop()._stop_a_child_that_mounted_a_refused_tree(
        host, request, process, respawn, scratch_hop, tools.logger, token
    )
    # The live-agent confinement check trusts a namespace launcher only from this
    # record: the launcher stays in the host namespaces by design, so its command
    # line cannot be what proves Crew started it. The recorder checks the wrap's
    # own argv against the launcher script the wrap generated.
    tools.remember_namespace_launcher(process.pid, sandbox_wrapped_argv, host._sandbox_cleanup)
    if unscoped:
        # It runs under this process's own cgroup limits; the memory walk counts them while it runs.
        remember_unscoped_agent(process.pid)
    host._launched_before = True  # type: ignore[attr-defined]
    return LaunchedProcess(process=process, scope_unit=scope_unit)


#: The child-stop names ``launch_child_stop`` owns, served by NAME through the mirror
#: (:mod:`kiro_crew._facade_mirror`); ``test/test_launch_child_stop_mirror.py`` pins it.
_CHILD_STOP_OWNER = "kiro_crew.acp.launch_child_stop"
_NAMES = ("_drop_a_refused_shared_scratch", "_leave_a_refused_scratch_cwd", "_stop_child")
_EXPORTS = dict.fromkeys((*_NAMES, "_stop_a_child_that_mounted_a_refused_tree"), _CHILD_STOP_OWNER)


def _child_stop() -> ModuleType:
    """The child-stop owner, from :data:`sys.modules` on each use."""
    return importlib.import_module(_CHILD_STOP_OWNER)


_child_stop()
_MIRROR = _facade_mirror.install(
    sys.modules[__name__],
    (_CHILD_STOP_OWNER,),
    excluded=(),
    forwards=_EXPORTS,
    forward_reads="import_module",
    surface=frozenset(globals()),
)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
