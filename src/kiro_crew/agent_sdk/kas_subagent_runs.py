"""What application code reads of KAS sub-agent runs and engine children.

The agent-SDK boundary in front of ``acp.kas_parent_limits``,
``acp.session_handle_native_children`` and ``acp._dispatch``: the sub-agent manager
notes a run's parent session, the session pool asks whether a run is held to its
parents' denies, and the dashboard's engine cards bound their roster and key a
child's calls. Each function looks the ACP owner up when called, so a patch on the
owner reaches every caller.

The names in ``_OWNED`` are what the sub-agent start and turn paths read to place a
run on its parent's process (``acp.kas_subagent_sharing``,
``acp.runtime_session_registry``), and what a fabric spawn reads of the person's own
agents (``acp.kas_engine_subagents``). They are the ACP modules' own objects, read from
the owner on every import (:pep:`562`), so a patch on the owner reaches them too.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.session_handle_native_children import NATIVE_CHILD_ROSTER_CAP

if TYPE_CHECKING:
    from kiro_crew.acp.kas_engine_subagents import (
        own_agents_keep_their_servers as own_agents_keep_their_servers,
    )
    from kiro_crew.acp.kas_subagent_sharing import parent_places_capped as parent_places_capped
    from kiro_crew.acp.runtime_session_registry import (
        settled_unconfirmed_teardowns as settled_unconfirmed_teardowns,
    )

_OWNED = {
    "own_agents_keep_their_servers": "kiro_crew.acp.kas_engine_subagents",
    "parent_places_capped": "kiro_crew.acp.kas_subagent_sharing",
    "settled_unconfirmed_teardowns": "kiro_crew.acp.runtime_session_registry",
}


def note_parent(run_key: str, parent_key: str, parent_dir: str = "") -> None:
    """Record *parent_key* as the session that started the run on *run_key*."""
    from kiro_crew.acp import kas_parent_limits

    kas_parent_limits.note_parent(run_key, parent_key, parent_dir)


def run_is_held(run_key: str, agent: str, run_dir: str = "") -> bool:
    """Whether the run on *run_key*, on *agent* in *run_dir*, is held to a parent
    agent's denies."""
    from kiro_crew.acp import kas_parent_limits

    return bool(kas_parent_limits.run_is_held(run_key, agent, run_dir))


def liveness_key(tool_call_id: object) -> str:
    """The bounded key the transport keeps a tool call's liveness under."""
    from kiro_crew.acp import _dispatch

    return _dispatch.liveness_key(tool_call_id)


def __getattr__(name: str) -> Any:
    """Read *name* from the ACP module that owns it."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)


__all__ = [
    "NATIVE_CHILD_ROSTER_CAP",
    "liveness_key",
    "note_parent",
    "own_agents_keep_their_servers",
    "parent_places_capped",
    "run_is_held",
    "settled_unconfirmed_teardowns",
]
