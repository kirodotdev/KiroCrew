"""A pytest ``addopts`` override that runs xdist re-states ``--dist loadgroup``.

AGENTS.md "Gate": a multi-test ``--override-ini`` MUST keep ``-n auto --dist
loadgroup --max-worker-restart=2``. The override REPLACES ``setup.cfg``'s whole
``addopts``, so one that turns xdist on but leaves out ``--dist loadgroup``
scatters ``@pytest.mark.xdist_group`` tests across workers.

This scans every command the repo ships for a person or CI to run: workflow and
shell lines (comments dropped) and the fenced code blocks of markdown files. A
command that overrides ``addopts`` and passes ``-n`` with a worker count above
zero must also carry ``--dist loadgroup`` and ``--max-worker-restart=2``.

shortcut: a serial ``-n0`` override passes, since one worker has no group race,
and so does an override built as a Python argv list; extend the scan if one of
those starts running xdist.
"""

from __future__ import annotations

import re
from pathlib import Path

import source_corpus

_OVERRIDE = re.compile(r"(?:--override-ini|-o)[ =]?[\"']?addopts=")
_XDIST_ON = re.compile(r"(?<![\w-])(?:-n|--numprocesses)[ =]?[\"']?(?:auto|logical|[1-9]\d*)\b")
_LOADGROUP = re.compile(r"--dist[ =]loadgroup\b")
_RESTART = re.compile(r"--max-worker-restart[ =]2\b")
_FENCE = re.compile(r"^\s*(```|~~~)")
_SHELL_SUFFIXES = (".sh", ".bash")


def _logical_lines(lines: list[str]) -> list[tuple[int, str]]:
    """Join ``\\``-continued lines into one; each keeps its first line number."""
    joined: list[tuple[int, str]] = []
    start = 0
    parts: list[str] = []
    for number, line in enumerate(lines, 1):
        if not parts:
            start = number
        stripped = line.rstrip()
        if stripped.endswith("\\"):
            parts.append(stripped[:-1])
            continue
        parts.append(stripped)
        joined.append((start, " ".join(parts)))
        parts = []
    if parts:
        joined.append((start, " ".join(parts)))
    return joined


def _command_lines(path: str, text: str) -> list[str]:
    """The lines of *text* that are commands, comments and prose left out."""
    lines = text.splitlines()
    if path.endswith(".md"):
        fenced: list[str] = []
        inside = False
        for line in lines:
            if _FENCE.match(line):
                inside = not inside
                fenced.append("")
                continue
            fenced.append(line if inside else "")
        lines = fenced
    return ["" if line.lstrip().startswith("#") else line for line in lines]


def offenders(path: str, text: str) -> list[str]:
    """``path:line: <reason>`` for each xdist override missing a required flag."""
    found = []
    for number, line in _logical_lines(_command_lines(path, text)):
        if "pytest" not in line or not _OVERRIDE.search(line) or not _XDIST_ON.search(line):
            continue
        missing = [
            flag
            for flag, pattern in (
                ("--dist loadgroup", _LOADGROUP),
                ("--max-worker-restart=2", _RESTART),
            )
            if not pattern.search(line)
        ]
        if missing:
            found.append(f"{path}:{number}: missing {', '.join(missing)}")
    return found


def _scanned_files() -> list[tuple[str, Path]]:
    root = source_corpus.repo_root()
    picked = []
    for path in source_corpus.repo_files():
        rel = path.relative_to(root).as_posix()
        workflow = rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml"))
        if workflow or rel.endswith(_SHELL_SUFFIXES + (".md",)) or path.name == "Makefile":
            picked.append((rel, path))
    return picked


def test_every_xdist_override_keeps_loadgroup() -> None:
    with source_corpus.untraced():
        found = []
        for rel, path in _scanned_files():
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            found += offenders(rel, text)
    assert found == [], (
        "An addopts override replaces setup.cfg's whole list; re-state "
        "`-n auto --dist loadgroup --max-worker-restart=2` (AGENTS.md Gate):\n" + "\n".join(found)
    )


def test_scanner_reads_commands_and_skips_prose() -> None:
    bad = 'pytest test/ --override-ini="addopts=-v -n auto"'
    good = 'pytest test/ --override-ini="addopts=-n auto --dist loadgroup --max-worker-restart=2"'
    assert offenders("ci.yml", f"run: {bad}\n") == [
        "ci.yml:1: missing --dist loadgroup, --max-worker-restart=2"
    ]
    assert offenders("ci.yml", "run: python -m pytest -o addopts= \\\n  -n 4 test/\n") == [
        "ci.yml:1: missing --dist loadgroup, --max-worker-restart=2"
    ]
    assert offenders("ci.yml", f"run: {good}\n") == []
    assert offenders("ci.yml", "run: pytest -o addopts= -n0 test/a.py\n") == []
    assert offenders("ci.yml", f"# {bad}\n") == []
    assert offenders("doc.md", f"{bad}\n") == []
    assert offenders("doc.md", f"```bash\n{bad}\n```\n") == [
        "doc.md:2: missing --dist loadgroup, --max-worker-restart=2"
    ]
