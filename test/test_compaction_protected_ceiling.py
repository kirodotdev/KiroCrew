"""The first turn after a compaction holds the protected ceiling session start holds.

Session start keeps its protected blocks (critical rules, tool names, the memory
index, the skills index, the preferences, the lessons) together under the
model-safe ceiling and trims the lessons first. The blocks a compaction re-sends
are held to the same ceiling, in the same order, through the same helper
(``store_admission.refit_lessons``); where the ceiling does not bind, the lessons
block is the full one.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from kiro_crew import context as ctx
from kiro_crew import resource_status
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import store_admission
from kiro_crew.context_assembly import turn as turn_mod
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.vector_memory import VectorMemoryStore

KEY = "dashboard:ceil-1"
QUERY = "check the zircon review before the upload"
#: A 200K-token window: its ceiling is 100,000 characters.
WINDOW = 200_000
CEILING_LOG = "Protected context exceeds model-safe ceiling"


@pytest.fixture(autouse=True)
def _quiet_host(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the host readings a built prompt can quote, so two builds compare equal."""
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_measured_available_gb", lambda: 32.0)
    _floor_monkeypatch.setattr(resource_status, "_read_load_per_cpu", lambda _cpu_count: 0.1)
    _floor_monkeypatch.setattr(resource_status, "_read_agent_slice_tasks", lambda: (-1, -1, -1))
    _floor_monkeypatch.setattr(resource_status, "_memory_limit_out_of_view", lambda: False)
    _floor_monkeypatch.setattr(resource_status, "read_memory_pressure_level", lambda: None)


def _words(serial: str, count: int) -> str:
    return " ".join(f"{serial}w{n}" for n in range(count))


@pytest.fixture
def builder(tmp_path: Path, opened, close_skills_loaders, monkeypatch) -> ContextBuilder:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    vectors = opened(VectorMemoryStore(db_path=tmp_path / "vec.db"))
    vectors.init()
    # Seventy standing rules of about 520 characters fill the 37,000-character rule tier.
    for i in range(70):
        vectors.write_lesson(
            f"rule{i}q " + _words(f"r{i}", 70),
            category=f"t{i % 7}",
            source="user_explicit",
            applies="always",
        )
    memory = MemoryStore(workspace=tmp_path / "ws", vector_store=vectors)
    memory.init()
    # A 65,000-character preferences document: with the full rule tier the
    # protected blocks pass the 100,000-character ceiling of a 200K window.
    lines = [f"- pref{i}q " + _words(f"p{i}", 22) for i in range(420)]
    memory.write_preferences("# User Preferences\n\n" + "\n".join(lines)[:65_000] + "\n")
    return ContextBuilder(
        memory=memory,
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "jl"),
    )


def _parts(builder: ContextBuilder, window: int | None) -> list[str]:
    return turn_mod.post_compaction_parts(
        builder,
        session_key=KEY,
        agent=None,
        project=None,
        mode="",
        is_cc=False,
        private_owner=False,
        blocks_reads=False,
        minimal_context=False,
        context_groups=None,
        workspace=None,
        memory_store=None,
        model_window=window,
        runtime_source="dashboard",
        steering_dirs=(),
        essentials="",
        provider_type=None,
        context_provider=None,
        native_launch_sources=(),
        query_text=QUERY,
    )


def _is_unprotected(part: str) -> bool:
    # Session start counts neither: the agent contract is built outside the session
    # context, and the reply style is added beside it.
    return part.startswith("[AGENT SYSTEM PROMPT]") or "response preferences]" in part[:80]


def _protected_chars(parts: list[str]) -> int:
    return sum(len(part) for part in parts if not _is_unprotected(part))


def _lessons_part(parts: list[str]) -> str:
    (found,) = [part for part in parts if "learned corrections]\n" in part[:80]]
    return found


def _ceiling_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if CEILING_LOG in r.getMessage()]


def test_the_protected_blocks_after_a_compaction_stay_under_the_ceiling(builder, caplog):
    ceiling = ctx._resolve_caps(WINDOW).protected_context
    full = _lessons_part(_parts(builder, None))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.context"):
        parts = _parts(builder, WINDOW)
    protected = _protected_chars(parts)
    lessons = _lessons_part(parts)
    assert ceiling == 100_000
    # The blocks before the lessons fit; the full rule tier does not fit beside them.
    assert protected - len(lessons) + len(full) > ceiling
    assert protected <= ceiling
    # The lessons fill the room the other blocks leave, whole entries first.
    assert protected > ceiling - 2_000
    assert len(lessons) < len(full)
    assert "omitted" in lessons
    assert len(_ceiling_logs(caplog)) == 1


def test_a_window_whose_ceiling_does_not_bind_gets_the_full_block(builder, caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.context"):
        parts = _parts(builder, None)
    rendered = store_admission.compaction_lessons_block(
        builder,
        private=False,
        blocks_reads=False,
        context_groups=None,
        workspace=None,
        memory_store=None,
        project=None,
        model_window=None,
        essentials="",
        query_text=QUERY,
        session_key=KEY,
    )
    assert _lessons_part(parts) == (
        "[REINJECTED AFTER COMPACTION — learned corrections]\n"
        + ctx._neutralize_structural_markers(rendered)
        + "\n[END REINJECTED]\n\n"
    )
    assert _ceiling_logs(caplog) == []


def test_the_pinned_block_still_reserves_its_room(builder, monkeypatch):
    ceiling = ctx._resolve_caps(WINDOW).protected_context
    unpinned = _lessons_part(_parts(builder, WINDOW))
    pinned = "[REINJECTED AFTER COMPACTION — pinned memory]\n" + "k" * 6_000 + "\n"
    monkeypatch.setattr(turn_mod, "pinned_memory_send", lambda **_kw: (pinned, frozenset()))
    parts = _parts(builder, WINDOW)
    assert pinned in parts
    assert _protected_chars(parts) <= ceiling
    # The 6,000 pinned characters come out of the lessons' room, not past the ceiling.
    assert len(unpinned) - len(_lessons_part(parts)) > 5_000


def test_the_ceiling_line_is_written_once_per_build(builder, caplog):
    with caplog.at_level(logging.WARNING, logger="kiro_crew.context"):
        _parts(builder, WINDOW)
        _parts(builder, WINDOW)
    logs = _ceiling_logs(caplog)
    assert len(logs) == 2
    assert all("ceiling=100000; trimming lessons first" in line for line in logs)
