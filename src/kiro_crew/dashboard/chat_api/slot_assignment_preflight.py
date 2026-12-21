"""The owner create's member-assignment preflight: the refusal the assignment would
make, asked before ``POST /api/chat/slots`` mints anything."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import KiroCrewConfig, resolve_agent_bindings


async def _check_new_slot_assignment(
    cfg: KiroCrewConfig, agent: str, agent_kind: str, project: str, memory_mode: str
) -> None:
    """Raise where the owner's member assignment of a new slot would refuse it.

    The same questions the assignment asks after the mint, with no write: the
    member's private store must still be the member's own (the
    ``member_store_ownership_holds`` check the pin makes), the agent must
    resolve, and the member identity check ``_record_explicit_agent_selection``
    makes must pass. A refusal here means the create mints, builds and files
    nothing.
    """
    from kiro_crew.dashboard.chat_persistence import (
        _member_private_selection,
        _missing_member_database_repair,
        member_store_ownership_holds,
    )
    from kiro_crew.execution_context import resolve_member_execution
    from kiro_crew.memory_stores import UnknownMemoryStore

    if agent_kind != "template":
        selected, store = _member_private_selection(agent, cfg)
        # A deleted memory.db the assignment's pin repairs is not a refusal here.
        if (
            store
            and not await asyncio.to_thread(member_store_ownership_holds, cfg, selected, store)
            and await asyncio.to_thread(_missing_member_database_repair, cfg, selected, store)
            is None
        ):
            raise UnknownMemoryStore(
                f"Bot {selected!r} does not own its private memory store; " "no session was created"
            )

    chosen = await asyncio.to_thread(
        resolve_agent_bindings,
        cfg,
        agent,
        project or None,
        validate_memory_files=False,
        selection_kind=agent_kind,
    )
    if chosen.selection_kind == "member":
        await asyncio.to_thread(
            resolve_member_execution,
            cfg,
            agent or chosen.resolved_alias,
            memory_mode=memory_mode,
            app="",
            validate_memory_files=False,
        )
