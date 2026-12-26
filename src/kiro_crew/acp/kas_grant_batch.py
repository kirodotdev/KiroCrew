"""The KAS agent batch of a local grant's session: nothing in it runs a tool unasked.

``dashboard.crew_api_grant_engine`` decides which session keys are a local grant's
and refuses the turn where no engine can be held to asking. This is the half that
reads the projected batch, so it lives with the projection: every ``allow`` rule and
every record of what Kiro Crew answers by itself is dropped from the finished batch
and every capability gets an explicit ``ask`` (:func:`held_to_asking`), and a batch
that would still decide a call by itself refuses the session
(:func:`batch_for_session`).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard import crew_api_grant_engine as grant_engine


def _kept_keys() -> frozenset[str]:
    """The Crew-only entry keys a grant's session keeps: what the spec refuses or adds.

    Its deny lists, the lists a ``denyByDefault`` shell and a ``fallbackAction:
    "deny"`` write tool refuse everything outside of, its folder hooks and its MCP
    settings. Every other :data:`kas_permissions.CREW_ONLY_ENTRY_KEYS` entry records
    what Kiro Crew answers without a person and is dropped, so a key added to that
    table later is dropped until it is named here.
    """
    from kiro_crew.acp import kas_permissions as perms

    return frozenset(
        {
            perms.CREW_SPEC_DENIES_KEY,
            perms.CREW_UNJUDGED_DENIES_KEY,
            perms.CREW_FOLDER_PRE_TOOL_KEY,
            perms.CREW_SHELL_ALLOWLIST_KEY,
            perms.CREW_WRITE_ALLOWLIST_KEY,
            perms.CREW_SETTINGS_MCP_KEY,
        }
    )


def _answered_keys() -> frozenset[str]:
    """The entry keys under which Kiro Crew records what it answers by itself."""
    from kiro_crew.acp import kas_permissions as perms

    return perms.CREW_ONLY_ENTRY_KEYS - _kept_keys()


def _tool_capabilities() -> tuple[str, ...]:
    """Every concrete KAS capability a tool call is decided under: what ``all`` stands for.

    Wider than ``kas_permissions.HOOK_GATEABLE_CAPABILITIES``, which leaves out the
    ``power``, ``context`` and ``diagnostics`` tools because no hook or ``allow`` of
    Kiro Crew's reaches them; a KAS default can still decide their calls.
    """
    from kiro_crew.acp import kas_permissions as perms

    return perms.META_CAPABILITY_EXPANSION["all"]


def _unasked(policy: Any) -> frozenset[str]:
    """The capabilities *policy* lets KAS decide without asking: no unscoped ``ask``
    or ``deny`` holds them (``kas_permissions.unprompted_capabilities``, over
    :func:`_tool_capabilities`).

    A rule with an empty ``match`` holds nothing here: whether the engine reads it
    as "every call" or as "no call" is the engine's to say, so it gets the ``ask``.
    """
    from kiro_crew.acp import kas_permissions as perms

    rules = policy.get("rules") if isinstance(policy, dict) else None
    if isinstance(rules, list):
        policy = {
            "rules": [
                r for r in rules if not (isinstance(r, dict) and "match" in r and not r["match"])
            ]
        }
    return perms._approved_under(policy, _tool_capabilities())


def _asking(rules: list[Any]) -> dict[str, Any]:
    """A policy of *rules* without its allows, asking on every capability.

    No rule is not "every call asks": a KAS default, a saved session answer or a
    user-scope rule can each decide a call without a request, and an explicit
    unscoped ``ask`` outranks all three (``kas_permissions.HOOK_GATEABLE_CAPABILITIES``).
    A capability an unscoped ``ask`` or ``deny`` already holds gets none. The shell
    ``ask`` comes with the ``UNPARSEABLE_SHELL_GUARD`` ``deny``, as a hook's does.
    """
    from kiro_crew.acp import kas_permissions as perms

    kept = [r for r in rules if isinstance(r, dict) and r.get("effect") != "allow"]
    missing = _unasked({"rules": kept})
    asks: list[dict[str, Any]] = [
        {"capability": capability, "effect": "ask"}
        for capability in _tool_capabilities()
        if capability in missing
    ]
    if not any(perms.is_unparseable_shell_guard(r) for r in kept):
        asks.append(
            {"capability": "shell", "match": [perms.UNPARSEABLE_SHELL_GUARD], "effect": "deny"}
        )
    return {"rules": [*kept, *asks]}


def held_to_asking(custom_agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*custom_agents* with nothing left that runs a tool unasked, on any entry.

    The batch holds the session's own agent, the agents its sub-agent tool may name
    and what the projection adds for a Bot's chat, each with grants of its own.
    Applied to the finished batch, so a grant from any of them is covered: every
    ``allow`` rule is dropped (a ``deny`` or ``ask`` stays), every capability gets an
    unscoped ``ask`` (:func:`_asking`), an entry with no ``permissions`` included, and
    every record of what Kiro Crew answers by itself is dropped. The input is not
    changed.
    """
    answered = _answered_keys()
    held: list[dict[str, Any]] = []
    for entry in custom_agents:
        if not isinstance(entry, dict):
            held.append(entry)
            continue
        kept = {k: v for k, v in entry.items() if k not in answered}
        permissions = kept.get("permissions")
        if permissions is None:
            kept["permissions"] = _asking([])
        elif isinstance(permissions, dict) and isinstance(permissions.get("rules"), list):
            kept["permissions"] = {**permissions, **_asking(permissions["rules"])}
        held.append(kept)
    return held


def allowing_entries(custom_agents: list[dict[str, Any]]) -> list[str]:
    """The ids of the projected agents that would still run a tool unasked.

    The check behind :func:`held_to_asking`, read from what goes to the engine: an
    ``allow`` rule, a capability no unscoped ``ask`` or ``deny`` holds (an entry with
    no ``permissions`` has none held), a ``permissions`` block of a shape this cannot
    read, or a record of what Kiro Crew answers by itself.
    """
    answered = _answered_keys()
    found: list[str] = []
    for entry in custom_agents:
        if not isinstance(entry, dict):
            found.append("")
            continue
        permissions = entry.get("permissions")
        rules = permissions.get("rules") if isinstance(permissions, dict) else None
        unreadable = permissions is not None and not isinstance(rules, list)
        allow = any(not isinstance(r, dict) or r.get("effect") == "allow" for r in rules or [])
        unprompted = not unreadable and _unasked(permissions)
        if unreadable or allow or unprompted or any(entry.get(key) for key in answered):
            found.append(str(entry.get("id", "")))
    return found


def batch_for_session(
    custom_agents: list[dict[str, Any]], agent: str, session_key: str
) -> list[dict[str, Any]]:
    """The finished batch as it goes to KAS for *session_key*: unchanged unless a grant's.

    Raises ``AcpAgentUnavailable`` when an entry of a grant's session would still run
    a tool unasked after :func:`held_to_asking`.
    """
    if not grant_engine.is_grant_session(session_key):
        return custom_agents
    held = held_to_asking(custom_agents)
    still = allowing_entries(held)
    if still:
        from kiro_crew.acp.session_handle import AcpAgentUnavailable

        raise AcpAgentUnavailable(
            grant_engine.ENGINE_REFUSAL.format(
                reason="the agent " + ", ".join(repr(s) for s in still) + " keeps a pre-approval."
            ),
            agent=agent,
        )
    grant_engine.mark_held(session_key)
    return held
