"""``browser_harness.sign_in_guard`` is an assist, never a block.

A main-frame bounce to a sign-in host is held while the background signer is asked;
when it signs, the page is opened again, and when it cannot (for any reason) the
bounce goes on to the sign-in host so the browser signs in with its own seeded
session. Before that, and on a main-frame ``401``, the supervisor's re-pull runs so a
session renewed on this machine replaces an expired one. Faked as in
``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    _HANG,
    PAGE,
    SID,
    SIGN_IN_URL,
    TAB,
    Provider,
    Relay,
    SlowProvider,
    _guard,
    _redirect,
    _request,
    _until,
)

from kiro_crew.browser_harness import credentials, sign_in_guard

#: What an edition says when this machine's own session has run out.
EXPIRED = "No live session on this host: sign in again on this machine, then reload the page."


def _refusal(reason: str, message: str | None = None) -> dict[str, Any]:
    return {"ok": False, "reason": reason, **({"message": message} if message else {})}


def _with_refresh(relay: Relay, guard: Any) -> list[str]:
    """Wire a fake supervisor re-pull that marks its place in the relay's send log."""
    calls: list[str] = []

    async def refresh() -> bool:
        calls.append("refresh")
        relay.sent.append(("refresh", {}, None))
        return True

    guard.refresh = refresh
    return calls


def _order(relay: Relay) -> list[str]:
    return [m for m, _p, _s in relay.sent if m in ("refresh", "Fetch.continueRequest")]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", sorted(sign_in_guard.PROVIDER_REASONS))
async def test_a_bounce_the_signer_cannot_sign_goes_on_to_the_sign_in_host(reason: str) -> None:
    relay, provider = Relay(), Provider(_refusal(reason))
    guard = _guard(relay, provider)
    calls = _with_refresh(relay, guard)
    await guard.on_event(TAB, SID, _redirect())
    assert len(provider.asked) == 1
    assert relay.methods("Fetch.failRequest") == []
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    # The seeded session is renewed first, then the browser signs in by itself.
    assert calls == ["refresh"] and _order(relay) == ["refresh", "Fetch.continueRequest"]
    assert relay.methods("Page.navigate") == [] and relay.methods("Page.setDocumentContent") == []
    assert guard.take(TAB)[-1]["reason"] == reason


@pytest.mark.asyncio
async def test_the_request_the_fallen_back_redirect_leads_to_goes_on_unasked() -> None:
    relay, provider = Relay(), Provider(_refusal("refused"))
    guard = _guard(relay, provider)
    redirect = _redirect()
    redirect["params"]["request"]["url"] = PAGE
    await guard.on_event(TAB, SID, redirect)
    follow = _request(SIGN_IN_URL, "Document")
    await guard.on_event(TAB, SID, follow)
    assert len(provider.asked) == 1
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}, {"requestId": "R2"}]
    assert relay.methods("Fetch.failRequest") == []


@pytest.mark.asyncio
async def test_a_provider_that_raises_or_times_out_lets_the_bounce_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider(RuntimeError("signer broke"))
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    assert guard.take(TAB)[-1]["reason"] == "provider_failed"
    release = threading.Event()
    monkeypatch.setattr(sign_in_guard, "SIGN_IN_PROVIDER_S", 0.0)
    slow = Relay()
    guard2 = _guard(slow, SlowProvider(release))
    try:
        await asyncio.wait_for(guard2.on_event(TAB, SID, _redirect()), _HANG)
    finally:
        release.set()
    assert slow.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    assert guard2.take(TAB)[-1]["reason"] == "provider_timeout"


@pytest.mark.asyncio
async def test_an_expired_host_session_tells_the_agent_and_still_lets_the_page_go_on() -> None:
    relay, provider = Relay(), Provider(_refusal("not_signed_in", EXPIRED))
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    assert relay.methods("Page.setDocumentContent") == []
    block = sign_in_guard.told(guard.take(TAB))
    assert block is not None and block["reason"] == "not_signed_in"
    assert block["note"] == EXPIRED


@pytest.mark.asyncio
async def test_a_script_move_that_signs_is_dropped_and_reopened_never_blocked() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _request(SIGN_IN_URL, "Document"))
    assert relay.methods("Fetch.failRequest") == [{"requestId": "R2", "errorReason": "Aborted"}]
    assert relay.methods("Page.navigate") == [{"url": PAGE}]
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
async def test_a_sign_cut_by_the_ops_end_lets_its_bounce_go_on() -> None:
    release = threading.Event()
    relay = Relay()
    guard = _guard(relay, SlowProvider(release))
    guard.begin(TAB, PAGE)
    handling = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    await _until(lambda: bool(relay.methods("Storage.getCookies")))  # the provider is asked
    guard.end(TAB)
    await asyncio.wait_for(handling, _HANG)
    release.set()
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]
    assert relay.methods("Fetch.failRequest") == []


@pytest.mark.asyncio
async def test_a_main_frame_401_renews_the_seeded_session_before_it_is_shown() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    calls = _with_refresh(relay, guard)
    answer = _request(PAGE, "Document")
    answer["params"].update({"responseStatusCode": 401, "responseHeaders": []})
    await guard.on_event(TAB, SID, answer)
    assert calls == ["refresh"] and _order(relay) == ["refresh", "Fetch.continueRequest"]
    assert provider.asked == []
    # Any other page is shown with no re-pull.
    answer["params"]["responseStatusCode"] = 200
    await guard.on_event(TAB, SID, answer)
    assert calls == ["refresh"]


@pytest.mark.asyncio
async def test_a_re_pull_that_fails_still_lets_the_bounce_go_on() -> None:
    relay, provider = Relay(), Provider(_refusal("refused"))
    guard = _guard(relay, provider)

    async def broken() -> bool:
        raise RuntimeError("provider unreadable")

    guard.refresh = broken
    await guard.on_event(TAB, SID, _redirect())
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


def test_the_supervisors_re_pull_is_wired_into_the_guard() -> None:
    async def refresh() -> bool:
        return False

    choice = SimpleNamespace(kind="kiro_chromium", headless=True)
    on = credentials.CredentialSettings(True, ("example.com",))
    guard = sign_in_guard.prepare(None, Relay(), Provider(), on, choice, None, refresh)
    assert guard is not None and guard.refresh is refresh


@pytest.mark.asyncio
async def test_a_sign_cut_before_it_starts_still_answers_its_bounce() -> None:
    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    guard.begin(TAB, PAGE)
    handling = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    await asyncio.sleep(0)  # on_event has scheduled the sign; it has not run a step yet
    assert guard.signs_started(TAB) == 1
    guard.end(TAB)
    await asyncio.wait_for(handling, _HANG)
    assert provider.asked == []
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


@pytest.mark.asyncio
async def test_a_tab_whose_chat_is_denied_during_a_shared_sign_is_not_reopened() -> None:
    release = threading.Event()
    relay = Relay()
    guard = _guard(relay, SlowProvider(release))
    denied: set[str] = set()

    async def browse_denied(keys: list[str]) -> bool:
        return bool(denied & set(keys))

    guard.browse_denied = browse_denied
    guard.note_caller("T2", "chat-two")
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(frame="T2")))
    await _until(lambda: len(guard._waiters.get(("C1", "app.example.com"), ())) == 2)
    denied.add("chat-two")  # the second tab's chat loses browsing while the provider runs
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), _HANG)
    assert [sid for m, _p, sid in relay.sent if m == "Page.navigate"] == [SID]
    assert [sid for m, _p, sid in relay.sent if m == "Fetch.continueRequest"] == ["S2"]
    assert guard.take("T2")[-1]["outcome"] == "not_signed"


@pytest.mark.asyncio
async def test_a_navigate_outlasted_by_a_held_sign_is_opened_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.browser_harness import ops as harness_ops
    from kiro_crew.browser_harness import sign_in

    relay, provider = Relay(), Provider(_refusal("refused"))
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _redirect())
        raise TimeoutError("Page.navigate timed out waiting for the daemon")

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        return {"ok": True, "url": url, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)
    # The bounce went on to the sign-in host; the navigate is opened once more.
    assert opened == [PAGE] and result["ok"] is True
    assert relay.methods("Fetch.continueRequest") == [{"requestId": "R1"}]


@pytest.mark.asyncio
async def test_a_navigate_error_with_no_sign_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.browser_harness import ops as harness_ops
    from kiro_crew.browser_harness import sign_in

    guard = _guard(Relay(), Provider())

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        raise TimeoutError("Page.navigate timed out waiting for the daemon")

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    with pytest.raises(TimeoutError):
        await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)


@pytest.mark.asyncio
async def test_a_re_open_outlasted_by_a_held_sign_is_opened_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.browser_harness import ops as harness_ops
    from kiro_crew.browser_harness import sign_in

    relay, provider = Relay(), Provider()
    guard = _guard(relay, provider)
    opened: list[str] = []

    async def run_op(op: str, args: dict[str, Any], ctx: Any) -> dict[str, Any]:
        await guard.on_event(TAB, SID, _redirect())
        return {"ok": False, "code": "nav_error", "error": "aborted"}

    async def navigate_to(ctx: Any, url: str, *, label: str) -> dict[str, Any]:
        opened.append(url)
        if len(opened) == 1:
            # The re-opened page moves on to an API host whose bounce is held.
            api = _redirect()
            api["params"]["request"]["url"] = "https://api.example.com/x"
            await guard.on_event(TAB, SID, api)
            raise RuntimeError("Page.navigate timed out waiting for the daemon")
        return {"ok": True, "url": url, "title": "App"}

    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    monkeypatch.setattr(harness_ops, "run_op", run_op)
    monkeypatch.setattr(harness_ops, "navigate_to", navigate_to)
    monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)
    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    result = await sign_in.run_op("navigate", {"url": PAGE}, ctx, supervisor)
    assert opened == [PAGE, PAGE] and result["ok"] is True


@pytest.mark.asyncio
async def test_a_shared_sign_whose_starter_was_cut_writes_only_for_an_allowed_waiter() -> None:
    release = threading.Event()
    relay = Relay()
    guard = _guard(relay, SlowProvider(release))
    denied: set[str] = set()

    async def browse_denied(keys: list[str]) -> bool:
        return bool(denied & set(keys))

    guard.browse_denied = browse_denied
    guard.note_caller("T2", "chat-two")
    first = asyncio.ensure_future(guard.on_event(TAB, SID, _redirect()))
    second = asyncio.ensure_future(guard.on_event("T2", "S2", _redirect(frame="T2")))
    await _until(lambda: len(guard._waiters.get(("C1", "app.example.com"), ())) == 2)
    guard.end(TAB)  # the starter's op ends: its wait is cut, the shared sign goes on
    await asyncio.wait_for(first, _HANG)
    denied.add("chat-two")  # the tab still waiting loses browsing before the answer
    release.set()
    await asyncio.wait_for(second, _HANG)
    assert relay.methods("Storage.setCookies") == []
    assert guard.take("T2")[-1]["outcome"] == "not_signed"
