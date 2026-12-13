"""A slim resume with no compaction since the last full send re-sends no rules the history holds.

On a harness that reports its compactions, every compaction arms the persisted
mark (``session_compaction_mark``), so a resume without it still holds the owner's
preferences, the lessons and the steering resources. It keeps the resume note, the
critical rules, the member identity, the reply preferences and the folder steering
(a folder can gain a directory while the chat idles). A resume after a compaction,
a harness that does not report compaction, and a turn with no provider to ask keep
re-sending them, and so does a caller that never read the mark (a sub-agent or
workflow turn), since it cannot tell.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import agent_sdk, pinned_fs
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import LessonStore
from kiro_crew.members import write_member_rules
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.vector_memory import VectorMemoryStore

KEY = "dashboard:resume-1"
PREF_RULE = "PREF-RULE-7c2e: write dates as YYYY-MM-DD."
LESSON_RULE = "LESSON-RULE-4b9a squash before every push"
FOLDER_RULE = "FOLDER-RULE-1f3d"
MEMBER = "code-reviewer"
HELD_NOTE = "are still in the stored history and are not re-sent"

# What the history holds, by the text each block carries.
HELD = (PREF_RULE, LESSON_RULE)
# Folder steering refuses to walk by name where the platform cannot pin the walk,
# so it is sent nowhere there.
FOLDER_SENT = pinned_fs.supports_pinned_tree_walk()


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """Every test builds a ``ContextBuilder``: close its ``SkillsLoader``."""


@pytest.fixture(autouse=True)
def _admit_provider_double(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # Admit the provider doubles below, as the real provider classes are admitted.
    _floor_monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)


@pytest.fixture
def config() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.verbosity = "concise"
    cfg.agents = {MEMBER: KiroCrewAgentConfig(kiro_agent="kirocrew", description="Reviews")}
    with patch("kiro_crew.context.KiroCrewConfig.load", return_value=cfg):
        yield cfg


@pytest.fixture
def builder(tmp_path: Path, opened, config) -> ContextBuilder:
    vectors = opened(VectorMemoryStore(db_path=tmp_path / "vec.db"))
    vectors.init()
    vectors.write_lesson(LESSON_RULE, category="git", source="user_explicit", applies="always")
    memory = MemoryStore(workspace=tmp_path / "ws", vector_store=vectors)
    memory.init()
    memory.write_preferences(f"# User Preferences\n\n- {PREF_RULE}\n")
    return ContextBuilder(
        memory=memory,
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "jl"),
    )


@pytest.fixture
def folder(tmp_path: Path) -> str:
    root = tmp_path / "standards"
    root.mkdir()
    (root / "coding.md").write_text(f"# Coding\n{FOLDER_RULE}\n", encoding="utf-8")
    return str(root)


def _provider(reports: bool | None = None) -> SimpleNamespace:
    """A session provider; one that does not say has no ``reports_compaction``."""
    provider = SimpleNamespace(
        essential_delivery=None,
        member_dispatch_mounted=None,
        loads_project_memory=False,
        native_steering=False,
        session_head_started=False,
        session_head_held=False,
        served_model="",
        cwd="",
        native_context_documents={},
    )
    if reports is not None:
        provider.reports_compaction = reports
    return provider


def _build(builder, folder, provider, *, resumed=True, needs_reinjection=False, **kw) -> str:
    """One turn; ``needs_reinjection`` is the mark as the caller read it, ``None`` unread."""
    msg, _ = builder.build_message(
        "carry on with the zircon review",
        True,
        KEY,
        agent="kirocrew",
        resumed=resumed,
        needs_reinjection=needs_reinjection,
        runtime_source="dashboard",
        steering_dirs=(folder,),
        context_provider=provider,
        **kw,
    )
    return msg


def test_an_uncompacted_resume_re_sends_none_of_what_the_history_holds(builder, folder):
    msg = _build(builder, folder, _provider(reports=True))
    for text in HELD:
        assert text not in msg
    # The folder can gain a directory while the chat idles, so its steering goes again.
    assert (FOLDER_RULE in msg) is FOLDER_SENT
    assert "owner preferences]" not in msg
    assert "learned corrections" not in msg.lower()
    assert "[SESSION RESUMED" in msg and HELD_NOTE in msg
    assert "[CRITICAL RULES" in msg
    assert msg.count("## Reply style: Concise") == 1


def test_an_uncompacted_member_resume_keeps_the_current_member_identity(builder, folder):
    write_member_rules(MEMBER, member=MEMBER, text="Ask before deploying.")
    msg = _build(builder, folder, _provider(reports=True), member=MEMBER)
    assert "[Refreshed member identity" in msg
    assert "Ask before deploying." in msg
    assert PREF_RULE not in msg and LESSON_RULE not in msg


@pytest.mark.parametrize(
    "provider, needs_reinjection",
    [
        pytest.param(_provider(reports=True), True, id="after-a-compaction"),
        pytest.param(_provider(reports=True), None, id="caller-never-read-the-mark"),
        pytest.param(_provider(reports=False), False, id="harness-does-not-report"),
        pytest.param(_provider(), False, id="provider-does-not-say"),
        pytest.param(None, False, id="no-provider"),
    ],
)
def test_a_resume_that_may_have_lost_them_re_sends_them(
    builder, folder, provider, needs_reinjection
):
    msg = _build(builder, folder, provider, needs_reinjection=needs_reinjection)
    for text in HELD:
        assert text in msg
    assert (FOLDER_RULE in msg) is FOLDER_SENT
    assert "[SESSION RESUMED" in msg and HELD_NOTE not in msg
    assert "[CRITICAL RULES" in msg


@pytest.mark.parametrize("provider", [_provider(reports=True), None], ids=["reports", "none"])
def test_a_first_turn_of_a_fresh_session_sends_the_full_start(builder, folder, provider):
    msg = _build(builder, folder, provider, resumed=False)
    for text in HELD:
        assert text in msg
    assert (FOLDER_RULE in msg) is FOLDER_SENT
    assert "[SESSION RESUMED" not in msg


def test_a_minimal_resume_still_gets_none(builder, folder):
    msg = _build(builder, folder, _provider(reports=False), minimal_context=True)
    for text in (*HELD, FOLDER_RULE):
        assert text not in msg
