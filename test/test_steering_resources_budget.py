"""The ``[Steering resources]`` load is bounded.

Claude Code, Codex, OpenCode and Pi get the project's steering from this load,
sent whole at session start and after every compaction. It keeps documents whole,
in load order, up to a document and a character budget, and names what it left out.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.agent_files import AGENT_FILENAME

# The budget the load promises: 64 documents and 65,000 characters.
STEERING_RESOURCES_MAX_DOCUMENTS = 64
STEERING_RESOURCES_MAX_CHARS = 65_000


@pytest.fixture
def steering_home(tmp_path, monkeypatch):
    """A home whose agents dir holds a ``kirocrew`` spec globbing ``steer/*.md``."""
    from kiro_crew.config import paths as config_paths

    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / AGENT_FILENAME).write_text(
        json.dumps({"name": "kirocrew", "resources": ["file://steer/*.md"]}), encoding="utf-8"
    )
    monkeypatch.setattr(config_paths, "_agents_dir_override", lambda: agents)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    steer = tmp_path / "steer"
    steer.mkdir()
    return steer


def _load() -> str:
    from kiro_crew.context import _load_steering_resources

    return _load_steering_resources()


def test_a_large_steering_tree_is_cut_to_the_character_budget(steering_home):
    for n in range(40):
        (steering_home / f"doc{n:02d}.md").write_text(
            f"RULE-{n:02d}\n" + "x" * 10_000, encoding="utf-8"
        )

    loaded = _load()

    assert len(loaded) < STEERING_RESOURCES_MAX_CHARS + 2_000
    # Whole documents in path order: the first ones are kept, the last ones are not.
    assert "RULE-00" in loaded
    assert "RULE-05" in loaded
    assert "RULE-39" not in loaded
    assert "[STEERING RESOURCES OMISSION: 34 steering document(s) were left out" in loaded
    assert "doc06.md" in loaded
    assert "and 24 more" in loaded


def test_a_too_large_document_is_left_out_whole_and_a_later_one_still_fits(steering_home):
    (steering_home / "a.md").write_text("FIRST-RULE", encoding="utf-8")
    (steering_home / "b.md").write_text(
        "HUGE-RULE" + "y" * STEERING_RESOURCES_MAX_CHARS, encoding="utf-8"
    )
    (steering_home / "c.md").write_text("LAST-RULE", encoding="utf-8")

    loaded = _load()

    assert "FIRST-RULE" in loaded
    assert "LAST-RULE" in loaded
    assert "HUGE-RULE" not in loaded
    assert "1 steering document(s) were left out" in loaded
    assert "b.md" in loaded


def test_documents_past_the_document_budget_are_left_out(steering_home):
    total = STEERING_RESOURCES_MAX_DOCUMENTS + 3
    for n in range(total):
        (steering_home / f"d{n:03d}.md").write_text(f"R{n:03d}", encoding="utf-8")

    loaded = _load()

    assert f"R{STEERING_RESOURCES_MAX_DOCUMENTS - 1:03d}" in loaded
    assert f"R{STEERING_RESOURCES_MAX_DOCUMENTS:03d}" not in loaded.split("[STEERING")[0]
    assert "3 steering document(s) were left out" in loaded


def test_the_omission_notice_fits_inside_the_character_budget(steering_home):
    (steering_home / "a.md").write_text("A" * (STEERING_RESOURCES_MAX_CHARS - 1), encoding="utf-8")
    (steering_home / "b.md").write_text("B", encoding="utf-8")
    (steering_home / "c.md").write_text("C" * 10, encoding="utf-8")

    loaded = _load()

    assert len(loaded) <= STEERING_RESOURCES_MAX_CHARS
    # a.md fit, but the notice did not fit beside it, so a.md is left out too.
    assert "AAAA" not in loaded
    assert loaded.startswith("B\nCCCCCCCCCC\n[STEERING RESOURCES OMISSION: 1 steering")
    assert "a.md" in loaded


def test_a_steering_set_within_budget_is_unchanged(steering_home):
    (steering_home / "a.md").write_text("ONE", encoding="utf-8")
    (steering_home / "b.md").write_text("TWO", encoding="utf-8")

    assert _load() == "ONE\nTWO"


def test_a_document_that_fits_beside_the_real_notice_is_kept(steering_home):
    (steering_home / "a.md").write_text("A" * 64_000, encoding="utf-8")
    (steering_home / "b.md").write_text("B" * 66_000, encoding="utf-8")

    loaded = _load()

    assert len(loaded) <= STEERING_RESOURCES_MAX_CHARS
    assert loaded.startswith("A" * 64_000 + "\n[STEERING RESOURCES OMISSION: 1 steering")


def test_a_later_document_is_kept_when_an_earlier_one_leaves_no_room_for_the_notice(
    steering_home,
):
    (steering_home / "a.md").write_text("A" * 64_900, encoding="utf-8")
    (steering_home / "b.md").write_text("B" * 64_000, encoding="utf-8")

    loaded = _load()

    assert len(loaded) <= STEERING_RESOURCES_MAX_CHARS
    assert loaded.startswith("B" * 64_000 + "\n[STEERING RESOURCES OMISSION: 1 steering")
    assert "a.md" in loaded


def test_a_long_left_out_path_does_not_drop_a_document_that_fits(steering_home):
    from kiro_crew.steering_budget import _omission_notice

    a = steering_home / "a.md"
    b = steering_home / ("b" * 200 + ".md")
    names_a = len(_omission_notice([str(a)], 1))
    names_b = len(_omission_notice([str(b)], 1))
    assert names_b > names_a
    # a.md fits alone but not beside any notice; b fits exactly beside the notice
    # naming a.md, but not beside the longer one naming itself.
    a.write_text("A" * (STEERING_RESOURCES_MAX_CHARS - 50), encoding="utf-8")
    b.write_text("B" * (STEERING_RESOURCES_MAX_CHARS - names_a - 1), encoding="utf-8")

    loaded = _load()

    assert len(loaded) <= STEERING_RESOURCES_MAX_CHARS
    assert loaded.startswith("BBBB")
    assert loaded.endswith(_omission_notice([str(a)], 1))


def test_the_budget_charges_the_text_as_the_prompt_renders_it(steering_home):
    from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE

    # Each check mark renders as "[x]", two characters more than it reads here.
    (steering_home / "a.md").write_text("\u2713" * 100 + "A" * 64_850, encoding="utf-8")

    loaded = _load()

    assert len(loaded.translate(_MULTIBYTE_TABLE)) <= STEERING_RESOURCES_MAX_CHARS
    assert loaded.startswith("[STEERING RESOURCES OMISSION: 1 steering")
