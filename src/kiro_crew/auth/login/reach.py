"""Can the browser that shows the dashboard reach a sign-in's callback listener?

The sign-in page sends the browser to ``http://localhost:<port>``. Behind an SSH
forward the dashboard is on ``localhost`` too, but that port is the user's own
computer, where nothing (or another program) listens. So before the dashboard opens
the sign-in page, it asks the listener itself for a value only this gateway knows.

This is no credential and lets nobody in: it answers one yes-or-no question. The value
is random, made for this one question, and shares nothing with the sign-in's state,
PKCE secret or code.
"""

from __future__ import annotations

import secrets

from aiohttp import web

#: The listener path the dashboard asks (``website/src/utils/browserReach.ts``).
REACH_PATH = "/reach-check"


class ReachCheck:
    """One sign-in's question, answered once and only to the page that started it."""

    def __init__(self, page_origin: str) -> None:
        # The ``Origin`` of the begin request, which the gateway's origin check admitted.
        # Empty for a caller that is not a browser, and "null" for any opaque page, a
        # stranger's too: nothing is answered then.
        self._page_origin = "" if page_origin == "null" else page_origin
        self.value = secrets.token_urlsafe(16)
        self._answered = False

    @staticmethod
    def url(port: int, host: str = "localhost") -> str:
        """Where the dashboard asks: the very host its sign-in sends the browser back to."""
        return f"http://{host}:{port}{REACH_PATH}"

    async def handle(self, request: web.Request) -> web.Response:
        """The value for the dashboard's own page, else what any stray hit gets.

        Another page's request names its own origin, or none (an image, a rebound
        host name), and is not answered; the browser also lets no other page read an
        answer whose ``Access-Control-Allow-Origin`` names the dashboard.
        """
        origin = request.headers.get("Origin", "")
        if self._answered or not origin or origin != self._page_origin:
            return web.Response(status=404, text="Not found.", content_type="text/plain")
        self._answered = True
        return web.Response(
            text=self.value,
            content_type="text/plain",
            headers={
                "Access-Control-Allow-Origin": origin,
                "Vary": "Origin",
                "Cache-Control": "no-store",
            },
        )
