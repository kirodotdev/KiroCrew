"""Where a child ``session_create`` opens runs: its session environment.

Split from :mod:`.session_create` (the file-line cap), which calls
:func:`bind_child_environment` inside its birth-record retraction guard.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError, _audit

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: The providers whose environment a created child takes: each child gets a
#: workspace of its own there. Any other (a person's own connected computer, which
#: is picked per chat and never by a dispatcher) leaves the child on this machine.
INHERITED_PROVIDERS = frozenset({"coder", "sprites", "boxd"})


async def check_child_environment(caller_slot: Any, child_backend: str) -> None:
    """Refuse, before anything is allocated, a child :func:`bind_child_environment`
    would refuse; read-only.

    ``create_session`` runs it once it knows the child's harness, before the rate
    admission and a dry run's answer, so a caller's preflight (and the folders it
    then creates) never passes a create the bind refuses. The bind checks again
    when it writes.
    """
    await _placement(caller_slot, child_backend)


async def bind_child_environment(
    state: Any, caller_slot: Any, child: Any, child_backend: str
) -> str:
    """Bind *child* to its creator's session environment; the profile id, "" for here.

    A worker a remote chat dispatches works on the same profile as that chat:
    left unbound it would start on this machine, with this machine's files and
    shell. The child is its own owner, so it starts its own workspace rather than
    sharing its creator's (a ``spawn_run`` subagent shares it, since it ends with
    its parent's run): closing the creator then never stops or archives a
    workspace an open child still works in. A local creator's child writes nothing.

    Fails closed: a choice that cannot be read or written (503
    ``environment_unavailable``), or a child whose harness cannot run remotely
    (409 ``environment_needs_kas``) refuses the create, and the caller's
    retraction guard removes the child. It never starts here instead. Runs before
    the birth record, so no prewarm serves it locally.

    The child is published before this runs, so it holds the child's session
    switch lock from its first step to the write: the lock a first turn's cold
    start registers under, so that turn either waits for the placement or has
    already registered a session here, which refuses the bind
    (``environment_started_here``, 409) rather than recording a choice the child
    does not run on. The write runs to completion even when the create is
    cancelled, so the retraction that follows sees the row it has to drop. A
    local shell another tab opened for the child before the bind is closed once
    the row lands, as the other binds do. A written row is recorded in the SEL
    (``create_environment``): where a dispatched worker runs.
    """
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    child_key = effective_session_key(child)
    async with slot_switch_session_lock(child_key):
        return await _bind_locked(state, caller_slot, child, child_key, child_backend)


async def _bind_locked(
    state: Any, caller_slot: Any, child: Any, child_key: str, child_backend: str
) -> str:
    """:func:`bind_child_environment` under the child's session switch lock."""
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    placement = await _placement(caller_slot, child_backend)
    if placement is None:
        return ""
    choices, profile, provider = placement
    sessions = getattr(state, "sessions", None)
    if sessions is not None and sessions.has_session(child_key):
        raise SessionControlError(
            "the new session started on this machine before its session environment was bound",
            status=409,
            code="environment_started_here",
        )
    parent_key = effective_session_key(caller_slot)

    async def _write() -> str:
        await _record_placement(choices, child_key, profile, provider)
        # The child was published before this bind, so another tab may already
        # have opened a local shell for it; a connected socket is never re-checked,
        # so close it now that its commands belong in the remote workspace.
        terminals = getattr(state, "_terminal_sessions", None)
        if isinstance(terminals, dict):
            from kiro_crew.dashboard.handlers.terminal import retire_local_shells_of_chat

            await retire_local_shells_of_chat(terminals, child.key)
        return profile

    try:
        bound = await run_to_completion(_write())
    except _unreadable() as exc:
        raise _unavailable() from exc
    if bound:
        _audit(
            caller_session_key=parent_key,
            operation="create_environment",
            slot_key=str(getattr(child, "key", "") or ""),
            outcome="allowed",
            # A validated profile id ([A-Za-z0-9_-]), so it carries no secret shape.
            detail={"environment": bound},
        )
    return bound


async def _record_placement(choices: Any, child_key: str, profile: str, provider: str) -> None:
    """Write the child's own choice row: its creator's profile, itself the owner."""
    await asyncio.to_thread(choices.set, child_key, profile, provider)


def _unreadable() -> tuple[type[BaseException], ...]:
    """What a choice that cannot be read or written raises."""
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    return (SessionEnvironmentUnavailable, OSError, ValueError)


def _unavailable() -> SessionControlError:
    return SessionControlError(
        "could not give the new session its session environment",
        status=503,
        code="environment_unavailable",
    )


async def _placement(caller_slot: Any, child_backend: str) -> tuple[Any, str, str] | None:
    """``(choices store, profile id, provider)`` of the creator's environment when
    the child would run remotely, None for here: a local creator, or one on a
    provider outside :data:`INHERITED_PROVIDERS`, whose child stays here as on main.

    Raises the bind's refusals; writes nothing.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.session_environment import REMOTE_NEEDS_KAS, choices_path

    # Only KAS can fence a remote workspace (``check_remote_workspace_supported``).
    fenced = child_backend == ACP_BACKEND_KAS
    try:
        choices = SessionEnvironmentChoices(await asyncio.to_thread(choices_path))
        parent = await asyncio.to_thread(choices.resolve_choice, effective_session_key(caller_slot))
        if parent is None or parent[2] not in INHERITED_PROVIDERS:
            return None
    except _unreadable() as exc:
        raise _unavailable() from exc
    if not fenced:
        raise SessionControlError(
            f"the new session would run in a session environment, but {REMOTE_NEEDS_KAS}",
            status=409,
            code="environment_needs_kas",
        )
    profile, _owner, provider = parent
    return choices, profile, provider


async def retract_child(state: Any, child: Any) -> None:
    """Remove a child the create refused: its slot now, then its environment row.

    The slot goes first and synchronously, as the create's retraction always did.
    A row :func:`bind_child_environment` wrote for it would otherwise outlive a
    session that never existed (only ended rows are pruned). Best effort: the
    create's own error is what the caller raises.
    """
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.session_environment import choices_path

    state._slots.pop(child.key, None)
    child_key = effective_session_key(child)
    if not child_key:
        return

    def _forget() -> bool:
        choices = SessionEnvironmentChoices(choices_path())
        if choices.get(child_key) is None:
            return False
        choices.set(child_key, None)
        return True

    try:
        if await asyncio.to_thread(_forget):
            _audit(
                caller_session_key=str(getattr(child, "_created_by", "") or ""),
                operation="create_environment",
                slot_key=str(getattr(child, "key", "") or ""),
                outcome="retracted",
            )
    except Exception:  # noqa: BLE001 -- never masks the create's own error
        logger.warning(
            "create_session: could not drop %s's environment row", child_key, exc_info=True
        )
