"""``POST /api/spawn``'s ``mcp_servers``: the MCP servers a sub-agent run carries.

The rules are :mod:`kiro_crew.automated_mcp_scope`'s (kind ``subagent``); this is the
one call the spawn route makes, after the run's execution record is derived and before
anything is spawned. A refusal is answered before the manager counts the submission.
"""

from __future__ import annotations

import asyncio
from typing import Any, NamedTuple

from aiohttp import web

#: Most left-out names the receipt spells out.
_NOTE_NAMES = 12


def _scoped(raw: object, execution: Any, agent: str, backend: str | None, cwd: str) -> Any:
    """``(execution, receipt)`` for the run. Blocking (config and spec reads)."""
    from kiro_crew import automated_mcp_scope as scope
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mate_worker import subagent_start_backend

    template = agent or execution.template_id
    start_backend = subagent_start_backend(KiroCrewConfig.load(), execution, backend)
    spec = scope.read_child_spec(template, start_backend, cwd or None, named=raw is not None)
    return scope.child_selection(
        scope.KIND_SUBAGENT,
        raw,
        execution,
        template=template,
        backend=start_backend,
        spec=spec,
    )


def turn_is_a_persons_own(slot: Any) -> bool:
    """Whether *slot*'s running turn is one a person typed from the dashboard.

    The owner's or a Shared Crew teammate's alike (``_turn_user_sent``): while roles
    are off every admitted person holds the owner's rights, so a sub-agent their own
    typed turn starts keeps every server, as the owner's does and as every spawn does
    on main. A loop or cron wake, an app or card injection, a ``session_send`` and a
    sub-agent's completion never set the mark, and a messaging-channel turn or steer
    narrows it. The owner-only surfaces (override cards, Approve-for-me, the
    crew-scoped reads) keep ``deny_override.turn_is_owners``.
    """
    if getattr(slot, "_turn_user_sent", False) is not True:
        return False
    return not (
        getattr(slot, "_turn_channel_origin", False)
        or getattr(slot, "_turn_channel_narrowed", False)
    )


class Caller(NamedTuple):
    """Who sent a spawn request: its session, the parent it names, its turn on arrival."""

    session: str
    parent: str
    turn: Any


async def _keeps_every_server(state: Any, execution: Any, caller: Caller) -> bool:
    """Whether the run is a person's own typed turn's, in their own unnarrowed chat."""
    from kiro_crew.agent_sdk.kas_subagent_runs import own_agents_keep_their_servers
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key

    if caller.turn is None or caller.parent != caller.session:
        return False
    if state.sessions.turn_token(caller.session) != caller.turn:
        return False
    slot = state.get_slot(dashboard_slot_key(caller.session))
    if slot is None or not turn_is_a_persons_own(slot) or execution.mcp_selection is not None:
        return False
    return await asyncio.to_thread(
        own_agents_keep_their_servers, execution.template_id, caller.session
    )


async def scope_of_request(
    state: Any,
    raw: object,
    execution: Any,
    caller: Caller,
    *,
    agent: str,
    backend: str | None,
    cwd: str,
) -> tuple[Any, dict[str, Any], web.Response | None]:
    """:func:`spawn_mcp_scope` for a request *caller* sent, the receipt with its ``mcp_note``.

    A person's own typed turn that names no server keeps every one, as on main.
    """
    if raw is None and await _keeps_every_server(state, execution, caller):
        return execution, {}, None
    scoped, receipt, refusal = await spawn_mcp_scope(
        raw, execution, agent=agent, backend=backend, cwd=cwd
    )
    if note := receipt_note(receipt):
        receipt = {**receipt, "mcp_note": note}
    return scoped, receipt, refusal


def receipt_note(receipt: dict[str, Any]) -> str:
    """The one line a spawn tool prints for *receipt*, ``""`` for none."""
    note = receipt.get("mcp_servers_note")
    if isinstance(note, str) and note:
        return f"MCP servers: {note}"
    from kiro_crew.worker_mcp_selection import left_out_words

    words, _more = left_out_words(receipt, _NOTE_NAMES)
    if not words:
        return ""
    return (
        f"MCP servers not given to this sub-agent: {words}. Name the ones a task "
        f"needs in mcp_servers on the spawn call."
    )


async def spawn_mcp_scope(
    raw: object, execution: Any, *, agent: str, backend: str | None, cwd: str
) -> tuple[Any, dict[str, Any], web.Response | None]:
    """``(execution, receipt, refusal)`` for a run spawned with *raw* ``mcp_servers``.

    A run with nothing named on an agent the person wrote, and a Bot's run, come
    back unchanged with no receipt. *refusal* is a 400 naming the code
    (``unknown_mcp_server``, ``mcp_selection_unsupported``, ``invalid_field_type``).
    With the runtime fabric off the run comes back unchanged: main reads no
    ``mcp_servers`` on a spawn.
    """
    from kiro_crew import automated_mcp_scope as scope
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return execution, {}, None

    template = agent or execution.template_id
    if (
        raw is None
        and sel.selection_of(execution) is None
        and scope.start_default(scope.KIND_SUBAGENT, template, member=scope.run_member(execution))
        is None
    ):
        return execution, {}, None
    try:
        scoped, receipt = await asyncio.to_thread(_scoped, raw, execution, agent, backend, cwd)
    except sel.SelectionRefused as exc:
        return (
            execution,
            {},
            web.json_response(
                {"error": f"{exc}; nothing was spawned", "code": exc.code}, status=400
            ),
        )
    except DerivedSpecStale:
        return (
            execution,
            {},
            web.json_response(
                {"error": f"{sel.STALE_TEXT}; nothing was spawned", "code": sel.STALE_CODE},
                status=400,
            ),
        )
    return scoped, receipt, None
