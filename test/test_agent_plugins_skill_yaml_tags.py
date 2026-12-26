"""A SKILL.md whose frontmatter holds a YAML tag PyYAML cannot build skips only that skill."""

from __future__ import annotations

import json

import pytest
from agent_plugins_helpers import MCP_SCHEMA, install, mcp, skill

from kiro_crew.acp import kas_skill_scope
from kiro_crew.agent_plugins import discover_plugins
from kiro_crew.agent_plugins.convert import convert_plugin
from kiro_crew.agent_plugins.skills import frontmatter_name

_PINNED = "created: 2026-13-01"
_SEXAGESIMAL = "span: 1" + ":00" * 180 + ".0"
_BAD_LINES = [
    pytest.param("enabled: !!bool maybe", id="bool-tag"),
    pytest.param('count: !!int ""', id="int-tag"),
    pytest.param('ratio: !!float ""', id="float-tag"),
    pytest.param("when: !!timestamp tomorrow", id="timestamp-tag"),
    pytest.param(_SEXAGESIMAL, id="base-60-float"),
]
_SERVER = mcp({"api": {"type": "streamable-http", "url": "https://example.test/mcp"}}, MCP_SCHEMA)


def _frontmatter(line: str) -> str:
    return f"---\nname: odd\ndescription: x\n{line}\n---\nBody.\n"


def _listed(home, line: str):
    install(
        home,
        "p",
        **{
            "skills__good__SKILL.md": skill("good"),
            "skills__odd__SKILL.md": _frontmatter(line),
            "mcp.json": _SERVER,
        },
    )
    records = discover_plugins(home)
    assert len(records) == 1, records
    rec = records[0]
    return (
        rec.state,
        rec.reason,
        [s.name for s in rec.skills],
        [s.name for s in rec.servers],
        [(i.component, i.entry, i.message, i.failed) for i in rec.issues],
    )


@pytest.mark.parametrize("line", _BAD_LINES)
def test_a_bad_tag_skips_only_that_skill(tmp_path, line):
    state, reason, skills, servers, issues = _listed(tmp_path, line)
    assert (state, reason) == ("off", None)
    assert skills == ["good"] and servers == ["api"]
    assert issues == [
        ("skills", "odd", "skill skipped: SKILL.md frontmatter is not valid YAML", False)
    ]


@pytest.mark.parametrize("line", _BAD_LINES)
def test_a_bad_tag_gives_the_listing_the_pinned_case_gives(tmp_path, line):
    assert _listed(tmp_path / "bad", line) == _listed(tmp_path / "pinned", _PINNED)


@pytest.mark.parametrize("line", _BAD_LINES)
def test_frontmatter_name_answers_as_for_the_pinned_case(line):
    assert frontmatter_name(_frontmatter(_PINNED)) is None
    assert frontmatter_name(_frontmatter(line)) is None


@pytest.mark.parametrize("line", _BAD_LINES)
def test_the_converter_keeps_the_folder_name_of_a_bad_tag_skill(tmp_path, line):
    src = tmp_path / "src"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "p"}), encoding="utf-8")
    skill_dir = src / ".claude" / "skills" / "odd"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(f"---\nname: x\n{line}\n---\n", encoding="utf-8")
    convert_plugin(src, tmp_path / "out")
    assert (tmp_path / "out" / "skills" / "odd" / "SKILL.md").is_file()


def test_the_pinned_value_error_case_is_unchanged(tmp_path):
    assert _listed(tmp_path, _PINNED) == (
        "off",
        None,
        ["good"],
        ["api"],
        [("skills", "odd", "skill skipped: SKILL.md frontmatter is not valid YAML", False)],
    )


@pytest.mark.parametrize("line", _BAD_LINES)
def test_the_kas_scope_reader_reads_a_bad_tag_as_the_pinned_case(line):
    pinned = kas_skill_scope._kas_reading(_frontmatter(_PINNED))
    assert pinned.front is None
    assert kas_skill_scope._kas_reading(_frontmatter(line)) == pinned
