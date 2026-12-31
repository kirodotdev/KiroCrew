"""A resumed session start holds the protected ceiling session start holds.

A session resumed from its stored history re-sends the owner's preferences and the
learned lessons, because a compacted history may have lost them. The message also
carries the critical rules, the minimal session context and the steering resources.
All of them stay together under the model-safe ceiling, with the lessons trimmed
first, through the same helper session start uses (``store_admission.refit_lessons``);
where the ceiling does not bind, the message is the one built without it.
"""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path

import pytest

from kiro_crew import context as ctx
from kiro_crew import resource_status
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.context_assembly import store_admission
from kiro_crew.context_assembly import turn as turn_mod
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.vector_memory import VectorMemoryStore

KEY = "dashboard:resume-ceil-1"
QUERY = "check the zircon review before the upload"
#: A 200K-token window: its ceiling is 100,000 characters.
WINDOW = 200_000
CEILING_LOG = "Protected context exceeds model-safe ceiling"
PREFS_LABEL = "owner preferences]\n"
LESSONS_LABEL = "learned corrections]\n"
STEERING_LABEL = "steering resources]\n"
END = "[END REINJECTED]\n\n"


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
def make_builder(tmp_path: Path, opened, close_skills_loaders, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    def _make(doc_chars: int) -> ContextBuilder:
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
        lines = [f"- pref{i}q " + _words(f"p{i}", 22) for i in range(420)]
        memory.write_preferences("# User Preferences\n\n" + "\n".join(lines)[:doc_chars] + "\n")
        return ContextBuilder(
            memory=memory,
            skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
            lessons=LessonStore(base_dir=tmp_path / "jl"),
        )

    return _make


def _resume(builder: ContextBuilder, window: int | None = WINDOW, **options) -> str:
    message, _ = builder.build_message(
        QUERY,
        True,
        KEY,
        resumed=True,
        agent=None,
        user_text_range=(0, len(QUERY)),
        interactive=True,
        runtime_source="dashboard",
        model_window=window,
        **options,
    )
    return message


def _block(message: str, label: str) -> str:
    """The re-sent block carrying *label*, whole, frame and end line included."""
    head = message.index(label)
    start = message.rindex("[REINJECTED", 0, head)
    return message[start : message.index(END, head) + len(END)]


def _has(message: str, label: str) -> bool:
    return label in message


@pytest.fixture
def held_seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The text the resume hands to ``lessons_parts`` as the protected text its message carries."""
    seen: list[str] = []
    real = turn_mod.lessons_parts

    def _spy(builder, **kwargs):
        seen.append(kwargs.get("held", ""))
        return real(builder, **kwargs)

    monkeypatch.setattr(turn_mod, "lessons_parts", _spy)
    return seen


def _ceiling_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if CEILING_LOG in r.getMessage()]


def _full_lessons(builder: ContextBuilder) -> str:
    """The lessons block at its full budget, as the message carries it with no ceiling."""
    return _block(_resume(builder, None), LESSONS_LABEL)


def test_the_resumes_protected_blocks_stay_under_the_ceiling(make_builder, held_seen, caplog):
    builder = make_builder(65_000)
    ceiling = ctx._resolve_caps(WINDOW).protected_context
    full_message = _resume(builder, None)
    full = _block(full_message, LESSONS_LABEL)
    prefs_whole = _block(full_message, PREFS_LABEL)
    held_seen.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.context"):
        message = _resume(builder, WINDOW)
    prefs = _block(message, PREFS_LABEL)
    lessons = _block(message, LESSONS_LABEL)
    (held,) = held_seen
    assert ceiling == 100_000
    # The lessons shrink to the room the preferences and the rules leave; the preferences stay whole.
    assert len(lessons) < len(full)
    assert "omitted" in lessons
    assert prefs == prefs_whole
    assert len(_ceiling_logs(caplog)) == 1
    assert "[CRITICAL RULES" in held
    assert len(held) + len(prefs) + len(full) > ceiling
    assert len(held) + len(prefs) + len(lessons) <= ceiling


def test_the_room_left_for_the_lessons_counts_the_text_as_it_is_sent():
    """The message spells an em dash ``--``, so a part with one is sent longer than it is."""
    blocks = _budgets.ContextParts()
    blocks.append_required("p" * 40 + "\u2014" * 10)
    blocks.append_required("\u2014" * 5 + "l" * 100)
    rooms: list[int] = []

    def _render(room: int) -> str:
        rooms.append(room)
        return ("\u2014" * 5 + "l" * 100)[:room]

    caps = dataclasses.replace(ctx._resolve_caps(WINDOW), protected_context=120)
    counted = store_admission.refit_lessons(
        blocks, essentials="", caps=caps, renderer=_render, part_index=1
    )
    assert rooms == [120 - 60 - 5]
    assert len("".join(blocks.parts).translate(ctx._MULTIBYTE_TABLE)) == 120
    assert counted == len("".join(blocks.parts))


def test_the_resumes_own_blocks_count_against_the_ceiling(make_builder, held_seen):
    ceiling = ctx._resolve_caps(WINDOW).protected_context
    probe = make_builder(10_000)
    full = _full_lessons(probe)
    # Preferences sized so the re-sent blocks alone fit with 3,000 characters to spare.
    builder = make_builder(ceiling - len(full) - 3_000 - 400)
    held_seen.clear()
    message = _resume(builder, WINDOW)
    prefs = _block(message, PREFS_LABEL)
    lessons = _block(message, LESSONS_LABEL)
    (held,) = held_seen
    # The rules and the minimal session context tip the sum over, so the lessons shrink.
    assert len(lessons) < len(full)
    assert len(prefs) + len(full) < ceiling
    assert len(prefs) + len(full) + len(held) > ceiling
    assert len(held) + len(prefs) + len(lessons) <= ceiling


def test_a_steering_resource_counts_and_still_follows_the_lessons(
    make_builder, held_seen, monkeypatch
):
    builder = make_builder(65_000)
    resource = (
        turn_mod._STEERING_RESOURCES_FRAME
        + "resource steering text. " * 220
        + "\n[END REINJECTED]\n\n"
    )
    folder = "[FOLDER STEERING -- sample]\n" + "folder steering text. " * 220 + "\n"
    monkeypatch.setattr(turn_mod, "steering_parts", lambda **_kw: [])
    plain = len(_block(_resume(builder, WINDOW), LESSONS_LABEL))
    monkeypatch.setattr(turn_mod, "steering_parts", lambda **_kw: [resource, folder])
    held_seen.clear()
    message = _resume(builder, WINDOW)
    lessons = _block(message, LESSONS_LABEL)
    (held,) = held_seen
    assert resource in held
    # The folder steering is not counted, as at session start.
    assert folder not in held
    # The resource's characters come out of the lessons' room; whole rules go, so
    # not to the character.
    assert plain - len(lessons) > len(resource) // 2
    # The message keeps its order: preferences, lessons, steering resources, folder steering.
    order = [message.index(part) for part in (PREFS_LABEL, LESSONS_LABEL, STEERING_LABEL)]
    assert order == sorted(order)
    assert message.index(LESSONS_LABEL) < message.index(folder)


def test_under_the_ceiling_the_message_is_the_one_built_without_it(make_builder, caplog):
    builder = make_builder(20_000)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.context"):
        message = _resume(builder, WINDOW)
    assert _ceiling_logs(caplog) == []
    unbounded = _resume(builder, None)
    assert _block(message, LESSONS_LABEL) == _block(unbounded, LESSONS_LABEL)
    assert _block(message, PREFS_LABEL) == _block(unbounded, PREFS_LABEL)
    assert "omitted" not in _block(message, LESSONS_LABEL)


def test_a_minimal_resume_re_sends_no_lessons(make_builder, monkeypatch):
    builder = make_builder(65_000)

    def _never(*_args, **_kwargs):
        raise AssertionError("a minimal resume re-sends no lessons")

    monkeypatch.setattr(turn_mod, "lessons_parts", _never)
    message = _resume(builder, WINDOW, minimal_context=True)
    assert not _has(message, LESSONS_LABEL)
    assert not _has(message, PREFS_LABEL)


def test_a_re_injecting_resume_takes_the_post_compaction_path(make_builder, monkeypatch):
    builder = make_builder(65_000)

    def _never(*_args, **_kwargs):
        raise AssertionError("a re-injecting resume takes the post-compaction parts")

    monkeypatch.setattr(turn_mod, "lessons_parts", _never)
    message = _resume(builder, WINDOW, needs_reinjection=True)
    assert _has(message, PREFS_LABEL)
    assert _has(message, LESSONS_LABEL)
