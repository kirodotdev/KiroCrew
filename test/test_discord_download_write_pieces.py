"""A Discord attachment download writes in 64 KiB pieces, one worker-thread hop each."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.discord.client import DiscordClient

_SIZE = 4 * 1024 * 1024


class _Content:
    async def iter_chunked(self, n: int) -> Any:
        left = _SIZE
        while left > 0:
            step = min(n, left)
            yield b"x" * step
            left -= step


class _Response:
    status = 200
    content = _Content()

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        return None


class _Session:
    def get(self, *args: Any, **kwargs: Any) -> _Response:
        return _Response()


@pytest.mark.asyncio
async def test_a_discord_download_writes_in_64_kib_pieces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = DiscordClient(token="test")

    async def _ensure_session() -> _Session:
        return _Session()

    monkeypatch.setattr(client, "_ensure_session", _ensure_session)
    hops = 0
    real_to_thread = asyncio.to_thread

    async def counting(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        nonlocal hops
        hops += 1
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", counting)
    dest = tmp_path / "big.bin"

    await client.download_attachment(
        "https://cdn.discordapp.com/attachments/c/m/big.bin", str(dest)
    )

    assert dest.read_bytes() == b"x" * _SIZE
    expected = 2 + _SIZE // 65536  # open, one write per 64 KiB piece, close
    assert hops <= expected, (
        f"{hops} worker-thread hops to save a 4 MiB Discord attachment; "
        f"64 KiB pieces, as the Telegram client writes, need {expected}"
    )
