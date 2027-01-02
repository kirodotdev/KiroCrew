"""Live sound to AWS does not keep a processor core busy (``transcribe.waiting_body``).

``awscrt`` asks a request that stays open for more to send without a pause, on its network thread.
The SDK's own body answers at once each time. Nothing is dialed here: the real SDK client writes the
request, and the case looks at the body it would send. Amazon Nova Sonic's is in ``test_duplex_nova.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from stt_stream_helpers import transcribe_consented_fixture  # noqa: F401
from stt_stream_helpers import _cfg, _make_app, _recv_json

from kiro_crew import transcribe
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, synth

pytest.importorskip("amazon_transcribe")


def _waits(body: Any) -> list[float]:
    """How long *body* waited, once asked with nothing to send."""
    waited: list[float] = []
    body._more = SimpleNamespace(wait=waited.append, clear=lambda: None, set=lambda: None)
    with pytest.raises(BlockingIOError):
        body.read(4)
    return waited


def test_it_waits_only_with_nothing_to_send() -> None:
    body = transcribe.waiting_body()
    waited = _waits(body)
    assert waited == [transcribe._ASK_SECS]
    body.write(b"sound")
    assert (body.read(4), body.read(4)) == (b"soun", b"d")
    body.end_stream()
    assert body.read(4) == b""
    assert len(waited) == 1


def test_new_sound_ends_the_wait() -> None:
    body = transcribe.waiting_body()
    body.write(b"sound")
    assert body._more.is_set()


@pytest.mark.asyncio
@pytest.mark.usefixtures("transcribe_consented")
@pytest.mark.parametrize("query", ["", "?endpoint=vad"])
async def test_live_dictation_sends_through_it(monkeypatch: Any, query: str) -> None:
    from amazon_transcribe import client as sdk_client
    from amazon_transcribe.auth import Credentials
    from amazon_transcribe.httpsession import AwsCrtHttpSessionManager
    from amazon_transcribe.structures import BufferableByteStream

    bodies: list[Any] = []

    async def make_request(_self: Any, _url: str, **request: Any) -> Any:
        bodies.append(request["body"])
        raise ConnectionRefusedError("recorded, not dialed")

    class _StaticCredentials:
        def __init__(self, *_args: Any) -> None: ...

        async def get_credentials(self) -> Credentials:
            return Credentials(synth(20, seed=7).upper(), SAMPLE_AWS_SECRET, None)

    async def no_proxy(*_args: Any) -> None: ...

    monkeypatch.setattr(AwsCrtHttpSessionManager, "make_request", make_request)
    monkeypatch.setattr(sdk_client, "AwsCrtCredentialResolver", _StaticCredentials)
    monkeypatch.setattr(transcribe, "_use_configured_proxy", no_proxy)
    monkeypatch.setattr(
        "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load", classmethod(lambda cls: _cfg())
    )
    monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)
    async with TestClient(TestServer(_make_app())) as page:
        ws = await page.ws_connect(f"/api/ws/stt{query}")
        assert (await _recv_json(ws))["type"] == "error"
        await ws.close()
    [body] = bodies
    assert _waits(body), "asked with nothing to send, it answers at once"
    # This client's alone: the SDK's own is as it was.
    assert not hasattr(BufferableByteStream(), "_more")
    serializer = sdk_client.TranscribeStreamingClient(region="us-east-1")._serializer
    assert "serialize_start_stream_transcription_request" not in vars(serializer)


def test_an_sdk_that_writes_requests_another_way_still_works() -> None:
    client = SimpleNamespace()
    transcribe.use_waiting_body(client)
    assert vars(client) == {}
