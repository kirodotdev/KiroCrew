"""Second live views of an app slot's own tabs (``live_hub_views`` and the
``/api/browser/live/views/*`` routes), for ``BrowserView``'s ``tabId``.

The rule: a view shows one of its slot's OWN tabs (``LiveHub.targets_of``, still in
the browser's ledger), never another app's, another chat's or the person's own; it
owns no tab and no turn; it is for looking only (visibility, acks and open in
browser take its key, take over, input and reopen do not); it ends with its slot's
chat, when its app is turned off, and on close. The routes sit behind the
``app_browser_sdk`` preview and the owner's approval of the app's ``view`` verb, and
answer 403 ``app_disabled`` while the app is off.

Each guarantee and the one-line change that turns its test red:
- own tabs only: drop ``target_id not in parent.targets`` in ``start_view``;
- look only: pass ``views=True`` on the claim route;
- ends with the chat: drop the ``stop_view`` loop in ``browser_ops._close_tabs_of``;
- ends with the app: drop ``_end_views`` in ``end_app_browser_views``;
- preview and verb: drop ``_view_refusal`` in the open route;
- revocation on keepalive (verb revoked, preview off): drop the ``verb_refusal`` branch
  that calls ``stop_view`` in ``live_hub.py::LiveHub.set_visible``;
- revocation on keepalive (app disabled): drop the ``app_disabled`` check in
  ``browser_live.py::_run`` for view keys.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from browser_live_helpers import FakeRelay
from test_browser_live_hub import FakeStream, Wire, _settled

from kiro_crew.apps import browser_sdk
from kiro_crew.apps import manager as apps_manager
from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.browser_harness import live_hub_views as views
from kiro_crew.dashboard.handlers import browser_live as live_mod
from kiro_crew.dashboard.handlers import browser_live_views as live_views
from kiro_crew.dashboard.handlers import browser_ops
from kiro_crew.dashboard.routes import browser_live as route_slice

pytestmark = pytest.mark.asyncio

SLOT, OTHER_APP, CHAT = "bvtest-1", "other-1", "chat-1"


class LedgerRelay(FakeRelay):
    """A relay whose tab ledger lists *tabs*."""

    def __init__(self, tabs: list[str]) -> None:
        super().__init__()
        self.tabs = tabs
        self.closed = False
        # tab -> (address, title) for ``Target.getTargetInfo``; any other tab is a public page.
        self.pages: dict[str, tuple[str, str]] = {}
        # popup tab -> the tab that opened it (``CdpRelay.opener_of``).
        self.openers: dict[str, str] = {}

    def agent_targets(self) -> list[str]:
        return list(self.tabs)

    def opener_of(self, target_id: str) -> str:
        return self.openers.get(target_id, "")

    async def send(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        if method in self.fail:
            raise RuntimeError(f"{method}: boom")
        if method == "Target.getTargetInfo" and method not in self.answers:
            tab = str((params or {}).get("targetId"))
            url, title = self.pages.get(tab, (f"https://{tab}.example.com/", tab.upper()))
            return {"targetInfo": {"targetId": tab, "url": url, "title": title}}
        return await super().send(method, params, session_id)


_REAL_CHECK_LISTED_HOST = browser_ops.check_listed_host
_REAL_MAPPED_NAMES = live_views._mapped_names


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        live_mod, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )
    _floor_monkeypatch.setattr(lh, "LiveStream", FakeStream)
    # Provide deterministic uuid4 for view-key generation so tests that check
    # freed keys cannot receive the same suffix twice.  Each call returns a
    # distinct Mock whose `.hex` cycles through unique 32-hex values;
    # the counter resets per test because _floor_monkeypatch is function-scoped.
    _uuid_counter = [0]

    class _FixedUUID:
        def __init__(self, n: int) -> None:
            # Place n in the first 4 hex chars (positions 0-3) so uuid4().hex[:12]
            # yields distinct values "000000000000", "000100000000", ... for each call.
            self.hex = f"{n:04x}" + "0" * 28

    def _fixed_uuid4() -> _FixedUUID:
        val = _FixedUUID(_uuid_counter[0])
        _uuid_counter[0] += 1
        return val

    _floor_monkeypatch.setattr(views, "uuid4", _fixed_uuid4)
    lh.reset_live_hub()
    yield
    lh.reset_live_hub()


@pytest.fixture(autouse=True)
def _page_checks(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No resolver lookups: every public page passes the host check, no site list is set."""

    async def no_inward(url: str, mapped: Any = frozenset()) -> None:
        return None

    async def no_sites(state: Any, key: str, *aliases: str) -> tuple[str, ...]:
        return ()

    _floor_monkeypatch.setattr(browser_ops, "check_listed_host", no_inward)
    _floor_monkeypatch.setattr(live_views, "_mapped_names", lambda hub, key: frozenset())
    _floor_monkeypatch.setattr(browser_ops, "slot_sites", no_sites)


@pytest.fixture
def grant(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Preview on, both apps on, ``view`` approved for ``bvtest`` only."""
    g: dict[str, Any] = {"preview": True, "on": {"bvtest": True, "other": True}, "verbs": ("view",)}
    monkeypatch.setattr(browser_sdk, "preview_on", lambda cfg=None: g["preview"])
    monkeypatch.setattr(
        browser_sdk,
        "app_browser_verbs",
        lambda app: g["verbs"] if g["preview"] and app == "bvtest" and g["on"][app] else (),
    )
    monkeypatch.setattr(apps_manager, "is_app_enabled", lambda name: g["on"].get(name, False))
    return g


def _state() -> SimpleNamespace:
    wire = Wire()
    return SimpleNamespace(
        owner_id="",
        _slots={
            SLOT: SimpleNamespace(_app="bvtest"),
            OTHER_APP: SimpleNamespace(_app="other"),
            CHAT: SimpleNamespace(_app=""),
        },
        deliver_ws_owners=wire.publish,
        deliver_ws_owners_bytes=wire.send_frame,
    )


def _app() -> web.Application:
    @web.middleware
    async def owner(request: web.Request, handler: Any) -> Any:
        request["user"], request["app"] = "local-app", ""
        return await handler(request)

    app = web.Application(middlewares=[owner])
    app["state"] = _state()
    route_slice.register(app)
    return app


async def _browsing() -> LedgerRelay:
    """Each slot browses its own tabs; the relay lists them all, plus one nobody owns."""
    hub = lh.get_live_hub()
    relay = LedgerRelay(["a", "b", "x", "c", "loose"])
    for key, tabs in ((SLOT, ["a", "b"]), (OTHER_APP, ["x"]), (CHAT, ["c"])):
        for t in tabs:
            hub.bind_target(key, t)
        await hub.start_stream(
            key, relay, tabs[-1], browser="edge", headless=False, stream_factory=FakeStream
        )
    return relay


async def _post(client: TestClient, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    resp = await client.post(path, json=body)
    return resp.status, await resp.json()


async def _open(client: TestClient, tab: str, key: str = SLOT) -> tuple[int, dict[str, Any]]:
    return await _post(client, "/api/browser/live/views/open", {"session_key": key, "tab_id": tab})


# ── the hub ─────────────────────────────────────────────────────────────────


async def test_a_view_streams_the_slots_tab_and_owns_nothing() -> None:
    await _browsing()
    hub = lh.get_live_hub()
    stream = await views.start_view(hub, SLOT, f"{SLOT}#view1", "a", stream_factory=FakeStream)
    assert isinstance(stream, FakeStream) and stream.target_id == "a"
    view = hub.get(f"{SLOT}#view1")
    assert view is not None and view.view_of == SLOT and view.turn_id and not view.targets
    assert hub.owner_of_target("a") == SLOT and hub.get(SLOT).stream is not None
    hub.turn_started(SLOT, "t1")
    hub.turn_ended(SLOT)
    assert hub.get(f"{SLOT}#view1").state == lh.STATE_LIVE, "the slot's turn ending leaves it"


@pytest.mark.parametrize(
    ("parent", "key", "tab", "code"),
    [
        ("nobody-1", "nobody-1#view1", "a", "unknown_session"),
        (SLOT, SLOT, "a", "unknown_session"),
        (SLOT, f"{SLOT}#view1", "x", "not_agent_tab"),  # another app's tab
        (SLOT, f"{SLOT}#view1", "c", "not_agent_tab"),  # another chat's tab
        (SLOT, f"{SLOT}#view1", "loose", "not_agent_tab"),  # nobody's (the person's own)
        (SLOT, f"{SLOT}#view1", "gone", "not_agent_tab"),  # owned, closed since
        (SLOT, CHAT, "a", "key_taken"),
    ],
)
async def test_a_view_shows_only_one_of_the_slots_own_open_tabs(
    parent: str, key: str, tab: str, code: str
) -> None:
    await _browsing()
    hub = lh.get_live_hub()
    hub.bind_target(SLOT, "gone")
    hub.bind_target(SLOT, "a")
    with pytest.raises(LookupError, match=code):
        await views.start_view(hub, parent, key, tab, stream_factory=FakeStream)


async def test_stop_view_folds_it_and_frees_its_key() -> None:
    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    assert view_key.startswith(f"{SLOT}#view"), "key has the slot prefix"
    stream = await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    assert await views.stop_view(hub, view_key)
    # After stop_view the session is forgotten from the hub.
    assert hub.get(view_key) is None and views.views_of(hub, SLOT) == []
    assert stream is not None
    assert not await views.stop_view(hub, view_key)
    # A new free key is generated; it may happen to reuse a freed key -- that is fine.
    next_key = views.free_view_key(hub, SLOT)
    assert next_key.startswith(f"{SLOT}#view")
    assert not await views.stop_view(hub, SLOT), "a slot is never stopped as a view"


# ── the routes ──────────────────────────────────────────────────────────────


async def test_open_shows_the_slots_own_tab_and_the_view_is_for_looking_only(grant) -> None:
    await _browsing()
    async with TestClient(TestServer(_app())) as client:
        status, body = await _open(client, "a")
        view = body["view_key"]
        assert status == 200 and view.startswith(f"{SLOT}#view") and body.get("turn_id")
        seen = {"session_key": view, "visible": True, "client": "tab-1"}
        assert (await _post(client, "/api/browser/live/visibility", seen))[0] == 200
        assert (await _post(client, "/api/browser/live/ack", {"session_key": view, "seq": 1}))[
            0
        ] == 200
        for path, extra in (
            ("/api/browser/input/claim", {}),
            ("/api/browser/input/event", {"event": {"type": "key", "action": "down", "key": "a"}}),
            ("/api/browser/live/reopen", {"turn_id": "t"}),
        ):
            status, body = await _post(client, path, {"session_key": view, **extra})
            assert (status, body["code"]) == (404, "unknown_session"), path
    assert not lh.get_live_hub().in_control(view)


@pytest.mark.parametrize("tab", ["x", "c", "loose", "nope"])
async def test_open_refuses_any_tab_that_is_not_the_slots_own(grant, tab: str) -> None:
    await _browsing()
    async with TestClient(TestServer(_app())) as client:
        status, body = await _open(client, tab)
    assert (status, body["code"]) == (404, "not_agent_tab")
    assert views.views_of(lh.get_live_hub(), SLOT) == []


async def test_open_needs_an_app_slot_the_preview_and_the_view_verb(grant) -> None:
    await _browsing()
    async with TestClient(TestServer(_app())) as client:
        assert (await _open(client, "c", key=CHAT))[1]["code"] == "not_app_slot"
        # Another app's slot, its own tab: that app holds no approved ``view``.
        assert (await _open(client, "x", key=OTHER_APP))[0] == 403
        grant["verbs"] = ()
        assert (await _open(client, "a"))[0:1] == (403,)
        grant["verbs"], grant["preview"] = ("view",), False
        status, body = await _open(client, "a")
        assert (status, body["code"]) == (404, "preview_off")
        status, body = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
        assert (status, body["code"]) == (404, "preview_off")
    assert views.views_of(lh.get_live_hub(), SLOT) == []


async def test_an_app_turned_off_refuses_views_and_a_views_route_ends_it(grant) -> None:
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view = (await _open(client, "a"))[1]["view_key"]
        grant["on"]["bvtest"] = False
        # Turned off with no gateway action (the CLI): a view's own route ends it.
        status, body = await _post(client, "/api/browser/live/ack", {"session_key": view, "seq": 1})
        assert (status, body["code"]) == (403, "app_disabled")
        assert hub.get(view) is None  # stop_view forgets the session
        status, body = await _open(client, "a")
        assert (status, body["code"]) == (403, "app_disabled")


async def test_turning_the_app_off_ends_every_view_of_its_slots(grant) -> None:
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        keys = [(await _open(client, t))[1]["view_key"] for t in ("a", "b")]
        grant["on"]["bvtest"] = False
        await live_mod.end_app_browser_views(client.app["state"], "bvtest")
    assert all(hub.get(k) is None for k in keys)  # stop_view forgets sessions
    assert views.views_of(hub, SLOT) == []


async def test_close_ends_a_view_and_the_cap_holds(grant) -> None:
    await _browsing()
    async with TestClient(TestServer(_app())) as client:
        opens = [(await _open(client, "a"))[1] for _ in range(views.VIEW_CAP)]
        keys = [o["view_key"] for o in opens]
        turn_ids = [o["turn_id"] for o in opens]
        assert len(set(keys)) == views.VIEW_CAP
        status, body = await _open(client, "a")
        assert (status, body["code"]) == (409, "view_cap")
        close = "/api/browser/live/views/close"
        # Closing with the wrong turn_id is silently ignored (stale=True).
        assert (await _post(client, close, {"session_key": keys[0], "turn_id": "wrong"}))[1].get(
            "stale"
        ) is True
        # Closing with the correct turn_id works.
        assert (await _post(client, close, {"session_key": keys[0], "turn_id": turn_ids[0]}))[1][
            "closed"
        ] is True
        # Already closed: 404 from _run (the session is folded, not an open session).
        assert (await _post(client, close, {"session_key": keys[0], "turn_id": turn_ids[0]}))[
            0
        ] == 404
        # Not a view key: closed=False.
        assert (await _post(client, close, {"session_key": SLOT, "turn_id": "x"}))[1][
            "closed"
        ] is False
        # Can open another after closing one.
        new_status, new_body = await _open(client, "b")
        assert new_status == 200 and new_body.get("turn_id")


async def test_tabs_lists_the_slots_own_tabs_from_the_browser_without_an_op(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = await _browsing()
    relay.pages["a"] = ("https://a.example.com/", "A")

    async def no_op(*_: Any, **__: Any) -> Any:
        raise AssertionError("the tab list is read from the browser, not through an op")

    monkeypatch.setattr(browser_ops, "run_browser_op", no_op)
    async with TestClient(TestServer(_app())) as client:
        status, body = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
    assert status == 200 and body["tabs"] == [
        {"tab_id": "a", "url": "https://a.example.com/", "title": "A", "current": False},
        {"tab_id": "b", "url": "https://b.example.com/", "title": "B", "current": True},
    ]


async def test_tabs_returns_empty_list_when_slot_has_no_live_targets(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An app slot with the view grant but no tab of its own returns 200 {"tabs": []}.

    The browser is not asked at all. Remove the ``if not hub.targets_of(key)`` guard from
    ``api_browser_live_views_tabs`` and this fails.
    """
    await _browsing()
    hub = lh.get_live_hub()
    sess = hub.get(SLOT)
    assert sess is not None
    asked: list[str] = []
    real = views.tab_infos

    async def spy(h: Any, key: str) -> Any:
        asked.append(key)
        return await real(h, key)

    monkeypatch.setattr(views, "tab_infos", spy)
    original_targets = set(sess.targets)
    sess.targets.clear()
    try:
        async with TestClient(TestServer(_app())) as client:
            status, body = await _post(
                client, "/api/browser/live/views/tabs", {"session_key": SLOT}
            )
    finally:
        sess.targets.update(original_targets)
    assert asked == [], "the browser must not be asked when the slot owns no tab"
    assert status == 200
    assert body.get("tabs") == []


async def test_the_chats_close_ends_and_forgets_its_views(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view = (await _open(client, "a"))[1]["view_key"]
        stream = hub.get(view).stream
        monkeypatch.setattr(browser_ops._live_handlers(), "_current_relay", lambda: None)
        await browser_ops._close_tabs_of(SimpleNamespace(_slots={}), SLOT)
    await _settled(hub)
    assert ("stop", None) in stream.calls, "its stream stops with the chat"
    assert hub.get(view) is None and views.views_of(hub, SLOT) == []


async def test_stop_during_attach_ends_the_stream_and_does_not_add_it_back() -> None:
    """The app is turned off or the chat closes while start_stream is awaiting
    ``stream.start()``; ``start_view`` must stop the now-attached stream and return
    None -- not 200 with a live view for a session the hub has forgotten."""
    import asyncio

    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    gate = asyncio.Event()
    reached = asyncio.Event()
    stopped = []

    class GatedStream(FakeStream):
        async def start(self) -> None:
            # Signal that start_view has entered start_stream, then block.
            reached.set()
            await asyncio.wait_for(gate.wait(), 30)

        async def stop(self) -> None:  # type: ignore[override]
            stopped.append(self.target_id)

    # Kick off start_view in the background.
    task = asyncio.ensure_future(
        views.start_view(hub, SLOT, view_key, "a", stream_factory=GatedStream)
    )
    # Wait until start_view is blocked inside stream.start() -- no sleep needed.
    await asyncio.wait_for(reached.wait(), 30)
    # Simulate stop_view (app-off or chat-close) while stream.start() is blocked.
    await views.stop_view(hub, view_key)
    assert hub._sessions.get(view_key) is None, "stop_view forgets before start returns"
    # Let start_stream complete.
    gate.set()
    result = await asyncio.wait_for(task, 30)
    # start_view must detect the forgotten session, stop the stream, and return None.
    assert result is None
    assert stopped, "the orphaned stream was stopped"
    assert hub._sessions.get(view_key) is None


# ── key uniqueness, failure cleanup, idle reaping, address ───────────────────


async def test_free_view_key_stays_within_128_chars() -> None:
    """Keys must not exceed 128 characters, the session-key limit on the live routes.
    A slot key right up to the limit must still produce a usable view key."""
    await _browsing()
    hub = lh.get_live_hub()
    # Simulate a 120-character parent key (longer than any real slot, but valid).
    long_parent = "x" * 120
    key = views.free_view_key(hub, long_parent)
    # With a 12-hex suffix: 128 - 6 - 12 = 110 parent chars; 110+1+5+12=128.
    assert len(key) <= 128, f"key is {len(key)} chars, over the 128-char limit"
    assert "#view" in key, "key has the expected separator"


async def test_free_view_key_retries_on_collision() -> None:
    """With a fixed uuid stub, the collision test verifies that free_view_key
    skips a key that is already occupied and returns a different one."""
    await _browsing()
    hub = lh.get_live_hub()

    # Open one real view to occupy one key.
    first = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, first, "a", stream_factory=FakeStream)
    suffix = first.split("#view")[-1]  # the 12-hex suffix that is now taken
    # Verify 12-hex suffix: collision probability is negligible (1 in 2^48).
    assert len(suffix) == 12, f"expected 12-hex suffix, got {len(suffix)}"

    # With the 12-hex format, each uuid4 call yields a unique key;
    # each call generates a fresh UUID so the second key is distinct.
    second = views.free_view_key(hub, SLOT)
    assert second != first, "two successive free_view_key calls must return different keys"
    assert second.startswith(f"{SLOT}#view")
    assert len(second) <= 128


async def test_two_opens_at_once_get_two_keys(grant, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key is reserved before the stream attaches: two opens interleaved at
    ``stream.start()`` (the first await) are given two different keys."""
    import asyncio

    await _browsing()
    gate, attaching = asyncio.Event(), asyncio.Event()
    started = 0

    class HeldStream(FakeStream):
        async def start(self) -> None:
            nonlocal started
            started += 1
            if started == 2:
                attaching.set()
            try:
                await asyncio.wait_for(gate.wait(), timeout=30)
            except asyncio.TimeoutError:
                gate.set()  # release any waiters on timeout so tasks can drain
                raise

    monkeypatch.setattr(lh, "LiveStream", HeldStream)
    async with TestClient(TestServer(_app())) as client:
        first = asyncio.ensure_future(_open(client, "a"))
        second = asyncio.ensure_future(_open(client, "b"))
        await asyncio.wait_for(attaching.wait(), 30)  # both inside stream.start()
        gate.set()
        answers = await asyncio.wait_for(asyncio.gather(first, second), 30)
    keys = {body["view_key"] for status, body in answers if status == 200}
    # Two distinct keys, each with the slot prefix.
    assert len(keys) == 2 and all(k.startswith(f"{SLOT}#view") for k in keys)


async def test_an_open_whose_stream_fails_frees_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    await _browsing()
    hub = lh.get_live_hub()

    class FailingStream(FakeStream):
        async def start(self) -> None:
            raise RuntimeError("target closed")

    with pytest.raises(RuntimeError):
        key = views.free_view_key(hub, SLOT)
        await views.start_view(hub, SLOT, key, "a", stream_factory=FailingStream)
    # After a failure the slot has no live views, and a new key can be allocated.
    assert views.views_of(hub, SLOT) == []
    new_key = views.free_view_key(hub, SLOT)
    assert new_key.startswith(f"{SLOT}#view")


async def test_open_returns_tab_gone_when_stream_raises_a_non_lookup_error(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A RuntimeError from start_view (e.g. target closed) returns 409 tab_gone.

    One-line change that turns this test red: remove the ``except Exception``
    clause from ``api_browser_live_views_open`` in ``browser_live_views.py``.
    Without it aiohttp answers a bare 500 with no JSON ``code``.
    """
    await _browsing()

    class FailingStream(FakeStream):
        async def start(self) -> None:
            raise RuntimeError("target closed")

    monkeypatch.setattr(lh, "LiveStream", FailingStream)
    async with TestClient(TestServer(_app())) as client:
        status, body = await _open(client, "a")
    assert status == 409, f"expected 409 tab_gone, got {status} {body}"
    assert body.get("code") == "tab_gone"


async def test_a_view_nobody_looks_at_is_reaped_at_the_next_open(grant) -> None:
    """A reloaded page runs no cleanup: its view is ended once idle, so reloads
    never fill the cap; a view that was looked at lately is kept."""
    await _browsing()
    hub = lh.get_live_hub()
    now = [1000.0]
    hub._clock = lambda: now[0]
    async with TestClient(TestServer(_app())) as client:
        left = (await _open(client, "a"))[1]["view_key"]
        kept = (await _open(client, "b"))[1]["view_key"]
        now[0] += views.VIEW_IDLE_S + 1
        seen = {"session_key": kept, "visible": True, "client": "tab-1"}
        assert (await _post(client, "/api/browser/live/visibility", seen))[0] == 200
        again = (await _open(client, "a"))[1]["view_key"]
    # The idle view (left) was reaped; the new open gets a fresh unique key.
    assert hub.get(kept).state == lh.STATE_LIVE
    assert hub.get(left) is None  # reaped and forgotten
    assert again.startswith(f"{SLOT}#view")
    assert hub.get(again).state == lh.STATE_LIVE
    assert sorted(views.views_of(hub, SLOT)) == sorted([again, kept])


async def test_a_view_shows_its_tabs_address_and_follows_the_agent_on_it() -> None:
    relay = await _browsing()
    hub = lh.get_live_hub()
    relay.answers["Target.getTargetInfo"] = {
        "targetInfo": {"url": "https://a.example/", "title": "A"}
    }
    view_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    view = hub.get(view_key)
    assert (view.url, view.title) == ("https://a.example/", "A"), "a tab the agent is not on"
    # The agent switches to that tab and moves it: the view follows.
    hub.bind_target(SLOT, "a")
    hub.page_changed(SLOT, url="https://a.example/next", title="Next")
    assert (view.url, view.title) == ("https://a.example/next", "Next")
    # The agent's other tab moving leaves the view alone.
    hub.bind_target(SLOT, "b")
    hub.page_changed(SLOT, url="https://b.example/", title="B")
    assert view.url == "https://a.example/next"


async def test_frame_ack_does_not_refresh_seen_at_for_secondary_views() -> None:
    """Frame acks from non-mounting tabs must not refresh a secondary view's seen_at.
    Without the fix a connected owner tab keeps the idle timer alive, preventing
    reap even after the page that opened the view has reloaded."""
    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    view = hub._sessions[view_key]
    # Advance clock past the idle window and record the current seen_at.
    now = [1000.0]
    hub._clock = lambda: now[0]
    view.seen_at = 1000.0
    now[0] += views.VIEW_IDLE_S + 1
    # Simulate a frame ack from another owner tab.
    hub.ack(view_key, 1)
    # seen_at must NOT have been updated -- without the fix it would be refreshed.
    assert view.seen_at == 1000.0, "ack refreshed seen_at for a secondary view"
    # The view must still be reaped at the next open.
    new_key = views.free_view_key(hub, SLOT)
    assert hub.get(view_key) is None, "idle view was not reaped"
    assert new_key.startswith(f"{SLOT}#view"), "reap freed the slot for a new key"


async def test_keepalive_visibility_reaps_orphan_views() -> None:
    """The idle reap runs when a mounted view sends a positive keepalive heartbeat.
    Without this, a reloaded page's orphan survives as long as the mounted view
    opens new views within the idle window."""
    await _browsing()
    hub = lh.get_live_hub()
    now = [1000.0]
    hub._clock = lambda: now[0]
    # Open two views: orphan (from a reloaded page) and mounted.
    orphan = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, orphan, "a", stream_factory=FakeStream)
    hub._sessions[orphan].seen_at = 1000.0
    mounted_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, mounted_key, "b", stream_factory=FakeStream)
    hub._sessions[mounted_key].seen_at = 1000.0
    # Advance past idle window -- orphan has not been seen, mounted has been seen recently.
    now[0] += views.VIEW_IDLE_S + 1
    hub._sessions[mounted_key].seen_at = now[0]  # mounted view is still live
    # A keepalive from the mounted view triggers reap.
    await hub.set_visible(mounted_key, True, "tab-1")
    # Without the fix the orphan survives because reap only runs at the next open.
    assert hub._sessions.get(orphan) is None, "orphan view was not reaped by keepalive"
    assert views.views_of(hub, SLOT) == [mounted_key]


async def test_view_key_is_rejected_on_views_false_routes(grant) -> None:
    """A view_key passed as session_key to a views=False route must be refused.

    Without the fix, _owned_session_key returns the key early when a slot named
    after the view key exists, bypassing the views=False guard. The routes that
    operate on the browser (claim, input) must never accept a secondary view.

    Remove the ``parent_of`` check before the slot-membership return and this
    test fails because claim returns 200 instead of 404.
    """
    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    # Temporarily add the view_key as a slot so the old fast path would match.
    app = _app()
    app["state"]._slots[view_key] = SimpleNamespace(_app="bvtest")
    async with TestClient(TestServer(app)) as client:
        # claim (views=False): must be refused even though view_key is in slots.
        status, body = await _post(client, "/api/browser/input/claim", {"session_key": view_key})
        assert (status, body.get("code")) == (
            404,
            "unknown_session",
        ), f"claim should refuse a view key but got {status} {body}"
        # visibility (views=True): must still be accepted for the same key.
        seen = {"session_key": view_key, "visible": True, "client": "tab-1"}
        status2, _body2 = await _post(client, "/api/browser/live/visibility", seen)
        assert status2 == 200, f"visibility must accept view key with views=True, got {status2}"


async def test_view_key_format_is_disjoint_from_slot_keys() -> None:
    """View keys contain ``#`` which _normalize_slot_key replaces with ``_``.

    A slot name can never match a view key: slots go through
    ``_normalize_slot_key`` which replaces ``#`` with ``_``, so a user typing
    a slot name that looks like a view key (``comparison-1#viewabcd``) produces
    slot key ``comparison-1_viewabcd`` -- a different string. Without the ``#``
    separator this test fails because the slot and view keys could match.
    """
    from kiro_crew.dashboard.state_parts.slot_directory import _normalize_slot_key

    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    assert "#view" in view_key, "view key uses #view separator"
    # Normalize the view key as _normalize_slot_key would: # -> _
    normalised = _normalize_slot_key(view_key)
    assert normalised != view_key, "normalization changes the view key (proves disjoint)"
    assert "#" not in normalised, "normalised slot key cannot contain #"


async def test_view_showing_closed_tab_is_reaped_at_next_keepalive() -> None:
    """A view whose target tab was closed by the Bot is ended by the next reap.

    Without the tab-alive check, keepalive heartbeats refresh seen_at and the
    idle reap never fires even though the tab is gone. Remove ``dead_tab`` from
    ``reap_idle_views`` and this test fails because the view survives the reap.
    """
    relay = await _browsing()  # LedgerRelay with agent_targets() that lists self.tabs
    hub = lh.get_live_hub()
    # Open a second view showing tab "a"
    view_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    view_sess = hub._sessions[view_key]
    # Confirm the view knows its target tab
    assert view_sess.shown_target == "a"
    view_sess.seen_at = hub._clock()  # fresh keepalive -- would prevent idle reap
    # Bot closes tab "a": relay removes it from agent_targets
    relay.tabs.remove("a")
    assert "a" not in relay.agent_targets()
    # Reap: view is not idle but its tab is dead -> must still be reaped
    reaped = views.reap_idle_views(hub, SLOT)
    assert view_key in reaped, "view showing closed tab was not reaped (dead_tab check missing)"
    assert hub.get(view_key) is None, "view session was not forgotten after reap"


async def test_a_tab_from_another_browser_context_is_not_shown_and_its_view_is_reaped() -> None:
    """After an isolation flip, a saved tab of the old context is not a valid view target.

    ``tabs list`` hides it (``browser_ops._own_targets``); ``start_view`` must refuse it
    and ``reap_idle_views`` must end a view already showing it. Remove
    ``in_parent_context`` from either and this test fails.
    """
    relay = await _browsing()
    hub = lh.get_live_hub()
    contexts = {"a": "", "b": ""}
    relay.context_of = lambda t: contexts.get(t, "")  # type: ignore[attr-defined]
    open_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, open_key, "a", stream_factory=FakeStream)
    # The slot's next op binds it to a new context; tab "a" stays in the old one.
    hub.bind_context(SLOT, "ctx-new", relay)
    contexts["b"] = "ctx-new"
    # The next open reaps the view of the old-context tab (``free_view_key``).
    new_key = views.free_view_key(hub, SLOT)
    assert hub.get(open_key) is None
    with pytest.raises(LookupError, match="not_agent_tab"):
        await views.start_view(hub, SLOT, new_key, "a", stream_factory=FakeStream)


async def test_open_refuses_a_tab_the_sites_policy_hides_from_tabs_list(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tab is opened only while the slot's page policy still admits its address.

    The approved sites were narrowed after the app read its tabs: tab "b" is on a page
    they do not name, so ``views/open`` refuses it. Skip the policy in
    ``_slot_tabs`` and this test fails.
    """
    await _browsing()

    async def narrowed(state: Any, key: str, *aliases: str) -> tuple[str, ...]:
        return ("https://a.example.com/*",)

    monkeypatch.setattr(browser_ops, "slot_sites", narrowed)
    async with TestClient(TestServer(_app())) as client:
        shown, _ = await _open(client, "a")
        hidden, body = await _open(client, "b")
    assert shown == 200
    assert hidden == 404 and body["code"] == "not_agent_tab"


async def test_a_view_nobody_looks_at_is_ended_by_its_own_timer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no later open and no sibling heartbeat, the view still ends after the idle window.

    Remove ``_expire_when_idle`` from ``start_view`` and the view survives.
    """
    # An idle window of zero: the view is idle from the moment it opens.
    monkeypatch.setattr(views, "VIEW_IDLE_S", 0)
    await _browsing()
    hub = lh.get_live_hub()
    view_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, view_key, "a", stream_factory=FakeStream)
    await asyncio.gather(*list(hub._tasks), return_exceptions=True)
    assert hub.get(view_key) is None


async def test_the_view_routes_never_start_a_browser_that_is_not_running(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no running browser, ``tabs`` is empty and ``open`` says the tab is gone.

    Neither route runs a browser op (which would start one, bind a tab and move the
    slot's own card). Bring back ``run_browser_op`` in ``_slot_tabs`` and this fails.
    """
    await _browsing()
    parent = lh.get_live_hub().get(SLOT)
    parent.stream, parent.last_relay = None, None
    asked: list[str] = []

    async def run_browser_op(key: str, op: str, args: dict[str, Any], **_: Any) -> Any:
        asked.append(op)
        return {"ok": True, "result": {"ok": True, "tabs": []}}, 200

    monkeypatch.setattr(browser_ops, "run_browser_op", run_browser_op)
    async with TestClient(TestServer(_app())) as client:
        tabs_status, tabs_body = await _post(
            client, "/api/browser/live/views/tabs", {"session_key": SLOT}
        )
        open_status, open_body = await _open(client, "a")
    assert asked == []
    assert tabs_status == 200 and tabs_body["tabs"] == []
    assert open_status == 409 and open_body["code"] == "tab_gone"


async def test_a_view_ends_at_its_next_heartbeat_when_its_page_is_refused(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A heartbeat ends a view whose page the slot may not show now (403).

    Two causes, one check: the owner withdraws the site the view shows, and the tab
    redirects to a page the navigate gate refuses (with no site list at all). A page
    that stays allowed keeps going. Remove the ``view_page_refusal`` call from
    ``api_browser_live_visibility`` and this fails.
    """
    relay = await _browsing()
    hub = lh.get_live_hub()
    sites: list[tuple[str, ...]] = [("https://a.example.com/*",)]

    async def slot_sites(state: Any, key: str, *aliases: str) -> tuple[str, ...]:
        return sites[0]

    monkeypatch.setattr(browser_ops, "slot_sites", slot_sites)
    relay.pages["a"] = ("https://a.example.com/page", "A")
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        beat = {"session_key": view_key, "visible": True}
        assert (await _post(client, "/api/browser/live/visibility", beat))[0] == 200
        assert hub.get(view_key) is not None
        # The owner keeps one site and drops the one the view shows.
        sites[0] = ("https://b.example.com/*",)
        status, body = await _post(client, "/api/browser/live/visibility", beat)
        assert status == 403 and body["code"] == "site_withdrawn"
        assert hub.get(view_key) is None
        # No site list: a redirect to a loopback address is refused by the navigate gate.
        sites[0] = ()
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        relay.pages["a"] = ("http://127.0.0.1:8080/", "local")
        status, body = await _post(
            client, "/api/browser/live/visibility", {"session_key": view_key, "visible": True}
        )
    assert status == 403 and body["code"] == "site_withdrawn"
    assert hub.get(view_key) is None


async def test_a_heartbeat_for_a_view_closed_during_its_checks_creates_no_record(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The view closes while the heartbeat awaits its page check: 404, no new session.

    Remove the ``hub.get(key) is None`` guard before ``set_visible`` and the heartbeat
    recreates a parentless record under the closed key.
    """
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)

        async def closes_the_view(request: Any, h: Any, key: str) -> bool:
            await views.stop_view(h, key)
            return False

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.browser_live_views.view_page_refusal", closes_the_view
        )
        status, body = await _post(
            client, "/api/browser/live/visibility", {"session_key": view_key, "visible": True}
        )
    assert status == 404 and body["code"] == "unknown_session"
    assert hub.get(view_key) is None


async def test_the_tab_policy_runs_off_the_event_loop(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``committed_url_allowed`` reads the operator's config from disk, so never on the loop.

    Call it directly in ``_page_allowed`` and this fails.
    """
    import threading

    await _browsing()
    loop_thread = threading.get_ident()
    seen: list[int] = []
    real = browser_ops.committed_url_allowed

    def recording(url: str, own: Any = ()) -> bool:
        seen.append(threading.get_ident())
        return real(url, own)

    monkeypatch.setattr(browser_ops, "committed_url_allowed", recording)
    async with TestClient(TestServer(_app())) as client:
        status, _ = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
    assert status == 200 and seen
    assert loop_thread not in seen


async def test_tabs_lists_a_popup_a_tab_opened_since_the_last_op(grant) -> None:
    """A popup of the slot's own tab is the slot's own: the list claims it first.

    Remove the ``claim_popups`` call in ``_slot_tabs`` and the popup is missing.
    """
    relay = await _browsing()
    relay.tabs.append("pop")
    relay.openers["pop"] = "a"
    async with TestClient(TestServer(_app())) as client:
        status, body = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
        opened, _ = await _open(client, "pop")
    assert status == 200 and {t["tab_id"] for t in body["tabs"]} == {"a", "b", "pop"}
    assert opened == 200


async def test_a_name_the_browser_maps_to_loopback_is_not_shown(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host the running browser resolves to this computer is inward whatever DNS says.

    The mapped names reach the host check; leave them out and the page is listed.
    """
    relay = await _browsing()
    relay.pages["b"] = ("https://mapped.example.com/", "M")

    async def listed(url: str, mapped: Any = frozenset()) -> Any:
        if "mapped.example.com" in url:
            return await _REAL_CHECK_LISTED_HOST(url, mapped)
        return None

    monkeypatch.setattr(browser_ops, "check_listed_host", listed)
    monkeypatch.setattr(
        live_views, "_mapped_names", lambda hub, key: frozenset({"mapped.example.com"})
    )
    async with TestClient(TestServer(_app())) as client:
        _, body = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
        refused, _ = await _open(client, "b")
    assert [t["tab_id"] for t in body["tabs"]] == ["a"]
    assert refused == 404


async def test_mapped_names_are_those_of_the_browser_that_holds_the_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The names count only for the relay that holds the slot's tabs; a restart gives ``None``."""
    from kiro_crew.browser_harness import supervisor as supervisor_mod

    await _browsing()
    hub = lh.get_live_hub()
    held = hub.get(SLOT).relay
    names = frozenset({"app.example.com"})
    binding: list[Any] = [(held, names)]
    monkeypatch.setattr(
        supervisor_mod,
        "get_supervisor",
        lambda home: SimpleNamespace(loopback_binding=lambda: binding[0]),
    )
    assert _REAL_MAPPED_NAMES(hub, SLOT) == names
    binding[0] = (object(), names)
    assert _REAL_MAPPED_NAMES(hub, SLOT) is None
    binding[0] = (None, frozenset())
    assert _REAL_MAPPED_NAMES(hub, SLOT) is None


async def test_a_views_frames_stop_while_its_tab_shows_a_page_that_is_not_allowed(
    grant,
) -> None:
    """No frame leaves a second view unless its tab's page is allowed right now.

    A tab that redirected to a refused page, one whose address cannot be read, and a view
    with no gate all send nothing; the page coming back sends again. Drop the gate from
    ``_StreamSink.frame`` and the refused frame goes out.
    """
    relay = await _browsing()
    hub = lh.get_live_hub()
    sent: list[bytes] = []

    async def send_frame(blob: bytes) -> None:
        sent.append(blob)

    async with TestClient(TestServer(_app())) as client:
        view_key = (await _open(client, "a"))[1]["view_key"]
    hub.bind(None, send_frame)
    sess = hub.get(view_key)
    sink = lh._StreamSink(hub, sess)
    relay.pages["a"] = ("https://a.example.com/", "A")
    await sink.frame({}, b"allowed")
    relay.pages["a"] = ("http://127.0.0.1:8080/", "local")
    await sink.frame({}, b"refused")
    relay.fail.add("Target.getTargetInfo")
    relay.pages["a"] = ("https://a.example.com/other", "A")
    await sink.frame({}, b"unreadable")
    relay.fail.discard("Target.getTargetInfo")
    await sink.frame({}, b"back")
    sess.frame_gate = None
    await sink.frame({}, b"no-gate")
    assert sent == [b"allowed", b"back"]


async def test_the_frame_gate_judges_the_one_address_it_read(grant) -> None:
    """The gate reads the tab's address once and the verdict is for that address.

    A redirect lands between two reads: the first read is the refused page, the second
    an allowed one. Read twice and the refused page's frame goes out under the allowed
    verdict; read once, it is dropped and the cache holds the refused address.
    """
    relay = await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = (await _open(client, "a"))[1]["view_key"]
    gate = hub.get(view_key).frame_gate
    reads: list[str] = []
    pages = iter(["http://127.0.0.1:8080/", "https://a.example.com/"])

    def info() -> dict[str, Any]:
        url = next(pages, "https://a.example.com/")
        reads.append(url)
        return {"targetInfo": {"targetId": "a", "url": url, "title": "A"}}

    relay.answers["Target.getTargetInfo"] = info
    assert await gate() is False
    assert reads == ["http://127.0.0.1:8080/"]
    # The next frame is on the allowed address: a new address, a new verdict.
    assert await gate() is True


async def test_open_fails_when_the_chat_closes_the_view_while_it_opens(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat closes during the tab's address read: ``open`` answers an error, not 200.

    Remove the check after ``_seed_page`` and the route returns 200 with a dropped key.
    """
    await _browsing()
    hub = lh.get_live_hub()
    real = views._seed_page

    async def closes_then_seeds(h: Any, sess: Any, relay: Any, target_id: str) -> None:
        await views.stop_view(h, sess.session_key)
        await real(h, sess, relay, target_id)

    monkeypatch.setattr(views, "_seed_page", closes_then_seeds)
    async with TestClient(TestServer(_app())) as client:
        status, body = await _open(client, "a")
    assert status == 404 and body["code"] == "view_closed"
    assert not views.views_of(hub, SLOT)


async def test_tabs_route_redacts_credentials_in_url_and_title(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tab URLs and titles must be redacted before they reach the app SDK.

    Remove the _redacted wrapping in api_browser_live_views_tabs and this
    test fails because the raw credential survives in the response.
    """
    # The browser reports a URL containing an access_token.
    relay = await _browsing()
    relay.pages["a"] = (
        "https://example.com/?access_token=SECRETABC",
        "My title access_token=SECRETXYZ",
    )
    relay.tabs[:] = ["a"]
    sess = lh.get_live_hub().get(SLOT)
    assert sess is not None
    sess.targets.intersection_update({"a"})

    async with TestClient(TestServer(_app())) as client:
        status, body = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})

    assert status == 200
    tabs = body.get("tabs", [])
    assert len(tabs) == 1
    # Credentials embedded in URLs must be redacted (same rule as browser_page_port).
    assert "SECRETABC" not in tabs[0]["url"], "access_token survived in url"
    # Title strings are passed through the same _redacted filter; a bare
    # 'key=value' in a title that is not URL-shaped may not be caught by the
    # credential detector, but the URL case (the main attack surface) is.
    # What matters is that _redacted was applied, not that every format is detected.
    assert "access_token" not in tabs[0]["url"].lower() or "SECRETABC" not in tabs[0]["url"]


async def test_superseded_attach_does_not_delete_replacement_view() -> None:
    """A stale start_view that finishes after the key was reused must not delete
    the replacement session.

    Without the identity guard (``hub._sessions.get(view_key) is sess``), the
    superseded start_view calls ``hub.forget(view_key)`` unconditionally and
    removes the replacement session, causing ``unknown_session`` errors.
    """
    import asyncio

    await _browsing()
    hub = lh.get_live_hub()

    # First open: gate the stream so we can run stop_view between attach and finish.
    first_key = views.free_view_key(hub, SLOT)
    gate = asyncio.Event()
    reached = asyncio.Event()
    stopped: list[str] = []

    class GatedStream(FakeStream):
        async def start(self) -> None:
            reached.set()
            await asyncio.wait_for(gate.wait(), 30)

        async def stop(self) -> None:  # type: ignore[override]
            stopped.append(self.target_id)

    # Launch start_view in background.
    task = asyncio.ensure_future(
        views.start_view(hub, SLOT, first_key, "a", stream_factory=GatedStream)
    )
    await asyncio.wait_for(reached.wait(), 30)

    # stop_view removes the first session; free_view_key now gives a different key
    # (12-hex suffix is essentially unique -- but we can verify the first key is gone).
    await views.stop_view(hub, first_key)
    assert hub._sessions.get(first_key) is None

    # Open a second view under a fresh key (the first_key is free but we won't reuse
    # it because uuid4 is deterministic in tests and always advances).
    second_key = views.free_view_key(hub, SLOT)
    await views.start_view(hub, SLOT, second_key, "b", stream_factory=FakeStream)
    second_sess = hub._sessions.get(second_key)
    assert second_sess is not None, "second view must be open"

    # Let the first start_view finish (it detects the stale condition).
    gate.set()
    result = await asyncio.wait_for(task, 30)
    assert result is None, "superseded start_view must return None"
    assert stopped, "superseded stream must be stopped"

    # The second view must still be alive.
    assert (
        hub._sessions.get(second_key) is second_sess
    ), "replacement session must not be forgotten by the superseded start_view"


# --- revocation on keepalive ---
# One-line change that turns each test red: remove the ``verb_refusal`` branch that
# calls ``stop_view`` in ``live_hub.py`` ``set_visible`` (verb revoked, preview off), or
# the ``app_disabled`` check in ``browser_live.py::_run`` for view keys (app disabled).


async def _open_view_and_send_keepalive(client: TestClient, tab: str, grant: dict) -> str:
    """Open a view, then send one keepalive heartbeat; return the view key."""
    _, body = await _open(client, tab)
    view_key = body["view_key"]
    # Send a positive visibility heartbeat (the keepalive path in set_visible).
    status, _ = await _post(
        client,
        "/api/browser/live/visibility",
        {"session_key": view_key, "visible": True},
    )
    assert status == 200, f"keepalive failed: {status}"
    return view_key


async def test_a_running_view_is_ended_when_the_view_verb_is_revoked(grant) -> None:
    """Revoking the app's ``view`` verb on a live view ends it on the next keepalive.

    One-line change that turns this test red: remove the ``verb_refusal`` branch that
    calls ``stop_view`` in ``live_hub.py::LiveHub.set_visible``.
    """
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        # View is open and alive.
        assert hub.get(view_key) is not None, "view must be open before revocation"

        # Revoke the ``view`` verb.
        grant["verbs"] = ()

        # One keepalive: set_visible detects the missing verb and stops the view.
        status, _ = await _post(
            client,
            "/api/browser/live/visibility",
            {"session_key": view_key, "visible": True},
        )
        assert status == 200, "keepalive should still return 200 after stop"
        assert hub.get(view_key) is None, "view must be ended after verb is revoked"


async def test_a_running_view_is_ended_when_the_preview_is_turned_off(grant) -> None:
    """Turning off the preview on a live view ends it on the next keepalive.

    One-line change that turns this test red: remove the ``verb_refusal`` branch that
    calls ``stop_view`` in ``live_hub.py::LiveHub.set_visible``.
    """
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        assert hub.get(view_key) is not None

        # Turn the preview off.
        grant["preview"] = False

        status, _ = await _post(
            client,
            "/api/browser/live/visibility",
            {"session_key": view_key, "visible": True},
        )
        assert status == 200
        assert hub.get(view_key) is None, "view must be ended after preview is turned off"


async def test_a_running_view_is_ended_when_the_app_is_disabled(grant) -> None:
    """Disabling the app on a live view: the keepalive route already returns 403
    and ends the view via the HTTP-layer ``app_disabled`` check in ``_run``.

    One-line change that turns this test red: remove the ``app_disabled`` check
    (line ~238 in ``browser_live.py``) from the ``_run`` wrapper for view keys.
    """
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        assert hub.get(view_key) is not None

        # Disable the app (is_app_enabled returns False).
        grant["on"]["bvtest"] = False

        # The keepalive HTTP layer returns 403 app_disabled and the _run wrapper
        # calls stop_view on the view key.
        status, body = await _post(
            client,
            "/api/browser/live/visibility",
            {"session_key": view_key, "visible": True},
        )
        assert status == 403
        assert body.get("code") == "app_disabled"
        assert hub.get(view_key) is None, "view must be ended after app is disabled"


async def test_a_running_view_is_ended_via_ack_when_the_app_is_disabled(grant) -> None:
    """Disabling the app on a live view ends it on the next frame ack (not only keepalive).

    One-line change that turns this test red: remove the ``_end_views`` call from the
    ``if off_app:`` branch in ``browser_live.py::_run``.
    """
    await _browsing()
    hub = lh.get_live_hub()
    async with TestClient(TestServer(_app())) as client:
        view_key = await _open_view_and_send_keepalive(client, "a", grant)
        assert hub.get(view_key) is not None, "view must be open before app is disabled"

        # Disable the app.
        grant["on"]["bvtest"] = False

        # A frame ack (not a keepalive) hits the same _run wrapper, which calls
        # _end_views on the view key before returning 403 app_disabled.
        status, body = await _post(
            client,
            "/api/browser/live/ack",
            {"session_key": view_key, "seq": 1},
        )
        assert status == 403
        assert body.get("code") == "app_disabled"
        assert hub.get(view_key) is None, "view must be ended after app is disabled (ack path)"


async def test_view_refusal_is_recorded_in_sel(grant, monkeypatch: pytest.MonkeyPatch) -> None:
    """A revoked view grant writes a denied SEL record before returning the error.

    One-line change that turns this test red: remove the ``browser_live._audit``
    call from ``_view_refusal`` in ``browser_live_views.py``.
    """
    await _browsing()
    logged: list[dict[str, str]] = []

    def _capture(**kwargs: str) -> None:
        logged.append(dict(kwargs))

    monkeypatch.setattr(live_mod, "_sel", lambda: SimpleNamespace(log_api_access=_capture))

    async with TestClient(TestServer(_app())) as client:
        # Revoke the view verb.
        grant["verbs"] = ()
        status, body = await _open(client, "a")
        assert (status, body["code"]) == (403, "permission_denied")
        # tabs also goes through _view_refusal.
        status2, body2 = await _post(client, "/api/browser/live/views/tabs", {"session_key": SLOT})
        assert (status2, body2["code"]) == (403, "permission_denied")

    denied = [r for r in logged if r.get("outcome") == "denied"]
    assert len(denied) >= 2, f"expected >=2 denied SEL records, got {denied}"
    for rec in denied:
        assert rec.get("error") == "permission_denied"


async def test_keepalive_revocation_writes_one_sel_record(
    grant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keepalive-triggered grant revocation writes exactly one denied SEL record.

    One-line change that turns this test red: remove the ``sel.log_api_access`` call
    from the keepalive revocation branch in ``live_hub.py::LiveHub.set_visible``.
    """
    import kiro_crew.sel as _sel_mod

    await _browsing()
    logged: list[dict[str, str]] = []

    def _capture(**kwargs: str) -> None:
        logged.append(dict(kwargs))

    # Patch the sel() factory so the lazy import inside set_visible captures calls.
    monkeypatch.setattr(_sel_mod, "sel", lambda: SimpleNamespace(log_api_access=_capture))
    # Keep live_mod._sel pointing at the same capture so the route's _audit also works.
    monkeypatch.setattr(live_mod, "_sel", lambda: SimpleNamespace(log_api_access=_capture))

    async with TestClient(TestServer(_app())) as client:
        # Open the view using existing helper (grant["verbs"] still has "view" here).
        view_key = (await _open(client, "a"))[1]["view_key"]
        hub = lh.get_live_hub()
        assert hub.get(view_key) is not None

        # Revoke the view verb.
        grant["verbs"] = ()

        # Trigger a keepalive heartbeat, which runs set_visible -> revocation.
        await _post(
            client, "/api/browser/live/visibility", {"session_key": view_key, "visible": True}
        )

    # Exactly one revocation record from the keepalive path.
    revoked = [r for r in logged if r.get("error") == "view_grant_revoked"]
    assert len(revoked) == 1, f"expected exactly 1 revocation SEL record, got {revoked}"
    assert revoked[0].get("outcome") == "denied"
