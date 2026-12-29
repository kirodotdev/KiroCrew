"""A replay of an API request's turn loads no skill from the request's earlier messages.

``POST /v1/chat/completions`` and ``POST /v1/responses`` flatten a request with
earlier messages into one prompt whose one user segment is the last user message,
and only that segment expands a ``$skill`` token or triggers a skill
(``test_api_history_skill_scope``). The row the route writes keeps that prompt as
plain text, marked as context, and keeps the last user message beside it
(``CARRIED_USER_SEGMENT_META_KEY``), as a retry's queue entry does. Regenerate of
the answer, from History or after a restart, and Resume of a turn that failed
before its prompt was sent re-run the plain text with that message, so a ``$skill``
token or trigger phrase in the earlier messages loads nothing on a replay either,
and one in the last user message loads its skill as on the first run. Other text the
gateway marks as context, which keeps no such message, is read whole, as before.

Each test runs the real ``_run_chat`` on a client faked at ``stream`` and a real
context builder whose skills tree holds the two skills of
``test_api_history_skill_scope``.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot
from chat_test_helpers import _make_app
from test_api_history_skill_scope import (
    _PLAIN,
    _TOKEN,
    _TOKEN_BODY,
    _TRIGGER,
    _TRIGGER_BODY,
    _context_builder,
    _messages,
    _responses_handoff,
)
from test_crew_api_responses import MODEL
from test_crew_api_responses import client as _responses_client
from test_gateway_prompt_pictures import _drain, _sent, _stream_turns
from test_openai_compat import _make_request, _make_slot, _make_state

from kiro_crew.acp.client import AcpError
from kiro_crew.dashboard import chat_handlers, chat_runner, crew_api_responses, openai_compat
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import CARRIED_USER_SEGMENT_META_KEY, slot_history_key
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.prompt_segments import SOURCE_USER, SegmentedPrompt, segments_of
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

client = _responses_client  # the route fixture of the POST /v1/responses tests

#: A credential the drain's redaction rewrites, spelled as ``test_redaction_one_engine`` does.
_CREDENTIAL = "Authorization=Bearer opaque-7a9c2d4e6f8b1a3c5e7d"


@pytest.fixture(autouse=True)
def _hermetic_skills(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # Only the skills test_api_history_skill_scope writes are visible.
    _floor_monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: [])


def _asked(in_last: bool) -> list[dict[str, str]]:
    """A request whose token sits in its last message, or in an earlier reply."""
    asked = f"Next, run {_TOKEN} on the staging hosts."
    return _messages("Done.", asked) if in_last else _messages(asked, _PLAIN)


async def _openai_row(messages: list[dict[str, str]]) -> tuple[str, dict[str, Any], Any]:
    """The prompt and arguments ``POST /v1/chat/completions`` hands ``_run_chat``, and
    the user row it writes."""
    slot = _make_slot()
    request = _make_request({"model": "vanellope", "messages": messages}, _make_state(slot))
    handed: dict[str, Any] = {}

    async def _capture(_state: Any, _slot: Any, prompt: str, **kwargs: Any) -> None:
        handed.update(prompt=prompt, kwargs=kwargs)
        slot._pending.append({"cls": "done"})
        slot.event.set()

    with patch.object(openai_compat, "_run_chat", side_effect=_capture):
        response = await openai_compat.api_completions(request)
    assert response.status == 200, response.body
    [row] = [call for call in slot.append.call_args_list if call.args[0] == "user"]
    return handed["prompt"], handed["kwargs"], row


def _turn_chat(tmp_path: pathlib.Path) -> tuple[Any, Any, Any]:
    """A dashboard state over the two skills, its faked client and an idle chat."""
    state, acp = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.owner_id = "owner"
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    acp.set_mcp_report_changed_hook = MagicMock()
    acp.set_mcp_consent_hook = MagicMock()
    slot = _slot("chat-0")
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(acp, [])
    return state, acp, slot


async def _sent_by_a_real_turn(tmp_path: pathlib.Path, prompt: str, **kwargs: Any) -> str:
    """What the real ``_run_chat`` sends for *prompt*, run with *kwargs*."""
    state, acp, slot = _turn_chat(tmp_path)
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await chat_runner._run_chat(state, slot, prompt, **kwargs)
        if slot.task is not None:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
    [sent] = _sent(acp)
    return sent


def _own(prompt: str) -> str:
    return "".join(text for source, text in segments_of(prompt) if source == SOURCE_USER)


def _dashboard_as_the_owner(state: Any) -> web.Application:
    """The dashboard's chat routes, for the person signed in as the owner *state* names."""
    app = _make_app(state)

    @web.middleware
    async def _as_owner(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"] = state.owner_id
        return await handler(request)

    app.middlewares.insert(0, _as_owner)
    return app


def _answered_in(tmp_path: pathlib.Path) -> pathlib.Path:
    """A home for the chat that answered, apart from the replay's own."""
    home = tmp_path / "answered"
    home.mkdir()
    return home


def _replay_kwargs(regenerated: dict[str, Any]) -> dict[str, Any]:
    """What a Regenerate's turn is run with that decides which text loads a skill."""
    keep = ("_text_injected", "regenerate_hint", "_carried_user_segment")
    return {key: regenerated[key] for key in keep if key in regenerated}


async def _regenerated(state: Any, slot_key: str) -> tuple[str, dict[str, Any]]:
    """The text and keywords the dashboard's Regenerate of *slot_key*'s answer runs."""
    run_chat = AsyncMock()
    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_dashboard_as_the_owner(state))) as http:
            response = await http.post(f"/api/chat/slots/{slot_key}/regenerate")
            answer = await response.json()
            assert response.status == 200, answer
            await async_wait_until(
                lambda: run_chat.await_count > 0, describe=lambda: f"answer: {answer!r}"
            )
    return run_chat.call_args.args[2], run_chat.call_args.kwargs


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_a_regenerate_of_an_answer_opened_from_history_expands_no_skill_from_its_history(
    client, tmp_path, monkeypatch, in_last
):
    """A ``POST /v1/responses`` session is saved and listed in History once its
    request returns. Opened from there, its row holds the prompt as plain text."""
    asked = f"Next, run {_TOKEN} on the staging hosts."
    items = [
        {"role": "user", "content": "Plan the week."},
        {"role": "assistant", "content": "Done." if in_last else asked},
        {"role": "user", "content": asked if in_last else _PLAIN},
    ]
    state = client.state

    async def _turn_that_saves(turn_state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        await client.turn(turn_state, slot, message, **kwargs)
        # The real turn saves its session at its end, while the request still holds it.
        assert _save_slot_to_history(turn_state, slot, force=True)

    monkeypatch.setattr(crew_api_responses, "_run_chat", _turn_that_saves)
    # The default engine signs in through Kiro, and the person who regenerates is signed in.
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_regenerate.reject_if_kiro_unverified",
        AsyncMock(return_value=None),
    )
    client.turn.rows = [("assistant", "The hosts are up.", None)]
    prompt, _kwargs = await _responses_handoff(
        client, {"model": MODEL, "instructions": "Answer briefly.", "input": items}
    )
    session = client.turn.entered[-1]["slot"]
    assert session.key not in state._slots
    run_chat = AsyncMock()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
        async with TestClient(TestServer(_dashboard_as_the_owner(state))) as http:
            opened = await http.post(
                f"/api/chat/slots/{session.key}/resume", json={"key": slot_history_key(session)}
            )
            assert opened.status == 200, await opened.text()
            response = await http.post(f"/api/chat/slots/{session.key}/regenerate")
            answer = await response.json()
            await async_wait_until(
                lambda: run_chat.await_count > 0, describe=lambda: f"answer: {answer!r}"
            )

    assert response.status == 200, answer
    regenerated_text = run_chat.call_args.args[2]
    assert regenerated_text == prompt
    assert not isinstance(regenerated_text, SegmentedPrompt)
    regenerated = run_chat.call_args.kwargs
    assert regenerated["_text_injected"] is True
    sent = await _sent_by_a_real_turn(tmp_path, regenerated_text, **_replay_kwargs(regenerated))

    assert _TOKEN in sent
    assert (_TOKEN_BODY in sent) is in_last


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-message", "last-message"])
@pytest.mark.asyncio
async def test_a_reloaded_openai_rows_regenerate_triggers_no_skill_from_its_history(
    tmp_path, in_last
):
    """A restart reloads the request's row from disk, as plain text."""
    asked = f"Walk me through the {_TRIGGER} for this version."
    messages = _messages("Done.", asked) if in_last else _messages(asked, _PLAIN)
    prompt, _kwargs, row = await _openai_row(messages)
    state, _acp, slot = _turn_chat(_answered_in(tmp_path))
    state._slots[slot.key] = slot
    role, text, *rest = row.args
    slot.append(role, str(text), *rest, **row.kwargs)
    slot.append("assistant", "Here it is.", "msg msg-a")

    regenerated_text, regenerated = await _regenerated(state, slot.key)
    assert regenerated_text == prompt
    sent = await _sent_by_a_real_turn(tmp_path, regenerated_text, **_replay_kwargs(regenerated))

    assert _TRIGGER in sent
    assert (_TRIGGER_BODY in sent) is in_last


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_a_retry_of_an_openai_turn_expands_no_skill_from_its_history(tmp_path, in_last):
    """The backend rejects the first send, and the turn is replayed from the queue as
    the row's plain text."""
    prompt, kwargs, _row = await _openai_row(_asked(in_last))
    state, acp, slot = _turn_chat(tmp_path)
    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    _stream_turns(acp, rejected, [_chat_complete()])

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(state, slot, prompt, **kwargs)
        await _drain(state, slot)

    first, replay = _sent(acp)
    assert (_TOKEN_BODY in first) is in_last
    assert _TOKEN in replay
    assert (_TOKEN_BODY in replay) is in_last


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_a_resume_of_an_openai_turn_expands_no_skill_from_its_history(tmp_path, in_last):
    """The turn ends ``memory_unavailable`` before its prompt is sent, and Resume sends
    its text again through the queue. The drain redacts a credential an earlier reply
    quoted, which leaves that text a plain string, as a restart does."""
    messages = _asked(in_last)
    messages[2]["content"] += f" It sent {_CREDENTIAL}."
    prompt, kwargs, row = await _openai_row(messages)
    state, acp, slot = _turn_chat(tmp_path)
    state._slots[slot.key] = slot
    slot.append(*row.args, **row.kwargs)
    with (
        _quiet_sel(),
        patch.object(
            chat_runner,
            "resolve_agent_bindings",
            side_effect=UnknownMemoryStore("the memory pool was busy"),
        ),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await chat_runner._run_chat(state, slot, prompt, **kwargs)
    assert _sent(acp) == []

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/continue", chat_handlers.api_chat_slot_continue)
    with _quiet_sel():
        async with TestClient(TestServer(app)) as http:
            response = await http.post(f"/api/chat/slots/{slot.key}/continue")
            assert response.status == 200, await response.text()
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [resent] = _sent(acp)
    assert _CREDENTIAL not in resent
    assert _TOKEN in resent
    assert (_TOKEN_BODY in resent) is in_last


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_replayed_skill_leaves_the_earlier_messages_as_context(tmp_path):
    earlier = "The staging hosts are drained now."
    last = f"Next, run {_TOKEN} on them."
    prompt, _kwargs, row = await _openai_row(_messages(earlier, last))
    carried = row.kwargs["meta"][CARRIED_USER_SEGMENT_META_KEY]

    sent = await _sent_by_a_real_turn(
        tmp_path, str(prompt), _text_injected=True, _carried_user_segment=carried
    )

    assert _TOKEN_BODY in sent
    assert earlier in sent
    # A replay goes out as context throughout, as before.
    assert _own(sent) == ""


@pytest.mark.asyncio
async def test_the_openai_row_keeps_the_last_user_message_and_a_lone_message_keeps_none():
    last = f"Next, run {_TOKEN} on them."
    _prompt, _kwargs, row = await _openai_row(_messages("Done.", last))
    _lone_prompt, _lone_kwargs, lone = await _openai_row([{"role": "user", "content": last}])

    assert row.kwargs["meta"][CARRIED_USER_SEGMENT_META_KEY] == last
    assert CARRIED_USER_SEGMENT_META_KEY not in (lone.kwargs["meta"] or {})


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_other_gateway_text_marked_as_context_still_expands_its_skill(tmp_path):
    """Text marked as context that keeps no last user message is read whole."""
    sent = await _sent_by_a_real_turn(
        tmp_path, f"Run {_TOKEN} on the staging hosts.", _text_injected=True
    )

    assert _TOKEN_BODY in sent
