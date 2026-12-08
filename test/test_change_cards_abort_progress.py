"""Change cards: a withdrawn first step leaves no step progress on the card."""

from __future__ import annotations

from change_cards_helpers import SLOT

from kiro_crew.dashboard.change_cards import CardStore


def _card(tmp_path, status: str) -> tuple[CardStore, dict]:
    store = CardStore(tmp_path / "c.json")
    store._ensure_loaded()
    rec = {
        "id": "cc_abortprog",
        "slot_key": SLOT,
        "kind": "setting.change",
        "revision": 1,
        "status": status,
        "params": {},
        "plan": {"apply": [{"method": "POST"}], "undo": [{"method": "POST"}]},
        "evidence": [{}] if status == "applied" else [],
        "undo_evidence": [],
        "progress": None,
        "inflight": None,
        "expires_at": 10**12,
        "finished_at": 1.0,
    }
    store._cards[rec["id"]] = rec
    return store, rec


def test_a_withdrawn_first_undo_step_clears_its_progress(tmp_path):
    store, rec = _card(tmp_path, "applied")
    store.begin_step(rec, revision=1, op="undo", index=0)
    store.abort_step(rec)
    assert rec["progress"] is None
    assert store._evictable(rec)


def test_a_withdrawn_first_apply_step_clears_its_progress(tmp_path):
    store, rec = _card(tmp_path, "pending")
    store.begin_step(rec, revision=1, op="apply", index=0)
    store.abort_step(rec)
    assert rec["status"] == "pending"
    assert rec["progress"] is None
