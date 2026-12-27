"""A ``background_turn`` done for one chat, on the KAS process that chat is on.

The memory consolidation of one session's transcript (and the skill candidates it
extracts) is that session's work. :func:`person_background_for_turn` opens a fresh
background-agent session on the KAS process the session is on
(:mod:`kiro_crew.acp.person_background`) and :func:`person_background_turn` drives
one turn on it, then deletes the session and its record and records the spend as
``background_turn`` does. Anything that cannot go there answers None and keeps the
shared background session it always used.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from kiro_crew.llm_helpers import (
    _billing_stats,
    _close_cut_turn,
    _provider_label,
    background_session_model,
    provider_last_turn_usage,
    record_interaction_event,
    usage_has_billing,
)
from kiro_crew.metrics.usage_attrs import TRIGGER_SYSTEM
from kiro_crew.start_priority import StartPriority
from kiro_crew.tracing import surfaces as trace_surfaces

logger = logging.getLogger("kiro_crew.llm_helpers")


async def person_background_for_turn(
    owner_session_key: str,
    *,
    agent: str | None,
    memory_store: str,
    spawn_backend: str | None,
    sessions: Any,
    open_person: Callable[[str, StartPriority, str | None, Any, str | None], Awaitable[Any]],
) -> Any:
    """The owner's person session for a background-agent turn, or None.

    Only for the background agent, and only once its authored spec reads tool-less
    (the same pre-spawn read ``background_turn`` takes; any other answer leaves the
    repair and refusal to that path). A member store must still be a private V2
    store, as the dedicated consolidation session requires. A caller that names the
    background agent gets the model main's own start names for it.
    """
    from kiro_crew.session import BACKGROUND_AGENT  # circular import

    if not owner_session_key or (agent is not None and agent != BACKGROUND_AGENT):
        return None
    if memory_store:
        from kiro_crew.memory_stores import memory_store_version, require_memory_store

        await asyncio.to_thread(require_memory_store, memory_store)
        if memory_store_version(memory_store) != 2:
            raise ValueError("Dedicated member consolidation requires private V2 memory")
    from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

    verdict = await asyncio.to_thread(
        authored_spec_toolless_verdict, BACKGROUND_AGENT, backend=spawn_backend
    )
    if verdict is not True:
        return None
    model = await asyncio.to_thread(background_session_model) if agent is not None else None
    return await open_person(
        owner_session_key, StartPriority.BACKGROUND, spawn_backend, sessions, model
    )


async def _apply_background_effort(handle: Any, sessions: Any, agent: str) -> None:
    """Put the session on the effort main's background provider starts *agent* at:
    ``resolve_session_effort`` on the manager's own config. None resolved sends nothing;
    a level that cannot be read or sent leaves the session as it is."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.drivers.acp import apply_effort_config_option

    try:
        if level := sessions._cfg.resolve_session_effort(agent):
            advertised = handle.get_valid_effort_levels()
            await apply_effort_config_option(
                handle, level, backend=ACP_BACKEND_KAS, advertised=advertised
            )
    except Exception:
        logger.warning("person background: could not apply effort to its session", exc_info=True)


@asynccontextmanager
async def person_background_turn(
    person: Any,
    sessions: Any,
    *,
    task: str,
    agent: str | None,
    crew_log_owner: str,
    crew_log_kind: str,
    crew_log_session_key: str,
    usage_key: str,
    record_crew_log: Callable[..., None],
) -> AsyncIterator[Any]:
    """Yield a provider over *person*'s session for ONE turn, then destroy it and account."""
    from kiro_crew.agent_sdk.person_background import AcpSessionProvider
    from kiro_crew.session import BACKGROUND_AGENT  # circular import
    from kiro_crew.tracing.turn_anomalies import nobody_waits

    client = AcpSessionProvider(person.handle, person.runtime, agent=BACKGROUND_AGENT)
    stats_before = _billing_stats(client)
    turn_started = time.monotonic()
    block_completed = False  # as main's background_turn: a failed or cut block reports no event
    try:
        await _apply_background_effort(person.handle, sessions, BACKGROUND_AGENT)
        # As main's ``background_turn``: no person waits on what the turn shows.
        with trace_surfaces.root(trace_surfaces.TRIGGER_BACKGROUND), nobody_waits():
            yield client
        block_completed = True
    finally:
        turn_elapsed_ms = int((time.monotonic() - turn_started) * 1000)
        # As main's ``background_turn``: a cut turn is billed only as it ends, and a
        # cancel during that close is raised once the turn is destroyed and accounted.
        # The bill is recorded before the destroy, which a cancel can cut; the destroy
        # (the lease's release) runs on every exit, as main's release does.
        close_cancelled: asyncio.CancelledError | None = None
        try:
            try:
                await _close_cut_turn(client, task)
            except asyncio.CancelledError as exc:
                close_cancelled = exc
            usage = provider_last_turn_usage(client, since=stats_before)
            if block_completed and usage_has_billing(usage):
                # The usage the read above consumed: read again, only the last
                # attempt's live stats would be left for the event.
                record_interaction_event(client, usage_key, "background", usage=usage)
            try:
                from kiro_crew.dashboard.handlers.usage import persist_token_record_async

                if usage_has_billing(usage):
                    record_crew_log(
                        crew_log_owner,
                        crew_log_kind,
                        usage,
                        model=str(getattr(client, "served_model", "") or "").strip(),
                        provider=_provider_label(client),
                        elapsed_ms=turn_elapsed_ms,
                        sessions=sessions,
                        crew_log_session_key=crew_log_session_key,
                    )
                    await persist_token_record_async(
                        usage_key,
                        "",
                        usage,
                        _provider_label(client),
                        surface=f"bg:{task}",
                        agent=agent or BACKGROUND_AGENT,
                        elapsed_ms=turn_elapsed_ms,
                        model_source=client,
                        trigger=TRIGGER_SYSTEM,
                    )
            except Exception:
                logger.debug("person background accounting failed task=%s", task, exc_info=True)
        finally:
            try:
                await person.destroy()
            except Exception:
                logger.debug("person background teardown failed task=%s", task, exc_info=True)
        if close_cancelled is not None:
            raise close_cancelled
