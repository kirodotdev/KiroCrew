"""Dreaming's ``legacy_tier`` kind: what its claim on a row keeps out, and its proposals.

:mod:`kiro_crew.memory_dream` lists the proposals. A ``legacy_tier`` proposal changes
only a lesson's ``applies``, never its text, so a row whose only open proposal is one
of them may still join a merge (``exact_copy``, ``near_duplicate`` or
``uncertain_merge``) of a later run: :func:`tier_held` names those rows. It still
keeps the row out of every other kind, and out of a second ``legacy_tier`` proposal.

Reads only; nothing here writes a memory row.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final

from kiro_crew.memory_dream import (
    KIND_EXACT,
    KIND_NEAR,
    KIND_TIER,
    KIND_UNCERTAIN,
    TIER_RULE,
    Proposal,
    Row,
    Snapshot,
    _item,
    proposed_keys,
)

#: The kinds a :func:`tier_held` row may still join.
MERGE_KINDS: Final = frozenset({KIND_EXACT, KIND_NEAR, KIND_UNCERTAIN})


def tier_held(listed: Iterable[Mapping]) -> frozenset[str]:
    """The rows of *listed* whose every open proposal is a ``legacy_tier`` one."""
    entries = list(listed)
    other = proposed_keys(e for e in entries if e.get("kind") != KIND_TIER)
    return frozenset(proposed_keys(e for e in entries if e.get("kind") == KIND_TIER) - other)


def tier_proposals(rows: Iterable[Row], snap: Snapshot) -> list[Proposal]:
    """A ``legacy_tier`` proposal for each of *rows* in the rule tier not already listed as one.

    Called for an uncertain pair that produced no merge: ``find_candidates`` held both
    rows for the pair, so their tier was not judged there. Pair rows are leaders of the
    servable pool and never protected.
    """
    out = []
    for row in rows:
        item = _item(row, snap.dim, snap.space)
        if item is None or item.tier != TIER_RULE or row.protected or row.key in snap.tier_held:
            continue
        out.append(Proposal(KIND_TIER, [row.key], [row.key]))
    return out
