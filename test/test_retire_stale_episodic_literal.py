"""A changed semantic value retires only episodes that hold the old value literally.

The text fallback of ``retire_stale_episodic_v1`` matches ``"<key suffix>: <old value>"``
as a phrase. ``%`` and ``_`` inside the old value or the key's last segment are literal
characters of that phrase, not ``LIKE`` wildcards. Every case drives the real write path:
episodes are written, a semantic value is set, then changed.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_constants import _MAX_EPISODIC_RETIRED_PER_WRITE


@pytest.fixture
def make_store(tmp_path: Path):
    """Open stores with no embedder, so only the text fallback runs; closed on teardown."""
    opened: list[VectorMemoryStore] = []

    def _open(*, v2: bool = False) -> VectorMemoryStore:
        store = VectorMemoryStore(db_path=tmp_path / f"mem{len(opened)}.db", embedding_dim=8)
        store.init()
        if v2:
            store._memory_version = 2
        opened.append(store)
        return store

    with mock.patch.object(VectorMemoryStore, "_try_embed", return_value=None):
        try:
            yield _open
        finally:
            for store in opened:
                store.close()


def _live(store: VectorMemoryStore) -> set[str]:
    rows = store._fetch_all_locked("SELECT text FROM episodic_memories WHERE is_deleted=0")
    return {r["text"] for r in rows}


def _change_value(store: VectorMemoryStore, key: str, old: str, new: str, episodes) -> set[str]:
    """Write *episodes*, set *key* to *old*, change it to *new*; return the retired texts."""
    for text in episodes:
        assert store.write_episodic(text, conversation_id="c1")
    assert store.set_semantic(key, old, 1.0, "user_explicit") is None
    before = _live(store)
    assert store.set_semantic(key, new, 1.0, "user_explicit") is None
    return before - _live(store)


def test_underscore_in_old_value_is_not_a_wildcard(make_store):
    store = make_store()
    retired = _change_value(
        store,
        "user.theme",
        "dark_mode",
        "light",
        ["theme: dark_mode on all screens", "theme: dark mode screens", "theme: darkXmode typo"],
    )
    assert retired == {"theme: dark_mode on all screens"}


def test_percent_in_old_value_is_not_a_wildcard(make_store):
    store = make_store()
    retired = _change_value(
        store, "user.quota", "50%", "60%", ["quota: 50% of seats", "quota: 500 seats"]
    )
    assert retired == {"quota: 50% of seats"}


def test_second_pattern_without_colon_is_literal_too(make_store):
    store = make_store()
    retired = _change_value(
        store,
        "user.theme",
        "dark_mode",
        "light",
        ["theme dark_mode in the header", "theme dark mode in the header"],
    )
    assert retired == {"theme dark_mode in the header"}


def test_plain_value_keeps_the_substring_heuristic(make_store):
    store = make_store()
    episodes = [
        "color: red is the favourite",
        "color: reddish tones in the logo",
        "color red for the sign",
        "color: blue is calm",
    ]
    retired = _change_value(store, "user.color", "red", "blue", episodes)
    assert retired == set(episodes[:3])


def test_backslash_in_old_value_matches_literally(make_store):
    store = make_store()
    retired = _change_value(
        store,
        "user.share",
        "srv\\docs",
        "srv\\files",
        ["share: srv\\docs is mounted", "share: srvXdocs is mounted", "share: srv/docs is mounted"],
    )
    assert retired == {"share: srv\\docs is mounted"}


def test_budget_is_spent_newest_first(make_store):
    store = make_store()
    episodes = [f"region: tokyo note {i}" for i in range(6)]
    retired = _change_value(store, "user.region", "tokyo", "paris", episodes)
    rows = store._fetch_all_locked(
        "SELECT text FROM episodic_memories ORDER BY created_at DESC, id LIMIT ?",
        (_MAX_EPISODIC_RETIRED_PER_WRITE,),
    )
    assert len(retired) == _MAX_EPISODIC_RETIRED_PER_WRITE == 3
    assert retired == {r["text"] for r in rows}


def test_wildcard_only_matches_do_not_spend_the_budget(make_store):
    store = make_store()
    literal = "quota: 50% of seats"
    decoys = [f"quota: 50{i} seats" for i in range(_MAX_EPISODIC_RETIRED_PER_WRITE)]
    for text in (literal, *decoys):
        assert store.write_episodic(text, conversation_id="c1")
    with store._db_lock:
        for age, text in enumerate((literal, *decoys)):
            store.db.execute(
                "UPDATE episodic_memories SET created_at = ? WHERE text = ?",
                (f"2026-01-01 00:00:0{age}", text),
            )
        store.db.commit()
    assert store.set_semantic("user.quota", "50%", 1.0, "user_explicit") is None
    before = _live(store)
    assert store.set_semantic("user.quota", "60%", 1.0, "user_explicit") is None
    assert before - _live(store) == {literal}


def test_retirement_is_audited_and_restorable(make_store):
    store = make_store()
    retired = _change_value(
        store, "user.theme", "dark_mode", "light", ["theme: dark_mode on all screens"]
    )
    assert retired == {"theme: dark_mode on all screens"}
    listed = store.get_retired_episodic()
    assert [r["text"] for r in listed] == ["theme: dark_mode on all screens"]
    assert store.restore_episodic(listed[0]["id"])
    assert "theme: dark_mode on all screens" in _live(store)


def test_vector_arm_still_retires_a_similar_episode(make_store):
    store = make_store()
    assert store.write_episodic("the palette discussion went long", conversation_id="c1")
    assert store.set_semantic("user.theme", "dark_mode", 1.0, "user_explicit") is None
    candidates = [dict(r, cosine_sim=0.9) for r in store.get_episodic_list(limit=50)]
    with (
        mock.patch.object(store, "_try_embed", return_value=[0.1] * 8),
        mock.patch.object(store, "search_episodic", return_value=candidates),
    ):
        assert store.set_semantic("user.theme", "light", 1.0, "user_explicit") is None
    assert "the palette discussion went long" not in _live(store)


def test_member_arm_compares_literally_already(make_store):
    store = make_store(v2=True)
    retired = _change_value(
        store,
        "user.theme",
        "dark_mode",
        "light",
        [
            "user.theme: dark_mode on all screens",
            "user.theme: dark mode screens",
            "user.theme: dark_modeX",
        ],
    )
    assert "user.theme: dark_mode on all screens" in retired
    assert "user.theme: dark mode screens" not in retired
