"""The press token: one credential for one channel press of one change card.

``change_card_press_token`` mints a token that authorizes exactly one request the
gateway sends to its own loopback listener: that card, that revision, that op and
step, that method, path and body, for the owner's press it was minted for, once,
within 60 seconds. The token is a nonce only this process holds, with the request
kept beside it. ``change_card_press_gate`` is the token-auth arm that reads it: a
request carrying ``X-Card-Press`` is decided there alone, and a verified one is the
owner.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import change_card_press_gate as gate
from kiro_crew.dashboard import change_card_press_token as press_token

CARD = "cc_abcdefgh1234"
PATH = f"/v1/crew/owner/cards/{CARD}/decision"
BODY = json.dumps({"decision": "apply", "revision": 3}).encode()
PRESSER = "slack:UOWNER0001"
GRANT = press_token.PressGrant(CARD, 3, "apply", 0, "POST", PATH, PRESSER)


class _Clock:
    def __init__(self) -> None:
        self.now = 5_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(press_token, "clock", c)
    press_token.reset()
    yield c
    press_token.reset()


def _mint(**over):
    args = dict(card_id=CARD, revision=3, op="apply", step=0, method="POST", path=PATH, body=BODY)
    args.update(over)
    return press_token.mint(**args, presser=PRESSER)


def _check(token, **over):
    args = dict(card_id=CARD, revision=3, op="apply", step=0, method="POST", path=PATH, body=BODY)
    args.update(over)
    return press_token.check(token, **args)


def test_a_minted_token_verifies_once_for_its_own_request(clock):
    token = _mint()
    assert _check(token) == GRANT
    assert _check(token) is None


def test_a_replayed_token_a_token_for_another_step_an_expired_token_and_an_edited_body_are_refused(
    clock,
):
    replayed = _mint()
    assert _check(replayed) is not None
    assert _check(replayed) is None

    assert _check(_mint(), step=1) is None
    assert _check(_mint(), body=json.dumps({"decision": "undo", "revision": 3}).encode()) is None

    expired = _mint()
    clock.now += press_token.LIFETIME_SECS + 1
    assert _check(expired) is None


def test_a_token_for_another_card_revision_op_method_or_path_is_refused(clock):
    assert _check(_mint(), card_id="cc_zzzzzzzz9999") is None
    assert _check(_mint(), revision=4) is None
    assert _check(_mint(), op="undo") is None
    assert _check(_mint(), method="DELETE") is None
    assert _check(_mint(), path=PATH + "?x=1") is None


def test_a_refused_check_still_spends_the_token(clock):
    token = _mint()
    assert _check(token, step=1) is None
    assert _check(token) is None


def test_a_token_this_process_never_minted_or_no_longer_holds_is_refused(clock):
    token = _mint()
    assert _check(token[:-1] + ("A" if token[-1] != "A" else "B")) is None
    # Minted, then forgotten: a restart drops every unspent token.
    press_token.reset()
    assert _check(token) is None
    assert _check("") is None
    assert _check("not-a-token") is None


def test_minting_past_the_cap_forgets_the_oldest_token(clock):
    first = _mint()
    for _ in range(press_token.NONCES_MAX):
        _mint()
    assert len(press_token._unspent) == press_token.NONCES_MAX
    assert _check(first) is None


# ── the token-auth arm ──


class _State:
    owner_id = ""


def _app(seen: list[dict]) -> web.Application:
    async def decide(request: web.Request) -> web.Response:
        body = await request.json()
        seen.append(
            {
                "user": request.get("user"),
                "app": request.get("app"),
                "dashboard": request.get("is_dashboard_user"),
                "grant": request.get(gate.REQUEST_KEY),
                "body": body,
            }
        )
        return web.json_response({"ok": True})

    async def publish(_request: web.Request) -> None:
        return None

    @web.middleware
    async def arm(request: web.Request, handler):
        if gate.carries_press(request):
            return await gate.admit(request, handler, publish=publish)
        return web.json_response({"error": "no credential"}, status=401)

    app = web.Application(middlewares=[arm])
    app["state"] = _State()
    app.router.add_post("/v1/crew/owner/cards/{card_id}/decision", decide)
    app.router.add_post("/api/config/kirocrew", decide)
    return app


def _serve(fn):
    seen: list[dict] = []

    async def main():
        client = TestClient(TestServer(_app(seen)))
        await client.start_server()
        try:
            return await asyncio.wait_for(fn(client), timeout=30)
        finally:
            await client.close()

    return asyncio.run(main()), seen


def _press_headers(token: str, **over) -> dict[str, str]:
    headers = {
        press_token.PRESS_HEADER: token,
        "X-Card-Id": CARD,
        "X-Card-Revision": "3",
        "X-Card-Op": "apply",
        "X-Card-Step": "0",
        "Content-Type": "application/json",
    }
    headers.update(over)
    return headers


@pytest.fixture
def loopback(monkeypatch):
    # The test client's peer is loopback already; pinned so the arm's own reading is tested.
    monkeypatch.setattr(gate, "_from_loopback", lambda request: True)


def test_a_verified_press_is_the_owner_and_reaches_the_route_once(clock, loopback, monkeypatch):
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )
    token = _mint()

    async def go(c):
        first = await c.post(PATH, data=BODY, headers=_press_headers(token))
        again = await c.post(PATH, data=BODY, headers=_press_headers(token))
        return first.status, again.status

    (first, again), seen = _serve(go)
    assert (first, again) == (200, 403)
    assert len(seen) == 1
    assert seen[0]["user"] == "local-app" and seen[0]["app"] == ""
    assert seen[0]["dashboard"] is True
    assert seen[0]["grant"] == GRANT
    assert seen[0]["body"] == {"decision": "apply", "revision": 3}
    assert [(r["outcome"], r["resources"]) for r in rows][0] == (
        "allowed",
        f"POST {PATH} presser={PRESSER}",
    )


def test_a_request_with_the_internal_secret_is_never_a_press(clock, loopback):
    token = _mint()

    async def go(c):
        r = await c.post(
            PATH, data=BODY, headers=_press_headers(token, **{"X-Internal-Secret": "anything"})
        )
        return r.status

    status, seen = _serve(go)
    assert status == 403 and seen == []


def test_a_press_from_a_peer_that_is_not_loopback_is_refused(clock, monkeypatch):
    monkeypatch.setattr(gate, "_from_loopback", lambda request: False)
    token = _mint()

    async def go(c):
        return (await c.post(PATH, data=BODY, headers=_press_headers(token))).status

    status, seen = _serve(go)
    assert status == 403 and seen == []


def test_a_press_whose_headers_name_another_card_step_is_refused(clock, loopback):
    async def go(c):
        statuses = []
        for over in ({"X-Card-Step": "1"}, {"X-Card-Op": "undo"}, {"X-Card-Revision": "2"}):
            statuses.append(
                (await c.post(PATH, data=BODY, headers=_press_headers(_mint(), **over))).status
            )
        return statuses

    statuses, seen = _serve(go)
    assert statuses == [403, 403, 403] and seen == []


def test_a_press_token_cannot_reach_another_route(clock, loopback):
    token = _mint(path="/api/config/kirocrew")

    async def go(c):
        return (
            await c.post("/api/config/kirocrew", data=BODY, headers=_press_headers(token))
        ).status

    status, seen = _serve(go)
    assert status == 403 and seen == []


def test_an_edited_body_is_refused_at_the_arm(clock, loopback):
    token = _mint()
    edited = json.dumps({"decision": "undo", "revision": 3}).encode()

    async def go(c):
        return (await c.post(PATH, data=edited, headers=_press_headers(token))).status

    status, seen = _serve(go)
    assert status == 403 and seen == []


@pytest.mark.parametrize("revision", ["\u00b2", "\u0661", "-1", "1e3", "+3", ""])
def test_a_card_header_that_is_not_ascii_digits_is_refused_and_audited(
    clock, loopback, monkeypatch, revision
):
    """A superscript or another script's digit passes ``str.isdigit``; never ``int``'s 500."""
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    )

    async def go(c):
        r = await c.post(
            PATH, data=BODY, headers=_press_headers(_mint(), **{"X-Card-Revision": revision})
        )
        return r.status, await r.json()

    (status, body), seen = _serve(go)
    assert (status, body["code"]) == (403, "card_press_refused") and seen == []
    assert [(r["outcome"], r["error"]) for r in rows] == [("denied", "malformed card headers")]
