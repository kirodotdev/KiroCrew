"""Files over the cloud Bot API's 20 MB download limit are refused as too large.

The public Bot API lets a bot download files of at most 20 MB: ``getFile`` for a
larger file fails, and the person's attachment reached the agent as an opaque
"getFile returned no result" note. The shared ingest already turns a file over
its cap into a "too large, limit ..." note before any request, so the Telegram
caps must not sit above what the platform serves, as WeCom's do. A configured
``TELEGRAM_API_BASE_URL`` (a self-hosted Bot API server has no such limit) keeps
the shared caps.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.messaging.attachments import IngestLimits
from kiro_crew.telegram.attachments import process_telegram_attachments
from kiro_crew.telegram.client import TelegramClient

MB = 1024 * 1024
#: Telegram's documented getFile ceiling for bots, stated here rather than read
#: from the module so a wrong constant there fails this test.
CAP = 20 * MB


def _client(calls: list[str]) -> TelegramClient:
    client = TelegramClient(token="t:1")

    async def api(method: str, params: dict | None = None, **_: Any) -> Any:
        calls.append(method)
        return None  # what _api returns for "Bad Request: file is too big"

    client._api = api  # type: ignore[method-assign]
    return client


def _file(name: str, mime: str, size: int) -> dict:
    return {"file_id": f"id-{name}", "file_name": name, "mime_type": mime, "file_size": size}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "mime", "size"),
    [
        ("holiday.mp4", "video/mp4", 30 * MB),
        ("logs.zip", "application/zip", 45 * MB),
        ("song.mp3", "audio/mpeg", 22 * MB),
        ("clip.mp4", "video/mp4", CAP + 1),
    ],
)
async def test_file_over_the_bot_api_limit_is_refused_before_get_file(
    monkeypatch: pytest.MonkeyPatch, name: str, mime: str, size: int
) -> None:
    monkeypatch.delenv("TELEGRAM_API_BASE_URL", raising=False)
    calls: list[str] = []
    limits = IngestLimits(max_text_inject=50 * 1024)  # as the turn engine builds it

    result = await process_telegram_attachments(
        _client(calls), [_file(name, mime, size)], limits=limits
    )

    assert calls == []
    assert len(result.rejections) == 1
    note = result.rejections[0]
    assert f"({size} bytes)" in note and f"too large, limit {CAP}" in note, note


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [19 * MB, CAP])
async def test_file_up_to_the_limit_is_still_fetched(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.delenv("TELEGRAM_API_BASE_URL", raising=False)
    calls: list[str] = []

    await process_telegram_attachments(_client(calls), [_file("clip.mp4", "video/mp4", size)])

    assert calls == ["getFile"]


@pytest.mark.asyncio
async def test_a_configured_api_server_keeps_the_shared_caps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_API_BASE_URL", "http://127.0.0.1:8081/bot{token}/{method}")
    calls: list[str] = []

    await process_telegram_attachments(_client(calls), [_file("holiday.mp4", "video/mp4", 30 * MB)])

    assert calls == ["getFile"]
