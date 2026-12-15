"""Discord and Slack attachment downloads fit the largest file ingest admits.

aiohttp's ``total`` covers the whole fetch, body read included, so it must give
the largest admitted file time to arrive on a slow link. A stalled peer is cut by
the idle bounds (``sock_connect`` / ``sock_read``) instead.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

from kiro_crew.discord.client import DiscordClient
from kiro_crew.messaging.attachments import IngestLimits
from kiro_crew.slack import client as slack_client
from kiro_crew.slack import files as slack_files
from kiro_crew.slack.client import RealSlackClient

#: A slow but ordinary link (a phone hotspot, a busy VPN), in bytes per second.
_SLOW_LINK_BYTES_PER_SEC = 1_000_000 / 8

#: The longest a silent peer may hold an ingest slot and a temp file.
_MAX_IDLE_SECS = 60


class _Body:
    async def iter_chunked(self, size: int) -> Any:
        yield b"data"


class _Response:
    status = 200
    content_type = "application/octet-stream"
    content = _Body()

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None


class _Session:
    """Stands in for a ``ClientSession`` and its constructor, keeping the timeout
    the downloader hands aiohttp, whether per session or per request."""

    def __init__(self) -> None:
        self.timeout: aiohttp.ClientTimeout | None = None

    def __call__(self, **kwargs: Any) -> "_Session":
        self.timeout = kwargs.get("timeout", self.timeout)
        return self

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.timeout = kwargs.get("timeout", self.timeout)
        return _Response()

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


async def _discord(dest: Path, monkeypatch: pytest.MonkeyPatch) -> _Session:
    client = DiscordClient(token="test")
    session = _Session()

    async def _ensure_session() -> _Session:
        return session

    monkeypatch.setattr(client, "_ensure_session", _ensure_session)
    await client.download_attachment("https://cdn.discordapp.com/attachments/c/m/f.bin", str(dest))
    return session


async def _slack(dest: Path, monkeypatch: pytest.MonkeyPatch) -> _Session:
    session = _Session()
    monkeypatch.setattr(slack_client.aiohttp, "ClientSession", session)
    client = RealSlackClient.__new__(RealSlackClient)
    client._web = SimpleNamespace(token="xoxb-test")
    await client.download_file("https://files.slack.com/f.bin", str(dest))
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("download", "cap"),
    [
        (_discord, IngestLimits().max_opaque_bytes),
        (_slack, slack_files._LIMITS.max_opaque_bytes),
    ],
    ids=["discord", "slack"],
)
async def test_the_largest_admitted_file_fits_and_a_stall_is_still_cut(
    download: Callable[[Path, pytest.MonkeyPatch], Awaitable[_Session]],
    cap: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout = (await download(tmp_path / "f.bin", monkeypatch)).timeout

    assert timeout is not None
    needed = cap / _SLOW_LINK_BYTES_PER_SEC
    assert timeout.total is not None and timeout.total >= needed, (
        f"a {cap // 2**20} MiB file needs {needed:.0f} s at 1 Mbit/s, "
        f"but the whole fetch is cut at {timeout.total} s"
    )
    assert timeout.sock_read is not None and timeout.sock_read <= _MAX_IDLE_SECS
    assert timeout.sock_connect is not None and timeout.sock_connect <= _MAX_IDLE_SECS
