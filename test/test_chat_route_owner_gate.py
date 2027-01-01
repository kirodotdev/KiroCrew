"""Chat routes refuse a dashboard session that is neither the owner nor a teammate.

The per-slot checkpoint (``slot_ownership.slot_route_denial``) decides a dashboard
session on every ``/api/chat/slots/{slot}/...`` route and on the routes in
``PERSON_CHECKPOINT_ROUTES``: chat send, a completion, a Bot chat's reply threads, the
bulk chat writes, the session-edit reads, the Git tab's repository list and the chat
pins. The owner and an admitted
Shared Crew teammate pass; any other dashboard session (a messaging-allowlist link) is
refused 403 ``owner_only``; an internal caller keeps its own controls. HEAD is decided
as its GET.
"""

from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import pytest
from aiohttp import web
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_owner_or_teammate_route_gates import OWNER, _app, _fresh, _publish  # noqa: F401

from kiro_crew.dashboard.routes import chat as chat_routes

# ── Requests through a real router: body, query and header shapes ─────────────


@web.middleware
async def _identity(request: web.Request, handler):
    who = request.headers.get("X-Test-Who", "")
    if who == "app":  # an app token's verified claim
        request["app"] = "app-a"
    elif who:
        _publish(request, who)
    else:  # an internal caller: the claim absent, the secret verified
        request["internal_auth"] = True
    return await handler(request)


def _routed_client(*registrars, middlewares=()) -> Any:
    from aiohttp.test_utils import TestClient, TestServer

    app = _app()
    app.middlewares.extend([_identity, *middlewares])
    for register in registrars:
        register(app)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
async def test_a_slash_command_sent_to_the_owners_chat_is_refused() -> None:
    """``/context clear`` through ``POST /api/chat``, naming the owner's slot.

    The send names its slot in the body, so the per-slot checkpoint decides it
    (``slot_ownership.PERSON_CHECKPOINT_ROUTES``), in front of the handler.
    """
    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

    async with _routed_client(
        chat_routes.register, middlewares=[slot_ownership_middleware]
    ) as client:
        resp = await client.post(
            "/api/chat",
            json={"slot": "main", "message": "/context clear"},
            headers={"X-Test-Who": "other"},
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "owner_only"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/chat/threads?slot=main", None),
        ("GET", "/api/chat/threads/m1?slot=main", None),
        ("POST", "/api/chat/threads/m1/reply", {"slot_key": "main", "text": "hi"}),
        # A named create reopens and re-titles the owner's existing chat.
        ("POST", "/api/chat/slots", {"name": "main", "title": "changed"}),
        # The bulk chat writes, which change every chat at once.
        ("POST", "/api/chat/slots/model", {"model": "m", "skip_running": False}),
        ("POST", "/api/chat/slots/cleanup", {"max_inactive_days": 1}),
        ("GET", "/api/chat/slots/follow-default", None),
        ("POST", "/api/chat/slots/follow-default", {}),
        ("POST", "/api/chat/slots/import", {}),
    ],
)
@pytest.mark.parametrize(("who", "refused"), [("other", True), ("owner", False), ("relay", False)])
async def test_the_reply_threads_and_bulk_writes_of_chats_are_the_owners(
    method: str, path: str, body: dict | None, who: str, refused: bool
) -> None:
    """A Bot chat's reply threads name the slot in the query or body, and the bulk
    writes act on every chat, so the checkpoint decides them like ``POST /api/chat``."""
    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

    async with _routed_client(
        chat_routes.register, middlewares=[slot_ownership_middleware]
    ) as client:
        resp = await client.request(method, path, json=body, headers={"X-Test-Who": who})
        payload = await resp.json(content_type=None) if resp.status < 500 else {}
        is_gate = resp.status == 403 and payload.get("code") == "owner_only"
        assert is_gate is refused, (resp.status, payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/chat/threads?slot=main",
        "/api/chat/threads/m1?slot=main",
        "/api/chat/slots/follow-default",
        "/api/chat/slots/main",
    ],
)
@pytest.mark.parametrize(
    ("who", "refused"), [("other", True), ("owner", False), ("relay", False), ("ssm", False)]
)
async def test_a_head_request_takes_the_checkpoint_like_its_get(
    path: str, who: str, refused: bool
) -> None:
    """``add_get`` also answers HEAD with the GET handler, so HEAD is decided as GET."""
    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

    async with _routed_client(
        chat_routes.register, middlewares=[slot_ownership_middleware]
    ) as client:
        resp = await client.head(path, headers={"X-Test-Who": who})
        assert (resp.status == 403) is refused, resp.status


# ── The session-edit reads and the chat pins ─────────────────────────────────
#
# Each names an owner chat in the query, the body or by a pin id, outside the
# per-slot family. These rows drive the real routes over a real state.

OWNER_CHAT_ROUTES = [
    ("GET", "/api/project/session-files"),
    ("GET", "/api/project/session-file-diff"),
    ("GET", "/api/project/git/repos"),
    ("GET", "/api/chat/pins"),
    ("POST", "/api/chat/pins"),
    ("DELETE", "/api/chat/pins/by-query"),
    ("DELETE", "/api/chat/pins/{id}"),
]

# An absolute path on this platform, as a query value: a drive-less one is not
# absolute on Windows, and the diff route answers 400 for a path that is not.
_EDITED = quote(os.path.join(os.path.abspath(os.sep), "p", "a.py"), safe="")

# (method, path, body, the status an admitted person gets from the handler)
OWNER_CHAT_REQUESTS = [
    ("GET", "/api/project/session-files?slot=main", None, 200),
    ("HEAD", "/api/project/session-files?slot=main", None, 200),
    # 404 ``not_edited``: the chat recorded no change to that file.
    ("GET", f"/api/project/session-file-diff?slot=main&path={_EDITED}", None, 404),
    ("HEAD", f"/api/project/session-file-diff?slot=main&path={_EDITED}", None, 404),
    ("GET", "/api/project/git/repos?slot=main", None, 200),
    ("HEAD", "/api/project/git/repos?slot=main", None, 200),
    ("GET", "/api/chat/pins?slot=main", None, 200),
    ("HEAD", "/api/chat/pins?slot=main", None, 200),
    ("POST", "/api/chat/pins", {"slot_key": "main", "mid": "m9", "preview": "hi"}, 201),
    ("DELETE", "/api/chat/pins/by-query?slot=main&mid=m-p1", None, 200),
    ("DELETE", "/api/chat/pins/p1", None, 200),
]


def _owner_chat_client(tmp_path, monkeypatch, first=_identity) -> Any:
    """The real routes behind the checkpoint; the owner's chat ``main`` holds one pin."""
    from aiohttp.test_utils import TestClient, TestServer
    from dashboard_chat_pins_helpers import _make_state, _pin

    from kiro_crew.dashboard import session_files
    from kiro_crew.dashboard.handlers import files
    from kiro_crew.dashboard.routes import sessions, taskrunner
    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

    monkeypatch.setattr(session_files, "session_runs_remotely", lambda _key: False)
    monkeypatch.setattr(files, "session_runs_remotely", lambda _key: False)
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    state.get_or_create_slot("main")
    state._chat_pins = [_pin("p1", "main", "1.0")]
    app = web.Application(middlewares=[first, slot_ownership_middleware])
    app["state"] = state
    sessions.register(app)
    taskrunner.register(app)
    return TestClient(TestServer(app)), state


def test_the_owner_chat_rows_of_the_set_are_registered_routes() -> None:
    """The set is keyed by the canonical route: a renamed route would drop out unseen."""
    from kiro_crew.dashboard.routes import sessions, taskrunner
    from kiro_crew.dashboard.slot_ownership import PERSON_CHECKPOINT_ROUTES

    app = web.Application()
    sessions.register(app)
    taskrunner.register(app)
    table = {(r.method, r.resource.canonical) for r in app.router.routes() if r.resource}
    assert set(OWNER_CHAT_ROUTES) <= table & PERSON_CHECKPOINT_ROUTES


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body", "served"), OWNER_CHAT_REQUESTS)
@pytest.mark.parametrize(
    ("who", "refused"),
    [
        ("other", True),
        ("owner", False),
        ("ssm", False),
        ("relay", False),
        ("tailscale", False),
        ("app", False),
        ("", False),  # an internal caller, the claim absent
    ],
)
async def test_the_session_edits_and_pins_of_a_chat_are_the_owners(
    method: str,
    path: str,
    body: dict | None,
    served: int,
    who: str,
    refused: bool,
    tmp_path,
    monkeypatch,
) -> None:
    client, state = _owner_chat_client(tmp_path, monkeypatch)
    async with client:
        headers = {"X-Test-Who": who} if who else {}
        resp = await client.request(method, path, json=body, headers=headers)
        payload = await resp.json(content_type=None) if method != "HEAD" else {}
    if refused:
        assert resp.status == 403, payload
        assert method == "HEAD" or payload["code"] == "owner_only"
        assert [p["id"] for p in state._chat_pins] == ["p1"]  # nothing pinned or unpinned
    elif who == "app":
        # The handler's own answer for a chat the app does not own, as before.
        assert resp.status == 404, payload
        assert payload.get("code") in (None, "slot_not_found", "pin_not_found"), payload
    else:
        assert resp.status == served, payload
        assert payload.get("code") in (None, "not_edited"), payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "status", "code"),
    [
        ("owner link", 200, None),
        ("allow-listed", 403, "owner_only"),
        # A link minted for an owner id that has since changed: sign in again.
        ("former owner", 401, "stale_session_reauth"),
    ],
)
@pytest.mark.parametrize(
    "path", ["/api/chat/pins", "/api/project/session-files", "/api/project/git/repos"]
)
async def test_a_link_on_the_session_edits_and_pins(
    path: str, label: str, status: int, code: str | None, tmp_path, monkeypatch
) -> None:
    """Through real token auth, as ``test_a_channel_link_on_chat_send_and_a_per_slot_route``."""
    from kiro_crew.dashboard.token_auth import generate_token, token_auth_middleware
    from kiro_crew.dashboard.token_auth_tokens import owner_mint_extra

    token = {
        "owner link": _owner_link,
        "allow-listed": lambda: generate_token("731405", 3600),
        "former owner": lambda: generate_token("U0FORMER", 3600, extra=owner_mint_extra()),
    }[label]()
    client, _state = _owner_chat_client(
        tmp_path, monkeypatch, first=token_auth_middleware(local_only=True)
    )
    async with client:
        resp = await client.get(path, params={"slot": "main", "token": token})
        payload = await resp.json(content_type=None)
    assert (resp.status, payload.get("code")) == (status, code), payload


# A pin id is twelve hex characters when Crew makes it. ``chat_pins.json`` is read as
# written, so a hand-edited file can hold any text. The owner gate refuses a teammate
# on a path that is not in canonical form (``kiro_relay.limits.remote_route_limit``):
# one that holds a ``%``, an empty segment (``//``) or a ``.`` or ``..`` segment. It
# does so on every route of the set, so a teammate cannot remove a pin whose id holds
# a ``%``, holds ``//``, starts with ``/`` or has a dot segment after a slash. The
# owner can.
# (stored id, the status its delete answers the owner, and a teammate)
STORED_PIN_IDS = [
    ("0123456789ab", 200, 200),
    ("a b", 200, 200),
    ("x/y", 200, 200),
    ("tail/", 200, 200),
    ("a%b", 200, 403),
    ("x//y", 200, 403),
    ("/lead", 200, 403),
    ("a/..", 200, 403),
    # A bare dot segment is folded out of the URL, so the request never names the pin.
    (".", 404, 404),
    ("..", 404, 404),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("pin_id", "owner_status", "teammate_status"), STORED_PIN_IDS)
@pytest.mark.parametrize("who", ["owner", "ssm", "relay", "tailscale"])
async def test_removing_a_pin_by_an_id_a_hand_edited_file_holds(
    pin_id: str, owner_status: int, teammate_status: int, who: str, tmp_path, monkeypatch
) -> None:
    from dashboard_chat_pins_helpers import _pin
    from yarl import URL

    from kiro_crew.config.paths import config_dir

    client, state = _owner_chat_client(tmp_path, monkeypatch)
    stored = [_pin(stored_id, "main", f"{n}.0") for n, (stored_id, *_) in enumerate(STORED_PIN_IDS)]
    (config_dir() / "chat_pins.json").write_text(json.dumps(stored), encoding="utf-8")
    state.load_chat_pins()
    assert pin_id in [p["id"] for p in state._chat_pins]
    status = owner_status if who == "owner" else teammate_status
    async with client:
        # The path the web client sends: ``encodeURIComponent`` of the id.
        url = URL("/api/chat/pins/" + quote(pin_id, safe=""), encoded=True)
        resp = await client.delete(url, headers={"X-Test-Who": who})
        text = await resp.text()
    assert resp.status == status, text
    assert (pin_id not in [p["id"] for p in state._chat_pins]) is (status == 200)
    if status == 403:
        assert json.loads(text)["code"] == "owner_only"


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "teammate_status"), [("a%25b", 403), ("%2E", 403), ("0f0f", 404)])
@pytest.mark.parametrize("who", ["owner", "ssm", "relay", "tailscale"])
async def test_removing_a_pin_that_does_not_exist(
    raw: str, teammate_status: int, who: str, tmp_path, monkeypatch
) -> None:
    """No such pin: the owner gets the handler's 404, and a teammate the gate's 403 on
    a path that holds a ``%`` or a dot segment."""
    from yarl import URL

    client, state = _owner_chat_client(tmp_path, monkeypatch)
    async with client:
        url = URL("/api/chat/pins/" + raw, encoded=True)
        resp = await client.delete(url, headers={"X-Test-Who": who})
        payload = await resp.json(content_type=None)
    status = 404 if who == "owner" else teammate_status
    assert resp.status == status, payload
    assert payload["code"] == ("pin_not_found" if status == 404 else "owner_only")
    assert [p["id"] for p in state._chat_pins] == ["p1"]


# ── The per-slot checkpoint ───────────────────────────────────────────────────


def _slot_routes() -> list[tuple[str, str]]:
    from kiro_crew.dashboard.slot_ownership import slot_route_param

    app = web.Application()
    chat_routes.register(app)
    return sorted(
        {
            (r.method, r.resource.canonical)
            for r in app.router.routes()
            if r.method != "HEAD" and r.resource and slot_route_param(r.resource.canonical)
        }
    )


SLOT_ROUTES = _slot_routes()


def _checkpoint_client() -> Any:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware

    async def reached(_request: web.Request) -> web.Response:
        return web.json_response({"reached": True})

    app = _app()
    app.middlewares.extend([_identity, slot_ownership_middleware])
    for method, canonical in SLOT_ROUTES:
        app.router.add_route(method, canonical, reached)
    app.router.add_get("/api/chat/slots", reached)  # outside the family
    return TestClient(TestServer(app))


def _concrete(canonical: str) -> str:
    return "/".join("slot1" if part.startswith("{") else part for part in canonical.split("/"))


def test_the_checkpoint_walk_finds_the_family() -> None:
    assert ("DELETE", "/api/chat/slots/{slot}") in SLOT_ROUTES
    assert len(SLOT_ROUTES) >= 40


@pytest.mark.asyncio
async def test_the_checkpoint_decides_every_per_slot_route() -> None:
    failures = []
    async with _checkpoint_client() as client:
        for method, canonical in SLOT_ROUTES:
            path = _concrete(canonical)
            for who, expect in (
                ("other", 403),
                ("owner", 200),
                ("ssm", 200),
                ("relay", 200),
                ("tailscale", 200),
                ("", 200),  # an internal caller, the claim absent
            ):
                headers = {"X-Test-Who": who} if who else {}
                resp = await client.request(method, path, headers=headers)
                if resp.status != expect:
                    failures.append(f"{method} {canonical} as {who or 'internal'}: {resp.status}")
        # A route outside the family is not the checkpoint's to decide.
        resp = await client.get("/api/chat/slots", headers={"X-Test-Who": "other"})
        if resp.status != 200:
            failures.append(f"GET /api/chat/slots as other: {resp.status}")
    assert failures == []


# ── Messaging-channel dashboard links ─────────────────────────────────────────
#
# A channel mints an allow-listed sender's link under the sender's channel id: being
# the sole allow-listed id does not prove the sender owns the machine. The owner's own
# link (the Slack owner link, `kirocrew token`, or a Telegram, Teams or Webex link from
# the id the owner named for that channel) carries the owner subject with the
# owner-mint claim. These rows drive both kinds of credential through the real token
# auth, the per-slot checkpoint and the real chat routes;
# test_channel_owner_dashboard_link.py mints them through each channel's handler.


def _link_client() -> Any:
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    app = _app()
    app.middlewares.extend([token_auth_middleware(local_only=True), slot_ownership_middleware])
    chat_routes.register(app)
    return TestClient(TestServer(app))


def _owner_link() -> str:
    from kiro_crew.dashboard.token_auth import generate_token
    from kiro_crew.dashboard.token_auth_tokens import owner_mint_extra

    # The owner's own link: the configured owner's subject.
    return generate_token(OWNER, 3600, extra=owner_mint_extra())


async def _owner_only(resp) -> bool:
    if resp.status != 403:
        return False
    return (await resp.json(content_type=None)).get("code") == "owner_only"


@pytest.mark.asyncio
@pytest.mark.parametrize(("label", "refused"), [("owner link", False), ("allow-listed", True)])
async def test_a_channel_link_on_chat_send_and_a_per_slot_route(label: str, refused: bool) -> None:
    from kiro_crew.dashboard.token_auth import generate_token

    # A Telegram user id, as the channel mints it for every allow-listed user who
    # is not the named owner, including a sole one.
    token = _owner_link() if label == "owner link" else generate_token("731405", 3600)
    async with _link_client() as client:
        send = await client.post(
            "/api/chat",
            params={"token": token},
            json={"slot": "main", "message": "/context clear"},
        )
        assert await _owner_only(send) is refused
        slot = await client.delete("/api/chat/slots/main", params={"token": token})
        assert await _owner_only(slot) is refused


# ── The OpenAI-compatible completions route ───────────────────────────────────


def _completions_client(owner_id: str = OWNER, *, token_auth: bool = False) -> Any:
    """The real ``POST /v1/chat/completions`` behind the checkpoint, beside the owner's
    chat ``main``. Returns the client, the name of every chat the handler opened,
    and a stand-in for the agent turn that answers at once."""
    from aiohttp.test_utils import TestClient, TestServer
    from test_openai_compat import _READY_KIRO_PREREQUISITE, _make_slot

    from kiro_crew.dashboard import openai_compat
    from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    app = _app()
    app["kiro_prerequisite_service"] = _READY_KIRO_PREREQUISITE
    # The handler reads much more of the dashboard state than the gate does, so
    # the gate's attributes go on a mock, as test_openai_compat's state is.
    state = app["state"] = MagicMock(**{**vars(app["state"]), "owner_id": owner_id})
    state._background_tasks = set()
    state.session_still_loading = AsyncMock(return_value=False)
    opened: list[str] = []

    def get_or_create_slot(name: str, workspace: str | None = "default") -> Any:
        opened.append(name)
        if name not in state._slots:
            slot = state._slots[name] = _make_slot()
            slot.key, slot._app = name, ""
        return state._slots[name]

    async def turn(_state, slot, _prompt, **_kwargs) -> None:
        slot._pending.extend([{"role": "assistant", "content": "ok"}, {"cls": "done"}])
        slot.event.set()

    get_or_create_slot("main")
    opened.clear()
    state.get_or_create_slot = get_or_create_slot
    first = token_auth_middleware(local_only=True) if token_auth else _identity
    app.middlewares.extend([first, slot_ownership_middleware])
    app.router.add_post("/v1/chat/completions", openai_compat.api_completions)
    return TestClient(TestServer(app)), opened, AsyncMock(side_effect=turn)


def _completion(named: bool) -> dict:
    body: dict = {"model": "vanellope", "messages": [{"role": "user", "content": "hi"}]}
    if named:
        body["id"] = "main"
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True], ids=["new chat", "owner's chat"])
@pytest.mark.parametrize(
    ("who", "refused"), [("other", True), ("owner", False), ("relay", False), ("", False)]
)
async def test_a_completion_takes_the_chat_send_gate(named: bool, who: str, refused: bool) -> None:
    """A completion runs a turn on the chat its body ``id`` names, or on a new one,
    so the checkpoint decides it like ``POST /api/chat``: another dashboard session
    is refused before any chat is opened or any turn runs."""
    from kiro_crew.dashboard import openai_compat

    client, opened, turn = _completions_client()
    headers = {"X-Test-Who": who} if who else {}
    with patch.object(openai_compat, "_run_chat", turn):
        async with client:
            resp = await client.post(
                "/v1/chat/completions", json=_completion(named), headers=headers
            )
            payload = await resp.json(content_type=None)
    if refused:
        assert (resp.status, payload.get("code")) == (403, "owner_only")
        assert (opened, turn.await_count) == ([], 0)
    else:
        assert resp.status == 200, payload
        assert turn.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True], ids=["new chat", "owner's chat"])
async def test_an_app_on_a_completion_keeps_the_handlers_answer(named: bool) -> None:
    """The checkpoint leaves an app caller to the handler's app isolation."""
    from kiro_crew.dashboard import openai_compat

    client, _opened, turn = _completions_client()
    with patch.object(openai_compat, "_run_chat", turn):
        async with client:
            resp = await client.post(
                "/v1/chat/completions", json=_completion(named), headers={"X-Test-Who": "app"}
            )
            payload = await resp.json(content_type=None)
    assert (resp.status, payload["error"]["type"]) == (403, "forbidden"), payload
    assert turn.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("label", "owner_id", "refused"),
    [("owner link", OWNER, False), ("no owner set", "", False), ("allow-listed", OWNER, True)],
)
async def test_a_link_on_a_completion(label: str, owner_id: str, refused: bool) -> None:
    """Through real token auth: the owner's link, which ``kirocrew token`` mints under
    the owner's id (or ``local-app`` while no owner is set), passes; an allow-listed
    channel user's link is refused."""
    from kiro_crew.dashboard import openai_compat
    from kiro_crew.dashboard.token_auth import generate_token
    from kiro_crew.dashboard.token_auth_tokens import owner_mint_extra

    if label == "allow-listed":
        token = generate_token("731405", 3600)
    else:
        token = generate_token(owner_id or "local-app", 3600, extra=owner_mint_extra())
    client, _opened, turn = _completions_client(owner_id, token_auth=True)
    with patch.object(openai_compat, "_run_chat", turn):
        async with client:
            resp = await client.post(
                "/v1/chat/completions", params={"token": token}, json=_completion(False)
            )
            assert await _owner_only(resp) is refused, resp.status
            assert turn.await_count == (0 if refused else 1), resp.status
