"""Whether a send may run under the agent its slot already holds, or bind its own.

An owner of :mod:`kiro_crew.dashboard.chat_handlers`: its functions run on that
module's globals (see :mod:`kiro_crew.dashboard.chat_api`).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        KiroCrewConfig,
        _channel_pin_refusal,
        _ChatSlot,
        _emit_agent_assignment,
        _send_binds_agent,
        effective_session_key,
        logger,
        resolve_agent_bindings,
        resolve_session_agent_bindings,
        warm_project_agent_names,
    )


async def _agent_binding_refusal(
    request: web.Request,
    state: DashboardState,
    slot: _ChatSlot,
    agent: Any,
    message: str,
    created_in_send: bool,
) -> web.StreamResponse | None:
    """The 409 a send naming another agent than its slot's gets, or ``None``.

    An agentless slot takes the send's agent here unless it is running.
    """
    if slot.agent not in (None, ""):
        # Slot already has an agent — only reject explicit mismatches (non-empty different agent).
        # Empty agent in request means "use existing" (e.g. follow-up messages from frontend).
        # A tab this send minted holds an agent only by joining a live conversation, whose
        # agent it keeps: the request's agent neither switches it nor is refused.
        if agent and slot.agent != agent and not created_in_send:
            # Different NAMES can still be the same BINDING: slots record the
            # resolved default ALIAS at creation, while a client may send the
            # underlying kiro agent name (the E2E smoke tests do exactly this).
            # 409 only when the two names resolve to different dispatch targets.
            # Identity is EVERY dispatch-relevant binding field — kiro agent,
            # workspace, memory store, and model — because aliases configure
            # memory stores and model pins independently of workspace, and a
            # request landing in another alias's memory store is the exact
            # cross-scoping this guard exists to prevent. An unknown requested
            # name (requested_resolved=False) still 409s — the resolver would
            # silently fall back to the default, which is the same lie.
            # Resolution failure falls back to the strict name comparison
            # (fail closed), reported as its own outcome so a config-load
            # blip is not triaged as an agent-naming problem.
            same_binding = False
            resolution_failed = False
            compared_binding = (
                slot.agent,
                slot.project,
                slot.memory_store,
                effective_session_key(slot),
                slot.workspace,
                slot._app,
                slot.agent_kind,
            )
            try:
                # Config load is file IO (stat + read + jsonschema validate on a
                # cache miss), so it rides a thread like the member-slot load
                # above — never the event loop.
                _cfg = await asyncio.to_thread(KiroCrewConfig.load)
                # Resolve within the slot's PROJECT scope, exactly as dispatch
                # does (see the agent-switch path below): a project-scoped agent
                # exists only inside slot.project, so resolving without it would
                # fall back to default bindings and falsely equate a
                # project-agent slot with a request naming the default alias.
                # Keep both lookups on one captured selection and off-loop:
                # private store validation reads ownership files even on cache hits.
                await warm_project_agent_names(
                    compared_binding[1] or None, operation="api_chat", source="dashboard"
                )

                def _compare_bindings():
                    return (
                        resolve_session_agent_bindings(
                            resolve_agent_bindings,
                            _cfg,
                            compared_binding[3],
                            compared_binding[0],
                            compared_binding[1] or None,
                            agent_kind=compared_binding[6],
                        ),
                        resolve_agent_bindings(_cfg, agent, compared_binding[1] or None),
                    )

                _stored, _requested = await asyncio.to_thread(_compare_bindings)
                # Identity itself lives on ResolvedBindings, next to the field
                # set, so a new dispatch-relevant field cannot silently widen
                # this bypass. requested_resolved stays a separate caller-side
                # check: an unknown name would resolve to the default and MATCH
                # a default-bound slot, which is the lie this guard prevents.
                same_binding = _requested.requested_resolved and _stored.same_dispatch_binding(
                    _requested
                )
            except Exception:
                resolution_failed = True
                logger.warning(
                    "agent-conflict binding resolution failed; using strict name comparison",
                    exc_info=True,
                )
            if state._slots.get(slot.key) is not slot or compared_binding != (
                slot.agent,
                slot.project,
                slot.memory_store,
                effective_session_key(slot),
                slot.workspace,
                slot._app,
                slot.agent_kind,
            ):
                return web.json_response(
                    {"error": "slot changed during agent resolution", "code": "session_rebound"},
                    status=409,
                )
            if not same_binding:
                _emit_agent_assignment(
                    slot.key,
                    agent or "",
                    outcome=(
                        "denied_resolution_failed" if resolution_failed else "denied_mismatch"
                    ),
                )
                return web.json_response(
                    {"error": "slot agent mismatch", "code": "slot_agent_mismatch"}, status=409
                )
            # The one outcome of this guard that overrides a 409 boundary must be
            # auditable alongside the denials and adoptions it sits between.
            _emit_agent_assignment(slot.key, agent, outcome="allowed_same_binding")
            logger.debug(
                "agent names differ but resolve to the same binding: slot=%s stored=%s requested=%s",
                slot.key,
                slot.agent,
                agent,
            )
        else:
            logger.debug("agent match for slot=%s agent=%s", slot.key, agent)
    elif message and _send_binds_agent(agent, slot):
        # Slot has no agent — set it if not running; an empty send binds nothing.
        if slot.running:
            _emit_agent_assignment(slot.key, agent, outcome="denied_running")
            return web.json_response(
                {"error": "cannot set agent on running slot", "code": "slot_agent_running"},
                status=409,
            )
        # A slot linked to a pinned Slack channel's thread adopts only that
        # channel's agent, the same rule the switch route holds.
        pinned = _channel_pin_refusal(slot, agent, getattr(slot, "agent_kind", "") or "")
        if pinned is not None:
            return pinned
        from kiro_crew.dashboard import sandboxed_chat_send as _ss

        if _changed := await _ss.recheck(request, slot):
            return _changed
        slot.agent = agent
        _emit_agent_assignment(slot.key, agent)
    else:
        # No agent on slot, no agent in request — nothing to enforce.
        pass
    return None
