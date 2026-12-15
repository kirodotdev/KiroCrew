"""The AWS access tool always comes back from KAS as a permission request.

A KAS ``allow`` makes the engine run a call with no request, and the default
agent's policy allows every tool of ``kirocrew-core``. An exact ``ask`` for the
one resource outranks that allow, a wider one a spec wrote, and an answer KAS
saved for the session: KAS resolves the most restrictive matching rule. The
request then reaches Kiro Crew's gate, where the hold routes it to a person.

This is the route to the gate, not the safety argument. On an engine with no
such rule the call runs unasked, finds no recorded approval, and is refused by
the gateway (``aws_vend.access``).

On a host that is not served (``aws_vend.resolve.host_is_served``) no rule is
added: nothing is handed out there, so a card could only grant nothing. The
call runs unasked and the tool refuses it with the reason and the agent's step.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.aws_vend import ACCESS_SERVER, ACCESS_TOOL

#: The KAS ``mcp`` resource of the access tool.
RESOURCE = f"{ACCESS_SERVER}/{ACCESS_TOOL}"


def with_access_ask(policy: Any) -> Any:
    """*policy* with an exact ``ask`` for the access tool, where it would run unasked.

    Added only when the policy's rules auto-approve the tool (an ``allow`` matches
    it and no ``ask`` or ``deny`` does). Any other policy already makes KAS ask or
    refuse, and is returned unchanged.
    """
    rules = policy.get("rules") if isinstance(policy, dict) else None
    if not isinstance(rules, list):
        return policy
    from kiro_crew.acp.batch_guard import _auto_approved
    from kiro_crew.acp.kas_permissions import _chunked_rules
    from kiro_crew.aws_vend.resolve import host_is_served

    if not _auto_approved(rules, RESOURCE) or not host_is_served():
        return policy

    out = dict(policy)
    out["rules"] = [*rules, *_chunked_rules("mcp", "ask", [RESOURCE])]
    return out
