"""``POST /v1/crew/notifications``.

Two layers, as in ``test_crew_api_knowledge``. Token auth is driven with the app
credential a real local authorization issued, to show which credentials reach the
handler. The handler is then called with exactly what token auth published, on a real
notification bus whose delivered notes the tests read.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import test_crew_api_app_credential as kit
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)
from jsonschema import Draft202012Validator
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard import crew_api_notifications as nt
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, ROUTES
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import dashboard_services
from kiro_crew.notifications.bus import SYSTEM_CHANNELS, NotificationBus

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
SCOPE = "notifications:send"
ENTITLEMENT = "notifications.send"
#: What an app asks for when the owner gives it no entitlement: the scope that needs
#: one is then left out, and the grant keeps the other.
BOTH = f"{SCOPE} conversations:read"
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PATHS = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))["paths"]


class _Clock:
    def __init__(self) -> None:
        self.now = 5_000.0

    def __call__(self) -> float:
        return self.now


class _Conversations:
    """A conversation store that holds one conversation, opened by *grant*."""

    def __init__(self) -> None:
        self.owned: dict[str, str | None] = {}

    def load(self, conversation_id: str, caller: Any) -> dict[str, Any] | None:
        if conversation_id in self.owned and self.owned[conversation_id] == caller.grant:
            return {"id": conversation_id}
        return None


@pytest.fixture
def world(tmp_path: Path, monkeypatch):
    """A bus that records each delivered note, the handler's audit, and its stores."""
    seen = SimpleNamespace(
        notes=[],
        audit=Mock(spec=["log_api_access"]),
        clock=_Clock(),
        conversations=_Conversations(),
        idem=idempotency.IdempotencyStore(directory=tmp_path / "idem"),
    )
    seen.bus = NotificationBus(sink=seen.notes.append)
    seen.state = SimpleNamespace(owner_id=OWNER, _slots={}, last_notification_persist=None)
    seen.limiter = nt.NotificationLimiter(clock=seen.clock)
    monkeypatch.setattr(nt, "sel", lambda: seen.audit)
    return seen


def _grant(
    store: la.LocalAuthorization, clock, entitlements: list[str] | None, scope: str = SCOPE
) -> dict:
    """The tokens of a grant whose app "Notely" asked for *scope* with the entitlement.

    The owner gives *entitlements*; a scope that needs one not given is left out.
    """
    ask = {
        "response_type": "code",
        "client_id": kit.CLIENT,
        "client_name": "Notely",
        "redirect_uri": kit.REDIRECT,
        "scope": scope,
        "entitlements": ENTITLEMENT,
        "state": "xyz",
        "code_challenge": kit.CHALLENGE,
        "code_challenge_method": "S256",
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    request_id = str(view["request_id"])
    store.decide(request_id, True, None, entitlements=entitlements, caller=OWNER)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(kit.CLIENT, code, kit.REDIRECT, kit.VERIFIER, kit.ISSUER)


def _request(
    world,
    body: Any = None,
    *,
    raw: bytes | None = None,
    length: bool = True,
    headers: dict[str, str] | None = None,
):
    app = web.Application()
    world.state.notification_bus = world.bus
    app["state"] = world.state
    app[nt.LIMITER_KEY] = world.limiter
    app[CONVERSATIONS_KEY] = world.conversations
    app[idempotency.STORE_KEY] = world.idem
    data = raw if raw is not None else json.dumps(body).encode()
    sent = {"Content-Length": str(len(data))} if length else {}
    sent.update(headers or {})
    request = make_mocked_request("POST", nt.PATH, headers=sent, app=app)
    # The body as aiohttp keeps one it has read.
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request: web.Request, store: la.LocalAuthorization, tokens: dict) -> web.Request:
    """*request* as token auth publishes a verified app credential on it."""
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _send(request: web.Request) -> tuple[int, Any, Any]:
    response = await nt.api_notification_send(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body), response.headers


def _valid(body: Any) -> None:
    Draft202012Validator(
        {"$ref": "#/components/schemas/Notification", "components": _COMPONENTS}
    ).validate(body)


# ── token auth: which credentials reach the handler ──────────────────────────


def test_the_route_serves_an_app_under_its_own_row() -> None:
    assert nt.ROUTE_KEY in crew_api_auth.APP_SERVED_ROUTES
    assert ROUTES[nt.ROUTE_KEY].scopes == frozenset({SCOPE})
    assert ROUTES[nt.ROUTE_KEY].entitlements == (ENTITLEMENT,)
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[nt.PATH] == nt.OPERATION
    access = route_access.ROUTES[nt.ROUTE_KEY]
    assert (access.action, access.tier) == (nt.OPERATION, route_access.PREVIEW)
    assert nt.CHANNEL in SYSTEM_CHANNELS
    app = web.Application()
    crew_api.register(app)
    served = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert nt.ROUTE_KEY in served
    # No route reads a note back to an app.
    assert not {key for key in served if key[1].startswith(nt.PATH) and key != nt.ROUTE_KEY}


@pytest.mark.asyncio
async def test_token_auth_admits_an_app_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    resp, request, ran = await kit._send(
        path=nt.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (200, True)
    assert kit._published(request)[CREDENTIAL_KEY].grant_id == tokens["grant_id"]


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_not_given_the_entitlement(store, clock, audit) -> None:
    tokens = _grant(store, clock, None, scope=BOTH)
    resp, _request_seen, ran = await kit._send(
        path=nt.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (403, False)
    assert kit._error(resp)["code"] == "entitlement_required"


@pytest.mark.asyncio
async def test_a_revoked_grant_is_401(store, clock, audit) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    assert store.revoke_grant(tokens["grant_id"], caller=OWNER)
    resp, _request_seen, ran = await kit._send(
        path=nt.PATH, method="POST", headers=kit._bearer(tokens["access_token"])
    )
    assert (resp.status, ran) == (401, False)


# ── the handler ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_note_reaches_the_bell_under_the_name_the_owner_consented_to(
    store, clock, world
) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    request = _as_app(_request(world, {"title": "Build done", "body": "All green"}), store, tokens)
    status, body, _headers = await _send(request)
    assert status == 201, body
    _valid(body)
    assert body["object"] == "notification" and body["id"].startswith("ntf_")
    (note,) = world.notes
    assert note["source"] == f"crew-api:{tokens['grant_id']}"
    assert (note["channel"], note["priority"]) == (nt.CHANNEL, "default")
    assert (note["title"], note["body"]) == ("Build done", "All green")
    assert note[nt.APP_LABEL_FIELD] == "Notely"
    assert note["crew_api_notification"] == body["id"]


@pytest.mark.asyncio
async def test_the_owner_sends_without_an_app_label(world) -> None:
    status, body, _headers = await _send(_request(world, {"title": "Note to self"}))
    assert status == 201, body
    (note,) = world.notes
    assert note["source"] == nt.OWNER_SOURCE
    assert nt.APP_LABEL_FIELD not in note


@pytest.mark.asyncio
async def test_an_app_cannot_name_another_source_channel_or_label(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    for field in ("source", "channel", "crew_api_app", "meta", "actions", "url"):
        request = _as_app(_request(world, {"title": "x", field: "app:other"}), store, tokens)
        status, body, _headers = await _send(request)
        assert status == 400, field
        assert (body["error"]["code"], body["error"]["param"]) == ("invalid_request", field)
    assert world.notes == []


@pytest.mark.asyncio
async def test_a_group_key_stacks_only_with_the_same_grants_notes(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    request = _as_app(_request(world, {"title": "x", "group_key": "builds"}), store, tokens)
    status, _body, _headers = await _send(request)
    assert status == 201
    assert world.notes[0]["group_key"] == f"crew-api:{tokens['grant_id']}:builds"
    # Without one, each sender's notes still stack apart from every other sender's.
    await _send(_as_app(_request(world, {"title": "y"}), store, tokens))
    await _send(_request(world, {"title": "z"}))
    assert [n["group_key"] for n in world.notes[1:]] == [
        f"crew-api:{tokens['grant_id']}",
        nt.OWNER_SOURCE,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({}, "title"),
        ({"title": ""}, "title"),
        ({"title": "  "}, "title"),
        ({"title": 3}, "title"),
        ({"title": "x" * (nt.TITLE_MAX + 1)}, "title"),
        ({"title": "x", "body": 3}, "body"),
        ({"title": "x", "body": "x" * (nt.BODY_TEXT_MAX + 1)}, "body"),
        ({"title": "x", "priority": "critical"}, "priority"),
        ({"title": "x", "priority": "high"}, "priority"),
        ({"title": "x", "group_key": ""}, "group_key"),
        ({"title": "x", "group_key": 7}, "group_key"),
        ({"title": "x", "conversation": "chat_1"}, "conversation"),
        ({"title": "x", "extra": 1}, "extra"),
    ],
    ids=[
        "no-title",
        "empty-title",
        "blank-title",
        "title-not-text",
        "title-too-long",
        "body-not-text",
        "body-too-long",
        "critical",
        "unknown-priority",
        "empty-group-key",
        "group-key-not-text",
        "not-a-conv-id",
        "unknown-field",
    ],
)
async def test_a_body_the_contract_does_not_allow_is_400(world, body, param) -> None:
    status, answer, _headers = await _send(_request(world, body))
    assert (status, answer["error"]["code"], answer["error"]["param"]) == (
        400,
        "invalid_request",
        param,
    )
    assert world.notes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [b"{not json", b"[]", b'"x"'], ids=["not-json", "list", "string"])
async def test_a_body_that_is_not_a_json_object_is_400(world, raw) -> None:
    status, answer, _headers = await _send(_request(world, raw=raw))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_body_over_the_limit_is_413_and_one_without_a_length_is_400(world) -> None:
    raw = json.dumps({"title": "x", "body": "x" * nt.BODY_MAX}).encode()
    status, answer, _headers = await _send(_request(world, raw=raw))
    assert (status, answer["error"]["code"]) == (413, "payload_too_large")
    status, answer, _headers = await _send(_request(world, {"title": "x"}, length=False))
    assert (status, answer["error"]["code"]) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_conversation_must_be_the_callers_own(store, clock, world) -> None:
    mine = _grant(store, clock, [ENTITLEMENT])
    world.conversations.owned = {"conv_mine": mine["grant_id"], "conv_owners": None}
    for conversation in ("conv_owners", "conv_nobody"):
        request = _as_app(
            _request(world, {"title": "x", "conversation": conversation}), store, mine
        )
        status, answer, _headers = await _send(request)
        assert (status, answer["error"]["param"]) == (400, "conversation"), conversation
    request = _as_app(_request(world, {"title": "x", "conversation": "conv_mine"}), store, mine)
    status, _answer, _headers = await _send(request)
    assert status == 201
    assert world.notes[-1]["crew_api_conversation"] == "conv_mine"


@pytest.mark.asyncio
async def test_an_app_sends_ten_an_hour_and_the_owner_is_not_counted(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    for _ in range(nt.PER_HOUR):
        status, _body, _headers = await _send(
            _as_app(_request(world, {"title": "x"}), store, tokens)
        )
        assert status == 201
    # A refused request takes no place, before or after the limit.
    status, _body, _headers = await _send(_as_app(_request(world, {}), store, tokens))
    assert status == 400
    status, body, headers = await _send(_as_app(_request(world, {"title": "x"}), store, tokens))
    assert (status, body["error"]["code"]) == (429, "notification_limited")
    assert headers["Retry-After"] == str(int(nt.WINDOW_SECS))
    status, _body, _headers = await _send(_request(world, {"title": "owner"}))
    assert status == 201
    world.clock.now += nt.WINDOW_SECS
    status, _body, _headers = await _send(_as_app(_request(world, {"title": "x"}), store, tokens))
    assert status == 201
    assert len(world.notes) == nt.PER_HOUR + 2


def test_a_refund_gives_back_its_own_place_and_not_a_later_one() -> None:
    clock = _Clock()
    counts = nt.NotificationLimiter(clock=clock)
    failed = counts.record("g")
    clock.now += 1
    counts.record("g")
    counts.refund("g", failed)
    assert [place.at for place in counts._sent["g"]] == [clock.now]
    # The place an hour already dropped is gone; refunding it changes nothing.
    clock.now += nt.WINDOW_SECS
    assert counts.retry_after("g") == 0
    counts.refund("g", failed)
    assert "g" not in counts._sent


@pytest.mark.asyncio
async def test_a_note_that_was_not_delivered_takes_no_place(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])

    def _broken(note: dict) -> None:
        raise OSError("disk gone")

    world.bus = NotificationBus(sink=_broken)
    status, body, _headers = await _send(_as_app(_request(world, {"title": "x"}), store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.limiter.retry_after(tokens["grant_id"]) == 0
    assert tokens["grant_id"] not in world.limiter._sent


@pytest.mark.asyncio
async def test_a_note_the_log_did_not_keep_is_503_and_a_retry_sends_it_again(
    store, clock, world
) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    loop = asyncio.get_running_loop()

    def _unwritten(note: dict) -> None:
        world.notes.append(note)
        failed: asyncio.Future[bool] = loop.create_future()
        failed.set_result(False)
        world.state.last_notification_persist = failed

    world.bus = NotificationBus(sink=_unwritten)
    keyed = {"Idempotency-Key": "k-lost"}
    status, body, _headers = await _send(
        _as_app(_request(world, {"title": "x"}, headers=keyed), store, tokens)
    )
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.limiter.retry_after(tokens["grant_id"]) == 0
    world.bus = NotificationBus(sink=world.notes.append)
    world.state.last_notification_persist = None
    status, _body, _headers = await _send(
        _as_app(_request(world, {"title": "x"}, headers=keyed), store, tokens)
    )
    assert status == 201
    assert len(world.notes) == 2


@pytest.mark.asyncio
async def test_a_note_the_real_log_cannot_write_is_never_shown(
    store, clock, world, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(),
        lessons=MagicMock(),
        start_time=0.0,
        owner_id=OWNER,
    )
    shown: list[dict] = []
    monkeypatch.setattr(state, "_broadcast", shown.append)
    coordinator = dashboard_services._notifications_for(state)
    monkeypatch.setattr(coordinator, "_rewrite_all", lambda rows: False)
    world.state = state
    world.bus = state.notification_bus
    tokens = _grant(store, clock, [ENTITLEMENT])
    status, body, _headers = await _send(_as_app(_request(world, {"title": "x"}), store, tokens))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert shown == []
    assert not [n for n in state._notification_log if n.get("channel") == nt.CHANNEL]
    assert tokens["grant_id"] not in world.limiter._sent
    monkeypatch.setattr(coordinator, "_rewrite_all", lambda rows: True)
    pushed: list[dict] = []
    monkeypatch.setattr(coordinator, "_web_push_fanout", pushed.append)
    status, body, _headers = await _send(_as_app(_request(world, {"title": "x"}), store, tokens))
    assert status == 201
    assert [n["crew_api_notification"] for n in shown] == [body["id"]]
    # The scope promises the bell only: no Web Push banner carries an app's note,
    # while another channel's note still reaches it.
    assert pushed == []
    coordinator._send_to_web_push({"channel": "system.agent", "priority": "default"})
    assert [n["channel"] for n in pushed] == ["system.agent"]
    # Nor does a bridge route the owner sets post one to a chat app.
    for channel in (nt.CHANNEL, "system.agent"):
        state.notification_channel_settings.update(
            channel, deliver_to=["slack"], deliver_min_priority="default"
        )
    assert state.notification_bridge.routes(shown[0]) == ()
    assert state.notification_bridge.routes({**shown[0], "channel": "system.agent"}) == ("slack",)


@pytest.mark.asyncio
async def test_a_retry_with_the_same_idempotency_key_sends_one_note(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    first = await _send(
        _as_app(_request(world, {"title": "x"}, headers={"Idempotency-Key": "k1"}), store, tokens)
    )
    again = await _send(
        _as_app(_request(world, {"title": "x"}, headers={"Idempotency-Key": "k1"}), store, tokens)
    )
    assert first[0] == again[0] == 201
    assert first[1]["id"] == again[1]["id"]
    assert len(world.notes) == 1


@pytest.mark.asyncio
async def test_a_keyed_retry_after_its_conversation_is_deleted_replays_the_note(
    store, clock, world
) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    world.conversations.owned = {"conv_mine": tokens["grant_id"]}
    body = {"title": "x", "conversation": "conv_mine"}
    keyed = {"Idempotency-Key": "k-gone"}
    first = await _send(_as_app(_request(world, body, headers=keyed), store, tokens))
    world.conversations.owned = {}
    again = await _send(_as_app(_request(world, body, headers=keyed), store, tokens))
    assert first[0] == again[0] == 201
    assert first[1]["id"] == again[1]["id"]
    assert len(world.notes) == 1


@pytest.mark.asyncio
async def test_a_keyed_send_to_an_unknown_conversation_is_400_and_keeps_no_result(
    store, clock, world
) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    body = {"title": "x", "conversation": "conv_mine"}
    keyed = {"Idempotency-Key": "k-unknown"}
    status, answer, _headers = await _send(
        _as_app(_request(world, body, headers=keyed), store, tokens)
    )
    assert (status, answer["error"]["param"]) == (400, "conversation")
    world.conversations.owned = {"conv_mine": tokens["grant_id"]}
    status, _answer, _headers = await _send(
        _as_app(_request(world, body, headers=keyed), store, tokens)
    )
    assert status == 201
    assert len(world.notes) == 1


@pytest.mark.asyncio
async def test_the_note_text_is_in_no_audit_row(store, clock, world) -> None:
    tokens = _grant(store, clock, [ENTITLEMENT])
    request = _as_app(
        _request(world, {"title": "secret title", "body": "secret body"}), store, tokens
    )
    status, _body, _headers = await _send(request)
    assert status == 201
    (call,) = world.audit.log_api_access.call_args_list
    assert (call.kwargs["operation"], call.kwargs["outcome"]) == (nt.OPERATION, "allowed")
    assert "secret" not in json.dumps(call.kwargs)


@pytest.mark.asyncio
async def test_the_spec_says_what_is_served_and_what_is_not(world) -> None:
    operation = _PATHS[nt.PATH]["post"]
    assert operation["x-crew-status"] == "available"
    assert operation["x-crew-available-to"] == ["owner", "app"]
    assert operation["x-crew-stability"] == "preview"
    assert operation["x-crew-entitlement"] == ENTITLEMENT
    mark = operation["x-crew-not-served-yet"]
    assert set(mark) == {"response-headers"}
    response = await nt.api_notification_send(_request(world, {"title": "x"}))
    declared = set(operation["responses"]["201"]["headers"])
    sent = {name for name in declared if name in response.headers}
    assert response.status == 201 and declared - sent == set(mark["response-headers"])
    request = _COMPONENTS["schemas"]["CreateNotificationRequest"]["properties"]
    assert set(request) == nt._FIELDS
    assert (request["title"]["maxLength"], request["body"]["maxLength"]) == (
        nt.TITLE_MAX,
        nt.BODY_TEXT_MAX,
    )
    assert tuple(request["priority"]["enum"]) == nt.PRIORITIES
