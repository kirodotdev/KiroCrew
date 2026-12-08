"""When the registry loopback site runs, for both gateway entrypoints.

``start_dashboard`` and the headless ``start_api_server`` (``--slack-only``) start
KAS sessions alike, so both start and stop the site
(:mod:`kiro_crew.dashboard.registry_loopback_site`) the same way. The site is
imported only where ``agent.mcp_registry_mode`` or the security policy's
``mcp_registry_mode`` declares registry mode, and only after the gateway's own port
is bound, so every other host pays nothing for it.
"""

from __future__ import annotations

import sys
from typing import Any

from aiohttp import web

_SITE = "kiro_crew.dashboard.registry_loopback_site"


def register_shutdown(app: web.Application) -> None:
    """Stop the site with the app. Call before ``runner.setup()`` freezes the signal lists."""

    async def _stop(_app: web.Application) -> None:
        site = sys.modules.get(_SITE)
        if site is not None:
            await site.stop()

    app.on_cleanup.append(_stop)


async def start_if_declared(cfg: Any) -> None:
    """Bind the site where *cfg* or the security policy declares registry mode.

    Call after the gateway's port is bound.
    """
    from kiro_crew.platform.governance import registry_mode_set_by_policy

    if cfg.agent.mcp_registry_mode is True or registry_mode_set_by_policy():
        from kiro_crew.dashboard import registry_loopback_site  # noqa: PLC0415

        await registry_loopback_site.start()
