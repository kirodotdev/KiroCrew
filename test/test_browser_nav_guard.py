"""Every document request of an agent navigation is judged BEFORE it is sent.

The post-commit check judges where a navigation landed, after the browser already
sent each hop. A public URL that redirects to an address the navigate gate refuses
(a loopback OAuth ``redirect_uri``, a link-local metadata service) must not reach
that address at all. The fake relay below stands in for Chrome's ``Fetch`` domain:
``goto`` pauses one request per redirect hop, and the "server" behind a hop counts
a request only when the guard continued it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_ops import FakeBrowser, _committing_page

from kiro_crew.browser_harness import host_vet, ops
from kiro_crew.browser_harness.nav_guard import GuardUnavailable, NavigationGuard
from kiro_crew.testing.wait import await_until, finished

_PUBLIC = "https://login.example/authorize?redirect_uri=http://localhost:54321/callback"
_LOCAL = "http://localhost:54321/callback?code=secret"


def _gate(url: str) -> bool:
    return not url.startswith(("http://localhost", "http://127.", "http://169.254."))


async def _passes(url: str) -> bool:
    return _gate(url)


class FakeRelay:
    """Chrome's Fetch domain on one tab: pauses each hop, delivers it if continued."""

    def __init__(self, *, fail_attach: bool = False, fail_enable: bool = False) -> None:
        self.fail_attach = fail_attach
        self.fail_enable = fail_enable
        self.sent: list[tuple[str, dict[str, Any], str]] = []
        self.on_event: Any = None
        self.detached: list[str] = []
        self.delivered: list[str] = []
        self._urls: dict[str, str] = {}

    async def attach(self, target_id: str, on_event: Any) -> str:
        if self.fail_attach:
            raise RuntimeError("no such target")
        self.on_event = on_event
        return f"S-{target_id}"

    async def detach(self, sid: str) -> None:
        self.detached.append(sid)

    async def send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
        self.sent.append((method, params, sid))
        if method == "Fetch.enable" and self.fail_enable:
            raise RuntimeError("Fetch domain unavailable")
        if method == "Fetch.continueRequest":
            self.delivered.append(self._urls[params["requestId"]])
        return {}

    async def hops(self, *urls: str) -> None:
        """Pause one request per hop, in order, as a redirect chain does."""
        for n, url in enumerate(urls):
            rid = f"R{n}"
            self._urls[rid] = url
            await self.on_event(
                {
                    "method": "Fetch.requestPaused",
                    "sessionId": "S-T-agent",
                    "params": {"requestId": rid, "request": {"url": url}},
                }
            )
            await asyncio.sleep(0)

    def methods(self) -> list[str]:
        return [m for m, _p, _s in self.sent]


@pytest.fixture
def fake(tmp_path: Path) -> FakeBrowser:
    return FakeBrowser(tmp_path)


def _guarded_ctx(fake: FakeBrowser, relay: Any, gate: Any = _gate) -> ops.OpContext:
    ctx = fake.ctx()
    ctx.url_allowed = gate
    # As the route wires it: every hop meets the whole navigate gate.
    ctx.nav_guard = lambda: NavigationGuard(relay, "T-agent", lambda u: ops.url_passes(ctx, u))
    return ctx


def _goto_with_hops(fake: FakeBrowser, relay: FakeRelay, *urls: str, error: str = "") -> None:
    async def goto(url: str) -> dict[str, Any]:
        if url == "about:blank":
            return {}
        await relay.hops(*urls)
        return {"errorText": error} if error else {"frameId": "F", "loaderId": "L"}

    original = fake.call

    async def call(helper: str, **kwargs: Any) -> Any:
        if helper == "goto":
            fake.calls.append((helper, kwargs))
            return await goto(**kwargs)
        return await original(helper, **kwargs)

    fake.call = call  # type: ignore[method-assign]


def _run(coro: Any) -> Any:
    # Bounded, so a regression that leaves the guard waiting fails by name (D8).
    return asyncio.run(finished(coro, "the nav guard test"))


def test_a_redirect_to_a_refused_address_is_never_sent(fake: FakeBrowser) -> None:
    # The report's case: an OAuth authorize URL 302s to a localhost listener.
    relay = FakeRelay()
    _committing_page(fake, "about:blank")
    _goto_with_hops(fake, relay, _PUBLIC, _LOCAL, error="net::ERR_BLOCKED_BY_CLIENT")

    out = _run(ops.run_op("navigate", {"url": _PUBLIC}, _guarded_ctx(fake, relay)))

    assert relay.delivered == [_PUBLIC], "the localhost hop must receive zero requests"
    assert out["ok"] is False and out["code"] == "redirect_refused"
    assert "localhost:54321" in out["error"] and "not sent" in out["error"]
    fail = [p for m, p, _s in relay.sent if m == "Fetch.failRequest"]
    assert fail == [{"requestId": "R1", "errorReason": "BlockedByClient"}]
    assert relay.methods()[0] == "Fetch.enable" and "Fetch.disable" in relay.methods()
    assert relay.detached == ["S-T-agent"]
    assert ("goto", {"url": "about:blank"}) in fake.calls


def test_a_public_redirect_chain_is_continued_hop_by_hop(fake: FakeBrowser) -> None:
    relay = FakeRelay()
    _committing_page(fake, "https://b.example/home")
    _goto_with_hops(fake, relay, "https://a.example/", "https://b.example/home")

    out = _run(ops.run_op("navigate", {"url": "https://a.example/"}, _guarded_ctx(fake, relay)))

    assert out["ok"] is True and out["url"] == "https://b.example/home"
    assert relay.delivered == ["https://a.example/", "https://b.example/home"]
    assert "Fetch.failRequest" not in relay.methods()


@pytest.mark.parametrize("kwargs", [{"fail_attach": True}, {"fail_enable": True}])
def test_a_guard_that_cannot_be_armed_refuses_the_navigation(
    fake: FakeBrowser, kwargs: dict[str, bool]
) -> None:
    relay = FakeRelay(**kwargs)
    _committing_page(fake, "https://example.com/")
    _goto_with_hops(fake, relay, "https://example.com/")

    out = _run(ops.run_op("navigate", {"url": "https://example.com/"}, _guarded_ctx(fake, relay)))

    assert out["ok"] is False and out["code"] == "nav_guard_unavailable"
    assert "goto" not in fake.helper_names(), "nothing is sent unguarded"


def test_no_relay_or_no_tab_refuses_rather_than_skipping_the_gate() -> None:
    for relay, target in ((None, "T-agent"), (FakeRelay(), "")):
        with pytest.raises(GuardUnavailable):
            _run(NavigationGuard(relay, target, _passes).__aenter__())


def test_back_is_guarded_too(fake: FakeBrowser) -> None:
    relay = FakeRelay()
    _committing_page(fake, "https://example.com/")

    def back() -> dict[str, Any]:
        return {"ok": True}

    fake.page["back"] = back

    class _HistoryHop(NavigationGuard):
        # History moves through the page, not ``goto``: the hop pauses once armed.
        async def __aenter__(self) -> NavigationGuard:
            entered = await super().__aenter__()
            await relay.hops("http://169.254.169.254/latest")
            return entered

    ctx = _guarded_ctx(fake, relay)
    ctx.nav_guard = lambda: _HistoryHop(relay, "T-agent", _passes)
    out = _run(ops.run_op("back", {}, ctx))
    assert out["code"] == "redirect_refused"
    assert relay.delivered == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("about:blank", True),
        ("data:text/html,hi", True),
        ("blob:https://a.example/1", True),
        ("https://example.com/", True),
        ("http://127.0.0.1:8080/", False),
        ("http://169.254.169.254/", False),
        ("", False),
    ],
)
def test_the_guard_applies_the_navigate_gate(url: str, allowed: bool) -> None:
    async def gate(candidate: str) -> bool:
        return candidate.startswith("https://")

    assert _run(NavigationGuard(FakeRelay(), "T", gate).allows(url)) is allowed


def test_a_gate_that_raises_blocks_the_request() -> None:
    async def gate(_url: str) -> bool:
        raise ValueError("unparseable")

    assert _run(NavigationGuard(FakeRelay(), "T", gate).allows("https://x/")) is False


_INWARD = "http://inward.example.com:54321/callback?code=secret"


def _answers(monkeypatch: pytest.MonkeyPatch, inward: str = "127.0.0.1") -> None:
    async def resolve(host: str) -> list[str]:
        if host == "inward.example.com":
            return [inward]
        if host == "nowhere.example.com":
            raise OSError("no such name")
        return ["93.184.215.14"]

    monkeypatch.setattr(host_vet, "resolve", resolve)


@pytest.mark.parametrize("inward", ["127.0.0.1", "169.254.169.254"])
def test_a_redirect_to_a_name_resolving_inward_is_never_sent(
    fake: FakeBrowser, monkeypatch: pytest.MonkeyPatch, inward: str
) -> None:
    # The spelling gate admits the name; its lookup answers this computer or the
    # metadata service, so the hop must fail before it is sent.
    _answers(monkeypatch, inward)
    relay = FakeRelay()
    _committing_page(fake, "about:blank")
    _goto_with_hops(fake, relay, _PUBLIC, _INWARD, error="net::ERR_BLOCKED_BY_CLIENT")
    ctx = _guarded_ctx(fake, relay)
    ctx.check_host = host_vet.check_url

    out = _run(ops.run_op("navigate", {"url": _PUBLIC}, ctx))

    assert relay.delivered == [_PUBLIC], "the inward host must receive zero requests"
    assert out["ok"] is False and out["code"] == "redirect_refused"
    assert out["error"].split(",")[0] == f"the page redirected to {_INWARD}"
    assert "not sent" in out["error"]


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://public.example.com/", True),
        (_INWARD, False),
        # As the navigate gate: a name that does not resolve here is admitted and
        # its landing is judged after commit by the address the browser reached.
        ("https://nowhere.example.com/", True),
    ],
)
def test_the_guard_judges_a_host_name_as_the_navigate_gate_does(
    fake: FakeBrowser, monkeypatch: pytest.MonkeyPatch, url: str, allowed: bool
) -> None:
    _answers(monkeypatch)
    ctx = _guarded_ctx(fake, FakeRelay())
    ctx.check_host = host_vet.check_url

    assert _run(ops.url_passes(ctx, url)) is allowed
    assert _run(ctx.nav_guard().allows(url)) is allowed


def test_a_host_check_that_raises_blocks_the_request(fake: FakeBrowser) -> None:
    async def broken(_url: str) -> Any:
        raise RuntimeError("resolver crashed")

    ctx = _guarded_ctx(fake, FakeRelay())
    ctx.check_host = broken

    assert _run(ctx.nav_guard().allows("https://public.example.com/")) is False


def test_the_route_wires_a_guard_for_the_bound_tab() -> None:
    from kiro_crew.dashboard.handlers import browser_ops as route

    class _Hub:
        def bound_relay(self, _key: str) -> Any:
            return None

        def target_of(self, _key: str) -> str:
            return "T-bound"

    class _Supervisor:
        relay = FakeRelay()

        async def call(self, *_a: Any, **_k: Any) -> None:
            return None

    ctx = route.build_context("k", _Supervisor(), _Hub())  # type: ignore[arg-type]
    guard = ctx.nav_guard()
    assert isinstance(guard, NavigationGuard)
    assert guard._target_id == "T-bound" and guard._relay is _Supervisor.relay


def test_the_route_guard_looks_up_host_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.dashboard.handlers import browser_ops as route

    _answers(monkeypatch)

    class _Hub:
        def bound_relay(self, _key: str) -> Any:
            return None

        def target_of(self, _key: str) -> str:
            return "T-bound"

    class _Supervisor:
        relay = FakeRelay()

        async def call(self, *_a: Any, **_k: Any) -> None:
            return None

    guard = route.build_context("k", _Supervisor(), _Hub()).nav_guard()  # type: ignore[arg-type]
    assert _run(guard.allows("https://public.example.com/")) is True
    assert _run(guard.allows(_INWARD)) is False


def test_a_refused_iframe_fails_alone_and_leaves_the_navigation_alone() -> None:
    relay = FakeRelay()
    guard = NavigationGuard(relay, "T-agent", _passes)

    async def go() -> None:
        async with guard:
            for rid, frame in (("R0", "F-child"), ("R1", "T-agent")):
                await guard._answer(
                    {
                        "method": "Fetch.requestPaused",
                        "params": {"requestId": rid, "frameId": frame, "request": {"url": _LOCAL}},
                    }
                )

    _run(go())
    fail = [p["requestId"] for m, p, _s in relay.sent if m == "Fetch.failRequest"]
    assert fail == ["R0", "R1"], "both refused requests fail"
    assert guard.blocked == [_LOCAL], "only the main frame's hop refuses the navigation"


def test_a_move_that_did_not_commit_stops_loading_before_the_guard_goes(
    fake: FakeBrowser,
) -> None:
    relay = FakeRelay()

    async def timed_out() -> dict[str, Any]:
        return ops.refusal("nav_timeout", "no commit")

    ctx = _guarded_ctx(fake, relay)
    out = _run(ops._guarded_move(ctx, timed_out))

    assert out["code"] == "nav_timeout"
    methods = relay.methods()
    assert methods.index("Page.stopLoading") < methods.index("Fetch.disable")


def test_a_move_that_raises_stops_loading_before_the_guard_goes(fake: FakeBrowser) -> None:
    relay = FakeRelay()

    async def helper_timed_out() -> dict[str, Any]:
        raise asyncio.TimeoutError()

    with pytest.raises(asyncio.TimeoutError):
        _run(ops._guarded_move(_guarded_ctx(fake, relay), helper_timed_out))
    methods = relay.methods()
    assert methods.index("Page.stopLoading") < methods.index("Fetch.disable")


def test_a_takeover_during_arming_releases_the_interception() -> None:
    class _SlowEnable(FakeRelay):
        enabling: asyncio.Event

        async def send(self, method: str, params: dict[str, Any], sid: str) -> dict[str, Any]:
            if method == "Fetch.enable":
                self.sent.append((method, params, sid))
                self.enabling.set()
                await asyncio.Event().wait()
            return await super().send(method, params, sid)

    relay = _SlowEnable()

    async def go() -> None:
        relay.enabling = asyncio.Event()
        task = asyncio.create_task(NavigationGuard(relay, "T-agent", _passes).__aenter__())
        await await_until(relay.enabling, what="the guard sending Fetch.enable")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled arming")

    _run(go())
    assert "Fetch.disable" in relay.methods()
    assert relay.detached == ["S-T-agent"]


def test_a_takeover_while_answers_drain_releases_the_interception() -> None:
    relay = FakeRelay()

    async def go() -> None:
        guard = NavigationGuard(relay, "T-agent", _passes)
        await guard.__aenter__()
        stuck = asyncio.create_task(asyncio.Event().wait())
        guard._tasks.add(stuck)
        exiting = asyncio.create_task(guard.__aexit__(None, None, None))
        await asyncio.sleep(0)
        exiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(exiting, what="the cancelled teardown")

    _run(go())
    assert "Fetch.disable" in relay.methods()
    assert relay.detached == ["S-T-agent"]


def test_a_takeover_while_a_hop_is_being_judged_fails_it_before_the_guard_goes() -> None:
    # An iframe hop is still waiting on its host-name lookup when a takeover cancels
    # the teardown: switching Fetch off then would let the browser send it unjudged.
    relay = FakeRelay()
    judging = asyncio.Event()

    async def slow_gate(_url: str) -> bool:
        judging.set()
        await asyncio.Event().wait()
        return True

    async def go() -> None:
        guard = NavigationGuard(relay, "T-agent", slow_gate)
        await guard.__aenter__()
        await relay.on_event(
            {
                "method": "Fetch.requestPaused",
                "sessionId": "S-T-agent",
                "params": {"requestId": "R9", "frameId": "F-child", "request": {"url": _INWARD}},
            }
        )
        await await_until(judging, what="the hop's lookup starting")
        exiting = asyncio.create_task(guard.__aexit__(None, None, None))
        await asyncio.sleep(0)
        exiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(exiting, what="the cancelled teardown")

    _run(go())
    methods = relay.methods()
    fail = [p for m, p, _s in relay.sent if m == "Fetch.failRequest"]
    assert fail == [{"requestId": "R9", "errorReason": "BlockedByClient"}]
    assert methods.index("Fetch.failRequest") < methods.index("Fetch.disable")
    assert "Fetch.continueRequest" not in methods and relay.delivered == []
    assert relay.detached == ["S-T-agent"]


def test_the_route_pins_later_helpers_to_the_guarded_relay() -> None:
    from kiro_crew.dashboard.handlers import browser_ops as route

    class _Hub:
        def bound_relay(self, _key: str) -> Any:
            return None

        def target_of(self, _key: str) -> str:
            return "T-bound"

    calls: list[dict[str, Any]] = []

    class _Supervisor:
        relay = FakeRelay()

        async def call(self, _helper: str, **kwargs: Any) -> None:
            calls.append(kwargs)

    ctx = route.build_context("k", _Supervisor(), _Hub())  # type: ignore[arg-type]
    ctx.nav_guard()
    _run(ctx.helper("goto", url="https://example.com/"))
    assert calls == [{"url": "https://example.com/", "relay": _Supervisor.relay}]
