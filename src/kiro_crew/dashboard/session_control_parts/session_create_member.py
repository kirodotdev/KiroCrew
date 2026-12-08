"""Which crewmate's own store a ``session_create`` caller runs on.

Split from :mod:`.session_create` (the file-line cap); that module re-exports
the name, so it stays the import path callers use.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.execution_context import ExecutionContext, member_config_for_id


def _store_s_crewmate(cfg: KiroCrewConfig, caller_execution: ExecutionContext) -> Any | None:
    """The crewmate whose own store *caller_execution* runs on, or ``None``.

    A crewmate's worker runs as a template, so :func:`_dispatching_crewmate`
    does not name it, but its attested record keeps the crewmate's id (or, for
    an id-less crewmate, its selection) and store. Only the workspace is read
    from the answer: the child then runs where its worker runs, on the same
    store. A store that is not that crewmate's own answers ``None``.
    """
    from kiro_crew.memory_stores import require_member_memory_store

    try:
        if caller_execution.member_id is not None:
            alias, record = member_config_for_id(cfg, caller_execution.member_id)
        elif caller_execution.selection_kind == "member":
            alias = caller_execution.selection_name
            record = cfg.agents.get(alias)
        else:
            return None
        if record is None:
            return None
        store = require_member_memory_store(cfg, alias, require_directory=False)
    except Exception:  # noqa: BLE001 - a missing or ambiguous member is "no crewmate"
        return None
    return record if store == caller_execution.store.store_id else None
