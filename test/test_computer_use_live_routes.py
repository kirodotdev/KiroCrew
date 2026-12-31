"""The live stream's routes: the machine owner alone, in the RFC's order, then one hub call.

``/api/computer-use/live/visibility`` and ``/api/computer-use/live/ack`` refuse the
internal secret, then anyone who is not an owner (an app token, an anonymous caller,
another dashboard session), then a Shared Crew teammate by path; then cap the body,
then require a slot this dashboard owns, then well-formed fields, then Computer Use on
and the live setting on. A panel that leaves (``visible: false``) skips that last step,
so its watch is dropped while the view is off and turning the view on again starts no
capture for it. The handlers run behind a stand-in middleware that publishes the claims
the real ``token_auth`` middleware would, and the real owner predicate decides.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from teammate_caller import enable_teammates, publish_relay_teammate, publish_teammate

from kiro_crew.computer_use import live_source as ls
from kiro_crew.computer_use.types import AppRef, SnapshotRequest
from kiro_crew.dashboard import computer_use_live_hub as hub_mod
from kiro_crew.dashboard.handlers import computer_use_live as mod
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates
from kiro_crew.shared_crew.teammate_rules import owner_rule_for
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.asyncio

OWNER = "owner-subject"
VISIBILITY = "/api/computer-use/live/visibility"
ACK = "/api/computer-use/live/ack"
ROUTES = (VISIBILITY, ACK)
GOOD = {
    VISIBILITY: {"session_key": "chat-1", "visible": True},
    ACK: {"session_key": "chat-1", "stream": "s1", "seq": 1},
}
LEAVE = {"session_key": "chat-1", "visible": False}
#: Each way the view is off: Computer Use, the live setting, or both.
VIEW_OFF = {
    "computer_use_off": (ls.LiveFacts(False, True, 5, True, True), "computer_use_disabled"),
    "live_off": (ls.LiveFacts(True, False, 5, True, True), "live_off"),
    "both_off": (ls.LiveFacts(False, False, 5, True, True), "computer_use_disabled"),
}
ON = ls.LiveFacts(True, True, 5, True, True)
APP = AppRef(name="TextEdit", pid=UNALLOCATABLE_PID, bundle_id="com.apple.TextEdit", window_id=7)
BUDGET = SnapshotRequest(max_nodes=500, want_image=False)


class Facts:
    def __init__(self) -> None:
        self.facts = ls.LiveFacts(
            computer_use_enabled=True,
            live_enabled=True,
            max_fps=5,
            consent_ready=True,
            backend_streams=True,
        )

    def __call__(self) -> ls.LiveFacts:
        return self.facts


@pytest.fixture(name="facts")
def facts_fixture(monkeypatch: pytest.MonkeyPatch) -> Facts:
    reader = Facts()
    monkeypatch.setattr(hub_mod, "computer_use_on", lambda: reader.facts.computer_use_enabled)
    monkeypatch.setattr(
        hub_mod,
        "live_setting",
        lambda: SimpleNamespace(enabled=reader.facts.live_enabled, max_fps=reader.facts.max_fps),
    )
    return reader


@pytest.fixture(name="hub")
def hub_fixture(monkeypatch: pytest.MonkeyPatch, facts: Facts) -> hub_mod.ComputerUseLiveHub:
    """A fresh hub as the gateway's, which never starts its thread here."""
    registry = ls.DrivingRegistry()
    fresh = hub_mod.ComputerUseLiveHub(
        registry=registry,
        service=lambda: SimpleNamespace(backend=SimpleNamespace(live_capture_needs_consent=False)),
    )
    monkeypatch.setattr(fresh, "_ensure_thread", lambda: None)
    monkeypatch.setattr(hub_mod, "_hub", fresh)
    # The routes ask every time in these tests: a cached answer would hide a change.
    monkeypatch.setattr(fresh, "cached_facts", lambda: None)
    return fresh


def _frozen() -> float:
    return 500.0


@pytest.fixture
def driven(monkeypatch: pytest.MonkeyPatch, facts: Facts) -> hub_mod.ComputerUseLiveHub:
    """The ``hub`` fixture's hub on one frozen clock, on a backend that streams, and with
    ``chat-1`` having just driven its window, so a watched step starts a stream."""
    registry = ls.DrivingRegistry(clock=_frozen)
    fresh = hub_mod.ComputerUseLiveHub(
        registry=registry,
        service=lambda: SimpleNamespace(backend=SimpleNamespace(live_capture_needs_consent=False)),
        clock=_frozen,
    )
    monkeypatch.setattr(fresh, "_ensure_thread", lambda: None)
    monkeypatch.setattr(hub_mod, "_hub", fresh)
    monkeypatch.setattr(fresh, "cached_facts", lambda: None)
    monkeypatch.setattr(hub_mod, "_streams", lambda _backend: True)
    registry.dispatch_started("chat-1")
    registry.target_published("chat-1", APP, BUDGET, had_image=True)
    registry.dispatch_ended("chat-1")
    return fresh


@pytest.fixture(autouse=True)
def _quiet_audit(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.browser_live._sel",
        lambda: SimpleNamespace(log_api_access=lambda **_: None),
    )
    _floor_monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )


def _claims(request: Any, who: str) -> None:
    if who == "owner":
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
    elif who == "teammate":
        publish_teammate(request)
    elif who == "app":
        request["app"], request["user"] = "some-app", "app:some-app"
    elif who == "internal":
        request["internal_auth"] = True
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
    elif who == "other-session":
        request["app"], request["user"], request["is_dashboard_user"] = "", "slack:U0123", True


def _app(who: str = "owner") -> web.Application:
    @web.middleware
    async def identity(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, who)
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={"chat-1": object()})
    app.router.add_post(VISIBILITY, mod.api_computer_use_live_visibility)
    app.router.add_post(ACK, mod.api_computer_use_live_ack)
    return app


async def _post(who: str, path: str, body: Any) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(_app(who))) as client:
        resp = await client.post(path, json=body)
        return resp.status, await resp.json()


# ── who may call ──


@pytest.mark.parametrize("path", ROUTES)
async def test_the_internal_secret_is_refused(hub, path: str) -> None:
    status, body = await _post("internal", path, GOOD[path])
    assert (status, body["code"]) == (403, "internal_secret_required")


@pytest.mark.parametrize("who", ["app", "anon", "other-session"])
@pytest.mark.parametrize("path", ROUTES)
async def test_anyone_who_is_not_an_owner_is_refused(hub, facts, who: str, path: str) -> None:
    # Computer Use is off too: the caller is refused before the setting is read.
    facts.facts = ls.LiveFacts(False, False, 5, True, True)
    status, body = await _post(who, path, GOOD[path])
    assert (status, body["code"]) == (403, "owner_only")


@pytest.mark.parametrize("path", ROUTES)
async def test_a_teammate_is_refused_owner_only(hub, monkeypatch, path: str) -> None:
    enable_teammates(monkeypatch)
    status, body = await _post("teammate", path, GOOD[path])
    assert (status, body["code"]) == (403, "owner_only")
    assert hub.source.idle() is True


@pytest.mark.parametrize("publish", [publish_teammate, publish_relay_teammate])
async def test_the_teammate_row_is_what_refuses_them(monkeypatch, publish) -> None:
    """The same teammate passes the owner gate on the Computer Use frame next door."""
    enable_teammates(monkeypatch)

    def request(path: str, method: str = "POST", who: Any = publish) -> Any:
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id=OWNER)
        req = make_mocked_request(method, path, app=app)
        who(req)
        return req

    def owner(req: Any) -> None:
        req["app"] = ""
        req["is_dashboard_user"] = True
        req["user"] = OWNER

    assert is_owner_dashboard_request(request("/api/computer-use/frame"))
    for path in ROUTES:
        assert is_owner_only_for_teammates(request(path))
        assert not is_owner_dashboard_request(request(path))
        assert is_owner_dashboard_request(request(path, who=owner))


async def test_the_teammate_row_covers_the_whole_prefix() -> None:
    for path in (*ROUTES, "/api/computer-use/live", "/api/computer-use/live/added-later"):
        for method in ("GET", "POST"):
            rule = owner_rule_for(method, path)
            assert rule is not None and rule.action == "desktop.watch"


# ── what the owner sends ──


@pytest.mark.parametrize("path", ROUTES)
async def test_an_oversized_body_is_refused_before_it_is_read(hub, path: str) -> None:
    status, body = await _post("owner", path, {"session_key": "chat-1", "pad": "x" * 5000})
    assert status == 413
    assert hub.source.idle() is True


@pytest.mark.parametrize("key", ["chat-2", "", "../x", "a" * 300, 7, None])
@pytest.mark.parametrize("path", ROUTES)
async def test_a_slot_this_dashboard_does_not_own_is_unknown(
    hub, facts, path: str, key: Any
) -> None:
    facts.facts = ls.LiveFacts(False, False, 5, True, True)
    status, body = await _post("owner", path, {**GOOD[path], "session_key": key})
    assert (status, body["code"]) == (404, "unknown_session")


@pytest.mark.parametrize("path", ROUTES)
async def test_computer_use_off_is_refused(hub, facts, path: str) -> None:
    facts.facts = ls.LiveFacts(False, True, 5, True, True)
    status, body = await _post("owner", path, GOOD[path])
    assert (status, body["code"]) == (403, "computer_use_disabled")
    assert hub.source.idle() is True


@pytest.mark.parametrize("path", ROUTES)
async def test_a_policy_over_computer_use_is_refused_as_one(hub, facts, monkeypatch, path) -> None:
    monkeypatch.setattr(hub_mod, "computer_use_locked", lambda: True)
    # While Computer Use reads as on, no policy is over it.
    assert (await _post("owner", path, GOOD[path]))[0] == 200
    facts.facts = ls.LiveFacts(False, True, 5, True, True)
    status, body = await _post("owner", path, GOOD[path])
    assert (status, body["code"]) == (403, "computer_use_not_allowed")


@pytest.mark.parametrize("path", ROUTES)
async def test_the_setting_off_is_refused(hub, facts, path: str) -> None:
    facts.facts = ls.LiveFacts(True, False, 5, True, True)
    status, body = await _post("owner", path, GOOD[path])
    assert (status, body["code"]) == (403, "live_off")
    assert hub.source.idle() is True


@pytest.mark.parametrize("off", sorted(VIEW_OFF))
@pytest.mark.parametrize("left", [True, False], ids=["left", "stayed"])
async def test_a_panel_that_leaves_while_the_view_is_off_gets_no_stream_when_it_is_on_again(
    driven, facts, off: str, left: bool
) -> None:
    """The leave is accepted while the view is off, so the watch is gone before it is on.

    A panel that stays keeps its watch for up to LIVE_WATCH_TIMEOUT_SECS, so the stream
    resumes for it once the view is on again; one that left must get none.
    """
    hub = driven
    assert (await _post("owner", VISIBILITY, GOOD[VISIBILITY]))[0] == 200
    facts.facts, code = VIEW_OFF[off]
    # A panel that comes while the view is off is still refused.
    status, body = await _post("owner", VISIBILITY, GOOD[VISIBILITY])
    assert (status, body["code"]) == (403, code)
    if left:
        status, body = await _post("owner", VISIBILITY, LEAVE)
        assert status == 200, body
        assert body == {
            "ok": True,
            "session_key": "chat-1",
            "visible": False,
            "heartbeat_s": ls.LIVE_HEARTBEAT_SECS,
        }
    assert hub.source.idle() is left
    facts.facts = ON
    action = hub.source.step()
    if left:
        assert isinstance(action, ls.Wait)
        assert hub.source.idle() is True
    else:
        assert isinstance(action, ls.Tick) and action.session_key == "chat-1"


@pytest.mark.parametrize("off", sorted(VIEW_OFF))
async def test_one_tab_leaving_while_the_view_is_off_keeps_the_other_watching(
    hub, facts, off: str
) -> None:
    for tab in ("tab-a", "tab-b"):
        body = {"session_key": "chat-1", "visible": True, "client": tab}
        assert (await _post("owner", VISIBILITY, body))[0] == 200
    facts.facts = VIEW_OFF[off][0]
    assert (await _post("owner", VISIBILITY, {**LEAVE, "client": "tab-b"}))[0] == 200
    assert hub.source.idle() is False
    assert (await _post("owner", VISIBILITY, {**LEAVE, "client": "tab-a"}))[0] == 200
    assert hub.source.idle() is True


@pytest.mark.parametrize("who", ["internal", "app", "anon", "other-session"])
async def test_a_leave_from_anyone_but_the_owner_is_refused_while_the_view_is_off(
    hub, facts, who: str
) -> None:
    assert (await _post("owner", VISIBILITY, GOOD[VISIBILITY]))[0] == 200
    facts.facts = VIEW_OFF["both_off"][0]
    status, body = await _post(who, VISIBILITY, LEAVE)
    expected = "internal_secret_required" if who == "internal" else "owner_only"
    assert (status, body["code"]) == (403, expected)
    assert hub.source.idle() is False


async def test_a_teammates_leave_is_refused_while_the_view_is_off(hub, facts, monkeypatch) -> None:
    enable_teammates(monkeypatch)
    assert (await _post("owner", VISIBILITY, GOOD[VISIBILITY]))[0] == 200
    facts.facts = VIEW_OFF["both_off"][0]
    status, body = await _post("teammate", VISIBILITY, LEAVE)
    assert (status, body["code"]) == (403, "owner_only")
    assert hub.source.idle() is False


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("session_key", "chat-2", "unknown_session"),
        ("visible", "false", "invalid_visible"),
        ("visible", 0, "invalid_visible"),
        ("client", 7, "invalid_client"),
        ("client", "c" * 65, "invalid_client"),
    ],
)
async def test_a_malformed_leave_is_refused_while_the_view_is_off(
    hub, facts, field: str, value: Any, code: str
) -> None:
    assert (await _post("owner", VISIBILITY, GOOD[VISIBILITY]))[0] == 200
    facts.facts = VIEW_OFF["both_off"][0]
    status, body = await _post("owner", VISIBILITY, {**LEAVE, field: value})
    assert body["code"] == code and status in (400, 404)
    assert hub.source.idle() is False


async def test_the_owner_marks_the_panel_visible_and_learns_the_heartbeat(hub) -> None:
    status, body = await _post("owner", VISIBILITY, GOOD[VISIBILITY])
    assert status == 200, body
    assert body == {
        "ok": True,
        "session_key": "chat-1",
        "visible": True,
        "heartbeat_s": ls.LIVE_HEARTBEAT_SECS,
    }
    assert hub.source.idle() is False
    status, body = await _post("owner", VISIBILITY, {"session_key": "chat-1", "visible": False})
    assert (status, body["visible"]) == (200, False)
    assert hub.source.idle() is True


async def test_the_dashboard_prefix_folds_onto_the_slot(hub) -> None:
    status, body = await _post(
        "owner", VISIBILITY, {"session_key": "dashboard:chat-1", "visible": True}
    )
    assert (status, body["session_key"]) == (200, "chat-1")
    assert hub.source.idle() is False


async def test_each_tab_watches_under_its_own_client_id(hub) -> None:
    for tab in ("tab-a", "tab-b"):
        body = {"session_key": "chat-1", "visible": True, "client": tab}
        assert (await _post("owner", VISIBILITY, body))[0] == 200
    closed = {"session_key": "chat-1", "visible": False, "client": "tab-b"}
    assert (await _post("owner", VISIBILITY, closed))[0] == 200
    assert hub.source.idle() is False
    closed = {"session_key": "chat-1", "visible": False, "client": "tab-a"}
    assert (await _post("owner", VISIBILITY, closed))[0] == 200
    assert hub.source.idle() is True


@pytest.mark.parametrize("client", [7, None, "c" * 65])
async def test_the_client_id_must_be_a_short_string(hub, client: Any) -> None:
    body = {"session_key": "chat-1", "visible": True, "client": client}
    status, answer = await _post("owner", VISIBILITY, body)
    assert (status, answer["code"]) == (400, "invalid_client")
    assert hub.source.idle() is True


@pytest.mark.parametrize("visible", ["true", 1, None])
async def test_visible_must_be_a_boolean(hub, visible: Any) -> None:
    status, body = await _post("owner", VISIBILITY, {"session_key": "chat-1", "visible": visible})
    assert (status, body["code"]) == (400, "invalid_visible")
    assert hub.source.idle() is True


async def test_an_ack_for_no_stream_is_not_counted(hub) -> None:
    status, body = await _post("owner", ACK, GOOD[ACK])
    assert status == 200 and body == {"ok": True, "session_key": "chat-1", "acked": False}


async def test_an_ack_reaches_the_running_stream(hub, monkeypatch) -> None:
    seen: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        hub, "ack", lambda key, stream, seq: seen.append((key, stream, seq)) or True
    )
    status, body = await _post("owner", ACK, {"session_key": "chat-1", "stream": "s1", "seq": 4})
    assert (status, body["acked"]) == (200, True)
    assert seen == [("chat-1", "s1", 4)]


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("seq", -1, "invalid_seq"),
        ("seq", True, "invalid_seq"),
        ("seq", "1", "invalid_seq"),
        ("stream", "", "invalid_stream"),
        ("stream", "s" * 17, "invalid_stream"),
        ("stream", None, "invalid_stream"),
    ],
)
async def test_a_malformed_ack_is_refused(hub, field: str, value: Any, code: str) -> None:
    status, body = await _post("owner", ACK, {**GOOD[ACK], field: value})
    assert (status, body["code"]) == (400, code)


async def test_binding_wires_the_host_owner_senders_and_folds_slot_keys(monkeypatch) -> None:
    fresh = hub_mod.ComputerUseLiveHub(registry=ls.DrivingRegistry())
    monkeypatch.setattr(hub_mod, "_hub", fresh)
    shared = ls.DrivingRegistry()
    monkeypatch.setattr(ls, "_shared_driving", shared)

    async def host(*_a: Any) -> int:
        return 1

    async def everyone(*_a: Any) -> int:
        return 1

    app = web.Application()
    app["state"] = SimpleNamespace(
        deliver_ws_host_owners=host,
        deliver_ws_host_owners_bytes=host,
        deliver_ws_owners=everyone,
        deliver_ws_owners_bytes=everyone,
    )
    mod.bind_computer_use_live_hub(app)
    assert (fresh._publish, fresh._send_frame) == (host, host)
    shared.dispatch_started("dashboard:chat-1")
    assert shared.view("chat-1") is not None
    assert mod._close_hub in app.on_cleanup
