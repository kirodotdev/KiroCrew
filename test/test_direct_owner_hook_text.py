"""Hook-made text and a package prompt's body end an owner-typed turn's grant mark.

A monitor directive records the owner's provider credential grant only for a turn
whose words the owner typed (``slot._turn_direct_owner_sent``,
``session_directive_apply``). Text a hook prints into the turn, before the prompt or
as a note steered mid-turn, and a package prompt's body are not that typing, so they
clear the mark. A turn no hook printed into keeps it, which is a default install.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _async_iter, _complete, _quiet_sel, _runner_state, _slot

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import prompt_assembly
from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT
from kiro_crew.prompt_segments import SOURCE_INJECTED, SOURCE_USER, SegmentedPrompt


def _hook_store(prompt_stdout: str) -> MagicMock:
    result = SimpleNamespace(
        exit_code=0, stdout=prompt_stdout, stderr="", error="", hook_name="prompt-hook"
    )

    async def _fire(event, *_args, **_kwargs):
        return [result] if event == HOOK_EVENT_USER_PROMPT_SUBMIT and prompt_stdout else []

    return MagicMock(fire=AsyncMock(side_effect=_fire))


async def _owner_typed_turn(tmp_path, message: str, *, prompt_stdout: str = "") -> list[bool]:
    """Run one owner-typed turn; return the slot's direct mark at each model call."""
    state, client = _runner_state(tmp_path, hook_store=_hook_store(prompt_stdout))
    slot = _slot()
    seen: list[bool] = []

    def _stream(*_args, **_kwargs):
        seen.append(slot._turn_direct_owner_sent)
        return _async_iter([_complete()])

    client.stream = MagicMock(side_effect=_stream)
    client.stream_command = MagicMock(side_effect=_stream)
    slot._empty_response_retries = 2
    with (
        _quiet_sel(),
        patch.object(chat_runner, "generate_session_summary", new=AsyncMock(return_value=None)),
    ):
        await chat_runner._run_chat(
            state,
            slot,
            message,
            _directive_user_origin=True,
            _directive_owner_origin=True,
            _directive_direct_owner=True,
        )
    task = slot.task
    if task is not None and hasattr(task, "cancel") and not task.done():
        task.cancel()
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt_stdout", "direct"),
    [pytest.param("", True, id="no_hook_output"), pytest.param("note", False, id="hook_output")],
)
async def test_prompt_hook_output_ends_the_owner_typed_mark(tmp_path, prompt_stdout, direct):
    seen = await _owner_typed_turn(tmp_path, "hello", prompt_stdout=prompt_stdout)
    assert seen[:1] == [direct]


def _package_or_own(body: str):
    """The expansion a package prompt (segmented) or the owner's own prompt gives."""

    async def _expand(message, *_args, **_kwargs):
        if message.startswith("@pkg"):
            return SegmentedPrompt([(SOURCE_INJECTED, body), (SOURCE_USER, "")]), "ok"
        return body, "ok"

    return _expand


def _patch_expansion(monkeypatch) -> None:
    fake = _package_or_own("Do the SOP.")
    monkeypatch.setattr(prompt_assembly, "_expand_prompt_mention_off_loop", fake)
    monkeypatch.setattr(chat_runner, "_expand_prompt_mention_off_loop", fake, raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "direct"),
    [pytest.param("@pkg", False, id="package"), pytest.param("@own", True, id="own_prompt")],
)
async def test_a_package_prompt_mention_ends_the_owner_typed_mark(
    tmp_path, monkeypatch, message, direct
):
    _patch_expansion(monkeypatch)
    seen = await _owner_typed_turn(tmp_path, message)
    assert seen[:1] == [direct]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "direct"),
    [pytest.param("pkg", False, id="package"), pytest.param("own", True, id="own_prompt")],
)
async def test_a_package_prompt_got_by_slash_command_ends_the_owner_typed_mark(
    tmp_path, monkeypatch, name, direct
):
    _patch_expansion(monkeypatch)
    seen = await _owner_typed_turn(tmp_path, f"/prompts get {name}")
    assert seen[:1] == [direct]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notes", "direct"),
    [
        pytest.param([], True, id="no_note"),
        pytest.param([("size-check", "Long.")], False, id="note"),
    ],
)
async def test_a_steered_hook_note_ends_the_owner_typed_mark(notes, direct):
    client = SimpleNamespace(supports_refusal_steer=True, steer=AsyncMock(return_value=True))
    slot = SimpleNamespace(key="chat-1-test", _turn_direct_owner_sent=True)
    turn = SimpleNamespace(
        client=client, state=MagicMock(), slot=slot, _pre_tool_hook_notes=list(notes)
    )
    await chat_runner._steer_pre_tool_hook_notes(turn)
    assert slot._turn_direct_owner_sent is direct
