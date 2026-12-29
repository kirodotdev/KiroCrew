"""``sign_in_hop.FETCH_METHOD``: an edition answers a page's own ``fetch`` or XHR
``GET`` to a sign-in host, which the browser's own session would have answered.
Faked as in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import _HANG, IDP, SECRET, SID, TAB, Provider, Relay

from kiro_crew.browser_harness import sign_in_guard, sign_in_guard_hop
from kiro_crew.browser_harness.sign_in_guard import SignInGuard

PAGE = "app.example.com"
ORIGIN = f"https://{PAGE}"
TOKEN_URL = f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2F{PAGE}&nonce=n1"


class FetchProvider(Provider):
    """A provider that answers a page's own request; records what it was asked."""

    def __init__(self, body: Any = SECRET, **kw: Any) -> None:
        super().__init__(**kw)
        self.body = body
        self.fetched: list[tuple[str, str]] = []

    def page_request_origin(self, url: str) -> str:
        return ORIGIN

    def sign_in_fetch(self, url: str, origin: str) -> Any:
        self.fetched.append((url, origin))
        return self.body


def _guard(relay: Relay, provider: Any, *, held: bool = False) -> SignInGuard:
    guard = SignInGuard(relay, provider, (IDP,), ("example.com",), ("example.com",))
    guard.held = lambda _t: held
    guard.note_caller(TAB, "dashboard:chat-1")
    guard._shown_host[TAB] = PAGE
    return guard


def _xhr(
    origin: str = ORIGIN, *, request_id: str = "X1", method: str = "GET", url: str = TOKEN_URL
) -> dict[str, Any]:
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "XHR",
            "request": {"url": url, "method": method, "headers": {"Origin": origin}},
        },
    }


@pytest.mark.asyncio
async def test_the_pages_own_request_is_answered_with_the_providers_body() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [(TOKEN_URL, ORIGIN)]
    [answer] = relay.methods("Fetch.fulfillRequest")
    assert answer["responseCode"] == 200
    assert base64.b64decode(answer["body"]).decode() == SECRET
    headers = {h["name"]: h["value"] for h in answer["responseHeaders"]}
    assert headers["Access-Control-Allow-Origin"] == ORIGIN
    assert relay.methods("Fetch.continueRequest") == []


@pytest.mark.asyncio
async def test_a_request_from_another_origin_than_the_page_shown_is_never_asked() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr("https://evil.example.org")), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_no_answer_lets_the_request_go_on_as_before() -> None:
    relay, provider = Relay(), FetchProvider(body=None)
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
async def test_a_body_with_a_space_or_control_character_is_refused() -> None:
    relay, provider = Relay(), FetchProvider(body="a b\n")
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_held_tab_and_a_post_are_never_asked() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    held = _guard(relay, provider, held=True)
    await asyncio.wait_for(held.on_event(TAB, SID, _xhr()), _HANG)
    posted = _guard(relay, provider)
    await asyncio.wait_for(posted.on_event(TAB, SID, _xhr(method="POST", request_id="X2")), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_no_more_than_the_cap_are_answered_in_the_window() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    for n in range(sign_in_guard_hop.FETCHES_MAX + 1):
        await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id=f"X{n}")), _HANG)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_MAX


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2Fother.example.com&nonce=n1",
        f"https://{IDP}/SSO?nonce=n1",
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2F{PAGE}&redirect_uri=https%3A%2F%2Fx.example.com",
        f"https://{IDP}/SSO?redirect_uri=http%3A%2F%2F{PAGE}",
        f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2Fu%40{PAGE}",
    ],
    ids=["another-host", "none", "two", "http", "user-name"],
)
async def test_a_result_not_issued_to_the_page_itself_is_never_asked(url: str) -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(url=url)), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_url_gate_that_closes_while_the_provider_answers_wins() -> None:
    relay = Relay()
    relay.tab_url = f"{ORIGIN}/x"
    allowed = [True]

    class Closing(FetchProvider):
        def sign_in_fetch(self, url: str, origin: str) -> Any:
            allowed[0] = False
            return super().sign_in_fetch(url, origin)

    provider = Closing()
    guard = _guard(relay, provider)
    guard._gates[TAB] = lambda _url: allowed[0]
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [(TOKEN_URL, ORIGIN)]
    assert relay.methods("Fetch.fulfillRequest") == []


@pytest.mark.asyncio
async def test_a_check_that_raises_lets_the_request_go_on() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)

    async def raising(_target_id: str) -> bool:
        raise RuntimeError("the ceiling could not be read")

    guard._may_act = raising  # type: ignore[method-assign]
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr()), _HANG)
    assert provider.fetched == [] and relay.methods("Fetch.fulfillRequest") == []
    assert {"requestId": "X1"} in relay.methods("Fetch.continueRequest")


@pytest.mark.asyncio
@pytest.mark.parametrize("bump", [False, True])
async def test_settings_applied_during_the_first_check_void_the_pages_answer(bump: bool) -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    guard.active = True
    calls: list[int] = []

    async def may_act(_target_id: str) -> bool:
        calls.append(guard.generation)
        if bump and len(calls) == 1:
            guard.generation += 1  # a reconcile lands inside the first check
        return True

    guard._may_act = may_act  # type: ignore[method-assign]
    answered: list[bool] = []
    await asyncio.wait_for(
        sign_in_guard_hop.answer_page(guard, TAB, SID, "X1", TOKEN_URL, ORIGIN, answered),
        _HANG,
    )
    assert len(calls) == 2 and provider.fetched == [(TOKEN_URL, ORIGIN)]
    assert len(relay.methods("Fetch.fulfillRequest")) == (0 if bump else 1)


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The SEL rows the guard writes, caught in memory."""
    sink: list[dict[str, Any]] = []
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: sink.append(r))
    )
    return sink


def _rate_capped(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if "reason=rate_cap" in r["resources"]]


def _page_lands(request_id: str) -> dict[str, Any]:
    """The tab's main frame shows a page again: a document answered without a redirect."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": f"{ORIGIN}/x", "method": "GET"},
            "responseStatusCode": 200,
        },
    }


async def _fill_the_fetch_cap(guard: SignInGuard) -> None:
    """One more of the page's own requests than the cap answers."""
    for n in range(sign_in_guard_hop.FETCHES_MAX + 1):
        await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id=f"X{n}")), _HANG)


@pytest.mark.asyncio
async def test_a_new_page_load_starts_the_fetch_cap_again() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await _fill_the_fetch_cap(guard)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_MAX
    await guard.on_event(TAB, SID, _page_lands("D1"))
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id="Y1")), _HANG)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_MAX + 1


@pytest.mark.asyncio
async def test_a_page_that_reloads_itself_is_not_signed_without_bound() -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    for load in range(sign_in_guard_hop.HOPS_MAX + 1):
        await guard.on_event(TAB, SID, _page_lands(f"D{load}"))
        await _fill_the_fetch_cap(guard)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_WINDOW_MAX
    assert sign_in_guard_hop.FETCHES_WINDOW_MAX == (
        sign_in_guard_hop.FETCHES_MAX * sign_in_guard_hop.HOPS_MAX
    )


@pytest.mark.asyncio
async def test_a_fetch_cap_hit_writes_one_rate_cap_row_a_window(
    rows: list[dict[str, Any]],
) -> None:
    relay, provider = Relay(), FetchProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await _fill_the_fetch_cap(guard)
    await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id="Z1")), _HANG)
    capped_rows = _rate_capped(rows)
    assert len(capped_rows) == 1, capped_rows
    row = capped_rows[0]
    assert row["outcome"] == sign_in_guard.OUTCOME_NOT_SIGNED
    assert f"host={PAGE}" in row["resources"] and "via=hop_fetch" in row["resources"]
    capped = [o for o in guard.take(TAB) if o.get("reason") == "rate_cap"]
    assert len(capped) == 1 and capped[0]["outcome"] == sign_in_guard.OUTCOME_NOT_SIGNED


class FetchHopProvider(FetchProvider):
    """Answers a page's own requests and the sign-in step, but signs no site."""

    def __init__(self) -> None:
        super().__init__(answer={"ok": False, "reason": "refused"})
        self.steps: list[str] = []

    def sign_in_hop(self, hop_url: str) -> Any:
        self.steps.append(hop_url)
        return f"{ORIGIN}/cb?id_token={SECRET}"


LOGIN_URL = f"https://{IDP}/login?next=%2FSSO%2Fredirect"


def _login_move(request_id: str) -> dict[str, Any]:
    """The page's script sends the tab to the sign-in host's login page."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": request_id,
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": LOGIN_URL, "method": "GET"},
        },
    }


def _callback_lands(request_id: str) -> dict[str, Any]:
    """The step's callback loads the page again: a document answered without a redirect."""
    event = _page_lands(request_id)
    event["params"]["request"]["url"] = f"{ORIGIN}/cb"
    return event


@pytest.mark.asyncio
async def test_a_load_past_the_fetch_cap_is_signed_on_the_reload_its_sign_in_step_makes(
    rows: list[dict[str, Any]],
) -> None:
    relay, provider = Relay(), FetchHopProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    await _fill_the_fetch_cap(guard)  # 13 on one load: the 13th goes on unsigned
    await asyncio.wait_for(guard.on_event(TAB, SID, _login_move("L1")), _HANG)
    assert provider.steps == [LOGIN_URL]
    assert [f["requestId"] for f in relay.methods("Fetch.fulfillRequest")][-1] == "L1"
    await guard.on_event(TAB, SID, _callback_lands("D1"))
    for n in range(5):
        await asyncio.wait_for(guard.on_event(TAB, SID, _xhr(request_id=f"Y{n}")), _HANG)
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_MAX + 5
    answered = {f["requestId"] for f in relay.methods("Fetch.fulfillRequest")}
    assert {f"Y{n}" for n in range(5)} <= answered
    assert [r["resources"].rsplit(" ", 1)[-1] for r in _rate_capped(rows)] == ["via=hop_fetch"]


@pytest.mark.asyncio
async def test_a_page_past_the_fetch_cap_on_every_load_ends_on_the_sign_in_page(
    rows: list[dict[str, Any]],
) -> None:
    relay, provider = Relay(), FetchHopProvider()
    relay.tab_url = f"{ORIGIN}/x"
    guard = _guard(relay, provider)
    for n in range(sign_in_guard_hop.HOPS_MAX + 1):
        await _fill_the_fetch_cap(guard)  # FETCHES_MAX + 1 on this load, the reload included
        await asyncio.wait_for(guard.on_event(TAB, SID, _login_move(f"L{n}")), _HANG)
        await guard.on_event(TAB, SID, _callback_lands(f"D{n}"))
    last = f"L{sign_in_guard_hop.HOPS_MAX}"
    assert len(provider.steps) == sign_in_guard_hop.HOPS_MAX
    assert len(provider.fetched) == sign_in_guard_hop.FETCHES_WINDOW_MAX
    assert last not in {f["requestId"] for f in relay.methods("Fetch.fulfillRequest")}
    assert {"requestId": last} in relay.methods("Fetch.continueRequest")
    assert sorted(r["resources"].rsplit(" ", 1)[-1] for r in _rate_capped(rows)) == [
        "via=hop",
        "via=hop_fetch",
    ]


def _xhr_on(tab: str, page: str, request_id: str) -> dict[str, Any]:
    """A page request from *page* on *tab*, asking for a result issued to *page*."""
    url = f"https://{IDP}/SSO?redirect_uri=https%3A%2F%2F{page}&nonce=n1"
    event = _xhr(f"https://{page}", request_id=request_id, url=url)
    event["params"]["frameId"] = tab
    return event


@pytest.mark.asyncio
async def test_a_rate_cap_row_is_kept_per_tab_and_site_and_written_again_a_window_later(
    rows: list[dict[str, Any]],
) -> None:
    relay, provider = Relay(), FetchProvider()
    guard = _guard(relay, provider)
    other = "app2.example.com"
    guard.note_caller("T2", "dashboard:chat-1")
    guard._shown_host["T2"] = PAGE

    async def overflow(tab: str, page: str, tag: str) -> None:
        guard._shown_host[tab] = page
        guard._fetch_times.pop(tab, None)  # a new load on that tab
        for n in range(sign_in_guard_hop.FETCHES_MAX + 1):
            await asyncio.wait_for(guard.on_event(tab, SID, _xhr_on(tab, page, f"{tag}{n}")), _HANG)

    await overflow(TAB, PAGE, "A")
    await overflow(TAB, other, "B")  # another site in the same tab, inside the window
    await overflow("T2", PAGE, "C")  # another tab
    hosts = [(r["resources"].split(" ")[1]) for r in _rate_capped(rows)]
    assert hosts == [f"host={PAGE}", f"host={other}", f"host={PAGE}"]
    # The window passes: the same tab and site write their row again.
    guard._capped_at = {k: t - sign_in_guard.RETRY_WINDOW_S for k, t in guard._capped_at.items()}
    await overflow(TAB, PAGE, "D")
    assert len(_rate_capped(rows)) == 4
    # Keys past the window are dropped, not kept for the life of the guard.
    assert list(guard._capped_at) == [(TAB, "hop_fetch", PAGE)]
