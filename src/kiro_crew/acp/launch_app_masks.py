"""The launch tail's part for an app's own agents: ``agentHomeMasks`` and ``agentWritableDirs``.

:func:`resolve_app_home_masks` says what one spawn must hide and where it may write;
:func:`apply_app_home_masks` folds that into the launch request; :func:`app_agent_env`
takes the ssh-agent variables out of the agent's environment and points it at its app's
AWS profile. The launch tail (``acp.launch.launch``) calls the last two.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sys
from dataclasses import dataclass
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
    """

    mode: str
    hidden_dirs: tuple[str, ...] = ()
    hidden_files: tuple[str, ...] = ()
    aws_profile: str = ""
    write_dirs: tuple[str, ...] | None = None
    declared: bool = False

    @property
    def masked(self) -> bool:
        """Whether this spawn runs under its app's rules."""
        return self.declared or bool(self.hidden_dirs or self.hidden_files)

    def wrap_options(self) -> dict[str, tuple[str, ...]]:
        """The wrap's options for this spawn, ``{}`` for none, so an older wrap is unchanged."""
        options: dict[str, tuple[str, ...]] = {}
        if self.hidden_files:
            options["extra_hidden_files"] = self.hidden_files
        if self.write_dirs is not None:
            options["app_write_dirs"] = self.write_dirs
        return options


def _within(path: str, root: str) -> bool:
    return os.path.commonpath((path, root)) == root


def _agent_socket_folder(home: str) -> str:
    """The folder holding the gateway's own ssh-agent socket, when it can be hidden alone.

    ``""`` when ``SSH_AUTH_SOCK`` is unset or relative, or its folder is not one of this
    user's own: ``/``, ``/tmp``, ``/var/tmp``, the home folder or one above it.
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


def _write_dirs(home: str, project_folder: str, listed: tuple[str, ...]) -> tuple[str, ...]:
    """The session's working folder and each listed home folder, created when absent."""
    real_home = os.path.realpath(home)
    found = []
    if project_folder and os.path.isdir(project_folder):
        found.append(os.path.realpath(project_folder))
    for rel in listed:
        path = os.path.join(home, rel)
        try:
            # Created now, so a tool that makes it later is not stopped by a read-only parent.
            os.makedirs(path, mode=0o700, exist_ok=True)
        except OSError:
            continue
        real = os.path.realpath(path)
        if os.path.isdir(real) and _within(real, real_home):
            found.append(real)
    return tuple(dict.fromkeys(found))


def resolve_app_home_masks(
    identity: SpawnIdentity, mode: str, project_folder: str = ""
) -> AppHomeMasks:
    """What the app whose own agent *identity*'s session runs asks of this spawn.

    A session not bound to an app's agent (``apps.agent_launch.bound_app``), or bound to
    one that declares neither key, gets *mode* and nothing else: its spawn is unchanged.
    Otherwise every declared path that exists is hidden, ``~/.aws`` too when the app
    names an AWS profile, so is the folder of the gateway's ssh-agent socket, and a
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
    home = os.path.expanduser("~")
    dirs: list[str] = []
    files: list[str] = []
    for rel in declared.paths():
        path = os.path.join(home, rel)
        if not os.path.lexists(path):
            continue
        real = os.path.realpath(path)
        (dirs if os.path.isdir(real) else files).append(real)
    socket_folder = _agent_socket_folder(home)
    if socket_folder:
        dirs.append(socket_folder)
    raised = "standard" if _effective_tier(mode) == "off" else mode
    if sys.platform == "win32" or not credential_mask_applies(raised):
        # shortcut: the Windows harness mask takes no single files; it refuses here
        # until it does.
        raise SessionMaskRefused(
            "this session runs an app's agent that must not see some home folders, but "
            "this host's sandbox cannot hide them (no sandbox backend, Windows, or the "
            "gateway already runs inside a Kiro Crew sandbox), so it was not started"
        )
    writable = declared.writable
    return AppHomeMasks(
        mode=raised,
        hidden_dirs=tuple(dict.fromkeys(dirs)),
        hidden_files=tuple(dict.fromkeys(files)),
        aws_profile=declared.aws_profile,
        write_dirs=None if writable is None else _write_dirs(home, project_folder, writable),
        declared=True,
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
    hidden = tuple(dict.fromkeys((*request.extra_hidden_dirs, *masks.hidden_dirs)))
    request = dataclasses.replace(
        request,
        sandbox_mode=masks.mode,
        extra_hidden_dirs=hidden,
        forward_ssh_auth_sock_override=False,
    )
    return request, masks


async def app_agent_env(host: Any, env: dict[str, str], masks: AppHomeMasks) -> None:
    """The app agent's environment: no agent socket, and its app's AWS profile.

    ``~/.aws`` is hidden from it when its app names a profile. A spawn that is not an
    app's own agent is not touched.
    """
    if not masks.masked:
        return
    for name in AGENT_SOCKET_ENV:
        env.pop(name, None)
    if not masks.aws_profile:
        return
    from kiro_crew.apps.agent_home_masks import aws_profile_env

    env.pop("AWS_DEFAULT_PROFILE", None)
    env.update(
        await host._to_thread_guarding_sandbox(
            aws_profile_env, masks.aws_profile, host._scratch_dir
        )
    )
