"""The prompts of a Crew several people use say who is typing.

Crew memory is one store. On a Shared Crew a stored ``user.*`` fact may be about
someone other than the person typing, and the agent greeted one person by
another's stored name. These tests read the three prompts through the code that
builds them: the turn message, the REAL dashboard turn that calls it, and the
history consolidation prompt.

A Crew one person uses gets none of it: its turn message and its consolidation
prompt are pinned unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state, drain_background_tasks
from shared_crew_speaker_helpers import BOB, MOLLY, OWNER
from shared_crew_speaker_helpers import row as _row
from shared_crew_speaker_helpers import use_crew
from test_consolidation_semantic_cap import _consolidator, _store_with

from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import chat_runner
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY, Principal
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import finished

_HEADER = "[CURRENT USER REQUEST -- respond to this]"
#: The words the turn carries; spelled here so a reworded note is a deliberate edit.
_NOTE = (
    "Several people use this Crew and share its memory. A stored fact about a person "
    "(a name, an email, a role) may be about someone else: apply it to the person "
    "typing now only when it names them. When it matters who they are and you cannot "
    "tell, ask.\n"
)
_BLOCK_HEADING = "\n\n## Several People Use This Crew\n"
_EVERY_TURN_IS_MOLLYS = 'Every USER turn a person typed below was written by "Molly".'
_CONVERSATION = "\n\n## Conversation to Process\n"


@pytest.fixture
def crew(monkeypatch):
    """A Crew one person uses; the returned setter changes who has been seen on it."""
    use_crew(monkeypatch)
    return lambda **mode: use_crew(monkeypatch, **mode)


def _message(tmp_path, **kwargs: Any) -> str:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path),
    )
    message, _ = builder.build_message(
        "hi",
        is_new_session=False,
        interactive=True,
        session_key="dashboard:chat-1",
        project="/workspace/example",
        **kwargs,
    )
    return message


class TestTurnMessage:
    # A busy host adds a [RESOURCES] advisory with a live load figure, so two builds
    # a moment apart could differ: see the fixture for the advisory it pins off.
    pytestmark = pytest.mark.usefixtures("ample_host_resources")

    def test_a_channel_style_turn_names_the_person_and_carries_the_note(self, tmp_path) -> None:
        # A caller that knows the sender's display name (a channel) passes it.
        message = _message(tmp_path, user_display_name="Bob", shared_crew=True)
        named = "[CURRENT USER] Bob\n" + _NOTE
        assert named in message
        assert message.index(named) < message.index(_HEADER)
        assert message.endswith("hi")

    def test_a_shared_turn_nobody_is_named_on_still_carries_the_note(self, tmp_path) -> None:
        message = _message(tmp_path, shared_crew=True)
        assert "[CURRENT USER] " not in message
        assert message.count(_NOTE) == 1
        assert message.index(_NOTE) < message.index(_HEADER)

    def test_a_crew_one_person_uses_gets_the_message_it_always_got(
        self, tmp_path, frozen_prompt_clock
    ) -> None:
        plain = _message(tmp_path)
        assert _message(tmp_path, shared_crew=False) == plain
        assert "Several people use this Crew" not in plain
        assert "[CURRENT USER] " not in plain


async def _consolidation_prompt(rows: list[dict[str, Any]]) -> str:
    """The prompt one history pass sends for a transcript of *rows*."""
    consolidator = _consolidator(_store_with([]))
    consolidator._log.snapshot_for_consolidation.return_value = (rows, len(rows), 0, 0)
    captured: dict[str, str] = {}

    async def fake_llm(prompt: str, *, memory_store: str = "", session_key: str = "") -> dict:
        captured["prompt"] = prompt
        return {"semantic": []}

    with (
        patch.object(consolidator, "_call_llm", side_effect=fake_llm),
        patch.object(consolidator, "_write_structured_memory"),
    ):
        await consolidator._consolidate("k", include_history=True)
    assert "prompt" in captured, "the pass must have issued a prompt"
    return captured["prompt"]


@pytest.mark.asyncio
async def test_a_shared_crews_consolidation_prompt_says_who_wrote_the_span(crew) -> None:
    text = "I am Molly, a designer"
    # The owner alone on a Crew one person uses: today's prompt.
    personal = await _consolidation_prompt([_row(text, OWNER)])
    assert _BLOCK_HEADING not in personal

    crew(seen=[MOLLY])
    shared = await _consolidation_prompt([_row(text, MOLLY)])

    assert shared.count(_BLOCK_HEADING) == 1
    start = shared.index(_BLOCK_HEADING)
    end = shared.index(_CONVERSATION)
    block = shared[start:end]
    assert _EVERY_TURN_IS_MOLLYS in block
    assert "`user.<person>.<fact>`" in block
    # The block sits just before the conversation and changes nothing else.
    assert shared[:start] + shared[end:] == personal


@pytest.mark.asyncio
async def test_a_span_another_person_typed_is_keyed_even_after_a_restart(crew) -> None:
    # Nobody has come in since the gateway started, so the mode reads personal.
    # The span was typed by Molly before the restart and says so itself.
    prompt = await _consolidation_prompt([_row("I am Molly, a designer", MOLLY)])
    assert prompt.count(_BLOCK_HEADING) == 1
    assert _EVERY_TURN_IS_MOLLYS in prompt


@pytest.mark.asyncio
async def test_the_owners_own_span_follows_the_crews_mode(crew) -> None:
    rows = [_row("I prefer short answers", OWNER)]
    personal = await _consolidation_prompt(rows)
    assert _BLOCK_HEADING not in personal
    crew(seen=[BOB])
    assert (await _consolidation_prompt(rows)).count(_BLOCK_HEADING) == 1


@pytest.mark.asyncio
async def test_a_span_no_person_wrote_leaves_a_shared_crews_prompt_alone(crew) -> None:
    rows = [_row("a scheduled wake")]
    personal = await _consolidation_prompt(rows)
    crew(seen=[MOLLY])
    assert await _consolidation_prompt(rows) == personal


async def _provider_prompt(rows: list[dict[str, Any]]) -> str:
    """The extraction prompt sent for *rows* while a memory provider replaces Crew's store."""
    from kiro_crew.memory_provider import consolidation

    captured: dict[str, str] = {}

    async def call_llm(prompt: str, session_key: str) -> None:
        captured["prompt"] = prompt

    async def note_failed_attempt(key, attempted, failure, lease) -> bool:
        return True

    async def unchanged() -> None:
        return None

    provider = SimpleNamespace(
        capabilities=lambda: SimpleNamespace(ingest="items", read_only=False, kinds=("fact",))
    )
    await consolidation.publish(
        SimpleNamespace(_call_llm=call_llm, _note_failed_attempt=note_failed_attempt),
        "dashboard:c",
        SimpleNamespace(provider=provider, unavailable=""),
        store_name="",
        execution=None,
        chunk=rows,
        attempted=SimpleNamespace(offset=0, prompted=1, generation=0, sub_offset=0, sub_prompted=0),
        lease="l",
        include_history=True,
        commit_state=None,
        transcript_moved=unchanged,
        refused="refused",
    )
    return captured["prompt"]


@pytest.mark.asyncio
async def test_a_memory_providers_prompt_says_who_wrote_the_span_too(crew) -> None:
    text = "I am Molly, a designer"
    personal = await _provider_prompt([_row(text, OWNER)])
    assert _BLOCK_HEADING not in personal
    assert "{several_people}" not in personal

    crew(seen=[MOLLY])
    shared = await _provider_prompt([_row(text, MOLLY)])

    assert shared.count(_BLOCK_HEADING) == 1
    start = shared.index(_BLOCK_HEADING)
    end = shared.index(_CONVERSATION)
    block = shared[start:end]
    assert _EVERY_TURN_IS_MOLLYS in block
    # A provider's facts have no keys, so the key rule of Crew's own store is left out.
    assert "user." not in block
    assert shared[:start] + shared[end:] == personal


def _turn_state(tmp_path, monkeypatch):
    """A DashboardState whose only mocked seams are the provider and the builder."""
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.context_builder.build_message = MagicMock(return_value=("task", None))
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()

    async def stream(*args, **kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = stream
    state.sessions.get_or_create = AsyncMock(return_value=(provider, False, True))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    return state


async def _build_call_of_turn(
    state,
    author: Principal | None,
    *,
    actor: str = "",
    sent_by_person: bool = True,
    from_channel: bool = False,
) -> Any:
    """Run one REAL dashboard turn; the call ``build_message`` was given.

    *author* is stamped on the message the turn answers. *actor* is who drives the
    turn: empty for a person, else the gateway's own name for it (``cron``, ``app``).
    *sent_by_person* is False for a wake that names no actor (a monitor, an autonudge).
    *from_channel* is a reply typed in a channel thread linked to this session.
    """
    slot = state.get_or_create_slot("shared-chat")
    slot.append("user", "I am Molly", meta={MESSAGE_AUTHOR_META_KEY: MOLLY.to_public_dict()})
    slot.append("assistant", "Hello Molly.")
    meta = {MESSAGE_AUTHOR_META_KEY: author.to_public_dict()} if author is not None else None
    slot.append("user", "hi", meta=meta)
    await finished(
        chat_runner._run_chat(
            state,
            slot,
            "hi",
            _directive_user_origin=sent_by_person,
            _directive_channel_origin=from_channel,
            _turn_actor=actor,
        ),
        "the turn",
    )
    await finished(drain_background_tasks(state), "draining the background tasks")
    state.context_builder.build_message.assert_called()
    return state.context_builder.build_message.call_args


@pytest.mark.asyncio
async def test_a_shared_crews_dashboard_turn_carries_the_note_and_no_second_name(
    tmp_path, monkeypatch, crew
) -> None:
    crew(seen=[MOLLY, BOB])
    call = await _build_call_of_turn(_turn_state(tmp_path, monkeypatch), BOB)
    assert call.kwargs.get("shared_crew") is True
    assert "user_display_name" not in call.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("author", [OWNER, None], ids=["the owner", "no author"])
async def test_the_owners_turn_and_a_turn_with_no_author_carry_the_note_on_a_shared_crew(
    tmp_path, monkeypatch, crew, author
) -> None:
    crew(seen=[BOB])
    call = await _build_call_of_turn(_turn_state(tmp_path, monkeypatch), author)
    assert call.kwargs.get("shared_crew") is True


@pytest.mark.asyncio
async def test_a_shared_crews_dashboard_turn_names_its_speaker_once_in_the_from_line(
    tmp_path, monkeypatch, crew
) -> None:
    crew(seen=[MOLLY, BOB])
    call = await _build_call_of_turn(_turn_state(tmp_path, monkeypatch), BOB)
    message = call.args[0]
    assert message.startswith("[from: Bob")
    assert message.count("[from: ") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", ["cron", "app", "crew", "subagent"])
async def test_a_shared_turn_nobody_typed_is_given_neither(
    tmp_path, monkeypatch, crew, actor: str
) -> None:
    # The latest stamped row can be the person who armed the job: they did not type this turn.
    crew(seen=[MOLLY, BOB])
    call = await _build_call_of_turn(_turn_state(tmp_path, monkeypatch), BOB, actor=actor)
    assert "user_display_name" not in call.kwargs
    assert "shared_crew" not in call.kwargs


@pytest.mark.asyncio
async def test_a_reply_from_a_linked_channel_thread_carries_the_note(
    tmp_path, monkeypatch, crew
) -> None:
    # It runs as a dashboard turn of the linked session, so it is told like one.
    crew(seen=[MOLLY, BOB])
    state = _turn_state(tmp_path, monkeypatch)
    call = await _build_call_of_turn(state, BOB, from_channel=True)
    assert call.kwargs.get("shared_crew") is True


@pytest.mark.asyncio
async def test_a_wake_that_names_no_actor_is_given_no_note(tmp_path, monkeypatch, crew) -> None:
    # A monitor or autonudge wake has no turn actor; the dispatch says no person sent it.
    crew(seen=[MOLLY, BOB])
    state = _turn_state(tmp_path, monkeypatch)
    call = await _build_call_of_turn(state, BOB, sent_by_person=False)
    assert "shared_crew" not in call.kwargs


@pytest.mark.asyncio
async def test_a_personal_crews_dashboard_turn_is_given_neither(
    tmp_path, monkeypatch, crew
) -> None:
    call = await _build_call_of_turn(_turn_state(tmp_path, monkeypatch), OWNER)
    assert "user_display_name" not in call.kwargs
    assert "shared_crew" not in call.kwargs
