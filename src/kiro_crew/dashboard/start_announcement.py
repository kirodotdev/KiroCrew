"""The dashboard's address on the terminal, and the person's browser opened on it.

A start says both once, as soon as a page can sign in and has chats to list. A staged start
can say them seconds before the rest of the gateway is loaded (``dashboard/first_stage.py``);
every other start says them from ``slack/gateway_runtime/after_ready.py``. This module needs
nothing of either.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import webbrowser
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.dashboard.token_auth_tokens import (
    MAX_SESSION_TTL_SECS,
    generate_token,
    owner_mint_extra,
)
from kiro_crew.dashboard.urls import (
    build_dashboard_url,
    format_dashboard_urls,
    is_remote_session,
    login_link_host,
    login_link_may_print,
    resolve_dashboard_host,
)
from kiro_crew.executors import subprocess_executor

# The gateway's logger, by name: these are its boot lines.
logger = logging.getLogger("kiro_crew.slack.gateway")

#: How long the browser may take to open before the address is printed again.
_OPEN_WAIT_SECS = 5.0


@dataclass(frozen=True)
class DashboardAddress:
    """Where the started dashboard is reached, and by whom."""

    port: int
    owner_id: str
    local_only: bool
    #: The host of ``dashboard.url``, or nothing when the owner set none.
    configured_host: str | None
    dashboard_url: str
    #: Neither ``--no-open`` nor ``dashboard.auto_open_browser`` keeps the browser closed.
    may_open: bool


async def announce(
    where: DashboardAddress,
    keep: set[asyncio.Task[Any]],
    open_page: Callable[..., Awaitable[None]] | None = None,
) -> None:
    """Print how to reach the dashboard and open it in the operator's browser.

    The port accepts connections and its credential is published. *keep* holds the
    browser's own task. *open_page* replaces :func:`open_in_browser`. Best effort: it
    never raises, since the dashboard is there without a printed line and
    ``kirocrew token`` still produces a link.
    """
    try:
        host = resolve_dashboard_host(where.local_only, where.configured_host or "")
        if not where.configured_host:
            host = login_link_host(host, where.port)
        if where.dashboard_url and "://" in where.dashboard_url:
            base_url = where.dashboard_url.rstrip("/")
        else:
            base_url = f"http://{host}:{where.port}"
        startup_token = generate_token(
            where.owner_id or "local-startup",
            ttl_seconds=MAX_SESSION_TTL_SECS,
            extra=owner_mint_extra(),
        )
        dashboard_url = build_dashboard_url(base_url, startup_token, local_only=where.local_only)
        # The login link is printed to a terminal only. Any other stdout is
        # a log something keeps (the systemd journal, the launchd file),
        # where a reader could redeem the link for a session, so that boot
        # prints the bare URL and names `kirocrew token`, here and in the
        # auto-open fallback. Auto-open itself still gets the link.
        print_link = login_link_may_print()
        # Off the loop: the Remote hint resolves the host's own name, and
        # a name the resolver cannot answer (every hosted macOS runner)
        # would otherwise sit on the loop for the lookup's bound.
        url_lines = await asyncio.to_thread(
            format_dashboard_urls,
            dashboard_url,
            port=where.port,
            local_only=where.local_only,
            has_custom_host=bool(where.configured_host),
            with_token=print_link,
        )
        for line in url_lines:
            print(line)

        # Auto-open dashboard, except on headless remote sessions
        has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if not where.may_open:
            pass  # suppressed via --no-open flag or config
        elif is_remote_session() and not has_display and sys.platform != "darwin":
            print("👻 Headless remote session — skipping browser auto-open")
        else:
            # Runs as a task: ``run`` waits for this announcement before the
            # MCP probe, and a slow browser launch must not delay the probe.
            opening = asyncio.ensure_future(
                (open_page or open_in_browser)(dashboard_url, print_link=print_link)
            )
            keep.add(opening)
            opening.add_done_callback(keep.discard)
    except Exception:
        logger.warning("Dashboard URL announcement failed", exc_info=True)


async def open_in_browser(dashboard_url: str, *, print_link: bool) -> None:
    """Open the dashboard in the operator's browser, best effort.

    Offloaded to the subprocess executor: ``webbrowser.open()`` can block
    indefinitely on a wedged ``/usr/bin/open``, which would starve the
    default thread pool if this used ``asyncio.to_thread()``. The subprocess
    executor is a dedicated pool for exactly this class of hang.

    Runs as a background task, so a slow browser launch holds nothing. The URL
    has already been printed by the time this is called, so a failure here
    costs the operator a click, not the address.

    The browser always gets the login link. *print_link* is the boot's one
    decision on whether stdout is a terminal: when it is false, the slow-browser
    fallback prints the URL without its ``?token=``, as the announcement does.
    """
    try:
        await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(
                subprocess_executor(),
                platform_compat.browser_open_with_user_lookup,
                webbrowser.open,
                dashboard_url,
            ),
            timeout=_OPEN_WAIT_SECS,
        )
    except (TimeoutError, asyncio.TimeoutError):
        logger.debug("webbrowser.open timed out — skipping")
        shown_url = dashboard_url if print_link else dashboard_url.partition("?")[0]
        print(
            "👻 Browser was slow to open — skipping auto-open.\n"
            "   Dashboard is running. Open this URL manually:\n"
            f"   {shown_url}\n"
            "   Or run: kirocrew token"
        )
