"""The session tree's root and whether its placement is verified.

The scratch resume reads it (``scratch_ownership``) to refuse a directory another
session tree recorded; chat runtime sharing keys by trust scope instead
(``test_chat_runtime_trust_scope_sharing``).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import crew_mode
from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp.chat_runtime_sharing import share_tree_root_of

LEAD = "chat-1-1790000000"
CONDUCTOR = "chat-2-1790000000"
WORKER_A = "chat-3-1790000000"
WORKER_B = "chat-4-1790000000"
OTHER_LEAD = "chat-9-1790000000"


def _slot(key: str, created_by: str = "") -> SimpleNamespace:
    return SimpleNamespace(key=key, _created_by=created_by, _saved_created_by="", agent="x")


def test_a_grandchild_roots_at_the_top_of_its_creator_chain():
    slots = {
        LEAD: _slot(LEAD),
        CONDUCTOR: _slot(CONDUCTOR, LEAD),
        WORKER_A: _slot(WORKER_A, CONDUCTOR),
    }
    assert crew_mode.share_tree_placement(slots, WORKER_A)[0] == LEAD
    assert crew_mode.share_tree_placement(slots, CONDUCTOR)[0] == LEAD


def test_a_parentless_chat_is_its_own_tree():
    slots = {LEAD: _slot(LEAD), OTHER_LEAD: _slot(OTHER_LEAD)}
    assert crew_mode.share_tree_placement(slots, OTHER_LEAD)[0] == OTHER_LEAD


def test_a_closed_creator_is_followed_through_the_persisted_lineage():
    slots = {WORKER_A: _slot(WORKER_A, CONDUCTOR)}
    edges = {CONDUCTOR: (LEAD, True)}
    with patch.object(crew_mode.LineageView, "edge", lambda self, k: edges.get(k, ("", True))):
        assert crew_mode.share_tree_placement(slots, WORKER_A)[0] == LEAD


@pytest.mark.parametrize(
    "edges,verified",
    [
        (
            {WORKER_A: (CONDUCTOR, True), CONDUCTOR: (WORKER_B, False), WORKER_B: (LEAD, True)},
            False,
        ),
        ({WORKER_A: (CONDUCTOR, True), CONDUCTOR: (WORKER_B, True)}, False),
        ({WORKER_A: (CONDUCTOR, True), CONDUCTOR: (WORKER_B, True), WORKER_B: (LEAD, True)}, True),
    ],
)
def test_a_jump_to_the_frames_live_ancestor_is_certified_only_by_the_persisted_edges(
    edges, verified
):
    """``parent.key`` may name the live ancestor past a closed creator; the placement
    is verified only when every persisted edge from that creator up to it is."""
    slots = {WORKER_A: _slot(WORKER_A, CONDUCTOR), LEAD: _slot(LEAD)}
    parents = {WORKER_A: {"key": LEAD, "slot": CONDUCTOR}}
    with patch.object(crew_mode.LineageView, "edge", lambda self, k: edges.get(k, ("", True))):
        assert crew_mode.share_tree_placement(slots, WORKER_A, parents, settled=True) == (
            LEAD,
            verified,
        )


def test_a_cycle_in_the_records_stops_the_walk():
    slots = {WORKER_A: _slot(WORKER_A, WORKER_B), WORKER_B: _slot(WORKER_B, WORKER_A)}
    assert crew_mode.share_tree_placement(slots, WORKER_A)[0] in {WORKER_A, WORKER_B}


def test_the_gateway_reader_finds_the_lead_root_from_a_prefixed_worker_session_key():
    # The provider hands ``dashboard:<slot>`` while slots are keyed by slot name: an
    # unfolded lookup misses every row and each chat becomes its own tree.
    from kiro_crew.dashboard.state_parts.dashboard_state import _share_tree_placement

    state = SimpleNamespace(
        _slots={
            LEAD: _slot(LEAD),
            CONDUCTOR: _slot(CONDUCTOR, LEAD),
            WORKER_A: _slot(WORKER_A, CONDUCTOR),
        }
    )
    sharing.set_share_tree_placement_reader(lambda key: _share_tree_placement(state, key))
    try:
        assert share_tree_root_of(f"dashboard:{WORKER_A}") == f"dashboard:{LEAD}"
        assert share_tree_root_of(f"dashboard:{CONDUCTOR}") == f"dashboard:{LEAD}"
        assert share_tree_root_of(f"dashboard:{LEAD}") == f"dashboard:{LEAD}"
    finally:
        sharing.set_share_tree_placement_reader(None)


@pytest.mark.parametrize(
    "reader", [None, lambda key: ("", True), lambda key: (_ for _ in ()).throw(RuntimeError("x"))]
)
def test_an_unreadable_lineage_is_a_tree_of_one(reader):
    sharing.set_share_tree_placement_reader(reader)
    try:
        assert share_tree_root_of(WORKER_A) == WORKER_A
    finally:
        sharing.set_share_tree_placement_reader(None)
