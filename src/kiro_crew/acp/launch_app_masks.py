"""The launch tail's part for an app's own agents: the app's home masks (``agentHomeMasks``).

:func:`resolve_app_home_masks` says what one spawn must hide; :func:`apply_app_home_masks`
folds that into the launch request; :func:`app_aws_env` points the agent at its app's AWS
profile. The launch tail (``acp.launch.launch``) calls the last two.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import sys
from dataclasses import dataclass
from typing import Any

from kiro_crew.platform.interfaces import SpawnIdentity


@dataclass(frozen=True)
class AppHomeMasks:
    """What an app's ``agentHomeMasks`` asks of one spawn (:func:`resolve_app_home_masks`).

    ``mode`` is the tier to wrap at: the configured one, raised from ``off`` to
    ``standard`` when the app declares masks. The paths are absolute and canonical.
    """

    mode: str
    hidden_dirs: tuple[str, ...] = ()
    hidden_files: tuple[str, ...] = ()
    aws_profile: str = ""

    @property
    def masked(self) -> bool:
        """Whether this spawn hides anything for its app."""
        return bool(self.hidden_dirs or self.hidden_files)

    def wrap_options(self) -> dict[str, tuple[str, ...]]:
        """The wrap's file option, ``{}`` without files, so an older wrap is unchanged."""
        return {"extra_hidden_files": self.hidden_files} if self.hidden_files else {}


def resolve_app_home_masks(identity: SpawnIdentity, mode: str) -> AppHomeMasks:
    """The home masks of the app whose own agent *identity*'s session runs.

    A session not bound to an app's agent (``apps.agent_launch.bound_app``), or bound to
    one that declares no ``agentHomeMasks``, gets *mode* and nothing else: its spawn is
    unchanged. Otherwise every declared path that exists is hidden, ``~/.aws`` too when
    the app names an AWS profile, and a configured ``off`` is raised to ``standard`` so
    the masks apply. Blocking (reads the manifest, stats the paths). Fails closed: a
    bound session whose manifest cannot be read, or a host that cannot apply the masks,
    refuses the spawn (``acp.launch.SessionMaskRefused``).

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
    if declared is None or not declared.paths():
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
    raised = "standard" if _effective_tier(mode) == "off" else mode
    if sys.platform == "win32" or not credential_mask_applies(raised):
        # shortcut: the Windows harness mask takes no single files; it refuses here
        # until it does.
        raise SessionMaskRefused(
            "this session runs an app's agent that must not see some home folders, but "
            "this host's sandbox cannot hide them (no sandbox backend, Windows, or the "
            "gateway already runs inside a Kiro Crew sandbox), so it was not started"
        )
    return AppHomeMasks(
        mode=raised,
        hidden_dirs=tuple(dict.fromkeys(dirs)),
        hidden_files=tuple(dict.fromkeys(files)),
        aws_profile=declared.aws_profile,
    )


async def apply_app_home_masks(
    request: Any, delegate_internal_sandbox: bool
) -> tuple[Any, AppHomeMasks]:
    """*request* with the home masks of its session's app folded in, and those masks.

    Applied whatever ``agent.sandbox`` says: the tier is raised from ``off`` for them. A
    session that is not an app's own agent gets its request back unchanged.
    """
    from kiro_crew.acp.launch import SessionMaskRefused, kiro_internal_sandbox_enabled

    masks = await asyncio.to_thread(resolve_app_home_masks, request.identity, request.sandbox_mode)
    if (
        masks.masked
        and sys.platform == "darwin"
        and delegate_internal_sandbox
        and await asyncio.to_thread(kiro_internal_sandbox_enabled)
    ):
        raise SessionMaskRefused(
            "this session runs an app's agent that must not see some home folders, which "
            "needs Kiro Crew's sandbox, but kiro-cli's own sandbox is on and the two cannot "
            "nest; turn kiro-cli's sandbox off so Kiro Crew's sandbox owns isolation, then "
            "start the session again"
        )
    if masks.mode != request.sandbox_mode or masks.hidden_dirs:
        hidden = tuple(dict.fromkeys((*request.extra_hidden_dirs, *masks.hidden_dirs)))
        request = dataclasses.replace(request, sandbox_mode=masks.mode, extra_hidden_dirs=hidden)
    return request, masks


async def app_aws_env(host: Any, env: dict[str, str], masks: AppHomeMasks) -> None:
    """Point the app's agent at the one AWS profile its app names; ``~/.aws`` is hidden."""
    if not masks.aws_profile:
        return
    from kiro_crew.apps.agent_home_masks import aws_profile_env

    env.pop("AWS_DEFAULT_PROFILE", None)
    env.update(
        await host._to_thread_guarding_sandbox(
            aws_profile_env, masks.aws_profile, host._scratch_dir
        )
    )
