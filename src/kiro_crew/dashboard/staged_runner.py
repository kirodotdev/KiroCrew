"""One runner whose application changes once, while its listener and connections stay.

A staged start accepts connections before most of the gateway is loaded. One small
application, *first*, answers the few requests a page opens with; the whole application
takes over when it is ready. Both sit behind the same server object, so a connection, a
waiting request or a websocket handshake opened during the start is simply served later.

- **Until the takeover** *first* is asked for the requests ``mine`` admits, and every other
  request waits. A handler of *first* that finds it cannot answer raises :class:`NotYet`,
  and its request waits too.
- **After** :meth:`StagedRunner.refuse_rest` (the start hangs) what waits and what still
  comes is told so with a 503. *first* goes on answering, and the takeover still happens
  when the start finishes after all. Two kinds go on waiting (:func:`_waits_to_the_end`): a
  websocket, because a page whose socket is refused takes its gateway for gone and covers
  the sessions it shows, and an HTTP/1.0 request, because another gateway's start sends one
  to ask whether this one serves (``gateway_lock``, ``port_reclaim``), and a start that
  hangs does not.
- **After** :meth:`StagedRunner.answer_from_whole` the whole application answers
  everything, and the requests that waited go through all of its middlewares.

The runner takes no decision about a caller: ``mine`` says what may be asked of *first*,
and the middlewares of the application that answers decide the rest.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from aiohttp import HttpVersion11, web

from kiro_crew.dashboard.slowloris import SlowlorisAppRunner


class NotYet(Exception):
    """Raised by a handler of *first*: this request needs the whole application.

    Raise it before anything is used up that the whole application checks again, such as a
    sign-in link's token.
    """


class StagedRunner(SlowlorisAppRunner):
    """The runner of a staged start. ``AppRunner.setup`` starts *first*.

    *first* has no work of its own at a stop: from :meth:`set_up_whole` on, a stop runs the
    shutdown and cleanup handlers of the whole application only.
    """

    def __init__(
        self, first: web.Application, *, mine: Callable[[web.Request], bool], **kwargs: Any
    ) -> None:
        super().__init__(first, **kwargs)
        self._first = first
        self._mine = mine
        self._whole_is_set_up = False
        self._whole_answers = False
        self._refusal = ""
        self._stopping = False
        #: Set, and replaced, at each change of what a waiting request gets.
        self._moved = asyncio.Event()

    async def _make_server(self) -> web.Server:
        server = await super()._make_server()
        # A connection keeps the handler and the factory it opened with, so both are
        # methods of this object, which asks the application of the moment.
        server.request_handler = self._dispatch  # type: ignore[assignment]
        server.request_factory = self._new_request
        return server

    def _new_request(self, *args: Any, **kwargs: Any) -> web.Request:
        return self._app._make_request(*args, **kwargs)

    async def set_up_whole(self, app: web.Application) -> None:
        """Start *app* on this runner, as ``AppRunner.setup`` starts one. It answers nothing
        before :meth:`answer_from_whole`; a stop from here on cleans it up, also when its
        start failed."""
        if app._client_max_size != self._first._client_max_size:
            raise RuntimeError("both applications of a staged start need one upload limit")
        app._set_loop(asyncio.get_running_loop())
        app.on_startup.freeze()
        self._app = app
        try:
            await app.startup()
        finally:
            # After a failure too: the stop that follows sends the signals of a running
            # server, and aiohttp sends only frozen ones.
            app.freeze()
        self._whole_is_set_up = True

    def answer_from_whole(self) -> None:
        """The takeover: *app* answers from now on, the waiting requests included."""
        if not self._whole_is_set_up:
            raise RuntimeError("the whole application is not set up")
        self._whole_answers = True
        self._wake()

    def refuse_rest(self, code: str) -> None:
        """Answer 503 with *code* wherever a request would wait, until the takeover."""
        self._refusal = code
        self._wake()

    def _wake(self) -> None:
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    async def _dispatch(self, request: web.Request) -> web.StreamResponse:
        """Every request of this listener, for the life of the gateway."""
        if not self._whole_answers and self._mine(request):
            try:
                return await self._first._handle(request)
            except NotYet:
                request.clear()  # what *first* noted about the caller is not the whole's word
        while not self._whole_answers:
            if self._refusal and (self._stopping or not _waits_to_the_end(request)):
                return _refused(self._refusal)
            await self._moved.wait()
            if request.transport is None:
                # The client gave up while it waited and may have asked again: a write it
                # sent must not run now. Nobody reads this answer.
                return _refused("client_gone")
        return await self._app._handle(request)

    async def shutdown(self) -> None:
        if not self._whole_answers:
            self._stopping = True
            self.refuse_rest("start_stopped")
        await super().shutdown()


def _waits_to_the_end(request: web.Request) -> bool:
    upgrade = request.headers.get("Upgrade", "")
    return request.version < HttpVersion11 or upgrade.lower() == "websocket"


def _refused(code: str) -> web.Response:
    answer = web.json_response(
        {"error": "The gateway has not finished starting.", "code": code},
        status=503,
        headers={
            "Cache-Control": "no-store",
            "Retry-After": "2",
            "X-Content-Type-Options": "nosniff",
        },
    )
    answer.force_close()  # an upload it does not read must not hold the connection
    return answer
