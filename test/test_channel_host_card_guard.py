"""The model cannot edit a permissions card, whichever server the Bot's app runs on.

``channel_host.card_guard`` is the gateway's own list of the cards it posted on a
Bot's own Slack app, keyed by conversation and message id; the facade every model
call passes through (``facade_bridge.ChannelBridge``) refuses an edit of one. A
regroup moves the Python server's own registry to another folder, and the Rust
server keeps none, so this list is what holds across both.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.channel_host import card_guard


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


def _edit(conversation: str = "C1", message_id: str = "171.1") -> dict[str, Any]:
    return {"conversation": conversation, "message_id": message_id, "text": "gone"}


def test_a_posted_card_is_refused_to_the_model_s_edit_only(home: Path) -> None:
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit()) is None
    assert card_guard.remember("C1", "171.1") is True
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit()) is not None
    # Another post, and any other tool on the card, are not edits of a card.
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit(message_id="171.2")) is None
    assert card_guard.edit_refusal("add_reaction", _edit()) is None


def test_an_unreadable_registry_refuses_every_edit_and_records_nothing(home: Path) -> None:
    assert card_guard.remember("C1", "171.1") is True
    path = card_guard._path()
    path.write_text("{not json", encoding="utf-8")
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit(message_id="9.9")) is not None
    assert card_guard.remember("C1", "171.2") is False
    # Never written over: the guard it could not read is not lost.
    assert path.read_text(encoding="utf-8") == "{not json"


def test_a_registry_that_is_not_text_refuses_every_edit(home: Path) -> None:
    card_guard._path().parent.mkdir(parents=True, exist_ok=True)
    card_guard._path().write_bytes(b"\xff\xfe not utf-8")
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit()) is not None
    assert card_guard.remember("C1", "171.1") is False


def test_old_cards_are_capped_and_young_ones_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock(start=1_000_000.0)
    clock.install(monkeypatch, card_guard)
    for n in range(card_guard.KEPT + 5):
        assert card_guard.remember("C1", f"{n}.0")
    clock.advance(card_guard.GUARD_SECS + 1)
    assert card_guard.remember("C1", "young.0")
    rows = json.loads(card_guard._path().read_text(encoding="utf-8"))
    assert len(rows) == card_guard.KEPT + 1
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit(message_id="young.0"))


def test_the_facade_answers_a_card_edit_with_an_error_and_relays_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host.facade_bridge import ChannelBridge
    from kiro_crew.kas_http_bridge import Bridge

    sent: list[bytes] = []
    failed: list[Any] = []
    monkeypatch.setattr(Bridge, "send", lambda self, line: sent.append(line))
    bridge = ChannelBridge(
        "http://127.0.0.1:1/mcp",
        {},
        server="channel-slack",
        out=io.BytesIO(),
        err=io.StringIO(),
        refusal=lambda: None,
        redact=lambda text: text,
        call_refusal=card_guard.edit_refusal,
    )
    bridge._fail = lambda ids, reason: failed.append((ids, reason))  # type: ignore[method-assign]
    card_guard.remember("C1", "171.1")

    def call(n: int, message_id: str) -> bytes:
        params = {"name": card_guard.EDIT_TOOL, "arguments": _edit(message_id=message_id)}
        body = {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": params}
        return json.dumps(body).encode()

    bridge.send(call(1, "171.1"))
    bridge.send(call(2, "171.2"))
    assert [json.loads(line)["id"] for line in sent] == [2]
    assert [ids for ids, _reason in failed] == [[1]]


@pytest.mark.asyncio
async def test_a_card_posted_through_a_bot_s_app_is_guarded(home: Path) -> None:
    from kiro_crew.slack.bot_card_poster import BotCardPoster

    async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"message_id": "171.7"}

    poster = BotCardPoster(call)
    assert await poster.post_blocks("C1", [], "card") == "171.7"
    assert card_guard.edit_refusal(card_guard.EDIT_TOOL, _edit(message_id="171.7"))


@pytest.mark.asyncio
async def test_a_card_the_gateway_cannot_guard_counts_as_not_posted(home: Path) -> None:
    from kiro_crew.slack.bot_card_poster import BotCardPoster

    async def call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"message_id": "171.8"}

    card_guard._path().parent.mkdir(parents=True, exist_ok=True)
    card_guard._path().write_text("{not json", encoding="utf-8")
    assert await BotCardPoster(call).post_blocks("C1", [], "card") == ""
