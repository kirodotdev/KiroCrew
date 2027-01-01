"""How a shared remote session counts and records an upstream 429.

Requests sent together that all come back 429 are one limit episode, so they
set one backoff step, not one each. And the hold starts from the 429's status
line and headers: a body that is slow or never completes does not delay it."""

from __future__ import annotations

import asyncio

from aiohttp import web

from kiro_crew.mcp_gateway import remote_share


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _tokens():
    return type("T", (), {"access_token": "t", "revision": "r1"})()


def test_429s_to_requests_sent_together_count_as_one_in_a_row(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", None, None)
    clock = share._clock = _Clock()
    sent = clock.now
    clock.now += 0.5  # all eight answers arrive after all eight were sent
    for _ in range(8):
        share._limited("5", None, sent)
    assert share._limit_streak == 1
    assert share._not_before - clock.now == remote_share.LIMIT_BACKOFF_FIRST_SECS
    # A request sent after that 429 was recorded, limited again, is the next in a row.
    clock.now = share._not_before + 1
    sent = clock.now
    share._limited("5", None, sent)
    assert share._limit_streak == 2
    assert share._not_before - clock.now == remote_share.LIMIT_BACKOFF_FIRST_SECS * 2


def test_a_late_429_from_an_earlier_batch_keeps_the_hold_and_adds_no_backoff(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", None, None)
    clock = share._clock = _Clock()
    sent = clock.now
    clock.now += 1
    share._limited(None, None, sent)
    first = share._not_before
    clock.now += 4  # a second answer of the same batch, no Retry-After
    share._limited(None, None, sent)
    assert share._not_before == first, "the batch's own hold is not restarted"
    share._limited("30", None, sent)
    assert share._not_before == clock.now + 30, "its own Retry-After still counts"
    assert share._limit_streak == 1


def test_after_a_success_a_late_429_starts_a_new_count(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", None, None)
    clock = share._clock = _Clock()
    sent = clock.now
    clock.now += 1
    share._limited(None, None, sent)
    share._limit_streak = 0  # what a 2xx answer in between does
    clock.now = share._not_before + 1
    share._limited(None, None, sent)
    assert share._limit_streak == 1
    assert share._not_before - clock.now == remote_share.LIMIT_BACKOFF_FIRST_SECS


def test_a_429_whose_body_never_completes_still_holds_sends(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)

    async def limit(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(
            status=429, headers={"Retry-After": "60", "Content-Length": "4096"}
        )
        await resp.prepare(request)
        await resp.write(b'{"error":')  # then the connection drops mid-body
        request.transport.close()  # type: ignore[union-attr]
        return resp

    async def run() -> float:
        app = web.Application()
        app.router.add_post("/mcp", limit)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        url = f"http://localhost:{port}/mcp"
        share = remote_share.SharedRemoteSession(
            url, "files", _tokens, remote_share._client_factory(url)
        )
        share._clock = _Clock()  # fixed, so the hold recorded is what is measured
        try:
            try:
                await share.initialize({"protocolVersion": "2025-06-18", "capabilities": {}})
            except Exception:
                pass  # the truncated refusal itself may surface as any error
            return share._not_before - share._clock()
        finally:
            await share.close()
            await runner.cleanup()

    assert asyncio.run(run()) >= 60
