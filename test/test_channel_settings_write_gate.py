"""A channel connection's writes answer only the machine owner, on this machine too.

``PUT /api/<channel>/config`` for every messaging channel, the Slack reconnect and
owner-claim routes, and linking WhatsApp or Weixin. Each one holds a channel's token,
its allow-list or who owns the Crew, so a dashboard session that is neither the owner
nor a teammate (a messaging allow-list link) is refused 403 ``owner_only`` even when
it is opened in a browser on the gateway's own machine, before the direct-local check.

Each route is walked from the registered route table, so a write added to these
families later is checked too. The owner, an internal caller and an app token on this
machine reach the handler as before, and the Teams Bot Framework webhook is not
judged by this gate.
"""

from __future__ import annotations

import inspect
import json
import pkgutil
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401

from kiro_crew.dashboard import messaging_api
from kiro_crew.dashboard.handlers.weixin_qr import setup_weixin_routes
from kiro_crew.dashboard.handlers.whatsapp_setup import setup_whatsapp_routes
from kiro_crew.dashboard.routes import messaging
from kiro_crew.shared_crew import owner, people

pytestmark = pytest.mark.usefixtures("host_isolation")

OWNER = "U0OWNER"
OTHER_USER = "U0SOMEONEELSE"

_CHANNELS = "slack|discord|telegram|webex|imessage|signal|wecom|feishu|teams|whatsapp|weixin"
_FAMILY = re.compile(rf"\A/api/(?:(?:{_CHANNELS})/|channels/(?:whatsapp|weixin)/)")

#: Routes in the family this gate leaves alone: every Slack shared-access route asks
#: the owner gate itself, and the Feishu SDK install keeps its own owner check.
_OWN_GATE_FAMILY = re.compile(r"\A/api/slack/shared-access(?:/|\Z)")
_OWN_GATE = frozenset({("POST", "/api/feishu/sdk/install")})

#: The owner-claim GET lists the candidates whose confirm writes the owner.
_GATED_READS = frozenset({"/api/slack/owner-claim"})

#: Every write this gate covers. The walk must find exactly these.
EXPECTED = frozenset(
    {
        ("PUT", "/api/slack/config"),
        ("POST", "/api/slack/reconnect"),
        ("GET", "/api/slack/owner-claim"),
        ("POST", "/api/slack/owner-claim/start"),
        ("POST", "/api/slack/owner-claim/cancel"),
        ("POST", "/api/slack/owner-claim/confirm"),
        ("PUT", "/api/discord/config"),
        ("PUT", "/api/telegram/config"),
        ("PUT", "/api/webex/config"),
        ("PUT", "/api/imessage/config"),
        ("PUT", "/api/signal/config"),
        ("PUT", "/api/wecom/config"),
        ("PUT", "/api/feishu/config"),
        ("PUT", "/api/teams/config"),
        ("PUT", "/api/whatsapp/config"),
        ("POST", "/api/channels/whatsapp/qr/start"),
        ("POST", "/api/channels/whatsapp/unlink"),
        ("POST", "/api/channels/weixin/qr/start"),
        ("PUT", "/api/weixin/config"),
    }
)


class _NoNetworkWeixinClient:
    """Stands in for the iLink client: the QR start fails as if iLink were down."""

    def __init__(self, **_: Any) -> None:
        pass

    async def connect(self) -> None:
        raise OSError("no network in this test")

    async def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _fresh(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    people.reset_for_tests()
    owner.set_owner_subject(OWNER)
    with (
        patch("kiro_crew.sel.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.handlers.weixin_qr.WeixinClient", _NoNetworkWeixinClient),
        patch("kiro_crew.dashboard.handlers.weixin_qr._resolve_weixin_proxy", return_value=""),
    ):
        yield
    people.reset_for_tests()


def _registered_routes() -> list[web.AbstractRoute]:
    """Every route the channel settings families register."""
    app = web.Application()
    messaging.register(app)
    setup_whatsapp_routes(app)
    setup_weixin_routes(app)
    return list(app.router.routes())


def _covered_writes() -> list[tuple[str, str, Any]]:
    """Every registered write of the channel settings families, plus the owner-claim GET."""
    picked: list[tuple[str, str, Any]] = []
    for route in _registered_routes():
        canonical = route.resource.canonical if route.resource else ""
        if not _FAMILY.match(canonical) or _OWN_GATE_FAMILY.match(canonical):
            continue
        if (route.method, canonical) in _OWN_GATE:
            continue
        # ``add_get`` also adds a HEAD for each GET; the GET is the one walked.
        if route.method == "HEAD" or (route.method == "GET" and canonical not in _GATED_READS):
            continue
        picked.append((route.method, canonical, route.handler))
    return picked


WRITES = _covered_writes()
IDS = [f"{method} {path}" for method, path, _ in WRITES]


def _app() -> web.Application:
    app = web.Application()
    # No channel runs: an admitted write answers its handler's own refusal.
    app["state"] = SimpleNamespace(
        owner_id=OWNER,
        slack_client=None,
        slack_reconnect=None,
        slack_owner_claim=None,
        channel_transports={},
        teams_on_activity=None,
    )
    return app


def _on_this_machine(method: str, path: str) -> Any:
    """A request from a browser on the gateway's host: a loopback peer, no proxy headers."""
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda key, default=None: (
        ("127.0.0.1", 50123) if key == "peername" else default
    )
    return make_mocked_request(method, path, app=_app(), transport=transport)


def _request(who: str, method: str, path: str) -> Any:
    request = _on_this_machine(method, path)
    if who == "internal":
        # ``token_auth`` leaves ``app`` absent for an X-Internal-Secret caller.
        request["internal_auth"] = True
        request["user"] = OWNER
        return request
    if who == "app":
        request["app"] = "notes"
        request["user"] = OWNER
        return request
    request["app"] = ""
    request["is_dashboard_user"] = True
    request["user"] = OWNER if who == "owner" else OTHER_USER
    return request


def _is_owner_refusal(resp: web.StreamResponse) -> bool:
    if resp.status != 403:
        return False
    body = resp.text if isinstance(resp, web.HTTPException) else resp.body
    return json.loads(body or b"{}").get("code") == "owner_only"


async def _answer(handler, request) -> web.StreamResponse:
    """What *handler* answers *request*; any other exception propagates and fails the test."""
    try:
        return await handler(request)
    except web.HTTPException as exc:
        return exc


def test_the_walk_finds_every_channel_connection_write() -> None:
    assert {(method, path) for method, path, _ in WRITES} == EXPECTED
    assert len(WRITES) == len(EXPECTED)


def test_every_channel_settings_module_is_walked() -> None:
    # A new ``<channel>_settings.py`` must add its channel to ``_CHANNELS``, or the
    # walk above never reaches its routes.
    walked = set(_CHANNELS.split("|"))
    missing = sorted(
        name.removesuffix("_settings")
        for info in pkgutil.iter_modules(messaging_api.__path__)
        if (name := info.name).endswith("_settings")
        and name.removesuffix("_settings") not in walked
    )
    assert not missing, f"channel settings modules not in _CHANNELS: {missing}"


def _settings_module_of(handler: Any) -> str:
    """The ``<channel>_settings`` module *handler* is defined in, or ``""``.

    ``handler.__module__`` cannot say: the handlers facade composes every owner's
    functions onto its own globals, so it reads ``kiro_crew.dashboard.handlers.messaging``
    (see ``messaging_api/__init__.py``). The source file still names the owner.
    """
    code = getattr(inspect.unwrap(handler), "__code__", None)
    source = Path(code.co_filename) if code else None
    if source is None or source.parent != Path(messaging_api.__file__).parent:
        return ""
    return source.stem if source.stem.endswith("_settings") else ""


def _settings_module_writes() -> set[tuple[str, str]]:
    return {
        (route.method, route.resource.canonical)
        for route in _registered_routes()
        if route.method not in ("GET", "HEAD")
        and route.resource is not None
        and _settings_module_of(route.handler)
    }


def test_every_write_of_a_channel_settings_module_is_walked() -> None:
    # A write whose handler lives in a ``*_settings.py`` module but whose path is
    # outside every walked prefix would ship without the owner check.
    found = _settings_module_writes()
    # The scan must see the settings writes it already knows, or it checks nothing.
    assert ("PUT", "/api/telegram/config") in found, sorted(found)
    walked = {(method, path) for method, path, _ in WRITES}
    unwalked = sorted(found - walked - _OWN_GATE)
    assert not unwalked, f"channel settings writes neither walked nor in _OWN_GATE: {unwalked}"


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "handler"), WRITES, ids=IDS)
async def test_another_session_on_this_machine_is_refused(method, path, handler) -> None:
    assert _is_owner_refusal(await _answer(handler, _request("other", method, path)))


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "handler"), WRITES, ids=IDS)
@pytest.mark.parametrize("who", ("owner", "internal", "app"))
async def test_the_owner_and_other_callers_reach_the_handler(who, method, path, handler) -> None:
    # Nothing is set up here, so each handler answers its own refusal (bad body,
    # channel not running, no claim window, iLink unreachable), never a 403.
    resp = await _answer(handler, _request(who, method, path))
    assert resp.status != 403, (who, path, resp.status)


@pytest.mark.asyncio
async def test_the_teams_webhook_is_not_judged_by_the_owner_gate() -> None:
    app = web.Application()
    messaging.register(app)
    (handler,) = [
        r.handler
        for r in app.router.routes()
        if r.method == "POST" and r.resource and r.resource.canonical == "/api/messaging/teams"
    ]
    resp = await _answer(handler, _request("other", "POST", "/api/messaging/teams"))
    assert resp.status == 503
