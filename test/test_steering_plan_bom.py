"""A UTF-8 byte-order mark at the start of a project ``CLAUDE.md`` is not part of its
first line.

Windows editors and Windows PowerShell 5.1 write the mark. Read as text, it put U+FEFF
before a line-1 ``@AGENTS.md``, which the import pattern does not take as whitespace, so
``kiro_crew.steering_plan.claude_memory_imports_agents_md`` missed the import.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.steering_plan import _claude_imports, claude_memory_imports_agents_md

_BOM = b"\xef\xbb\xbf"


def _project(tmp_path: Path, memory: bytes) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (project / "CLAUDE.md").write_bytes(memory)
    return project


@pytest.mark.parametrize(
    "memory, expected",
    [
        pytest.param(_BOM + b"@AGENTS.md\nsome text\n", True, id="import-on-line-1"),
        pytest.param(_BOM + b"# Notes\n@AGENTS.md\n", True, id="import-on-line-2"),
        pytest.param(_BOM + b"```\n@AGENTS.md\n```\n", False, id="fence-on-line-1"),
        pytest.param(b"@AGENTS.md\n", True, id="no-mark"),
    ],
)
def test_a_leading_byte_order_mark_does_not_hide_the_first_line(tmp_path, memory, expected):
    project = _project(tmp_path, memory)
    assert claude_memory_imports_agents_md(str(project)) is expected


def test_the_import_scan_names_the_line_1_target_after_a_mark(tmp_path):
    project = _project(tmp_path, _BOM + b"@AGENTS.md\n")
    assert [p.name for p in _claude_imports([project / "CLAUDE.md"])] == ["AGENTS.md"]
