"""The last crew roster the gateway built, for the first screen of a page load.

``GET /api/members`` reads several small files per Bot, so on a busy gateway one build
takes seconds, and the Bots page can open no chat before it has the rows. A page load
therefore asks for the last build (``?last=1``) and, once its chat is on screen, for a
fresh one. :func:`last_rows` takes one thread hop, whatever the number of Bots.

What the rows may say, and what they may not:

* Every field taken from the config is current. The rows are given only while the config
  files hold the bytes they were built from, so a renamed, changed or deleted Bot is
  never served as it was.
* What the gateway holds in memory is laid over them
  (``handlers.members_roster._last_build``): whether a Bot is working, its pause, and its
  folded roster view, which carries its chat, its newest message and when that came.
* Anything else (the goal marks, a missing agent) is as of the last build, until the fresh
  read replaces it. The answer says so itself: ``"last": true``.

One build is kept, in memory, on the gateway state it was made for. The route's access
checks run before this module, as they do before a build.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.config.loader import config_content_stamp

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState


class LastRoster(NamedTuple):
    """A roster's rows, and the stamp of the config files they were built from."""

    config_stamp: str
    rows: list[dict[str, Any]]


def keep_rows(
    state: DashboardState | None, config_stamp: str | None, rows: list[dict[str, Any]]
) -> None:
    """Keep *rows*, just built from the config *config_stamp* names. They are not copied.

    A build that cannot name its config (``None``) is not kept, and drops the one before.
    """
    if state is not None:
        state._last_roster = None if config_stamp is None else LastRoster(config_stamp, rows)


def _read_now(slugs: list[str]) -> tuple[str | None, dict[str, dict]]:
    """The config files' stamp, and the folded state this process holds. Blocking."""
    from kiro_crew.eventlog.service import get_service

    return config_content_stamp(), get_service().snapshots_in_memory(slugs)


async def last_rows(
    state: DashboardState | None,
) -> tuple[list[dict[str, Any]], dict[str, dict]] | None:
    """The rows of the last build, not to be edited, and the folded state of their Bots.

    None when there is no build to give, or the config has changed since it.
    """
    kept = getattr(state, "_last_roster", None)
    if not isinstance(kept, LastRoster):
        return None
    stamp, folded = await asyncio.to_thread(_read_now, [row["slug"] for row in kept.rows])
    return (kept.rows, folded) if stamp == kept.config_stamp else None
