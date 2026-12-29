"""A fenced block in a project ``CLAUDE.md`` closes only on a matching fence line.

An ``@AGENTS.md`` line inside a code block is example text, so Claude Code does not
import it and Crew must not read it as an import
(``kiro_crew.steering_plan.claude_memory_imports_agents_md``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.steering_plan import claude_memory_imports_agents_md


def _imports_agents_md(tmp_path: Path, memory: str) -> bool:
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (project / "CLAUDE.md").write_text(memory, encoding="utf-8")
    return claude_memory_imports_agents_md(str(project))


@pytest.mark.parametrize(
    "memory",
    [
        pytest.param("````md\n```\n@AGENTS.md\n```\n````\n", id="four-fence-holding-three"),
        pytest.param("```\n```python\n@AGENTS.md\n```\n", id="info-line-inside-fence"),
        pytest.param("~~~\n~~~python\n@AGENTS.md\n~~~\n", id="info-line-inside-tilde-fence"),
    ],
)
def test_a_line_that_does_not_close_the_fence_keeps_its_import_inside_the_block(tmp_path, memory):
    assert _imports_agents_md(tmp_path, memory) is False


@pytest.mark.parametrize(
    "memory, expected",
    [
        pytest.param("@AGENTS.md\n", True, id="plain"),
        pytest.param("```\nx\n```\n@AGENTS.md\n", True, id="after-a-closed-fence"),
        pytest.param("```\nx\n```  \n@AGENTS.md\n", True, id="closer-with-trailing-spaces"),
        pytest.param("````md\n```\nx\n```\n````\n@AGENTS.md\n", True, id="after-a-four-fence"),
        pytest.param("```\nx\n`````\n@AGENTS.md\n", True, id="after-a-longer-closer"),
        pytest.param("```\n@AGENTS.md\n```\n", False, id="inside-a-fence"),
        pytest.param("~~~\n@AGENTS.md\n~~~\n", False, id="inside-a-tilde-fence"),
        pytest.param("~~~\n```\n@AGENTS.md\n```\n~~~\n", False, id="tilde-fence-holding-backticks"),
        pytest.param("```\n@AGENTS.md\n`````\n", False, id="fence-closed-by-a-longer-run"),
        pytest.param("```\n@AGENTS.md\n", False, id="unclosed-fence"),
        pytest.param("`@AGENTS.md`\n", False, id="inline-code-span"),
        pytest.param(
            "- step\n    ```\n    @AGENTS.md\n    ```\n", False, id="indented-fence-in-a-list-item"
        ),
    ],
)
def test_the_other_fence_and_import_readings_are_unchanged(tmp_path, memory, expected):
    assert _imports_agents_md(tmp_path, memory) is expected


def test_a_backtick_line_whose_info_string_holds_a_backtick_opens_no_fence(tmp_path):
    # The shared fence machine's Markdown rule: a backtick fence's info string holds
    # no backtick, so this line is text and the import after it counts.
    assert _imports_agents_md(tmp_path, "``` `x`\n@AGENTS.md\n") is True
