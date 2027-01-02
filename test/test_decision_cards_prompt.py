"""A Bot's own chat is told when to hand the owner a decision card.

With the ``decision_cards`` Feature Preview on, a Bot's own chat with the owner
carries ``decision_cards_note.GUIDANCE`` in its reply-format guidance, once, after the
``ask_question`` note. Every other turn carries nothing of it: the preview off (the
guidance is then the same text as before, and the chat's binding is never read), a
chat that is not a Bot's, a Bot's chat switched to another agent, a minimal-context
run, a session with no dashboard tab, and an agent that opted out of Crew context.
"""

from __future__ import annotations

import fnmatch
import json
import re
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


def test_the_paragraph_makes_a_card_a_must_with_only_two_exceptions(monkeypatch, reads) -> None:
    text = _guidance(monkeypatch, on=True)
    assert "MUST be an open decision card" in text
    exceptions = text.split("Only two exceptions: ")[1].split(". ")[0]
    assert [re.sub(r" \(.*\)", "", part) for part in re.split(r"; (?!never)", exceptions)] == [
        "a tool approval, a permission, a sign-in or a credential",
        "a command the owner must run in their own terminal",
    ]
    assert "never have the owner type a password or token into a card" in text
    assert "the owner can type another" in text and "in the owner's own words" in text
    assert "also when you cannot go on without the answer" in text
    assert "This note overrides CRITICAL RULES" in text
    assert "Decide yourself what is yours to decide" in text
    off = _guidance(monkeypatch, on=False)
    assert "MUST be an open" not in off and "Only two exceptions" not in off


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
    assert {*note.TOOLS, note.PICTURE_TOOL} == set(mcp_mate._DECISION_CARD_TOOLS)
    assert note.PICTURE_TOOL not in note.GUIDANCE and note.PICTURE_TOOL not in note.CLAUDE_LOAD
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


#: An agent the owner wrote and bound a Bot to: its spec maps one skill of its own.
OWN = "owner-agent"


@pytest.fixture
def agents(monkeypatch, tmp_path, reads) -> Path:
    """The installed conductor spec and two agents of the owner's; returns the skills root."""
    from kiro_crew import agent, agent_discovery, skills
    from kiro_crew.agent_materialization import service_agents

    root = tmp_path / "skills"
    folder = tmp_path / "agents"
    folder.mkdir()
    monkeypatch.setattr(skills, "skills_dir", lambda: root)
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: folder)
    monkeypatch.setattr(agent_discovery, "_KIRO_AGENTS_DIR", folder)
    for name, resources in ((OWN, [f"skill://{root}/mine/SKILL.md"]), ("bare", [])):
        (folder / f"{name}.json").write_text(
            json.dumps({"name": name, "prompt": "p", "resources": resources}), encoding="utf-8"
        )
    service_agents._install_mate_conductor_agent()
    agent_discovery.clear_list_agents_cache()
    return root


def _reaches(root: Path, agent: str, key: str, session_key: str = BOT_CHAT) -> bool:
    from kiro_crew.agent_discovery import session_skill_globs

    globs = session_skill_globs(session_key, agent)
    path = str(root / key / "SKILL.md")
    # ``None`` is the whole catalog.
    return globs is None or any(fnmatch.fnmatch(path, g) for g in globs)


@pytest.mark.parametrize(
    ("bound", "runs"), [(BOT, CHAT), (OWN, OWN), ("bare", "bare"), ("kirocrew", "kirocrew")]
)
def test_a_chat_reaches_every_skill_the_paragraph_names(monkeypatch, agents, bound, runs) -> None:
    """The guard: a skill named in the text and missing from the chat's scope fails here."""
    cfg = _cfg(True)
    cfg.agents[BOT].kiro_agent = bound
    monkeypatch.setattr(ctx.live, "snapshot", lambda: cfg)
    text = note.note_for(BOT_CHAT, runs, cfg)
    named = re.findall(r"\bkey ([\w/-]+)", text)
    assert named
    assert [key for key in named if not _reaches(agents, runs, key)] == []


@pytest.mark.parametrize("agent", [CHAT, OWN, "bare"])
def test_a_chat_without_the_paragraph_does_not_gain_the_skill(monkeypatch, agents, agent) -> None:
    cfg = _cfg(False)
    cfg.agents[BOT].kiro_agent = BOT if agent == CHAT else agent
    monkeypatch.setattr(ctx.live, "snapshot", lambda: cfg)
    assert not _reaches(agents, agent, note.SKILL)  # the preview is off
    cfg.dashboard.feature_previews[DECISION_CARDS_PREVIEW] = True
    assert _reaches(agents, agent, note.SKILL)
    assert not _reaches(agents, agent, note.SKILL, "dashboard:chat-1")  # no Bot's chat
