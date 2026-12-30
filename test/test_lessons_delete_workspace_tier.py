"""A workspace-tier ``DELETE /api/lessons`` reaches only that workspace's file.

Vector rows carry no workspace tier, so a delete with
``{"scope": "workspace", "workspace": "ws-1"}`` must skip the vector store even
when it holds a matching GLOBAL lesson, and remove only the ws-1 row.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import cron
from kiro_crew.learn import LessonStore
from kiro_crew.vector_memory import VectorMemoryStore

pytestmark = pytest.mark.asyncio

BODY = {"rule": "use tabs", "scope": "workspace", "workspace": "ws-1"}


def _ws_store(tmp_path) -> LessonStore:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "lessons.jsonl").write_text(
        json.dumps({"ts": "t1", "rule": "use tabs for indentation in this repo"}) + "\n",
        encoding="utf-8",
    )
    return LessonStore(base_dir=ws_dir)


async def _delete(state, vector_store, *, own="ws-1", replaces=False) -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_route("*", "/api/lessons", cron.api_lessons_delete)
    with (
        patch.object(cron, "_recognize_session", new=AsyncMock(return_value=None)),
        patch.object(cron, "_blocks_reads_session", return_value=False),
        patch.object(cron, "_sel"),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=("", None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=vector_store)),
        patch.object(cron, "_get_active_workspace", return_value=own),
        patch(
            "kiro_crew.memory_provider.chokepoints.session_route",
            return_value=MagicMock(replaces=replaces),
        ),
        patch("kiro_crew.memory_provider.lesson_routes.delete", new=AsyncMock()) as provider,
        patch.object(
            cron.KiroCrewConfig,
            "load",
            return_value=MagicMock(workspaces={"ws-1": MagicMock(dir="ws-1")}),
        ),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.delete(
                "/api/lessons", json=BODY, headers={"X-Session-Key": "dashboard:ui"}
            )
            if replaces:
                provider.assert_not_awaited()
            return resp.status, await resp.json()


def _state(tmp_path, ws_store: LessonStore) -> MagicMock:
    global_dir = tmp_path / "global"
    global_dir.mkdir()
    state = MagicMock()
    state.lessons = LessonStore(base_dir=global_dir)
    state.context_builder.get_lessons_for = MagicMock(return_value=ws_store)
    return state


async def test_workspace_delete_skips_a_populated_v1_vector_tier(tmp_path) -> None:
    vs = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    vs.init()
    try:
        assert vs.write_lesson("Always use tabs in Makefiles", "knowledge")
        assert vs.write_lesson("Run the gate before pushing", "knowledge")
        ws_store = _ws_store(tmp_path)
        state = _state(tmp_path, ws_store)

        assert await _delete(state, vs) == (200, {"ok": True})

        assert sorted(json.loads(le["value_json"])["rule"] for le in vs.get_lessons()) == [
            "Always use tabs in Makefiles",
            "Run the gate before pushing",
        ]
        assert ws_store.load_all() == []
        state.context_builder.get_lessons_for.assert_called_with("ws-1")
    finally:
        vs.close()


async def test_workspace_delete_never_reaches_a_v2_store(tmp_path) -> None:
    vs = MagicMock(algorithm_version="v2")
    vs.get_lessons.return_value = [{"rule": "Always use tabs in Makefiles"}]
    ws_store = _ws_store(tmp_path)

    assert await _delete(_state(tmp_path, ws_store), vs) == (200, {"ok": True})

    vs.delete_lesson.assert_not_called()
    assert ws_store.load_all() == []


async def test_another_sessions_workspace_is_refused_on_a_v2_store(
    tmp_path,
) -> None:
    vs = MagicMock(algorithm_version="v2")
    vs.get_lessons.return_value = [{"rule": "Always use tabs in Makefiles"}]
    ws_store = _ws_store(tmp_path)

    status, body = await _delete(_state(tmp_path, ws_store), vs, own="ws-2")

    assert (status, body["code"]) == (403, "workspace_not_owned")
    vs.delete_lesson.assert_not_called()
    assert [le.rule for le in ws_store.load_all()] == ["use tabs for indentation in this repo"]


async def test_a_replacing_provider_leaves_both_stores_untouched(tmp_path) -> None:
    vs = MagicMock(algorithm_version="v2")
    ws_store = _ws_store(tmp_path)

    assert await _delete(_state(tmp_path, ws_store), vs, replaces=True) == (200, {"ok": False})

    vs.delete_lesson.assert_not_called()
    assert [le.rule for le in ws_store.load_all()] == ["use tabs for indentation in this repo"]
