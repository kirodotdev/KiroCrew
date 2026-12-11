"""A Telegram turn that raises after it started still leaves its rows in the transcript.

Telegram runs its own copy of the channel turn loop
(``telegram/dispatch/turn_engine.py``). Its transcript write sits after
``driver.run`` returns, so a turn whose backend fails mid-answer jumps to the
generic ``except`` arm, which charges the breaker and closes the bubble but used
to record nothing: the person's message, the partial answer they already read in
Telegram and the failure all vanished from the conversation's dashboard tab and
its saved history. The shared pipeline and Discord's ledger record the user's
row, the partial reply and an ``error`` row from that branch, and the messaging
spec says "a raised turn records its error from the ``except`` branch".

Each case drives the real ``TelegramDispatcher.handle_message`` and the real
``TurnDriver`` against the repo's fake Bot API client, with a real
``ConversationLog`` in a temp folder, and reads the rows it holds afterwards.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _Ev

from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.history import ConversationLog

ROUTE = ("direct", "7")
QUESTION = "summarise the incident report for me"
FAILURE = "The model failed to generate a response (transient error)"


class _DiesAfterText(FakeProvider):
    """The backend streams part of an answer, then fails."""

    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TEXT_CHUNK, text="Here is the first part of the summary. ")
        raise RuntimeError(FAILURE)


class _DiesBeforeText(FakeProvider):
    """The backend fails before it streams any text."""

    async def stream(self, message: str) -> Any:
        raise RuntimeError(FAILURE)
        yield  # pragma: no cover -- makes this an async generator


def _run(
    provider: FakeProvider,
    tmp_path: Path,
    *,
    cold_start_fails: bool = False,
    restricted: bool = False,
) -> tuple[list[dict], Any, Any]:
    d, cli, sess = _dispatcher({7}, raise_on_get=cold_start_fails)
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log  # type: ignore[assignment]

    async def _restricted(key: str) -> bool:
        return restricted

    d._session_restricted = _restricted  # type: ignore[method-assign]
    if not cold_start_fails:

        async def _get(key: str, **_kw: Any) -> Any:
            return provider, True, False

        sess.get_or_create = _get  # type: ignore[method-assign]
    asyncio.run(d.handle_message(_dm(QUESTION)))
    return log.read_messages(d._session_key(ROUTE)), cli, sess


def test_a_turn_that_dies_mid_answer_keeps_the_message_the_partial_and_the_error(
    tmp_path: Path,
) -> None:
    rows, cli, sess = _run(_DiesAfterText(), tmp_path)
    assert sess.failures, "the failed turn is still charged"
    roles = [r["role"] for r in rows]
    assert roles == ["user", "assistant", "error"], f"the transcript holds {roles}"
    assert QUESTION in rows[0]["content"]
    assert rows[1]["content"].startswith("Here is the first part")
    assert rows[2]["content"]


def test_a_turn_that_dies_before_any_text_keeps_the_message_and_the_bubble_line(
    tmp_path: Path,
) -> None:
    rows, cli, _sess = _run(_DiesBeforeText(), tmp_path)
    roles = [r["role"] for r in rows]
    assert roles == ["user", "error"], f"the transcript holds {roles}"
    # The error row says what the Telegram bubble closed on.
    assert rows[1]["content"] == cli.final_text()


def test_the_rows_go_under_the_ids_the_live_window_minted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An open dashboard window gets the rows first; the disk write reuses its ids so
    # the window's own save does not land the turn twice.
    from kiro_crew.dashboard import channel_slots

    live: list[tuple[str, str]] = []

    def _turn(_state: Any, _key: str, user: str, reply: str, **_kw: Any) -> tuple[str, str]:
        live.extend([("user", user), ("assistant", reply)])
        return "mid-user", "mid-reply"

    def _row(_state: Any, _key: str, role: str, text: str, cls: str) -> str:
        live.append((role, text))
        return "mid-error"

    monkeypatch.setattr(channel_slots, "project_channel_turn_live", _turn)
    monkeypatch.setattr(channel_slots, "project_channel_row_live", _row)
    rows, _cli, _sess = _run(_DiesAfterText(), tmp_path)
    assert [(r.get("meta") or {}).get("mid") for r in rows] == [
        "mid-user",
        "mid-reply",
        "mid-error",
    ]
    assert [role for role, _ in live] == ["user", "assistant", "error"]
    assert [r["content"] for r in rows] == [text for _, text in live]


def test_a_memory_refusal_after_acquire_writes_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The shared pipeline files a refused member memory as MEMORY_REFUSED and records
    # nothing; Telegram follows it.
    from telegram_helpers import FakeCtx

    from kiro_crew.memory_stores import UnknownMemoryStore

    def _refuse(*_a: Any, **_kw: Any) -> Any:
        raise UnknownMemoryStore("The member memory 'x' is unavailable")

    monkeypatch.setattr(FakeCtx, "build_message", _refuse)
    rows, _cli, _sess = _run(FakeProvider(), tmp_path)
    assert rows == []


def test_a_cold_start_failure_writes_no_row(tmp_path: Path) -> None:
    # No session was acquired, so no turn started: nothing to record.
    rows, _cli, sess = _run(FakeProvider(), tmp_path, cold_start_fails=True)
    assert rows == []


def test_a_restricted_session_that_dies_writes_no_row(tmp_path: Path) -> None:
    # The same gate as a finished turn: an incognito or temporary chat keeps nothing.
    rows, _cli, sess = _run(_DiesAfterText(), tmp_path, restricted=True)
    assert sess.failures
    assert rows == []
