"""Amazon Transcribe streaming goes through the configured forward proxy.

The SDK opens its HTTP/2 connection with awscrt, which reads no proxy variable, so
both paths that stream to Amazon Transcribe (a voice note through
``transcribe._transcribe_aws`` and live dictation through ``/api/ws/stt``) hand the
proxy to it themselves. Each case drives the real SDK client up to the connection it
opens and records what reaches ``awscrt.http.HttpClientConnection.new``; nothing is
dialed and no credential lookup leaves the process.
"""

from __future__ import annotations

import concurrent.futures
import urllib.request

import pytest
from aiohttp.test_utils import TestClient, TestServer
from stt_stream_helpers import transcribe_consented_fixture  # noqa: F401
from stt_stream_helpers import _cfg, _make_app, _recv_json

from kiro_crew import http_proxy
from kiro_crew.config.loader import SttConfig
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, synth

_ENDPOINT_HOST = "transcribestreaming.us-east-1.amazonaws.com"

_PROXY_VARS = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "all_proxy",
    "no_proxy",
)


class _Recorder:
    """Stands in for awscrt's connection class: records each ``new`` and dials nothing."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def new(self, **kwargs):
        self.calls.append(kwargs)
        future: concurrent.futures.Future = concurrent.futures.Future()
        future.set_exception(ConnectionRefusedError("recorded, not dialed"))
        return future


@pytest.fixture
def recorder(monkeypatch):
    """The real SDK client, with its connection and credential lookups held in-process."""
    pytest.importorskip("amazon_transcribe")
    from amazon_transcribe import client as sdk_client
    from amazon_transcribe.auth import Credentials
    from amazon_transcribe.httpsession import AwsCrtHttpSessionManager
    from awscrt import http

    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    # Use the environment readers on every OS, independent of system settings.
    monkeypatch.setattr(urllib.request, "getproxies", urllib.request.getproxies_environment)
    monkeypatch.setattr(urllib.request, "proxy_bypass", urllib.request.proxy_bypass_environment)
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {})

    rec = _Recorder()
    # Both seams: the SDK's own class attribute, so a client that adds no proxy is
    # recorded too instead of dialing, and the awscrt class a proxied call reaches.
    monkeypatch.setattr(AwsCrtHttpSessionManager, "HTTP_CONNECTION_CLS", rec)
    monkeypatch.setattr(http, "HttpClientConnection", rec)

    class _StaticCredentials:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def get_credentials(self):
            return Credentials(synth(20, seed=7).upper(), SAMPLE_AWS_SECRET, None)

    monkeypatch.setattr(sdk_client, "AwsCrtCredentialResolver", _StaticCredentials)
    return rec


async def _voice_note(tmp_path, monkeypatch) -> object:
    from kiro_crew import aws_consent, transcribe

    async def _granted(*_args, **_kwargs) -> bool:
        return True

    monkeypatch.setattr(aws_consent, "refuse_and_log", _granted)
    audio = tmp_path / "note.ogg"
    audio.write_bytes(b"OggS" + bytes(64))
    cfg = SttConfig(enabled=True, provider="transcribe")
    return await transcribe._transcribe_aws(str(audio), cfg)


async def _live_dictation(monkeypatch) -> list[dict]:
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load", classmethod(lambda cls: _cfg())
    )
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)
    frames = []
    async with TestClient(TestServer(_make_app())) as client:
        ws = await client.ws_connect("/api/ws/stt")
        while not frames or frames[-1].get("type") != "error":
            frames.append(await _recv_json(ws))
        await ws.close()
    return frames


def _basic(user: str, password: str) -> dict:
    return {"auth": "Basic", "user": user, "password": password}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param(
            {"HTTPS_PROXY": "http://proxy.test:3128"},
            {"host": "proxy.test", "port": 3128, "tls": False, "auth": "Nothing"},
            id="http",
        ),
        pytest.param(
            {"HTTPS_PROXY": "proxy.test:3128"},
            {"host": "proxy.test", "port": 3128, "tls": False, "auth": "Nothing"},
            id="bare-host-port",
        ),
        pytest.param(
            {"HTTPS_PROXY": "http://kc%40probe:p%40ss@proxy.test:3128"},
            {"host": "proxy.test", "port": 3128, "tls": False, **_basic("kc@probe", "p@ss")},
            id="userinfo-basic",
        ),
        # awscrt reads a schemeless value with userinfo as an HTTP proxy, as on main;
        # only the aiohttp route refuses it.
        pytest.param(
            {"HTTPS_PROXY": "kc:pw@proxy.test:3128"},
            {"host": "proxy.test", "port": 3128, "tls": False, **_basic("kc", "pw")},
            id="bare-userinfo",
        ),
        pytest.param(
            {"ALL_PROXY": "kc:pw@proxy.test:3128"},
            {"host": "proxy.test", "port": 3128, "tls": False, **_basic("kc", "pw")},
            id="bare-userinfo-all-proxy",
        ),
        pytest.param(
            {"HTTPS_PROXY": "https://proxy.test:8443"},
            {"host": "proxy.test", "port": 8443, "tls": True, "auth": "Nothing"},
            id="https-tls",
        ),
        pytest.param(
            {"HTTPS_PROXY": "http://proxy.test:3128", "NO_PROXY": _ENDPOINT_HOST},
            None,
            id="no-proxy-host",
        ),
        pytest.param({}, None, id="no-proxy"),
    ],
)
async def test_the_stream_connection_carries_the_configured_proxy(
    tmp_path, monkeypatch, recorder, env, expected
):
    from awscrt import http

    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert await _voice_note(tmp_path, monkeypatch) is None

    assert len(recorder.calls) == 1, recorder.calls
    call = recorder.calls[0]
    # The connection still names the service: a proxy tunnels to it, never replaces it.
    assert (call.get("host_name"), call.get("port")) == (_ENDPOINT_HOST, 443)
    options = call.get("proxy_options")
    if expected is None:
        assert options is None
        return
    assert options is not None, "the stream connection was opened without the proxy"
    assert (options.host_name, options.port) == (expected["host"], expected["port"])
    assert options.connection_type == http.HttpProxyConnectionType.Tunneling
    assert options.auth_type == http.HttpProxyAuthenticationType[expected["auth"]]
    assert (options.auth_username, options.auth_password) == (
        expected.get("user"),
        expected.get("password"),
    )
    if expected["tls"]:
        assert options.tls_connection_options is not None
        assert options.tls_connection_options is not call.get("tls_connection_options")
    else:
        assert options.tls_connection_options is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("transcribe_consented")
async def test_an_unsupported_proxy_never_falls_back_to_direct(tmp_path, monkeypatch, recorder):
    monkeypatch.setenv("HTTPS_PROXY", "socks5://proxy.test:1080")
    assert await _voice_note(tmp_path, monkeypatch) is None
    assert recorder.calls == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("transcribe_consented")
@pytest.mark.parametrize("path", ["voice-note", "live-dictation"])
async def test_both_streaming_paths_go_through_the_proxy(tmp_path, monkeypatch, recorder, path):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:3128")

    if path == "voice-note":
        assert await _voice_note(tmp_path, monkeypatch) is None
    else:
        frames = await _live_dictation(monkeypatch)
        assert frames[-1].get("code") == "stt_session_failed", frames

    assert recorder.calls, "no stream connection was opened"
    options = recorder.calls[0].get("proxy_options")
    assert options is not None, "the stream connection was opened without the proxy"
    assert (options.host_name, options.port) == ("proxy.test", 3128)
