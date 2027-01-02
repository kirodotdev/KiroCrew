"""``GET /api/sessions/{key}`` on a transcript that is not valid UTF-8.

A bad byte costs only its row: it reads as U+FFFD, and the other rows still show.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_session_detail
from kiro_crew.history import ConversationLog

pytestmark = pytest.mark.asyncio


async def test_an_undecodable_byte_reads_as_a_replacement_and_a_healthy_one_200(tmp_path):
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
        assert bad.status == 200
        assert [m["content"] for m in await bad.json()] == ["first", "sec\ufffdond"]
        good = await client.get("/api/sessions/good")
        assert good.status == 200
        assert [m["content"] for m in await good.json()] == ["hello"]


async def test_the_incognito_excluding_read_answers_the_same(tmp_path):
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
        assert bad.status == 200
        assert [m["content"] for m in await bad.json()] == ["first", "sec\ufffdond"]
