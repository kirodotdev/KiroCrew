"""A channel conversation that already has a name spends no naming turn.

Which conversations are named is tracked in memory only, so after a gateway
restart every named conversation's next message claims a naming turn again.
The record the pin reads already says whether it carries a title, and the
write guard refuses a titled record whatever the model answers, so the turn's
title is thrown away. These tests count the background turns over a real
``ConversationLog``; nothing is timed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.history import ConversationLog
from kiro_crew.messaging import auto_title

_GENERATED = "Deploy the gateway"


class _Client:
    """The background session's client: one scripted title, then the end."""

    async def stream(self, prompt):
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=_GENERATED, request_id=None)
        yield SimpleNamespace(kind=EVENT_COMPLETE, text="", request_id=None)


class _CountingTurn:
    """Stands in for ``background_turn`` and counts every turn taken."""

    def __init__(self) -> None:
        self.turns = 0

    @contextlib.asynccontextmanager
    async def __call__(self, sessions, *, task, fresh_conversation=False):
        self.turns += 1
        yield _Client()


@pytest.fixture()
def turn(monkeypatch) -> Iterator[_CountingTurn]:
    counting = _CountingTurn()
    monkeypatch.setattr(auto_title, "background_turn", counting)
    monkeypatch.setattr(auto_title, "sel", lambda: MagicMock())
    auto_title.reset()
    yield counting
    auto_title.reset()


async def _next_message(log: ConversationLog, key: str) -> str:
    """What a channel does for a message on a conversation it has not claimed."""
    pin = await auto_title.pin_record(log, key)
    assert auto_title.try_claim(key)
    return await auto_title.maybe_auto_title(
        object(), log, key, "user", "assistant", pin=pin, source="telegram"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 10, 50])
async def test_named_conversations_spend_no_naming_turn_after_restart(tmp_path, turn, count):
    log = ConversationLog(base_dir=tmp_path)
    keys = [f"telegram:kirocrew:direct:{n}" for n in range(count)]
    for n, key in enumerate(keys):
        log.append(key, "user", "hello")
        log.set_title(key, f"Named {n}")
    auto_title.reset()  # the restart: the tracker remembers no conversation

    for key in keys:
        assert await _next_message(log, key) == ""

    assert turn.turns == 0, f"{turn.turns} naming turns for {count} named conversations"
    assert [log.get_metadata(key)["title"] for key in keys] == [f"Named {n}" for n in range(count)]
    assert all(auto_title.is_titled(key) for key in keys)  # the next message claims nothing


@pytest.mark.asyncio
async def test_an_untitled_conversation_is_still_named_after_restart(tmp_path, turn):
    log = ConversationLog(base_dir=tmp_path)
    key = "telegram:kirocrew:direct:7"
    log.append(key, "user", "hello")
    auto_title.reset()

    assert await _next_message(log, key) == _GENERATED
    assert turn.turns == 1
    assert log.get_metadata(key)["title"] == _GENERATED
