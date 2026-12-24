"""The one object every part of the server shares.

:class:`ServerContext` is built once by :mod:`~kiro_crew.kirocrew_server.server` and
stored on the aiohttp app under :data:`CONTEXT_KEY`.

``ctx.config`` is the live config: a settings save replaces it through
:meth:`ServerContext.apply_config`, so a part reads it per request rather than
keeping its own copy. A part that must keep something built from it (sign-in
clients) registers a listener in ``config_listeners``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from aiohttp import web

from kiro_crew.kirocrew_server.config import ServerConfig
from kiro_crew.kirocrew_server.store import Member, Store

CONTEXT_KEY: web.AppKey["ServerContext"] = web.AppKey("kirocrew_server_context")
#: Request key under which sign-in publishes the authenticated member.
MEMBER_KEY = "kirocrew_server_member"
#: Request key: how the member authenticated (``session``, ``api_token``).
AUTH_KIND_KEY = "kirocrew_server_auth_kind"


@dataclass
class ServerContext:
    config: ServerConfig
    store: Store
    clock: Callable[[], float] = time.time
    #: Free slots a part may hang its own state on, keyed by module name.
    extras: dict[str, Any] = field(default_factory=dict)
    #: Called as ``listener(old, new)`` after :meth:`apply_config` swaps the config.
    config_listeners: list[Callable[[ServerConfig, ServerConfig], None]] = field(
        default_factory=list
    )

    def apply_config(self, config: ServerConfig) -> None:
        """Make ``config`` the live config, then tell every listener."""
        old, self.config = self.config, config
        for listener in list(self.config_listeners):
            listener(old, config)

    def audit(self, actor: Member | str, action: str, target: str = "", **detail: Any) -> None:
        """One audit row; ``actor`` a member or a system component name."""
        name = actor.id if isinstance(actor, Member) else actor
        self.store.audit(name, action, target, **detail)


def context_of(app: web.Application) -> ServerContext:
    return app[CONTEXT_KEY]
