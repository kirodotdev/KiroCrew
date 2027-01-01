"""The launch tail's part for an app's own agents: ``agentHomeMasks`` and ``agentWritableDirs``.

:func:`resolve_app_home_masks` says what one spawn must hide and where it may write;
:func:`apply_app_home_masks` folds that into the launch request; :func:`app_agent_env`
takes the ssh-agent variables out of the agent's environment. The launch tail
(``acp.launch.launch``) calls the last two.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.platform.interfaces import SpawnIdentity

#: The variables that hand a process an agent's keys: an app's agent starts without them.
AGENT_SOCKET_ENV = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO")


@dataclass(frozen=True)
class AppHomeMasks:
    """What an app asks of one spawn of its own agent (:func:`resolve_app_home_masks`).

    ``mode`` is the tier to wrap at: the configured one, raised from ``off`` to
    ``standard`` when the app declares anything. The paths are absolute and canonical.
    ``write_dirs`` is ``None`` unless the app declares ``agentWritableDirs``: then the
    home folder, ``/tmp`` and ``/var/tmp`` are read-only except these folders.
    ``hidden_sockets`` are denied through the backend's socket control.
    """

    mode: str
    hidden_dirs: tuple[str, ...] = ()
    hidden_files: tuple[str, ...] = ()
    write_dirs: tuple[str, ...] | None = None
    declared: bool = False
    hidden_sockets: tuple[str, ...] = ()

    @property
    def masked(self) -> bool:
        """Whether this spawn runs under its app's rules."""
        return self.declared or bool(self.hidden_dirs or self.hidden_files or self.hidden_sockets)

    def wrap_options(self) -> dict[str, tuple[str, ...]]:
        """The wrap's options for this spawn, ``{}`` for none, so an older wrap is unchanged."""
        options: dict[str, tuple[str, ...]] = {}
        if self.hidden_files:
            options["extra_hidden_files"] = self.hidden_files
        if self.hidden_sockets:
            options["extra_hidden_sockets"] = self.hidden_sockets
        if self.write_dirs is not None:
            options["app_write_dirs"] = self.write_dirs
        return options


def _within(path: str, root: str) -> bool:
    return os.path.commonpath((path, root)) == root


def _agent_socket() -> str:
    """The gateway's own ssh-agent socket, canonical, or ``""`` when it names none.

    Denied by the backend's socket control wherever it sits, its folder hidden or not:
    Seatbelt's file rules on a folder do not stop a ``connect()``.
    """
    sock = os.environ.get("SSH_AUTH_SOCK", "")
    if not sock or not os.path.isabs(sock):
        return ""
    real = os.path.realpath(sock)
    try:
        return real if stat.S_ISSOCK(os.stat(real).st_mode) else ""
    except OSError:
        return ""


def _agent_socket_folder(home: str) -> str:
    """The folder holding the gateway's own ssh-agent socket, when it can be hidden alone.

    ``""`` when ``SSH_AUTH_SOCK`` is unset or relative, or its folder is not one of this
    user's own: ``/``, ``/tmp``, ``/var/tmp``, the home folder or one above it. The socket
    itself is denied either way (:func:`_agent_socket`).
    shortcut: only the socket the gateway's environment names; a second agent's socket
    elsewhere stays reachable by path. Upgrade by listing ``/tmp/ssh-*`` if one is seen.
    """
    sock = os.environ.get("SSH_AUTH_SOCK", "")
    if not sock or not os.path.isabs(sock):
        return ""
    folder = os.path.realpath(os.path.dirname(sock))
    real_home = os.path.realpath(home)
    temp_dirs = platform_compat.SHARED_TEMP_DIRS
    shared = ("/", *temp_dirs, *(os.path.realpath(d) for d in temp_dirs))
    uid = platform_compat.effective_uid()
    try:
        own = uid is not None and os.path.isdir(folder) and os.stat(folder).st_uid == uid
    except OSError:
        own = False
    if not own or folder in shared or _within(real_home, folder):
        return ""
    return folder


def _make_dir_below(real_home: str, rel: str) -> bool:
    """Create *rel* under *real_home* one part at a time, following no link.

    Each part is opened ``O_NOFOLLOW`` from the descriptor of the one above it, so a
    link anywhere below the home folder fails the entry before anything is created
    beyond it, and the folder returned is the one the declared spelling names.
    """
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(real_home, flags)
    try:
        for part in PurePosixPath(rel).parts:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _write_dirs(
    home: str, project_folder: str, listed: tuple[str, ...], tier: str, hidden: tuple[str, ...]
) -> tuple[str, ...]:
    """The session's working folder and each listed home folder, created when absent.

    A listed folder reached through a link below the home folder is left out: it is
    neither created nor writable (:func:`_make_dir_below`). So is one the operator's
    read-only layer keeps read-only (``sandbox_app_layer.configured_write_rule``), as the
    operator-only plan at *tier* with the app's *hidden* folders applies it: the plan
    would refuse it, and the gateway creates nothing there.
    """
    from kiro_crew import sandbox_plan
    from kiro_crew.sandbox_app_layer import configured_write_rule, operator_plan_writable

    darwin = sys.platform == "darwin"
    backend = sandbox_plan.BACKEND_SEATBELT if darwin else sandbox_plan.BACKEND_NAMESPACE
    request = sandbox_plan.SandboxRequest(tier=tier, backend=backend, extra_hidden_dirs=hidden)
    real_home = os.path.realpath(home)
    operator_allows = configured_write_rule(accepted=operator_plan_writable(request))
    found = []
    if project_folder and os.path.isdir(project_folder):
        found.append(os.path.realpath(project_folder))
    for rel in listed:
        target = os.path.join(real_home, rel)
        # Created now, so a tool that makes it later is not stopped by a read-only parent.
        if operator_allows(target) and _make_dir_below(real_home, rel):
            found.append(target)
    return tuple(dict.fromkeys(found))


def _kiro_crew_roots(home: str) -> tuple[str, ...]:
    """What a hide entry must never cover: the data homes and the policy files.

    The live data home (``config_dir``, wherever ``KIROCREW_HOME`` puts it, which holds
    ``security_policy.json``), the default ones under the home folder, and any policy
    file a governance variable names, all canonical.
    """
    from kiro_crew.config.paths import config_dir
    from kiro_crew.security.paths_lists import _POLICY_FILE_ENVS

    named = [os.environ.get(var, "").strip() for _leaf, var in _POLICY_FILE_ENVS]
    roots = (str(config_dir()), *(os.path.join(home, d) for d in (".kiro", ".kirocrew")))
    return tuple(dict.fromkeys(os.path.realpath(p) for p in (*roots, *named) if p))


def _refusal_for(real: str, info: os.stat_result, guarded: tuple[str, ...]) -> str:
    """Why hiding *real* would refuse the spawn, or ``""``."""
    if any(_within(real, root) or _within(root, real) for root in guarded):
        return (
            "this session runs an app's agent whose app hides a home path that resolves "
            "over Kiro Crew's own data or security policy, which the agent's sandbox must "
            "still read, so it was not started"
        )
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        return (
            "this session runs an app's agent whose app hides a file that has another hard "
            "link, which the mask cannot cover, so it was not started; remove the other "
            "link first"
        )
    if not (
        stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISSOCK(info.st_mode)
    ):
        return (
            "this session runs an app's agent whose app hides a home path that is neither a "
            "folder, a file nor a socket (a named pipe or a device), which the sandbox "
            "cannot mask, so it was not started"
        )
    return ""


def resolve_app_home_masks(
    identity: SpawnIdentity, mode: str, project_folder: str = ""
) -> AppHomeMasks:
    """What the app whose own agent *identity*'s session runs asks of this spawn.

    A session not bound to an app's agent (``apps.agent_launch.bound_app``), or bound to
    one that declares neither key, gets *mode* and nothing else: its spawn is unchanged.
    Otherwise every declared path that exists is hidden, so is the folder of the
    gateway's ssh-agent socket, and a
    configured ``off`` is raised to ``standard`` so the masks apply. With
    ``agentWritableDirs``, *project_folder* (the session's working folder) and the listed
    folders are the ones left writable. Blocking (reads the manifest, stats the paths).
    Fails closed: a bound session whose manifest cannot be read, or a host that cannot
    apply the masks, refuses the spawn (``acp.launch.SessionMaskRefused``).

    shortcut: a declared path absent at spawn is not masked, as a tier file is not; a
    sign-in created while the agent runs is in its view until its next spawn. Upgrade by
    creating an empty stand-in before spawning if an app needs that case.
    """
    from kiro_crew.acp.launch import SessionMaskRefused, _effective_tier
    from kiro_crew.apps import agent_home_masks
    from kiro_crew.sandbox import credential_mask_applies

    try:
        declared = agent_home_masks.declared_for_session(identity.session_key)
    except agent_home_masks.HomeMasksUnreadable as exc:
        raise SessionMaskRefused(
            f"this session runs an agent of the app {exc}, and Kiro Crew could not read "
            "that app's manifest to learn which home folders to hide, so it was not started"
        ) from exc
    if declared is None or not declared.active():
        return AppHomeMasks(mode=mode)
    raised = "standard" if _effective_tier(mode) == "off" else mode
    # Before any path is compared: on Windows a home path and the data home can sit on
    # two drives, which ``os.path.commonpath`` cannot compare.
    if sys.platform == "win32" or not credential_mask_applies(raised):
        # shortcut: the Windows harness mask takes no single files; it refuses here
        # until it does.
        raise SessionMaskRefused(
            "this session runs an app's agent that must not see some home folders, but "
            "this host's sandbox cannot hide them (no sandbox backend, Windows, or the "
            "gateway already runs inside a Kiro Crew sandbox), so it was not started"
        )
    home = os.path.expanduser("~")
    dirs: list[str] = []
    files: list[str] = []
    sockets: list[str] = []
    guarded = _kiro_crew_roots(home)
    for rel in declared.paths():
        real = os.path.realpath(os.path.join(home, rel))
        try:
            info = os.stat(real)
        except OSError:
            continue  # absent: nothing to bind over, as for a tier file
        refusal = _refusal_for(real, info, guarded)
        if refusal:
            raise SessionMaskRefused(refusal)
        if stat.S_ISDIR(info.st_mode):
            dirs.append(real)
        else:
            (sockets if stat.S_ISSOCK(info.st_mode) else files).append(real)
    socket_folder = _agent_socket_folder(home)
    if socket_folder:
        dirs.append(socket_folder)
    agent_socket = _agent_socket()
    if agent_socket:
        sockets.append(agent_socket)
    writable = declared.writable
    hidden = tuple(dict.fromkeys(dirs))
    return AppHomeMasks(
        mode=raised,
        hidden_dirs=hidden,
        hidden_files=tuple(dict.fromkeys(files)),
        write_dirs=(
            None
            if writable is None
            else _write_dirs(home, project_folder, writable, _effective_tier(raised), hidden)
        ),
        declared=True,
        hidden_sockets=tuple(dict.fromkeys(sockets)),
    )


async def apply_app_home_masks(
    request: Any, delegate_internal_sandbox: bool, host: Any = None
) -> tuple[Any, AppHomeMasks]:
    """*request* with the rules of its session's app folded in, and those rules.

    Applied whatever ``agent.sandbox`` says: the tier is raised from ``off`` for them, and
    the ssh-agent socket is never forwarded, whatever the operator's consent says. The
    working folder left writable is *host*'s spawn folder. A session that is not an app's
    own agent gets its request back unchanged.
    """
    from kiro_crew.acp.launch import SessionMaskRefused, kiro_internal_sandbox_enabled

    project_folder = str(getattr(host, "_spawn_work_dir", "") or "")
    masks = await asyncio.to_thread(
        resolve_app_home_masks, request.identity, request.sandbox_mode, project_folder
    )
    if not masks.masked:
        return request, masks
    if (
        sys.platform == "darwin"
        and delegate_internal_sandbox
        and await asyncio.to_thread(kiro_internal_sandbox_enabled)
    ):
        raise SessionMaskRefused(
            "this session runs an app's agent that must not see some home folders, which "
            "needs Kiro Crew's sandbox, but kiro-cli's own sandbox is on and the two cannot "
            "nest; turn kiro-cli's sandbox off so Kiro Crew's sandbox owns isolation, then "
            "start the session again"
        )
    from kiro_crew.sandbox_app_layer import exposures_outside

    hidden = tuple(dict.fromkeys((*request.extra_hidden_dirs, *masks.hidden_dirs)))
    # The adapter's own exposures stay unless the app hides their folder: the launcher
    # would restore a copy inside it (``exposures_outside``).
    home = os.path.expanduser("~")
    request = dataclasses.replace(
        request,
        sandbox_mode=masks.mode,
        extra_hidden_dirs=hidden,
        extra_expose_files=exposures_outside(request.extra_expose_files, home, masks.hidden_dirs),
        forward_ssh_auth_sock_override=False,
    )
    return request, masks


async def app_agent_env(host: Any, env: dict[str, str], masks: AppHomeMasks) -> None:
    """The app agent's environment: no agent socket. A spawn that is not an app's own
    agent is not touched.
    """
    if not masks.masked:
        return
    for name in AGENT_SOCKET_ENV:
        env.pop(name, None)
