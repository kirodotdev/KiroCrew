"""A Telegram turn that raises still leaves the person's message in the transcript.

Telegram runs its own copy of the channel turn loop
(``telegram/dispatch/turn_engine.py``). Its only transcript write is the
post-turn ``_persist_turn`` call inside the ``try``; a provider that fails
mid-answer jumps to the generic ``except`` arm, which charges the breaker and
finalizes the bubble but records nothing. The dashboard tab of that Telegram
chat, and the durable transcript, then hold neither the message, nor the part of
the answer the person already saw in Telegram, nor the error.

The shared pipeline records the same facts from its ``except`` arm
(``TurnRecord("failed", ...)`` with the driver's ``partial_text``), and Discord's
ledger writes the user's row, the partial reply and an error row
(``test_discord_empty_turn.py``); Telegram's error row carries the failure line
its bubble shows when a turn fails before any text. The spec's rule "A turn that ends with
no text never reads as a finished reply" names Telegram and says "a raised turn
records its error from the except branch".

Each case drives the real ``TelegramDispatcher.handle_message`` against the
repo's fake Bot API client and a real ``ConversationLog`` in a temp folder, and
counts the rows the transcript holds after the turn.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _Ev

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.history import ConversationLog

KEY_ROUTE = ("direct", "7")
QUESTION = "summarise the incident report for me"


class _DiesAfterText(FakeProvider):
    """The backend streams half an answer, then fails."""

    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TEXT_CHUNK, text="Half an answer, then")
        raise RuntimeError("The model failed to generate a response (transient error)")


class _DiesBeforeText(FakeProvider):
    async def stream(self, message: str) -> Any:
        raise RuntimeError("The model failed to generate a response (transient error)")
        yield  # pragma: no cover -- makes this an async generator


def _run(
    provider: FakeProvider,
    tmp_path: Path,
    *,
    cold_start_fails: bool = False,
    restricted: bool = False,
) -> tuple:
    d, cli, sess = _dispatcher({7})
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log  # type: ignore[assignment]

    async def _restricted(key: str) -> bool:
        return restricted

    d._session_restricted = _restricted  # type: ignore[method-assign]

    async def _get(key: str, **_kw: Any) -> Any:
        if cold_start_fails:
            raise RuntimeError("cold-start failed")
        return provider, True, False

    sess.get_or_create = _get  # type: ignore[method-assign]
    asyncio.run(d.handle_message(_dm(QUESTION)))
    return log.read_messages(d._session_key(KEY_ROUTE)), cli, sess


def test_a_turn_that_dies_mid_answer_keeps_the_message_the_partial_and_the_error(
    tmp_path: Path,
) -> None:
    rows, cli, sess = _run(_DiesAfterText(), tmp_path)
    # The person saw the partial answer in Telegram, and the turn was charged.
    assert "Half an answer" in " ".join(t for t, _ in cli.sent) + " ".join(
        t for _, t, _ in cli.edits
    )
    assert sess.failures
    roles = [r["role"] for r in rows]
    assert len(rows) == 3, f"the transcript holds {len(rows)} rows of the turn: {roles}"
    assert roles == ["user", "assistant", "error"], roles
    assert QUESTION in rows[0]["content"]
    # The driver's partial text (the stream redactor still held the last word).
    assert rows[1]["content"].startswith("Half an answer")
    assert rows[2]["content"], rows[2]


def test_a_turn_that_dies_before_any_text_keeps_the_message_and_the_error(
    tmp_path: Path,
) -> None:
    rows, cli, _sess = _run(_DiesBeforeText(), tmp_path)
    roles = [r["role"] for r in rows]
    assert roles == ["user", "error"], f"the transcript holds {len(rows)} rows: {roles}"
    # The error row says what the chat's bubble closed on.
    assert rows[1]["content"] and rows[1]["content"] in (cli.final_text() or "")


def test_a_cold_start_failure_writes_no_row(tmp_path: Path) -> None:
    # Nothing was acquired, so nothing is recorded: the shared pipeline's rule.
    rows, _cli, _sess = _run(FakeProvider(), tmp_path, cold_start_fails=True)
    assert rows == []


def test_a_restricted_session_that_dies_mid_answer_writes_no_row(tmp_path: Path) -> None:
    # The same gate as a finished turn: an incognito or temporary chat keeps nothing.
    rows, _cli, sess = _run(_DiesAfterText(), tmp_path, restricted=True)
    assert sess.failures
    assert rows == []
