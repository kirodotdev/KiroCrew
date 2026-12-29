"""One agent's entry in an app's ``agent_mcp_policy.json``, read so a damaged one denies.

An app's backend writes ``agent_mcp_policy.json`` into its data directory to say which MCP
servers each of its agents may reach, and the gateway applies it each time it
materializes those agents (``bridges_agents._apply_agent_mcp_policy``). An entry is::

    {"servers": {...}, "neutralize": {...}, "neutralizeAmbient": true, "prompt": "..."}

``servers`` grants a server, ``neutralize`` declares one disabled with the tools it
lists, and ``neutralizeAmbient`` (seam level 28) neutralizes every ambient server, one
the user's global MCP config gives every agent, that the entry does not grant, so the
app needs no inventory of the user's servers to deny them. It only removes reach: a
granted server and a server the agent declares itself stay, and an entry without the
key is applied exactly as before. It is a restriction, so any value but ``false`` turns
it on.

A policy the gateway cannot read is never read as granting nothing and denying nothing.
A file that is there but is not a JSON object (``unreadable_policy``), and an ``agents``
map, an agent's entry, or its ``servers`` or ``neutralize`` that is present and is not
an object (``null`` and ``[]`` included), and a grant under ``servers`` that is not an
object, all read as :data:`FAIL_CLOSED_ENTRY`: no
grant, no prompt, and every ambient server neutralized. Each is logged and recorded in
the security event log. Only an absent key declares nothing.

Neutralizing a server needs its launch from the user's global MCP config. When that
file is there but cannot be read, an entry that must switch an ambient server off
cannot name it, so the agent is not written at all (:class:`AmbientMcpUnreadable`):
it keeps the spec last written for it, the registration reports the failure for a
retry, and the refusal is a denial row (:func:`record_ambient_unreadable`).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

logger = logging.getLogger("kiro_crew.apps.bridges")

#: The entry key that neutralizes every ambient server the entry does not grant.
NEUTRALIZE_AMBIENT_KEY = "neutralizeAmbient"

#: Entry keys published after the policy file itself, with the App Kit seam level that
#: publishes each. A host below a key's level ignores it, so the adoption pin tool counts
#: a tree that names one at that level (``scripts/adoption_pin.py``).
POLICY_KEY_LEVELS: Mapping[str, int] = MappingProxyType({NEUTRALIZE_AMBIENT_KEY: 28})

#: The top-level key :func:`unreadable_policy` sets. Underscored, so no app's own key is it.
_UNREADABLE_KEY = "_unreadable"

#: What an agent whose policy cannot be read gets: no grant and every ambient server
#: neutralized.
FAIL_CLOSED_ENTRY: Mapping[str, Any] = MappingProxyType({NEUTRALIZE_AMBIENT_KEY: True})


#: Most server names one ``app_mcp_policy_applied`` event lists per list; the rest are
#: counted, so the event stays bounded however many servers the operator has.
_AUDIT_SERVER_NAMES_MAX = 20


def unreadable_policy() -> dict[str, Any]:
    """The parsed policy for a file that is there but cannot be read as an object."""
    return {_UNREADABLE_KEY: True}


def record_fail_closed(subject: str, reason: str) -> None:
    """Log and audit that *subject*'s agents were materialized with no grant.

    One ``app_mcp_policy_unreadable`` denial, written as this materialization's other
    decisions are (caller ``system``, source ``app_agent_materialization``). Best effort:
    the denial stands whether or not the row could be written.
    """
    logger.warning(
        "MCP policy for %s cannot be read (%s); no server granted and every ambient "
        "server neutralized",
        subject,
        reason,
    )
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="system",
            operation="app_mcp_policy_unreadable",
            outcome="denied",
            source="app_agent_materialization",
            resources=(
                f"{subject}: agent MCP policy {reason}; no server granted and every "
                "ambient server neutralized"
            ),
        )
    except Exception:  # noqa: BLE001 - audit must not break materialization
        logger.debug("SEL audit unavailable for an unreadable MCP policy", exc_info=True)


class AmbientMcpUnreadable(OSError):
    """The user's global MCP config is there but could not be read as an object of servers.

    An ``OSError``, so the registration treats it as the I/O failure it reports for a
    retry and leaves the agent's last written spec in place.
    """


def record_ambient_unreadable(app_name: str, agent_name: str, reason: str) -> None:
    """Log and audit that *agent_name* was not written: its switch-offs need the global file.

    One ``app_mcp_ambient_unreadable`` denial, caller ``system`` and source
    ``app_agent_materialization`` as this materialization's other decisions. *reason*
    names the failure, never the file's content. Best effort.
    """
    logger.warning(
        "App %s: agent %r not written: the global MCP config cannot be read (%s), so the "
        "ambient servers its policy switches off cannot be named",
        app_name or "?",
        agent_name,
        reason,
    )
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="system",
            operation="app_mcp_ambient_unreadable",
            outcome="denied",
            source="app_agent_materialization",
            resources=(
                f"app {app_name or '?'} agent {agent_name!r}: not written, the global MCP "
                f"config cannot be read ({reason}); the agent keeps its last written spec"
            ),
        )
    except Exception:  # noqa: BLE001 - audit must not break materialization
        logger.debug("SEL audit unavailable for an unreadable global MCP config", exc_info=True)


def _damage(policy: Mapping[str, Any], agent_name: str) -> str:
    """Why *agent_name*'s part of *policy* cannot be read, or ``""``.

    A key that is absent declares nothing; one that is present must hold an object,
    whatever its truth value, so ``null`` and ``[]`` are damage too.
    """
    if "agents" not in policy:
        return ""
    agents = policy["agents"]
    if not isinstance(agents, dict):
        return "has an agents map that is not an object"
    if agent_name not in agents:
        return ""
    entry = agents[agent_name]
    if not isinstance(entry, dict):
        return "has an entry that is not an object"
    for key in ("servers", "neutralize"):
        if key in entry and not isinstance(entry[key], dict):
            return f"has a {key} map that is not an object"
    # A grant exempts its server from ``neutralizeAmbient``, so one the merge cannot
    # apply would leave that server neither granted nor neutralized.
    if any(not isinstance(grant, dict) for grant in entry.get("servers", {}).values()):
        return "has a server grant that is not an object"
    return ""


def _bounded(names: Sequence[str]) -> str:
    shown = ", ".join(str(n) for n in names[:_AUDIT_SERVER_NAMES_MAX])
    more = len(names) - _AUDIT_SERVER_NAMES_MAX
    return f"{len(names)} [{shown}{f', +{more} more' if more > 0 else ''}]"


def record_policy_applied(
    app_name: str, agent_name: str, *, granted: Sequence[str], switched_off: Sequence[str]
) -> None:
    """Audit what an app's policy changed in what *agent_name* inherits.

    One ``app_mcp_policy_applied`` event per materialized agent whose policy mounted a
    granted server or switched one off (an explicit ``neutralize`` entry,
    ``neutralizeAmbient``, or a policy read fail-closed), written as this
    materialization's other decisions are (caller ``system``, source
    ``app_agent_materialization``). It names the app, the agent and the servers, by
    name only, the first :data:`_AUDIT_SERVER_NAMES_MAX` of each list and a count of
    the rest. Best effort: the spec is written either way.
    """
    if not granted and not switched_off:
        return
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="system",
            operation="app_mcp_policy_applied",
            outcome="ok",
            source="app_agent_materialization",
            resources=(
                f"app {app_name or '?'} agent {agent_name!r}: MCP server(s) switched off "
                f"{_bounded(switched_off)}; granted {_bounded(granted)}"
            ),
        )
    except Exception:  # noqa: BLE001 - audit must not break materialization
        logger.debug("SEL audit unavailable for an applied MCP policy", exc_info=True)


def agent_entry(
    policy: Mapping[str, Any], agent_name: str, *, record: bool = True
) -> Mapping[str, Any]:
    """*agent_name*'s entry in the parsed *policy*, or :data:`FAIL_CLOSED_ENTRY`.

    An absent ``agents`` key or agent entry, and an empty ``agents`` object, are ``{}``:
    the app declares nothing for that agent. A damaged one is the fail-closed entry, recorded here
    unless *record* is false (a second read of the same entry); a file
    :func:`unreadable_policy` stands for was recorded where it was read.
    """
    if policy.get(_UNREADABLE_KEY) is True:
        return FAIL_CLOSED_ENTRY
    damage = _damage(policy, agent_name)
    if damage:
        if record:
            record_fail_closed(f"agent {agent_name!r}", damage)
        return FAIL_CLOSED_ENTRY
    return policy.get("agents", {}).get(agent_name, {})


def neutralizes_ambient(entry: Mapping[str, Any]) -> bool:
    """Whether *entry* asks for every ambient server it does not grant to be neutralized."""
    return NEUTRALIZE_AMBIENT_KEY in entry and entry[NEUTRALIZE_AMBIENT_KEY] is not False
