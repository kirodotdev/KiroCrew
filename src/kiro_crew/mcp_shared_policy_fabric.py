"""The runtime fabric's half of :mod:`kiro_crew.mcp_shared_policy`: whose rules a shared
server remembers, and for how long. Loaded only with the switch on.

With it on one process of each Crew MCP server serves every chat, so what one chat may
call is kept here by the SESSION that read it, not by the chat's name: a chat that
switches agents keeps its name and opens a new session, whose rules are another agent's.
The key is the number of the session's gateway connection (``CallerContext.tenant_nonce``),
which the gateway mints, never uses twice and never takes from a client.

An entry ends with its session (:func:`session_ended`), is left unread once a claim names
the connection for another chat, and is bounded by :data:`SESSION_RULES_MAX`. A read that
outlives its session leaves one entry that only the bound drops; nothing can reach it.

A read that got no answer is kept the same way, so it refuses its own session's calls and
no other's. How the gateway is asked and what each of its answers means stay in
``mcp_shared_policy._resolve_tool_policy``.
"""

from __future__ import annotations

import collections
import threading
from typing import NamedTuple

from kiro_crew import mcp_shared_policy  # read per call: the facade patches its names there
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_shared_policy import ToolPolicy

#: The sessions one process keeps, past any fleet one gateway runs: a session pushed out
#: reads again on its next call. An entry is a few tool names.
SESSION_RULES_MAX = 4096


class _Kept(NamedTuple):
    """What one session's read ended in, and the chat its connection spoke for then."""

    session_key: str
    policy: ToolPolicy
    #: When a read that got no answer may be tried again; ``None`` for rules that were read.
    retry_at: float | None


#: Connection number -> what its session read, the longest unused first.
_rules: "collections.OrderedDict[str, _Kept]" = collections.OrderedDict()

#: Lists run on pool threads beside the read loop. Never held across a gateway read.
_lock = threading.Lock()


def known(caller: CallerContext) -> ToolPolicy | None:
    """*caller*'s rules as its session read them, or ``None`` when it has to ask."""
    with _lock:
        kept = _rules.get(caller.tenant_nonce)
        if kept is None or kept.session_key != caller.session_key:
            return None
        _rules.move_to_end(caller.tenant_nonce)
    if kept.retry_at is not None:
        if mcp_shared_policy.time.monotonic() >= kept.retry_at:
            return None
        # As main's failure window answers the one chat its process serves.
        mcp_shared_policy.sel().log_api_access(
            caller=caller.session_key,
            operation="tool_policy.negative_cache_hit",
            outcome="unresolved",
            source="mcp_shared",
            resources=f"reason={kept.policy.unresolved}",
            error=kept.policy.detail,
        )
    return kept.policy


def session_rules(caller: CallerContext) -> ToolPolicy:
    """*caller*'s rules: as its session read them, else read now and kept for it."""
    policy = known(caller)
    return policy if policy is not None else _read(caller)[1]


def listed_rules(caller: CallerContext) -> ToolPolicy:
    """*caller*'s rules read again for a tool list, and its later calls follow this read.

    What ``mcp_shared_listing._listing_policy`` is for: when the read gets no answer, the
    session keeps the rules it has and the list goes without ``command_picture``. No other
    chat's failed read answers here.
    """
    answer, kept = _read(caller)
    return kept._replace(command_picture=False) if answer.unresolved else answer


def _read(caller: CallerContext) -> tuple[ToolPolicy, ToolPolicy]:
    """Ask the gateway: its answer, and the rules the session's calls follow after it."""
    policy = mcp_shared_policy._resolve_tool_policy(
        caller.session_key, caller_token=caller.session_token, ignore_negative_cache=True
    )
    retry_at: float | None = None
    if policy.unresolved == "resolution_failed":
        retry_at = (
            mcp_shared_policy.time.monotonic() + mcp_shared_policy._NEGATIVE_CACHE_PROBE_INTERVAL
        )
    with _lock:
        kept = _rules.get(caller.tenant_nonce)
        if (
            policy.unresolved
            and kept is not None
            and kept.session_key == caller.session_key
            and kept.retry_at is None
        ):
            return policy, kept.policy  # read before, or by another request meanwhile
        if policy.unresolved and retry_at is None:
            # The gateway answered about this one call: the next one asks again.
            return policy, policy
        _rules[caller.tenant_nonce] = _Kept(caller.session_key, policy, retry_at)
        _rules.move_to_end(caller.tenant_nonce)
        while len(_rules) > SESSION_RULES_MAX:
            _rules.popitem(last=False)
    return policy, policy


def session_ended(nonce: str) -> None:
    """Drop what the session on connection *nonce* read: it has ended."""
    with _lock:
        _rules.pop(nonce, None)
