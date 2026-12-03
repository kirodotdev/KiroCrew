"""``browser_harness.sign_in``: a provider's ``landing`` URL, for a sign-in whose
result is a one-time value in the URL (an ``id_token``, an OAuth ``code``).

The agent's ``navigate`` re-open opens it once, only on the signed origin's host or
the host the navigate asked for, through the caller's URL gate, and the op's result
never shows its ``id_token``, ``code`` or ``state``. A renewal never opens it. Faked
as in ``test_browser_sign_in_guard``: no browser, no network, no sleeps.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    IDP,
    PAGE,
    SID,
    TAB,
    Provider,
    Relay,
    _cookie,
    _guard,
    _redirect,
)
from test_browser_sign_in_page_move import _wired
from test_browser_sign_in_page_request import PageProvider

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in, sign_in_guard
from kiro_crew.testing.synthetic_credentials import synth

TOKEN = synth(40, seed=71)
CODE = synth(24, seed=72)
STATE = synth(16, seed=73)
#: Where the console reads its sign-in result: a code in the query, a token in the hash.
LANDING = f"https://app.example.com/callback?code={CODE}&state={STATE}#id_token={TOKEN}"


@pytest.fixture(autouse=True)
def _no_load_grace(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(sign_in, "LOAD_GRACE_S", 0.0)


async def _navigate(
    guard: sign_in_guard.SignInGuard, url: str = PAGE, gate: Any = None
) -> dict[str, Any]:
    async def helper(name: str, **_k: Any) -> Any:
        return {"targetId": TAB} if name == "current_tab" else None

    ctx = harness_ops.OpContext(helper=helper, step=lambda _s: None)
    if gate is not None:
        ctx.url_allowed = gate
    supervisor = SimpleNamespace(active_sign_in_guard=lambda: guard)
    return await sign_in.run_op("navigate", {"url": url}, ctx, supervisor)


def _secrets_in(value: Any) -> list[str]:
    text = repr(value)
    return [s for s in (TOKEN, CODE, STATE) if s in text]


@pytest.mark.asyncio
async def test_a_landing_only_sign_opens_the_landing_and_masks_its_one_time_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider({"ok": True, "landing": LANDING})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    result = await _navigate(guard)
    # The re-open opened the provider's landing, once, in place of the page.
    assert opened == [LANDING]
    assert result["ok"] is True and result["sign_in"]["outcome"] == "signed_in"
    # The agent never sees the one-time values, nor the landing itself.
    assert _secrets_in(result) == []
    assert result["url"] == (
        "https://app.example.com/callback?code=[masked]&state=[masked]#id_token=[masked]"
    )
    assert "landing" not in result["sign_in"]
    # No cookie was set: the result lives in the URL.
    assert relay.methods("Storage.setCookies") == []


@pytest.mark.asyncio
async def test_a_landing_with_cookies_writes_them_and_opens_the_landing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider({"ok": True, "cookies": [_cookie()], "landing": LANDING})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    result = await _navigate(guard)
    assert opened == [LANDING] and _secrets_in(result) == []
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert cookie["url"] == "https://app.example.com"


@pytest.mark.asyncio
async def test_a_landing_on_the_host_the_navigate_asked_for_is_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The navigate asked for start.example.com, whose 302 signed app.example.com: a
    # landing on the asked-for host is opened too.
    asked = "https://start.example.com/"
    landing = f"https://start.example.com/done#id_token={TOKEN}"
    relay, provider = Relay(), PageProvider({"ok": True, "landing": landing})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    result = await _navigate(guard, asked)
    assert opened == [landing] and _secrets_in(result) == []


@pytest.mark.asyncio
async def test_a_landing_on_any_other_host_is_never_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elsewhere = f"https://other.example.org/cb?code={CODE}"
    relay, provider = Relay(), Provider({"ok": True, "cookies": [_cookie()], "landing": elsewhere})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    await _navigate(guard)
    assert opened == [PAGE]  # the page itself, as without a landing


@pytest.mark.asyncio
async def test_a_landing_the_callers_url_gate_refuses_is_never_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay, provider = Relay(), Provider({"ok": True, "cookies": [_cookie()], "landing": LANDING})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    await _navigate(guard, gate=lambda url: "/callback" not in url)
    assert opened == [PAGE]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "landing",
    [
        f"https://{IDP}/cb?code={CODE}",  # a sign-in host: the browser never opens one
        f"http://app.example.com/cb?code={CODE}",  # not https
        f"https://user@app.example.com/cb?code={CODE}",
        f"https://app.example.com\\@other.example.org/cb?code={CODE}",
        f"https://evil.test\\.app.example.com/cb?code={CODE}",
        "https://10.0.0.1/cb",
        7,
    ],
)
async def test_a_landing_that_is_not_a_plain_https_site_url_is_dropped(
    monkeypatch: pytest.MonkeyPatch, landing: Any
) -> None:
    relay, provider = Relay(), Provider({"ok": True, "landing": landing})
    guard = _guard(relay, provider)
    opened = _wired(monkeypatch, guard, [_redirect()], [])
    result = await _navigate(guard)
    # Dropped where the answer is read: with no cookie either, nothing was signed.
    assert opened == []
    assert (result["sign_in"]["outcome"], result["sign_in"]["reason"]) == ("not_signed", "other")


@pytest.mark.asyncio
async def test_a_renewal_never_opens_a_landing() -> None:
    # No op runs: the page bounced by itself. The guard's own re-open would leave the
    # one-time value where the next op could read it, so it opens nothing.
    relay, provider = Relay(), PageProvider({"ok": True, "landing": LANDING})
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())
    assert relay.methods("Page.navigate") == []
    (outcome,) = guard.take(TAB)
    assert "landing" not in outcome and _secrets_in(outcome) == []
    assert (outcome["outcome"], outcome["reason"]) == ("signed_in", "nav_failed")


@pytest.mark.asyncio
async def test_a_renewal_with_cookies_reopens_the_page_and_not_the_landing() -> None:
    relay = Relay()
    provider = PageProvider({"ok": True, "cookies": [_cookie()], "landing": LANDING})
    guard = _guard(relay, provider)
    await guard.on_event(TAB, SID, _redirect())
    assert relay.methods("Page.navigate") == [{"url": PAGE}]
    (outcome,) = guard.take(TAB)
    assert (outcome["outcome"], outcome["reason"]) == ("signed_in", None)
    assert _secrets_in(outcome) == []


def test_the_told_block_and_the_sel_row_never_carry_a_landing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = {
        "outcome": "signed_in",
        "provider": "Test sign-in",
        "host": "app.example.com",
        "reason": None,
        "count": 0,
        "landing": LANDING,
        "landing_tab": TAB,
    }
    block = sign_in_guard.told([outcome])
    assert block is not None and _secrets_in(block) == [] and "landing_tab" not in block
    rows: list[dict[str, Any]] = []
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: rows.append(r))
    )
    sign_in_guard._audit(outcome)
    assert len(rows) == 1 and _secrets_in(rows) == []


def test_masking_covers_encoded_and_decoded_values_in_every_string() -> None:
    url = "https://app.example.com/cb?code=a%2Fb%2Bc&state=s1+s2&keep=yes#id_token=t.k.n"
    secrets = sign_in._one_time_values(url)
    assert {"a%2Fb%2Bc", "a/b+c", "s1+s2", "s1 s2", "t.k.n"} <= secrets
    assert "yes" not in secrets
    held = {"url": url, "title": "signed in as s1 s2", "list": ["a/b+c", ("t.k.n",)], "n": 3}
    masked = sign_in._masked(held, secrets)
    assert masked == {
        "url": "https://app.example.com/cb?code=[masked]&state=[masked]&keep=yes#id_token=[masked]",
        "title": "signed in as [masked]",
        "list": ["[masked]", ("[masked]",)],
        "n": 3,
    }
