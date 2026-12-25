"""A Bot's own chat is told when to hand the owner a decision card.

With the ``decision_cards`` Feature Preview on, a Bot's own chat with the owner
carries ``decision_cards_note.GUIDANCE`` in its reply-format guidance, once, after the
``ask_question`` note. Every other turn carries nothing of it: the preview off (the
guidance is then the same text as before, and the chat's binding is never read), a
chat that is not a Bot's, a Bot's chat switched to another agent, a minimal-context
run, a session with no dashboard tab, and an agent that opted out of Crew context.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import context as ctx
from kiro_crew import decision_cards_note as note
from kiro_crew import mate_worker, mcp_mate, members
from kiro_crew.context_assembly import turn
from kiro_crew.mcp_mate_tool_list import DECISION_CARDS_PREVIEW, SERVER_NAME

BOT = "ada"
BOT_CHAT = "dashboard:member-ada"
#: The agent a Bot on its own file chats on: never an agent named after the Bot.
CHAT = mate_worker.MATE_CONDUCTOR_AGENT
ASK_NOTE = "(The ask_question tool shows a dashboard card"


def _cfg(on: bool) -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(
            feature_previews={DECISION_CARDS_PREVIEW: True} if on else {},
            dynamic_dashboard_cards=False,
        ),
        agents={BOT: SimpleNamespace(kiro_agent=BOT)},
    )


@pytest.fixture
def reads(monkeypatch) -> list[str]:
    """The sessions whose binding was read; ``BOT_CHAT`` is Bot ``ada``'s own chat."""
    seen: list[str] = []

    def identity(key):
        seen.append(key)
        return {"slug": BOT, "name": BOT} if key == BOT_CHAT else None

    monkeypatch.setattr(members, "member_identity_for_session", identity)
    monkeypatch.setattr(mate_worker, "is_mate_owned_agent", lambda name: name == BOT)
    monkeypatch.setattr(ctx, "_agent_includes_crew_context", lambda agent: True)
    return seen


def _guidance(
    monkeypatch, *, on: bool, session_key: str = BOT_CHAT, agent: str = CHAT, minimal: bool = False
) -> str:
    monkeypatch.setattr(ctx.live, "snapshot", lambda: _cfg(on))
    return "".join(
        turn.interactive_guidance(
            interactive=True,
            session_key=session_key,
            agent=agent,
            minimal_context=minimal,
            producer_is_user_facing=True,
        )
    )


def test_a_bots_own_chat_carries_the_paragraph_once_after_the_ask_question_note(
    monkeypatch, reads
) -> None:
    text = _guidance(monkeypatch, on=True)
    assert text.count(note.GUIDANCE) == 1
    assert text.index(ASK_NOTE) < text.index(note.GUIDANCE)


def test_with_the_preview_off_the_guidance_is_unchanged_and_nothing_is_read(
    monkeypatch, reads
) -> None:
    off = _guidance(monkeypatch, on=False)
    assert "decision card" not in off.lower()
    assert reads == []
    # The same text a chat that is no Bot's gets on the same agent, which never carried
    # the paragraph (the agent decides other paragraphs, a conductor's grill offer).
    assert off == _guidance(monkeypatch, on=False, session_key="dashboard:chat-1")
    # And the same text as with the paragraph's owner returning nothing at all.
    monkeypatch.setattr(note, "note_for", lambda *a: "")
    assert off == _guidance(monkeypatch, on=True)


@pytest.mark.parametrize(
    ("session_key", "agent", "minimal"),
    [
        ("dashboard:chat-1", "kirocrew", False),  # not a Bot's chat
        (BOT_CHAT, "kirocrew", False),  # the Bot's chat switched to another agent
        (BOT_CHAT, BOT, False),  # an agent named after the Bot is not the one it chats on
        (BOT_CHAT, CHAT, True),  # a minimal-context run
        ("cron:nightly", CHAT, False),  # no dashboard tab
        ("slack:C1:1.2", CHAT, False),  # a channel thread
    ],
)
def test_no_other_turn_carries_the_paragraph(
    monkeypatch, reads, session_key, agent, minimal
) -> None:
    text = _guidance(monkeypatch, on=True, session_key=session_key, agent=agent, minimal=minimal)
    assert "decision card" not in text.lower()


def test_an_agent_that_opted_out_of_crew_context_gets_no_paragraph(monkeypatch, reads) -> None:
    monkeypatch.setattr(ctx, "_agent_includes_crew_context", lambda agent: False)
    assert note.GUIDANCE not in _guidance(monkeypatch, on=True)


def _label(backend: str) -> str:
    from kiro_crew.acp.types import PROVIDER_LABEL_BY_BACKEND

    return str(PROVIDER_LABEL_BY_BACKEND[backend])


def test_only_the_harness_that_defers_the_tools_is_told_how_to_load_them(
    monkeypatch, reads
) -> None:
    from kiro_crew.agent_sdk import backends as b

    monkeypatch.setattr(ctx.live, "snapshot", lambda: _cfg(True))
    claude = note.note_for(BOT_CHAT, CHAT, _cfg(True), _label(b.ACP_BACKEND_CLAUDE))
    kas = note.note_for(BOT_CHAT, CHAT, _cfg(True), _label(b.ACP_BACKEND_KAS))
    assert claude == note.GUIDANCE + note.CLAUDE_LOAD
    assert kas == note.GUIDANCE + note.KAS_LOAD
    # A harness that lists every tool directly is told nothing about loading.
    assert (
        note.note_for(BOT_CHAT, CHAT, _cfg(True), _label(b.ACP_BACKEND_OPENCODE)) == note.GUIDANCE
    )
    assert note.note_for(BOT_CHAT, CHAT, _cfg(True), None) == note.GUIDANCE
    # KAS keeps a tool direct for an agent whose job-tool row holds it: nothing to load.
    from kiro_crew.agent_sdk import tool_search

    row = tuple(f"{note.SERVER}::{t}" for t in note.TOOLS)
    monkeypatch.setattr(tool_search, "JOB_TOOLS", {**tool_search.JOB_TOOLS, CHAT: row})
    assert note.note_for(BOT_CHAT, CHAT, _cfg(True), _label(b.ACP_BACKEND_KAS)) == note.GUIDANCE
    # The provider label reaches the guidance from the turn.
    text = "".join(
        turn.interactive_guidance(
            interactive=True,
            session_key=BOT_CHAT,
            agent=CHAT,
            minimal_context=False,
            producer_is_user_facing=True,
            provider_type=_label(b.ACP_BACKEND_CLAUDE),
        )
    )
    assert note.CLAUDE_LOAD in text


def test_the_paragraph_names_the_real_tools_server_and_skill() -> None:
    assert note.SERVER == SERVER_NAME
    assert set(note.TOOLS) == set(mcp_mate._DECISION_CARD_TOOLS)
    for name in note.TOOLS:
        assert name in note.GUIDANCE
        assert f"mcp__{SERVER_NAME}__{name}" in note.CLAUDE_LOAD
    assert note.PREVIEW == DECISION_CARDS_PREVIEW
    # It names the [OPTIONS:] sentences it comes before by their own words.
    from kiro_crew.context_assembly import output_contract

    rules = "".join(v for v in vars(output_contract).values() if isinstance(v, str))
    assert "you MUST end your response with [OPTIONS:" in rules
    assert "in it, above any [OPTIONS:] line" in rules
    skill = (
        Path(turn.__file__).resolve().parents[1] / "builtin_skills" / "decision-cards" / "SKILL.md"
    )
    assert "name: decision-cards" in skill.read_text(encoding="utf-8")
    assert "key decision-cards" in note.GUIDANCE
