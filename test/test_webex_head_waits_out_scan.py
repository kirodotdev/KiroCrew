"""A Webex file still being scanned keeps its name and type.

Webex dispatches a message the moment it is shared, before its files are scanned,
and the content endpoint answers 423 (Locked, with Retry-After) until the scan
ends. ``download_content`` waits that out. ``head_content``, which runs first and
supplies the file's name and type, took the 423 as an unknown file, so a picture
or PDF reached the agent as an opaque ``attachment`` of unknown type.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.messaging.attachments import IngestLimits, cleanup
from kiro_crew.webex import client as webex_client
from kiro_crew.webex.attachments import process_webex_attachments, to_attachments
from kiro_crew.webex.client import WebexClient

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
_HEADERS = {
    "Content-Disposition": 'attachment; filename="chart.png"',
    "Content-Type": "image/png",
    "Content-Length": str(len(_PNG)),
}


class _Resp:
    def __init__(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
        self.status = status
        self.headers = headers
        self._body = body
        self.content = self

    def iter_chunked(self, size: int) -> Any:
        body = self._body

        class _It:
            done = False

            def __aiter__(self) -> Any:
                return self

            async def __anext__(self) -> bytes:
                if self.done:
                    raise StopAsyncIteration
                self.done = True
                return body

        return _It()

    async def __aenter__(self) -> "_Resp":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _Content:
    """The content endpoint: 423 for the first ``scans`` requests of each verb, then the file."""

    def __init__(self, scans: int) -> None:
        self.heads_left = scans
        self.gets_left = scans
        self.head_statuses: list[int] = []

    def head(self, url: str, **kw: Any) -> _Resp:
        if self.heads_left:
            self.heads_left -= 1
            self.head_statuses.append(423)
            return _Resp(423, {"Retry-After": "0"})
        self.head_statuses.append(200)
        return _Resp(200, _HEADERS)

    def get(self, url: str, **kw: Any) -> _Resp:
        if self.gets_left:
            self.gets_left -= 1
            return _Resp(423, {"Retry-After": "0"})
        return _Resp(200, _HEADERS, _PNG)


def _client(content: _Content, monkeypatch: pytest.MonkeyPatch) -> WebexClient:
    monkeypatch.setattr(webex_client, "_RETRY_AFTER_MIN_S", 0.0)
    client = WebexClient(token="tok")

    async def session() -> _Content:
        return content

    client._ensure_session = session  # type: ignore[method-assign]
    return client


@pytest.mark.asyncio
async def test_head_waits_out_a_scan_and_reads_the_name_and_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = _Content(scans=3)
    client = _client(content, monkeypatch)
    url = f"{client._api_base}/contents/abc"
    assert await client.head_content(url) == ("chart.png", "image/png", len(_PNG))
    assert content.head_statuses == [423, 423, 423, 200]


@pytest.mark.asyncio
async def test_a_picture_shared_mid_scan_reaches_the_agent_as_a_picture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = _Content(scans=2)
    client = _client(content, monkeypatch)
    inbound = SimpleNamespace(file_urls=(f"{client._api_base}/contents/abc",))
    result = await process_webex_attachments(client, inbound)  # type: ignore[arg-type]
    try:
        assert len(result.image_paths) == 1, result.text_blocks
        assert result.image_paths[0].endswith(".png")
        assert result.file_paths == []
        assert not any("[Attached file: attachment]" in b for b in result.text_blocks)
    finally:
        cleanup(result.temp_paths)


@pytest.mark.asyncio
async def test_a_scan_past_the_budget_still_reads_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(webex_client, "_SCAN_WAIT_BUDGET_S", 0.0)
    content = _Content(scans=1)
    client = _client(content, monkeypatch)
    assert await client.head_content(f"{client._api_base}/contents/abc") == ("", "", 0)
    assert content.head_statuses == [423]


@pytest.mark.asyncio
async def test_a_file_already_scanned_is_read_in_one_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = _Content(scans=0)
    client = _client(content, monkeypatch)
    assert await client.head_content(f"{client._api_base}/contents/abc") == (
        "chart.png",
        "image/png",
        len(_PNG),
    )
    assert content.head_statuses == [200]


@pytest.mark.asyncio
async def test_files_past_the_per_message_cap_are_not_probed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = IngestLimits().max_attachments
    content = _Content(scans=0)
    client = _client(content, monkeypatch)
    urls = tuple(f"{client._api_base}/contents/f{i}" for i in range(cap + 2))
    attachments = await to_attachments(client, urls)
    assert len(content.head_statuses) == cap
    assert [a.url for a in attachments] == list(urls)
