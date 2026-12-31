"""A Bot's member section says pinned memory is on only in a chat that may pin."""

from __future__ import annotations

from unittest.mock import patch

import member_essential_context_helpers
import pytest

from kiro_crew import crewmate_prompts, pinned_memory
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

# The shared fixtures, bound here by name so pytest registers them for this module.
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders
env = member_essential_context_helpers.env

BOT = "code-reviewer"
CAN_PIN = "dashboard:member-code-reviewer"
UNREADABLE = "dashboard:chat-unreadable"
#: Each key the real rule refuses: a Slack thread, a scheduled run, a turn an app woke.
CANNOT_PIN = ("slack:C0001:1700000000.000100", "cron:nightly", "dashboard:resp-w0123456789abcdef")
#: Every way a turn delivers the member section: a start, a resume, after a compaction.
LIFECYCLES = (
    (True, {}),
    (True, {"resumed": True}),
    (False, {"needs_reinjection": True}),
)
LINE = crewmate_prompts.text("conductor.pinned_memory_item").strip()


@pytest.fixture(autouse=True)
def _rule(_floor_monkeypatch):
    """The real rule, but for one chat that may pin and one whose record cannot be read."""
    real = pinned_memory.may_pin

    def may_pin(key: str) -> bool:
        if key == UNREADABLE:
            raise pinned_memory.Refused("binding_unknown")
        return key == CAN_PIN or real(key)

    _floor_monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)
    _floor_monkeypatch.setattr(pinned_memory, "may_pin", may_pin)


@pytest.fixture
def plain(tmp_path):
    """A builder and config whose Bot has no store of its own."""
    cfg = KiroCrewConfig()
    cfg.agents = {BOT: KiroCrewAgentConfig(kiro_agent="kirocrew")}
    with patch("kiro_crew.context.KiroCrewConfig.load", return_value=cfg):
        yield ContextBuilder(
            memory=MemoryStore(workspace=tmp_path / "global"),
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        )


@pytest.mark.parametrize("fresh, options", LIFECYCLES)
@pytest.mark.parametrize("key", [CAN_PIN, UNREADABLE, *CANNOT_PIN])
def test_a_bot_without_its_own_store(plain, key, fresh, options):
    message, _ = plain.build_message("hi", fresh, key, agent=BOT, member=BOT, **options)
    assert "[HOW YOU WORK" in message
    assert (LINE in message) is (key == CAN_PIN)


@pytest.mark.parametrize("fresh, options", [*LIFECYCLES, (False, {})])
@pytest.mark.parametrize("key", [CAN_PIN, UNREADABLE, *CANNOT_PIN])
def test_a_bot_with_its_own_store(env, key, fresh, options):
    message, _ = env.builder.build_message(
        "hi",
        fresh,
        key,
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
        **options,
    )
    assert "[HOW YOU WORK" in message
    assert (LINE in message) is (key == CAN_PIN)


@pytest.mark.parametrize("key", [CAN_PIN, CANNOT_PIN[0]])
def test_a_session_start_built_directly(env, key):
    section = env.builder.build_session_context(
        session_key=key, memory_store=env.store, member=env.member, project=str(env.project)
    )
    assert (LINE in section) is (key == CAN_PIN)


def test_only_the_sentence_differs_between_the_two_chats(plain):
    piece = crewmate_prompts.text("conductor.pinned_memory_item")
    told = plain._build_member_section(BOT, session_key=CAN_PIN)
    held = plain._build_member_section(BOT, session_key=CANNOT_PIN[0])
    assert told.replace(piece, "", 1) == held != told
    # A Soul or profile save names no chat and measures the largest section.
    assert plain._build_member_section(BOT) == told
