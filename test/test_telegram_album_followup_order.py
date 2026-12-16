"""A message sent straight after an album must reach the handler after that album.

The client holds album members for ``_ALBUM_WINDOW_S`` after the last one so it can
merge them. When the person's next message arrives in the same getUpdates batch (a
phone queues the text until the album's upload finishes, then sends both), handing
that message on at once would start its turn a whole window before the photos it is
about. These tests drive the real ``_dispatch`` and read the order the handler sees.

The windows are set far past the wait helpers' own bound, so the album's own timer
is never what delivers it here: only the follow-up or ``close()`` flushes it. The
timer path is covered by ``test_telegram_album.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.telegram import client as tg_client
from kiro_crew.telegram.client import TelegramClient, TelegramInbound
from kiro_crew.testing.wait import async_wait_until

#: Far past any wait below, so an album timer never fires inside a test.
_NEVER_S = 3600.0


def _client(
    monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event | None = None
) -> tuple[TelegramClient, list[TelegramInbound]]:
    monkeypatch.setattr(tg_client, "_ALBUM_WINDOW_S", _NEVER_S)  # flake-ok: never fires
    monkeypatch.setattr(tg_client, "_ALBUM_MAX_WAIT_S", _NEVER_S)  # flake-ok: never fires
    seen: list[TelegramInbound] = []

    async def on_message(inbound: TelegramInbound) -> None:
        seen.append(inbound)
        if gate is not None:
            await gate.wait()

    client = TelegramClient(token="t:1")
    client._on_message = on_message
    return client, seen


def _message(
    update_id: int,
    message_id: int,
    *,
    group: str | None = None,
    text: str = "",
    photo: bool = False,
    chat_id: int = 100,
    user_id: int = 42,
    chat_type: str = "private",
) -> dict:
    msg: dict[str, Any] = {
        "message_id": message_id,
        "chat": {"id": chat_id, "type": chat_type},
        "from": {"id": user_id, "username": f"u{user_id}"},
    }
    if photo:
        msg["photo"] = [{"file_id": f"f{message_id}", "file_unique_id": "x", "file_size": 9}]
        if text:
            msg["caption"] = text
    else:
        msg["text"] = text
    if group is not None:
        msg["media_group_id"] = group
    return {"update_id": update_id, "message": msg}


def _album(size: int, **kwargs: Any) -> list[dict]:
    return [_message(1 + i, 10 + i, group="g1", photo=True, **kwargs) for i in range(size)]


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [2, 3, tg_client._ALBUM_MAX_MEMBERS])
async def test_text_sent_after_an_album_follows_it(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    client, seen = _client(monkeypatch)
    for update in _album(size) + [_message(50, 90, text="what is wrong here?")]:
        client._dispatch(update)

    await async_wait_until(lambda: seen, describe=lambda: "nothing reached the handler")
    assert len(seen[0].attachments) == size, "the follow-up overtook the album"
    await async_wait_until(lambda: len(seen) == 2, describe=lambda: seen)
    assert [len(m.attachments) for m in seen] == [size, 0]
    assert client._albums == {} and client._album_timers == {}
    await client.close()


@pytest.mark.asyncio
async def test_single_photo_sent_after_an_album_follows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, seen = _client(monkeypatch)
    for update in _album(3) + [_message(50, 90, photo=True, text="and this")]:
        client._dispatch(update)

    await async_wait_until(lambda: seen, describe=lambda: "nothing reached the handler")
    assert len(seen[0].attachments) == 3, "the follow-up overtook the album"
    await async_wait_until(lambda: len(seen) == 2, describe=lambda: seen)
    assert [len(m.attachments) for m in seen] == [3, 1]
    await client.close()


@pytest.mark.asyncio
async def test_message_in_another_chat_leaves_the_album_buffered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, seen = _client(monkeypatch)
    for update in _album(1) + [_message(50, 90, text="hi", chat_id=200)]:
        client._dispatch(update)

    await async_wait_until(lambda: len(seen) == 1, describe=lambda: seen)
    assert seen[0].chat_id == 200
    assert list(client._albums) == ["100:g1"]
    client._dispatch(_message(51, 11, group="g1", photo=True))
    await client.close()
    await async_wait_until(lambda: len(seen) == 2, describe=lambda: seen)
    assert len(seen[1].attachments) == 2


@pytest.mark.asyncio
async def test_another_member_of_a_group_leaves_the_album_buffered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, seen = _client(monkeypatch)
    group = {"chat_id": -500, "chat_type": "supergroup"}
    for update in _album(1, **group) + [_message(50, 90, text="hi", user_id=7, **group)]:
        client._dispatch(update)

    await async_wait_until(lambda: len(seen) == 1, describe=lambda: seen)
    assert seen[0].user_id == 7
    assert list(client._albums) == ["-500:g1"]
    client._dispatch(_message(51, 11, group="g1", photo=True, **group))
    await client.close()
    await async_wait_until(lambda: len(seen) == 2, describe=lambda: seen)
    assert len(seen[1].attachments) == 2


@pytest.mark.asyncio
async def test_album_ids_stay_in_flight_until_its_turn_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = asyncio.Event()
    client, seen = _client(monkeypatch, gate)
    for update in _album(3) + [_message(50, 90, text="about the photos")]:
        client._dispatch(update)

    await async_wait_until(lambda: len(seen) == 2, describe=lambda: seen)
    assert {1, 2, 3, 50} <= client._in_flight
    gate.set()
    await async_wait_until(lambda: not client._in_flight, describe=lambda: client._in_flight)
    await client.close()
