"""The gateway's approval settings as they are in force now, with no restart.

``agent.approval_mode`` decides how a channel turn's tool calls are answered (``auto``
approves what the tool gate allows, anything else asks), the sub-agent fallback for a
run with no parent, and whether a workflow the model starts asks first.
``agent.dangerously_skip_permissions`` is the declared standing YOLO grant. Both apply
with no restart.

* Every reader of the configured mode calls :func:`configured_approval_mode` when it
  decides, or holds the value through a config applier (the sub-agent manager's
  ``apply_limits``). A channel dispatcher's ``approval_mode`` is a
  :class:`LiveApprovalMode`, which reads :func:`transport_approval_mode` at each
  turn. The CLI ``--approval`` flag still wins wherever a launch gave one.
* :func:`follow_declared_grant` arms the declared grant when the key turns on and
  clears it when the key turns off, through the same ``grant_declared_yolo`` boot
  uses, so the policy ceiling and the audit apply to a live change as they do at
  start.

The value comes from the config watcher's snapshot, which keeps the settings in force
while a file is torn. While the ``agent`` section itself is degraded (present but not
an object, so it loads as defaults), a reader with a boot copy keeps that copy instead
of taking the default ``auto``. ``test_every_reader_of_approval_mode_reads_the_live_value``
pins that no reader keeps a boot or module-level copy of either key.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable, Union, overload

from kiro_crew.config import live
from kiro_crew.config.resolution import degraded_now

if TYPE_CHECKING:
    from kiro_crew.config.live import Subscription
    from kiro_crew.config.sections import AgentConfig

logger = logging.getLogger(__name__)

#: The two values ``agent.approval_mode`` takes (the ``AgentConfig`` enum).
APPROVAL_AUTO = "auto"
APPROVAL_INTERACTIVE = "interactive"

#: The config path of the declared standing grant.
DECLARED_GRANT_PATH = "agent.dangerously_skip_permissions"

#: What a dispatcher's ``approval_mode`` is given: a fixed mode, or a source read at
#: each use.
ApprovalModeSource = Union[str, Callable[[], str]]


def live_agent(fallback: Any = None) -> "AgentConfig":
    """The ``agent`` section in force now.

    The watcher's snapshot once it has adopted a config: the last ``agent`` section a
    read parsed, kept while a later read discards it. Before that (the CLI, a test, a
    gateway with no watcher), or while the snapshot holds the section as defaults no
    read has replaced (``degraded_now``), *fallback*'s section (a
    :class:`~kiro_crew.config.loader.KiroCrewConfig`, normally the boot copy) when one
    is given; with none, a fresh disk load.
    """
    snap = live.snapshot()
    if snap is not None and (fallback is None or "agent" not in degraded_now(snap)):
        return snap.agent
    if fallback is not None:
        return fallback.agent
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load().agent


def configured_approval_mode(fallback: Any = None, cli_mode: str | None = None) -> str:
    """The launch's ``--approval`` flag when it gave one, else ``agent.approval_mode`` now."""
    return cli_mode or live_agent(fallback).approval_mode


def transport_approval_mode(orch: Any) -> str:
    """A channel transport turn's mode: ``auto`` or ``interactive``.

    ``--approval yolo`` is ``auto``; otherwise the flag, else the configured mode, and
    anything that is not ``auto`` is ``interactive`` (deny by default unless a decider
    or a hook approves). *orch* is the gateway: its ``_approval_mode`` is the flag and
    its ``_cfg`` the boot copy.
    """
    cli_mode = getattr(orch, "_approval_mode", None)
    if cli_mode == "yolo":
        return APPROVAL_AUTO
    mode = configured_approval_mode(orch._cfg, cli_mode)
    return APPROVAL_AUTO if mode == APPROVAL_AUTO else APPROVAL_INTERACTIVE


class LiveApprovalMode:
    """A dispatcher's ``approval_mode``: a fixed mode, or a source read at each turn.

    Declared on the dispatcher class (``approval_mode = LiveApprovalMode()``); the
    constructor's ``self.approval_mode = approval_mode`` stores what it was given. A
    gateway passes a source that calls :func:`transport_approval_mode`, so every turn
    reads the mode in force; a test or a caller with a fixed mode passes the string.
    Unset reads as ``interactive``.
    """

    def __set_name__(self, owner: type, name: str) -> None:
        self._key = f"_{name}_source"

    @overload
    def __get__(self, obj: None, objtype: type | None = None) -> "LiveApprovalMode": ...

    @overload
    def __get__(self, obj: object, objtype: type | None = None) -> str: ...

    def __get__(self, obj: object | None, objtype: type | None = None) -> "str | LiveApprovalMode":
        if obj is None:
            return self
        source = obj.__dict__.get(self._key, APPROVAL_INTERACTIVE)
        return source() if callable(source) else source

    def __set__(self, obj: object, value: ApprovalModeSource) -> None:
        obj.__dict__[self._key] = value


def apply_declared_grant(declared: bool, launch_mode: str | None = None) -> None:
    """Make the declared grant match *declared*. BLOCKING: a profile walk and an audit.

    On, it is armed as boot arms it (``grant_declared_yolo``: permanent where the policy
    permits, else the ad-hoc duration, refused and logged where the policy forbids YOLO
    or the audit fails). Off, a grant armed from the key is cleared; an ad-hoc grant is
    left alone, and under ``--approval yolo`` (*launch_mode*) the launch's own grant is
    put back, as a boot without the key arms it.
    """
    from kiro_crew.safety_override import grant_declared_yolo, safety_override

    so = safety_override()
    if declared:
        if so.is_declared:
            return
        result = grant_declared_yolo()
        if result.active:
            logger.info(
                "Safety override enabled from config (dangerouslySkipPermissions=true, %s)",
                "no expiry" if result.ttl == 0 else f"expires in {result.ttl}s per policy",
            )
        else:
            logger.error("Safety override activation refused (policy or SEL audit failure)")
        return
    if not so.is_declared:
        return
    # The key's grant ends before the launch's own is armed: a refused arm (the policy, a
    # failed audit) then leaves no grant at all, never the one the owner withdrew.
    so.deactivate("config")
    logger.info("Safety override from config cleared (dangerouslySkipPermissions=false)")
    if launch_mode == "yolo" and not grant_declared_yolo("cli").active:
        logger.error("The --approval yolo grant was not put back (policy or SEL audit failure)")


def follow_declared_grant(launch_mode: str | None = None) -> "Subscription":
    """Apply each later change of ``agent.dangerously_skip_permissions`` at once.

    Registered once per gateway by the orchestrator (``_register_config_appliers``),
    on the path every mode shares, with the ``--approval`` flag of a launch whose boot
    arms that flag's grant. The bind defers while the ``agent`` section is degraded,
    so a section that loads as defaults never clears the grant.
    """

    async def _apply(declared: object) -> None:
        await asyncio.to_thread(apply_declared_grant, declared is True, launch_mode)

    return live.bind(DECLARED_GRANT_PATH, _apply, name=DECLARED_GRANT_PATH)
