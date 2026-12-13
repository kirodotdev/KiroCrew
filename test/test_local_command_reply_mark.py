"""Every reply the dashboard writes for a command it answers itself carries the mark.

The cancelled-turn restore reads ``meta.localCommand`` to tell a command the
dashboard answered without the model from a turn that ran. A reply written
without it reads as a run, so after a Stop the command is restored as the
request the Stop cut off. Each writer below answers before any session work.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_slash_command_no_channel import _live

import kiro_crew.dashboard.chat_runner as chat_runner
from kiro_crew.acp_backends import ACP_BACKEND_DEEPSEEK, ACP_BACKEND_KAS
from kiro_crew.context import build_cancelled_turn_preamble
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.history import ConversationLog
from kiro_crew.messaging.commands import compact_unsupported_reply

KEY = "dashboard:local-command"
REQUEST = "migrate the billing tables to the new schema"
STOP = json.dumps({"kind": "stop_event", "id": "stop-1", "state": "stopped", "outcome": "soft"})
EMPTY_PROMPTS = (
    "No prompts found. Create prompts in `~/.kiro/prompts/` (or `~/.kiro/crew/prompts/`)."
)


def _reply(slot) -> dict:
    rows = [m for m in slot.messages if m.get("role") == "assistant"]
    assert len(rows) == 1, rows
    return rows[0]


async def _empty_prompts_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setattr(chat_runner, "_list_aim_prompts", lambda _p: [])
    state, slot, dispatched = _live(tmp_path, ACP_BACKEND_KAS)

    await _run_chat(state, slot, "/prompts")

    dispatched.assert_not_called()
    return _reply(slot)


def _assert_marked(row: dict, text: str) -> None:
    assert row["content"] == text
    meta = row.get("meta") or {}
    assert meta.get("localCommand") is True
    assert "redactions" not in meta


@pytest.mark.asyncio
async def test_the_empty_prompts_reply_carries_the_mark(tmp_path, monkeypatch) -> None:
    _assert_marked(await _empty_prompts_reply(tmp_path, monkeypatch), EMPTY_PROMPTS)


@pytest.mark.asyncio
async def test_the_blocked_command_warning_carries_the_mark(tmp_path) -> None:
    state, slot, dispatched = _live(tmp_path, ACP_BACKEND_KAS)

    await _run_chat(state, slot, "/quit")

    dispatched.assert_not_called()
    _assert_marked(_reply(slot), "Warning: `/quit` is not available in the dashboard.")


@pytest.mark.asyncio
async def test_the_unsupported_compact_reply_carries_the_mark(tmp_path) -> None:
    state, slot, dispatched = _live(tmp_path, ACP_BACKEND_DEEPSEEK)
    state.sessions.get_provider.return_value.manual_compact_unsupported_backend = (
        ACP_BACKEND_DEEPSEEK
    )

    await _run_chat(state, slot, "/compact")

    dispatched.assert_not_called()
    _assert_marked(_reply(slot), compact_unsupported_reply(ACP_BACKEND_DEEPSEEK))


@pytest.mark.asyncio
async def test_an_empty_prompts_list_after_a_stop_keeps_the_stopped_request(
    tmp_path, monkeypatch
) -> None:
    reply = await _empty_prompts_reply(tmp_path / "slot", monkeypatch)
    log = ConversationLog(base_dir=tmp_path / "log")
    log.append(KEY, "user", REQUEST)
    log.append(KEY, "assistant", "step 1")
    log.append(KEY, "system", STOP)
    log.append(KEY, "user", "/prompts")
    meta = {k: v for k, v in (reply.get("meta") or {}).items() if k != "mid"}
    # The restore is built when the next message's turn starts, which can be
    # before that message's own row is in the log.
    log.append(KEY, "assistant", reply["content"], extra_meta=meta or None)

    result = build_cancelled_turn_preamble(log, KEY)

    assert f"Cancelled user request:\n{REQUEST}\n" in result
    assert "Cancelled user request:\n/prompts" not in result
