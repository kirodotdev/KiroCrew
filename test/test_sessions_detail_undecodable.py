"""``GET /api/sessions/{key}`` on a transcript that is not valid UTF-8."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_session_detail
from kiro_crew.history import ConversationLog

pytestmark = pytest.mark.asyncio


async def test_an_undecodable_transcript_answers_503_and_a_healthy_one_200(tmp_path):
    writer = ConversationLog(base_dir=tmp_path)
    writer.append("bad", "user", "first")
    writer.append("bad", "assistant", "second")
    writer.append("good", "user", "hello")
    path = writer._path("bad")
    path.write_bytes(path.read_bytes().replace(b"second", b"sec\xffond"))

    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=ConversationLog(base_dir=tmp_path), _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        bad = await client.get("/api/sessions/bad")
        assert bad.status == 503
        assert (await bad.json())["code"] == "history_corpus_unreadable"
        good = await client.get("/api/sessions/good")
        assert good.status == 200
        assert [m["content"] for m in await good.json()] == ["hello"]


async def test_the_incognito_excluding_read_answers_503_too(tmp_path):
    writer = ConversationLog(base_dir=tmp_path)
    writer.append("bad", "user", "first")
    writer.append("bad", "assistant", "second")
    path = writer._path("bad")
    path.write_bytes(path.read_bytes().replace(b"second", b"sec\xffond"))

    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=ConversationLog(base_dir=tmp_path), _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        bad = await client.get("/api/sessions/bad?exclude_incognito=1")
        assert bad.status == 503
        assert (await bad.json())["code"] == "history_corpus_unreadable"
