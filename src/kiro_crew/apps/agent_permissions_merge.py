"""How an installed app agent's ``permissions`` block follows its template.

The block mixes the rules the app's template ships with the rules the owner (or a
tool acting for them) writes on disk, so neither side owns it whole. Each
registration merges three blocks, one ``match`` item of one rule at a time:

* the *base*, what the template had at the last registration, kept in the template
  record beside the spec (:data:`PERMISSIONS_KEY`);
* the *prior*, the block installed now;
* the *fresh*, the block the template has now.

A base item missing from the prior block is the owner's removal and stays removed.
A prior item the base never had is the owner's addition and stays. It stays the
owner's in the record (:data:`OWNER_RULES_KEY`) even while a later template ships the
same item, so that template dropping it again does not take it away. Every other
item follows the fresh block. The owner's rules keep the boundaries and spelling
they were written with.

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
#: Template-record key holding the rules the owner added, in the ``//`` namespace of
#: the record's other non-spec keys (``agent_copies.SOURCE_KEY``).
OWNER_RULES_KEY = "//owner-permissions"

_BLOCK_KEYS = frozenset({"rules", "policies"})
_RULE_KEYS = frozenset({"capability", "effect", "match", "exclude"})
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
class Refresh:
    """One registration's merge: the block to write (None writes no key), what the
    record keeps, and the allows a migration without a base withheld."""

    block: object
    record: dict[str, Any]
    withheld: list[str] = field(default_factory=list)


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
    a block this merge can read item by item (KAS refuses such a block whole)."""
    if block is None:
        return _Block([], [], [])
    if not isinstance(block, dict) or not set(block) <= _BLOCK_KEYS:
        return None
    rules, policies = block.get("rules", []), block.get("policies", [])
    if not isinstance(rules, list) or not isinstance(policies, list):
        return None
    entries = [_rule_entries(rule) for rule in rules]
    if any(found is None for found in entries):
        return None
    return _Block(list(rules), [found for found in entries if found is not None], policies)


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


def _describe(entry: _Entry) -> str:
    capability, effect, _, item = entry
    return f"{capability} {effect} {item if item is not None else '(every resource)'}"


def refresh(
    prior_spec: Mapping[str, Any] | None, fresh: object, record: Mapping[str, Any] | None
) -> Refresh:
    """The ``permissions`` block to write over the installed spec *prior_spec* (None
    on a first registration) from the template's *fresh* block, read against the
    template record *record*.

    The installed block stays as it is, and so does the record (the next
    registration merges against the same base), when this merge cannot read a block
    item by item, or when KAS would refuse the merged block whole (over its rule
    cap, say): written, it would drop every rule in it, the owner's denies too.

    A record with no ``permissions`` key beside a spec that has the block was written
    before records kept it, so which installed rules were the template's is unknown.
    Every installed deny and ask stays, since keeping one only narrows; an installed
    allow the fresh template does not have is withheld (:func:`report_withheld`).
    """
    known = record or {}
    old = {key: known[key] for key in (PERMISSIONS_KEY, OWNER_RULES_KEY) if key in known}
    if not prior_spec:
        # Recorded even when the template has no block, so an owner's later block
        # is never read as one from before records kept it.
        return Refresh(fresh, {PERMISSIONS_KEY: fresh})
    prior_has = PERMISSIONS_KEY in prior_spec
    prior = prior_spec.get(PERMISSIONS_KEY)
    if not prior_has and PERMISSIONS_KEY not in old:
        return Refresh(fresh, {PERMISSIONS_KEY: fresh} if fresh is not None else {})
    unchanged = Refresh(prior if prior_has else fresh, old)
    prior_block, fresh_block = _read(prior), _read(fresh)
    if prior_block is None or fresh_block is None:
        return unchanged
    prior_set, fresh_set = prior_block.entry_set(), fresh_block.entry_set()
    withheld: list[str] = []
    if PERMISSIONS_KEY in old:
        base = _read(old[PERMISSIONS_KEY])
        recorded_owner = _read({"rules": old.get(OWNER_RULES_KEY, [])})
        if base is None or recorded_owner is None:
            return unchanged
        base_set = base.entry_set()
        removed = base_set - prior_set
        owner = (recorded_owner.entry_set() | (prior_set - base_set)) & prior_set
        policies_owner_edited = prior_block.policies != base.policies
        policies = prior_block.policies if policies_owner_edited else fresh_block.policies
    else:
        removed = set()
        owner = {entry for entry in prior_set - fresh_set if entry[1] != "allow"}
        ordered = dict.fromkeys(entry for entries in prior_block.entries for entry in entries)
        withheld = [
            _describe(entry) for entry in ordered if entry[1] == "allow" and entry not in fresh_set
        ]
        policies = fresh_block.policies
    kept_fresh = fresh_set - removed
    rules: list[dict[str, Any]] = []
    for rule, entries in zip(fresh_block.rules, fresh_block.entries):
        kept = _kept(rule, entries, kept_fresh)
        if kept is not None:
            rules.append(kept)
    rules += _owner_rules(prior_block, owner, kept_fresh)
    owner_rules = _owner_rules(prior_block, owner, set())
    new_record: dict[str, Any] = {PERMISSIONS_KEY: fresh}
    if owner_rules:
        new_record[OWNER_RULES_KEY] = owner_rules
    if rules == fresh_block.rules and policies == fresh_block.policies:
        return Refresh(fresh, new_record, withheld)
    block: dict[str, Any] = dict(fresh) if isinstance(fresh, dict) else {}
    block["rules"] = rules
    if policies:
        block["policies"] = policies
    else:
        block.pop("policies", None)
    # Imported on use, like the bridge's other reads outside the apps package.
    from kiro_crew.acp.kas_permissions import RefusalReason, parse_user_permissions

    reason = RefusalReason()
    if parse_user_permissions(block, audit_decision=reason) is None:
        logger.warning(
            "Kept the installed permissions block: the refreshed one would be refused "
            "whole when a session starts (%s)",
            reason.why,
        )
        return unchanged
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
