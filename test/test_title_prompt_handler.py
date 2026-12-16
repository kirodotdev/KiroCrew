"""``GET /api/chat/title-prompt`` serves Settings the built-in title prompt, to the owner only."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.sections import TITLE_INSTRUCTIONS_MAX_CHARS
from kiro_crew.dashboard.chat_title_prompt import DEFAULT_TITLE_INSTRUCTIONS
from kiro_crew.dashboard.handlers.title_prompt import api_chat_title_prompt
from kiro_crew.label_guard import NAMING_PROMPT_OPENING

_OWNER = "owner-1"
_ROUTE = "/api/chat/title-prompt"


def _app(user: str) -> web.Application:
    @web.middleware
    async def claims(request: web.Request, handler):
        request["user"] = user
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[claims])
    app["state"] = SimpleNamespace(owner_id=_OWNER)
    app.router.add_get(_ROUTE, api_chat_title_prompt)
    return app


class TestTitlePromptRoute:
    @pytest.mark.asyncio
    async def test_the_owner_gets_the_built_in_instructions_and_both_prompts_around_them(self):
        async with TestClient(TestServer(_app(_OWNER))) as client:
            resp = await client.get(_ROUTE)
            assert resp.status == 200
            body = await resp.json()
        assert body["default_instructions"] == DEFAULT_TITLE_INSTRUCTIONS
        assert body["max_chars"] == TITLE_INSTRUCTIONS_MAX_CHARS
        first, refresh = body["prompts"]
        for prompt, control_word in ((first, "SKIP"), (refresh, "KEEP")):
            assert prompt["before"].startswith(NAMING_PROMPT_OPENING)
            assert f"exactly {control_word}" in prompt["after"]
            assert DEFAULT_TITLE_INSTRUCTIONS not in prompt["before"] + prompt["after"]

    @pytest.mark.asyncio
    async def test_a_caller_who_is_not_the_owner_is_refused(self):
        async with TestClient(TestServer(_app("slack:U123"))) as client:
            resp = await client.get(_ROUTE)
            assert resp.status == 403
