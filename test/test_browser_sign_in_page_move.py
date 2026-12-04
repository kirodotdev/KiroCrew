"""``browser_harness.sign_in_guard``: a page that moves itself to a listed host, and
the one re-open a page request's sign gets during the agent's ``navigate``.

A tab's main frame that reaches a host the agent did not ask for (a script, a meta
refresh, a link) and is sent to sign in there is signed for that host when the
provider has ``page_request_origin``, with no sign-in URL, and only when the host
passes every check a sign makes. Faked as in ``test_browser_sign_in_guard``: no
browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    IDP,
    PAGE,
    SECRET,
    SID,
    SIGN_IN_URL,
    TAB,
    Provider,
    Relay,
    _guard,
    _redirect,
    _request,
)
from test_browser_sign_in_page_request import PageProvider, _fetch

from kiro_crew.browser_harness import credentials
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard

#: The shipped grace, read before any fixture zeroes it.
_LOAD_GRACE_S = sign_in.LOAD_GRACE_S
#: The host the agent opened; the page then moves itself to ``app.example.com``.
OPENED = "https://start.example.com/"


def _bounce_from(page: str) -> dict[str, Any]:
    """The main frame's answer from *page* that sends it to sign in."""
    event = _redirect()
    event["params"]["request"] = {"url": page}
    return event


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
    """A re-open waits for no late sign unless a test feeds one (``_grace``)."""
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


@pytest.mark.asyncio
async def test_a_page_that_moved_itself_to_a_listed_host_signs_that_host(rows: Any) -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)  # a fresh context: app.example.com never signed
    await guard.on_event(TAB, SID, _redirect())
    ((target, origin, url, _site),) = provider.asked
    # app.example.com's own HTTP 302 named the sign-in URL: the provider starts there.
    assert (target.reason, origin, url) == ("navigate", "https://app.example.com", SIGN_IN_URL)
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://app.example.com" and "domain" not in cookie
    block = sign_in_guard.told(guard.take(TAB))
    assert block == {
        "outcome": "signed_in",
        "provider": "Test sign-in",
        "host": "app.example.com",
        "reason": None,
        "via": "page_move",
    }
    (row,) = rows
    assert "via=page_move" in row["resources"] and SECRET not in repr(rows)


@pytest.mark.asyncio
async def test_a_script_that_sent_the_page_to_sign_in_signs_the_page_it_is_on() -> None:
    relay, provider = Relay(tab_url="https://app.example.com/home"), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _request(SIGN_IN_URL, "Document"))
    ((target, origin, url, _site),) = provider.asked
    # The page built that URL: it is never handed on, the sign starts at the origin.
    assert (target.reason, origin, url) == ("page_request", "https://app.example.com", "")
    assert target.start_url == "https://app.example.com/home"
    assert all(SIGN_IN_URL not in repr(asked) for asked in provider.asked)


@pytest.mark.asyncio
async def test_without_page_request_origin_a_moved_page_stays_refused() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _redirect())
    assert provider.asked == []
    block = sign_in_guard.told(guard.take(TAB))
    assert block is not None and block["reason"] == "origin_not_requested"
    assert "open that site yourself" in block["note"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page",
    [
        "https://d111111abcdef8.cloudfront.net/x",  # a customer's own domain
        "https://bucket.s3.amazonaws.com/x",
        "https://app.other.org/x",
    ],
)
async def test_a_page_that_moved_to_any_host_that_bounces_to_sign_in_signs_it(page: str) -> None:
    # No domain list: the provider, starting at the origin, decides.
    relay, provider = Relay(tab_url=page), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _bounce_from(page))
    ((target, origin, url, _site),) = provider.asked
    host = sign_in_guard.host_of(page)
    # A host off the lists built its own 302: the provider starts at its origin instead.
    assert (target.reason, origin, url) == ("page_request", f"https://{host}", "")
    # It starts at the page the host sent to sign in, not at the host's root.
    assert target.start_url == f"https://{host}/x"
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_an_unlisted_hosts_own_302_to_sign_in_is_never_handed_on() -> None:
    # The agent opened this host itself; its server wrote the sign-in URL.
    page = "https://app.other.org/x"
    relay, provider = Relay(tab_url=page), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, page)
    await guard.on_event(TAB, SID, _bounce_from(page))
    ((target, origin, url, _site),) = provider.asked
    assert (target.reason, origin, url) == ("page_request", "https://app.other.org", "")
    assert all(SIGN_IN_URL not in repr(asked) for asked in provider.asked)
    # A provider that cannot start at an origin signs no such host at all.
    relay2, plain = Relay(tab_url=page), Provider()
    guard2 = _guard(relay2, plain)
    guard2.begin(TAB, page)
    await guard2.on_event(TAB, SID, _bounce_from(page))
    assert plain.asked == [] and relay2.methods("Storage.setCookies") == []
    assert guard2.take(TAB)[-1]["reason"] == "origin_not_requested"
    # A listed host's own 302 is still handed on as it is.
    relay3, listed = Relay(), PageProvider()
    guard3 = _guard(relay3, listed)
    guard3.begin(TAB, PAGE)
    await guard3.on_event(TAB, SID, _redirect())
    ((target3, _o, url3, _s),) = listed.asked
    assert (url3, target3.start_url) == (SIGN_IN_URL, "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page",
    [
        "http://app.example.com/x",  # not https
        "https://signin.example.net/x",  # a sign-in host
    ],
)
async def test_a_page_that_moved_to_plain_http_or_a_sign_in_host_is_never_signed(
    page: str,
) -> None:
    relay, provider = Relay(tab_url=page), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _bounce_from(page))
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["outcome"] == "not_signed"


@pytest.mark.asyncio
async def test_a_navigates_script_bounce_never_hands_the_page_built_url_on() -> None:
    # The host the agent opened, whose script went to the sign-in host itself.
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _request(SIGN_IN_URL, "Document"))
    ((target, origin, url, _site),) = provider.asked
    assert (target.reason, origin, url) == ("page_request", "https://app.example.com", "")
    # A provider that cannot start at an origin still gets the URL, as before.
    relay2, plain = Relay(), Provider()
    guard2 = _guard(relay2, plain)
    guard2.begin(TAB, PAGE)
    await guard2.on_event(TAB, SID, _request(SIGN_IN_URL, "Document"))
    ((_t, _o, url2, _s),) = plain.asked
    assert url2 == SIGN_IN_URL


@pytest.mark.asyncio
async def test_the_sign_in_host_itself_is_never_reached() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _redirect())
    await guard.on_event(TAB, SID, _request(f"https://{IDP}/pixel.png", "Image"))
    # Every request to the sign-in host was failed, none continued.
    assert relay.methods("Fetch.continueRequest") == []
    assert len(relay.methods("Fetch.failRequest")) == 2


@pytest.mark.asyncio
async def test_a_frame_that_moved_itself_signs_nothing() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _redirect(frame="F1"))
    assert provider.asked == []


@pytest.mark.asyncio
async def test_a_moved_page_the_callers_url_gate_refuses_is_not_signed() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.note_caller(TAB, "dashboard:chat-1", lambda url: url.startswith(OPENED))
    guard.begin(TAB, OPENED)
    await guard.on_event(TAB, SID, _redirect())
    assert provider.asked == []


# --- the re-opens after a sign during the agent's navigate ------------------------


def _wired(
    monkeypatch: pytest.MonkeyPatch,
    guard: sign_in_guard.SignInGuard,
    during_op: list[Any],
    during_reopens: list[list[Any]],
) -> list[str]:
    """``sign_in.run_op``'s collaborators: the op, and re-open N, feed *guard* the
    events (or run the steps) listed for them; a re-open past the list feeds none."""
    opened: list[str] = []

    async def feed(steps: list[Any]) -> None:
        for step in steps:
            if callable(step):
                step()
            else:
                await guard.on_event(TAB, SID, step)

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await feed(during_op)
        return {"ok": True, "url": PAGE}

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        n = len(opened) - 1
        steps = during_reopens[n] if n < len(during_reopens) else []
        await feed(steps)
        if any(
            isinstance(s, dict) and s["params"].get("resourceType") == "Document" for s in steps
        ):
            # The guard failed this load's bounce to the sign-in host, as a real one does.
            return {"ok": False, "code": "nav_error", "error": "aborted"}
        return {"ok": True, "url": url, "title": "App"}

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    return opened


async def _navigate(guard: sign_in_guard.SignInGuard, url: str = PAGE) -> dict[str, Any]:
    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    return await sign_in.run_op("navigate", {"url": url}, ctx, supervisor)


@pytest.mark.asyncio
async def test_a_sign_then_a_page_move_sign_reopens_twice_and_the_page_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The opened host signs; its page then moves itself to app.example.com, which signs
    # during the first re-open; the second re-open loads with nothing left to sign.
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_bounce_from(OPENED + "x")], [[_bounce_from(PAGE)]])
    result = await _navigate(guard, OPENED)
    assert opened == [OPENED, OPENED]
    assert [o for _t, o, _u, _s in provider.asked] == [
        "https://start.example.com",
        "https://app.example.com",
    ]
    assert result["ok"] is True
    assert result["sign_in"]["host"] == "app.example.com" and result["sign_in"]["reason"] is None


@pytest.mark.asyncio
async def test_a_page_request_signed_during_the_navigate_reopens_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_fetch("https://api.example.com")], [])
    result = await _navigate(guard)
    assert opened == [PAGE]
    assert result["ok"] is True and result["sign_in"]["host"] == "api.example.com"
    # The guard itself re-opened nothing; the page's requests stay failed.
    assert relay.methods("Page.navigate") == []


@pytest.mark.asyncio
async def test_the_same_host_signing_again_during_a_reopen_does_not_reopen_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)

    def forget() -> None:  # lets the same host sign again during the re-open
        guard._page_asked.clear()
        guard._signed.clear()

    api = "https://api.example.com"
    opened = _wired(monkeypatch, guard, [_fetch(api)], [[forget, _fetch(api)]])
    result = await _navigate(guard)
    assert opened == [PAGE]
    assert [o for _t, o, _u, _s in provider.asked] == [api, api]
    assert result["sign_in"]["reason"] == "nav_failed"


@pytest.mark.asyncio
async def test_a_chain_of_four_new_hosts_reopens_at_most_three_times(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="kiro_crew.browser_harness.sign_in")
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    hosts = [f"https://api{n}.example.com" for n in range(1, 5)]
    opened = _wired(monkeypatch, guard, [_fetch(hosts[0])], [[_fetch(h)] for h in hosts[1:]])
    result = await _navigate(guard)
    assert sign_in.REOPENS_MAX == 3 and opened == [PAGE] * 3
    assert [o for _t, o, _u, _s in provider.asked] == hosts
    # The fourth host signed during the last re-open: the agent is told it signed after
    # the cap, and one gateway line names it.
    block = result["sign_in"]
    assert (block["host"], block["reason"]) == ("api4.example.com", "reopen_cap")
    assert block["note"] == sign_in_guard.REASON_TEXT["reopen_cap"]
    lines = [r.getMessage() for r in caplog.records if "re-open cap" in r.getMessage()]
    assert lines == ["browser sign-in: re-open cap 3 reached; api4.example.com signed after it"]


@pytest.mark.asyncio
async def test_a_page_request_that_did_not_sign_reopens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), PageProvider({"ok": False, "reason": "refused"})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_fetch("https://api.example.com")], [])
    result = await _navigate(guard)
    assert opened == [] and result["sign_in"]["reason"] == "refused"


@pytest.mark.asyncio
async def test_a_page_request_signed_between_ops_reopens_nothing() -> None:
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _fetch("https://api.example.com"))
    (outcome,) = guard.take(TAB)
    assert outcome["outcome"] == "signed_in" and "during_navigate" not in outcome


def _grace(
    monkeypatch: pytest.MonkeyPatch,
    guard: sign_in_guard.SignInGuard,
    late: dict[str, Any],
    *,
    inside: bool,
) -> None:
    """The re-opened page's own request arrives while ``sign_in`` waits for late signs
    (*inside* the grace, 2 s into its 3 s), or only after that wait has ended (4 s in).
    No clock: the wait itself is where the request is fed, or not."""
    monkeypatch.setattr(sign_in, "LOAD_GRACE_S", _LOAD_GRACE_S)  # flake-ok: the shipped grace
    original = guard.next_sign
    calls = 0

    async def next_sign(target_id: str, after: int, timeout: float) -> bool:
        nonlocal calls
        calls += 1
        assert 0 < timeout <= _LOAD_GRACE_S  # inside the grace, so inside SIGN_IN_WORST_S
        if calls == 1 and inside:
            await guard.on_event(TAB, SID, late)
            return await original(target_id, after, timeout)
        return False  # the grace ran out with nothing more

    monkeypatch.setattr(guard, "next_sign", next_sign)


@pytest.mark.asyncio
@pytest.mark.parametrize(("inside", "reopens"), [(True, 2), (False, 1)], ids=["2s", "4s"])
async def test_an_api_sign_within_the_grace_after_a_reopen_reopens_again(
    monkeypatch: pytest.MonkeyPatch, inside: bool, reopens: int
) -> None:
    # The opened host signs; its re-open loads and the page then asks its API host once.
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_bounce_from(OPENED + "x")], [])
    _grace(monkeypatch, guard, _fetch("https://api.example.com"), inside=inside)
    result = await _navigate(guard, OPENED)
    assert opened == [OPENED] * reopens
    asked = [o for _t, o, _u, _s in provider.asked]
    assert asked == ["https://start.example.com", "https://api.example.com"][:reopens]
    assert result["ok"] is True


class _RacingGuard:
    """The guard surface ``sign_in._reopen`` reads, where the re-opened page starts its
    API sign while the first settle is still waiting on an earlier one."""

    def __init__(self) -> None:
        self.started = 0
        self.settles = 0

    def restart_chain(self, _target: str) -> None:
        return None

    def signs_started(self, _target: str) -> int:
        return self.started

    async def next_sign(self, _target: str, after: int, _timeout: float) -> bool:
        return self.started > after

    async def settle(self, _target: str, _timeout: float | None = None) -> None:
        self.settles += 1
        if self.settles == 1:
            self.started += 1  # the API sign starts while this settle waits

    def take(self, _target: str) -> list[dict[str, Any]]:
        if self.settles == 2:  # only a settle that waited for it sees it land
            return [{"outcome": "signed_in", "host": "api.example.com", "during_navigate": True}]
        return []


@pytest.mark.asyncio
async def test_a_sign_that_starts_while_the_first_settle_waits_is_still_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[str] = []

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        return {"ok": True, "url": url}

    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    monkeypatch.setattr(sign_in, "LOAD_GRACE_S", _LOAD_GRACE_S)  # flake-ok: the shipped grace
    guard = _RacingGuard()
    deadline = asyncio.get_running_loop().time() + sign_in.SIGN_IN_WORST_S
    signed = [{"outcome": "signed_in", "host": "start.example.com", "during_navigate": True}]
    result, outcomes = await sign_in._reopen(
        SimpleNamespace(), guard, TAB, OPENED, signed, deadline
    )
    # The late API sign was settled and counted, so the page was opened once more.
    assert guard.settles >= 2 and len(opened) == 2
    assert result["ok"] is True and outcomes[-1]["host"] == "api.example.com"


@pytest.mark.asyncio
async def test_a_host_dropped_from_the_settings_since_the_apply_is_no_longer_listed() -> None:
    # example.com was listed when the guard was applied; the settings read now drop it.
    relay, provider = Relay(), PageProvider()
    guard = _guard(relay, provider)
    guard.settings_of = lambda _p: credentials.CredentialSettings(True, ("other.org",))
    guard.begin(TAB, PAGE)
    await guard.on_event(TAB, SID, _redirect())
    ((target, origin, url, _site),) = provider.asked
    assert (target.reason, origin, url) == ("page_request", "https://app.example.com", "")
