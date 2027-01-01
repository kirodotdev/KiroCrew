"""The Web Push subscribe rule through the shipped token auth and the SSM gate.

``test_web_push_teammate_gate`` publishes each caller's claims itself. Here nothing is
published by the test: real sockets, the real token middleware, a real invite, the
real handlers and store, as ``test_shared_crew_ssm`` sets them up. A guest who also
carries the owner's own token is still the guest, and a revoked invite reaches nothing.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_notification_push_routes import _fake_subscription, _make_state
from test_shared_crew_ssm import INSTANCE, OWNER, Servers, _join, _owner_token

from kiro_crew.dashboard import ssm_gate, tailnet_live_allowlist
from kiro_crew.dashboard.handlers.notifications_push import (
    api_push_subscribe,
    api_push_unsubscribe,
    api_vapid_public_key,
)
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.shared_crew import access_set, ssm, ssm_invites, teammate_gate

pytestmark = pytest.mark.usefixtures("host_isolation")

KEY = "/api/notifications/push/vapid-public-key"
SUBSCRIBE = "/api/notifications/push/subscribe"
UNSUBSCRIBE = "/api/notifications/push/unsubscribe"


@pytest.fixture(autouse=True)
def _isolated(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[None]:
    """The stores ``test_shared_crew_ssm`` isolates, and no live DNS for the push host."""
    import kiro_crew.dashboard.revocation_gen as rg
    import kiro_crew.dashboard.token_auth as ta

    _floor_monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(ssm_invites, "root", lambda: tmp_path / "ssm")
    _floor_monkeypatch.setattr(rg, "_gen", 0)
    _floor_monkeypatch.setattr(ta, "_revoked_store_singleton", None)
    _floor_monkeypatch.setattr(
        "kiro_crew.link_unfurl._default_resolve", lambda _host, _port: ["93.184.216.34"]
    )
    ssm_invites._reset_for_tests()
    ssm._reset_for_tests()
    ta._state.clear_all()
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    access_set.install((), owner_login="owner@example.com", owner_user_id="11")
    yield
    ta._state.clear_all()
    ssm_invites._reset_for_tests()
    ssm._reset_for_tests()
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()


@pytest_asyncio.fixture
async def crew(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Any]:
    """One app on the dashboard port and the SSM port, with the gate innermost."""
    ref = ssm_gate.GateRef()
    app = web.Application(middlewares=[token_auth_middleware(ssm_gate=ref)])
    state = _make_state(monkeypatch, tmp_path)
    state.owner_id = ""  # the implicit local owner, ``local-app``
    app["state"] = state
    teammate_gate.install(app)
    app.router.add_get(KEY, api_vapid_public_key)
    app.router.add_post(SUBSCRIBE, api_push_subscribe)
    app.router.add_post(UNSUBSCRIBE, api_push_unsubscribe)
    runner = web.AppRunner(app)
    await runner.setup()
    ports: list[int] = []
    for _ in range(2):
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        ports.append(site._server.sockets[0].getsockname()[1])  # type: ignore[union-attr]
    ref.gate = ssm_gate.SsmGate(port=ports[1])
    ssm.note_listener(ssm.Listener(ssm.STATE_ACTIVE, "", ports[1], ssm.Target(INSTANCE)))
    servers = Servers(ports[0], ports[1], runner)
    servers.store = state.push_subscription_store  # type: ignore[attr-defined]
    try:
        yield servers
    finally:
        await runner.cleanup()


async def _ask(
    port: int,
    method: str,
    path: str,
    *,
    cookies: dict[str, str] | None = None,
    token: str = "",
    body: Any = None,
) -> tuple[int, dict]:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as client:
        async with client.request(
            method,
            f"http://127.0.0.1:{port}{path}",
            json=body,
            cookies=cookies,
            params={"token": token} if token else None,
            allow_redirects=False,
        ) as resp:
            try:
                answer = await resp.json(content_type=None)
            except ValueError:
                answer = {}
            return resp.status, answer if isinstance(answer, dict) else {}


@pytest.mark.asyncio
@pytest.mark.parametrize("with_owner_token", [False, True], ids=["invite", "invite+owner-token"])
async def test_an_invite_guest_stores_no_subscription_whatever_else_they_carry(
    crew: Any, with_owner_token: bool
) -> None:
    _id, credential = ssm_invites.create("Dana")
    cookies = await _join(crew.ssm, credential)
    if with_owner_token:
        cookies = {**cookies, f"mc_token_{crew.ssm}": _owner_token()}
    status, body = await _ask(
        crew.ssm, "POST", SUBSCRIBE, cookies=cookies, body=_fake_subscription()
    )
    assert (status, body.get("code")) == (403, "owner_only")
    assert crew.store.all() == []
    # What the guest keeps: the key, and taking a subscription out.
    row = crew.store.add(_fake_subscription())
    status, body = await _ask(crew.ssm, "GET", KEY, cookies=cookies)
    assert status == 200 and body["publicKey"]
    status, body = await _ask(
        crew.ssm, "POST", UNSUBSCRIBE, cookies=cookies, body={"endpoint": row["endpoint"]}
    )
    assert (status, body) == (200, {"ok": True, "removed": True})


@pytest.mark.asyncio
async def test_the_owner_subscribes_on_the_dashboard_port(crew: Any) -> None:
    token = _owner_token()
    sub = _fake_subscription()
    status, body = await _ask(crew.main, "GET", KEY, token=token)
    assert status == 200 and body["publicKey"]
    status, body = await _ask(crew.main, "POST", SUBSCRIBE, token=token, body=sub)
    assert (status, body) == (200, {"ok": True, "endpoint": sub["endpoint"]})
    assert [row["endpoint"] for row in crew.store.all()] == [sub["endpoint"]]
    status, body = await _ask(
        crew.main, "POST", UNSUBSCRIBE, token=token, body={"endpoint": sub["endpoint"]}
    )
    assert (status, body) == (200, {"ok": True, "removed": True})
    assert OWNER == "local-app"


@pytest.mark.asyncio
async def test_a_revoked_invite_reaches_none_of_the_three_routes(crew: Any) -> None:
    invite_id, credential = ssm_invites.create("Dana")
    cookies = await _join(crew.ssm, credential)
    row = crew.store.add(_fake_subscription())
    assert ssm_invites.revoke(invite_id)
    for method, path, body in (
        ("GET", KEY, None),
        ("POST", SUBSCRIBE, _fake_subscription()),
        ("POST", UNSUBSCRIBE, {"endpoint": row["endpoint"]}),
    ):
        status, answer = await _ask(crew.ssm, method, path, cookies=cookies, body=body)
        assert (status, answer.get("code")) == (403, "ssm_refused"), path
    assert [r["endpoint"] for r in crew.store.all()] == [row["endpoint"]]
