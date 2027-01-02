"""When a dashboard page opened during the start already has chats to show.

The gateway accepts connections seconds before it is ready, because the restore of the
open tabs runs in between. A page needs two things to be worth opening in that time: a
sign-in the gateway accepts, which needs the published credential, and saved tabs to
list. :func:`kick` starts the wait for the second once the first is done, and from then
on :func:`page_can_open` answers yes: the gateway opens the person's browser, and
``/api/ready`` says so to the desktop app.

A home with no saved tabs stays at no until it is ready. Its page would be empty, and a
first-run page has nothing to gain from an earlier start.

A staged start knows both earlier, from the list it answers with, and says it for the state
its own ``/api/ready`` reads (:func:`say_page_can_open`, ``dashboard/first_stage.py``).
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: Above the read of the largest home: 20,000 open tabs land in about six seconds. Past
#: it the page opens when the gateway is ready, as in a home with no saved tabs.
_TABS_WAIT_SECS = 60.0

_OPEN: weakref.WeakSet[object] = weakref.WeakSet()


def page_can_open(state: object) -> bool:
    """Whether a page opened now, before the gateway is ready, lists the saved chats."""
    return state in _OPEN


def say_page_can_open(state: object) -> None:
    """From here on a page opened before *state* is ready lists the saved chats."""
    _OPEN.add(state)


def kick(state: DashboardState, port: int, on_page_ready: Callable[[int], None] | None) -> None:
    """Wait for the saved tabs in a tracked background task, then call *on_page_ready*.

    Called once per start, after every listener's credential is published and before the
    restore. *on_page_ready* gets the bound *port*. It is not called in a home with no
    saved tabs.
    """
    task = asyncio.create_task(_open_with_tabs(state, port, on_page_ready), name="page-open")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _open_with_tabs(
    state: DashboardState, port: int, on_page_ready: Callable[[int], None] | None
) -> None:
    # deferred: the restore's modules, which this module's first reader does without.
    from kiro_crew.dashboard import boot_tabs

    tabs = await boot_tabs.boot_tabs_of(state, _TABS_WAIT_SECS)
    if tabs is None or not tabs.kept:
        return
    say_page_can_open(state)
    if on_page_ready is not None:
        on_page_ready(port)
