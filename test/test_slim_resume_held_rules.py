"""A resume with no compaction since the last full send re-sends no lessons.

The owner's preferences, the learned lessons and the steering leave a native
conversation only through a compaction. On a harness that reports its compactions,
each one arms ``needs_reinjection`` (in memory, and in the session map across a
restart), so a resume with it unset holds them already: it re-sends the critical
rules, the member section and the response preferences, and nothing else. A
resume after a compaction re-sends them all, and so does a resume on a harness
Crew cannot see compact, or with no provider to ask.

A minimal turn (a group's, a channel guest's, a job's) resumes the same way. Its
history holds the agent prompt its start sent, so that comes again only where a
compaction took it or may have, or where only a message can bring an edit of it.
None of the owner's context ever does.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew import agent_sdk
from kiro_crew import context as context_mod
from kiro_crew import pinned_fs
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.agent import kiro_agents_dir_path
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly.tool_names import tool_names_block
from kiro_crew.essential_delivery import EssentialDelivery
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.session import SessionManager
from kiro_crew.session_head import CURRENT_PROMPT_NOTE
from kiro_crew.skills import SkillsLoader

LESSON = "always end replies with the word ZEBRAFINCH"
PREFERENCE = "Owner rule: sign every reply PELICANWORD."
FOLDER_RULE = "Folder rule: say OSPREYMARK first."
BOT_LESSON = "Bot lesson: answer HERONCALL."

# The shared member fixture, bound here by name so pytest registers it for this module.
env = member_essential_context_helpers.env

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """Every test builds a ``ContextBuilder``: close its ``SkillsLoader``."""


@pytest.fixture(autouse=True)
def _admit_doubles(_floor_monkeypatch):
    """Admit the provider doubles below, as the real provider classes are admitted."""
    _floor_monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)


@pytest.fixture
def concise(cfg, monkeypatch):
    monkeypatch.setattr(cfg.dashboard, "verbosity", "concise")
    monkeypatch.setattr(context_mod.KiroCrewConfig, "load", lambda *a, **k: cfg)
    return cfg


def _provider(reports_compaction: object) -> SimpleNamespace:
    """A resumed KAS session; *reports_compaction* is what it says of its compactions."""
    return SimpleNamespace(
        reports_compaction=reports_compaction,
        session_head_started=False,
        session_head_held=False,
        essential_delivery=EssentialDelivery(),
        context_provider_type=PROVIDER_LABEL_KAS,
        context_incarnation=1,
        cwd="",
        native_context_documents={},
        native_steering=True,
        member_dispatch_mounted=None,
        loads_project_memory=False,
        served_model="",
    )


def _builder(tmp_path: Path) -> ContextBuilder:
    lessons = LessonStore(base_dir=tmp_path)
    lessons.save(Lesson(ts="2026-01-01T00:00:00Z", rule=LESSON, category="knowledge"))
    memory = MemoryStore(workspace=tmp_path / "ws")
    memory.write_preferences(f"# User Preferences\n\n- {PREFERENCE}\n")
    return ContextBuilder(
        memory=memory,
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=lessons,
    )


def _steering(tmp_path: Path) -> tuple[str, ...]:
    if not pinned_fs.supports_pinned_tree_walk():
        return ()
    steer = tmp_path / "folder-steer"
    steer.mkdir()
    (steer / "rules.md").write_text(FOLDER_RULE + "\n")
    return (str(steer),)


def _resume(
    tmp_path: Path,
    agent: str,
    provider,
    *,
    needs_reinjection: bool | None = False,
    minimal_context: bool = False,
    prompt_agent: str | None = None,
) -> str:
    msg, _ = _builder(tmp_path).build_message(
        "carry on",
        is_new_session=True,
        resumed=True,
        needs_reinjection=needs_reinjection,
        session_key="dashboard:s1",
        agent=agent,
        prompt_agent=prompt_agent,
        runtime_source="dashboard",
        steering_dirs=_steering(tmp_path),
        context_provider=provider,
        minimal_context=minimal_context,
    )
    return msg


def _held(msg: str, steering: bool) -> list[bool]:
    return [LESSON in msg, PREFERENCE in msg] + ([FOLDER_RULE in msg] if steering else [])


AGENTS = ["kirocrew", "kirocrew-conductor"]


@pytest.mark.parametrize("agent", AGENTS)
def test_a_resume_with_no_compaction_sends_no_second_copy(tmp_path, concise, agent):
    msg = _resume(tmp_path, agent, _provider(True))
    assert "[SESSION RESUMED" in msg
    assert not any(_held(msg, pinned_fs.supports_pinned_tree_walk()))
    assert "[REINJECTED AFTER COMPACTION" not in msg
    # What the resume still carries.
    assert "[CRITICAL RULES" in msg
    assert msg.count("## Reply style: Concise") == 1
    # The note says the rules are still there, not that they follow.
    note = msg[msg.index("[SESSION RESUMED") :]
    note = note[: note.index("]\n")]
    assert "still in the stored history" in note
    assert "re-sent after them" not in note


@pytest.mark.parametrize("agent", AGENTS)
def test_a_resume_after_a_compaction_sends_them_all(tmp_path, concise, agent):
    msg = _resume(tmp_path, agent, _provider(True), needs_reinjection=True)
    assert all(_held(msg, pinned_fs.supports_pinned_tree_walk()))
    assert "[CRITICAL RULES" in msg
    assert msg.count("## Reply style: Concise") == 1


@pytest.mark.asyncio
async def test_the_persisted_mark_after_a_restart_sends_them_all(tmp_path, concise):
    """The mark a compaction left survives the session record; the resume reads it."""
    mgr = SessionManager(concise, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        mgr.mark_needs_reinjection("thread1")
        # What a restart leaves on the resumed record: no in-memory mark.
        mgr._sessions["thread1"].needs_context_reinjection = False
        mgr._sessions["thread1"].compaction_mark_taken = False
        needs = mgr.consume_needs_reinjection("thread1")
    finally:
        await mgr.close_all()
    assert needs is True
    msg = _resume(tmp_path, "kirocrew-conductor", _provider(True), needs_reinjection=needs)
    assert all(_held(msg, pinned_fs.supports_pinned_tree_walk()))


@pytest.mark.parametrize(
    ("reports", "needs_reinjection"),
    [(None, False), (False, False), ("yes", False), (True, None)],
    ids=["no-provider", "does-not-report", "truthy-not-true", "mark-not-read"],
)
@pytest.mark.parametrize("agent", AGENTS)
def test_a_resume_that_cannot_know_re_sends_them(
    tmp_path, concise, agent, reports, needs_reinjection
):
    """No provider, one that does not say it reports compaction, or a caller that
    never read the re-injection mark: nothing proves the history holds them."""
    provider = None if reports is None else _provider(reports)
    msg = _resume(tmp_path, agent, provider, needs_reinjection=needs_reinjection)
    assert all(_held(msg, pinned_fs.supports_pinned_tree_walk()))
    assert "re-sent after them" in msg


def _assert_minimal(msg: str) -> None:
    """A resumed minimal turn carries nothing its start did not, and its note promises none."""
    assert "[CRITICAL RULES" not in msg
    assert not any(_held(msg, pinned_fs.supports_pinned_tree_walk()))
    note = msg[msg.index("[SESSION RESUMED") :]
    assert note[: note.index("]\n")].endswith("The date and identity follow.")
    assert "[CURRENT DATE]" in msg and "[CURRENT AGENT]" in msg


@pytest.mark.parametrize("agent", AGENTS)
def test_a_minimal_resume_sends_no_second_agent_prompt(tmp_path, concise, agent):
    msg = _resume(tmp_path, agent, _provider(True), minimal_context=True)
    assert "[AGENT SYSTEM PROMPT]" not in msg
    _assert_minimal(msg)


@pytest.mark.parametrize(
    ("reports", "needs_reinjection"),
    [(True, True), (True, None), (False, False), (None, False)],
    ids=["compacted", "mark-unread", "silent", "no-provider"],
)
@pytest.mark.parametrize("agent", AGENTS)
def test_a_minimal_resume_that_may_have_lost_the_agent_prompt_sends_it_once(
    tmp_path, concise, agent, reports, needs_reinjection
):
    provider = None if reports is None else _provider(reports)
    msg = _resume(
        tmp_path, agent, provider, needs_reinjection=needs_reinjection, minimal_context=True
    )
    # With its line end: the default prompt names the marker in a sentence.
    assert msg.count("[AGENT SYSTEM PROMPT]\n") == 1
    _assert_minimal(msg)


@pytest.mark.parametrize("own", [True, False], ids=["the-owners-agent", "the-guest-agent"])
def test_a_guests_resume_carries_the_owners_prompt_as_it_is_now(tmp_path, concise, own):
    """A guest's session runs the tool-less agent, so the engine never learns the owner's
    one, and only the message brings an edit of its prompt (opening hours, prices)."""
    spec = kiro_agents_dir_path() / "shop-helper.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(json.dumps({"name": "shop-helper", "prompt": "Open on Sunday from 12:05."}))
    msg = _resume(
        tmp_path,
        "kirocrew-guest",
        _provider(True),
        minimal_context=True,
        prompt_agent="shop-helper" if own else "kirocrew-guest",
    )
    assert ("[AGENT SYSTEM PROMPT]\nOpen on Sunday from 12:05." in msg) is own
    assert msg.count("[AGENT SYSTEM PROMPT]\n") == int(own)
    # The history holds the text from before the edit.
    assert (CURRENT_PROMPT_NOTE in msg) is own
    _assert_minimal(msg)


@pytest.mark.parametrize("minimal_context", [True, False], ids=["minimal", "ordinary"])
@pytest.mark.parametrize("agent", AGENTS)
def test_a_compacted_resume_sends_the_tool_name_rule_once(
    tmp_path, concise, agent, minimal_context
):
    msg = _resume(
        tmp_path,
        agent,
        _provider(True),
        needs_reinjection=True,
        minimal_context=minimal_context,
    )
    rule = tool_names_block(PROVIDER_LABEL_KAS, agent)
    assert rule and msg.count(rule) == 1


def _bot_resume(env, monkeypatch, provider, *, needs_reinjection: bool | None = False) -> str:
    tier = context_mod._vector_stores[env.store]
    monkeypatch.setattr(tier, "get_lessons_context", lambda **kwargs: BOT_LESSON)
    msg, _ = env.builder.build_message(
        "Continue",
        True,
        "dashboard:member-writer",
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
        resumed=True,
        needs_reinjection=needs_reinjection,
        context_provider=provider,
    )
    return msg


@pytest.mark.parametrize(
    ("reports", "needs_reinjection", "re_sent"),
    [
        (True, False, False),
        (True, True, True),
        (True, None, True),
        (False, False, True),
        (None, False, True),
    ],
    ids=["no-compaction", "compacted", "mark-not-read", "does-not-report", "no-provider"],
)
def test_a_bot_resume_keeps_its_identity_and_re_sends_lessons_only_when_owed(
    env, monkeypatch, reports, needs_reinjection, re_sent
):
    provider = None if reports is None else _provider(reports)
    msg = _bot_resume(env, monkeypatch, provider, needs_reinjection=needs_reinjection)
    assert "[SESSION RESUMED" in msg
    assert (BOT_LESSON in msg) is re_sent
    # The member's own rules and essentials ride every resume.
    assert "Do not publish drafts." in msg
    assert "Preference anchor" in msg
