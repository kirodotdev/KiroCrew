"""``browser_harness.sign_in_guard``: the fallback to the browser's own sign-in
session, and the page a failed sign-in shows.

A request to a sign-in host goes on. A main-frame bounce goes to the background
signer first; when it cannot sign the site, the page is opened once more and its
bounces go on for the renew window, so the browser signs in with its own session and
shows what the sign-in host answers. When this machine's own session is not usable,
the tab shows a static page naming the site and why, once per window. Faked as in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import IDP, PAGE, SID, TAB, Provider, Relay, _guard, _redirect

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard


@pytest.fixture(autouse=True)
def _no_load_grace(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A re-open never waits for a late sign here: no test feeds one after the load."""
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


def _sign_in_page(status: int = 200) -> dict[str, Any]:
    """The sign-in host's own page (not a redirect) answering the tab's document."""
    return {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R3",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": f"https://{IDP}/login?next=x"},
            "responseStatusCode": status,
            "responseHeaders": [],
        },
    }


def _navigated(relay: Relay) -> list[str]:
    return [p["url"] for p in relay.methods("Page.navigate")]


def _pages(relay: Relay) -> list[str]:
    """The failure pages written into a tab: an empty tab, then the guard's own text."""
    return [p["html"] for p in relay.methods("Page.setDocumentContent")]


@pytest.mark.asyncio
async def test_a_site_the_signer_refuses_goes_on_with_the_browsers_own_session() -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    await guard.on_event(TAB, SID, _redirect())
    # Opened once more; its next bounce goes on to the sign-in host as it is.
    assert _navigated(relay) == [PAGE] and len(relay.methods("Fetch.failRequest")) == 1
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1 and relay.methods("Fetch.continueRequest") == [
        {"requestId": "R1"}
    ]
    assert "native" not in (sign_in_guard.told(guard.take(TAB)) or {})


@pytest.mark.asyncio
async def test_a_navigate_whose_sign_is_refused_re_runs_once_on_the_browsers_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _redirect())
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        await guard.on_event(TAB, SID, _redirect())  # the re-open bounces again
        return {"ok": True, "url": url, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)
    # One re-open, and its bounce went on instead of asking the signer again.
    assert opened == [PAGE] and len(provider.asked) == 1 and result["ok"] is True
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


@pytest.mark.asyncio
async def test_a_signed_navigate_whose_re_open_bounces_again_re_runs_on_the_browsers_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The sign succeeds, but its re-open bounces to the same sign-in inside the window:
    # that bounce is left to the browser's own session, and the navigate runs once more.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _redirect())
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        if len(opened) == 1:
            await guard.on_event(TAB, SID, _redirect())  # the first re-open bounces
        return {"ok": True, "url": url, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)
    assert opened == [PAGE, PAGE] and len(provider.asked) == 1 and result["ok"] is True


@pytest.mark.asyncio
async def test_a_reopen_sent_back_to_sign_in_inside_the_window_still_falls_back() -> None:
    # A renewal signs and re-opens the page; the site sends that re-open back to sign
    # in inside the window (``still_redirected``). It answers the guard's own re-open,
    # yet it is a native outcome: the page is opened once more and its next bounce
    # goes on to the sign-in host with the browser's own session.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    await guard.on_event(TAB, SID, _redirect())
    assert _navigated(relay) == [PAGE] and TAB in guard._reopening
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1 and _navigated(relay) == [PAGE, PAGE]
    assert guard.take(TAB)[-1]["reason"] == "still_redirected"
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1 and relay.methods("Fetch.continueRequest") == [
        {"requestId": "R1"}
    ]


@pytest.mark.asyncio
async def test_a_new_fallback_drops_the_fallbacks_whose_window_ended() -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    stale = time.monotonic() - sign_in_guard.RENEW_WINDOW_S - 1
    guard._native = {(TAB, f"old{i}.example.org"): stale for i in range(50)}
    await guard.on_event(TAB, SID, _redirect())
    assert list(guard._native) == [(TAB, "app.example.com")]


@pytest.mark.asyncio
async def test_a_refused_form_post_keeps_the_refusal_and_is_never_told_signed_in() -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    posted = _redirect()
    posted["params"]["request"] = {"url": PAGE, "method": "POST"}
    await guard.on_event(TAB, SID, posted)
    # Not opened again (a GET would drop the post), and the agent hears the refusal.
    assert _navigated(relay) == []
    told = sign_in_guard.told(guard.take(TAB)) or {}
    assert told.get("outcome") == "not_signed" and told.get("reason") == "refused"
    assert told.get("note") == sign_in_guard.REASON_TEXT["refused"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["not_signed_in", "device_check_failed", "signer_missing"])
async def test_an_unusable_host_session_shows_the_failure_page_once(reason: str) -> None:
    message = "the sign-in session expired, sign in again on this machine"
    relay = Relay()
    guard = _guard(relay, Provider({"ok": False, "reason": reason, "message": message}))
    # The caller's own URL gate, which refuses anything but an https site.
    guard.note_caller(TAB, "dashboard:chat-1", lambda url: url.startswith("https://"))
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())
    await guard.on_event(TAB, SID, _redirect())
    # One page, naming the site and what to do; never a loop of sign-in pages. It is
    # the guard's own text in an empty tab, so no site URL gate judges it.
    assert _navigated(relay) == ["about:blank"]
    (page,) = _pages(relay)
    assert page == sign_in_guard.failure_page("app.example.com", message)
    block = sign_in_guard.told(guard.take(TAB))
    assert block is not None and block["reason"] == reason and block["note"] == message


@pytest.mark.asyncio
async def test_a_native_path_shows_what_the_sign_in_host_answers() -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())  # the signer refuses: native from now on
    await guard.on_event(TAB, SID, _redirect())  # goes on to the sign-in host
    await guard.on_event(TAB, SID, _sign_in_page())  # whose page (a form, a login) shows
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}, {"requestId": "R3"}]
    assert _pages(relay) == [] and len(provider.asked) == 1


@pytest.mark.asyncio
async def test_a_refusal_for_one_site_leaves_another_site_to_the_signer() -> None:
    relay, provider = Relay(), Provider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())  # app.example.com: refused, native
    provider.answer = {"ok": True, "cookies": [{"name": "t", "value": "v"}]}
    other = "https://other.example.com/x"
    guard.begin(TAB, other)
    bounce = _redirect()
    bounce["params"]["request"] = {"url": other}
    await guard.on_event(TAB, SID, bounce)  # another site on the same tab
    assert len(provider.asked) == 2 and provider.asked[1][1] == "https://other.example.com"


@pytest.mark.asyncio
async def test_the_agents_own_navigate_to_a_sign_in_host_goes_on() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, f"https://{IDP}/")
    request = {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R4",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": f"https://{IDP}/"},
        },
    }
    await guard.on_event(TAB, SID, request)
    # Then its own page answers: shown as it is.
    await guard.on_event(TAB, SID, _sign_in_page())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R4"}, {"requestId": "R3"}]
    assert provider.asked == [] and relay.methods("Fetch.failRequest") == []
    assert _navigated(relay) == [] and guard.take(TAB) == []


def _bounce_from_sign_in_host(to: str) -> dict[str, Any]:
    """A sign-in host's own page answering with a redirect to *to*."""
    event = _redirect(to)
    event["params"]["request"] = {"url": f"https://{IDP}/login"}
    return event


@pytest.mark.asyncio
async def test_a_bounce_from_a_sign_in_hosts_own_page_goes_on_after_the_op_ended() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, f"https://{IDP}/")
    guard.end(TAB)  # a later click or form post on the sign-in page
    await guard.on_event(TAB, SID, _bounce_from_sign_in_host(f"https://{IDP}/next"))
    # A script move from a page a sign-in host showed goes on too.
    await guard.on_event(TAB, SID, _sign_in_page())
    move = {
        "method": "Fetch.requestPaused",
        "params": {
            "requestId": "R5",
            "frameId": TAB,
            "resourceType": "Document",
            "request": {"url": f"https://{IDP}/step2"},
        },
    }
    await guard.on_event(TAB, SID, move)
    assert provider.asked == [] and relay.methods("Fetch.failRequest") == []
    assert relay.methods("Fetch.continueRequest") == [
        {"requestId": "R1"},
        {"requestId": "R3"},
        {"requestId": "R5"},
    ]


@pytest.mark.asyncio
async def test_a_failure_page_never_replaces_a_page_a_newer_op_opened() -> None:
    import asyncio
    import threading

    from test_browser_sign_in_guard import _HANG, SlowProvider, _until

    release = threading.Event()
    answer = {"ok": False, "reason": "not_signed_in"}
    relay, provider = Relay(), SlowProvider(release, answer=answer)
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # a renewal between ops
    renewal = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    await _until(lambda: bool(relay.methods("Storage.getCookies")))
    guard.note_caller(TAB, "dashboard:chat-1")  # the agent moves the tab on meanwhile
    release.set()
    await asyncio.wait_for(renewal, _HANG)
    assert _navigated(relay) == [] and _pages(relay) == []
    assert guard.take(TAB)[-1]["reason"] == "not_signed_in"


@pytest.mark.asyncio
async def test_a_sign_in_page_the_agent_opened_itself_is_shown_as_it_is() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _sign_in_page())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R3"}]
    assert _navigated(relay) == [] and provider.asked == []


@pytest.mark.asyncio
async def test_an_expired_site_cookie_is_signed_again_by_the_background_signer() -> None:
    # The site's own session ran out and it bounced: the signer signs it, as before.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard._signed[("C1", "app.example.com")] = 0.0  # signed long ago
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1 and _navigated(relay) == [PAGE]
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_an_expired_browser_copy_with_a_fresh_host_session_is_signed_and_reopened() -> None:
    # The browser's own copy of the session ran out: the bounce goes to the signer,
    # which signs from this machine's live session, and the page opens once more.
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1 and relay.methods("Fetch.continueRequest") == []
    assert guard.take(TAB)[-1]["during_navigate"] is True


def test_the_failure_page_escapes_what_it_names() -> None:
    page = sign_in_guard.failure_page("a<b>.example.com", 'run "x" & <y>')
    assert "<b>" not in page and "a&lt;b&gt;.example.com" in page
    assert "&quot;x&quot; &amp; &lt;y&gt;" in page and "<script" not in page
