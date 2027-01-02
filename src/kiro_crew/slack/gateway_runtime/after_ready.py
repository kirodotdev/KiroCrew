"""What the start says and does that nothing waits for.

Right behind the ready line: the dashboard's address on the terminal and the browser's
auto-open (:mod:`kiro_crew.dashboard.start_announcement`), or a headless gateway's client
lines (:mod:`kiro_crew.dashboard.headless`). In a home with saved chats the address and the
browser come earlier, while those chats are still being restored: the page lists them by
then (:mod:`kiro_crew.dashboard.page_open`). A staged start has said both before this module
is loaded (:mod:`kiro_crew.dashboard.first_stage`).

Once every saved chat is back, ahead of the memory, cron, Slack and channel bring-up: the
checks that only report or repair something beside the running gateway. They are the
kiro-cli version warning, the log line naming the configured MCP servers, and the steps the
command line hands ``run_gateway``.

Orchestrator fields read: ``_after_ready_steps``, ``_announcement``, ``_background_tasks``,
``_cfg``, ``_configured_host``, ``_dashboard_port``, ``_dashboard_runner``, ``_headless``,
``_listener``, ``_local_only``, ``_no_dashboard``, ``_no_open``, ``_owner_id``.
Orchestrator fields written: ``_announcement``, ``_dashboard_port``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import contextlib
    from collections.abc import Awaitable, Callable

    from kiro_crew.slack.gateway import GatewayOrchestrator, logger


def _start_after_ready(self: GatewayOrchestrator) -> asyncio.Task[None]:
    """Start every after-ready step, and the announcement; return the announcement's task.

    ``run`` calls it once every saved chat is back. Each step runs as a tracked background
    task, so none of them holds another or the rest of the bring-up. A step still running
    when the process exits or restarts in place is cancelled and waited for, so a child it
    started is stopped with it.
    """
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    announcement = self._start_announcement()
    steps = [asyncio.create_task(self._run_after_ready(step)) for step in self._after_ready_steps]
    for task in steps:
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _stop_steps() -> None:
        for task in steps:
            task.cancel()
        await asyncio.gather(*steps, return_exceptions=True)

    register_pre_exec_stop("After-ready steps", _stop_steps)
    return announcement


def _start_announcement(self: GatewayOrchestrator) -> asyncio.Task[None]:
    """The one task that announces the dashboard, started by whoever asks first, or by the
    staged start before any of this was there."""
    if self._announcement is None and self._listener is not None:
        self._announcement = self._listener.announcement
    if self._announcement is None:
        self._announcement = asyncio.create_task(self._announce_dashboard())
        self._background_tasks.add(self._announcement)
        self._announcement.add_done_callback(self._background_tasks.discard)
    return self._announcement


def _announce_open_page(self: GatewayOrchestrator, port: int) -> None:
    """Announce the dashboard on *port* while its start goes on: its page has chats to show.

    ``start_dashboard`` calls it (``on_page_ready``). *port* is the bound one.
    """
    self._dashboard_port = port
    self._start_announcement()


async def _run_after_ready(self: GatewayOrchestrator, step: Callable[[], Awaitable[None]]) -> None:
    """Run one after-ready step; a failure is logged and ends nothing else."""
    try:
        await step()
    except Exception:
        logger.warning("An after-ready step failed", exc_info=True)


async def _announce_dashboard(self: GatewayOrchestrator) -> None:
    """Print how to reach the dashboard and open it in the operator's browser.

    The port is listening and its credential is published, so a page opened from here signs
    in. The saved chats are back, or listed while they come back; a message sent before
    memory is prepared waits for it. Best effort: it never raises.
    """
    if self._headless:
        # No page to open and no sign-in link to print: the address and how to get
        # a credential, which is never printed here.
        from kiro_crew.dashboard.entry_gate import bound_port
        from kiro_crew.dashboard.headless import print_client_access

        with contextlib.suppress(Exception):
            # The port the gateway bound, not a second read of the config.
            entry_port = bound_port(getattr(self._dashboard_runner, "app", None))
            print_client_access(self._dashboard_port, entry_port)
    elif not self._no_dashboard:
        from kiro_crew.dashboard import start_announcement

        await start_announcement.announce(
            start_announcement.DashboardAddress(
                port=self._dashboard_port,
                owner_id=self._owner_id,
                local_only=self._local_only,
                configured_host=self._configured_host,
                dashboard_url=self._cfg.dashboard.url,
                may_open=not self._no_open and self._cfg.dashboard.auto_open_browser,
            ),
            self._background_tasks,
            self._auto_open_dashboard,
        )


async def _auto_open_dashboard(
    self: GatewayOrchestrator, dashboard_url: str, *, print_link: bool
) -> None:
    """Open the dashboard in the operator's browser (``start_announcement.open_in_browser``)."""
    from kiro_crew.dashboard import start_announcement

    await start_announcement.open_in_browser(dashboard_url, print_link=print_link)
