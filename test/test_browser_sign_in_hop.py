"""``browser_harness.sign_in_hop``: an edition answers the browser's own step at its
sign-in service when that service's server redirect sends the tab to a second
sign-in host. Faked as in ``test_browser_sign_in_guard``: no browser, no network, no
sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import _HANG, IDP, SECRET, SID, TAB, Provider, Relay, _until

from kiro_crew.browser_harness import sign_in_guard, sign_in_guard_hop, sign_in_hop
from kiro_crew.browser_harness.sign_in_guard import SignInGuard


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The SEL rows the guard writes, caught in memory."""
    sink: list[dict[str, Any]] = []
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: sink.append(r))
    )
    return sink


#: The second sign-in host: the identity provider the sign-in service sends the tab to.
STEP_HOST = "authorize.example.net"
SERVICE_URL = f"https://{IDP}/saml/sso?SAMLRequest=abc"
STEP_URL = f"https://{STEP_HOST}/SSO/redirect?redirect_uri=https%3A%2F%2F{IDP}%2Fcallback"
CALLBACK = f"https://{IDP}/callback?id_token={SECRET}&state=s1"


class HopProvider(Provider):
    """A provider that also answers the sign-in step; records what it was asked."""

    def __init__(self, step_answer: Any = CALLBACK, **kw: Any) -> None:
        super().__init__(**kw)
        self.step_answer = step_answer
        self.steps: list[str] = []

    def sign_in_hop(self, hop_url: str) -> Any:
        self.steps.append(hop_url)
        if isinstance(self.step_answer, BaseException):
            raise self.step_answer
        return self.step_answer


class SlowHopProvider(HopProvider):
    def __init__(self, release: threading.Event, **kw: Any) -> None:
        super().__init__(**kw)
        self.release = release
        self.started = threading.Event()

    def sign_in_hop(self, hop_url: str) -> Any:
        self.started.set()
        if not self.release.wait(10):
            raise TimeoutError("the test never released the provider")
        return super().sign_in_hop(hop_url)


def _guard(relay: Relay, provider: Any, *, held: bool = False) -> SignInGuard:
    guard = SignInGuard(relay, provider, (IDP, STEP_HOST), ("example.com",), ("example.com",))
    guard.held = lambda _t: held
    guard.note_caller(TAB, "dashboard:chat-1")
    return guard


def _service_redirect(location: str = STEP_URL) -> dict[str, Any]:
    """The sign-in service's own ``302`` to the second sign-in host."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R1",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": SERVICE_URL, "method": "GET"},
            "responseStatusCode": 302,
            "responseHeaders": [{"name": "Location", "value": location}],
        },
    }


def _step(url: str = STEP_URL, *, request_id: str = "R2", method: str = "GET") -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": url, "method": method},
        },
    }


async def _through_service(guard: SignInGuard, relay: Relay) -> None:
    """The service's redirect goes on, then its step is paused at the request stage."""
    await guard.on_event(TAB, SID, _service_redirect())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    await asyncio.wait_for(guard.on_event(TAB, SID, _step()), _HANG)


def _fulfilled(relay: Relay) -> list[dict[str, Any]]:
    return relay.methods("Fetch.fulfillRequest")


@pytest.mark.asyncio
async def test_a_step_the_service_redirected_to_is_answered_with_the_providers_callback(
    rows: list[dict[str, Any]],
) -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    await _through_service(guard, relay)
    assert provider.steps == [STEP_URL]
    assert provider.asked == []  # the site sign is not asked for a sign-in host's step
    assert _fulfilled(relay) == [
        {
            "requestId": "R2",
            "responseCode": 302,
            "responseHeaders": [
                {"name": "Location", "value": CALLBACK},
                {"name": "Cache-Control", "value": "no-store"},
            ],
        }
    ]
    assert {"requestId": "R2"} not in relay.methods("Fetch.continueRequest")
    told = sign_in_guard.told(guard.take(TAB))
    assert told is not None
    assert (told["outcome"], told["host"], told["via"]) == ("signed_in", STEP_HOST, "hop")
    # The audit row and the op's block name the host only, never the callback.
    assert len(rows) == 1 and SECRET not in repr(rows) and SECRET not in repr(told)
    assert f"host={STEP_HOST}" in rows[0]["resources"] and "via=hop" in rows[0]["resources"]


@pytest.mark.asyncio
async def test_the_callback_request_goes_on_as_the_browsers_own() -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    await _through_service(guard, relay)
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(CALLBACK, request_id="R3")), _HANG)
    assert {"requestId": "R3"} in relay.methods("Fetch.continueRequest")
    assert provider.asked == [] and provider.steps == [STEP_URL]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        None,
        "",
        42,
        f"http://{IDP}/callback?id_token=x",
        f"https://user@{IDP}/callback",
        "https://app.example.com/callback?id_token=x",
        f"https://{IDP}/" + "a" * sign_in_hop.CALLBACK_MAX_CHARS,
        f"https://{IDP}/callback?id_token=x\nSet-Cookie: a=b",
        f"https://{IDP}/callback?id_token=x y",
        RuntimeError(SECRET),
    ],
)
async def test_a_step_with_no_usable_answer_goes_on_unchanged(answer: Any) -> None:
    relay, provider = Relay(), HopProvider(answer)
    guard = _guard(relay, provider)
    await _through_service(guard, relay)
    assert provider.steps == [STEP_URL]
    assert _fulfilled(relay) == []
    assert {"requestId": "R2"} in relay.methods("Fetch.continueRequest")
    assert guard.take(TAB) == []


@pytest.mark.asyncio
async def test_a_provider_that_does_not_answer_in_time_lets_the_step_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    monkeypatch.setattr(sign_in_hop, "SIGN_IN_PROVIDER_S", 0.0)
    relay = Relay()
    guard = _guard(relay, SlowHopProvider(release))
    try:
        await _through_service(guard, relay)
    finally:
        release.set()
    assert _fulfilled(relay) == []
    assert {"requestId": "R2"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_sign_in_host_pages_own_move_to_the_step_is_answered() -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    relay.tab_url = f"https://{IDP}/page"
    guard._shown_host[TAB] = IDP  # the tab shows a sign-in host's page; no redirect named it
    await asyncio.wait_for(guard.on_event(TAB, SID, _step()), _HANG)
    assert provider.steps == [STEP_URL]
    assert _fulfilled(relay)[0]["responseHeaders"][0]["value"] == CALLBACK


@pytest.mark.asyncio
async def test_a_site_pages_own_move_to_the_step_returns_only_to_that_site() -> None:
    relay = Relay()
    provider = HopProvider(CALLBACK, answer={"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    relay.tab_url = SITE
    guard._shown_host[TAB] = "app.example.com"  # the site's script built the step URL
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(SITE_STEP)), _HANG)
    # The callback names a sign-in host, not the site the tab is leaving: refused.
    assert provider.steps == [SITE_STEP] and _fulfilled(relay) == []
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R2"}]


@pytest.mark.asyncio
async def test_a_site_pages_own_move_to_the_step_is_answered_back_to_that_site() -> None:
    callback = f"https://app.example.com/cb?id_token={SECRET}"
    relay = Relay()
    provider = HopProvider(callback, answer={"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    relay.tab_url = SITE
    guard._shown_host[TAB] = "app.example.com"
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(SITE_STEP)), _HANG)
    assert _fulfilled(relay)[0]["responseHeaders"][0]["value"] == callback


@pytest.mark.asyncio
async def test_a_step_a_site_redirected_to_is_the_site_signs_never_a_hop() -> None:
    relay, provider = Relay(), HopProvider(answer={"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    site = _service_redirect()
    site["params"]["request"]["url"] = "https://app.example.com/x"
    await asyncio.wait_for(guard.on_event(TAB, SID, site), _HANG)
    assert len(provider.asked) == 1  # the site sign was asked for its own origin
    assert provider.steps == [] and _fulfilled(relay) == []


@pytest.mark.asyncio
async def test_a_posted_step_is_never_answered() -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _service_redirect())
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(method="POST")), _HANG)
    assert provider.steps == [] and _fulfilled(relay) == []


@pytest.mark.asyncio
async def test_a_held_tab_a_denied_ceiling_or_no_chat_is_never_answered() -> None:
    relay, provider = Relay(), HopProvider()
    held = _guard(relay, provider, held=True)
    await _through_service(held, relay)
    assert provider.steps == [] and _fulfilled(relay) == []

    async def denied(_keys: list[str]) -> bool:
        return True

    relay2 = Relay()
    ceiling = _guard(relay2, provider)
    ceiling.browse_denied = denied
    await _through_service(ceiling, relay2)
    assert provider.steps == [] and _fulfilled(relay2) == []

    relay3 = Relay()
    orphan = SignInGuard(relay3, provider, (IDP, STEP_HOST), ("example.com",), ("example.com",))
    await _through_service(orphan, relay3)
    assert provider.steps == [] and _fulfilled(relay3) == []


@pytest.mark.asyncio
async def test_a_takeover_or_a_switch_turned_off_during_the_wait_sends_the_step_on() -> None:
    release = threading.Event()
    relay, provider = Relay(), SlowHopProvider(release)
    holding = {"now": False}
    guard = _guard(relay, provider)
    guard.held = lambda _t: holding["now"]
    await guard.on_event(TAB, SID, _service_redirect())
    handling = asyncio.ensure_future(guard.on_event(TAB, SID, _step()))
    try:
        await _until(provider.started.is_set)
        holding["now"] = True  # the person takes the tab while the provider works
    finally:
        release.set()
    await asyncio.wait_for(handling, _HANG)
    assert provider.steps == [STEP_URL]
    assert _fulfilled(relay) == []
    assert {"requestId": "R2"} in relay.methods("Fetch.continueRequest")

    off_relay, off_release = Relay(), threading.Event()
    off_provider = SlowHopProvider(off_release)
    switch = {"on": True}
    off = _guard(off_relay, off_provider)
    off.settings_of = lambda _p: type("S", (), {"enabled": switch["on"]})()
    await off.on_event(TAB, SID, _service_redirect())
    handling = asyncio.ensure_future(off.on_event(TAB, SID, _step()))
    try:
        await _until(off_provider.started.is_set)
        switch["on"] = False  # the sign-in switch is turned off while it works
    finally:
        off_release.set()
    await asyncio.wait_for(handling, _HANG)
    assert _fulfilled(off_relay) == []
    assert {"requestId": "R2"} in off_relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_step_cut_by_the_ops_end_still_goes_on() -> None:
    release = threading.Event()
    relay, provider = Relay(), SlowHopProvider(release)
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _service_redirect())
    handling = asyncio.ensure_future(guard.on_event(TAB, SID, _step()))
    try:
        await asyncio.wait_for(_pending(guard), _HANG)
        guard.end(TAB)
        await asyncio.wait_for(handling, _HANG)
    finally:
        release.set()
    assert _fulfilled(relay) == []
    assert relay.methods("Fetch.continueRequest").count({"requestId": "R2"}) == 1


async def _pending(guard: SignInGuard) -> None:
    while not guard._pending.get(TAB):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_step_does_not_count_as_a_sign_that_reopens_the_navigate() -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    before = guard.signs_started(TAB)
    await _through_service(guard, relay)
    assert guard.signs_started(TAB) == before


@pytest.mark.asyncio
async def test_a_provider_without_the_method_sends_the_step_on_as_before() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    await _through_service(guard, relay)
    assert _fulfilled(relay) == []
    assert {"requestId": "R2"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_chain_that_keeps_coming_back_stops_being_answered() -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    for n in range(sign_in_guard_hop.HOPS_MAX + 1):
        guard._hopped.pop(TAB, None)  # a fresh callback each round, as a new nonce makes
        await guard.on_event(TAB, SID, _service_redirect())
        await asyncio.wait_for(guard.on_event(TAB, SID, _step(request_id=f"S{n}")), _HANG)
    assert len(provider.steps) == sign_in_guard_hop.HOPS_MAX
    assert len(_fulfilled(relay)) == sign_in_guard_hop.HOPS_MAX
    assert {"requestId": f"S{sign_in_guard_hop.HOPS_MAX}"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_hop_cap_hit_writes_one_rate_cap_row_a_window(rows: list[dict[str, Any]]) -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    for n in range(sign_in_guard_hop.HOPS_MAX + 2):
        guard._hopped.pop(TAB, None)  # a fresh callback each round, as a new nonce makes
        await guard.on_event(TAB, SID, _service_redirect())
        await asyncio.wait_for(guard.on_event(TAB, SID, _step(request_id=f"S{n}")), _HANG)
    capped = [r for r in rows if "reason=rate_cap" in r["resources"]]
    assert len(capped) == 1, capped
    row = capped[0]
    assert row["outcome"] == sign_in_guard.OUTCOME_NOT_SIGNED
    assert f"host={STEP_HOST}" in row["resources"] and row["resources"].endswith("via=hop")


SITE = "https://app.example.com/x"
SITE_STEP = f"https://{STEP_HOST}/SSO/redirect?redirect_uri=https%3A%2F%2Fapp.example.com%2Fcb"
LOGIN = f"https://{STEP_HOST}/login?next=%2FSSO%2Fredirect%3Fredirect_uri%3Dapp"


def _response(url: str, location: str, request_id: str) -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": url, "method": "GET"},
            "responseStatusCode": 302,
            "responseHeaders": [{"name": "Location", "value": location}],
        },
    }


async def _site_to_login(guard: SignInGuard) -> None:
    """A site's own redirect to the second sign-in host, which (no session) sends the
    tab on to its login page: the login request is the step a sign-in host named."""
    await guard.on_event(TAB, SID, _response(SITE, SITE_STEP, "S1"))
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(SITE_STEP, request_id="S2")), _HANG)
    await guard.on_event(TAB, SID, _response(SITE_STEP, LOGIN, "S3"))
    await asyncio.wait_for(guard.on_event(TAB, SID, _step(LOGIN, request_id="S4")), _HANG)


@pytest.mark.asyncio
async def test_a_login_page_a_sign_in_host_sent_the_tab_to_is_answered_back_to_the_site() -> None:
    callback = f"https://app.example.com/cb?id_token={SECRET}"
    relay = Relay()
    provider = HopProvider(callback, answer={"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    await _site_to_login(guard)
    # The site's own redirect, once the site was not signed, and the login page the
    # sign-in host sent the tab to are each a step answered back to the site.
    assert provider.steps == [SITE_STEP, LOGIN]
    assert [f["requestId"] for f in _fulfilled(relay)] == ["S2", "S4"]
    assert _fulfilled(relay)[1]["responseHeaders"][0]["value"] == callback


@pytest.mark.asyncio
async def test_a_callback_to_a_site_the_tab_never_came_through_is_refused() -> None:
    relay = Relay()
    provider = HopProvider("https://other.example.org/cb?id_token=x", answer={"ok": False})
    guard = _guard(relay, provider)
    await _site_to_login(guard)
    assert provider.steps == [SITE_STEP, LOGIN]
    assert _fulfilled(relay) == []
    assert {"requestId": "S4"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_the_chain_a_callback_may_return_to_ends_with_the_page_shown() -> None:
    relay = Relay()
    guard = _guard(relay, HopProvider())
    await guard.on_event(TAB, SID, _response(SITE, SITE_STEP, "S1"))
    before = set(guard._callback_hosts(TAB))
    assert {"app.example.com"} <= before
    shown = _step("https://next.example.org/", request_id="S9")
    shown["params"]["responseStatusCode"] = 200
    await guard.on_event(TAB, SID, shown)
    after = set(guard._callback_hosts(TAB))
    assert not after & {"app.example.com"}
    assert {"next.example.org"} <= after


def _bumping_may_act(guard: SignInGuard, *, bump: bool) -> list[int]:
    """Replace ``guard._may_act`` with one that allows the tab and, on its first call
    only, applies new settings (the generation moves) while it is awaited."""
    calls: list[int] = []

    async def may_act(_target_id: str) -> bool:
        calls.append(guard.generation)
        if bump and len(calls) == 1:
            guard.generation += 1  # a reconcile lands inside the first check
        return True

    guard._may_act = may_act  # type: ignore[method-assign]
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize("bump", [False, True])
async def test_settings_applied_during_the_first_check_void_the_steps_answer(bump: bool) -> None:
    relay, provider = Relay(), HopProvider()
    guard = _guard(relay, provider)
    guard.active = True
    calls = _bumping_may_act(guard, bump=bump)
    answered: list[bool] = []
    await asyncio.wait_for(
        sign_in_guard_hop.hop(guard, TAB, SID, "R2", STEP_URL, (IDP,), answered), _HANG
    )
    assert len(calls) == 2 and provider.steps == [STEP_URL]
    if bump:
        assert _fulfilled(relay) == []
        assert {"requestId": "R2"} in relay.methods("Fetch.continueRequest")
    else:
        assert _fulfilled(relay)[0]["responseHeaders"][0]["value"] == CALLBACK
