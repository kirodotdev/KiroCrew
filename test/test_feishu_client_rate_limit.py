"""``LarkClient._send_chunks``: a chunk Feishu refuses for frequency is sent again.

Apart from ``test_feishu_client.py``, which sits at the file-line cap. The SDK is
faked only where the call reaches it: the reply request builders and the
``message`` resource, which answers from a scripted list of codes.
"""

from __future__ import annotations

import sys
import types
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator

import pytest

from kiro_crew.feishu import client as client_mod
from kiro_crew.feishu.client import LarkClient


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


class _Message:
    """Answers each reply with the next scripted code; 0 is success."""

    def __init__(self) -> None:
        self.codes: list[int] = []
        self.replied: list[str] = []

    def reply(self, req: dict[str, Any]) -> Any:
        code = self.codes.pop(0) if self.codes else 0
        self.replied.append(req["request_body"]["content"])
        return types.SimpleNamespace(success=lambda: code == 0, code=code, msg="")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[LarkClient]:
    im_v1 = types.ModuleType("lark_oapi.api.im.v1")
    im_v1.ReplyMessageRequest = types.SimpleNamespace(builder=_Fields)  # type: ignore[attr-defined]
    im_v1.ReplyMessageRequestBody = types.SimpleNamespace(builder=_Fields)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "lark_oapi.api.im.v1", im_v1)
    monkeypatch.setattr(client_mod, "_RATE_LIMIT_RETRY_SECS", 0.0)
    # Built without __init__, which needs the real SDK to construct its clients.
    lark_client = object.__new__(LarkClient)
    lark_client._lark = types.SimpleNamespace(
        im=types.SimpleNamespace(v1=types.SimpleNamespace(message=_Message()))
    )
    lark_client._executor = ThreadPoolExecutor(max_workers=1)
    yield lark_client
    lark_client._executor.shutdown(wait=True)


@pytest.mark.asyncio
async def test_a_chunk_refused_for_frequency_is_sent_again(client: LarkClient) -> None:
    message = client._lark.im.v1.message
    message.codes = [230020, 99991400]
    assert await client.send_reply("om_1", "hello") is True
    assert message.replied == ['{"text": "hello"}'] * 3


@pytest.mark.asyncio
async def test_a_chunk_refused_three_times_stops_the_send(client: LarkClient) -> None:
    message = client._lark.im.v1.message
    message.codes = [230020] * 3
    assert await client.send_reply("om_1", "hello") is False
    assert len(message.replied) == 3


@pytest.mark.asyncio
async def test_any_other_refusal_stops_after_one_attempt(client: LarkClient) -> None:
    message = client._lark.im.v1.message
    message.codes = [99991672]
    assert await client.send_reply("om_1", "hello") is False
    assert len(message.replied) == 1
