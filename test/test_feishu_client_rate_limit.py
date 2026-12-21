"""``LarkClient``: a message Feishu refuses for frequency is sent again.

Apart from ``test_feishu_client.py``, which sits at the file-line cap. A text
chunk (``_send_chunks``) and the image message of ``send_image_reply`` (the
renderer's leg) and ``send_new_image`` (the mirrored picture) go through the
same retry; the picture's bytes are uploaded once, and a mirrored picture
re-checks its DM against the live roster before each attempt. The SDK is faked only where
the call reaches it: the request builders and the ``image`` and ``message``
resources, which answer from a scripted list of codes.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator

import pytest

from kiro_crew.feishu import client as client_mod
from kiro_crew.feishu import transport as transport_mod
from kiro_crew.feishu.client import LarkClient
from kiro_crew.feishu.transport import FeishuTransport
from kiro_crew.testing.wait import async_wait_until


class _Fields:
    """A request builder whose setters each record a field; ``build()`` returns them."""

    def __init__(self) -> None:
        self.fields: dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        def _set(value: Any) -> "_Fields":
            self.fields[name] = value
            return self

        return _set

    def build(self) -> dict[str, Any]:
        return dict(self.fields)


def _resp(code: int, **extra: Any) -> Any:
    return types.SimpleNamespace(success=lambda: code == 0, code=code, msg="", **extra)


class _Image:
    """Every upload succeeds unless ``codes`` scripts a refusal."""

    def __init__(self) -> None:
        self.codes: list[int] = []
        self.uploads = 0

    def create(self, req: dict[str, Any]) -> Any:
        self.uploads += 1
        code = self.codes.pop(0) if self.codes else 0
        key = f"img_key_{self.uploads}" if code == 0 else None
        return _resp(code, data=types.SimpleNamespace(image_key=key))


class _Message:
    """Answers each reply or create with the next scripted code; 0 stores the message."""

    def __init__(self) -> None:
        self.codes: list[int] = []
        self.replied: list[str] = []
        self.stored: list[str] = []

    def _answer(self, content: str) -> Any:
        code = self.codes.pop(0) if self.codes else 0
        self.replied.append(content)
        if code == 0:
            self.stored.append(content)
        return _resp(code, data=types.SimpleNamespace(message_id=f"om_{len(self.replied)}"))

    def reply(self, req: dict[str, Any]) -> Any:
        return self._answer(req["request_body"]["content"])

    def create(self, req: dict[str, Any]) -> Any:
        return self._answer(req["request_body"]["content"])


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[LarkClient]:
    im_v1 = types.ModuleType("lark_oapi.api.im.v1")
    for name in (
        "CreateImageRequest",
        "CreateImageRequestBody",
        "ReplyMessageRequest",
        "ReplyMessageRequestBody",
        "CreateMessageRequest",
        "CreateMessageRequestBody",
    ):
        setattr(im_v1, name, types.SimpleNamespace(builder=_Fields))
    monkeypatch.setitem(sys.modules, "lark_oapi.api.im.v1", im_v1)
    monkeypatch.setattr(client_mod, "_RATE_LIMIT_RETRY_SECS", 0.0)
    # Built without __init__, which needs the real SDK to construct its clients.
    lark_client = object.__new__(LarkClient)
    sdk = types.SimpleNamespace(
        im=types.SimpleNamespace(v1=types.SimpleNamespace(image=_Image(), message=_Message()))
    )
    lark_client._lark = sdk
    lark_client._lark_files = sdk
    lark_client._executor = ThreadPoolExecutor(max_workers=1)
    lark_client._download_executor = ThreadPoolExecutor(max_workers=1)
    yield lark_client
    lark_client._executor.shutdown(wait=True)
    lark_client._download_executor.shutdown(wait=True)


def _sdk(client: LarkClient) -> tuple[_Image, _Message]:
    v1 = client._lark.im.v1
    return v1.image, v1.message


_IMAGE_CONTENT = json.dumps({"image_key": "img_key_1"})


@pytest.mark.asyncio
async def test_a_chunk_refused_for_frequency_is_sent_again(client: LarkClient) -> None:
    _, message = _sdk(client)
    message.codes = [230020, 99991400]
    assert await client.send_reply("om_1", "hello") is True
    assert message.replied == ['{"text": "hello"}'] * 3


@pytest.mark.asyncio
async def test_a_chunk_refused_three_times_stops_the_send(client: LarkClient) -> None:
    _, message = _sdk(client)
    message.codes = [230020] * 3
    assert await client.send_reply("om_1", "hello") is False
    assert len(message.replied) == 3


@pytest.mark.asyncio
async def test_any_other_refusal_stops_after_one_attempt(client: LarkClient) -> None:
    _, message = _sdk(client)
    message.codes = [99991672]
    assert await client.send_reply("om_1", "hello") is False
    assert len(message.replied) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [230020, 99991400])
async def test_an_image_reply_refused_for_frequency_is_sent_again(
    client: LarkClient, code: int
) -> None:
    image, message = _sdk(client)
    message.codes = [code]
    assert await client.send_image_reply("om_anchor", b"\x89PNG") is True
    assert message.stored == [_IMAGE_CONTENT]
    # The retry sends the image message again; the bytes are uploaded once.
    assert image.uploads == 1
    assert message.replied == [_IMAGE_CONTENT] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [230020, 99991400])
async def test_a_new_image_refused_for_frequency_is_sent_again(
    client: LarkClient, code: int
) -> None:
    image, message = _sdk(client)
    message.codes = [code, code]
    assert await client.send_new_image("open_id", "ou_1", b"\x89PNG") is True
    assert message.stored == [_IMAGE_CONTENT]
    assert image.uploads == 1
    assert message.replied == [_IMAGE_CONTENT] * 3


@pytest.mark.asyncio
async def test_an_image_refused_three_times_is_reported_lost(client: LarkClient) -> None:
    image, message = _sdk(client)
    message.codes = [230020] * 3
    assert await client.send_image_reply("om_anchor", b"\x89PNG") is False
    assert message.stored == []
    assert len(message.replied) == 3
    assert image.uploads == 1


@pytest.mark.asyncio
async def test_any_other_image_refusal_stops_after_one_attempt(client: LarkClient) -> None:
    _, message = _sdk(client)
    message.codes = [99991672]
    assert await client.send_image_reply("om_anchor", b"\x89PNG") is False
    assert len(message.replied) == 1
    message.codes = [99991672]
    assert await client.send_new_image("open_id", "ou_1", b"\x89PNG") is False
    assert len(message.replied) == 2


def _revoke_all(transport: FeishuTransport) -> None:
    transport.reconfigure(
        types.SimpleNamespace(allowed_open_ids=[], allowed_group_ids=[], allow_group=False)
    )


@pytest.mark.asyncio
async def test_a_dm_revoked_during_the_retry_delay_gets_no_retry(
    client: LarkClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    image, message = _sdk(client)
    message.codes = [230020]
    transport = FeishuTransport(client, allowed_open_ids=["ou_1"])

    async def _reload_during_delay(_secs: float) -> None:
        _revoke_all(transport)
        await asyncio.sleep(0)

    # The client's own asyncio binding, with only ``sleep`` replaced; the stdlib
    # module itself is left alone.
    monkeypatch.setattr(
        client_mod,
        "asyncio",
        types.SimpleNamespace(**{**vars(asyncio), "sleep": _reload_during_delay}),
    )
    file = types.SimpleNamespace(path="/data/a.png", data=b"\x89PNG")
    assert await transport.send_outbound_image("ou_1", file) is False  # type: ignore[arg-type]
    # The refused first post is the only one; the retry is not sent.
    assert len(message.replied) == 1
    assert message.stored == []
    assert image.uploads == 1


@pytest.mark.asyncio
async def test_a_dm_revoked_during_the_upload_gets_no_image_message(
    client: LarkClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    image, message = _sdk(client)
    transport = FeishuTransport(client, allowed_open_ids=["ou_1"])
    upload = image.create
    audited: list[dict[str, Any]] = []
    fake_sel = types.SimpleNamespace(log_api_access=lambda **kw: audited.append(kw))
    monkeypatch.setattr(transport_mod, "sel", lambda: fake_sel)

    def _upload_then_reload(req: dict[str, Any]) -> Any:
        _revoke_all(transport)
        return upload(req)

    image.create = _upload_then_reload  # type: ignore[method-assign]
    file = types.SimpleNamespace(path="/data/a.png", data=b"\x89PNG")
    assert await transport.send_outbound_image("ou_1", file) is False  # type: ignore[arg-type]
    assert image.uploads == 1
    assert message.replied == []
    # The worker-side refusal is audited once, naming no recipient, path or bytes.
    denied = [a for a in audited if a["operation"] == "feishu_transport.send_outbound_image"]
    assert denied == [
        {
            "caller": "feishu",
            "operation": "feishu_transport.send_outbound_image",
            "outcome": "denied_recipient_revoked",
            "source": "feishu",
        }
    ]


class _CountingPool(ThreadPoolExecutor):
    """A one-worker pool that counts the jobs handed to it."""

    def __init__(self) -> None:
        super().__init__(max_workers=1)
        self.submitted = 0

    def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        self.submitted += 1
        return super().submit(fn, *args, **kwargs)


@pytest.mark.asyncio
async def test_a_dm_revoked_while_the_post_waits_for_a_worker_gets_no_image_message(
    client: LarkClient,
) -> None:
    image, message = _sdk(client)
    client._executor.shutdown(wait=True)
    pool = client._executor = _CountingPool()
    transport = FeishuTransport(client, allowed_open_ids=["ou_1"])
    release = threading.Event()
    upload = image.create

    def _upload_then_hold_the_worker(req: dict[str, Any]) -> Any:
        # Queued behind the upload, so the image post then waits for the one worker.
        pool.submit(release.wait, 60)
        return upload(req)

    image.create = _upload_then_hold_the_worker  # type: ignore[method-assign]
    file = types.SimpleNamespace(path="/data/a.png", data=b"\x89PNG")
    send = asyncio.ensure_future(transport.send_outbound_image("ou_1", file))  # type: ignore[arg-type]
    try:
        # The upload, the job holding the worker, then the queued image post.
        await async_wait_until(lambda: pool.submitted == 3)
        _revoke_all(transport)
    finally:
        release.set()
    assert await send is False
    assert message.replied == []


@pytest.mark.asyncio
async def test_a_refused_upload_is_not_retried(client: LarkClient) -> None:
    image, message = _sdk(client)
    image.codes = [99991400]
    assert await client.send_image_reply("om_anchor", b"\x89PNG") is False
    assert image.uploads == 1
    assert message.replied == []


@pytest.mark.asyncio
async def test_file_send_upload_and_send_still_raise_on_the_first_refusal(
    client: LarkClient,
) -> None:
    # file_send's legs (upload_new_file + send_uploaded_file) are not retried:
    # the transport re-decides the DM between them and reports the refusal.
    image, message = _sdk(client)
    msg_type, content = await client.upload_new_file(b"\x89PNG", as_image=True)
    message.codes = [230020]
    with pytest.raises(client_mod.FeishuRateLimited):
        await client.send_uploaded_file("open_id", "ou_1", msg_type, content)
    assert len(message.replied) == 1
    assert image.uploads == 1
