"""``session_create(mcp_servers=...)``: the create route's check of a worker's servers.

The rules live in :mod:`kiro_crew.worker_mcp_selection`; this is the one call the
create makes, before anything is allocated.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.session_control import SessionControlError
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.worker_mcp_selection import SelectionRefused

if TYPE_CHECKING:
    from kiro_crew.execution_context import ExecutionContext


#: The refusal code of a named selection whose Bot's own agent file cannot be read.
KIT_UNREADABLE_CODE = "worker_kit_unreadable"


def _child_spec(
    execution: ExecutionContext,
    backend: str,
    project_dir: Any,
    crew: str | None,
    named: bool = True,
) -> dict[str, Any] | None:
    """The spec the child will run, read as ``worker_capabilities`` reads it. An unreadable
    Bot kit is refused to a caller that named servers, as a stale mirror is. Blocking."""
    if crew:
        from kiro_crew.mate_worker import WorkerKitUnreadable, member_worker_spec

        try:
            return member_worker_spec(crew)
        except WorkerKitUnreadable as exc:
            if named:
                raise SelectionRefused(str(exc), KIT_UNREADABLE_CODE) from exc
            return None
    from kiro_crew.automated_mcp_scope import read_child_spec

    return read_child_spec(execution.template_id, backend, project_dir, named=named)


def _selected(
    raw: object,
    execution: ExecutionContext,
    backend: str,
    project_dir: Any,
    crew: str | None,
    caller_agent: str,
) -> tuple[ExecutionContext, dict[str, Any]]:
    from kiro_crew import automated_mcp_scope as scope

    return scope.child_selection(
        scope.KIND_WORKER,
        raw,
        execution,
        template=execution.template_id,
        backend=backend,
        spec=_child_spec(execution, backend, project_dir, crew, named=raw is not None),
        caller_agent=caller_agent,
        crew=crew,
    )


async def mcp_selection_for_child(
    raw: object,
    execution: ExecutionContext,
    caller: ExecutionContext | None,
    caller_slot: Any,
    project_dir: str | Path | None,
    backend: str,
    crew: str | None,
) -> tuple[ExecutionContext, dict[str, Any]]:
    """*execution* carrying the validated selection, and the reply keys that say so.

    A narrowed *caller* hands its selection to a child whose record was built afresh
    (a crew member it names), so its worker never gets more than it has. *crew* is
    the Bot whose own worker the child is (``None`` for any other child).
    With no list, the child takes ``DEFAULT_SELECTION`` when
    ``worker_mcp_selection.takes_default`` says so for *caller_slot*'s agent.
    Refused (:class:`SessionControlError`) for a malformed list, a backend outside
    the positive set (``mcp_selection_unsupported``) or a name the child's spec does
    not give (``unknown_mcp_server``); nothing is created then. With the Runtime
    Fabric off the record is kept as it is and no spec is read, as on main.
    """
    if not runtime_fabric_on():
        return execution, {}
    from kiro_crew import automated_mcp_scope as scope
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale

    # The caller's selection through the gated reader: off, nothing is inherited anew.
    inherited = (
        getattr(caller, "mcp_selection", None) if sel.selection_of(caller) is not None else None
    )
    if sel.selection_of(execution) is None and inherited is not None:
        # The caller's selection, never its grants: a grant ends with its item.
        execution = replace(
            execution,
            mcp_selection=inherited,
            mcp_granted=(),
            mcp_bare=sel.bare_of(caller),
        )
    caller_agent = str(getattr(caller_slot, "agent", "") or "")
    defaults = scope.start_default(
        scope.KIND_WORKER,
        execution.template_id,
        caller_agent=caller_agent,
        crew=crew,
    )
    if raw is None and sel.selection_of(execution) is None and defaults is None:
        # Nothing named and nothing to keep: the child's record is the one it was.
        return execution, {}
    try:
        return await asyncio.to_thread(
            _selected, raw, execution, backend, project_dir, crew, caller_agent
        )
    except sel.SelectionRefused as exc:
        raise SessionControlError(f"{exc}; nothing was created", code=exc.code) from None
    except DerivedSpecStale:
        raise SessionControlError(
            f"{sel.STALE_TEXT}; nothing was created", code=sel.STALE_CODE
        ) from None
