"""Background work done for one chat, run on the KAS process that chat is on.

A title, a summary, a memory consolidation of one chat's transcript is work on
that chat's behalf. Instead of the gateway-wide ``_bg`` runtime it runs on the
shared KAS process the chat itself is on: one fresh session per task, created
tool-free (the background agent, an empty MCP array), destroyed with its record
when the task ends, so no task shares context with another or with the chat.

Which process is shareable is not judged here. :func:`share_principal_of` is the
one judgement, and this asks it about the owning chat: the task joins only a
process whose key was placed in that same sharing pool. Anything else (no owner,
a process of its own, a closed or dead one, a non-KAS harness or background
backend, a failed start) answers None, and the caller keeps the ``_bg`` path it
always had.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Hashable
from typing import Any, cast

from kiro_crew.acp.chat_runtime_sharing_fabric import share_principal_of
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.runtime_ownership import table
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger(__name__)


def _lease_key(owner_session_key: str) -> str:
    """The lease-table name of an owner's background tasks: one per owner, bounded."""
    return f"{owner_session_key}#bg"


class PersonBackgroundSession:
    """One task's session on its owner's process: the handle, plus its lease.

    Reads through to the handle, so a one-liner drives it as any background
    handle; :meth:`destroy` deletes the session and its record, then gives the
    lease back, ending the process only when this was its last holder.
    """

    def __init__(self, handle: Any, runtime: Any, lease: str) -> None:
        self._handle = handle
        self._runtime = runtime
        self._lease: str | None = lease

    def __getattr__(self, name: str) -> Any:
        return getattr(self._handle, name)

    @property
    def handle(self) -> Any:
        return self._handle

    @property
    def runtime(self) -> Any:
        return self._runtime

    async def destroy(self) -> None:
        try:
            await self._handle.destroy()
        finally:
            await release_lease(self._runtime, self._lease)
            self._lease = None
            logger.info(
                "person background: session %s destroyed on pid=%s",
                getattr(self._handle, "session_id", "?"),
                getattr(self._runtime, "pid", None),
            )


async def release_lease(runtime: Any, lease: str | None) -> None:
    """Give *lease* back; end *runtime* only when it was the last holder."""
    if lease is None:
        return
    last = await table().release(lease)
    if last is not None:
        with contextlib.suppress(Exception):
            await runtime.kill(expected=True, reason="person background task (last holder)")


async def _apply_background_model(
    handle: Any, agent: str, config: Any, model: str | None = None
) -> None:
    """Put the session on *agent*'s model as the ``_bg`` runtime's start selects it.

    The process runs the owning chat's agent, so without this the task would run, and be
    billed, on whatever that process gives a new session rather than the
    background role's model (``agent.role_models.background``), read from *config*, the
    session manager's own; a *model* the caller names comes first. A pin that cannot be
    read or sent leaves the session as it is; it never fails the task.
    """
    from kiro_crew.acp.session_handle_model_selection import apply_configured_model
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    pin = ""
    try:
        # Off the loop: an "auto" pin reads the installed agent spec from disk.
        pin = await asyncio.to_thread(
            config.acp_effective_model,
            agent,
            model,
            namespace=capabilities_for(ACP_BACKEND_KAS).model_id_namespace,
        )
        await apply_configured_model(handle, pin, backend=ACP_BACKEND_KAS)
    except Exception:
        logger.warning(
            "person background: could not apply model %s to its session", pin, exc_info=True
        )


async def open_person_background(
    owner_session_key: str,
    *,
    agent: str,
    background_backend: str | None,
    config: Any,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    model: str | None = None,
) -> PersonBackgroundSession | None:
    """A fresh tool-free session on the KAS process *owner_session_key* is on, or None.

    *background_backend* is the one main runs this turn on, read by the caller from
    its session manager (``_background_spawn_backend``); only KAS joins. *config* is
    that manager's config, which the session's model is read from when *model* names none.
    """
    if not owner_session_key:
        return None
    principal = share_principal_of(owner_session_key)
    if not principal:
        return None
    if background_backend == ACP_BACKEND_KAS:
        return await _open_on_owner_process(
            owner_session_key,
            principal,
            agent=agent,
            config=config,
            start_priority=start_priority,
            model=model,
        )
    return None  # main's ``_bg`` path runs it where the background backend says


async def _open_on_owner_process(
    owner_session_key: str,
    principal: str,
    *,
    agent: str,
    config: Any,
    start_priority: StartPriority,
    model: str | None,
) -> PersonBackgroundSession | None:
    def accept(key: Hashable, runtime: Any) -> bool:
        scope = getattr(key, "trust_scope", None)
        return (
            isinstance(scope, tuple)
            and bool(scope)
            and scope[0] == principal
            and getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS
            # As ``_bg`` asks of its own process: one started looser than the setting is left.
            and not sandbox_tier_tightened(runtime.sandbox_mode, config.agent.sandbox)
        )

    placed = cast(FabricRuntimeOwnership, table()).join_holder_runtime(
        owner_session_key, _lease_key(owner_session_key), accept
    )
    if placed is None:
        return None
    runtime = placed.runtime
    try:
        # The ``_bg`` start gate, as on the background runtime: a task never holds a
        # permit a person's own session/new waits for.
        handle = await runtime.create_session(  # type: ignore[attr-defined]
            agent=agent,
            mcp_servers=[],
            start_priority=start_priority,
            bg_runtime_start=True,
        )
    except Exception:
        # A refusal (the tool-surface binding check, a dying process) costs the task
        # nothing: it runs where it always ran.
        logger.info(
            "person background: start on pid=%s failed; using the _bg runtime",
            getattr(runtime, "pid", None),
            exc_info=True,
        )
        await release_lease(runtime, placed.lease)
        return None
    except BaseException:
        await release_lease(runtime, placed.lease)
        raise
    try:
        await _apply_background_model(handle, agent, config, model)
    except BaseException:
        with contextlib.suppress(Exception):
            await handle.destroy()
        await release_lease(runtime, placed.lease)
        raise
    logger.info(
        "person background: session %s on owner %s's process pid=%s",
        getattr(handle, "session_id", "?"),
        owner_session_key,
        getattr(runtime, "pid", None),
    )
    return PersonBackgroundSession(handle, runtime, placed.lease)
