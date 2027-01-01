"""How an installed app agent's ``permissions`` block follows its template.

The block mixes the rules the app's template ships with the rules the owner (or a
tool acting for them) writes on disk, so neither side owns it whole. Each
registration merges three blocks, one ``match`` item of one rule at a time:

* the *base*, what the template had at the last registration, kept in the template
  record beside the spec (:data:`PERMISSIONS_KEY`);
* the *prior*, the block installed now;
* the *fresh*, the block the template has now.

What the owner did to the base is kept in the record (:data:`OWNER_RULES_KEY`), so it
holds across template versions that happen to agree with it for a while:

* an item the owner added stays, in its own rule as written;
* a base item the owner removed stays removed, and a template ``allow`` of the same
  resource stays out while the owner does not put one back;
* an ``exclude`` the owner put on a template ``allow`` is added to every template
  ``allow`` of that capability, so a template that rewrites the rule's ``match`` does
  not undo it;
* a policy bundle the owner added stays, and one the owner removed stays removed.

Every other item follows the fresh block. An install still exactly as its base, with
nothing recorded of the owner's, follows the fresh block as it is.

The bridge writes the result (:mod:`kiro_crew.apps.bridges_agents`) and KAS reads
it (:func:`kiro_crew.acp.kas_permissions.parse_user_permissions`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping

from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The agent key whose rules the template and the owner share.
PERMISSIONS_KEY = "permissions"
#: Template-record key holding what the owner did to the template's rules, in the
#: ``//`` namespace of the record's other non-spec keys (``agent_copies.SOURCE_KEY``).
#: Only this merge writes it; a template key of that name is never copied.
OWNER_RULES_KEY = "//owner-permissions"
#: The record keys this merge owns.
RECORD_KEYS = frozenset({PERMISSIONS_KEY, OWNER_RULES_KEY})

_BLOCK_KEYS = frozenset({"rules", "policies"})
_RULE_KEYS = frozenset({"capability", "effect", "match", "exclude"})
_OWNER_KEYS = frozenset({"rules", "removed", "exclude", "policies", "removedPolicies"})
#: How many withheld items one audit event names.
_AUDIT_ITEMS_MAX = 20

#: One ``match`` item of one rule: ``(capability, effect, exclude patterns as a
#: sorted set, item)``. A rule whose ``match`` is absent or empty covers every
#: resource (KAS ``isUnconditionalMatch``) and is one entry with item None. An
#: absent and an empty ``exclude`` both exclude nothing, so both are ``()``.
_Entry = tuple[str, str, tuple[str, ...], "str | None"]


@dataclass
class _Block:
    rules: list[dict[str, Any]]
    entries: list[list[_Entry]]
    policies: list[Any]

    def entry_set(self) -> set[_Entry]:
        return {entry for entries in self.entries for entry in entries}


@dataclass
class _Owner:
    """What the record says the owner did to the template's block."""

    rules: _Block
    removed: set[tuple[Any, ...]]
    exclude: dict[str, set[str]]
    policies: list[Any]
    removed_policies: list[Any]


@dataclass
class Refresh:
    """One registration's merge: the block to write (None writes no key), what the
    record keeps, the allows a migration without a base withheld, and why the
    installed block was kept as it is (``""`` when it was not)."""

    block: object
    record: dict[str, Any]
    withheld: list[str] = field(default_factory=list)
    kept: str = ""


def _patterns(rule: Mapping[str, Any], key: str) -> list[str] | None:
    """The rule's *key* patterns, ``[]`` when absent, None when not a list of strings
    (``exclude: null`` included: KAS refuses it, so it is not read as absent)."""
    if key not in rule:
        return []
    value = rule[key]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return None


def _rule_entries(rule: object) -> list[_Entry] | None:
    if not (
        isinstance(rule, dict)
        and set(rule) <= _RULE_KEYS
        and isinstance(rule.get("capability"), str)
        and isinstance(rule.get("effect"), str)
    ):
        return None
    match, exclude = _patterns(rule, "match"), _patterns(rule, "exclude")
    if match is None or exclude is None:
        return None
    head = (rule["capability"], rule["effect"], tuple(sorted(set(exclude))))
    if not match:
        return [(*head, None)]
    return [(*head, item) for item in match]


def _read(block: object) -> _Block | None:
    """*block* as rules and entries, an empty block for None, or None when it is not
    a block this merge can read item by item (KAS refuses such a block whole).
    ``policies: null`` names no bundle, to KAS as here."""
    if block is None:
        return _Block([], [], [])
    if not isinstance(block, dict) or not set(block) <= _BLOCK_KEYS:
        return None
    rules, policies = block.get("rules", []), block.get("policies")
    if policies is None:
        policies = []
    if not isinstance(rules, list) or not isinstance(policies, list):
        return None
    entries = [_rule_entries(rule) for rule in rules]
    if any(found is None for found in entries):
        return None
    return _Block(list(rules), [found for found in entries if found is not None], policies)


def _removal_key(entry: _Entry) -> tuple[Any, ...]:
    """What an owner's removal of *entry* covers: an ``allow`` of the same resource
    whatever its ``exclude`` (a template that changes only the exclusions must not
    grant it back), any other rule exactly as it was."""
    capability, effect, _, item = entry
    return (capability, effect, item) if effect == "allow" else entry


def _read_owner(value: object) -> _Owner | None:
    """The owner's part of the record, or None when it is not one this merge wrote."""
    if value is None:
        value = {}
    if not isinstance(value, dict) or not set(value) <= _OWNER_KEYS:
        return None
    rules, removed = _read({"rules": value.get("rules", [])}), _read(
        {"rules": value.get("removed", [])}
    )
    exclude, policies = value.get("exclude", {}), value.get("policies", [])
    removed_policies = value.get("removedPolicies", [])
    if (
        rules is None
        or removed is None
        or not isinstance(exclude, dict)
        or not all(
            isinstance(patterns, list) and all(isinstance(p, str) for p in patterns)
            for patterns in exclude.values()
        )
        or not isinstance(policies, list)
        or not isinstance(removed_policies, list)
    ):
        return None
    return _Owner(
        rules,
        {_removal_key(entry) for entry in removed.entry_set()},
        {str(capability): set(patterns) for capability, patterns in exclude.items()},
        policies,
        removed_policies,
    )


def _kept(rule: dict[str, Any], entries: list[_Entry], keep: set[_Entry]) -> dict[str, Any] | None:
    """*rule* with only the items in *keep*; None when none is left. A rule never
    loses its last item to ``match: []``, which would cover every resource."""
    items = [entry for entry in entries if entry in keep]
    if len(items) == len(entries):
        return rule
    if not items or items[0][3] is None:
        return None
    return {**rule, "match": [entry[3] for entry in items]}


def _owner_rules(prior: _Block, owner: set[_Entry], skip: set[_Entry]) -> list[dict[str, Any]]:
    """The prior rules cut down to the *owner* items not in *skip*, each in its own
    rule as written, no item twice."""
    out: list[dict[str, Any]] = []
    seen = set(skip)
    for rule, entries in zip(prior.rules, prior.entries):
        items = {entry for entry in entries if entry in owner and entry not in seen}
        kept = _kept(rule, entries, items)
        if kept is not None:
            out.append(kept)
            seen.update(items)
    return out


def _as_rule(entry: tuple[Any, ...]) -> dict[str, Any]:
    """A removal key as a rule the record keeps (:func:`_read_owner` reads it back)."""
    if len(entry) == 3:
        capability, effect, item = entry
        exclude: tuple[str, ...] = ()
    else:
        capability, effect, exclude, item = entry
    rule: dict[str, Any] = {"capability": capability, "effect": effect}
    if item is not None:
        rule["match"] = [item]
    if exclude:
        rule["exclude"] = list(exclude)
    return rule


def _owner_excludes(
    prior: _Block, base: _Block, skip: set[_Entry], recorded: Mapping[str, set[str]]
) -> tuple[set[_Entry], dict[str, set[str]]]:
    """The prior ``allow`` items that are a *base* item with more exclusions (the
    owner narrowed it), and the owner's exclusions per capability.

    Those are the patterns each narrowing adds, plus each recorded one the install
    still shows on a template ``allow`` of that capability, or shows none to judge by.
    One the owner took off every such ``allow`` is gone. *skip* are the owner's own
    items, never a narrowing."""
    by_resource: dict[tuple[str, str | None], list[set[str]]] = {}
    for capability, effect, base_exclude, item in base.entry_set():
        if effect == "allow":
            by_resource.setdefault((capability, item), []).append(set(base_exclude))
    narrowed: set[_Entry] = set()
    added: dict[str, set[str]] = {}
    shown: dict[str, list[set[str]]] = {}
    for entry in prior.entry_set() - skip:
        capability, effect, patterns, item = entry
        exclude = set(patterns)
        bases = [b for b in by_resource.get((capability, item), []) if b <= exclude]
        if effect != "allow" or not bases:
            continue
        shown.setdefault(capability, []).append(exclude)
        widest = max(bases, key=len)
        if exclude != widest:
            narrowed.add(entry)
            added.setdefault(capability, set()).update(exclude - widest)
    owned: dict[str, set[str]] = {}
    for capability in set(added) | set(recorded):
        seen = shown.get(capability, [])
        kept = {p for p in recorded.get(capability, set()) if not seen or any(p in s for s in seen)}
        kept |= added.get(capability, set())
        if kept:
            owned[capability] = kept
    return narrowed, owned


def _excluded(rule: dict[str, Any], exclude: Mapping[str, set[str]]) -> dict[str, Any]:
    """*rule* with the owner's exclusions for its capability added, when an ``allow``."""
    if rule["effect"] != "allow":
        return rule
    own = list(rule.get("exclude") or [])
    added = sorted(exclude.get(rule["capability"], set()) - set(own))
    return {**rule, "exclude": own + added} if added else rule


def _describe(entry: _Entry) -> str:
    capability, effect, _, item = entry
    return f"{capability} {effect} {item if item is not None else '(every resource)'}"


def _refusal(block: object) -> str:
    """Why KAS's projection would refuse *block* whole, or ``""``."""
    # Imported on use, like the bridge's other reads outside the apps package.
    from kiro_crew.agent_sdk.kas_tool_view import permissions_block_refusal

    return permissions_block_refusal(block)


def refresh(
    prior_spec: Mapping[str, Any] | None, fresh: object, record: Mapping[str, Any] | None
) -> Refresh:
    """The ``permissions`` block to write over the installed spec *prior_spec* (None
    on a first registration) from the template's *fresh* block, read against the
    template record *record*.

    The installed block stays as it is, and so does the record (the next
    registration merges against the same base), when the owner has edited it and
    this merge cannot read a block item by item, or KAS would refuse the merged block
    whole (an unknown capability, over its rule cap): written, it would drop every
    rule in it, the owner's denies too. :attr:`Refresh.kept` says why.

    A record with no ``permissions`` key beside a spec that has the block was written
    before records kept it, so which installed rules were the template's is unknown.
    Every installed deny, ask and policy bundle stays, and reads as the owner's from
    then on, since keeping one only narrows; an installed allow the fresh template
    does not have is withheld (:func:`report_withheld`), and a fresh allow the
    installed block does not have reads as the owner's removal.
    """
    known = record or {}
    old = {key: known[key] for key in RECORD_KEYS if key in known}
    baseline = {PERMISSIONS_KEY: fresh}
    if not prior_spec:
        # Recorded even when the template has no block, so an owner's later block
        # is never read as one from before records kept it.
        return Refresh(fresh, baseline)
    prior_has = PERMISSIONS_KEY in prior_spec
    prior = prior_spec.get(PERMISSIONS_KEY)
    legacy = PERMISSIONS_KEY not in old
    if (not prior_has and legacy) or (
        not legacy and OWNER_RULES_KEY not in old and prior == old[PERMISSIONS_KEY]
    ):
        # Nothing of the owner's to keep: the template's block as it ships.
        return Refresh(fresh, baseline)

    def unchanged(why: str) -> Refresh:
        return Refresh(prior if prior_has else fresh, old, kept=why)

    prior_block, fresh_block = _read(prior), _read(fresh)
    if prior_block is None:
        return unchanged("the installed block cannot be read rule by rule")
    if fresh_block is None:
        return unchanged("the template's new block cannot be read rule by rule")
    base = fresh_block if legacy else _read(old[PERMISSIONS_KEY])
    recorded = _read_owner(None if legacy else old.get(OWNER_RULES_KEY))
    if base is None or recorded is None:
        return unchanged("its template record cannot be read")
    prior_set, fresh_set, base_set = (
        prior_block.entry_set(),
        fresh_block.entry_set(),
        base.entry_set(),
    )
    recorded_owner = recorded.rules.entry_set() & prior_set
    narrowed, exclude = _owner_excludes(prior_block, base, recorded_owner, recorded.exclude)
    prior_keys = {_removal_key(entry) for entry in prior_set}
    withheld: list[str] = []
    if legacy:
        owner = {entry for entry in prior_set if entry[1] != "allow"}
        removed = {_removal_key(entry) for entry in fresh_set if entry[1] == "allow"} - prior_keys
        ordered = dict.fromkeys(entry for entries in prior_block.entries for entry in entries)
        withheld = [
            _describe(entry)
            for entry in ordered
            if entry[1] == "allow" and entry not in fresh_set and entry not in narrowed
        ]
        owner_policies = list(prior_block.policies)
        removed_policies: list[Any] = []
    else:
        owner = recorded_owner | (prior_set - base_set - narrowed)
        removed = (recorded.removed | {_removal_key(entry) for entry in base_set}) - prior_keys
        owner_policies = [
            p for p in prior_block.policies if p in recorded.policies or p not in base.policies
        ]
        removed_policies = [
            p for p in [*recorded.removed_policies, *base.policies] if p not in prior_block.policies
        ]
    kept_fresh = {entry for entry in fresh_set if _removal_key(entry) not in removed}
    rules: list[dict[str, Any]] = []
    for rule, entries in zip(fresh_block.rules, fresh_block.entries):
        kept_rule = _kept(rule, entries, kept_fresh)
        if kept_rule is not None:
            rules.append(_excluded(kept_rule, exclude))
    rules += _owner_rules(prior_block, owner, kept_fresh)
    policies = [p for p in fresh_block.policies if p not in removed_policies]
    policies += [p for p in owner_policies if p not in policies]
    ownership: dict[str, Any] = {
        "rules": _owner_rules(prior_block, owner, set()),
        "removed": [_as_rule(key) for key in sorted(removed, key=repr)],
        "exclude": {capability: sorted(exclude[capability]) for capability in sorted(exclude)},
        "policies": owner_policies,
        "removedPolicies": list(dict.fromkeys(removed_policies)),
    }
    new_record: dict[str, Any] = dict(baseline)
    if any(ownership.values()):
        new_record[OWNER_RULES_KEY] = {key: value for key, value in ownership.items() if value}
    block: object
    if rules == fresh_block.rules and policies == fresh_block.policies:
        block = fresh
    else:
        merged: dict[str, Any] = dict(fresh) if isinstance(fresh, dict) else {}
        merged["rules"] = rules
        if policies:
            merged["policies"] = policies
        else:
            merged.pop("policies", None)
        block = merged
    why = _refusal(block)
    if why:
        return unchanged(f"the merged block would be refused whole when a session starts ({why})")
    return Refresh(block, new_record, withheld)


def report_withheld(app_name: str, agent_name: str, withheld: list[str]) -> None:
    """Log and audit the installed allows a migration without a base withheld.

    Called after the spec is written. One bounded SEL event per agent; never fails
    the write it follows."""
    if not withheld:
        return
    shown = "; ".join(withheld[:_AUDIT_ITEMS_MAX])
    more = len(withheld) - _AUDIT_ITEMS_MAX
    listed = f"{shown}{f'; +{more} more' if more > 0 else ''}"
    logger.warning(
        "App %s: agent %r had a permissions block from before its template record kept "
        "one, so its owner's allows cannot be told from the template's; withheld the "
        "allow(s) the current template does not have: %s",
        app_name,
        agent_name,
        listed,
    )
    try:
        sel().log_api_access(
            caller="system",
            operation="app_agent_permissions_withheld",
            outcome="ok",
            source="app_agent_materialization",
            resources=f"app {app_name} agent {agent_name}: allow(s) withheld [{listed}]",
        )
    except Exception:  # noqa: BLE001 - audit must not break materialization
        logger.debug("SEL audit unavailable for withheld permissions", exc_info=True)
