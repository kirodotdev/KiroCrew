"""Main's own tests for ``test_crew_log_session_tree_spawned.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import emit
from kiro_crew.crew_log import session_tree as stp_session_tree
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store as crew_store
from kiro_crew.crew_log.session_tree import (
    EdgeRecord,
    OpenedRecord,
    SessionTree,
)
from kiro_crew.crew_log.session_tree_projection import CHECKPOINT_NAME, SessionTreeProjection


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


GATEWAY = "gateway"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Own data home per test, and no checkpoint write armed on the real pool. Patched
    through ``_floor_monkeypatch`` so a test's own ``monkeypatch.undo()`` cannot lift it."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.executors.maintenance_executor",
        lambda: type("_NoPool", (), {"submit": staticmethod(lambda *a, **k: None)}),
    )
    stp.reset_for_tests()
    yield
    stp.reset_for_tests()
    emit.reset_caches()


def _rec(sid: str, slot: str, created: int = 1, parent: str | None = None) -> OpenedRecord:
    return OpenedRecord(sid=sid, slot=slot, created_at=created, parent_slot=parent)


def _spawn(child: str, creator: str, sid: str, at: int = 10, seq: int = 2) -> EdgeRecord:
    return EdgeRecord(slot=child, parent_slot=creator, at=at, sid=sid, seq=seq)


def _open_creator(sid: str, slot: str) -> None:
    emit.on_session_opened(sid, agent="kirocrew", slot=slot, model="opus", cwd="/w", owner="o")


def _restart() -> SessionTreeProjection:
    """What a gateway restart leaves: no in-memory state, only the disk."""
    stp.reset_for_tests()
    emit.reset_caches()
    revived = SessionTreeProjection()
    revived.ensure_seeded()
    return revived


def _checkpoint_path():
    return crew_store.crew_log_root(lg.KIND_SESSION) / "projections" / CHECKPOINT_NAME


# ── the fold ───────────────────────────────────────────────────────────────


# ── the emitter and the restart ────────────────────────────────────────────


# ── the bound ──────────────────────────────────────────────────────────────


def _spawn_many(creator_sid: str, creator: str, children: list[str]) -> None:
    _open_creator(creator_sid, creator)
    for child in children:
        emit.on_session_spawned(creator_sid, creator_slot=creator, child_slot=child)
    assert_drained()


def test_a_cut_read_of_spawns_whose_children_self_record_stays_complete(_floor_monkeypatch):
    """A creator past the per-unit bound whose children have ALL opened their own log
    naming a parent is not a cut answer the fold needs: those spawns are dead weight the
    child's own ``session/opened.parent`` wins over, so dropping them past the cap must
    leave the reading complete and keep adopt/release lineage working."""
    _floor_monkeypatch.setattr(stp_session_tree, "SPAWNED_PER_UNIT_CAP", 3)
    children = ["W1", "W2", "W3", "W4", "W5"]
    _spawn_many("s-l", "L", children)
    # Every child then took its first turn and opened its own log, naming L as parent --
    # the ordinary life of a child once it starts, which makes its spawn redundant.
    for i, child in enumerate(children):
        emit.on_session_opened(
            f"s-{child.lower()}",
            agent="kirocrew",
            slot=child,
            model="opus",
            cwd="/w",
            owner="o",
            parent_slot="L",
            parent_sid="s-l",
        )
    assert_drained()

    directory = crew_store.unit_dir_for(lg.KIND_SESSION, "s-l")
    # The held set is ALWAYS the newest ``limit`` spawns -- a pure function of the
    # creator's own log, so it caches soundly by that log's identity. ``self_parented``
    # relaxes only the cut flag: every dropped spawn here is a self-parented child, so
    # the scan is NOT cut even though it dropped two -- but hit_cap stays True, so a
    # caller still refuses to cache the scan (a child's own log can later vanish).
    kept_known, cut_when_known, hit_cap_known = crew_store.find_spawned_entries(
        directory, 3, set(children)
    )
    assert [e.data["child"]["slot"] for e in kept_known] == ["W3", "W4", "W5"]
    assert cut_when_known is False and hit_cap_known is True
    # Without that knowledge the same held set reports cut -- the signal is intact for a
    # caller that cannot name self-parented children.
    kept_blind, cut_when_blind, hit_cap_blind = crew_store.find_spawned_entries(directory, 3)
    assert [e.data["child"]["slot"] for e in kept_blind] == ["W3", "W4", "W5"]
    assert cut_when_blind is True and hit_cap_blind is True

    reading = SessionTree().reading(with_edges=True)
    assert all(reading.nodes[c].parent_slot == "L" for c in children)
    assert reading.incomplete is False
    assert "s-l" not in reading.suspect_sids

    revived = _restart()
    assert all(revived.nodes()[c].parent_slot == "L" for c in children)
    assert revived.reading().incomplete is False


# ── session_control's call ─────────────────────────────────────────────────


def test_session_control_records_only_a_witnessed_mint(_floor_monkeypatch):
    from kiro_crew.dashboard import session_control as sc

    calls: list[tuple] = []

    def _fake(sid, **kw):
        settled = kw.pop("on_settled")
        calls.append((sid, kw))
        settled(True)

    _floor_monkeypatch.setattr(sc.crew_log_emit, "on_session_spawned", _fake)
    minted = SimpleNamespace(key="W", _lineage_minted=True, _created_by="L", _created_by_sid="s-l")
    assert asyncio.run(sc._record_spawn("L", minted)) is True
    assert calls == [("s-l", {"creator_slot": "L", "child_slot": "W"})]

    calls.clear()
    # Restored (no witness), no creator session, or a caller that is not the minter.
    for caller, child in [
        ("L", SimpleNamespace(**{**vars(minted), "_lineage_minted": False})),
        ("L", SimpleNamespace(**{**vars(minted), "_created_by_sid": ""})),
        ("OTHER", minted),
    ]:
        assert asyncio.run(sc._record_spawn(caller, child)) is True
    assert calls == []
