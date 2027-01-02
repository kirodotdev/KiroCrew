"""The Bots page's word on this server's Slack link: ``status.json`` in its state folder.

The file the WeCom server writes, read the same way (``kiro_crew.bot_channels._status``):
``state`` is "" while Slack talks to this server and :data:`UNREACHABLE` once Slack's
hello has been missing for :data:`UNREACHABLE_AFTER_S`; ``at`` is when it was written.
Nothing else: never a token, a workspace id or an error's text. Only Socket Mode
writes a state; the relay and the fake write "" at their start and nothing more.
Light to import: the launcher deletes the file before it hands over to the Rust build.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

if TYPE_CHECKING:
    from kirocrew_channel_slack.socket_feed import SocketFeed

STATUS_FILE = "status.json"
UNREACHABLE = "unreachable"
#: How long Slack's hello may be missing before the page says Slack cannot be reached:
#: a short drop, or Slack's own reconnect request, changes nothing there. WeCom's value.
UNREACHABLE_AFTER_S = 60.0
#: Seconds between two looks at the link; a failed write is tried again at the next.
STATUS_POLL_S = 1.0


def write_status(state_dir: Path, state: str) -> None:
    """Replace the file whole (``atomic_write``), never a delete: on Windows a delete
    fails while the Bots page reads it. Raises ``OSError``, so the caller tries again."""
    from kiro_crew.atomic_write import atomic_write

    atomic_write(state_dir / STATUS_FILE, json.dumps({"state": state, "at": time.time()}))


async def keep_status(
    link: SocketFeed | None,
    state_dir: Path,
    log: Callable[..., None],
    *,
    task_status: Any = anyio.TASK_STATUS_IGNORED,
) -> None:
    """Keep the file saying what *link*'s Socket Mode link says, while the server runs.

    The one writer. The first write is tried before ``task_status.started()``, so a start
    replaces an earlier run's word before the server listens. With no *link* (the relay,
    the fake) it writes "" and returns once that write lands.
    """
    shown: str | None = None
    failed: str | None = None
    started = False
    while True:
        state = link.link_state() if link is not None else ""
        if state != shown:
            try:
                await anyio.to_thread.run_sync(write_status, state_dir, state)
                shown, failed = state, None
            except OSError as exc:
                if failed != state:
                    log("status_write_failed", reason=type(exc).__name__)
                failed = state
        if not started:
            task_status.started()
            started = True
        if link is None and shown is not None:
            return
        await anyio.sleep(STATUS_POLL_S)
