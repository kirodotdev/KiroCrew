"""Composition of process-local Task registries for a Session candidate.

Each call creates independent state; no global registry or persisted grants.
Imports are deferred to keep Session's data definitions lightweight.
"""
from typing import Any

def new_agent_registry() -> Any:
    from ..runtime.agent_runtime import AgentRegistry
    return AgentRegistry()

def new_team_registry() -> Any:
    from ..runtime.agent_team import AgentTeamRegistry
    return AgentTeamRegistry()

def session_task_state(*, crew_managed: bool = False) -> dict[str, Any]:
    # Crew already owns team management; do not allocate its shadow board.
    return {"agent_registry": new_agent_registry(),
            "team_registry": None if crew_managed else new_team_registry()}
