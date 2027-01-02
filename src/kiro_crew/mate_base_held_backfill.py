"""Holding the base-held limits an earlier release dropped from a Bot off KAS.

A moved Bot's old agent can repeat a limit the worker base also holds: a
``preToolUse`` check, a permission rule, a tool setting. Only KAS runs those from the
base; elsewhere Crew fires the base's observer hooks alone. An earlier release counted
every such limit as kept by the base on every backend, so off KAS it was neither
written into the Bot's file nor held. The move, the repair and the narrowing of held
limits now judge the base on the Bot's backend (``mate_restriction_carry.carried_policy``);
:func:`backfill_one` reads each Bot an earlier release already checked once more and
holds only what that release left out, beside the hold it recorded.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)

#: The ``migrated.json`` key listing every checked Bot :func:`backfill_one` has read.
BASE_HELD_KEY = "base_held_limits_rechecked"


def _listed(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return [value] if value else []


def _rules(policy: dict[str, Any]) -> list[Any]:
    perms = policy.get("permissions")
    rules = perms.get("rules") if isinstance(perms, dict) else None
    return rules if isinstance(rules, list) else []


def _beyond(policy: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """The hooks, permission rules and tool settings of *policy* that *other* lacks,
    each compared whole."""
    out: dict[str, Any] = {}
    hooks, have = policy.get("hooks"), other.get("hooks")
    if isinstance(hooks, dict):
        have = have if isinstance(have, dict) else {}
        kept = {}
        for event, entries in hooks.items():
            rest = [e for e in _listed(entries) if e not in _listed(have.get(event))]
            if rest:
                kept[event] = rest
        if kept:
            out["hooks"] = kept
    rules = [r for r in _rules(policy) if r not in _rules(other)]
    if rules:
        out["permissions"] = {"rules": rules}
    settings, held = policy.get("toolsSettings"), other.get("toolsSettings")
    if isinstance(settings, dict):
        held = held if isinstance(held, dict) else {}
        kept_settings = {t: v for t, v in settings.items() if held.get(t) != v}
        if kept_settings:
            out["toolsSettings"] = kept_settings
    return out


def unrun_base_entries(
    base: dict[str, Any], old: dict[str, Any], backend: str | None
) -> dict[str, Any]:
    """The limits *old* repeats from the worker *base* that *backend* never runs: what
    it adds to the base there and not on KAS, each entry compared whole."""
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.mate_restriction_carry import carried_policy

    return _beyond(carried_policy(base, old, backend), carried_policy(base, old, ACP_BACKEND_KAS))


def backfill_one(
    cfg: KiroCrewConfig, base: dict[str, Any], name: str, source: str, member_id: str
) -> bool | None:
    """Hold checked Bot *name*'s :func:`unrun_base_entries` from its old agent *source*.

    Only a limit its recorded hold does not hold yet is added, beside that hold, and
    the owner is told of it (``mate_upgrade_notice.owe_another_policy_notice``).
    ``True`` when one was added; ``False`` when none is owed (KAS, nothing the base
    left out); ``None`` while it cannot be told (the backend or the old agent unread,
    a hold the gate cannot read, a hold not recorded), so a later start reads it again.
    """
    from kiro_crew.mate_config_migration import _read_ledger
    from kiro_crew.mate_held_rules import (
        HELD_KEY,
        _readable_rules,
        asks_for,
        held_sentence,
        split_policy,
    )
    from kiro_crew.mate_ledger_lock import ledger_lock
    from kiro_crew.mate_mount_repair import _old_agent
    from kiro_crew.mate_restriction_carry import _hold, worker_backend, worker_on_kiro_cli
    from kiro_crew.mate_spec_policy import applies_spec_policy
    from kiro_crew.mate_upgrade_notice import owe_another_policy_notice

    backend = worker_backend(cfg, name)
    if backend is None:
        return None
    if applies_spec_policy(backend):
        return False
    old = _old_agent(source)
    if old is None:
        return None
    unrun = unrun_base_entries(base, old, backend)
    if not unrun:
        return False
    _, held = split_policy(False, base, unrun, {})
    with ledger_lock():
        entry = (_read_ledger().get(HELD_KEY) or {}).get(name)
        if entry is not None and not (
            isinstance(entry, dict) and _readable_rules(entry.get("rules"))
        ):
            logger.warning("held Bot rules: %s's hold is unreadable; not added to", name)
            return None
        recorded = entry["rules"] if entry else []
        new = [h for h in held if h not in recorded]
        if not new:
            return False
        if not _hold(name, recorded + new, member_id=member_id):
            return None
    owe_another_policy_notice(
        name, held_sentence(new, kiro_cli=worker_on_kiro_cli(cfg, name)), held=asks_for(new)
    )
    logger.warning("held Bot rules: %s holds %d limit(s) its backend never ran", name, len(new))
    return True
