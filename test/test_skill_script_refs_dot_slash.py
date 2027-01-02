"""A ``./scripts/<name>`` citation of an unshipped script is marked like ``scripts/<name>``.

``./scripts/collect.py`` names the same file as ``scripts/collect.py``, the layout
every auto-skill ships its scripts under, so a generated body that cites a script
this way and does not ship it must carry the marker and list it as missing. A
path that only ends in ``scripts/<name>`` (``../scripts/x.py``, ``src/./scripts/x.py``,
a URL's ``?path=./scripts/x.py``) stays a project file and is left alone.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.skills_script_refs import marker_for, reconcile_script_references


@pytest.mark.parametrize(
    "line, name",
    [
        ("1. python3 ./scripts/collect_logs.py --since 1h", "collect_logs.py"),
        ("1. bash ./scripts/rotate.sh", "rotate.sh"),
        ("1. Run `./scripts/check_env.py` first", "check_env.py"),
        ("1. execute ./scripts/check_env.py", "check_env.py"),
        ("1. ./scripts/rotate.sh --dry-run", "rotate.sh"),
        ("1. Collect the logs (./scripts/collect_logs.py) first", "collect_logs.py"),
        ("1. Run **`./scripts/check_env.py`** first", "check_env.py"),
        ("1. Run *./scripts/check_env.py* first", "check_env.py"),
        ("1. Run __`./scripts/rotate.sh`__ now", "rotate.sh"),
    ],
)
def test_dot_slash_scripts_citation_is_marked(line, name):
    body, missing = reconcile_script_references(line, [])
    assert missing == [name]
    assert body == f"{line} {marker_for(name)}"


def test_dot_slash_scripts_citation_of_a_shipped_script_is_unchanged():
    body = "## Steps\n1. python3 ./scripts/collect_logs.py\n"
    assert reconcile_script_references(body, ["collect_logs.py"]) == (body, [])


@pytest.mark.parametrize(
    "line",
    [
        "1. python3 ../scripts/collect_logs.py",
        "1. see src/./scripts/collect_logs.py",
        "1. see src/scripts/foo.py",
        "1. see foo_./scripts/collect_logs.py",
        "1. see https://example.com/./scripts/collect_logs.py",
        "1. Open https://example.com/view?path=./scripts/collect_logs.py for the docs",
        "1. Open https://example.com/view?path=(./scripts/collect_logs.py) for the docs",
        '1. Open https://example.com/view?path="./scripts/collect_logs.py" for the docs',
        "1. See [the docs](https://example.com/view?path=[./scripts/collect_logs.py])",
        "1. See [the docs](/view?path=[./scripts/collect_logs.py])",
        "1. Open //example.com/view?path=(./scripts/collect_logs.py) for docs",
    ],
)
def test_a_longer_path_ending_in_scripts_is_left_alone(line):
    assert reconcile_script_references(line, []) == (line, [])


@pytest.mark.asyncio
async def test_auto_published_skill_marks_a_dot_slash_citation(tmp_path):
    conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    conv_log.init()
    mem = MemoryStore(workspace=tmp_path / "memory")
    mem.init()
    skills = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    consolidator = HistoryConsolidator(
        log=conv_log,
        memory=mem,
        skills_loader=skills,
        auto_skills_enabled=True,
        auto_min_tool_calls=2,
        approval_required=False,
        generate_scripts=True,
    )
    key = "dashboard:chat-dot-slash"
    for i in range(3):
        conv_log.append(key, "assistant", f"s{i}", tools=["fs_read"])
    new_skill = {
        "slug": "log-triage",
        "description": "triage the service logs",
        "triggers": "logs, triage",
        "procedure_md": "## Steps\n1. python3 ./scripts/collect_logs.py --since 1h\n2. Read the summary\n",
    }

    async def fake_llm(_p, *, memory_store: str = "", session_key: str = ""):
        return {"history_entry": "x", "new_skill": new_skill}

    with patch.object(consolidator, "_call_llm", side_effect=fake_llm):
        await consolidator._consolidate(key, include_history=True)

    skill_dir = tmp_path / "skills" / "auto" / "log-triage"
    live = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert not (skill_dir / "scripts").exists()
    assert (
        f"1. python3 ./scripts/collect_logs.py --since 1h {marker_for('collect_logs.py')}\n" in live
    )
