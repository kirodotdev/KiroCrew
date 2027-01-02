"""A SKILL.md whose description is present but not text is not reported as missing.

The Agent Plugins list (``GET /api/agent-plugins``, the Kiro Powers tab) shows the
issue ``discover`` records for each skipped skill. A description YAML reads as a
number, a boolean, a date, a list or a mapping is there in the file, so the issue
must not say it is missing; an absent, empty or blank one still is.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from agent_plugins_helpers import install

from kiro_crew.agent_plugins.discovery import discover
from kiro_crew.agent_plugins.skills import MAX_DESCRIPTION_CHARS


def _install_skills(home: Path, skills: dict[str, str]) -> None:
    install(
        home, "demo", **{f"skills__{folder}__SKILL.md": text for folder, text in skills.items()}
    )


def _skill_issues(home: Path) -> dict[str, str]:
    (rec,) = discover(home).plugins
    assert rec.state == "off"
    return {i.entry: i.message for i in rec.issues if i.component == "skills"}


@pytest.mark.parametrize(
    "folder, value",
    [
        ("numeric", "2024"),
        ("floating", "1.5"),
        ("boolean", "yes"),
        ("dated", "2026-12-19"),
        ("listed", "\n  - one\n  - two"),
        ("mapped", "\n  en: hello"),
    ],
)
def test_a_description_that_is_not_text_is_not_called_missing(tmp_path, folder, value):
    _install_skills(tmp_path, {folder: f"---\nname: {folder}\ndescription: {value}\n---\nbody\n"})
    message = _skill_issues(tmp_path)[folder]
    assert message == "skill skipped: description must be a string"


@pytest.mark.parametrize(
    "folder, frontmatter",
    [
        ("absent", "name: absent\n"),
        ("empty", "name: empty\ndescription:\n"),
        ("tilde", "name: tilde\ndescription: ~\n"),
        ("blank", "name: blank\ndescription: '   '\n"),
    ],
)
def test_an_absent_or_blank_description_is_still_missing(tmp_path, folder, frontmatter):
    _install_skills(tmp_path, {folder: f"---\n{frontmatter}---\n"})
    assert _skill_issues(tmp_path)[folder] == "skill skipped: description is missing"


def test_a_text_description_still_loads_and_the_length_rule_still_holds(tmp_path):
    too_long = "x" * (MAX_DESCRIPTION_CHARS + 1)
    _install_skills(
        tmp_path,
        {
            "good": "---\nname: good\ndescription: Quoted '2024' is text\n---\n",
            "quoted": "---\nname: quoted\ndescription: '2024'\n---\n",
            "long": f"---\nname: long\ndescription: {too_long}\n---\n",
        },
    )
    (rec,) = discover(tmp_path).plugins
    assert [s.name for s in rec.skills] == ["good", "quoted"]
    assert [s.description for s in rec.skills] == ["Quoted '2024' is text", "2024"]
    assert _skill_issues(tmp_path) == {
        "long": "skill skipped: description is longer than 1024 characters"
    }
