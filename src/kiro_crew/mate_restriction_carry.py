"""Carrying a moved Bot's old-agent restrictions into its file, or holding them.

The startup move (``mate_config_migration``) and the repair of a Bot an earlier
release moved (``mate_policy_repair``) both call :func:`carry_restrictions`: each
restriction the worker keeps exactly is written into the Bot's file, and the rest
are held for a person (``mate_held_rules.split_policy``). The repair records
them first (:func:`_hold`); the move records them just before its repoint. Each
records with them the names the carry gave the hooks it wrote (:data:`NAMES_KEY`),
the only names a worker's carried hooks are known by (:func:`session_hook_names`).
Imported back into ``mate_config_migration``, which callers use.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.hook_event_governance import CarriedIdentity

logger = logging.getLogger("kiro_crew.mate_config_migration")

#: The ``migrated.json`` key: a moved Bot's ``member_id`` -> the name its carry gave each
#: hook it wrote, as rows of ``hook_event_governance.CARRIED_ROW_FIELDS``
#: (:func:`carry_restrictions`).
#: A key of its own, so a person's release of a hold (``mate_held_rules``) keeps them.
NAMES_KEY = "carried_hook_names"

Rows = list[dict[str, str]]


def _hold(name: str, held: Rows | None, rows: Rows | None = None, *, member_id: str) -> bool:
    """:func:`record_carry` for crewmate *name* before its file changes; whether it was recorded.

    *member_id* is the one its caller verified the Bot by. Refused while another
    instance keeps a Bot file of that name in this Kiro home
    (``mate_config.refuse_foreign_file``): the entry is that Bot's.
    """
    from kiro_crew.mate_config import MateConfigError, refuse_foreign_file
    from kiro_crew.mate_config_migration import LedgerUnreadable

    try:
        refuse_foreign_file(name)
        record_carry(name, member_id, held, rows)
    except (OSError, LedgerUnreadable, MateConfigError):
        logger.warning("crewmate migration: %s's held limits not recorded", name, exc_info=True)
        return False
    return True


def record_carry(name: str, member_id: str, held: Rows | None, rows: Rows | None) -> None:
    """Record crewmate *name*'s *held* limits (``mate_held_rules.record_held``) and its
    hook name *rows* (:func:`record_names`) under *member_id*, each unless ``None``,
    under one hold of the ledger lock. Rows with no *member_id* raise
    ``MateConfigError`` and record nothing: no session could confirm those names.
    """
    from kiro_crew.mate_config import MateConfigError
    from kiro_crew.mate_held_rules import record_held
    from kiro_crew.mate_ledger_lock import ledger_lock

    if rows and not member_id:
        raise MateConfigError(f"crewmate {name!r} has no member id to record its hook names under")
    with ledger_lock():
        if held is not None:
            record_held(name, member_id, held)
        if rows is not None:
            record_names(member_id, rows)


def record_names(member_id: str, rows: Rows) -> None:
    """Make *rows* Bot *member_id*'s :data:`NAMES_KEY` entry, ``[]`` none; the caller
    holds ``mate_ledger_lock.ledger_lock``. Nothing is written when it is so already.
    Raises ``LedgerUnreadable`` while that key is of another shape, which a write
    over it would turn into no names for every other Bot."""
    from kiro_crew.mate_config_migration import LedgerUnreadable, _read_ledger, _write_ledger

    data = _read_ledger()
    entries = data.get(NAMES_KEY, {})
    if not isinstance(entries, dict):
        raise LedgerUnreadable(f"{NAMES_KEY} is damaged")
    entries = dict(entries)
    if entries.get(member_id, []) == rows:
        return
    if rows:
        entries[member_id] = rows
    else:
        entries.pop(member_id, None)
    data[NAMES_KEY] = dict(sorted(entries.items()))
    _write_ledger(data)


def session_hook_names(agent: str, session_key: str) -> frozenset[CarriedIdentity] | None:
    """``carried_identity`` of each hook the Bot-move ledger names for session
    *session_key* of agent *agent* (``agent_sdk.spec_hooks.CarriedNames``), or
    ``None`` while that ledger, or a worker's record or its member id, cannot be read.

    Only a crewmate's worker has any: its Bot's :data:`NAMES_KEY` rows, read for the
    ``member_id`` ``mate_worker.worker_session_spec`` built its merged spec for (the
    same record read). The ledger is sealed read-only to every sandboxed process, so
    no file a Bot's sessions can write names a hook. A read racing a save is read
    again under the ledger lock. While the ledger is damaged on disk their names
    cannot be confirmed: a carried ``preToolUse`` hook blocks the turn's tool calls,
    and a carried hook on another event does not run.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT, _worker_scope_key

    if agent != MATE_WORKER_AGENT or not session_key:
        return frozenset()
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.mate_config_migration import LedgerUnreadable

    try:
        execution = read_session_execution(_worker_scope_key(session_key))
    except Exception:  # noqa: BLE001 - an unreadable record: its names cannot be confirmed
        return None
    member_id = str(getattr(execution, "member_id", "") or "")
    if not member_id:
        return None
    try:
        return recorded_names(member_id)
    except (LedgerUnreadable, OSError, RecursionError):
        # Unreadable, damaged, or its lock not taken: no carried hook runs.
        return None


def recorded_names(member_id: str) -> frozenset[CarriedIdentity]:
    """``carried_identity`` of each :data:`NAMES_KEY` row of Bot *member_id*,
    none when it has no entry. A read racing a save is read again under the ledger
    lock; raises ``LedgerUnreadable``, ``OSError`` or ``RecursionError`` while it
    cannot be read, ``LedgerUnreadable`` too for an entry or row of another shape."""
    from kiro_crew.hook_event_governance import CARRIED_ROW_FIELDS
    from kiro_crew.mate_config_migration import LedgerUnreadable, _read_ledger
    from kiro_crew.mate_ledger_lock import ledger_lock

    try:
        data = _read_ledger()
    except LedgerUnreadable:
        # A save rewrites the ledger in place under its lock (``_write_ledger``).
        with ledger_lock():
            data = _read_ledger()
    entries = data.get(NAMES_KEY, {})
    rows = entries.get(member_id, []) if isinstance(entries, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(r, dict) and all(isinstance(r.get(k), str) for k in CARRIED_ROW_FIELDS)
        for r in rows
    ):
        raise LedgerUnreadable(f"{NAMES_KEY} of {member_id!r} is damaged")
    return frozenset(tuple(r[k] for k in CARRIED_ROW_FIELDS) for r in rows)


def _drop_hold(name: str, member_id: str | None) -> None:
    """Undo the hold and the hook names the move recorded for crewmate *name* under
    *member_id*.

    *name* stays on its old agent, which still enforces its own limits, so the
    hold would only make its calls ask a person, with no notice saying why; the
    next start that moves it holds them again. An entry recorded under another
    identity is left. ``None`` (nothing recorded) does nothing. Never raises.
    """
    if member_id is None:
        return
    from kiro_crew.mate_held_rules import drop_held
    from kiro_crew.mate_ledger_lock import ledger_lock

    try:
        drop_held(name, member_id)
        with ledger_lock():
            record_names(member_id, [])
    except Exception:  # noqa: BLE001 - logged; the hold only asks more, never less
        logger.warning("crewmate migration: %s's held limits not cleared", name, exc_info=True)


def applies_restrictions(cfg: KiroCrewConfig, name: str) -> bool:
    """Whether crewmate *name*'s worker backend runs a file's restrictions (KAS only).

    One that cannot be resolved counts as not running them, so nothing is written
    that would stop its worker; every restriction is then held.
    """
    from kiro_crew.mate_spec_policy import applies_spec_policy

    backend = worker_backend(cfg, name)
    return backend is not None and applies_spec_policy(backend)


def worker_backend(cfg: KiroCrewConfig, name: str) -> str | None:
    """Crewmate *name*'s worker backend; ``None`` when it cannot be resolved."""
    from kiro_crew.mate_worker import crewmate_worker_backend

    try:
        return crewmate_worker_backend(cfg, name)
    except Exception:  # noqa: BLE001 - unknown backend: hold, never refuse to start
        return None


def worker_on_kiro_cli(cfg: KiroCrewConfig, name: str) -> bool:
    """Whether crewmate *name*'s worker runs on Kiro CLI; ``False`` when that cannot be told."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.mate_worker import crewmate_worker_backend

    try:
        return crewmate_worker_backend(cfg, name) == ACP_BACKEND_KIRO
    except Exception:  # noqa: BLE001 - only the notice's wording reads this
        return False


def carry_restrictions(
    cfg: KiroCrewConfig,
    base: dict[str, Any],
    name: str,
    source: dict[str, Any],
    mate_file: dict[str, Any],
    agent: str,
) -> tuple[dict[str, Any], Rows, Rows]:
    """*mate_file* with *source*'s restrictions it can carry, the ones held for a
    person, and the :data:`NAMES_KEY` rows of the hooks it carried by name.

    ``mate_held_rules.split_policy`` over :func:`carried_policy`:
    the worker always starts, and a held restriction's calls are never approved
    without a person. *source* is agent *agent*'s spec, whose hook documents keep
    the names its ``hooks`` ruleset knew them by (``mate_spec_policy.hook_names``).
    A row is such a name with the event, command and matcher of the entry carried for it,
    read off the documents ``hook_names`` names (the first
    ``_MAX_SPEC_HOOK_DOCUMENTS``), so a copy past them adds none, and only where
    the file this returns holds that entry; a key *mate_file* already held is never
    taken on its own.
    """
    from kiro_crew.mate_held_rules import split_policy
    from kiro_crew.mate_spec_policy import hook_names

    policy = carried_policy(base, source, worker_backend(cfg, name))
    hooks = policy.get("hooks")
    names = hook_names(agent, hooks)
    out, held = split_policy(
        applies_restrictions(cfg, name), base, policy, mate_file, hook_names=names
    )
    return out, held, carried_rows(hooks, names, out)


def carried_rows(hooks: Any, names: dict[str, str], target: dict[str, Any]) -> Rows:
    """The :data:`NAMES_KEY` rows of the hook documents *hooks* that *names*
    (``mate_spec_policy.hook_names``) names, each only where *target* holds its entry
    (an event given one entry, not a list, reads as a list of it)."""
    from kiro_crew.agent import _MAX_SPEC_HOOK_DOCUMENTS
    from kiro_crew.hook_event_governance import CARRIED_ROW_FIELDS, carried_identity
    from kiro_crew.mate_spec_policy import _dicts, object_form_hooks

    have = {e: v if isinstance(v, list) else [v] for e, v in _dicts(target.get("hooks")).items()}
    return [
        dict(zip(CARRIED_ROW_FIELDS, identity))
        for entry in (hooks[:_MAX_SPEC_HOOK_DOCUMENTS] if names and isinstance(hooks, list) else ())
        for event, entries in (object_form_hooks([entry], names) or {}).items()
        for hook in entries
        if hook in have.get(event, ()) and (identity := carried_identity(event, hook))
    ]


#: ``toolsSettings`` keys that only grant: they let a call run, never refuse one.
_GRANT_ONLY_SETTINGS = frozenset(
    {
        "allowedCommands",
        "allowedPaths",
        "allowedServices",
        "autoAllowReadonly",
        "trusted",
        "trustedAgents",
        "allowReadOnly",
    }
)


def _limiting_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """*settings* without the entries made only of grant keys.

    An entry that also limits (``denyByDefault``, ``deniedPaths``) is kept whole:
    its grants are the exceptions that limit makes, so dropping them would refuse
    calls the old agent allowed.
    """
    return {
        tool: entry
        for tool, entry in settings.items()
        if not (isinstance(entry, dict) and set(entry) <= _GRANT_ONLY_SETTINGS)
    }


def carried_policy(
    base: dict[str, Any], source: dict[str, Any], backend: str | None
) -> dict[str, Any]:
    """The ``hooks``, ``permissions`` and ``toolsSettings`` *source* adds to what the
    worker *base* runs on *backend* (``mate_spec_policy.held_where_run``).

    Every restriction is carried, so the worker runs under it as the old agent
    did (``mate_spec_policy.layer_policy``). One the base holds but *backend* never
    runs (a ``preToolUse`` check or a permission rule on claude) is the old agent's
    own, so it is carried or held like any other; a *backend* of ``None`` (unknown)
    runs none of the base's. A ``permissions`` rule that only
    allows is a grant and is left out, as every other grant the move compares
    (``mate_config_migration._restrictions``). So is a ``toolsSettings`` entry made only of
    grant keys (:data:`_GRANT_ONLY_SETTINGS`): it limits nothing.
    """
    from kiro_crew.mate_spec_policy import (
        fold_shell_settings,
        held_where_run,
        policy_of,
        without_held,
    )

    policy = policy_of(source)
    if "toolsSettings" in policy:
        policy["toolsSettings"] = fold_shell_settings(policy["toolsSettings"])
    policy = without_held(policy, held_where_run(base, backend) if backend else {})
    settings = policy.get("toolsSettings")
    if isinstance(settings, dict):
        kept_settings = _limiting_settings(settings)
        if kept_settings:
            policy["toolsSettings"] = kept_settings
        else:
            policy.pop("toolsSettings")
    perms = policy.get("permissions")
    if isinstance(perms, dict) and isinstance(perms.get("rules"), list):
        rules = [
            r
            for r in perms["rules"]
            if not (isinstance(r, dict) and r.get("effect") == "allow" and not r.get("exclude"))
        ]
        if rules:
            policy["permissions"] = {**perms, "rules": rules}
        else:
            policy.pop("permissions")
    return policy
