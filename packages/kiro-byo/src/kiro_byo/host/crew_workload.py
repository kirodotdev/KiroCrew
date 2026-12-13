"""Shared read-only classification of Crew background workload envelopes.

Language/routing hints only, not a host identity or permission grant.
"""
from __future__ import annotations
import re
from typing import Any

# RC5 extractor wraps the actual document chunk with matching random markers.
# This is a language-policy hint only, never evidence for tool authorization.
_CHUNK = re.compile(r"^<<<BEGIN_UNTRUSTED_CHUNK_([0-9a-f]{32})>>>\r?\n(.*?)\r?\n<<<END_UNTRUSTED_CHUNK_\1>>>[ \t]*\r?$", re.M | re.S)


def knowledge_source_text(prompt: str) -> str:
    matches = list(_CHUNK.finditer(str(prompt or "")))
    return matches[0].group(2) if len(matches) == 1 else ""


def background_workload(agent: Any, prompt: str) -> str:
    role = getattr(agent, "agent_id", "")
    if (role not in {"kirocrew-knowledge", "kirocrew-lite"}
            or not getattr(agent, "explicit_zero_tools", False)
            or getattr(agent, "allowed_tools", ())):
        return "chat"
    if role == "kirocrew-knowledge" or knowledge_source_text(prompt):
        return "knowledge.extract"
    return "background"




def commercial_turn_purpose(session: Any, *, role: str = "lead", workload: str | None = None) -> str:
    """Classify the existing interactive lead path, never grant product entitlement.

    Crew's confirmed canonical channel is required. Utility identity, delegated
    roles and unknown/pending Crew metadata are independent negative evidence.
    Generic ACP clients retain their existing direct-chat behavior.
    """
    from .crew_session_options import options_for
    from .crew_orchestration_boundary import crew_agent_role
    host = options_for(session)
    agent_id = getattr(getattr(session, "agent", None), "agent_id", "")
    link = getattr(session, "host_work_link", None)
    if (role != "lead" or (workload if workload is not None else getattr(session, "active_workload", "chat")) != "chat"
            or getattr(session, "active_utility_purpose", "")
            or getattr(session, "host_options_pending", False)
            or agent_id in {"kirocrew-lite", "kirocrew-knowledge"}
            or crew_agent_role(agent_id) or host.orchestration_role or host.side_read_only
            or (isinstance(link, dict) and link.get("taskId") and link.get("role") in {"conductor", "worker", "background"})):
        return "unspecified"
    if not host.crew_managed or (host.confirmed and host.attribution_channel in {"dashboard", "thread", "cli"}):
        return "interactive_agent"
    return "unspecified"
