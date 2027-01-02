"""Discord, Telegram, Webex, WeCom and WeChat requests skip the forward proxy for a NO_PROXY host."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.discord.client import DiscordClient
from kiro_crew.http_proxy import ProxyUnavailable
from kiro_crew.telegram.client import TelegramClient
from kiro_crew.webex.client import _API_BASE as _WEBEX_API_BASE
from kiro_crew.webex.client import WebexClient
from kiro_crew.wecom.client import WeComClient
from kiro_crew.weixin.client import WeixinClient

_PROXY = "http://proxy.invalid:8080"
_CHANNEL_HOSTS = (
    "discord.com,discord.gg,discordapp.com,api.telegram.org,webexapis.com,wbx2.com,weixin.qq.com"
)
_CASES = [("", _PROXY), (_CHANNEL_HOSTS, None)]


@pytest.fixture(autouse=True)
def _no_proxy_env(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
        _floor_monkeypatch.delenv(name, raising=False)
        _floor_monkeypatch.delenv(name.upper(), raising=False)


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self.headers: dict[str, str] = {}

    async def json(self, content_type: Any = None) -> dict:
        return {}


class _JsonResp(_Resp):
    """A 200 whose JSON body is *body*."""

    def __init__(self, body: dict) -> None:
        super().__init__(200)
        self._body = body

    async def json(self, content_type: Any = None) -> dict:
        return self._body


class _CM:
    def __init__(self, outcome: Any) -> None:
        self._outcome = outcome

    async def __aenter__(self) -> Any:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _Session:
    """Records each call's URL and ``proxy``; a call with no scripted outcome fails."""

    closed = False

    def __init__(self, *outcomes: Any) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._outcomes = list(outcomes)

    def _record(self, url: str, kwargs: dict) -> _CM:
        self.calls.append((url, kwargs.get("proxy")))
        if self._outcomes:
            return _CM(self._outcomes.pop(0))
        return _CM(aiohttp.ClientError("stop"))

    def request(self, method: str, url: str, **kwargs: Any) -> _CM:
        return self._record(url, kwargs)

    def get(self, url: str, **kwargs: Any) -> _CM:
        return self._record(url, kwargs)

    def post(self, url: str, **kwargs: Any) -> _CM:
        return self._record(url, kwargs)

    def head(self, url: str, **kwargs: Any) -> _CM:
        return self._record(url, kwargs)

    def ws_connect(self, url: str, **kwargs: Any) -> _CM:
        return self._record(url, kwargs)

    async def close(self) -> None:
        self.closed = True


def _bind(client: Any, session: _Session, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ensure() -> _Session:
        return session

    monkeypatch.setattr(client, "_ensure_session", _ensure)


def _hosts(session: _Session) -> list[str]:
    return [url.split("/")[2] for url, _ in session.calls]


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "expected"), _CASES)
async def test_discord_paths_honour_no_proxy(monkeypatch, tmp_path, no_proxy, expected):
    monkeypatch.setenv("NO_PROXY", no_proxy)
    client = DiscordClient(token="t", proxy=_PROXY)
    session = _Session(_Resp(204))
    _bind(client, session, monkeypatch)

    await client._api("POST", "/channels/c1/typing", {})
    with pytest.raises(aiohttp.ClientError):
        await client._run_connection()
    with pytest.raises(ValueError, match="transport error"):
        await client.download_attachment(
            "https://cdn.discordapp.com/attachments/1/2/a.png", str(tmp_path / "a.png")
        )

    assert _hosts(session) == ["discord.com", "gateway.discord.gg", "cdn.discordapp.com"]
    assert [proxy for _, proxy in session.calls] == [expected] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "expected"), _CASES)
async def test_webex_paths_honour_no_proxy(monkeypatch, tmp_path, no_proxy, expected):
    monkeypatch.setenv("NO_PROXY", no_proxy)
    client = WebexClient(token="t", proxy=_PROXY)
    content = f"{_WEBEX_API_BASE}/contents/abc"
    # U2C discovery fails, device create answers 409, the device list fails.
    session = _Session(aiohttp.ClientError("u2c"), _Resp(409))
    _bind(client, session, monkeypatch)

    assert await client._get_websocket_url() == ""
    assert await client._api("GET", "/people/me", None) is None
    assert (
        await client.send_file("r1", "hi", data=b"x", filename="a.txt", mimetype="text/plain")
        is None
    )
    assert await client.head_content(content) == ("", "", 0)
    with pytest.raises(ValueError):
        await client.download_content(content, str(tmp_path / "a"))

    async def _me() -> bool:
        return True

    async def _ws_url() -> str:
        return "wss://mercury-connection-a.wbx2.com/v1/apps/wx2/registrations/x/messages"

    monkeypatch.setattr(client, "_fetch_me", _me)
    monkeypatch.setattr(client, "_get_websocket_url", _ws_url)
    with pytest.raises(aiohttp.ClientError):
        await client._connect_and_serve()

    assert _hosts(session) == [
        "u2c.wbx2.com",
        "wdm-a.wbx2.com",
        "wdm-a.wbx2.com",
        "webexapis.com",
        "webexapis.com",
        "webexapis.com",
        "webexapis.com",
        "mercury-connection-a.wbx2.com",
    ]
    assert [proxy for _, proxy in session.calls] == [expected] * 8


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "expected"), _CASES)
async def test_wecom_paths_honour_no_proxy(monkeypatch, no_proxy, expected):
    monkeypatch.setenv("NO_PROXY", no_proxy)
    client = WeComClient(
        wecom_bot_id="b", secret="s", ws_url="wss://openws.work.weixin.qq.com", proxy=_PROXY
    )
    session = _Session()
    client._session = session  # type: ignore[assignment]

    assert (
        await client.send_reply("https://qyapi.weixin.qq.com/cgi-bin/aibot/response", "hi") is False
    )
    with pytest.raises(aiohttp.ClientError):
        await client._connect_and_serve()

    assert _hosts(session) == ["qyapi.weixin.qq.com", "openws.work.weixin.qq.com"]
    assert [proxy for _, proxy in session.calls] == [expected] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "expected"), _CASES)
async def test_weixin_paths_honour_no_proxy(monkeypatch, no_proxy, expected):
    monkeypatch.setenv("HTTPS_PROXY", _PROXY)
    monkeypatch.setenv("NO_PROXY", no_proxy)
    client = WeixinClient(token="t")
    session = _Session()
    client._session = session

    with pytest.raises(aiohttp.ClientError):
        await client.get_bot_qrcode()
    with pytest.raises(aiohttp.ClientError):
        await client.get_updates("")

    assert _hosts(session) == ["ilinkai.weixin.qq.com"] * 2
    assert [proxy for _, proxy in session.calls] == [expected] * 2


async def _telegram_request_proxy(client: TelegramClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The ``proxy`` one Bot API request of *client* is sent with."""
    session = _Session()
    _bind(client, session, monkeypatch)
    assert await client._api("sendMessage", {"chat_id": 1, "text": "hi"}) is None
    ((_, proxy),) = session.calls
    return proxy


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "expected"), _CASES)
async def test_telegram_paths_honour_no_proxy(monkeypatch, tmp_path, no_proxy, expected):
    monkeypatch.delenv("TELEGRAM_API_BASE_URL", raising=False)
    monkeypatch.setenv("NO_PROXY", no_proxy)
    client = TelegramClient(token="t", proxy=_PROXY)
    # sendMessage fails, getMe fails, then getFile answers and the download fails.
    session = _Session(
        aiohttp.ClientError("api"),
        aiohttp.ClientError("raw"),
        _JsonResp({"ok": True, "result": {"file_path": "docs/a.bin"}}),
    )
    _bind(client, session, monkeypatch)

    assert await client._api("sendMessage", {"chat_id": 1, "text": "hi"}) is None
    with pytest.raises(aiohttp.ClientError):
        await client.get_me()
    with pytest.raises(ValueError, match="transport error"):
        await client.download_file("file-id", str(tmp_path / "a.bin"))

    assert _hosts(session) == ["api.telegram.org"] * 4
    assert [proxy for _, proxy in session.calls] == [expected] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy"])
async def test_telegram_reads_its_forward_proxy_from_the_environment(monkeypatch, name):
    # A proxy variable wins over the OS settings, which are not read at all.
    monkeypatch.setenv(name, _PROXY)
    monkeypatch.setattr(
        "kiro_crew.http_proxy._system_proxies", lambda: pytest.fail("read the OS settings")
    )
    assert await _telegram_request_proxy(TelegramClient(token="t"), monkeypatch) == _PROXY


@pytest.mark.asyncio
@pytest.mark.parametrize("no_proxy", [None, "other.example"], ids=["no-variable", "lone-no-proxy"])
async def test_telegram_falls_back_to_the_os_proxy_settings(monkeypatch, no_proxy):
    # ``NO_PROXY`` names no route, so on its own it leaves the route to the OS settings.
    if no_proxy is not None:
        monkeypatch.setenv("NO_PROXY", no_proxy)
    monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", lambda: {"https": _PROXY})
    assert await _telegram_request_proxy(TelegramClient(token="t"), monkeypatch) == _PROXY


@pytest.mark.asyncio
async def test_telegram_connects_directly_when_nothing_names_a_proxy(monkeypatch):
    monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", lambda: {})
    assert await _telegram_request_proxy(TelegramClient(token="t"), monkeypatch) is None


@pytest.mark.asyncio
async def test_telegram_keeps_a_loopback_base_off_the_os_proxy(monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://127.0.0.1:8081/bot{token}/{method}")
    monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", lambda: {"https": _PROXY})
    assert await _telegram_request_proxy(TelegramClient(token="t"), monkeypatch) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handed", "used"), [("http://other.invalid:3128", "http://other.invalid:3128"), ("", None)]
)
async def test_telegram_uses_the_proxy_it_is_handed_and_resolves_nothing(monkeypatch, handed, used):
    # ``""`` is "connect directly", resolved by the caller off the event loop.
    monkeypatch.setenv("HTTPS_PROXY", _PROXY)
    monkeypatch.setattr(
        "kiro_crew.telegram.client._resolve_proxy", lambda: pytest.fail("resolved on the loop")
    )
    client = TelegramClient(token="t", proxy=handed)
    assert await _telegram_request_proxy(client, monkeypatch) == used


@pytest.mark.asyncio
async def test_telegram_refuses_a_socks_only_os_proxy_instead_of_connecting_around_it(
    monkeypatch,
):
    # What Windows reports for a ``socks=`` entry alone: no request leaves, and the
    # error names the proxy without its credentials.
    monkeypatch.setattr(
        "kiro_crew.http_proxy._system_proxies",
        lambda: {"https": "socks4://user:secret@socks.invalid:1080"},
    )
    client = TelegramClient(token="t")
    session = _Session()
    _bind(client, session, monkeypatch)
    err: dict[str, Any] = {}

    assert await client._api("sendMessage", {"chat_id": 1, "text": "hi"}, err_out=err) is None
    with pytest.raises(ProxyUnavailable) as raised:
        await client.get_me()

    assert session.calls == []
    assert err == {"transport_error": "ProxyUnavailable"}
    assert "socks4://socks.invalid:1080" in str(raised.value)
    assert "secret" not in str(raised.value)


async def _weixin_request_proxy(client: WeixinClient) -> Any:
    """The ``proxy`` one iLink request of *client* is sent with."""
    session = _Session()
    client._session = session
    with pytest.raises(aiohttp.ClientError):
        await client.get_bot_qrcode()
    ((_, proxy),) = session.calls
    return proxy


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy"])
async def test_weixin_reads_its_forward_proxy_from_the_environment(monkeypatch, name):
    monkeypatch.setenv(name, _PROXY)
    assert await _weixin_request_proxy(WeixinClient(token="t")) == _PROXY


@pytest.mark.asyncio
async def test_weixin_falls_back_to_the_os_proxy_settings(monkeypatch):
    for name in (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("kiro_crew.http_proxy._system_proxies", lambda: {"https": _PROXY})
    assert await _weixin_request_proxy(WeixinClient(token="t")) == _PROXY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handed", "used"), [("http://other.invalid:3128", "http://other.invalid:3128"), ("", None)]
)
async def test_weixin_uses_the_proxy_it_is_handed_and_resolves_nothing(monkeypatch, handed, used):
    # ``""`` is "connect directly", resolved by the caller off the event loop.
    monkeypatch.setenv("HTTPS_PROXY", _PROXY)
    monkeypatch.setattr(
        "kiro_crew.weixin.client._resolve_proxy", lambda: pytest.fail("resolved on the loop")
    )
    assert await _weixin_request_proxy(WeixinClient(token="t", proxy=handed)) == used


@pytest.mark.asyncio
@pytest.mark.parametrize(("no_proxy", "via_proxy"), [("", True), ("127.0.0.1", False)])
async def test_a_real_session_goes_direct_for_a_no_proxy_host(monkeypatch, no_proxy, via_proxy):
    """Over loopback, with aiohttp's own session: a refusing proxy sees the reply
    unless ``NO_PROXY`` lists the destination, which then answers it directly."""
    seen: list[str] = []

    async def _proxy(request: web.Request) -> web.Response:
        seen.append("proxy")
        return web.json_response({"errcode": 1}, status=502)

    async def _destination(request: web.Request) -> web.Response:
        seen.append("destination")
        return web.json_response({"errcode": 0})

    proxy_app = web.Application()
    proxy_app.router.add_route("*", "/{tail:.*}", _proxy)
    destination_app = web.Application()
    destination_app.router.add_post("/reply", _destination)
    async with TestServer(proxy_app) as proxy, TestServer(destination_app) as destination:
        monkeypatch.setenv("NO_PROXY", no_proxy)
        client = WeComClient(
            wecom_bot_id="b",
            secret="s",
            ws_url="wss://openws.invalid",
            proxy=str(proxy.make_url("")),
        )
        delivered = await asyncio.wait_for(
            client.send_reply(str(destination.make_url("/reply")), "hi"), 30
        )

    assert seen == (["proxy"] if via_proxy else ["destination"])
    assert delivered is not via_proxy
