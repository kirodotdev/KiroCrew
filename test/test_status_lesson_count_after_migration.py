"""The status lesson count agrees with the lessons list after the V1 migration.

The gateway's boot migration (``VectorMemoryStore.migrate_from_markdown``) copies
every ``lessons.jsonl`` row into the vector store and leaves the file in place.
From then on the vector tier answers ``GET /api/lessons``. ``_count_lessons`` (the
``lessons`` field of ``/api/status``, the WS status frame and ``kirocrew status``)
must count those same rows, not the vector rows plus the file's copies of them.

Real ``LessonStore`` file, real ``VectorMemoryStore`` (SQLite under ``tmp_path``),
real migration; only the ``context_builder`` holder is a stand-in.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard.handlers import cron
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.learn import Lesson, LessonStore

RULES = ("always rebase before pushing", "run the linter first", "prefer uv over pip")


def _migrated_state(tmp_path, monkeypatch):
    from kiro_crew import vector_memory as vm
    from kiro_crew.vector_memory import VectorMemoryStore

    data = tmp_path / "data"
    data.mkdir()
    jsonl = LessonStore(base_dir=data)
    for rule in RULES:
        jsonl.save(Lesson(ts="2026-01-01T00:00:00Z", rule=rule, category="tool"))
    monkeypatch.setattr(vm, "config_dir", lambda: data)
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
    store.init()
    assert store.migrate_from_markdown()["semantic"] == len(RULES)
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(**{"list_jobs.return_value": []}),
        lessons=LessonStore(base_dir=data),
        start_time=0.0,
        subagents=MagicMock(count=0),
    )
    state.context_builder = SimpleNamespace(memory=SimpleNamespace(vector_store=store))
    return state, store


def test_migrated_lessons_are_counted_once(tmp_path, monkeypatch):
    state, store = _migrated_state(tmp_path, monkeypatch)
    try:
        # The file is kept beside the store it was migrated into.
        assert len(state.lessons.load_all()) == len(RULES)
        assert store.count_lessons() == len(RULES)
        assert state._count_lessons() == len(RULES)
    finally:
        store.close()


def test_a_deleted_lesson_leaves_the_status_count(tmp_path, monkeypatch):
    state, store = _migrated_state(tmp_path, monkeypatch)
    try:
        assert store.delete_lesson(RULES[0], exact=True)
        assert store.count_lessons() == len(RULES) - 1
        assert state._count_lessons() == len(RULES) - 1
    finally:
        store.close()


async def _listed_total(state, store) -> int:
    """The ``total`` the real ``GET /api/lessons`` handler answers for *store*."""
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    request.query = {}
    with (
        patch.object(cron, "_blocks_reads_session", return_value=False),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=(None, None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=store)),
        patch.object(cron, "_get_active_workspace", return_value="default"),
        patch.object(cron, "_sel", return_value=MagicMock()),
    ):
        resp = await cron.api_lessons(request)
    assert resp.status == 200
    return json.loads(resp.text)["total"]


@pytest.mark.asyncio
async def test_a_store_of_only_undecodable_lessons_counts_the_jsonl_rows_listed(tmp_path) -> None:
    """A V1 store whose only lesson rows do not decode leaves the list on the JSONL file."""
    from kiro_crew.vector_memory import VectorMemoryStore

    data = tmp_path / "data"
    data.mkdir()
    jsonl = LessonStore(base_dir=data)
    for rule in RULES:
        jsonl.save(Lesson(ts="2026-01-01T00:00:00Z", rule=rule, category="tool"))
    store = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
    store.init()
    try:
        assert store.write_lesson("prefer small pull requests", "knowledge")
        with store._db_lock, store.db:
            store.db.execute(
                "UPDATE semantic_memory SET value_json = 'not json' WHERE key LIKE 'lesson.%'"
            )
        assert store.count_lessons() == 1 and not store.has_any_decodable_lesson()
        state = DashboardState(
            sessions=MagicMock(count=0),
            crons=MagicMock(**{"list_jobs.return_value": []}),
            lessons=LessonStore(base_dir=data),
            start_time=0.0,
            subagents=MagicMock(count=0),
        )
        state.context_builder = SimpleNamespace(memory=SimpleNamespace(vector_store=store))
        listed = await _listed_total(state, store)
        assert listed == len(RULES)
        assert state._count_lessons() == listed
    finally:
        store.close()
