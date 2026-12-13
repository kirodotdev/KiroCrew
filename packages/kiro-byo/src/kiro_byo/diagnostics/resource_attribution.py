"""Cardinal resource attribution: positive metadata, never prompt inference.

A Crew Agent identity describes a role, not necessarily the business subtype.
No correlation by model/time, no log ingestion or model requests.
"""
from __future__ import annotations
from typing import Any
import re
from ..host.crew_orchestration_boundary import crew_agent_role
from ..host.host_work_link import projected_work_link
from .utility_purpose import purpose_for_source, record_utility_purpose, PURPOSE_SOURCE

SOURCES = frozenset({'session', 'background', 'knowledge', 'conductor', 'worker',
                     'bot', 'research', 'heartbeat', 'custom_agent', 'unknown', 'cron', 'subagent', 'taskrunner', 'workflow', 'workflow_author', 'consolidation', 'side', 'thread', 'secretary', 'guest', 'dashboard_agent', 'form_decision', 'native_decision'})
# Diagnostic display/aggregation only: never substitute group for request_source.
SOURCE_GROUPS = {
    "chat": frozenset({"session", "bot", "guest", "side", "thread", "form_decision", "native_decision"}),
    "system": frozenset({"background", "secretary", "dashboard_agent"}),
    "knowledge": frozenset({"knowledge", "consolidation"}),
    "collaboration": frozenset({"conductor", "worker", "subagent"}),
    "automation": frozenset({"cron", "heartbeat", "taskrunner", "workflow", "workflow_author", "research"}),
    "unknown": frozenset({"custom_agent", "unknown"}),
}
_SOURCE_GROUP = {source: group for group, values in SOURCE_GROUPS.items() for source in values}


def source_group(source: str) -> str:
    return _SOURCE_GROUP.get(source, "unknown") if isinstance(source, str) else "unknown"


BASES = frozenset({'agent_id', 'host_role', 'host_channel', 'work_link', 'legacy_role', 'legacy_selection', 'unknown', 'decision_request'})


def attribute_session(session: Any) -> tuple[str, str, str]:
    """Source, evidence basis and optional parent session id; diagnostic only."""
    agent = getattr(getattr(session, 'agent', None), 'agent_id', '')
    link = projected_work_link(getattr(session, 'host_work_link', {}))
    parent = link.get('parentSessionId', '')
    options = getattr(session, 'host_options', None)
    channel = getattr(options, 'attribution_channel', '')
    channel_sources = {'cron': 'cron', 'subagent': 'subagent', 'taskrunner': 'taskrunner', 'workflow': 'workflow', 'workflow_pool': 'workflow', 'workflow_author': 'workflow_author', 'consolidation': 'consolidation', 'heartbeat': 'heartbeat', 'secretary': 'secretary', 'side': 'side', 'thread': 'thread'}
    # A verified utility purpose is more specific than a shared lite agent/channel.
    # Never override a concrete automation/collaboration/dialogue channel.
    purpose = record_utility_purpose(getattr(session, "active_utility_purpose", ""))
    if (getattr(options, "confirmed", False) is True
            and agent in {"kirocrew-lite", "kirocrew-knowledge"}
            and channel in ("", "background", "consolidation")
            and purpose in PURPOSE_SOURCE):
        return PURPOSE_SOURCE[purpose], 'host_channel', parent
    if getattr(options, 'confirmed', False) is True and isinstance(channel, str) and channel in channel_sources:
        return channel_sources[channel], 'host_channel', parent
    # A generic background channel must not mask a more specific agent/role.
    explicit = {'kirocrew-lite': 'background', 'kirocrew-knowledge': 'knowledge',
                'kirocrew-research': 'research', 'kirocrew-heartbeat': 'heartbeat', 'kirocrew-guest': 'guest', 'kirocrew-dashboard-author': 'dashboard_agent', 'kirocrew-dashboard-manager': 'dashboard_agent'}
    if isinstance(agent, str) and agent in explicit:
        return explicit[agent], 'agent_id', parent
    role = getattr(options, 'orchestration_role', '')
    if getattr(options, 'confirmed', False) is True and role in ('bot', 'conductor', 'worker'):
        return role, 'host_role', parent
    role = crew_agent_role(agent)
    if role:
        return role, 'agent_id', parent
    if link.get('role') in ('worker', 'conductor', 'background'):
        return link['role'], 'work_link', parent
    if getattr(options, 'confirmed', False) is True and channel == 'background':
        return 'background', 'host_channel', parent
    if agent == 'kirocrew' or link.get('role') == 'session':
        return 'session', 'agent_id' if agent == 'kirocrew' else 'work_link', parent
    if not agent and getattr(options, 'confirmed', False) is True and channel in {'dashboard', 'cli'}:
        return 'session', 'host_channel', parent
    if isinstance(agent, str) and agent:
        return 'custom_agent', 'agent_id', parent
    return 'unknown', 'unknown', parent


# Shape policies belong to conversation and collaboration, never utility calls.
FORM_SOURCES = frozenset({'session', 'bot', 'guest', 'side', 'thread', 'conductor', 'worker', 'subagent'})


def form_admission(session: Any) -> tuple[bool, str]:
    """Return the form-scope decision and its enumerated evidence.

    Scope selection only; this is not permission or commercial admission.
    The reason strings are stable diagnostics consumed by ACP ingress evidence.
    """
    source, _, _ = attribute_session(session)
    # User-requested policy: forms are no longer restricted by source. Every
    # Crew scenario (background, knowledge-channel, cron, workflow, heartbeat,
    # consolidation, custom agents, etc.) now receives a form, like interactive
    # chat; the owner accepts the extra token cost and may pin a concrete model
    # per task instead. The two zero-tool Crew utility agents stay exempt
    # because they run without tools by design. Scope selection only; not
    # permission or commercial admission.
    if getattr(getattr(session, 'agent', None), 'agent_id', '') in {'kirocrew-lite', 'kirocrew-knowledge'}:
        return False, 'crew_utility_agent'
    return True, 'form_source' if source in FORM_SOURCES else 'form_unrestricted'


def session_form_allowed(session: Any) -> bool:
    """Scope selection only; this is not permission or commercial admission."""
    return form_admission(session)[0]


def record_attribution(row: dict[str, Any]) -> tuple[str, str]:
    """Read old records without inventing a role from selection/model/time."""
    source, basis = row.get('request_source'), row.get('request_source_basis')
    if isinstance(source, str) and source in SOURCES and isinstance(basis, str) and basis in BASES:
        return source, basis
    if row.get('is_background_role') is True:
        return 'background', 'legacy_role'
    if row.get('selection_source') == 'knowledge_model':
        return 'knowledge', 'legacy_selection'
    return 'unknown', 'unknown'


def record_form(row: dict[str, Any]) -> dict[str, str]:
    """Execution-time form evidence, independent of source and current config.

    Utility records have no form attribution. Keep raw history unchanged;
    never infer from model names, current configuration or requested forms.
    """
    def identity(pack: Any, policy: Any) -> bool:
        return (all(isinstance(v, str) and re.fullmatch(r"[a-z0-9_-]{1,64}", v)
                    for v in (pack, policy))
                and pack != "core" and policy not in {"concrete", "unknown", "auto"})

    source, _ = record_attribution(row)
    # Preserve the raw historical journal, but do not attribute utility usage
    # to a form in current dashboards. Unknown legacy records with no source
    # field retain their original evidence unless explicitly background-routed.
    if (source not in FORM_SOURCES and (source != "unknown" or "request_source" in row)
            or row.get("is_background_role") is True
            or row.get("selection_source") == "form_decision"
            or str(row.get("selection_source", "")).startswith(("background_type", "background_auto"))):
        return {"kind": "none", "pack": "", "policy": "", "basis": "not_applicable"}
    pack, policy = row.get("mode_pack"), row.get("mode_type")
    if identity(pack, policy):
        return {"kind": "form", "pack": pack, "policy": policy, "basis": "turn_route"}
    if (row.get("selection_kind") == "concrete" and row.get("mode_type") in (None, "", "concrete")
            and not row.get("mode_pack") and not row.get("background_mode_pack") and not row.get("background_mode_type")):
        return {"kind": "direct", "pack": "", "policy": "", "basis": "concrete_selection"}
    return {"kind": "unknown", "pack": "", "policy": "", "basis": "unknown"}


def public_attribution(row: dict[str, Any]) -> dict[str, Any]:
    source, basis = record_attribution(row)
    return {**row, "request_source": source, "request_source_basis": basis,
            "request_source_group": source_group(source),
            "request_form": record_form(row),
            "request_utility_purpose": purpose_for_source(row.get("request_utility_purpose"), source)}
