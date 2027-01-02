"""A message for a chat waits while the gateway stops, and until the turn it cut goes on.

A stop ends the running turn. A message that waited behind it would then start: its row
would be the chat's newest, and the next start resumes only a chat whose newest turn was
cut. So the request that was running was lost without a word.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_runner_coverage_helpers import _complete, _quiet_sel, _runner_state, _set_stream, _slot

from kiro_crew.channel_host import deliver
from kiro_crew.dashboard import chat_resume_all, owed_tabs, restart_resume
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

TEXT = "[Channel message, allowed sender] [slack-mate:D1] [msg 2] U1: and this one"


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An idle chat, its state, and a call that offers it one channel message."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot._empty_response_retries = 2
    _set_stream(client, [_complete()])
    state.flush_slot_now = MagicMock(return_value=True)

    async def resolve(_state: Any, _key: str) -> Any:
        return slot

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)

    async def offer(**options: Any) -> bool:
        with _quiet_sel():
            taken = await deliver.deliver_to_session(
                lambda: state, f"dashboard:{slot.key}", TEXT, trusted=True, **options
            )
            await async_wait_until(lambda: not slot.running)
        return taken

    return SimpleNamespace(state=state, slot=slot, offer=offer)


def _rows(slot: Any) -> list[dict[str, Any]]:
    return [m for m in slot.messages if m.get("role") == "user"]


@pytest.mark.parametrize(
    "sign", ["_gateway_restart_in_progress", "_closing", "final_drain_started"]
)
async def test_a_message_waits_while_the_gateway_stops(chat: Any, sign: str) -> None:
    """From the start of a restart on, where an idle chat is on no list to resume."""
    owner = chat.state if sign == "_gateway_restart_in_progress" else chat.state.sessions
    setattr(owner, sign, True)
    assert await chat.offer() is False
    assert await chat.offer(steer=True) is False
    assert _rows(chat.slot) == [] and not chat.slot._queue

    setattr(owner, sign, False)
    assert await chat.offer() is True
    assert len(_rows(chat.slot)) == 1


@pytest.mark.parametrize("held_by", ["_boot_resume_held", chat_resume_all._WAITING_ATTR])
async def test_a_message_waits_for_the_resume_of_its_own_chat_only(chat: Any, held_by: str) -> None:
    setattr(chat.state, held_by, [chat.slot.key])
    assert await chat.offer() is False
    assert _rows(chat.slot) == []

    setattr(chat.state, held_by, ["another-chat"])
    assert await chat.offer() is True


@pytest.mark.parametrize("fails", [False, True], ids=["read", "failed"])
async def test_a_message_waits_until_this_start_has_read_its_records(
    chat: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """A start that fails to read them holds nothing for ever."""
    monkeypatch.setattr(restart_resume, "intent_path", lambda: tmp_path / "planned.json")
    monkeypatch.setattr(restart_resume, "last_stop_path", lambda: tmp_path / "stop.json")
    owed_tabs.expect(chat.state)
    assert await chat.offer() is False
    assert _rows(chat.slot) == []

    if fails:
        monkeypatch.setattr(restart_resume, "_cut_since", MagicMock(side_effect=RuntimeError))
    await restart_resume.resume_after_restart(chat.state)
    assert await chat.offer() is True
