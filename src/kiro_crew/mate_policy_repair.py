"""Startup repair: give a moved Bot back the restrictions its old agent set.

An earlier startup migration (``mate_config_migration``) moved a Bot onto its
own file without the ``hooks``, ``permissions`` and ``toolsSettings`` of the
agent it ran on, and its notice only named them. Its worker then ran without
the old agent's deny rules, so an action that agent denied was asked, and an
``auto`` approval mode approved it.

Per moved Bot still bound to its own file, the old agent the ledger names
(``threads.<name>.from``, read as :mod:`kiro_crew.mate_mount_repair` reads it)
is compared with what the worker merged from the file keeps
(``mate_config_migration.dropped_restrictions``). When a restriction is missing,
the move's own carry runs (``mate_config_migration.carry_restrictions``): each
one the worker can keep exactly is written into the file, and each other one is
held for a person (``mate_held_rules``): the worker still starts, and no gate
approves a call it covers without a person. Its user is told once, in its chat
and, when a limit is held, on the bell (``mate_upgrade_notice.mark_policy_owed``).
Each Bot is checked once: ``migrated.json`` lists it under ``policy_checked``.
A Bot held on every call is checked once more (``held_every_call_rechecked``),
and once more for array-form hooks (``held_array_hooks_rechecked``).
Never raises.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_files import is_mate_service_agent
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mate_config import MateConfigError, mate_config_path, write_mate_spec
from kiro_crew.mate_ledger_lock import ledger_lock
from kiro_crew.mate_restriction_carry import _hold, carried_policy, carried_rows, recorded_names
from kiro_crew.mate_spec_policy import SpecPolicyUncarried, hook_names
from kiro_crew.mate_worker import merge_worker_spec, worker_additions

if TYPE_CHECKING:
    from kiro_crew.hook_event_governance import CarriedIdentity

logger = logging.getLogger(__name__)

#: The ``migrated.json`` key listing every Bot this repair has checked.
CHECKED_KEY = "policy_checked"

#: The ``migrated.json`` key listing every Bot whose every-call hold was read again.
#: An earlier release held a whole ``permissions`` block that named a bundle
#: (``policies``) beside its rules, so one deny in it made every call of that Bot
#: ask, Trust included. Each Bot holding such a limit is checked once more, and
#: keeps only what its rules still need.
RESPLIT_KEY = "held_every_call_rechecked"

#: The ``migrated.json`` key listing every Bot whose every-call hold was read again
#: for array-form hooks. An earlier release held each ``hooks`` entry written as a
#: hook document (``[{name, trigger, matcher, action, timeout}]``), so one with a
#: ``*`` matcher made every call ask. The carry writes such an entry in the object
#: form (``mate_spec_policy.object_form_hooks``), so
#: each Bot an earlier release held on every call is checked once more,
#: ``RESPLIT_KEY`` or not.
HOOKS_KEY = "held_array_hooks_rechecked"


#: The ``migrated.json`` key listing every Bot whose file was read once for the bare
#: ``ask`` rules an every-call hold wrote (:func:`_carries_hold_asks`).
ASKS_KEY = "held_asks_rechecked"


def _is_bare_ask(rule: Any) -> bool:
    """Whether *rule* is ``{"capability": c, "effect": "ask"}`` with *c* a held-limit capability."""
    from kiro_crew.mate_held_rules import _ASKABLE

    return (
        isinstance(rule, dict)
        and set(rule) == {"capability", "effect"}
        and rule.get("effect") == "ask"
        and rule.get("capability") in _ASKABLE
    )


def _carries_hold_asks(mate_file: Any) -> bool:
    """Whether *mate_file* still holds what an every-call hold wrote: a bare ask on every capability.

    That hold wrote one for each capability (``mate_held_rules.split_policy``). A file
    whose owner pruned them lacks part of the set, so its asks are the
    owner's choice and stay.
    """
    from kiro_crew.mate_held_rules import _ASKABLE

    perms = mate_file.get("permissions") if isinstance(mate_file, dict) else None
    rules = perms.get("rules") if isinstance(perms, dict) else None
    if not isinstance(rules, list):
        return False
    return set(_ASKABLE) <= {r["capability"] for r in rules if _is_bare_ask(r)}


def _file_carries_hold_asks(name: str) -> bool:
    """:func:`_carries_hold_asks` for Bot *name*'s file; False when it cannot be read."""
    try:
        doc = json.loads(mate_config_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return _carries_hold_asks(doc)


def _without_hold_asks(mate_file: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """*mate_file* without the bare ``ask`` rules an every-call hold wrote into it.

    An ``ask`` outranks an ``allow``, the user's own ``~/.kiro/settings`` rules
    included, so those asks made every call ask. They are removed only while the
    file carries the whole set the hold wrote (:func:`_carries_hold_asks`); a rule
    the old agent itself states is kept, and the carry writes back each ask still
    needed.
    """
    from kiro_crew.mate_held_rules import _ASKABLE

    if not _carries_hold_asks(mate_file):
        return mate_file
    return _without_bare_asks(mate_file, set(_ASKABLE), old)


def _without_bare_asks(
    mate_file: dict[str, Any], caps: set[str], old: dict[str, Any]
) -> dict[str, Any]:
    """*mate_file* without its bare ``ask`` rules on *caps*, keeping each one *old* states.

    *mate_file* itself when none is removed; ``permissions`` goes when nothing is left in it.
    """
    perms = mate_file.get("permissions")
    if not isinstance(perms, dict) or not isinstance(perms.get("rules"), list):
        return mate_file
    rules = perms["rules"]
    old_perms = old.get("permissions")
    old_rules = old_perms.get("rules") if isinstance(old_perms, dict) else None
    own = old_rules if isinstance(old_rules, list) else []
    kept = [r for r in rules if not (_is_bare_ask(r) and r["capability"] in caps and r not in own)]
    if len(kept) == len(rules):
        return mate_file
    out = dict(mate_file)
    if kept or set(perms) - {"rules"}:
        out["permissions"] = {**perms, "rules": kept}
    else:
        out.pop("permissions")
    return out


def _every_call_held(data: dict[str, Any]) -> set[str]:
    """The Bots whose recorded hold covers every call (``mate_held_rules.ANY``)."""
    from kiro_crew.mate_held_rules import ANY, HELD_KEY

    entries = data.get(HELD_KEY)
    return {
        name
        for name, entry in (entries.items() if isinstance(entries, dict) else ())
        if isinstance(entry, dict)
        and any(
            isinstance(r, dict) and r.get("capability") == ANY for r in entry.get("rules") or []
        )
    }


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _kept(base: dict[str, Any], old: dict[str, Any], mate_file: dict[str, Any]) -> list[str]:
    """What *old* restricts that the worker merged from *mate_file* does not keep."""
    from kiro_crew.mate_config_migration import dropped_restrictions
    from kiro_crew.mate_spec_policy import fold_shell_settings

    try:
        merged = merge_worker_spec(base, worker_additions(base, mate_file))
    except SpecPolicyUncarried:
        merged = dict(base)
    if "toolsSettings" in old:
        # Carried the way the move carries it (``carried_policy``), so a `shell`
        # entry folded into `execute_bash` is not read as a limit still missing.
        old = {**old, "toolsSettings": fold_shell_settings(old["toolsSettings"])}
    return dropped_restrictions(base, old, merged)


def _as_named(mate_file: dict[str, Any], listed: frozenset[CarriedIdentity]) -> dict[str, Any]:
    """*mate_file* with each hook's carried name only where its Bot's ``NAMES_KEY``
    rows, *listed* (``recorded_names``), list it with that event, command and matcher, as its
    worker reads the name (``agent_sdk.spec_hooks``): an entry they do not list runs by
    its number, so it is not the old agent's hook by that name. An event given one
    entry, not a list, reads as a list of it."""
    from kiro_crew.hook_event_governance import CARRIED_NAME_KEY, carried_identity

    hooks = mate_file.get("hooks")
    if not isinstance(hooks, dict):
        return mate_file

    def own(event: str, entry: Any) -> Any:
        if not isinstance(entry, dict) or CARRIED_NAME_KEY not in entry:
            return entry
        if carried_identity(event, entry) in listed:
            return entry
        return {k: v for k, v in entry.items() if k != CARRIED_NAME_KEY}

    return {
        **mate_file,
        "hooks": {
            e: [own(e, x) for x in (v if isinstance(v, list) else [v])] for e, v in hooks.items()
        },
    }


def mark_checked(name: str) -> None:
    """Record Bot *name*, moved by this release, as needing no repair (``policy_checked``)
    and none of the rechecks, which read again what an earlier release recorded."""
    from kiro_crew.mate_config_migration import _read_ledger, _write_ledger

    with ledger_lock():
        data = _read_ledger()
        for key in (CHECKED_KEY, RESPLIT_KEY, ASKS_KEY, HOOKS_KEY):
            data[key] = sorted(set(_strings(data.get(key))) | {name})
        _write_ledger(data)


def _repair_one(
    cfg: KiroCrewConfig,
    base: dict[str, Any],
    name: str,
    source: str,
    member_id: str,
    *,
    recheck: bool = False,
) -> bool | None:
    """Repair Bot *name* from its old agent *source*: whether it changed.

    *member_id* is the one :func:`restore_dropped_policy` verified the Bot by.
    ``None`` when its file or its old agent cannot be read now, or its held limits
    cannot be recorded, so a later start checks it again. The file is read and
    written under the lock an owner's edit of it takes, so neither undoes the other.
    """
    from kiro_crew.agent import agents_spec_lock
    from kiro_crew.mate_held_rules import asks_for, held_sentence
    from kiro_crew.mate_upgrade_notice import mark_policy_owed

    try:
        with agents_spec_lock(paths_mod.mate_agents_dir()):
            done = _rewrite(cfg, base, name, source, member_id, recheck=recheck)
    except OSError:
        logger.warning("crewmate policy repair: %s's file was not repaired", name, exc_info=True)
        return None
    if not isinstance(done, tuple):
        return done
    missing, held = done
    kept = sorted(set(missing) - {h["text"] for h in held})
    parts = [f"these limits apply to its worker again: {'; '.join(kept)}"] if kept else []
    if held:
        from kiro_crew.mate_restriction_carry import worker_on_kiro_cli

        parts.append(held_sentence(held, kiro_cli=worker_on_kiro_cli(cfg, name)))
    mark_policy_owed(name, "; and ".join(parts), held=asks_for(held))
    logger.warning(
        "crewmate policy repair: %s keeps %d limit(s) again, %d held for a person",
        name,
        len(kept),
        len(held),
    )
    return True


def _rewrite(
    cfg: KiroCrewConfig,
    base: dict[str, Any],
    name: str,
    source: str,
    member_id: str,
    *,
    recheck: bool = False,
) -> tuple[list[str], list[dict[str, str]]] | bool | None:
    """:func:`_repair_one`'s read and write of the file: its missing and held limits."""
    from kiro_crew.mate_config_migration import _read_ledger, carry_restrictions
    from kiro_crew.mate_held_rules import HELD_KEY, _bundle_beside_rules, policy_fingerprint
    from kiro_crew.mate_restriction_carry import carried_policy
    from kiro_crew.mate_mount_repair import _old_agent

    path = mate_config_path(name)
    try:
        mate_file = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    old = _old_agent(source)
    if not isinstance(mate_file, dict) or old is None:
        return None
    listed = recorded_names(member_id)
    missing = _kept(base, old, _as_named(mate_file, listed))
    if recheck and not (
        _bundle_beside_rules(old.get("permissions")) or isinstance(old.get("hooks"), list)
    ):
        # The every-call hold is for a limit that really cannot be carried: it stays.
        return _kept_names(name, member_id, base, old, source, mate_file, listed)
    if not missing and not recheck:
        return _kept_names(name, member_id, base, old, source, mate_file, listed)
    # On a recheck the hold is derived again from the old agent, never assumed
    # empty: a limit beside the bundle that cannot be carried is still held.
    # The asks that hold wrote are dropped too, and the carry writes back each one
    # the new hold still needs.
    start = _without_hold_asks(mate_file, old) if recheck else mate_file
    fixed, held, rows = carry_restrictions(cfg, base, name, old, start, source)
    # Keep every recorded hold until the file carries its limits. The names the carry
    # gave its hooks replace the Bot's recorded ones, before the file holds them.
    recorded: list[Any] = []
    with ledger_lock():
        if recheck:
            entries = _read_ledger().get(HELD_KEY) or {}
            recorded = entries.get(name, {}).get("rules") or []
            combined = recorded + [rule for rule in held if rule not in recorded]
        else:
            combined = held
        if not _hold(
            name,
            combined or None,
            rows,
            member_id=member_id,
            fingerprint=policy_fingerprint(carried_policy(base, old)),
        ):
            return None
    if fixed != mate_file:
        try:
            write_mate_spec(name, fixed)
        except MateConfigError:
            logger.warning("crewmate policy repair: %s's file was not written", name)
            return None
    # The file carries each unheld limit, so its hold can be dropped safely.
    if recheck and not _hold(
        name, held, member_id=member_id, fingerprint=policy_fingerprint(carried_policy(base, old))
    ):
        return None
    if not missing:
        return False
    if recheck and _same_hold(held, recorded) and set(missing) <= {h["text"] for h in held}:
        # The hold is derived again as recorded and holds each limit the file lacks:
        # its worker asks as it did, so no limit came back and no notice is owed.
        return False
    return missing, held


def _retry_full_hold(
    cfg: KiroCrewConfig, base: dict[str, Any], name: str, source: str, member_id: str
) -> bool:
    """Carry a complete legacy hold after its owner selects a compatible backend."""
    from kiro_crew.agent import agents_spec_lock
    from kiro_crew.mate_config_migration import _read_ledger
    from kiro_crew.mate_config import refuse_foreign_file
    from kiro_crew.mate_held_rules import (
        HELD_KEY,
        drop_held,
        held_policy_has_unrecorded_fields,
        policy_fingerprint,
        split_policy,
    )
    from kiro_crew.mate_mount_repair import _old_agent
    from kiro_crew.mate_restriction_carry import applies_restrictions, carried_policy

    if not applies_restrictions(cfg, name):
        return False

    directory = paths_mod.mate_agents_dir()
    with agents_spec_lock(directory):
        old = _old_agent(source)
        path = directory / f"{name}.json"
        mate_file = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(old, dict) or not isinstance(mate_file, dict):
            return False
        policy = carried_policy(base, old)
        _, expected = split_policy(False, base, policy, mate_file)
        fixed, remaining = split_policy(True, base, policy, mate_file)
        if not expected or remaining or _kept(base, old, fixed):
            return False
        with ledger_lock():
            entries = _read_ledger().get(HELD_KEY) or {}
            entry = entries.get(name)
            if not isinstance(entry, dict):
                return False
            fingerprint = entry.get("fingerprint")
            if fingerprint:
                if fingerprint != policy_fingerprint(policy):
                    logger.warning(
                        "crewmate policy repair: %s hold kept (policy changed since the hold)",
                        name,
                    )
                    return False
            elif held_policy_has_unrecorded_fields(policy):
                # Legacy hold with no fingerprint: the recorded text cannot
                # tell this policy apart from the stronger one it replaced
                # (e.g. an exclude added since), so only a policy the text
                # fully describes may be auto-carried. Fail closed otherwise.
                logger.warning(
                    "crewmate policy repair: %s hold kept (no fingerprint recorded)", name
                )
                return False
            if entry.get("member_id") != member_id or entry.get("rules") != expected:
                return False
            if fixed != mate_file:
                write_mate_spec(name, fixed)
                written = json.loads(path.read_text(encoding="utf-8"))
                if written != fixed:
                    return False
            refuse_foreign_file(name)
            drop_held(name, member_id)
            return True


def _kept_names(
    name: str,
    member_id: str,
    base: dict[str, Any],
    old: dict[str, Any],
    source: str,
    mate_file: dict[str, Any],
    listed: frozenset[CarriedIdentity],
) -> bool | None:
    """:func:`_rewrite` for a file it leaves as it is: of crewmate *name*'s *listed*
    rows, recorded under *member_id*, only those its old agent *old* still gives for
    an entry *mate_file* holds are kept, so a row is dropped, never added. ``False``
    when they are so; ``None`` when they could not be recorded, so a later start
    tries again."""
    from operator import itemgetter

    from kiro_crew.hook_event_governance import CARRIED_ROW_FIELDS

    if not listed:
        return False
    hooks = carried_policy(base, old).get("hooks")
    key = itemgetter(*CARRIED_ROW_FIELDS)
    keep = [
        r for r in carried_rows(hooks, hook_names(source, hooks), mate_file) if key(r) in listed
    ]
    if {key(r) for r in keep} == listed:
        return False
    return False if _hold(name, None, keep, member_id=member_id) else None


def _same_hold(held: list[dict[str, str]], recorded: list[Any]) -> bool:
    """Whether *held* asks for the calls *recorded* asked for: the same capabilities
    and paths, in any order. The text is not compared: an earlier release may word
    the same limit otherwise (a hook's trigger as written, not its event)."""

    def asked(rule: Any) -> str:
        if isinstance(rule, dict):
            rule = {"capability": rule.get("capability"), "paths": rule.get("paths")}
        return json.dumps(rule, sort_keys=True)

    return sorted(map(asked, held)) == sorted(map(asked, recorded))


def restore_dropped_policy(cfg: KiroCrewConfig | None = None) -> list[str]:
    """Run the repair over every moved Bot not checked yet; the Bots repaired. Never raises."""
    from kiro_crew.mate_held_rules import HELD_KEY
    from kiro_crew.mate_config_migration import (
        _already_moved,
        _read_ledger,
        _worker_base,
        _write_ledger,
    )

    repaired: list[str] = []
    try:
        data = _read_ledger()
        threads = data.get("threads")
        done = set(_strings(data.get(CHECKED_KEY)))
        rechecked = set(_strings(data.get(RESPLIT_KEY)))
        hooks_done = set(_strings(data.get(HOOKS_KEY)))
        # A Bot held on every call is read once more, even when checked, until both
        # ``RESPLIT_KEY`` and ``HOOKS_KEY`` list it.
        # Only a checked Bot: an unchecked one still owes its first repair, which
        # writes every carriable deny into its file before anything is marked done.
        asks_done = set(_strings(data.get(ASKS_KEY)))
        # A Bot an every-call recheck already passed, whose file still carries the
        # hold's asks, is read once more: that recheck dropped the hold and kept them.
        # Only such a Bot: the asks of one never held on every call are its owner's.
        asks_due = {n for n in (rechecked - asks_done) & done if _file_carries_hold_asks(n)}
        recheck = ((_every_call_held(data) - (rechecked & hooks_done)) | asks_due) & done
        held_names = set(data.get(HELD_KEY) or {})
        owed = {
            name: entry["from"]
            for name, entry in (threads.items() if isinstance(threads, dict) else ())
            if (name not in done or name in recheck or name in held_names)
            and isinstance(entry, dict)
            and isinstance(entry.get("from"), str)
            and entry["from"]
            and not is_mate_service_agent(name)
        }
        if not owed:
            return repaired
        cfg = cfg or KiroCrewConfig.load()
        base = _worker_base()
    except Exception:  # noqa: BLE001 - best effort; the next start tries again
        logger.warning("crewmate policy repair: ledger or worker base unreadable", exc_info=True)
        return repaired
    for name, source in sorted(owed.items()):
        binding = cfg.agents.get(name)
        member_id = str(getattr(binding, "member_id", "") or "")
        if binding is None or binding.kiro_agent != name:
            continue
        if not _already_moved(data, name, member_id):
            continue
        try:
            if name in done and name not in recheck:
                outcome = _retry_full_hold(cfg, base, name, source, member_id)
            else:
                outcome = _repair_one(cfg, base, name, source, member_id, recheck=name in recheck)
        except Exception:  # noqa: BLE001 - one Bot's file never stops the others
            logger.warning("crewmate policy repair: %s not checked", name, exc_info=True)
            continue
        if outcome is None:
            continue
        if outcome:
            repaired.append(name)
        done.add(name)
        if name in recheck:
            rechecked.add(name)
            asks_done.add(name)
            hooks_done.add(name)
    if (
        not done - set(_strings(data.get(CHECKED_KEY)))
        and not rechecked - set(_strings(data.get(RESPLIT_KEY)))
        and not asks_done - set(_strings(data.get(ASKS_KEY)))
        and not hooks_done - set(_strings(data.get(HOOKS_KEY)))
    ):
        return repaired
    try:
        with ledger_lock():
            data = _read_ledger()
            data[CHECKED_KEY] = sorted(done | set(_strings(data.get(CHECKED_KEY))))
            data[RESPLIT_KEY] = sorted(rechecked | set(_strings(data.get(RESPLIT_KEY))))
            data[ASKS_KEY] = sorted(asks_done | set(_strings(data.get(ASKS_KEY))))
            data[HOOKS_KEY] = sorted(hooks_done | set(_strings(data.get(HOOKS_KEY))))
            _write_ledger(data)
    except Exception:  # noqa: BLE001 - a repaired file keeps its rules; a re-check is a no-op
        logger.warning("crewmate policy repair: not recorded in the ledger", exc_info=True)
    return repaired
