"""A conductor chat ``session_release`` let go is a conductor mode root at once.

Before this, the live chat kept its birth stamp (``_created_by``) and was refused as a
root until a reopen dropped the stamp, so the live slot and the reopened one gave two
answers for one session tree. The stamp is set aside only on the tree's own word: its
creation record names the same creator and it holds the session with no parent now.
Any other stamp (a cron's, the unverified sentinel, a creation the tree never
recorded) stands as before, and so does every gate that reads ``_created_by`` itself.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import crew_mode, crew_pause

A, B, W = "chat-1-1797000000", "chat-2-1797000100", "chat-3-1797000200"


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch):
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "_known_mate_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    _floor_monkeypatch.setattr(crew_mode, "_configured", crew_mode.DEFAULT_CREW_MODE_AGENT)
    yield


class _Tree:
    """The crew log's session tree projection: the folded nodes and the creation records."""

    seeded_for_current_store = True

    def __init__(
        self,
        parents: dict[str, str],
        created: dict[str, str],
        slots: tuple[str, ...],
        cycles: tuple[str, ...],
        settled: bool,
    ) -> None:
        from kiro_crew.crew_log.session_tree import TreeNode

        self.seed_retry_due = not settled
        self._nodes = {
            slot: TreeNode(slot=slot, parent_slot=parents.get(slot), cycle=slot in cycles)
            for slot in slots
        }
        self._created = {slot: (creator, 0) for slot, creator in created.items()}

    def nodes(self) -> dict[str, Any]:
        return self._nodes

    def created(self) -> dict[str, tuple[str, int]]:
        return dict(self._created)


def _tree(
    monkeypatch: pytest.MonkeyPatch,
    *,
    parents: dict[str, str],
    created: dict[str, str],
    slots: tuple[str, ...] = (A, B, W),
    cycles: tuple[str, ...] = (),
    settled: bool = True,
) -> None:
    """The session tree as the crew log folded it: current edges and creation records."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log import session_tree_projection

    tree = _Tree(parents, created, slots, cycles, settled)
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(session_tree_projection, "projection", lambda: tree)


def _slot(key: str, agent: str = "kirocrew-conductor", **over: Any) -> SimpleNamespace:
    base = dict(
        key=key,
        agent=agent,
        agent_kind="template",
        crew_mode_agent="",
        mode="",
        memory_mode="persistent",
        _created_by="",
        _saved_created_by="",
        _app="",
        instance_id="",
    )
    base.update(over)
    return SimpleNamespace(**base)


def _edge(key: str) -> dict[str, str]:
    return {"slot": key, "key": key}


def _stamps(slots: list[SimpleNamespace], edges: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    return crew_mode.live_stamps(
        {s.key: s for s in slots}, {s.key: edges.get(s.key) for s in slots}, settled=True
    )


def test_a_released_conductor_is_a_root_live_and_reopened_alike(monkeypatch):
    """The issue's steps: A opens conductor B, B is released, A hands worker W to B."""
    a = _slot(A)
    live_b = _slot(B, _created_by=A)
    reopened_b = _slot(B, _saved_created_by=A)
    w = _slot(W, "kirocrew-worker", _created_by=A)

    # Before the release B is A's worker, and W is too.
    _tree(monkeypatch, parents={B: A, W: A}, created={B: A, W: A})
    assert not crew_mode.slot_is_crew_mode_root(live_b)
    held = _stamps([a, live_b, w], {B: _edge(A), W: _edge(A)})
    assert held[B] == (A, False) and held[W] == (A, False)

    # Released, with W handed to B: the tree holds B with no parent and W under B.
    _tree(monkeypatch, parents={W: B}, created={B: A, W: A})
    assert crew_mode.slot_is_crew_mode_root(live_b)
    assert crew_mode.slot_is_crew_mode_root(reopened_b)
    # Pause all reads the same predicate: B is a root it can pause.
    assert crew_pause.slot_is_pause_root(live_b)
    for b in (live_b, reopened_b):
        stamps = _stamps([a, b, w], {W: _edge(B)})
        assert stamps[A] == ("", True)
        assert stamps[B] == ("", True)
        assert stamps[W] == (B, False)


def test_the_birth_stamp_decides_while_the_lineage_is_not_settled(monkeypatch):
    """No settled tree, no release to read: the live chat stays its creator's worker."""
    _tree(monkeypatch, parents={}, created={B: A}, settled=False)
    live_b = _slot(B, _created_by=A)
    assert not crew_mode.slot_is_crew_mode_root(live_b)
    stamps = crew_mode.live_stamps({A: _slot(A), B: live_b})
    assert stamps[B] == (A, False)


@pytest.mark.parametrize(
    "stamp",
    ["cron:job-1", "unverified:creator", "chat-9-1797000900"],
    ids=["cron", "unverified", "another-session"],
)
def test_a_stamp_the_tree_does_not_confirm_stands(monkeypatch, stamp):
    """A parentless node is a release only when the creation record names the stamp's
    creator. A cron's chat, a fenced claim and a creator the tree names otherwise keep
    the answer they had."""
    _tree(monkeypatch, parents={}, created={B: A})
    live = _slot(B, _created_by=stamp)
    assert not crew_mode.slot_is_crew_mode_root(live)
    assert _stamps([_slot(A), live], {})[B][1] is False


def test_a_stamped_chat_the_tree_never_saw_or_still_holds_is_not_a_root(monkeypatch):
    live_b = _slot(B, _created_by=A)
    # No node for B: nothing was released.
    _tree(monkeypatch, parents={}, created={B: A}, slots=(A,))
    assert not crew_mode.slot_is_crew_mode_root(live_b)
    # A node with a parent: adopted or handed elsewhere, not let go.
    _tree(monkeypatch, parents={B: W}, created={B: A})
    assert not crew_mode.slot_is_crew_mode_root(live_b)
    assert _stamps([_slot(A), live_b, _slot(W)], {B: _edge(W)})[B] == (W, False)


def test_a_stamped_chat_on_a_cycle_of_citations_is_not_a_root(monkeypatch):
    """A node on a cycle keeps its parent citation, so nothing let it go: the slot
    list reads that citation as a creator, and the root rule must agree."""
    _tree(monkeypatch, parents={A: B, B: A}, created={B: A}, cycles=(A, B))
    live_b = _slot(B, _created_by=A)
    assert not crew_mode.slot_is_crew_mode_root(live_b)
    assert _stamps([_slot(A), live_b], {B: {"slot": A, "key": None}})[B][1] is False


def test_a_tree_that_cannot_be_read_lets_nothing_go(monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    _tree(monkeypatch, parents={}, created={B: A})
    live_b = _slot(B, _created_by=A)
    assert crew_mode.slot_is_crew_mode_root(live_b)

    def _unreadable() -> Any:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(session_tree_projection, "projection", _unreadable)
    assert not crew_mode.slot_is_crew_mode_root(live_b)


def test_a_released_plain_session_stays_a_plain_row(monkeypatch):
    """Release makes a root only of a chat that runs a conductor."""
    _tree(monkeypatch, parents={}, created={B: A})
    plain = _slot(B, "kirocrew-worker", _created_by=A)
    assert not crew_mode.slot_is_crew_mode_root(plain)
    assert _stamps([_slot(A), plain], {})[B] == ("", False)


def test_a_closed_worker_on_a_conductor_template_is_a_saved_root_only_once_released(monkeypatch):
    """The start pass learns closed roots from saved metadata: a closed conductor that
    was let go holds its workers like any closed root, and one that was not does not."""
    meta = {"agent": "kirocrew-conductor", "created_by": A}
    _tree(monkeypatch, parents={B: A}, created={B: A})
    assert not crew_mode.saved_row_is_root(meta, B)
    _tree(monkeypatch, parents={}, created={B: A})
    assert crew_mode.saved_row_is_root(meta, B)
    # With no key to ask the tree about, the stamp stands.
    assert not crew_mode.saved_row_is_root(meta)
    assert not crew_mode.saved_row_is_root({"agent": "kirocrew-worker", "created_by": A}, B)


@pytest.mark.asyncio
async def test_the_start_pass_owes_a_frame_for_a_worker_a_closed_released_root_holds(
    monkeypatch,
):
    """After a restart the closed, released conductor is learned from saved metadata.
    The worker handed to it names its first creator in its birth stamp, so the tree's
    current edge is what says a live row moved."""
    from kiro_crew.dashboard import crew_mode_migration as mig

    class _Log:
        def list_sessions(self) -> list[dict]:
            return [{"key": f"dashboard_{B}", "agent": "kirocrew-conductor"}]

        def get_metadata(self, key: str) -> dict:
            return {"agent": "kirocrew-conductor", "created_by": A}

    _tree(monkeypatch, parents={W: B}, created={B: A, W: A})
    worker = _slot(W, "kirocrew-worker", _created_by=A)
    state = SimpleNamespace(_slots={W: worker}, conversation_log=_Log())
    assert await mig.learn_closed_roots(state) is True
    assert B in crew_mode.known_roots()
    assert _stamps([worker], {W: _edge(B)})[W] == (B, False)
    # Already known: no frame owed.
    assert await mig.learn_closed_roots(state) is False


# ── what the release does not open ───────────────────────────────────────────


def test_the_owner_tab_admission_still_refuses_a_released_conductor(monkeypatch):
    """``_owner_tab_conductor`` reads ``_created_by`` itself: a chat another session
    opened gets no session-control admission by becoming a root."""
    from kiro_crew.dashboard import session_control as sc

    _tree(monkeypatch, parents={}, created={B: A})
    live_b = _slot(
        B, _created_by=A, linked_session_key="", channel_origin=False, _origin="", memory_store=""
    )
    assert crew_mode.slot_is_crew_mode_root(live_b)
    state = SimpleNamespace(get_slot=lambda key: live_b if key == B else None)
    assert not sc._owner_tab_conductor(state, B)
    # The same chat with no stamp is the person's own tab, and is admitted.
    live_b._created_by = ""
    assert sc._owner_tab_conductor(state, B)


@pytest.mark.parametrize("routing_live", [True, False], ids=["routing-on", "routing-off"])
def test_a_released_conductors_read_of_a_worker_handed_to_it_follows_the_routing_switch(
    monkeypatch, routing_live
):
    """The root's own-worker read exemption is inert while the routing is off. On, it
    serves the released conductor as it serves any root: only for a worker the tree
    holds under it, and never for the creator the worker was handed away from."""
    from kiro_crew.dashboard.chat_turn.tool_approval import _crew_root_own_worker_call

    _tree(monkeypatch, parents={W: B}, created={B: A, W: A})
    monkeypatch.setattr(crew_mode, "APPROVAL_ROUTING_LIVE", routing_live)
    a = _slot(A, _lineage_minted=False)
    b = _slot(B, _created_by=A, _lineage_minted=True)
    w = _slot(W, "kirocrew-worker", _created_by=A, _lineage_minted=True)
    state = SimpleNamespace(_slots={A: a, B: b, W: w})
    read = SimpleNamespace(
        sub_session_id="",
        mcp_identity_trusted=True,
        raw_params_trusted=True,
        mcp_server_name="kirocrew-dashboard",
        tool_name="session_status",
        raw_tool_params={"target": W},
    )
    assert _crew_root_own_worker_call(state, b, read) is routing_live
    assert _crew_root_own_worker_call(state, a, read) is False
