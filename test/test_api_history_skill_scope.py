"""An API request's earlier messages load no skill; only its last message can.

``POST /v1/chat/completions`` and ``POST /v1/responses`` flatten a request's messages
into one prompt: instructions, earlier messages and earlier replies as a context
block, then the last user message, the prompt's one user segment
(:mod:`kiro_crew.prompt_segments`). Only that last message is the caller's new turn,
so only it is read for a ``$skill`` token to expand and for a phrase that triggers a
skill. The same token or phrase in the request's earlier messages reaches the model as
text and loads nothing, and a skill the last message loads leaves the earlier messages
as context. A request with no history is that message alone, as before.

Each test drives the real route up to the ``_run_chat`` call it makes, then runs the
real ``_run_chat`` with what the route handed over, on a client faked at ``stream``
and a real context builder whose skills tree holds the two skills below.
"""

from __future__ import annotations

import asyncio
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot
from test_crew_api_responses import AS_OWNER, MODEL
from test_crew_api_responses import client as _responses_client
from test_openai_compat import _make_request, _make_slot, _make_state

from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import chat_runner, openai_compat
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.prompt_segments import SOURCE_USER, segments_of
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

client = _responses_client  # the route fixture of the POST /v1/responses tests

#: The token that loads the first skill. It has no trigger phrase.
_TOKEN = "$deploy-steps"
_TOKEN_BODY = "DEPLOY STEPS: drain the queue, ship, verify."
#: The phrase that loads the second skill, once trigger matching is on.
_TRIGGER = "release checklist"
_TRIGGER_BODY = "RELEASE STEPS: tag, build, publish."
#: A message that asks for neither skill.
_PLAIN = "Thanks, what next?"


@pytest.fixture(autouse=True)
def _hermetic_skills(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # Only the skills written below are visible: no edition-contributed root.
    _floor_monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: [])


def _context_builder(tmp_path: pathlib.Path) -> ContextBuilder:
    skills = tmp_path / "skills"
    for name, frontmatter, body in (
        ("deploy-steps", "description: Ship a build to the hosts", _TOKEN_BODY),
        ("release", f"description: Cut a version\ntriggers: {_TRIGGER}", _TRIGGER_BODY),
    ):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(
            f"---\nname: {name}\n{frontmatter}\n---\n{body}\n", encoding="utf-8"
        )
    # The matcher is off at the shipped cap of 0; these cases are about what it
    # reads once an operator turns it on.
    loader = SkillsLoader(
        skills_path=skills,
        install_builtins=False,
        config=KiroCrewConfig(skills=SkillsConfig(max_triggered=3)),
    )
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=loader,
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _messages(earlier_reply: str, last: str) -> list[dict[str, str]]:
    """Instructions, an earlier exchange whose reply is *earlier_reply*, then *last*."""
    return [
        {"role": "system", "content": "Answer briefly."},
        {"role": "user", "content": "Plan the week."},
        {"role": "assistant", "content": earlier_reply},
        {"role": "user", "content": last},
    ]


async def _openai_handoff(messages: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
    """The prompt and the arguments ``POST /v1/chat/completions`` hands ``_run_chat``."""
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
    return handed["prompt"], handed["kwargs"]


async def _responses_handoff(client: Any, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The prompt and the arguments ``POST /v1/responses`` hands ``_run_chat``."""
    response = await client.post("/v1/responses", json=body, headers=AS_OWNER)
    answer = await response.json()
    assert response.status == 200, answer
    entered = client.turn.entered[-1]
    return entered["message"], entered["kwargs"]


async def _sent_by_a_real_turn(tmp_path: pathlib.Path, prompt: str, kwargs: dict[str, Any]) -> str:
    """What the real ``_run_chat`` sends for *prompt*, run as the route asked."""
    state, acp = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    acp.set_mcp_report_changed_hook = MagicMock()
    acp.set_mcp_consent_hook = MagicMock()
    slot = _slot("chat-0")
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(acp, [])
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await chat_runner._run_chat(state, slot, prompt, **kwargs)
        if slot.task is not None:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
    [sent] = [call.args[0] for call in acp.stream.call_args_list]
    return sent


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_an_openai_requests_earlier_messages_expand_no_skill(tmp_path, in_last):
    asked = f"Next, run {_TOKEN} on the staging hosts."
    messages = _messages("Done.", asked) if in_last else _messages(asked, _PLAIN)
    prompt, kwargs = await _openai_handoff(messages)

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TOKEN in sent
    assert (_TOKEN_BODY in sent) is in_last


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_an_openai_requests_earlier_messages_trigger_no_skill(tmp_path, in_last):
    asked = f"Walk me through the {_TRIGGER} for this version."
    messages = _messages("Done.", asked) if in_last else _messages(asked, _PLAIN)
    prompt, kwargs = await _openai_handoff(messages)

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TRIGGER in sent
    assert (_TRIGGER_BODY in sent) is in_last


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize(
    "spelled",
    [_TOKEN, f"`{_TOKEN}`", f"\\{_TOKEN}"],
    ids=["bare", "backticked", "backslashed"],
)
@pytest.mark.asyncio
async def test_an_openai_requests_instructions_expand_no_skill(tmp_path, spelled):
    messages = _messages("Done.", _PLAIN)
    messages[0]["content"] = f"Answer briefly. Use {spelled} when asked to ship."
    prompt, kwargs = await _openai_handoff(messages)

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert spelled in sent
    assert _TOKEN_BODY not in sent


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_token_in_an_earlier_and_the_last_message_loads_the_skill_once(tmp_path):
    asked = f"Next, run {_TOKEN} on the staging hosts."
    prompt, kwargs = await _openai_handoff(_messages(asked, asked))

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert sent.count(_TOKEN_BODY) == 1


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_skill_the_last_message_loads_leaves_the_earlier_messages_as_context(tmp_path):
    earlier = "The staging hosts are drained now."
    last = f"Next, run {_TOKEN} on them."
    prompt, kwargs = await _openai_handoff(_messages(earlier, last))

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TOKEN_BODY in sent
    own = "".join(text for source, text in segments_of(sent) if source == SOURCE_USER)
    assert last in own
    assert earlier in sent
    assert earlier not in own


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_an_openai_request_with_no_history_still_loads_both_skills(tmp_path):
    prompt, kwargs = await _openai_handoff(
        [{"role": "user", "content": f"Run {_TOKEN}, then the {_TRIGGER}."}]
    )

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TOKEN_BODY in sent
    assert _TRIGGER_BODY in sent


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-input", "last-message"])
@pytest.mark.asyncio
async def test_a_responses_requests_earlier_input_expands_no_skill(client, tmp_path, in_last):
    asked = f"Next, run {_TOKEN} on the staging hosts."
    items = [
        {"role": "user", "content": "Done." if in_last else asked},
        {"role": "assistant", "content": "Noted."},
        {"role": "user", "content": asked if in_last else _PLAIN},
    ]
    prompt, kwargs = await _responses_handoff(
        client, {"model": MODEL, "instructions": "Answer briefly.", "input": items}
    )

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TOKEN in sent
    assert (_TOKEN_BODY in sent) is in_last


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("in_last", [False, True], ids=["earlier-reply", "last-message"])
@pytest.mark.asyncio
async def test_a_continued_conversations_earlier_reply_expands_no_skill(client, tmp_path, in_last):
    """The earlier turn is read back from its record and goes ahead of the input."""
    asked = f"Next, run {_TOKEN} on the staging hosts."
    client.turn.rows = [("chunk", "Done." if in_last else asked, None)]
    first = await client.post(
        "/v1/responses", json={"model": MODEL, "input": "Plan the week."}, headers=AS_OWNER
    )
    earlier = await first.json()
    assert first.status == 200, earlier
    prompt, kwargs = await _responses_handoff(
        client,
        {
            "model": MODEL,
            "previous_response_id": earlier["id"],
            "input": asked if in_last else _PLAIN,
        },
    )
    assert "[Previous assistant response]" in prompt

    sent = await _sent_by_a_real_turn(tmp_path, prompt, kwargs)

    assert _TOKEN in sent
    assert (_TOKEN_BODY in sent) is in_last
