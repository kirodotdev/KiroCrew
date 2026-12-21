"""Who an installed app is in bot messaging, and which channels are its own.

An installed app whose grant holds ``bots:chat`` uses bot messaging inside one
scope (``crew_api_bot_messaging_routes.APP_ROUTES``): the channels made for it,
whose members are only the owner and the Bots the owner ticked for the app. Both
halves are asked on every call. The server holds which app a channel was made for
and refuses another app's post there; the gateway holds the ticked Bots, read from
the grant again on each request (``crew_api_grant_turn.bots_of``), so a Bot taken
off the grant, or a Bot the owner adds to the channel that the app was not given,
puts the channel out of the app's reach at once.

The grant must also hold the Bot memory setting ``read_write``: an app's post starts
a turn in a Bot's ordinary channel session, which reads and writes the Bot's
memory, so a grant the owner gave ``read`` or ``none`` is refused 403
``memory_setting_refused`` on every app route, before any server call.

A channel out of scope is answered as one that does not exist, and a Bot the app
was not given as an unknown id, so an app learns nothing of the rest of the chat.
Every call the gateway makes for an app names it and the members it may share a
channel with (:meth:`App.scope`), and the server asks the scope in the same
transaction as the write, so a member the owner adds in between is seen. An app's
channel ids are its own (:func:`channel_id`): a name the owner or another app holds
is never ``name_taken`` for it.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import Any, Final

#: Where the request's :class:`App` is kept once the handler resolved it.
APP_KEY: Final = "bot_messaging_app"
#: The server's ``common.APP_PREFIX``, held here so the gateway does not import the
#: server's MCP SDK; a test pins the two equal.
SENDER_PREFIX: Final = "app:"
#: The one memory setting (``local_authorization.MEMORY_SETTINGS``) an app's grant
#: must hold: an app's post starts a turn in a Bot's ordinary channel session, which
#: reads and writes the Bot's memory.
MEMORY_READ_WRITE: Final = "read_write"
#: The server's channel id limit (``common._ID``), and how much of it an app's own
#: prefix takes (:func:`channel_id`).
CHANNEL_ID_MAX: Final = 80
_NAMESPACE_HEX: Final = 12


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

    def scope(self, owner: str) -> dict[str, Any]:
        """The server tool arguments that act as this app, inside its own scope."""
        return {"app": self.name, "allowed": sorted({owner, *self.bots})}


def channel_id(app: str, name: str) -> str:
    """The server id of *app*'s channel *name*: ``<12 hex of the app>.<name>``.

    The owner's channel ids hold no ``.`` (``crew_api_bot_messaging._CHANNEL_NAME_JUNK``),
    and each app has its own prefix, so the name space of one app never meets
    another's or the owner's."""
    prefix = hashlib.sha256(app.encode("utf-8")).hexdigest()[:_NAMESPACE_HEX]
    return f"{prefix}.{name[: CHANNEL_ID_MAX - _NAMESPACE_HEX - 1]}".rstrip("-_")


def _resolve_now(credential: Any) -> App:
    """The :class:`App` of a verified *credential*. Blocking: reads the grant and config."""
    from kiro_crew.apps.execution import APP_NAME_RE
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crew_api_grant_turn, local_authorization
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    name = str(getattr(credential, "app", "") or "")
    if getattr(credential, "kind", "") != KIND_INSTALLED or not APP_NAME_RE.fullmatch(name):
        # Its posts are stored under the App's own name, which only an install has.
        raise AppRefused(403, "owner_only", "Only an installed app can use bot messaging.")
    try:
        memory = local_authorization.gateway_local_authorization().memory_setting(
            credential.grant_id
        )
        # One config read for both: the grant checks each Bot's member id in it, and
        # the slugs come from it, so a Bot replaced under the same name in between
        # is never the one the scope names.
        cfg = KiroCrewConfig.load()
        names = crew_api_grant_turn.bots_of(credential, cfg)
        by_name = {n: slug for slug, n in bot_messaging.bots_of(cfg).items()}
    except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        raise AppRefused(503, "instance_unavailable", "the Bot roster is unavailable") from None
    if memory != MEMORY_READ_WRITE:
        # shortcut: a channel session is an ordinary Bot session, with its memory read
        # and written, so only a grant the owner gave read_write reaches it. Open app
        # channel sessions in the grant's own memory mode to serve read and none.
        raise AppRefused(
            403,
            "memory_setting_refused",
            "Bot messaging needs a grant whose Bot memory setting is read_write.",
        )
    return App(name, frozenset(by_name[n] for n in names if n in by_name))


async def resolve(credential: Any) -> App:
    return await asyncio.to_thread(_resolve_now, credential)


def in_scope(row: dict[str, Any], app: App, owner: str) -> bool:
    """Whether channel *row* (the server's ``list_channels`` row) is *app*'s own."""
    if row.get("app") != app.name:
        return False
    return all(m["id"] == owner or m["id"] in app.bots for m in row.get("members") or [])
