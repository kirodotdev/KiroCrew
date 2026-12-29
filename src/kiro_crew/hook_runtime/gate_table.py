"""The gate table's own soundness: which checks of ``hooks.GATE_TIERS`` judge a shell
command line (``shell_rules``) and why a tier table is not a sound gate
(``gate_tier_problems``).

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.hooks import _GATE_TIER_KINDS, GateRule, GateTier


def shell_rules(tiers: Sequence[GateTier]) -> Iterator[GateTier | GateRule]:
    """Every check of *tiers* that judges a shell command line, in table order.

    A per-target tier contributes its rules that name a ``shell_rule``; any other
    tier contributes itself when it names one. ``hooks.SHELL_DENY_TIERS`` is this
    projection of ``GATE_TIERS`` written out as a literal, so the denial
    differential can read it without importing the product.
    """
    for tier in tiers:
        if tier.rules:
            yield from (rule for rule in tier.rules if rule.shell_rule)
        elif tier.shell_rule:
            yield tier


def gate_tier_problems(tiers: Sequence[GateTier]) -> list[str]:
    """Why *tiers* is not a sound gate table, or ``[]``.

    The kinds must be monotone in ``_GATE_TIER_KINDS`` order -- every security deny
    before the policy deny, every deny before any grant, the classifier last --
    because a deny tier that moved below a grant would let the grant re-admit
    something the deny blocked. Names, rule names included, are unique, since a
    verdict's ``tier`` names the row that decided. Only a deny tier carries
    per-target rules, because a rule can only refuse.
    """
    problems: list[str] = []
    ranks = [_GATE_TIER_KINDS.index(t.kind) if t.kind in _GATE_TIER_KINDS else -1 for t in tiers]
    for tier, rank in zip(tiers, ranks):
        if rank < 0:
            problems.append(f"tier {tier.name!r} has unknown kind {tier.kind!r}")
        if tier.rules and tier.kind != "deny":
            problems.append(f"tier {tier.name!r} carries per-target rules but is {tier.kind!r}")
    for (before, rank_before), (after, rank_after) in zip(
        zip(tiers, ranks), zip(tiers[1:], ranks[1:])
    ):
        if rank_after < rank_before:
            problems.append(
                f"tier {after.name!r} ({after.kind}) runs after {before.name!r} ({before.kind})"
            )
    names = [t.name for t in tiers] + [r.name for t in tiers for r in t.rules]
    problems.extend(
        f"name {name!r} is used twice" for name in sorted({n for n in names if names.count(n) > 1})
    )
    return problems
