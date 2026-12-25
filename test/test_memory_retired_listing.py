"""``kirocrew memory retired`` says what superseded each episode it lists.

``get_retired_episodic`` reads the superseding key from the ``conflict_retire``
event's ``new_value``. A Global (V1) retirement records none there
(``retire_stale_episodic_v1`` passes None), and Global is the only store this verb
reaches, so its rows say the key was not recorded instead of naming a key ``None``.
A retirement that recorded its key keeps naming it.

Driven through the real ``kirocrew`` entry point against the per-test data home.
"""

from __future__ import annotations

import unittest.mock

import pytest

from kiro_crew.cli import main
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore

_KEY = "pref.editor"
_EPISODE = "The user said their editor vim is the one they use every day."


def _global_store() -> VectorMemoryStore:
    db_path = resolve_store_path(DEFAULT_MEMORY_STORE)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=db_path)
    store.init()
    return store


def _listing(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    with unittest.mock.patch("sys.argv", ["kirocrew", "memory", "retired"]):
        main()
    return capsys.readouterr().out


def test_a_global_fact_change_lists_its_episode_without_a_key_named_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _global_store()
    try:
        assert store.set_semantic(_KEY, "vim", 0.9, "user_explicit") is None
        assert store.write_episodic(_EPISODE, source="test", importance=0.6) is True
        assert store.set_semantic(_KEY, "emacs", 0.95, "user_explicit") is None
        (retired,) = store.get_retired_episodic()
        assert retired["superseded_by"] is None
    finally:
        store.close()

    assert _listing(capsys) == (
        f"  {retired['id']}  superseded by a fact change (key not recorded)\n    {_EPISODE}\n"
    )


def test_a_retirement_that_recorded_its_key_still_names_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _global_store()
    try:
        assert store.write_episodic(_EPISODE, source="test", importance=0.6) is True
        (row,) = store.db.execute("SELECT id FROM episodic_memories").fetchall()
        # The helper a member V2 retirement goes through, with the key it records.
        with store._db_lock, store.db:
            store._retire_one_episodic(row["id"], _EPISODE, _KEY)
    finally:
        store.close()

    assert _listing(capsys) == f"  {row['id']}  superseded by {_KEY}\n    {_EPISODE}\n"


def test_a_store_with_nothing_retired_keeps_its_line(capsys: pytest.CaptureFixture[str]) -> None:
    _global_store().close()

    assert _listing(capsys) == "No episodes were superseded by a semantic write.\n"
