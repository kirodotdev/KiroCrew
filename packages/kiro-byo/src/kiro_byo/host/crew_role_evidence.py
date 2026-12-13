"""Positive KiroCrew service-agent evidence for diagnostic Run records.

The agent projection can tell us *which spec was selected*, never which
Crew Ticket or Assignment owns it. No role hint is trusted as a permission,
model route, or scheduling signal. Unrecognized/legacy agents stay unclassified.
"""
from __future__ import annotations

from typing import Any, Mapping

from .crew_orchestration_boundary import crew_agent_role


def projected_crew_role(agent_id: Any) -> str:
    """Classify a known Crew-projected service agent without task inference."""
    return crew_agent_role(agent_id)


def crew_role_from_run_metadata(metadata: Any) -> str:
    """Only recognize our allowlisted *stored* agent identity; ignore role text."""
    if not isinstance(metadata, Mapping):
        return ""
    return projected_crew_role(metadata.get("crew_projected_agent_id"))


def projected_crew_agent_id(agent: Any) -> str:
    """Bounded positive agent profile identity at a Run's start boundary."""
    agent_id = getattr(agent, "agent_id", None)
    return agent_id if projected_crew_role(agent_id) else ""
