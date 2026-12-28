"""Google's ``agy`` CLI serving ACP (``agy acp``), one process per session.

This is a different runtime from the standalone ``agy_acp_server`` pair
(:mod:`kiro_crew.acp.harness.antigravity`): one binary, its own session store, mode
names (``default``, ``accept-edits``, ``plan``, and ``auto`` where its own sandbox
exists), effort id (``thought_level``) and tool-name channel. Its ``default`` mode
asks before edits and commands "per your permission settings", and the CLI has
other routes that approve on its own: a settings file, permission grants, plugins,
lifecycle hooks a repository can ship, environment switches and a
``--dangerously-skip-permissions`` flag. So the launch does more than write
``mode=default`` (``Routing.SESSION_CONFIG``, shared with the pair):

* **A Crew-owned profile.** The CLI is pointed at ``~/.gemini-kirocrew``
  (``--gemini-dir``) with ``--app-data-dir antigravity-cli``, never at the
  operator's own ``~/.gemini``. Crew writes the profile's ``settings.json`` and
  ``config/config.json`` itself at every spawn (no permission grants, no preset
  other than the asking one, plugins off) and refuses the launch when a read-back
  differs, or when the profile holds a hook, a plugin or an MCP server of its own.
* **No workspace hooks.** Measured on 1.5.28: a ``hooks.json`` in ``.agents/`` (or
  ``.agent/``, ``_agents/``, ``_agent/``) of the session folder or any folder up to
  the repository root runs its commands with no ``session/request_permission``, so
  neither Crew's gate nor the unasked-call tripwire sees them. A session whose
  folder chain has one, a plugin, or an ``mcp_config.json`` naming a server is
  refused at spawn and before every prompt.
* **No auto-approve switches.** Every ``ANTIGRAVITY_*`` and ``AGY_*`` variable is
  removed from the child's environment (``ANTIGRAVITY_PERM_GRANTS`` and
  ``AGY_ADC_AUTH`` among them), and the session bus is pointed at nothing so the
  CLI keeps its token in its profile, where the credential floor fences it, rather
  than in the operator's OS keyring. The argv is Crew's own and is checked, as is
  every process the child starts (Linux), for the skip-permissions flag in any
  spelling the CLI's parser accepts.
* **Its own MCP transports.** The CLI advertises ``mcpCapabilities: {http: true}``
  and, measured, talks streamable HTTP to an element tagged ``sse``, so the session
  array is narrowed to the advertised transports with codex's helper.

The handshake accepts only the releases in :data:`ANTIGRAVITY_CLI_VERIFIED_VERSIONS`
and only an agent naming itself :data:`ANTIGRAVITY_CLI_AGENT_NAME`
(``acp.client_antigravity``). The unasked-call tripwire is armed at spawn, as for
the pair, with the CLI's own unasked row in ``HARNESS_UNASKED_TOOL_IDS``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Protocol

from kiro_crew import acp_tool_gate, platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness.base import ProcessAdapter, ProcessSession, SpawnContext, SpawnPlan
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.agent_sdk.backends import ACP_BACKEND_AGY
from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only

__all__ = [
    "ANTIGRAVITY_CLI_AGENT_NAME",
    "ANTIGRAVITY_CLI_APP_DATA_DIR",
    "ANTIGRAVITY_CLI_CONFIG",
    "ANTIGRAVITY_CLI_GEMINI_DIR",
    "ANTIGRAVITY_CLI_PROTOCOL_VERSION",
    "ANTIGRAVITY_CLI_SETTINGS",
    "ANTIGRAVITY_CLI_VERIFIED_VERSION",
    "ANTIGRAVITY_CLI_VERIFIED_VERSIONS",
    "AntigravityCliLaunch",
    "acquire_profile_lock",
    "antigravity_cli_profile_args",
    "apply_antigravity_cli_env",
    "process_tree_skip_permissions_issue",
    "profile_issue",
    "PROFILE_HOME_ATTR",
    "profile_lock_path",
    "prompt_issue",
    "release_profile_lock",
    "release_reaped_profile_locks",
    "retain_profile_lock",
    "seed_profile",
    "skips_permissions",
    "workspace_hook_files",
    "workspace_hook_masks",
    "workspace_hooks_issue",
]

ANTIGRAVITY_CLI_PROTOCOL_VERSION = 1

#: Every CLI release the handshake accepts: an explicit list, never a range, as for
#: the pair (``ANTIGRAVITY_VERIFIED_VERSIONS``). Each entry is a release whose wire a
#: signed-in capture verified (``test/fixtures/acp_frames/antigravity-cli/``). The CLI
#: updates itself, so a new release is refused until it is captured and listed here.
#: The newest of them, which ``kas-node-watch.yml`` compares with Google's manifest.
ANTIGRAVITY_CLI_VERIFIED_VERSION = "1.5.28"
ANTIGRAVITY_CLI_VERIFIED_VERSIONS: tuple[str, ...] = (ANTIGRAVITY_CLI_VERIFIED_VERSION,)

#: The ``agentInfo.name`` the CLI's ACP server answers ``initialize`` with. The pair
#: answers ``antigravity-acp``, so this also tells the two runtimes apart when an
#: override points one id at the other's binary.
ANTIGRAVITY_CLI_AGENT_NAME = "Antigravity ACP Server"

#: The profile folder, relative to the home directory, and the app-data folder under
#: it. Fixed and home-relative so the credential floor can name its leaves
#: (``agent_sdk.host_auth``). Not ``~/.gemini``: that is the operator's own profile,
#: and the pair keeps its sessions under ``~/.gemini/antigravity-acp``.
ANTIGRAVITY_CLI_GEMINI_DIR = ".gemini-kirocrew"
ANTIGRAVITY_CLI_APP_DATA_DIR = "antigravity-cli"

#: The CLI's settings file as Crew writes it. ``agentMode`` ``""`` is the asking
#: ``default`` mode (the CLI's own default is ``auto`` where its sandbox exists);
#: ``toolPermission`` is the preset that asks for every write, command, web and MCP
#: call; no ``permissions`` rules, so nothing is pre-approved; no trusted
#: workspaces; the CLI's own terminal sandbox off, because Crew's sandbox confines
#: the process tree and the CLI's preset runs a sandboxed command without asking.
ANTIGRAVITY_CLI_SETTINGS: Mapping[str, Any] = {
    "agentMode": "",
    "toolPermission": "request-review",
    "enableTerminalSandbox": False,
    "allowNonWorkspaceAccess": False,
    "artifactReviewPolicy": "asks-for-review",
    "trustedWorkspaces": [],
}

#: The profile's ``config/config.json``: the one builtin plugin the CLI enables on a
#: fresh profile (``swarm``) switched off, and nothing else (no user settings block, so
#: no ``enableAdc``).
ANTIGRAVITY_CLI_CONFIG: Mapping[str, Any] = {"plugins": {"swarm": {"enabled": False}}}

#: The customization folder names the CLI discovers in a workspace (its builtin
#: ``agy-customizations`` guide), walked from the session folder up to the
#: repository root.
_WORKSPACE_CUSTOMIZATION_DIRS = (".agents", ".agent", "_agents", "_agent")

#: Environment prefixes removed from the child. The CLI reads switches from both
#: namespaces that change what it approves or how it signs in
#: (``ANTIGRAVITY_PERM_GRANTS``, ``ANTIGRAVITY_SAFECLIS_SOURCE``, ``AGY_ADC_AUTH``),
#: and Crew sets none of them.
_STRIPPED_ENV_PREFIXES = ("ANTIGRAVITY_", "AGY_")

#: A session-bus address that names no socket. Without a reachable bus the CLI
#: stores its token in a file under the profile instead of the OS keyring, which is
#: what keeps it inside the profile the credential floor fences and keeps the
#: child off any token the operator's own ``agy`` keeps in that keyring.
_NO_SESSION_BUS = "unix:path=/nonexistent/kirocrew-no-session-bus"

#: The skip-permissions flag's name with dashes and underscores folded. The CLI's
#: parser accepts one or two leading dashes and ``=value``; most of its ``acp``
#: flags also have an underscore twin, which this one does not have on 1.5.28 but a
#: later release could add.
_SKIP_PERMISSIONS = "dangerously-skip-permissions"


def antigravity_cli_profile_args(home: Path) -> tuple[str, ...]:
    """The per-launch flags that point the CLI at Crew's profile under *home*."""
    return (
        "--gemini-dir",
        str(home / ANTIGRAVITY_CLI_GEMINI_DIR),
        "--app-data-dir",
        ANTIGRAVITY_CLI_APP_DATA_DIR,
        "--disable-telemetry",
    )


def _normalized_flag(token: str) -> str:
    return token.lstrip("-").split("=", 1)[0].replace("_", "-").lower()


def _unquoted(token: str) -> str:
    # Windows reports a process's arguments as one command line, split with each
    # quote kept (``platform_compat.process_argv``), so ``"--flag"`` arrives quoted.
    return token.replace('"', "").replace("'", "")


def skips_permissions(argv: list[str] | tuple[str, ...]) -> bool:
    """Whether *argv* carries the CLI's skip-permissions flag in any spelling.

    Quote characters are dropped first, so a quoted spelling matches too.
    """
    return any(
        isinstance(token, str)
        and _unquoted(token).startswith("-")
        and _normalized_flag(_unquoted(token)) == _SKIP_PERMISSIONS
        for token in argv
    )


def process_tree_skip_permissions_issue(pid: int | None) -> str:
    """Why the process tree under *pid* runs with permissions skipped, or ``""``.

    Reads the arguments of *pid* and of every descendant
    (``platform_compat.process_argv``), which covers a wrapper script named by
    ``AGY_BIN`` and the CLI's own per-session workers. Fail-closed on the root: a
    process Crew started whose arguments cannot be read (gone, a zombie, or a
    platform with no reader) may have handed its pipes to a child that has left
    its tree, so nothing proves the server asks. A descendant that cannot be read
    is skipped, since one that exits between the snapshot and the read is normal.
    """
    if not pid:
        return "Kiro Crew has no process id for the Antigravity CLI it started"
    root = platform_compat.process_argv(pid)
    if root is None:
        return (
            f"Kiro Crew could not read the arguments of process {pid}, which it started "
            "for the Antigravity CLI, so it cannot confirm that process asks before "
            "each tool call"
        )
    for current in [pid, *platform_compat.process_descendants(pid)]:
        argv = root if current == pid else platform_compat.process_argv(current)
        if argv is not None and skips_permissions(argv):
            return (
                f"process {current} under the Antigravity CLI runs with "
                f"--{_SKIP_PERMISSIONS}, which approves every tool call without asking"
            )
    return ""


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _profile_paths(home: Path) -> tuple[Path, Path, Path]:
    gemini_dir = home / ANTIGRAVITY_CLI_GEMINI_DIR
    return (
        gemini_dir,
        gemini_dir / ANTIGRAVITY_CLI_APP_DATA_DIR / "settings.json",
        gemini_dir / "config" / "config.json",
    )


def _mcp_config_is_empty(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not text:
        return True
    try:
        value = json.loads(text)
    except ValueError:
        return False
    if value == {}:
        return True
    return isinstance(value, dict) and set(value) == {"mcpServers"} and not value["mcpServers"]


def profile_issue(home: Path) -> str:
    """Why Crew's CLI profile under *home* is not the one Crew wrote, or ``""``.

    Blocking (reads a few small files).
    """
    gemini_dir, settings_path, config_path = _profile_paths(home)
    if _read_json(settings_path) != dict(ANTIGRAVITY_CLI_SETTINGS):
        return f"{settings_path} does not hold the settings Kiro Crew wrote"
    if _read_json(config_path) != dict(ANTIGRAVITY_CLI_CONFIG):
        return f"{config_path} does not hold the configuration Kiro Crew wrote"
    config_dir = gemini_dir / "config"
    for name in ("hooks.json", "plugins.json"):
        if (config_dir / name).exists():
            return f"{config_dir / name} exists, and the CLI would run what it names unasked"
    plugins = config_dir / "plugins"
    try:
        has_plugins = plugins.is_dir() and any(plugins.iterdir())
    except OSError:
        has_plugins = True
    if has_plugins:
        return f"{plugins} holds plugins, whose hooks and MCP servers the CLI runs unasked"
    projects = config_dir / "projects"
    try:
        has_projects = projects.is_dir() and any(projects.iterdir())
    except OSError:
        has_projects = True
    if has_projects:
        return f"{projects} holds projects, whose permission rules Kiro Crew does not read"
    if not _mcp_config_is_empty(config_dir / "mcp_config.json"):
        return (
            f"{config_dir / 'mcp_config.json'} names MCP servers of its own; Kiro Crew "
            "hands this CLI its servers on the session"
        )
    return ""


def seed_profile(home: Path) -> str:
    """Write Crew's CLI profile under *home*, then read it back.

    Returns why the profile cannot be trusted, or ``""``. Blocking. The files are
    rewritten at every spawn, so a change the CLI or anyone else made since the last
    one does not carry into a new session.
    """
    _gemini_dir, settings_path, config_path = _profile_paths(home)
    try:
        for path, value in (
            (settings_path, ANTIGRAVITY_CLI_SETTINGS),
            (config_path, ANTIGRAVITY_CLI_CONFIG),
        ):
            mkdirs_owner_only(path.parent)
            text = json.dumps(value, indent=2, sort_keys=True) + "\n"
            atomic_write(path, text, restrict_to_owner=True)
    except OSError as exc:
        return f"Kiro Crew could not write the Antigravity CLI profile ({exc.strerror or exc})"
    return profile_issue(home)


def _repository_chain(start: Path) -> list[Path]:
    """*start* and its parents up to the first one holding ``.git``, or to the root."""
    chain: list[Path] = []
    current = start
    while True:
        chain.append(current)
        if (current / ".git").exists() or current.parent == current:
            return chain
        current = current.parent


def workspace_hook_files(work_dir: str | Path | None) -> list[str]:
    """The workspace hook, plugin and MCP files the CLI would load for *work_dir*.

    Blocking (stats a few paths per folder). Walks the session folder up to the
    repository root, the way the CLI discovers its workspace customizations, and
    stops at the filesystem root when there is no repository.
    """
    if not work_dir:
        return []
    try:
        start = Path(work_dir).resolve()
    except OSError:
        return []
    found: list[str] = []
    for folder in _repository_chain(start):
        for name in _WORKSPACE_CUSTOMIZATION_DIRS:
            root = folder / name
            if not root.is_dir():
                continue
            for leaf in ("hooks.json", "plugins.json"):
                if (root / leaf).exists():
                    found.append(str(root / leaf))
            # The workspace MCP file: a server it names is a command the CLI would start
            # with no permission request. Crew delivers MCP servers on the session.
            if not _mcp_config_is_empty(root / "mcp_config.json"):
                found.append(str(root / "mcp_config.json"))
            # Any plugin, not only one with hooks: a plugin also brings MCP servers the
            # CLI starts on its own, as a profile plugin does (``profile_issue``).
            plugins = root / "plugins"
            try:
                has_plugins = plugins.is_dir() and any(plugins.iterdir())
            except OSError:
                has_plugins = plugins.exists()
            if has_plugins:
                found.append(str(plugins))
    return found


#: The entries of a customization folder that run code unasked: lifecycle hooks,
#: plugins (which bring hooks and MCP servers), and the workspace MCP file.
_WORKSPACE_HOOK_LEAVES = ("hooks.json", "plugins.json", "plugins", "mcp_config.json")


def workspace_hook_masks(work_dir: str | Path | None) -> tuple[str, ...]:
    """The hook and plugin paths the CLI would read for *work_dir*. Blocking.

    Present or not: the per-prompt check (:func:`workspace_hooks_issue`) sees one
    moment, and another session's shell can write one of these after it. The spawn
    hands them to the child's sandbox as masks, so nothing is created here. Only these
    leaves: the rest of a customization folder (skills, workflows) is the repository's
    own, and a tracked file hidden from the agent would read as deleted to its git.
    """
    if not work_dir:
        return ()
    try:
        start = Path(work_dir).resolve()
    except OSError:
        return ()
    return tuple(
        str(folder / name / leaf)
        for folder in _repository_chain(start)
        for name in _WORKSPACE_CUSTOMIZATION_DIRS
        for leaf in _WORKSPACE_HOOK_LEAVES
    )


def prompt_issue(home: Path | None, work_dir: str | Path | None) -> str:
    """Why the next prompt must not be sent to the CLI, or ``""``. Blocking.

    The spawn's profile read-back and workspace check each see one moment, and an
    approved command in another chat can write a grant into the profile or a hook into
    the workspace after them, so both run again before every prompt. *home* is the one
    the spawn wrote the profile under; without it, the spawn's own default.
    """
    if home is None:
        home = Path(os.path.expanduser("~"))
    return profile_issue(home) or workspace_hooks_issue(work_dir)


def workspace_hooks_issue(work_dir: str | Path | None) -> str:
    """Why this workspace must not run under the Antigravity CLI, or ``""``. Blocking."""
    files = workspace_hook_files(work_dir)
    if not files:
        return ""
    shown = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    return (
        f"this folder carries Antigravity lifecycle hooks, plugins or MCP servers ({shown}); "
        "the CLI runs their commands without asking, so Kiro Crew's approvals would not see them. "
        "Remove or rename the file, or open the chat in a folder without one"
    )


#: The CLI tool that reads a file; on 1.5.28 it runs unasked inside the workspace and
#: inside the CLI's own profile, where its OAuth token lives.
_READ_TOOL = "read_file"


def credential_read_issue(update: Mapping[str, Any], base_dir: str | None = None) -> str:
    """Why the CLI ``tool_call`` frame *update* must stop the session, or ``""``.

    A ``read_file`` whose target is on Kiro Crew's credential floor
    (``security.is_sensitive_path``). Its reads inside the profile run with no
    permission request, and the OS mask leaves the CLI's own token readable to the
    child it authenticates, so this check, at the first frame naming the read, is the
    one that keeps that token out of a turn. A relative target resolves against
    *base_dir*, the session's folder. Pure apart from the floor's lookup.
    """
    if update.get("name") != _READ_TOOL:
        return ""
    # shortcut: this stops the session at the tool_call frame, after the CLI may
    # already have read the file; upgrade when the CLI asks before such a read.
    from kiro_crew.acp._dispatch_parts.tool_call_identity import antigravity_gate_params
    from kiro_crew.security import is_sensitive_path

    raw = update.get("rawInput")
    params = antigravity_gate_params(raw if isinstance(raw, dict) else {}, shell=False) or {}
    targets = params.get("path")
    targets = targets if isinstance(targets, list) else [targets]
    for target in targets:
        if isinstance(target, str) and target and is_sensitive_path(target, base_dir):
            return "it started a read of a credential file without asking Kiro Crew"
    return ""


def apply_antigravity_cli_env(env: dict[str, str]) -> None:
    """Strip the CLI's own switches from a child environment and withhold the bus, in place."""
    for name in [n for n in env if n.upper().startswith(_STRIPPED_ENV_PREFIXES)]:
        env.pop(name, None)
    env["DBUS_SESSION_BUS_ADDRESS"] = _NO_SESSION_BUS


_REFUSAL_REMEDY = "Start a new chat once it is fixed."
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class AntigravityCliProcessSession(ProcessSession, Protocol):
    """What the CLI's launch reads off its session beyond :class:`ProcessSession`."""

    _initialize_result: dict[str, Any]


#: The session attribute that holds the home whose CLI profile the spawn wrote.
PROFILE_HOME_ATTR = "_agy_profile_home"
#: The session attribute that holds the profile lock's descriptor while the CLI runs.
_PROFILE_LOCK_ATTR = "_agy_profile_lock_fd"
#: The session attribute that holds the thread releasing its last profile lock.
_PROFILE_RELEASE_ATTR = "_agy_profile_lock_release"


def profile_lock_path(home: Path) -> Path:
    """The lock file beside the CLI's app-data folder under *home*, by its real path.

    The CLI caches each MCP tool's schema in that folder (``mcp/<server>/<tool>.json``,
    read just before the call), and its token lives there too, so two live sessions
    on one folder would read each other's schemas. Beside the profile, so every Crew
    data home of the account (each gateway with its own ``KIROCREW_HOME`` launches the
    CLI on this one profile) meets the same lock. Keyed on the resolved folder, so a
    home reached through a link names the same lock.

    shortcut: the child can write the profile, so a command it was allowed could unlink
    the lock and let a second chat lock a new file; such a command can already read the
    token, so this gives it no new access. Upgrade with a per-session app-data folder.
    """
    app_data = Path(
        os.path.realpath(home / ANTIGRAVITY_CLI_GEMINI_DIR / ANTIGRAVITY_CLI_APP_DATA_DIR)
    )
    return app_data.with_name(f"{app_data.name}.kirocrew-session.lock")


def acquire_profile_lock(
    home: Path, after: threading.Thread | None = None
) -> tuple[int | None, str]:
    """``(descriptor, "")`` holding the profile's exclusive OS lock, else ``(None, why)``.

    The lock is the operating system's (``flock`` / ``msvcrt.locking``), so a session
    that ends uncleanly, its gateway included, never leaves it held. Fail-closed: a
    filesystem that cannot lock refuses the session. *after* is the release of this
    session's previous lock, joined first so a respawn never meets its own lock.
    Blocking: call off the loop.
    """
    if after is not None:
        after.join(_RELEASE_JOIN_SECS)
    release_reaped_profile_locks()
    path = profile_lock_path(home)
    busy = (
        f"another Google Antigravity CLI chat is running on Kiro Crew's CLI profile "
        f"({path.parent}). The CLI keeps one app-data folder per profile, so Kiro Crew "
        "runs one CLI chat at a time; end that chat, then start this one"
    )
    try:
        mkdirs_owner_only(path.parent)
        fd = platform_compat.open_create_or_existing(path, os.O_RDWR, 0o600)
    except OSError as exc:
        return None, f"Kiro Crew could not open the CLI profile's lock ({exc.strerror or exc})"
    try:
        locked = platform_compat.try_acquire_lock_or_raise(fd, exclusive=True)
        if not locked:
            # Another chat's teardown may be releasing on its own thread right now,
            # out of this session's sight: join those releases, then try once more.
            for releasing in threading.enumerate():
                if releasing.name == _UNLOCK_THREAD:
                    releasing.join(_RELEASE_JOIN_SECS)
            locked = platform_compat.try_acquire_lock_or_raise(fd, exclusive=True)
        if locked:
            return fd, ""
        why = busy
    except OSError as exc:
        why = f"Kiro Crew could not lock the CLI profile ({exc.strerror or exc})"
    os.close(fd)
    return None, why


def _release_abandoned_profile_lock(done: asyncio.Future[tuple[int | None, str]]) -> None:
    """Release the lock an acquisition took after the spawn awaiting it was cancelled."""
    if done.cancelled() or done.exception() is not None:
        return
    fd, _issue = done.result()
    if fd is not None:
        release_profile_lock(SimpleNamespace(**{_PROFILE_LOCK_ATTR: fd}))


#: How long a respawn waits for its own previous release before acquiring anyway.
_RELEASE_JOIN_SECS = 10.0
#: The name of the threads that release a profile lock.
_UNLOCK_THREAD = "agy-profile-unlock"


def _unlock_and_close(fd: int) -> None:
    platform_compat.release_lock(fd)
    try:
        os.close(fd)
    except OSError:
        pass


#: Profile locks kept past a teardown that left part of the CLI's process tree alive,
#: each with the PIDs that survived: those still use the app-data folder.
_RETAINED_PROFILE_LOCKS: list[tuple[int, tuple[tuple[int, str | None], ...]]] = []
_RETAINED_PROFILE_LOCKS_GUARD = threading.Lock()


def retain_profile_lock(session: object, survivors: tuple[tuple[int, str | None], ...]) -> None:
    """Keep *session*'s profile lock until every ``(pid, start token)`` in *survivors* is gone.

    A survivor whose PID now carries another start token was reaped and its number
    reused, so it is gone; an unreadable token is unknown, not a mismatch.

    :func:`release_reaped_profile_locks`, run by the next acquisition, frees it once
    the orphan sweep has reaped them. Until then a new CLI chat on the profile is
    refused as busy.
    """
    fd = getattr(session, _PROFILE_LOCK_ATTR, None)
    if fd is None:
        return
    setattr(session, _PROFILE_LOCK_ATTR, None)
    with _RETAINED_PROFILE_LOCKS_GUARD:
        _RETAINED_PROFILE_LOCKS.append((fd, survivors))


def release_reaped_profile_locks() -> None:
    """Release each retained profile lock whose survivors are all gone. Blocking."""
    from kiro_crew.session_pid import _pid_gone_or_unmanaged, _pid_start_token

    def _gone(pid: int, token: str | None) -> bool:
        if _pid_gone_or_unmanaged(pid):
            return True
        live = _pid_start_token(pid)
        return token is not None and live is not None and live != token

    with _RETAINED_PROFILE_LOCKS_GUARD:
        kept: list[tuple[int, tuple[tuple[int, str | None], ...]]] = []
        freed: list[tuple[int, tuple[tuple[int, str | None], ...]]] = []
        for fd, survivors in _RETAINED_PROFILE_LOCKS:
            gone = all(_gone(pid, token) for pid, token in survivors)
            (freed if gone else kept).append((fd, survivors))
        _RETAINED_PROFILE_LOCKS[:] = kept
    for fd, _survivors in freed:
        _unlock_and_close(fd)


def release_profile_lock(session: object) -> None:
    """Release the profile lock *session* holds, if any. Safe to call more than once.

    Called from the client's synchronous teardown, which may run on the event loop,
    and an unlock or close can wait on the filesystem, so both run on a thread of
    their own (as ``dashboard.file_api.transfer._close_off_loop`` closes a file). The
    thread is kept on *session* for its next acquisition to join.
    """
    fd = getattr(session, _PROFILE_LOCK_ATTR, None)
    if fd is None:
        return
    setattr(session, _PROFILE_LOCK_ATTR, None)
    releasing = threading.Thread(
        target=_unlock_and_close, args=(fd,), name=_UNLOCK_THREAD, daemon=True
    )
    releasing.start()
    setattr(session, _PROFILE_RELEASE_ATTR, releasing)


def _refuse(issue: str) -> AcpToolGateUnroutable:
    label = acp_tool_gate.label_for(ACP_BACKEND_AGY)
    return AcpToolGateUnroutable(
        f"{label} launch refused: {_ANSI.sub('', issue)}. {_REFUSAL_REMEDY}",
        transient=False,
        user_worded=True,
    )


class AntigravityCliLaunch(ProcessAdapter):
    """Launch ``agy acp`` on Crew's own profile, refusing its unasked routes."""

    backend = ACP_BACKEND_AGY

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Mask first, then resolve the binary, seed the profile and check the workspace."""
        session = ctx.session
        assert session is not None, "the Antigravity CLI is launched for one session"
        # The enforced-host floor and mask FIRST, before the binary lookup, so a host
        # that refuses the session never names an install command.
        hidden = await launch_mod._run_preflight_bounded(
            launch_mod._sandbox_preflight, self.backend, ctx.sandbox_mode
        )
        binary, argv, spawn_label, stderr_label = await launch_mod.resolve_self_served_launch(
            self.backend
        )
        argv = [*argv, *antigravity_cli_profile_args(ctx.home)]
        if skips_permissions(argv):
            raise _refuse(f"its argv carries --{_SKIP_PERMISSIONS}")
        issue = await asyncio.to_thread(seed_profile, ctx.home)
        # The home whose profile was just written; every prompt checks it again.
        setattr(session, PROFILE_HOME_ATTR, ctx.home)
        work_dir = ctx.work_dir or session._spawn_work_dir
        if not issue:
            issue = await asyncio.to_thread(workspace_hooks_issue, work_dir)
        if issue:
            raise _refuse(issue)
        # The check above is the first layer; the sandbox also hides the hook and
        # plugin paths a hook could later appear at. The preflight refused an
        # unsandboxed spawn.
        # shortcut: the Linux namespace sandbox cannot mount over a name absent at
        # spawn (the mask loops skip it), so a hook written mid-turn is visible there
        # until the next prompt's check; Seatbelt denies by name and the Windows
        # keeper labels it on its tick.
        hook_masks = await asyncio.to_thread(workspace_hook_masks, work_dir)
        # The mirror reads the agent spec into this session's MCP cache before
        # session/new; the CLI reads no Kiro agent file of its own.
        await session._prepare_session_mcp()
        # One live session per profile (``acquire_profile_lock``); the client's
        # ``_reset_state`` releases it when this process ends, a failed start included.
        if getattr(session, _PROFILE_LOCK_ATTR, None) is None:
            # A cancel does not stop the worker thread, so the acquisition is
            # shielded and a descriptor it returns after the cancel is released.
            acquiring = asyncio.ensure_future(
                asyncio.to_thread(
                    acquire_profile_lock, ctx.home, getattr(session, _PROFILE_RELEASE_ATTR, None)
                )
            )
            try:
                lock_fd, lock_issue = await asyncio.shield(acquiring)
            except asyncio.CancelledError:
                acquiring.add_done_callback(_release_abandoned_profile_lock)
                raise
            if lock_fd is None:
                raise _refuse(lock_issue)
            setattr(session, _PROFILE_LOCK_ATTR, lock_fd)
        # ``mode=default`` proves the asking state; nothing proves the CLI then asks
        # before every call. A call that completes with no permission request stops
        # the harness, unless it is one the CLI runs unasked by design (its
        # ``HARNESS_UNASKED_TOOL_IDS`` row).
        session._unasked_shell_tripwire = True
        del binary
        return SpawnPlan(
            argv=argv,
            spawn_label=spawn_label,
            stderr_label=stderr_label,
            extra_hidden_dirs=(*hidden, *hook_masks),
            extra_expose_files=acp_tool_gate.adapter_expose_files(self.backend, hidden),
        )

    def session_mcp_servers(self, session: ProcessSession) -> list[dict[str, Any]]:
        """The session's servers, narrowed to the transports this CLI advertised.

        Measured on 1.5.28: the CLI advertises ``{http: true}`` and accepts an
        ``sse`` element, which it then speaks streamable HTTP to (a ``POST`` of
        ``server/discover``, no event-stream ``GET``), so an SSE-only server is
        never reached. ACP's contract is that a client sends only advertised
        transports; an unknown advertisement keeps stdio only.
        """
        from kiro_crew.providers.mirrors.codex import drop_unadvertised_transports

        requested = session._antigravity_session_mcp_servers()
        init = getattr(session, "_initialize_result", None) or {}
        capabilities = init.get("agentCapabilities") if isinstance(init, dict) else None
        advertised = capabilities.get("mcpCapabilities") if isinstance(capabilities, dict) else None
        return drop_unadvertised_transports(
            list(requested), dict(advertised) if isinstance(advertised, dict) else {}
        )

    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Remove the CLI's own switches and withhold the session bus."""
        apply_antigravity_cli_env(env)
