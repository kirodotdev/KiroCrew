"""A ``lesson.*`` item copied in the semantic table's shape keeps its rule.

The Current Semantic Memory table shows every row under ``value_json``. For a
``pref.*`` / ``project.*`` / ``user.*`` row that field is JSON text
(``"\\"GitHub Actions\\""``), but a ``lesson.*`` row shows its rule's prose there
(``_semantic_snapshot``'s ``_prompt_value``). A reply that copies the table's row
shape, the case ``value_from_value_json`` exists for, therefore sends a lesson as
plain prose under ``value_json``. That prose must reach the lessons path as the rule,
not be dropped as "a non-text value". Every other key keeps the writers' rules for
undecodable text. A real V1 store and a whole pass; all data is synthetic.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from consolidation_lease_helpers import lease_aware_log

from kiro_crew.consolidation_semantic_shape import value_from_value_json
from kiro_crew.history import HistoryConsolidator
from kiro_crew.history_consolidation_memory import _semantic_snapshot
from kiro_crew.testing.wait import finished
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime.lessons import _LESSON_NEGATIVE_SEP

_OLD_RULE = "Run the test suite with uv run pytest"
_NEW_RULE = "Run the test suite with uv run pytest -n 4, never bare pytest"


def _consolidator(store: VectorMemoryStore) -> HistoryConsolidator:
    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (
        [{"role": "user", "content": "no, always run the tests with uv run pytest -n 4"}],
        1,
        0,
        0,
    )
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(
        log=log, memory=memory, sessions=None, vector_store=store, migrated=True
    )


async def _table(store: VectorMemoryStore) -> list[dict]:
    async def _pool(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    *_, entries = await _semantic_snapshot(
        logging.getLogger("test"), store, private_policy=False, run_pool=_pool
    )
    return entries


def _lesson_rules(store: VectorMemoryStore) -> list[str]:
    return [
        json.loads(row["value_json"]).get("rule")
        for row in store.get_all_semantic()
        if str(row["key"]).startswith("lesson.")
    ]


@pytest.fixture
def store(tmp_path, opened):
    s = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", embedding_dim=4))
    s.init()
    s.write_lesson(_OLD_RULE, category="tool", source="consolidation:s0")
    return s


@pytest.mark.asyncio
async def test_a_lesson_copied_in_the_tables_shape_reaches_the_lessons_path(store) -> None:
    (row,) = [e for e in await _table(store) if e["key"].startswith("lesson.")]
    # The table shows the lesson's prose, not JSON text, under value_json.
    assert row["value_json"] == _OLD_RULE
    with pytest.raises(ValueError):
        json.loads(row["value_json"])
    # The model answers in that row's shape with the refined rule.
    reply = {
        "semantic": [
            {
                "key": row["key"],
                "value_json": _NEW_RULE,
                "confidence": 0.9,
                "category": "tool",
            }
        ]
    }
    c = _consolidator(store)

    async def fake_llm(prompt: str, *, memory_store: str = "", session_key: str = "") -> dict:
        if prompt.startswith("Label stored memory items."):
            return {"kinds": {}}
        return reply

    with patch.object(c, "_call_llm", side_effect=fake_llm):
        await finished(c._consolidate("k", include_history=True), "consolidation pass")

    assert _NEW_RULE in _lesson_rules(store), _lesson_rules(store)


def test_the_shape_reads_a_lessons_prose_as_its_value() -> None:
    item = {"key": "lesson.4bdb2dcb8cdb", "value_json": _NEW_RULE, "confidence": 0.9}
    read = value_from_value_json({"semantic": [item]}, logging.getLogger("test"))
    assert read["semantic"] == [{"key": item["key"], "value": _NEW_RULE, "confidence": 0.9}]


# Inputs the change must leave as on the pin.
_UNCHANGED = [
    pytest.param(
        {"key": "project.widgetd.ci", "value_json": "GitHub Actions"}, id="prose-non-lesson"
    ),
    pytest.param({"key": "pref.theme", "value_json": "dark mode"}, id="prose-pref"),
    pytest.param({"key": "lesson.x", "value_json": "null"}, id="lesson-json-null"),
    pytest.param({"key": "lesson.x", "value_json": 7}, id="lesson-not-a-string"),
    pytest.param({"key": "lesson.x", "value_json": "[" * 100_000}, id="lesson-nested-too-deep"),
    pytest.param({"key": "lesson.x", "value_json": "prose", "delete": True}, id="lesson-delete"),
    pytest.param(
        {"key": "lesson.x", "value": "kept", "value_json": "prose"}, id="lesson-value-wins"
    ),
    pytest.param({"value_json": "prose"}, id="no-key"),
    pytest.param({"key": "lesson.x", "value_json": "  "}, id="lesson-blank-prose"),
    # Broken JSON text, not prose: left for the reroute to drop as on main.
    pytest.param({"key": "lesson.x", "value_json": '{"rule": "x"'}, id="lesson-broken-object"),
    pytest.param({"key": "lesson.x", "value_json": "[" * 500}, id="lesson-broken-array"),
    pytest.param({"key": "lesson.x", "value_json": ' "unclosed'}, id="lesson-broken-string"),
    # The table's display of a rule with a negative: which part is the rule is not known.
    pytest.param(
        {"key": "lesson.x", "value_json": f"Use uv{_LESSON_NEGATIVE_SEP}bare pip"},
        id="lesson-negative-display",
    ),
]


@pytest.mark.parametrize("item", _UNCHANGED)
def test_other_items_are_left_as_on_the_pin(item: dict) -> None:
    result = {"semantic": [item]}
    assert value_from_value_json(result, logging.getLogger("test")) is result


def test_a_lesson_sent_as_json_text_reads_as_before() -> None:
    item = {"key": "lesson.x", "value_json": json.dumps(_NEW_RULE)}
    read = value_from_value_json({"semantic": [item]}, logging.getLogger("test"))
    assert read["semantic"] == [{"key": "lesson.x", "value": _NEW_RULE}]


def test_a_member_store_keeps_a_lesson_copied_in_the_tables_shape(tmp_path, monkeypatch) -> None:
    # The member path reads the same shared result (``HistoryConsolidator._consolidate``).
    from member_memory_helpers import declare_v2_store

    from kiro_crew import memory_stores
    from kiro_crew.history_consolidation_memory import _reroute_lesson_semantic_keys
    from kiro_crew.vector_memory import open_member_database

    monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "stores")
    directory = declare_v2_store(tmp_path, "member-alice")
    member = open_member_database(
        directory / "memory.db", member_id="alice", store_id="member-alice", embedding_dim=4
    )
    try:
        log = logging.getLogger("test")
        reply = {"semantic": [{"key": "lesson.abc", "value_json": _NEW_RULE, "confidence": 0.9}]}
        result = _reroute_lesson_semantic_keys(value_from_value_json(reply, log), log)
        member.apply_consolidation(
            source_id="src-0",
            session_key="s1",
            source_total=1,
            result=result,
            snapshot={},
            messages=[{"role": "user", "content": "always run tests with uv run pytest -n 4"}],
        )
        assert any(_NEW_RULE in rule for rule in _lesson_rules(member)), _lesson_rules(member)
    finally:
        member.close()
