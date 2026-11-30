"""Judge every document request of an agent navigation BEFORE the browser sends it.

``ops._refuse_committed_url`` judges where a navigation LANDED, which is after the
browser has already sent each request on the way, redirect hops included. A public
URL that redirects to a loopback, private or link-local address has then already
reached that address (an OAuth ``redirect_uri`` on ``localhost`` receives the code,
a side-effecting GET on an internal service runs), and the refusal only stops the
agent from reading the answer.

:class:`NavigationGuard` closes that gap for the span of one navigation: it attaches
a relay-owned session to the agent's tab, enables CDP ``Fetch`` at the Request stage
for ``Document`` requests (the main frame and same-process iframes, every redirect
hop), continues each request whose URL the whole navigate gate (``ops.url_passes``:
the spelling, then the lookup of a host name) allows, and fails the rest with
``BlockedByClient``. A name that does not resolve passes here as it passes that
gate, and its landing is judged after commit. The post-commit check stays as the
second layer.

Fail closed: when the guard cannot be armed the navigation is not started, and a
paused request the guard cannot answer is failed, never continued.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

#: Schemes a document request may carry that never leave the browser.
_LOCAL_SCHEMES = ("about:", "data:", "blob:")

_PATTERNS = [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"}]


class GuardUnavailable(RuntimeError):
    """The guard could not be armed on the tab, so the navigation must not start."""


class NavigationGuard:
    """One navigation's request-stage gate on *target_id*, as an async context manager.

    *relay* is the tab's :class:`~kiro_crew.browser_harness.relay.CdpRelay` (anything
    with ``attach``, ``detach`` and ``send``); *url_passes* is the navigate gate the
    op already applies after commit (``ops.url_passes``). ``blocked`` lists each main-frame URL refused,
    in order.
    """

    def __init__(
        self, relay: Any, target_id: str, url_passes: Callable[[str], Awaitable[bool]]
    ) -> None:
        self._relay = relay
        self._target_id = target_id
        self._url_passes = url_passes
        self._session_id = ""
        self._tasks: set[asyncio.Task[None]] = set()
        #: Paused requests not answered yet: request id -> the session it paused on.
        self._pending: dict[str, str] = {}
        self.blocked: list[str] = []

    async def __aenter__(self) -> NavigationGuard:
        if self._relay is None or not self._target_id:
            raise GuardUnavailable("no relay-owned session for the agent tab")
        try:
            self._session_id = await self._relay.attach(self._target_id, self._on_event)
            await self._relay.send("Fetch.enable", {"patterns": _PATTERNS}, self._session_id)
        except Exception as exc:  # noqa: BLE001 - any arming failure refuses the navigation
            await self._release()
            raise GuardUnavailable(f"request guard could not be armed: {exc}") from exc
        except BaseException:
            # A takeover cancels the op mid-arm, and a failed entry never reaches
            # __aexit__: an interception left on would judge the person's requests.
            await self._release()
            raise
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        # Answer whatever is still paused before the session goes, so no request is
        # left hanging and none is continued unjudged.
        try:
            if self._tasks:
                await asyncio.gather(*self._tasks, return_exceptions=True)
        finally:
            # A takeover cancels the op while it waits above, its answers with it.
            # Fail every request still unanswered first: turning Fetch off would
            # otherwise let the browser send them unjudged. The interception must
            # still come off before control passes to the person.
            await self._fail_pending()
            await self._release()

    async def _fail_pending(self) -> None:
        pending, self._pending = self._pending, {}
        for request_id, sid in pending.items():
            try:
                await self._relay.send(
                    "Fetch.failRequest",
                    {"requestId": request_id, "errorReason": "BlockedByClient"},
                    sid,
                )
            except Exception:  # noqa: BLE001 - the request then fails with the session
                logger.debug("nav guard: failing a pending request failed", exc_info=True)

    async def stop(self) -> None:
        """Stop the tab's pending navigation while the guard is still armed. Never raises.

        A move that timed out or failed can leave the browser waiting on a slow
        response; once the guard is released, a redirect that response sends later
        would be followed with no interception.
        """
        if not self._session_id:
            return
        try:
            await self._relay.send("Page.stopLoading", {}, self._session_id)
        except Exception:  # noqa: BLE001 - a tab already gone has nothing to stop
            logger.debug("nav guard: Page.stopLoading failed", exc_info=True)

    async def _release(self) -> None:
        sid, self._session_id = self._session_id, ""
        if not sid:
            return
        try:
            await self._relay.send("Fetch.disable", {}, sid)
        except Exception:  # noqa: BLE001 - detaching ends the interception anyway
            logger.debug("nav guard: Fetch.disable failed", exc_info=True)
        try:
            await self._relay.detach(sid)
        except Exception:  # noqa: BLE001 - a tab already gone has no session to keep
            logger.debug("nav guard: detach failed", exc_info=True)

    async def _on_event(self, msg: dict[str, Any]) -> None:
        if msg.get("method") != "Fetch.requestPaused":
            return
        request_id = (msg.get("params") or {}).get("requestId")
        if isinstance(request_id, str) and request_id:
            self._pending[request_id] = msg.get("sessionId") or self._session_id
        task = asyncio.create_task(self._answer(msg))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def allows(self, url: str) -> bool:
        """Whether a document request to *url* may be sent. Never raises."""
        if url.lower().startswith(_LOCAL_SCHEMES):
            return True
        try:
            return bool(await self._url_passes(url))
        except Exception:  # noqa: BLE001 - an unjudgeable URL is not sent
            return False

    async def _answer(self, msg: dict[str, Any]) -> None:
        params = msg.get("params") or {}
        request_id = params.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            return
        sid = msg.get("sessionId") or self._session_id
        url = str((params.get("request") or {}).get("url") or "")
        if await self.allows(url):
            method, body = "Fetch.continueRequest", {"requestId": request_id}
        else:
            # Only the main frame's hop refuses the navigation (a page target's main
            # frame id is its target id); a refused iframe fails alone, and the page
            # that embeds it still loads. An unnamed frame counts as the main one.
            if params.get("frameId") in (None, "", self._target_id):
                self.blocked.append(url)
            method = "Fetch.failRequest"
            body = {"requestId": request_id, "errorReason": "BlockedByClient"}
        try:
            await self._relay.send(method, body, sid)
        except Exception:  # noqa: BLE001 - the request then fails with the session
            logger.debug("nav guard: %s failed", method, exc_info=True)
        # Only once the answer went out: a cancel during the send leaves the request
        # pending, so teardown fails it (a second answer is refused by the browser).
        self._pending.pop(request_id, None)


async def guarded_move(ctx: Any, move: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
    """Run one navigation *move* of an ``ops.OpContext`` behind its ``nav_guard``.

    Each document request on the way, every redirect hop included, is judged
    BEFORE it is sent, so a public page that redirects to a loopback, private or
    link-local address never reaches it. A refused hop answers ``redirect_refused``
    whatever the move reported (the browser then reports a blocked load); the tab
    is moved to ``about:blank``. A guard that cannot be armed refuses the move.
    """
    from kiro_crew.browser_harness import ops

    guard = ctx.nav_guard()
    if guard is None:
        return await move()
    try:
        async with guard:
            # A move that did not commit (a timeout, an error, a cancel) may leave a
            # slow response pending: stop it while the guard is armed, so a redirect
            # it sends later is never followed unjudged.
            try:
                result = await move()
            except BaseException:
                await guard.stop()
                raise
            if not result.get("ok"):
                await guard.stop()
    except GuardUnavailable as exc:
        return ops.refusal("nav_guard_unavailable", f"navigation not started: {exc}")
    if guard.blocked:
        refused = await ops._refuse_committed_url(ctx, guard.blocked[0], before_send=True)
        if refused is not None:
            return refused
    return result
