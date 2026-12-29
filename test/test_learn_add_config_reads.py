"""``POST /api/lessons`` builds the config at most once per config state, not per read.

Each of its memory switches (the writes switch, the origin gate, the tier policy, the
shadow trace) reads through ``config.load_memo``, so saves on one config state build
it once; a changed config is still read on the very next save.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from body_stream_helpers import attach_body

from kiro_crew.config import load_memo
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.history import ConversationLog
from kiro_crew.vector_memory import LessonWriteOutcome, LessonWriteResult


@pytest.fixture
def builds(tmp_path, monkeypatch):
    """How many times the config was built from disk since the fixture started."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    load_memo.forget()
    KiroCrewConfig.load().save()
    seen = {"builds": 0}
    real = KiroCrewConfig.__dict__["_load_resolved"].__func__

    def counting(cls):
        seen["builds"] += 1
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    yield seen
    load_memo.forget()


async def _save(rule: str):
    from kiro_crew.dashboard.handlers import cron_lessons as cron

    request = MagicMock()
    state = MagicMock()
    state.conversation_log = ConversationLog()
    state._background_tasks = set()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    attach_body(request, {"rule": rule, "category": "tool"})
    vs = MagicMock()
    vs.algorithm_version = "v2"
    vs.embed_lesson.return_value = [0.1] * 4
    vs.write_lesson.return_value = LessonWriteResult(LessonWriteOutcome.INSERTED)
    memory = MagicMock(vector_store=vs)
    with (
        patch.object(cron, "require_owner_for_dashboard_caller", new=AsyncMock(return_value=None)),
        patch.object(cron, "_recognize_session", new=AsyncMock(return_value=None)),
        patch.object(cron, "_agent_memory_writes_refusal", new=AsyncMock(return_value=None)),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=("", None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_get_memory", return_value=memory),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
        patch.object(cron, "_embed_lesson_bounded", return_value=[0.1] * 4),
        patch.object(cron, "_surface_lesson_saved", new=AsyncMock()),
    ):
        resp = await cron.api_lessons_create(request)
    return resp.status, json.loads(resp.text)


@pytest.mark.asyncio
async def test_a_save_on_an_unchanged_config_builds_it_no_more(builds):
    await _save("pin every dependency")
    builds["builds"] = 0

    status, _ = await _save("pin every tool version")

    assert status == 200
    assert builds["builds"] == 0, "a lesson save rebuilt the config it had already read"


@pytest.mark.asyncio
async def test_a_config_change_is_seen_by_the_next_save(builds):
    assert (await _save("pin every dependency"))[0] == 200

    cfg = KiroCrewConfig.load()
    cfg.memory.writes_enabled = False
    cfg.save()
    status, body = await _save("pin every tool version")

    assert status == 403
    assert body["code"] == "writes_disabled"
