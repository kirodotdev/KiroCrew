"""``GET /api/chat/title-prompt``: what Settings needs to edit the title instructions.

Owner-only, like the setting it serves. The answer is built-in prompt text and the
UI language the prompts run under; it reads no conversation and writes nothing.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import TITLE_INSTRUCTIONS_MAX_CHARS
from kiro_crew.context import ui_language_tag
from kiro_crew.dashboard.chat_title_prompt import (
    DEFAULT_TITLE_INSTRUCTIONS,
    prompts_around_instructions,
)
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request


async def api_chat_title_prompt(request: web.Request) -> web.Response:
    """The built-in title instructions, their cap, and both title prompts split around them.

    ``prompts`` holds the first-title prompt and then the refresh prompt, each as
    the ``before`` and ``after`` text of its instructions slot, with placeholders where a
    real call puts the conversation and the current title.
    """
    owner_denied = await require_owner_dashboard_request(request, "chat.title_prompt.read")
    if owner_denied is not None:
        return owner_denied
    ui_language = ui_language_tag(await asyncio.to_thread(KiroCrewConfig.load))
    return web.json_response(
        {
            "default_instructions": DEFAULT_TITLE_INSTRUCTIONS,
            "max_chars": TITLE_INSTRUCTIONS_MAX_CHARS,
            "prompts": [asdict(prompt) for prompt in prompts_around_instructions(ui_language)],
        }
    )
