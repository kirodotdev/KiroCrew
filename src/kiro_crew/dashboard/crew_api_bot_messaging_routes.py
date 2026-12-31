"""The ``/v1/crew/bot-messaging/*`` route table, light enough for the boot path.

The routes are registered at dashboard start whatever the ``bot_messaging``
Feature Preview says, so this module holds only their paths and a stub per
route. The implementation (:mod:`kiro_crew.dashboard.crew_api_bot_messaging`)
is imported on a request that finds the preview on, never while the dashboard
starts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

from aiohttp import web

PREFIX: Final = "/v1/crew/bot-messaging"
USERS_PATH: Final = f"{PREFIX}/users"
CONVERSATIONS_PATH: Final = f"{PREFIX}/conversations"
MESSAGES_PATH: Final = f"{CONVERSATIONS_PATH}/{{conversation_id}}/messages"
EXTERNAL_PATH: Final = f"{CONVERSATIONS_PATH}/{{conversation_id}}/external-messages"
READ_PATH: Final = f"{CONVERSATIONS_PATH}/{{conversation_id}}/read"
REACTION_PATH: Final = f"{MESSAGES_PATH}/{{message_id}}/reactions/{{name}}"
CHANNELS_PATH: Final = f"{PREFIX}/channels"
MEMBER_PATH: Final = f"{CONVERSATIONS_PATH}/{{conversation_id}}/members/{{member}}"
LISTEN_PATH: Final = f"{CONVERSATIONS_PATH}/{{conversation_id}}/bots/{{bot}}/listen"
STATUS_PATH: Final = f"{PREFIX}/status"
HOME_PATH: Final = f"{PREFIX}/bots/{{bot}}/home"

#: Every route, ``(method, path)``, in the implementation's table order.
ROUTES: Final[tuple[tuple[str, str], ...]] = (
    ("GET", USERS_PATH),
    ("GET", CONVERSATIONS_PATH),
    ("GET", MESSAGES_PATH),
    ("POST", MESSAGES_PATH),
    ("POST", EXTERNAL_PATH),
    ("POST", READ_PATH),
    ("PUT", REACTION_PATH),
    ("DELETE", REACTION_PATH),
    ("POST", CHANNELS_PATH),
    ("PUT", MEMBER_PATH),
    ("DELETE", MEMBER_PATH),
    ("PUT", LISTEN_PATH),
    ("GET", STATUS_PATH),
    ("PUT", HOME_PATH),
)

#: The routes an installed app whose grant holds ``bots:chat`` is served, in the
#: channels made for it (``crew_api_bot_messaging_app``). The rest are the owner's.
APP_ROUTES: Final = frozenset(
    {
        ("GET", USERS_PATH),
        ("GET", CONVERSATIONS_PATH),
        ("GET", MESSAGES_PATH),
        ("POST", MESSAGES_PATH),
        ("POST", EXTERNAL_PATH),
        ("POST", CHANNELS_PATH),
        ("PUT", MEMBER_PATH),
        ("DELETE", MEMBER_PATH),
        ("PUT", LISTEN_PATH),
    }
)
#: The ones an app alone is served: the owner's own words go to ``MESSAGES_PATH``.
APP_ONLY_ROUTES: Final = frozenset({("POST", EXTERNAL_PATH)})


def _stub(method: str, path: str) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def handler(request: web.Request) -> web.StreamResponse:
        # The preview is asked first: off, the implementation is never imported.
        from kiro_crew.channel_host import bot_messaging

        if not await asyncio.to_thread(bot_messaging.preview_on):
            from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for

            return contract_error(404, "not_found", "not found", request_id_for(request))
        from kiro_crew.dashboard import crew_api_bot_messaging

        return await crew_api_bot_messaging.HANDLERS[(method, path)](request)

    return handler


def register(app: web.Application) -> None:
    from kiro_crew.dashboard.crew_api_owner import app_route

    for method, path in ROUTES:
        handler = _stub(method, path)
        if (method, path) in APP_ROUTES:
            # The handlers judge an app themselves; the shell judges it again once the
            # body is read and before the answer leaves, as on every app-served route.
            handler = app_route(handler, (method, path))
        if method == "GET":
            app.router.add_get(path, handler)  # and its HEAD
        else:
            app.router.add_route(method, path, handler)
