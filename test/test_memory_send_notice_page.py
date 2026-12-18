"""The receiver's chat page gets the memory.send line from its own history route.

Run 3 on Ray's gateway: the card recorded ``receiver_notice.outcome == "posted"``
in the bot's chat key, and the bot's chat page showed no row, because a bot's
chat draws no notice rows. The line is now a ``card`` row, which a bot's chat
draws. This opens the bot's chat through the real thread route, posts through
the real ``memory_send_notice.post``, saves through the real periodic flush, and
reads the page's own history route, the way the dashboard does, on every page
shape it asks for.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from members_dm_thread_helpers import CREW, _make_members_app

from kiro_crew.config.loader import KiroCrewAgentConfig
from kiro_crew.dashboard import memory_send_notice

pytestmark = pytest.mark.xdist_group("member_memory_api")

JOB = {"copied": 7, "existing": 0, "kept_own": 0, "deleted": 0, "failed": 0}


def _configure():
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import provision_member_memory

    cfg = KiroCrewConfig.load()
    cfg.agents[CREW] = KiroCrewAgentConfig(kiro_agent=CREW)
    provision_member_memory(cfg, CREW)
    cfg.save()


def _app(state):
    from kiro_crew.dashboard.chat_api.slot_detail import api_chat_slot_detail

    app = _make_members_app(state)
    app.router.add_get("/api/chat/slots/{slot}", api_chat_slot_detail)
    return app


def _lines(body: dict) -> list:
    return [
        ((m.get("meta") or {}).get("card") or {}).get("surface")
        for m in body.get("messages", [])
        if m.get("role") == "card"
    ]


@pytest.mark.asyncio
async def test_the_bots_chat_page_gets_the_received_line(tmp_path):
    await asyncio.to_thread(_configure)
    memory_send_notice.reset()
    state = _make_state(tmp_path)
    async with TestClient(TestServer(_app(state))) as client:
        opened = await client.post(f"/api/members/{CREW}/thread")
        assert opened.status == 200, await opened.text()
        page_key = (await opened.json())["slot_key"]
        told = await memory_send_notice.post(state, {"to": CREW, "sender": ""}, JOB)
        assert told["outcome"] == "posted" and told["chat"] == page_key, (told, page_key)
        await asyncio.get_running_loop().run_in_executor(None, state._flush_dirty_slots)
        page = await client.get(f"/api/chat/slots/{page_key}")
        body = await page.json()
        assert _lines(body) == ["received"], body.get("messages")
        # No hidden notice row is written beside it.
        assert all((m.get("meta") or {}).get("kind") != "memory_received" for m in body["messages"])
        for query in ("?limit=50", "?limit=50&cursor=1&page_bytes=1"):
            paged = await (await client.get(f"/api/chat/slots/{page_key}{query}")).json()
            assert _lines(paged) == ["received"], (query, paged.get("messages"))
    memory_send_notice.reset()
