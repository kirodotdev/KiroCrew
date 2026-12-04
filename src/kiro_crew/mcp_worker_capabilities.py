"""``worker_capabilities``: the MCP half of the before-dispatch worker lookup.

The gateway route ``GET /api/session-control/worker-capabilities``
(``dashboard/handlers/worker_capabilities.py``) resolves the worker the caller's
next ``session_create`` would open and reads its MCP servers and, for a query, the
skills in its scope; this body renders the answer as a few short sentences. Read-only.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import Tool, ToolContext

NAME = "worker_capabilities"

ROUTE = "/api/session-control/worker-capabilities"


def _names(resp: dict[str, Any], key: str) -> str:
    names = [n for n in resp.get(key) or [] if isinstance(n, str)]
    more = resp.get(f"{key}_more")
    text = ", ".join(names) or "none"
    if isinstance(more, int) and not isinstance(more, bool) and more > 0:
        text += f", +{more} more"
    return text


def _unlisted(resp: dict[str, Any]) -> int:
    """How many matching skills the worker reaches under a key the answer cannot show."""
    count = resp.get("skills_unlisted")
    return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def _skill_sentences(resp: dict[str, Any]) -> str:
    """What a query answer says about skills, after the server and tool answer.

    The skills the worker can load and how it gets one, and for an installed skill
    outside its scope, who adds it and where: a "no" for a skill always names the
    way in.
    """
    text = ""
    unlisted = _unlisted(resp)
    if resp.get("skills"):
        text += f" Skills it can load: {_names(resp, 'skills')}."
    if unlisted:
        more = "more " if resp.get("skills") else ""
        text += f" {unlisted} {more}of its skills match under a name this answer cannot show."
    if resp.get("skills") or unlisted:
        text += " Name the skill in your brief; the worker loads it itself."
    if resp.get("gateway_only_skills"):
        lacks = _names(resp, "gateway_only_skills")
        text += f" Installed here, outside your worker's skills: {lacks}."
        agent = str(resp.get("skill_agent") or "")
        if resp.get("skill_added_by") == "bot":
            text += " To add one: request_capabilities, or the user adds it in the Bot's Abilities."
        elif agent:
            text += f" To add one, the user maps it to {agent} under Customize > Custom agents > Skills."
    if resp.get("skills_unread"):
        text += " Its skills could not be read just now, so this answer covers no skill: ask again."
    return text


def render(resp: dict[str, Any], query: str = "") -> str:
    """The lookup answer as text: the server names, or a yes/no with the matches."""
    agent = str(resp.get("agent") or "")
    who = f"Worker ({agent})" if agent else "Worker"
    if not query:
        return f"{who} MCP servers: {_names(resp, 'servers')}."
    if resp.get("worker_has"):
        line = f"{who} has {query!r}: yes ({_names(resp, 'matches')})."
    elif resp.get("skills") or _unlisted(resp):
        # The yes or no is about servers and tools; a skill match is said beside it,
        # so the line never opens on a bare "no" for a skill the worker can load.
        line = f"{who} has {query!r}: no server or tool."
    else:
        line = f"{who} has {query!r}: no."
    if resp.get("gateway_only"):
        line += f" This gateway has it, your worker lacks it: {_names(resp, 'gateway_only')}."
    return line + _skill_sentences(resp)


def run_worker_capabilities(args: dict[str, Any], ctx: ToolContext) -> str:
    params = {k: str(args[k]) for k in ("agent", "backend", "query") if args.get(k)}
    path = f"{ROUTE}?{urlencode(params)}" if params else ROUTE
    try:
        resp = ctx.client.get(path, session_key=ctx.caller_key)
    except DashboardError as refused:
        return f"Error: could not read your worker's tools: {refused.error}"
    return render(resp, str(args.get("query") or "").strip())


def worker_capabilities_tool() -> Tool:
    """The ``worker_capabilities`` row, a session-control read on the strict gate."""
    return Tool(
        name=NAME,
        description=(
            "Check, BEFORE you dispatch or tell the user something is unavailable, "
            "which MCP servers and skills the worker your next session_create or "
            "work_dispatch would open has. No query: its server names. query (a "
            "server, tool or skill name or keyword, e.g. 'slack'): yes or no for "
            "its servers and tools with the matches, the skills it can load, any "
            "this gateway has that the worker lacks, and how a missing skill is "
            "added. Read-only."
        ),
        schema={
            "type": "object",
            "properties": {
                "agent": {
                    "type": "string",
                    "description": (
                        "The agent you will dispatch with, as you would pass it to "
                        "session_create. Omitted, the answer is for what session_create "
                        "with no agent opens: a Bot's chat or conducting worker gets "
                        "its Bot's worker, any other caller its own agent."
                    ),
                },
                "backend": {
                    "type": "string",
                    "description": "The worker's harness, as you would pass it to session_create.",
                },
                "query": {
                    "type": "string",
                    "description": "A server, tool or skill name or keyword to check for.",
                },
            },
        },
        run=run_worker_capabilities,
        identity="strict",
        routes=(f"GET {ROUTE}",),
    )
