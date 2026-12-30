"""``load_yaml_file`` / ``load_yaml_text`` in `test/yaml_helpers.py`: one parse, a copy per call."""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from yaml_helpers import load_yaml_file, load_yaml_text

_REPO = Path(__file__).resolve().parents[1]


def test_a_checked_in_workflow_reads_as_safe_load_reads_it() -> None:
    path = _REPO / ".github" / "workflows" / "ci.yml"

    text = path.read_text(encoding="utf-8")

    assert load_yaml_file(path) == yaml.safe_load(text)


def test_an_edit_to_what_one_caller_got_does_not_reach_the_next() -> None:
    text = "jobs:\n  a:\n    steps: [x]\n"
    first = load_yaml_text(text)
    first["jobs"]["a"]["steps"].append("y")
    first["added"] = True

    assert load_yaml_text(text) == {"jobs": {"a": {"steps": ["x"]}}}


def test_a_changed_file_is_parsed_again(tmp_path: Path) -> None:
    path = tmp_path / "w.yml"
    path.write_text("a: 1\n", encoding="utf-8")
    assert load_yaml_file(path) == {"a": 1}

    path.write_text("a: 2\n", encoding="utf-8")

    assert load_yaml_file(path) == {"a": 2}


def test_an_anchor_shared_in_the_document_stays_shared_in_the_copy() -> None:
    doc = load_yaml_text("base: &b {k: 1}\nother: *b\n")

    assert doc["base"] is doc["other"]


# One line that parses a file's UTF-8 text with yaml.safe_load: the parse
# load_yaml_file does once per text.
_FILE_PARSE = re.compile(
    r"(?<![\w.])yaml\.safe_load\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*"
    r"\.read_text\((?:encoding=)?[\"']utf-8[\"']\)"
)


def test_test_code_reads_yaml_files_through_the_cached_helper() -> None:
    offenders = []
    for path in sorted((_REPO / "test").rglob("*.py")):
        if path.name == "yaml_helpers.py" or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "safe_load(" not in text:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _FILE_PARSE.search(line):
                offenders.append(f"{path.relative_to(_REPO).as_posix()}:{lineno}")

    assert not offenders, (
        "read a YAML file with load_yaml_file(path) from test/yaml_helpers.py "
        f"(one parse per worker, a copy per call): {offenders}"
    )
