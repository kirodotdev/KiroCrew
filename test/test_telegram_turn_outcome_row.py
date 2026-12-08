"""A Telegram turn that ends with no reply text leaves its outcome in the transcript.

Telegram runs its own copy of the channel turn loop
(``telegram/dispatch/turn_engine.py``), not the shared ``ChannelTurns`` pipeline.
The spec's empty-turn verdict ("A turn that ends with no text never reads as a
finished reply", ``docs/system-specs/modules/messaging.md``) names Telegram among
the channels where the driver's ``empty_turn_notice`` is posted in the chat AND
persisted as a ``notice`` row behind the user's row, so the dashboard transcript
never ends on an unanswered message. Discord does it (``_record_turn``'s
``extra_row``, pinned by ``test_discord_empty_turn.py``); Telegram's renderer
posts the notice in the chat, but its ``_persist_turn`` writes the user's row
alone.

Each case drives the real ``TelegramDispatcher.handle_message`` against the
repo's fake Bot API client and a real ``ConversationLog`` in a temp folder, and
counts the rows the transcript holds after the turn.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _Ev

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_TOOL_CALL
from kiro_crew.history import ConversationLog

KEY_ROUTE = ("direct", "7")


class _EmptyCompletion(FakeProvider):
    """The backend closes the turn with ``end_turn`` and streams no text."""

    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


class _ToolOnly(FakeProvider):
    """A tool runs, then the turn closes without a closing reply."""

    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TOOL_CALL, title="Read the config")
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


class _BlankLine(FakeProvider):
    """Only a whitespace frame streams before the turn closes."""

    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TEXT_CHUNK, text="\n")
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


class _Unclosed(FakeProvider):
    """The stream ends with no terminal, so the renderer gets no DONE."""

    async def stream(self, message: str) -> Any:
        if False:  # pragma: no cover - makes this an async generator
            yield None


class _Answers(FakeProvider):
    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TEXT_CHUNK, text="Here is the answer.")
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")


def _run(provider: FakeProvider, tmp_path: Path) -> tuple[list[dict], Any]:
    d, cli, sess = _dispatcher({7})
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log  # type: ignore[assignment]

    async def _get(key: str, **_kw: Any) -> Any:
        return provider, True, False

    sess.get_or_create = _get  # type: ignore[method-assign]
    asyncio.run(d.handle_message(_dm("how do I run ten coders at once?")))
    key = d._session_key(KEY_ROUTE)
    return log.read_messages(key), cli


@pytest.mark.parametrize("provider_cls", [_EmptyCompletion, _ToolOnly, _BlankLine])
def test_a_textless_turn_records_its_notice_row(provider_cls: type, tmp_path: Path) -> None:
    rows, cli = _run(provider_cls(), tmp_path)
    roles = [r["role"] for r in rows]
    # The chat got the notice (the renderer reads the same verdict).
    final = cli.final_text() or ""
    assert roles[:1] == ["user"], roles
    assert len(rows) == 2, f"the transcript ends on the user's row: {roles}"
    assert rows[-1]["role"] == "notice", roles
    assert rows[-1]["cls"] == "msg msg-info", rows[-1]
    assert rows[-1]["content"] and rows[-1]["content"] in final


def test_an_unclosed_stream_records_no_notice_the_chat_never_showed(tmp_path: Path) -> None:
    rows, cli = _run(_Unclosed(), tmp_path)
    final = cli.final_text() or ""
    assert [r["role"] for r in rows] == ["user"]
    assert "Error" in final, final


def test_an_answered_turn_gets_no_notice_row(tmp_path: Path) -> None:
    rows, _cli = _run(_Answers(), tmp_path)
    assert [r["role"] for r in rows] == ["user", "assistant"]
