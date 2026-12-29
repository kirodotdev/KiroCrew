"""``browser_harness.sign_in_guard``: a provider's ``landing``, for a sign-in whose
result is a one-time value in the URL rather than a cookie.

The tab opens the landing instead of its page only when its host is the origin's or
one the tab's op asked for, it is not a sign-in host, and the caller's URL gate
passes; otherwise a sign that also wrote cookies re-opens the page, and one that
wrote none signed nothing the tab can use, so its bounce goes on. Only the tab that started a shared
sign opens it, and the audit row never carries it. Faked as in
``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    PAGE,
    SID,
    TAB,
    Provider,
    Relay,
    SlowProvider,
    _cookie,
    _guard,
    _redirect,
    _until,
)
from test_browser_sign_in_page_request import PageProvider, _fetch

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard
from kiro_crew.testing.synthetic_credentials import synth

#: The one-time value a landing carries.
TOKEN = synth(40, seed=71)
#: A landing on the origin the sign was for (``app.example.com``).
OWN = f"https://app.example.com/?id_token={TOKEN}&state={TOKEN}"
#: The host the agent opened; the page then moves itself to ``api.other.org``.
OPENED = "https://start.example.com/sn/start"


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sink: list[dict[str, Any]] = []
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: sink.append(r))
    )
    return sink


@pytest.fixture(autouse=True)
def _no_load_grace(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-open never waits for a late sign here: no test feeds one after the load."""
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


def _landing(url: str) -> dict[str, Any]:
    return {"ok": True, "cookies": [], "landing": url}


def _bounce_from(page: str) -> dict[str, Any]:
    """The main frame's answer from *page* that sends it to sign in."""
    event = _redirect()
    event["params"]["request"] = {"url": page}
    return event


async def _navigate(
    monkeypatch: pytest.MonkeyPatch,
    guard: sign_in_guard.SignInGuard,
    url: str,
    bounce: dict[str, Any],
    gate: Any = None,
) -> tuple[dict[str, Any], list[str]]:
    """Run the agent's ``navigate`` to *url*, whose page bounces with *bounce*; the
    op's result and every URL its re-opens opened."""
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, bounce)
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, to: str, *, label: str) -> dict[str, Any]:
        opened.append(to)
        return {"ok": True, "url": to, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    ctx = harness_ops.OpContext(
        helper=helper, step=lambda _s: None, url_allowed=gate or (lambda _url: True)
    )
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    return await sign_in.run_op("navigate", {"url": url}, ctx, supervisor), opened


@pytest.mark.asyncio
async def test_a_navigates_landing_on_its_origin_is_opened_and_never_audited(
    monkeypatch: pytest.MonkeyPatch, rows: Any
) -> None:
    relay, provider = Relay(), Provider(_landing(OWN))
    guard = _guard(relay, provider)
    result, opened = await _navigate(monkeypatch, guard, PAGE, _redirect())
    # The landing is opened once, in place of the page; no cookie is written.
    assert opened == [OWN] and relay.methods("Storage.setCookies") == []
    assert result["sign_in"]["outcome"] == "signed_in" and "landing" not in result["sign_in"]
    assert TOKEN not in repr(rows) and "cookies=0" in rows[0]["resources"]


@pytest.mark.asyncio
async def test_a_landing_on_a_host_the_op_asked_for_is_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The page moved itself to an API host, whose sign ends on the opened host.
    page = "https://api.other.org/prod"
    landing = f"https://start.example.com/sn/start?code={TOKEN}"
    relay, provider = Relay(tab_url=page), PageProvider(_landing(landing))
    guard = _guard(relay, provider)
    result, opened = await _navigate(monkeypatch, guard, OPENED, _bounce_from(page))
    assert opened == [landing] and result["sign_in"]["host"] == "api.other.org"


@pytest.mark.asyncio
async def test_a_landing_on_the_page_the_tab_showed_is_opened_between_ops() -> None:
    # No navigate runs: the page (start.example.com) moved itself to an API host
    # while the agent typed into it, and that sign ends back on the page it left.
    page = "https://api.other.org/prod"
    landing = f"https://start.example.com/sn/start?code={TOKEN}"
    relay, provider = Relay(tab_url=page), PageProvider(_landing(landing))
    guard = _guard(relay, provider)
    shown = {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R0",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": OPENED},
            "responseStatusCode": 200,
            "responseHeaders": [],
        },
    }
    await guard.on_event(TAB, SID, shown)
    await guard.on_event(TAB, SID, _bounce_from(page))
    assert [p["url"] for p in relay.methods("Page.navigate")] == [landing]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "landing",
    [
        f"https://other.example.org/?code={TOKEN}",  # a host the op never asked for
        f"https://signin.example.net/?code={TOKEN}",  # a sign-in host
    ],
)
async def test_a_landing_on_any_other_host_is_never_opened(
    monkeypatch: pytest.MonkeyPatch, landing: str
) -> None:
    relay, provider = Relay(), Provider(_landing(landing))
    guard = _guard(relay, provider)
    result, opened = await _navigate(monkeypatch, guard, PAGE, _redirect())
    # A sign whose only result is a landing this tab may not open signed nothing it can
    # use: the bounce goes on to the sign-in host instead.
    assert opened == [] and result["sign_in"]["outcome"] == "not_signed"


@pytest.mark.asyncio
async def test_a_landing_the_callers_gate_refuses_is_never_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider(_landing(OWN))
    guard = _guard(relay, provider)
    result, opened = await _navigate(
        monkeypatch, guard, PAGE, _redirect(), gate=lambda url: "id_token" not in url
    )
    assert opened == [] and result["sign_in"]["outcome"] == "not_signed"


@pytest.mark.asyncio
async def test_a_renewal_with_a_landing_reopens_the_tab_there_and_only_there() -> None:
    relay, provider = Relay(), PageProvider(_landing(OWN))
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())  # between ops: the page renewed itself
    assert [p["url"] for p in relay.methods("Page.navigate")] == [OWN]
    (outcome,) = guard.take(TAB)
    assert "landing" not in (sign_in_guard.told([outcome]) or {})
    relay2, other = Relay(), PageProvider(_landing(f"https://other.example.org/?code={TOKEN}"))
    guard2 = _guard(relay2, other)
    await guard2.on_event(TAB, SID, _redirect())
    assert relay2.methods("Page.navigate") == []
    assert guard2.take(TAB)[-1]["outcome"] == "not_signed"
    assert relay2.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


@pytest.mark.asyncio
async def test_a_landing_off_the_tabs_hosts_from_a_sign_that_set_cookies_reopens_the_page() -> None:
    # The site set its session and then sent the browser on to a host the tab may not
    # open: the cookies sign it in, so the page is re-opened as for any sign.
    other = f"https://other.example.org/?code={TOKEN}"
    answer = {"ok": True, "cookies": [_cookie()], "landing": other}
    relay, provider = Relay(), PageProvider(answer)
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())  # between ops: the page renewed itself
    assert [p["url"] for p in relay.methods("Page.navigate")] == [PAGE]
    (outcome,) = guard.take(TAB)
    assert outcome["outcome"] == "signed_in" and outcome.get("reason") != "nav_failed"
    assert "landing" not in outcome


@pytest.mark.asyncio
async def test_only_the_tab_that_started_a_shared_sign_opens_its_landing() -> None:
    import threading

    release = threading.Event()
    relay, provider = Relay(), SlowProvider(release, answer=_landing(OWN))
    guard = _guard(relay, provider)
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    await _until(lambda: bool(relay.methods("Storage.getCookies")))
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(frame="T2")))
    await _until(lambda: len(relay.methods("Target.getTargetInfo")) >= 2)
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), _HANG)
    opened = {sid: p["url"] for m, p, sid in relay.sent if m == "Page.navigate"}
    # The one-time value is opened once; the other tab re-opens its own page.
    assert opened == {"S1": OWN, "S2": PAGE} and len(provider.asked) == 1


@pytest.mark.asyncio
async def test_a_navigate_that_joined_another_tabs_sign_never_gets_its_landing() -> None:
    import threading

    release = threading.Event()
    relay, provider = Relay(), SlowProvider(release, answer=_landing(OWN))
    guard = _guard(relay, provider)
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))  # a renewal
    await _until(lambda: bool(relay.methods("Storage.getCookies")))
    guard.begin("T2", PAGE)  # the agent's navigate on another tab joins that sign
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(frame="T2")))
    await _until(lambda: len(relay.methods("Target.getTargetInfo")) >= 2)
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), _HANG)
    (joined,) = guard.take("T2")
    # Its navigate re-opens its own page, never the starter's one-time URL.
    assert joined["during_navigate"] is True and "landing" not in joined
    assert sign_in._landing([joined]) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("landing", ["http://app.example.com/?code=x", 7, "app.example.com/"])
async def test_a_landing_that_is_not_an_https_url_is_a_bad_shape(landing: Any) -> None:
    relay, provider = Relay(), Provider({"ok": True, "cookies": [], "landing": landing})
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())
    assert guard.take(TAB)[-1]["reason"] == "provider_bad_shape"


@pytest.mark.asyncio
async def test_a_form_post_whose_sign_names_a_landing_opens_the_landing() -> None:
    # The page's form post bounced to sign in between ops; the sign's result is in
    # its landing, which is opened by itself, and the post is never sent again.
    relay, provider = Relay(), PageProvider(_landing(OWN))
    guard = _guard(relay, provider)
    posted = _redirect()
    posted["params"]["request"] = {"url": PAGE, "method": "POST"}
    await guard.on_event(TAB, SID, posted)
    assert [p["url"] for p in relay.methods("Page.navigate")] == [OWN]
    (outcome,) = guard.take(TAB)
    assert outcome["outcome"] == "signed_in" and outcome.get("reason") != "resubmit"


@pytest.mark.asyncio
@pytest.mark.parametrize("cookies", [[], [_cookie()]])
async def test_a_landing_the_gate_refuses_by_the_time_it_opens_is_never_opened(
    cookies: list[dict[str, Any]],
) -> None:
    # The caller's gate passes the landing when the sign is judged, then narrows while
    # the guard awaits its last checks: the landing is judged again before it opens.
    judged: list[str] = []

    def gate(url: str) -> bool:
        if url == OWN:
            judged.append(url)
            return len(judged) == 1
        return True

    relay, provider = Relay(), PageProvider({"ok": True, "cookies": cookies, "landing": OWN})
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat-1", gate)
    await guard.on_event(TAB, SID, _redirect())  # between ops: the page renewed itself
    opened = [p["url"] for p in relay.methods("Page.navigate")]
    (outcome,) = guard.take(TAB)
    assert OWN not in opened and len(judged) >= 2
    if cookies:  # the cookies sign it in, so the page itself is opened instead
        assert opened == [PAGE] and "landing" not in outcome
    else:
        assert opened == [] and outcome["reason"] == "nav_failed"


@pytest.mark.asyncio
async def test_a_form_posts_landing_withdrawn_late_never_reopens_the_post_as_a_get() -> None:
    judged: list[str] = []

    def gate(url: str) -> bool:
        if url == OWN:
            judged.append(url)
            return len(judged) == 1
        return True

    answer = {"ok": True, "cookies": [_cookie()], "landing": OWN}
    relay, provider = Relay(), PageProvider(answer)
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "chat-1", gate)
    posted = _redirect()
    posted["params"]["request"] = {"url": PAGE, "method": "POST"}
    await guard.on_event(TAB, SID, posted)
    (outcome,) = guard.take(TAB)
    assert relay.methods("Page.navigate") == [] and outcome["reason"] == "resubmit"


@pytest.mark.asyncio
async def test_a_landing_longer_than_the_navigate_cap_is_refused_whole() -> None:
    assert sign_in_guard.LANDING_MAX_CHARS == harness_ops._URL_MAX
    base = "https://app.example.com/?code="
    long = base + "x" * (sign_in_guard.LANDING_MAX_CHARS - len(base) + 1)
    relay, provider = Relay(), Provider({"ok": True, "cookies": [], "landing": long})
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())
    assert guard.take(TAB)[-1]["reason"] == "provider_bad_shape"
    assert relay.methods("Page.navigate") == []


@pytest.mark.asyncio
async def test_a_page_requests_sign_never_opens_a_landing() -> None:
    relay, provider = Relay(), PageProvider(_landing("https://api.example.com/?code=x"))
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch("https://api.example.com"))
    assert relay.methods("Page.navigate") == []
    assert guard.take(TAB)[-1]["reason"] == "other"
