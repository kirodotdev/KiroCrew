"""Who an installed app is in bot messaging, and which channels are its own.

An installed app whose grant holds ``bots:chat`` uses bot messaging inside one
scope (``crew_api_bot_messaging_routes.APP_ROUTES``): the channels made for it,
whose members are only the owner and the Bots the owner ticked for the app. Both
halves are asked on every call. The server holds which app a channel was made for
and refuses another app's post there; the gateway holds the ticked Bots, read from
the grant again on each request (``crew_api_grant_turn.bots_of``), so a Bot taken
off the grant, or a Bot the owner adds to the channel that the app was not given,
puts the channel out of the app's reach at once.

A channel out of scope is answered as one that does not exist, and a Bot the app
was not given as an unknown id, so an app learns nothing of the rest of the chat.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final

#: Where the request's :class:`App` is kept once the handler resolved it.
APP_KEY: Final = "bot_messaging_app"
#: The server's ``common.APP_PREFIX``, held here so the gateway does not import the
#: server's MCP SDK; a test pins the two equal.
SENDER_PREFIX: Final = "app:"


class AppRefused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


@dataclass(frozen=True)
class App:
    """An installed app in bot messaging: its name and the Bots ticked for it."""

    name: str
    #: The bot messaging ids (member slugs) of the Bots its grant holds now.
    bots: frozenset[str]

    @property
    def sender(self) -> str:
        """The id its posts are stored under: never a person's or a Bot's."""
        return SENDER_PREFIX + self.name


def _resolve_now(credential: Any) -> App:
    """The :class:`App` of a verified *credential*. Blocking: reads the grant and config."""
    from kiro_crew.apps.execution import APP_NAME_RE
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crew_api_grant_turn
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    name = str(getattr(credential, "app", "") or "")
    if getattr(credential, "kind", "") != KIND_INSTALLED or not APP_NAME_RE.fullmatch(name):
        # Its posts are stored under the App's own name, which only an install has.
        raise AppRefused(403, "owner_only", "Only an installed app can use bot messaging.")
    try:
        names = crew_api_grant_turn.bots_of(credential)
        by_name = {n: slug for slug, n in bot_messaging.bots_of(KiroCrewConfig.load()).items()}
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise AppRefused(503, "instance_unavailable", "the Bot roster is unavailable") from None
    return App(name, frozenset(by_name[n] for n in names if n in by_name))


async def resolve(credential: Any) -> App:
    return await asyncio.to_thread(_resolve_now, credential)


def in_scope(row: dict[str, Any], app: App, owner: str) -> bool:
    """Whether channel *row* (the server's ``list_channels`` row) is *app*'s own."""
    if row.get("app") != app.name:
        return False
    return all(m["id"] == owner or m["id"] in app.bots for m in row.get("members") or [])
