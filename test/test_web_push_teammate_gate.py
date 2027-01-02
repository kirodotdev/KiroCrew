"""A Shared Crew teammate stores no Web Push subscription; everyone else is as before.

A note the gateway pushes is posted to the rows in the Web Push store, and a row
names no subscriber, so a revoke has nothing to find a teammate's row by: a row holds
an endpoint and its keys. ``web_push.subscribe`` in
``shared_crew.teammate_rules.OWNER_RULES`` keeps the subscribe for the owner. The real
handlers run here behind the real gate (``teammate_gate``), and with no gate in front.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_notification_push_routes import _fake_subscription, _make_state
from test_shared_crew_teammate_owner_access import GUEST_USER, OWNER, TEAMMATES, _publish

from kiro_crew.dashboard.handlers.notifications_push import (
    api_push_notification,
    api_push_subscribe,
    api_push_unsubscribe,
    api_vapid_public_key,
)
from kiro_crew.shared_crew import owner, people, teammate_gate
from kiro_crew.shared_crew.teammate_rules import Reason, owner_rule_for

pytestmark = pytest.mark.usefixtures("host_isolation")

KEY = "/api/notifications/push/vapid-public-key"
SUBSCRIBE = "/api/notifications/push/subscribe"
UNSUBSCRIBE = "/api/notifications/push/unsubscribe"
PRODUCER = "/api/notifications/push"

#: Callers no owner gate admits, on main and here: a messaging allow-list link, an app
#: token, a widened-bind tailnet peer (attribution only), and a former teammate's
#: subject with none of the marks an admission publishes.
NOT_ADMITTED = ("other", "app", "tailscale_direct", "former_teammate")


@pytest.fixture(autouse=True)
def _shared_crew(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The SSRF guard's lookup, so a made-up push host passes with no live DNS.
    _floor_monkeypatch.setattr(
        "kiro_crew.link_unfurl._default_resolve", lambda _host, _port: ["93.184.216.34"]
    )
    people.reset_for_tests()
    owner.set_owner_subject(OWNER)
    yield
    people.reset_for_tests()


@pytest.fixture
def audit():
    """The security event log every refusal and grant here is written to."""
    log = MagicMock()
    with (
        patch("kiro_crew.sel.sel", return_value=log),
        patch("kiro_crew.dashboard.handlers.notifications_push.sel", return_value=log),
    ):
        yield log


def _claims(request: Any, who: str) -> None:
    if who == "app":
        request["app"] = "some-app"
        request["user"] = "app"
    elif who == "former_teammate":
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = GUEST_USER
    elif who in ("local-app", "local-startup"):
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = who
    else:
        _publish(request, who)


def _app(state: Any, who: str, *, gate: bool = True) -> web.Application:
    @web.middleware
    async def as_who(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, who)
        return await handler(request)

    app = web.Application(middlewares=[as_who])
    app["state"] = state
    if gate:
        teammate_gate.install(app)
    app.router.add_get(KEY, api_vapid_public_key)
    app.router.add_post(SUBSCRIBE, api_push_subscribe)
    app.router.add_post(UNSUBSCRIBE, api_push_unsubscribe)
    app.router.add_post(PRODUCER, api_push_notification)
    return app


def _state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, owner_id: str = OWNER) -> Any:
    state = _make_state(monkeypatch, tmp_path)
    state.owner_id = owner_id
    return state


async def _ask(app: web.Application, method: str, path: str, body: Any = None) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        response = await client.request(method, path, json=body)
        try:
            answer = await response.json()
        except Exception:
            answer = {}
        return response.status, answer if isinstance(answer, dict) else {}


# -- the teammate ---------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_stores_no_push_subscription(who, monkeypatch, tmp_path, audit) -> None:
    """The issue's own case: the post is refused and the store stays empty."""
    state = _state(monkeypatch, tmp_path)
    status, body = await _ask(_app(state, who), "POST", SUBSCRIBE, _fake_subscription())
    assert (status, body.get("code")) == (403, "owner_only")
    assert state.push_subscription_store.all() == []
    denied = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert [(d["operation"], d["outcome"]) for d in denied] == [("web_push.subscribe", "denied")]
    assert denied[0]["caller"] not in ("", "unknown", OWNER)  # the teammate's own subject


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_the_handler_refuses_a_teammate_with_no_gate_in_front(
    who, monkeypatch, tmp_path, audit
) -> None:
    """The owner gate reads the same row, so the handler's own check agrees."""
    state = _state(monkeypatch, tmp_path)
    app = _app(state, who, gate=False)
    status, body = await _ask(app, "POST", SUBSCRIBE, _fake_subscription())
    assert (status, body.get("code")) == (403, "dashboard_user_required")
    assert state.push_subscription_store.all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
@pytest.mark.parametrize(
    "path",
    [
        SUBSCRIBE + "/",
        SUBSCRIBE + "?endpoint=x",
        "/api/notifications/push/%73ubscribe",
    ],
)
async def test_another_spelling_of_the_subscribe_path_stores_nothing_either(
    who, path, monkeypatch, tmp_path, audit
) -> None:
    state = _state(monkeypatch, tmp_path)
    status, _body = await _ask(_app(state, who), "POST", path, _fake_subscription())
    assert status in (403, 404)
    assert state.push_subscription_store.all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("who", TEAMMATES)
async def test_a_teammate_still_reads_the_key_and_takes_a_subscription_out(
    who, monkeypatch, tmp_path, audit
) -> None:
    """Neither is a security setting: the key is public, and taking a row out adds no row.

    Taking a row out is how a teammate who subscribed before this rule removes their own.
    """
    state = _state(monkeypatch, tmp_path)
    row = state.push_subscription_store.add(_fake_subscription())
    app = _app(state, who)
    status, body = await _ask(app, "GET", KEY)
    assert status == 200 and body["publicKey"]
    status, body = await _ask(app, "POST", UNSUBSCRIBE, {"endpoint": row["endpoint"]})
    assert (status, body) == (200, {"ok": True, "removed": True})
    assert state.push_subscription_store.all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [*TEAMMATES, "owner"])
async def test_the_app_producer_route_answers_a_person_as_before(
    who, monkeypatch, tmp_path, audit
) -> None:
    """The row names one exact path, so the route above it keeps its own refusal."""
    state = _state(monkeypatch, tmp_path)
    status, body = await _ask(_app(state, who), "POST", PRODUCER, {"channel": "x"})
    assert (status, body.get("code")) == (403, "push_app_token_required")


def test_the_row_is_the_subscribe_post_and_nothing_beside_it() -> None:
    row = owner_rule_for("POST", SUBSCRIBE)
    assert row is not None and (row.action, row.held_in) == ("web_push.subscribe", "")
    assert row.reason is Reason.SECURITY
    for method, path in (
        ("GET", SUBSCRIBE),
        ("GET", KEY),
        ("POST", UNSUBSCRIBE),
        ("POST", PRODUCER),
        ("POST", SUBSCRIBE + "/more"),
        ("POST", "/api/notifications/push/subscribed"),
    ):
        assert owner_rule_for(method, path) is None, (method, path)


# -- everyone else, as before ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("who", "owner_id"), [("owner", OWNER), ("local-app", ""), ("local-startup", "")]
)
@pytest.mark.parametrize("gate", [True, False], ids=["gate", "no-gate"])
async def test_the_owner_reads_the_key_subscribes_and_unsubscribes(
    who, owner_id, gate, monkeypatch, tmp_path, audit
) -> None:
    state = _state(monkeypatch, tmp_path, owner_id)
    app = _app(state, who, gate=gate)
    sub = _fake_subscription()
    status, body = await _ask(app, "GET", KEY)
    assert status == 200 and body["publicKey"]
    status, body = await _ask(app, "POST", SUBSCRIBE, sub)
    assert (status, body) == (200, {"ok": True, "endpoint": sub["endpoint"]})
    assert [row["endpoint"] for row in state.push_subscription_store.all()] == [sub["endpoint"]]
    status, body = await _ask(app, "POST", UNSUBSCRIBE, {"endpoint": sub["endpoint"]})
    assert (status, body) == (200, {"ok": True, "removed": True})
    assert state.push_subscription_store.all() == []
    rows = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
        ("notification_push_subscription", "granted", path)
        for path in (KEY, SUBSCRIBE, UNSUBSCRIBE)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", NOT_ADMITTED)
@pytest.mark.parametrize(
    ("method", "path"), [("GET", KEY), ("POST", SUBSCRIBE), ("POST", UNSUBSCRIBE)]
)
async def test_a_caller_no_owner_gate_admits_is_refused_as_before(
    who, method, path, monkeypatch, tmp_path, audit
) -> None:
    state = _state(monkeypatch, tmp_path)
    row = state.push_subscription_store.add(_fake_subscription())
    body = {"endpoint": row["endpoint"]} if path == UNSUBSCRIBE else _fake_subscription()
    status, answer = await _ask(_app(state, who), method, path, body if method == "POST" else None)
    assert (status, answer.get("code")) == (403, "dashboard_user_required")
    assert len(state.push_subscription_store.all()) == 1
    rows = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        ("notification_push_subscription", "denied")
    ]


@pytest.mark.asyncio
async def test_with_the_preview_off_an_invite_guests_claims_admit_nobody(
    monkeypatch, tmp_path, audit
) -> None:
    monkeypatch.delenv("KIROCREW_SHARED_CREW_PREVIEW")
    state = _state(monkeypatch, tmp_path)
    app = _app(state, "ssm")
    for method, path in (("GET", KEY), ("POST", SUBSCRIBE), ("POST", UNSUBSCRIBE)):
        status, body = await _ask(app, method, path, {} if method == "POST" else None)
        assert (status, body.get("code")) == (403, "dashboard_user_required"), path
    assert state.push_subscription_store.all() == []
