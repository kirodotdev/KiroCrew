"""Resume after an error that stopped the message before the agent ran it.

A refused session start, tools that were not ready in time, and a sign-in that could
not be renewed all end the turn with nothing of it done. The agent's own session does
not hold the message, or nothing says it does, so Resume sends the message again as
typed, and the slot row says so (``resume_resends``): the button reads Retry.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _settle
from test_continue_unsent_message import _make_app, _patched, _press_resume  # noqa: F401

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.runtime import AcpRequestTimeout
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_handlers import _MANUAL_RESUME_MSG, session_start_failure_streak
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

_TEXT = "check the notes"


def _error(tag: str, family: type[Exception]) -> Exception:
    exc = AcpError("refused", transient=False) if family is AcpError else family("timed out")
    setattr(exc, tag, True)
    return exc


_NEVER_RAN = [
    pytest.param("organization_blocked", AcpError, id="organization_blocked"),
    pytest.param("sign_in_not_renewed", AcpError, id="sign_in_not_renewed"),
    pytest.param("signed_in_refused", AcpError, id="signed_in_refused"),
    pytest.param("mcp_readiness_timeout", AcpRequestTimeout, id="tools_not_ready"),
    pytest.param("session_start_failed", AcpRequestTimeout, id="start_timed_out"),
    pytest.param("session_start_failed", AcpError, id="start_refused"),
]


async def _fail_on(tmp_path, exc: Exception, *, at_start=True, streamed=False, person=True):
    state, client = _runner_state(tmp_path)
    slot = _ChatSlot("s")
    state._slots["s"] = slot

    async def stream(*_args, **_kwargs):
        if streamed:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Looking")
        raise exc

    client.stream = stream
    if at_start:
        state.sessions.get_or_create = AsyncMock(side_effect=exc)
    slot.append("user", _TEXT, "msg msg-user")
    with _quiet_sel():
        await chat_runner._run_chat(state, slot, _TEXT, _directive_user_origin=person)
    await _settle(slot)
    assert [m for m in slot.messages if m["role"] == "error"], slot.messages
    return state, slot


async def _fail(tmp_path, exc: Exception, **how) -> _ChatSlot:
    return (await _fail_on(tmp_path, exc, **how))[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("at_start", [True, False], ids=["start", "prompt"])
@pytest.mark.parametrize("tag, family", _NEVER_RAN)
async def test_resume_sends_the_message_again(
    tmp_path, _patched, tag, family, at_start  # noqa: F811
):
    slot = await _fail(tmp_path, _error(tag, family), at_start=at_start)
    assert slot.to_dict()["resume_resends"] is True
    assert await _press_resume(slot) == 200
    assert slot._queue[0]["content"] == _TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize("tag, family", _NEVER_RAN)
async def test_after_output_resume_goes_on(tmp_path, _patched, tag, family):  # noqa: F811
    slot = await _fail(tmp_path, _error(tag, family), at_start=False, streamed=True)
    assert slot.to_dict()["resume_resends"] is False
    assert await _press_resume(slot) == 200
    assert slot._queue[0]["content"] == _MANUAL_RESUME_MSG


@pytest.mark.asyncio
async def test_after_a_restart_resume_goes_on(tmp_path, _patched):  # noqa: F811
    slot = await _fail(tmp_path, _error("organization_blocked", AcpError), at_start=True)
    restored = _ChatSlot("s")
    restored.messages = [{**m, "meta": dict(m.get("meta") or {})} for m in slot.messages]
    row = restored.to_dict()
    assert (row["interrupted"], row["resume_resends"]) == (True, False)
    assert await _press_resume(restored) == 200
    assert restored._queue[0]["content"] == _MANUAL_RESUME_MSG


@pytest.mark.asyncio
async def test_a_message_no_person_typed_is_not_sent_again(tmp_path, _patched):  # noqa: F811
    exc = _error("organization_blocked", AcpError)
    slot = await _fail(tmp_path, exc, at_start=True, person=False)
    assert slot.to_dict()["resume_resends"] is False


async def _press_for_real(state, slot) -> int:
    async with TestClient(TestServer(_make_app(state))) as client:
        with _quiet_sel():
            resp = await client.post(f"/api/chat/slots/{slot.key}/continue")
            if resp.status == 200:
                await slot.task
        return resp.status


@pytest.mark.asyncio
async def test_a_second_try_is_sent_again_and_two_failed_starts_stop_there(tmp_path):
    state, slot = await _fail_on(tmp_path, _error("session_start_failed", AcpError))
    assert await _press_for_real(state, slot) == 200
    assert [m["role"] for m in slot.messages if m["role"] == "error"] == ["error", "error"]
    replays = [m for m in slot.messages if (m.get("meta") or {}).get("injectKind") == "user_replay"]
    assert [m["content"] for m in replays] == [_TEXT]
    # The second failure keeps the message too, though a third start is refused.
    assert slot._unsent_resends[1] == _TEXT
    assert session_start_failure_streak(slot.messages) == 2
    assert await _press_for_real(state, slot) == 409
