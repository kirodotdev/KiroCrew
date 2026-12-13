"""The sign-in guard's retry window is per tab and op, not per host.

A site that bounces again in the same op, with a second sign-in of its own after the
first landed, goes on to the browser's own sign-in: a second sign there replaced the
first one's session and left the site on its own sign-in page. The agent's next
``navigate`` of a site, or another tab, is asked again, at most ``SIGNS_PER_WINDOW``.
A tab whose page the guard re-opened three times after renewals, with no op that can
move the page since, goes on unasked too, however late it bounces.
Faked as in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    IDP,
    SID,
    TAB,
    Provider,
    Relay,
    _guard,
    _redirect,
    _until,
)

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard


def _sign_in(path: str = "/SSO/redirect", nonce: str = "n1") -> str:
    return (
        f"https://{IDP}{path}?client_id=site&redirect_uri=https%3A%2F%2Fsite.example.com%2Fcb"
        f"&nonce={nonce}&state={nonce}"
    )


@pytest.mark.asyncio
async def test_a_second_sign_in_of_the_site_in_the_same_op_goes_on_unasked() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat")
    await guard.on_event(TAB, SID, _redirect(_sign_in()))
    await guard.on_event(TAB, SID, _redirect(_sign_in("/SSO", "n2")))
    assert len(provider.asked) == 1
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


@pytest.mark.asyncio
async def test_the_agents_next_navigate_of_the_site_is_asked_again() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat")
    await guard.on_event(TAB, SID, _redirect(_sign_in()))
    guard.note_caller(TAB, "chat")
    await guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n2")))
    assert len(provider.asked) == 2


@pytest.mark.asyncio
async def test_a_read_only_op_is_not_a_new_op() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat")
    await guard.on_event(TAB, SID, _redirect(_sign_in()))
    guard.note_caller(TAB, "chat", moves=False)
    await guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n2")))
    assert len(provider.asked) == 1


@pytest.mark.asyncio
async def test_no_more_than_the_cap_of_ops_are_asked_in_the_window() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    for n in range(sign_in_guard.SIGNS_PER_WINDOW + 1):
        guard.note_caller(TAB, "chat")
        await guard.on_event(TAB, SID, _redirect(_sign_in(nonce=f"n{n}")))
    assert len(provider.asked) == sign_in_guard.SIGNS_PER_WINDOW


@pytest.mark.asyncio
async def test_past_the_window_the_same_op_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    monkeypatch.setattr(sign_in_guard, "time", clock)  # the guard's own binding only
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect(_sign_in()))
    now[0] += sign_in_guard.RETRY_WINDOW_S + 1
    await guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n2")))
    assert len(provider.asked) == 2


@pytest.mark.asyncio
async def test_an_idle_tab_is_reopened_after_a_renewal_three_times_at_most(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    monkeypatch.setattr(sign_in_guard, "time", clock)  # the guard's own binding only
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    for n in range(6):
        # The re-opened page bounces again past the window, with no op on the tab.
        await guard.on_event(TAB, SID, _redirect(_sign_in(nonce=f"n{n}")))
        now[0] += sign_in_guard.RETRY_WINDOW_S + 1
    assert len(provider.asked) == 3
    assert len(relay.methods("Page.navigate")) == 3
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}] * 3
    guard.note_caller(TAB, "chat")
    await guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n6")))
    assert len(provider.asked) == 4


@pytest.mark.asyncio
async def test_listing_tabs_between_renewals_keeps_the_idle_tabs_reopen_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    monkeypatch.setattr(sign_in_guard, "time", clock)  # the guard's own binding only
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        return {"ok": True, "tabs": []}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    for n in range(6):
        await guard.on_event(TAB, SID, _redirect(_sign_in(nonce=f"n{n}")))
        now[0] += sign_in_guard.RETRY_WINDOW_S + 1
        await sign_in.run_op("tabs", {"action": "list"}, ctx, supervisor)
    assert len(provider.asked) == sign_in_guard.RENEWAL_REOPENS_MAX
    assert len(relay.methods("Page.navigate")) == sign_in_guard.RENEWAL_REOPENS_MAX


class _SlowReopen(Relay):
    """Holds the guard's third ``Page.navigate`` until released: a slow site."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        reply = await super().send(method, params, session_id)
        if method == "Page.navigate" and len(self.methods(method)) == 3:
            await self.release.wait()
        return reply


@pytest.mark.asyncio
async def test_a_bounce_while_the_last_reopen_still_loads_goes_on_unasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
    monkeypatch.setattr(sign_in_guard, "time", clock)  # the guard's own binding only
    relay, provider = _SlowReopen(), Provider()
    guard = _guard(relay, provider)
    for n in range(2):
        await guard.on_event(TAB, SID, _redirect(_sign_in(nonce=f"n{n}")))
        now[0] += sign_in_guard.RETRY_WINDOW_S + 1
    third = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n2"))))
    await _until(lambda: len(relay.methods("Page.navigate")) == 3)
    now[0] += sign_in_guard.RETRY_WINDOW_S + 1
    await asyncio.wait_for(guard.on_event(TAB, SID, _redirect(_sign_in(nonce="n3"))), _HANG)
    assert len(provider.asked) == 3
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    relay.release.set()
    await asyncio.wait_for(third, _HANG)


@pytest.mark.asyncio
async def test_a_tab_that_joined_a_shared_sign_goes_on_unasked_in_the_same_op() -> None:
    import threading

    from test_browser_sign_in_guard import SlowProvider

    release = threading.Event()
    relay, provider = Relay(), SlowProvider(release)
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat")
    guard.note_caller("T2", "chat")
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect(_sign_in())))
    await _until(lambda: bool(relay.methods("Storage.getCookies")))
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(_sign_in(), frame="T2")))
    await _until(lambda: len(relay.methods("Target.getTargetInfo")) >= 2)
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), _HANG)
    assert len(provider.asked) == 1
    await asyncio.wait_for(
        guard.on_event("T2", "S2", _redirect(_sign_in("/SSO", "n2"), frame="T2")), _HANG
    )
    assert len(provider.asked) == 1
