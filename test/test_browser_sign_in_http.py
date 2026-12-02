"""Per-origin sign-in for exactly listed HTTP Local preview origins."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_browser_sign_in_guard import (
    HTTP_PAGE,
    SECRET,
    SID,
    TAB,
    Provider,
    Relay,
    _cookie,
    _http_guard,
    _redirect_at,
)

from kiro_crew.browser_harness import credentials, sign_in_guard
from kiro_crew.testing.wait import LoopHop, async_wait_until, await_until


async def _reached(entered: asyncio.Event, handling: asyncio.Future[Any], what: str) -> None:
    """Wait for the pause point; a sign that ends before it fails at once, by name."""
    reached = asyncio.ensure_future(entered.wait())
    try:
        await await_until(
            asyncio.ensure_future(
                asyncio.wait({reached, handling}, return_when=asyncio.FIRST_COMPLETED)
            ),
            what=what,
        )
    finally:
        reached.cancel()
    assert entered.is_set(), f"{what}: the sign ended before it got there"


def test_origin_of_gives_an_http_url_an_origin_only_when_its_host_and_port_are_listed() -> None:
    listed = ("app.example.com:3000", "web.example.com:80")
    assert sign_in_guard.origin_of(HTTP_PAGE, listed) == "http://app.example.com:3000"
    assert sign_in_guard.origin_of("http://web.example.com/p", listed) == "http://web.example.com"
    assert sign_in_guard.origin_of("http://APP.example.com:3000/p", listed) == (
        "http://app.example.com:3000"
    )
    assert sign_in_guard.origin_of(HTTP_PAGE) == ""
    assert sign_in_guard.origin_of("http://app.example.com:3001/", listed) == ""
    assert sign_in_guard.origin_of("http://app.example.com/", listed) == ""
    assert sign_in_guard.origin_of("http://u@app.example.com:3000/", listed) == ""
    # A listed name is a host:port, not a scheme: https is judged as it always was.
    assert sign_in_guard.origin_of("https://app.example.com/") == "https://app.example.com"


def test_fence_marks_a_cookie_secure_only_for_an_https_origin() -> None:
    raw = [_cookie()]
    (secure,) = sign_in_guard.fence(raw, "https://app.example.com")
    (plain,) = sign_in_guard.fence(raw, "http://app.example.com:3000")
    assert (secure["secure"], secure["url"]) == (True, "https://app.example.com")
    assert (plain["secure"], plain["url"]) == (False, "http://app.example.com:3000")


@pytest.mark.asyncio
async def test_a_listed_http_origin_the_agent_opened_is_signed_without_a_secure_cookie() -> None:
    relay, provider = Relay(), Provider()
    guard = _http_guard(relay, provider, ("app.example.com:3000",))
    guard.begin(TAB, HTTP_PAGE)
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    ((target, origin, _url, _cookies),) = provider.asked
    assert (target.reason, origin) == ("navigate", "http://app.example.com:3000")
    (cookie,) = relay.methods("Storage.setCookies")[0]["cookies"]
    assert (cookie["url"], cookie["secure"]) == ("http://app.example.com:3000", False)
    block = sign_in_guard.told(guard.take(TAB))
    assert (block["outcome"], block["host"], block["reason"]) == (
        "signed_in",
        "app.example.com",
        None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listed",
    [
        (),
        ("app.example.com:3001",),
        ("other.example.com:3000",),
        pytest.param(RuntimeError("config unreadable"), id="unreadable"),
    ],
)
async def test_an_http_origin_that_is_not_listed_is_not_signed(listed: Any) -> None:
    def read() -> Any:
        if isinstance(listed, BaseException):
            raise listed
        return listed

    relay, provider = Relay(), Provider()
    guard = _http_guard(relay, provider, read)
    guard.begin(TAB, HTTP_PAGE)
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    assert provider.asked == [] and relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
@pytest.mark.parametrize("can_start", [False, True])
async def test_a_listed_http_origin_self_moved_or_off_the_lists_needs_an_origin_start_provider(
    can_start: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay, provider = Relay(), Provider()
    if can_start:
        monkeypatch.setattr(provider, "page_request_origin", lambda _url: None, raising=False)
    guard = _http_guard(relay, provider, ("app.example.com:3000",))
    guard.begin(TAB, "https://other.example.com/")
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    moved = guard.take(TAB)[-1]
    if can_start:
        assert (moved["outcome"], moved["via"]) == ("signed_in", "page_move")
        assert provider.asked[0][1] == "http://app.example.com:3000"
    else:
        assert provider.asked == [] and moved["reason"] == "origin_not_requested"
        assert relay.methods("Storage.setCookies") == []
    relay, provider = Relay(), Provider()
    if can_start:
        monkeypatch.setattr(provider, "page_request_origin", lambda _url: None, raising=False)
    guard = _http_guard(relay, provider, ("dev.other.test:3000",))
    page = "http://dev.other.test:3000/x"
    guard.begin(TAB, page)
    await guard.on_event(TAB, SID, _redirect_at(page))
    if can_start:
        ((target, origin, url, _cookies),) = provider.asked
        assert (target.reason, origin, url) == ("page_request", "http://dev.other.test:3000", "")
        assert guard.take(TAB)[-1]["outcome"] == "signed_in"
    else:
        assert provider.asked == [] and relay.methods("Storage.setCookies") == []
        assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


def test_the_guard_reads_the_owners_local_preview_origins_and_admits_none_when_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.config import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.dashboard.browser_local_origins = ["app.example.com:3000", "localhost:5173"]
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls, *a, **k: cfg))
    choice = SimpleNamespace(kind="kiro_chromium", headless=True)
    settings = credentials.CredentialSettings(True, ("example.com",))
    guard = sign_in_guard.prepare(None, Relay(), Provider(), settings, choice)
    assert guard is not None
    assert guard.local_origins() == ("app.example.com:3000", "localhost:5173")

    def broken(_cls: Any, *_a: Any, **_k: Any) -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(broken))
    assert guard.local_origins() == ()


def test_an_http_url_on_port_zero_has_no_origin_even_with_a_port_80_entry() -> None:
    assert sign_in_guard.origin_of("http://app.example.com:0/", ("app.example.com:80",)) == ""


@pytest.mark.asyncio
async def test_an_http_origin_taken_off_the_list_during_the_providers_wait_gets_no_cookie() -> None:
    listed = {"entries": ("app.example.com:3000",)}

    class Unlisting(Provider):
        def sign_in_for_origin(self, *args: Any, **kwargs: Any) -> Any:
            listed["entries"] = ()  # the owner removes the entry while the sign waits
            return super().sign_in_for_origin(*args, **kwargs)

    relay, provider = Relay(), Unlisting()
    guard = _http_guard(relay, provider, lambda: listed["entries"])
    guard.begin(TAB, HTTP_PAGE)
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    assert len(provider.asked) == 1
    assert relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scheme", "names"),
    [("http", ["plain", "state"]), ("https", ["tls", "plain", "private", "state"])],
)
async def test_the_provider_gets_only_root_http_cookies_but_keeps_the_https_jar(
    scheme: str, names: list[str]
) -> None:
    page = f"{scheme}://myapp.test:3000/x"
    relay, provider = Relay(), Provider()
    relay.jar["C1"] = [
        _cookie(name="tls", domain="myapp.test", path="/", secure=True),
        _cookie(name="plain", domain="myapp.test", path="/", secure=False),
        _cookie(name="private", domain="myapp.test", path="/private", secure=False),
    ]
    guard = _http_guard(relay, provider, ("myapp.test:3000",))
    guard.allowed = guard.declared = ("myapp.test",)
    guard.begin(TAB, page)
    await guard.on_event(TAB, SID, _redirect_at(page))
    ((_target, origin, _url, pairs),) = provider.asked
    assert origin == f"{scheme}://myapp.test:3000"
    assert pairs == tuple({"name": name, "value": SECRET} for name in names)
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_origin", "second_origin"),
    [
        ("https://app.example.com", "http://app.example.com:3000"),
        ("http://app.example.com:3000", "http://app.example.com:3001"),
    ],
)
async def test_concurrent_signs_for_different_origins_keep_their_own_answers(
    first_origin: str, second_origin: str
) -> None:
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()
    hop = LoopHop(loop)

    class PerOrigin(Provider):
        def sign_in_for_origin(self, target: Any, origin: str, url: str, **kwargs: Any) -> Any:
            answer = super().sign_in_for_origin(target, origin, url, **kwargs)
            loop.call_soon_threadsafe(entered.set)
            hop.run(release.wait(), "release the sign-in provider")
            return answer if origin == first_origin else {"ok": True, "cookies": []}

    relay, provider = Relay(), PerOrigin()
    guard = _http_guard(relay, provider, ("app.example.com:3000", "app.example.com:3001"))
    guard.begin(TAB, first_origin + "/x")
    guard.begin("T2", second_origin + "/x")
    second = _redirect_at(second_origin + "/x")
    second["params"]["frameId"] = "T2"
    handling = asyncio.gather(
        guard.on_event(TAB, SID, _redirect_at(first_origin + "/x")),
        guard.on_event("T2", "S2", second),
    )
    try:
        await _reached(entered, handling, "the first provider call")
        await async_wait_until(
            lambda: sum(len(tabs) for tabs in guard._waiters.values()) == 2,
            describe=lambda: guard._waiters,
        )
    finally:
        release.set()
        await await_until(handling, what="both tab signs")
    hop.check()
    assert sorted(asked[1] for asked in provider.asked) == sorted([first_origin, second_origin])
    assert guard.take(TAB)[-1]["outcome"] == "signed_in"
    refused = guard.take("T2")[-1]
    assert (refused["outcome"], refused["reason"]) == ("not_signed", "other")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_origin", "second_origin"),
    [
        ("https://app.example.com", "http://app.example.com:3000"),
        ("http://app.example.com:3000", "http://app.example.com:3001"),
    ],
)
async def test_renewal_suppression_is_per_origin(first_origin: str, second_origin: str) -> None:
    relay, provider = Relay(), Provider()
    guard = _http_guard(relay, provider, ("app.example.com:3000", "app.example.com:3001"))
    for origin in (first_origin, second_origin):
        guard.begin(TAB, origin + "/x")
        await guard.on_event(TAB, SID, _redirect_at(origin + "/x"))
        assert guard.take(TAB)[-1]["outcome"] == "signed_in"
    assert [asked[1] for asked in provider.asked] == [first_origin, second_origin]
    await guard.on_event(TAB, SID, _redirect_at(second_origin + "/x"))
    assert len(provider.asked) == 2
    assert guard.take(TAB)[-1]["reason"] == "still_redirected"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phase",
    [
        "target_info",
        "initial_list",
        "pre_authorizer",
        "domains",
        "jar",
        "provider",
        "post_authorizer",
        "final_list",
        "write_dispatch",
    ],
)
@pytest.mark.parametrize(
    "revocation",
    [
        "url_gate",
        "takeover",
        "waiter",
        "inactive",
        "generation",
        "unlisted",
        "settings_switch",
        "ceiling",
    ],
)
async def test_final_write_revocation_matrix(
    phase: str, revocation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import live
    from kiro_crew.platform import governance_profiles

    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()
    hop = LoopHop(loop)
    state = {"held": False, "ceiling_denied": False}
    entries: list[str] = ["app.example.com:3000"]
    config = SimpleNamespace(
        browser=SimpleNamespace(credentials=SimpleNamespace(enabled=True)),
        dashboard=SimpleNamespace(browser_local_origins=entries),
    )
    monkeypatch.setattr(live, "snapshot", lambda: config)
    monkeypatch.setattr(
        governance_profiles, "governance_answer_generation", lambda: int(state["ceiling_denied"])
    )

    async def pause() -> None:
        entered.set()
        await await_until(release, what="release the matrix phase")

    class MatrixRelay(Relay):
        async def send(self, method: str, params: Any = None, session_id: Any = None) -> Any:
            answer = await super().send(method, params, session_id)
            if (phase == "target_info" and method == "Target.getTargetInfo") or (
                phase == "jar" and method == "Storage.getCookies" and not provider.asked
            ):
                await pause()
            return answer

    class MatrixProvider(Provider):
        def sign_in_for_origin(self, *args: Any, **kwargs: Any) -> Any:
            answer = super().sign_in_for_origin(*args, **kwargs)
            if phase == "provider":
                hop.run(pause(), "the provider's matrix pause")
            return answer

    relay, provider = MatrixRelay(), MatrixProvider()
    settings = credentials.CredentialSettings(True, ("example.com",))
    guard = sign_in_guard.prepare(
        None,
        relay,
        provider,
        settings,
        SimpleNamespace(kind="kiro_chromium", headless=True),
        lambda _p: credentials.CredentialSettings(
            config.browser.credentials.enabled, settings.domains
        ),
    )
    assert guard is not None
    guard.declared = ("example.com",)
    guard.held = lambda _tab: state["held"]

    async def denied(_keys: list[str]) -> bool:
        return state["ceiling_denied"]

    guard.browse_denied = denied
    list_reads = 0

    def read_list() -> tuple[str, ...]:
        nonlocal list_reads
        list_reads += 1
        if (phase == "initial_list" and list_reads == 1) or (
            phase == "final_list" and list_reads == 2
        ):
            hop.run(pause(), "the origin list's matrix pause")
        return tuple(entries)

    guard.local_origins = read_list
    original_authorizer = guard._authorizer
    authorizations = 0

    async def authorizer(*args: Any) -> Any:
        nonlocal authorizations
        answer = await original_authorizer(*args)
        authorizations += 1
        if (phase == "pre_authorizer" and authorizations == 1) or (
            phase == "post_authorizer" and authorizations == 2
        ):
            await pause()
        return answer

    monkeypatch.setattr(guard, "_authorizer", authorizer)
    original_domains = guard._domains_now

    async def domains() -> tuple[str, ...]:
        answer = await original_domains()
        if phase == "domains":
            await pause()
        return answer

    monkeypatch.setattr(guard, "_domains_now", domains)
    original_set = credentials._set_cookies

    async def set_cookies(*args: Any, **kwargs: Any) -> Any:
        if phase == "write_dispatch":
            await pause()
        return await original_set(*args, **kwargs)

    monkeypatch.setattr(credentials, "_set_cookies", set_cookies)
    guard.note_caller(TAB, "matrix-chat", lambda _url: True)
    guard.begin(TAB, HTTP_PAGE)
    handling = asyncio.create_task(guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE)))
    try:
        await _reached(entered, handling, f"matrix phase {phase}")
        if revocation == "url_gate":
            guard.note_caller(TAB, "matrix-chat", lambda _url: False, moves=False)
        elif revocation == "takeover":
            state["held"] = True
        elif revocation == "waiter":
            guard.end(TAB)
        elif revocation == "inactive":
            guard.active = False
        elif revocation == "generation":
            guard.generation += 1
        elif revocation == "unlisted":
            entries.clear()
        elif revocation == "settings_switch":
            config.browser.credentials.enabled = False
        else:
            state["ceiling_denied"] = True
    finally:
        release.set()
        outcomes = await await_until(
            asyncio.gather(handling, return_exceptions=True), what="the matrix sign finishing"
        )
    hop.check()
    if revocation == "waiter":
        assert outcomes[0] is None or isinstance(outcomes[0], asyncio.CancelledError)
    else:
        assert outcomes == [None]
    assert relay.methods("Storage.setCookies") == []


@pytest.mark.asyncio
async def test_a_revocation_after_a_failed_batch_stops_cookie_fallback_sends() -> None:
    class FailedBatch(Relay):
        async def send(self, method: str, params: Any = None, session_id: Any = None) -> Any:
            if method == "Storage.setCookies":
                self.sent.append((method, params or {}, session_id))
                guard.active = False
                raise RuntimeError("batch refused")
            return await super().send(method, params, session_id)

    relay, provider = FailedBatch(), Provider()
    guard = _http_guard(relay, provider, ("app.example.com:3000",))
    guard.begin(TAB, HTTP_PAGE)
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    assert len(relay.methods("Storage.setCookies")) == 1
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_gate_revoked_during_the_final_origin_read_writes_no_cookie() -> None:
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()
    hop = LoopHop(loop)
    relay, provider = Relay(), Provider()

    def read() -> tuple[str, ...]:
        if provider.asked:
            loop.call_soon_threadsafe(entered.set)
            hop.run(release.wait(), "release the final origin read")
        return ("app.example.com:3000",)

    guard = _http_guard(relay, provider, read)
    guard.note_caller(TAB, "dashboard:chat-1", lambda _url: True)
    guard.begin(TAB, HTTP_PAGE)
    handling = asyncio.create_task(guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE)))
    try:
        await _reached(entered, handling, "the post-provider origin read")
        guard.note_caller(TAB, "dashboard:chat-1", lambda _url: False, moves=False)
    finally:
        release.set()
        await await_until(handling, what="the sign after the URL gate was revoked")
    hop.check()
    assert len(provider.asked) == 1
    assert relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_an_origin_removed_during_the_final_settings_read_writes_no_cookie() -> None:
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), asyncio.Event()
    hop = LoopHop(loop)
    listed: dict[str, tuple[str, ...]] = {"entries": ("app.example.com:3000",)}
    relay, provider = Relay(), Provider()

    def settings(_provider: Any) -> credentials.CredentialSettings:
        if provider.asked:
            loop.call_soon_threadsafe(entered.set)
            hop.run(release.wait(), "release the post-provider settings read")
        return credentials.CredentialSettings(True, ("example.com",))

    guard = _http_guard(relay, provider, lambda: listed["entries"])
    guard.settings_of = settings
    guard.begin(TAB, HTTP_PAGE)
    handling = asyncio.create_task(guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE)))
    try:
        await _reached(entered, handling, "the post-provider settings read")
        listed["entries"] = ()
    finally:
        release.set()
        await await_until(handling, what="the sign after the origin was removed")
    hop.check()
    assert len(provider.asked) == 1
    assert relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"


@pytest.mark.asyncio
async def test_a_guard_deactivated_during_the_final_origin_read_writes_no_cookie() -> None:
    relay, provider = Relay(), Provider()

    def read() -> tuple[str, ...]:
        if provider.asked:
            guard.active = False
        return ("app.example.com:3000",)

    guard = _http_guard(relay, provider, read)
    guard.begin(TAB, HTTP_PAGE)
    await guard.on_event(TAB, SID, _redirect_at(HTTP_PAGE))
    assert len(provider.asked) == 1
    assert guard.active is False
    assert relay.methods("Storage.setCookies") == []
    assert guard.take(TAB)[-1]["reason"] == "origin_not_requested"
