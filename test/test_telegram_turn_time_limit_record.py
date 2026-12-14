"""A Telegram turn cut at its time limit records the sentence the person was shown.

When the session handle ends a turn the backend never finished (a stop reason in
``UNFINISHED_STOP_REASONS``), ``TurnDriver`` posts ``UNFINISHED_TURN_NOTICE``
into the chat as the turn's last text but leaves it out of the text ``run``
returns. Telegram runs its own copy of the channel turn loop
(``telegram/dispatch/turn_engine.py``) and records that returned text, so the
transcript shows a cut-off answer as the whole reply, and a textless cut-off
turn as a question nobody answered.

Each case drives the real ``TelegramDispatcher.handle_message`` with the real
``TurnDriver`` against the repo's fake Bot API client and a real
``ConversationLog`` in a temp folder, and reads the rows the transcript holds.
"""

from __future__ import annotations

import asyncio
import html
from pathlib import Path
from typing import Any

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher, _dm, _Ev

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.acp.types_stop import STOP_REASON_END_TURN
from kiro_crew.history import ConversationLog
from kiro_crew.messaging import auto_title
from kiro_crew.messaging.driver import UNFINISHED_STOP_REASONS
from kiro_crew.messaging.empty_turn_copy import UNFINISHED_TURN_NOTICE

KEY_ROUTE = ("direct", "7")
_UNFINISHED = sorted(UNFINISHED_STOP_REASONS)
assert _UNFINISHED, "the driver names no unfinished stop reason"


class _CutOff(FakeProvider):
    """Some text, then the handle ends the turn at its limit."""

    def __init__(self, stop_reason: str, text: str) -> None:
        super().__init__()
        self._stop_reason = stop_reason
        self._text = text

    async def stream(self, message: str) -> Any:
        if self._text:
            yield _Ev(EVENT_TEXT_CHUNK, text=self._text)
        yield _Ev(EVENT_COMPLETE, stop_reason=self._stop_reason)


class _Answers(FakeProvider):
    async def stream(self, message: str) -> Any:
        yield _Ev(EVENT_TEXT_CHUNK, text="Here is the answer.")
        yield _Ev(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _shown(cli: Any) -> str:
    """Every text the chat was sent or edited to, HTML entities decoded."""
    texts = [str(t) for t, _m in cli.sent] + [str(t) for _i, t, _m in cli.edits]
    return html.unescape("\n".join(texts))


def _run(
    provider: FakeProvider, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[dict], Any]:
    # The auto-title claim is process-wide and its task is cancelled when the
    # loop closes, so a claim taken here could outlive the test.
    monkeypatch.setattr(auto_title, "try_claim", lambda _key: False)
    d, cli, sess = _dispatcher({7})
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log  # type: ignore[assignment]

    async def _get(key: str, **_kw: Any) -> Any:
        return provider, True, False

    sess.get_or_create = _get  # type: ignore[method-assign]
    asyncio.run(d.handle_message(_dm("summarise the release notes")))
    key = d._session_key(KEY_ROUTE)
    return log.read_messages(key), cli


@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_a_cut_off_answer_is_recorded_with_its_time_limit_sentence(
    stop_reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, cli = _run(_CutOff(stop_reason, "half an answer"), tmp_path, monkeypatch)
    shown = _shown(cli)
    assert UNFINISHED_TURN_NOTICE in shown, shown
    assert [r["role"] for r in rows] == ["user", "assistant"], rows
    reply = rows[-1]["content"]
    assert (
        reply == "half an answer\n\n" + UNFINISHED_TURN_NOTICE
    ), f"the transcript records the cut-off text as the whole reply: {reply!r}"


@pytest.mark.parametrize("partial", ["", "  \n"], ids=["empty", "whitespace"])
@pytest.mark.parametrize("stop_reason", _UNFINISHED)
def test_a_textless_cut_off_turn_is_not_left_unanswered(
    stop_reason: str, partial: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, cli = _run(_CutOff(stop_reason, partial), tmp_path, monkeypatch)
    assert UNFINISHED_TURN_NOTICE in _shown(cli), _shown(cli)
    roles = [r["role"] for r in rows]
    assert roles[:1] == ["user"], roles
    assert len(rows) == 2, f"the transcript ends on the user's row: {roles}"
    assert rows[-1]["role"] == "assistant", roles
    assert rows[-1]["content"] == UNFINISHED_TURN_NOTICE


def test_an_answered_turn_records_its_reply_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, _cli = _run(_Answers(), tmp_path, monkeypatch)
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[-1]["content"] == "Here is the answer."
