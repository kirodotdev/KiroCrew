"""The background lesson read derives each stored lesson's tier once, not once per read."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import vector_memory
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime import lessons

QUERY = "rotate the zorblax gateway keys before the release"
BACKGROUND = {
    "background": True,
    "cap": 7458,
    "hard_cap": 468441,
    "directive_budget": 37000,
    "experience_budget": 1650,
    "authority_order": "enforce",
    "lesson_fold": "enforce",
    "relevance_rule": "enforce",
}
TIERS = ("always", "on_topic", None)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[VectorMemoryStore]:
    memory = VectorMemoryStore(db_path=tmp_path / "mem.db")
    memory.init()
    ticks = iter(f"2026-01-01T00:00:00.{tick:06d}+00:00" for tick in range(1, 100_000))
    monkeypatch.setattr(vector_memory, "_now_iso", lambda: next(ticks))
    yield memory
    memory.close()


def _word(n: int) -> str:
    """A pronounceable word unique to *n*, so no two seeded rules share their terms."""
    letters = []
    for _ in range(3):
        n, digit = divmod(n, 70)
        letters.append("bdfgklmnprstvz"[digit % 14] + "aeiou"[digit // 14])
    return "".join(letters) + "x"


def _seed(store: VectorMemoryStore, count: int) -> None:
    for i in range(count):
        words = " ".join(_word(i * 4 + k) for k in range(4))
        rule = f"{words} zorblax gateway" if i % 5 == 0 else words
        store.write_lesson(
            rule,
            negative=f"Never skip key {i}" if i % 4 == 0 else None,
            applies=TIERS[i % len(TIERS)],
        )
    store.write_lesson("部署前必须运行数据库迁移", negative="不要跳过迁移", applies="always")


def _set_value(store: VectorMemoryStore, key: str, value_json: str) -> None:
    with store._db_lock, store.db:
        store.db.execute(
            "UPDATE semantic_memory SET value_json = ? WHERE key = ?", (value_json, key)
        )


def _damage(store: VectorMemoryStore) -> list[str]:
    """Plant an undecodable row, a non-object row, an unknown tier and a duplicate text."""
    keys = [row["key"] for row in reversed(store.get_lessons())]
    _set_value(store, keys[0], "Keep lessons in sync.")
    _set_value(store, keys[1], json.dumps("Keep the gateway keys in sync before release."))
    unknown = json.loads(next(r for r in store.get_lessons() if r["key"] == keys[2])["value_json"])
    unknown["applies"] = "sometimes"
    _set_value(store, keys[2], json.dumps(unknown))
    duplicate = next(r for r in store.get_lessons() if r["key"] == keys[3])["value_json"]
    _set_value(store, keys[4], duplicate)
    return keys


def _main_tier(value_json: str) -> str:
    """The tier split's per-row work without any memo."""
    return lessons._lesson_applies(json.loads(value_json))


def _reference(store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch) -> str:
    with monkeypatch.context() as m:
        m.setattr(lessons, "_stored_lesson_applies", _main_tier, raising=False)
        return store.get_lessons_context(query_text=QUERY, **BACKGROUND)


class _Recorder:
    """``json`` for the lessons module, counting each decode made by the context read."""

    def __init__(self) -> None:
        self.decoded: list[str] = []

    def __getattr__(self, name: str) -> object:
        return getattr(json, name)

    def loads(self, text: str, *args: object, **kwargs: object) -> object:
        self.decoded.append(text)
        return json.loads(text, *args, **kwargs)


def test_second_background_read_decodes_no_row_again(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unchanged store is decoded on the first background read only."""
    _seed(store, 12)
    lessons._lesson_render_fields.cache_clear()
    memo = getattr(lessons, "_stored_lesson_applies", None)
    if memo is not None:
        memo.cache_clear()
    recorder = _Recorder()
    monkeypatch.setattr(lessons, "json", recorder)

    first = store.get_lessons_context(query_text=QUERY, **BACKGROUND)
    assert recorder.decoded, "the first read decodes the rows it has not seen"
    recorder.decoded.clear()
    second = store.get_lessons_context(query_text=QUERY, **BACKGROUND)

    assert second == first
    assert recorder.decoded == []


def test_memo_output_matches_the_uncached_split_cold_warm_and_after_a_change(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Byte-identical blocks over damaged rows, CJK text, duplicates and every tier."""
    _seed(store, 300)
    assert len(store.get_lessons()) == 301
    keys = _damage(store)
    memo = getattr(lessons, "_stored_lesson_applies", None)
    if memo is not None:
        memo.cache_clear()
    lessons._lesson_render_fields.cache_clear()

    expected = _reference(store, monkeypatch)
    cold = store.get_lessons_context(query_text=QUERY, **BACKGROUND)
    warm = store.get_lessons_context(query_text=QUERY, **BACKGROUND)
    assert cold == expected
    assert warm == expected
    assert "部署前必须运行数据库迁移" in expected
    assert "Keep lessons in sync." not in expected

    # A finding promoted to a standing rule is a new stored text, so a new entry.
    row = next(r for r in store.get_lessons() if r["key"] == keys[6])
    value = json.loads(row["value_json"])
    value["applies"] = "on_topic" if value.get("applies") == "always" else "always"
    _set_value(store, keys[6], json.dumps(value))

    changed = _reference(store, monkeypatch)
    assert changed != expected
    assert store.get_lessons_context(query_text=QUERY, **BACKGROUND) == changed


def test_a_store_wider_than_the_memo_bypasses_it(
    store: VectorMemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass that cannot fit the memo neither fills it nor changes the block."""
    _seed(store, 9)
    expected = _reference(store, monkeypatch)
    lessons._stored_lesson_applies.cache_clear()
    monkeypatch.setattr(lessons, "_LESSON_RENDER_CACHE_SIZE", 3)

    assert store.get_lessons_context(query_text=QUERY, **BACKGROUND) == expected
    assert lessons._stored_lesson_applies.cache_info().currsize == 0
