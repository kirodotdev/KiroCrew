"""Guard: a skill that shipped text names is one the package bundles.

AGENTS.md, "LLM-facing capabilities": a skill any shipped feature, tool or doc
references MUST live in a tree the package bundles and installs --
``src/kiro_crew/builtin_skills/``, or ``src/kiro_crew/deploy/skills/`` for the
deploy skills. A name that resolves to neither sends the agent looking for a
skill no install has.

A reference is a backticked name followed by the word ``skill`` or ``skills``:
"load the `dashboard` skill", or a list such as "the `web-browse`, `web-verify`,
or `browser-auth` skill". A skill under ``apps/builtins/<app>/skills/`` ships
with its app, so only text inside that same app may name it. Shipped text is
every text file under ``src/kiro_crew/`` (minus ``tests_fixtures/``) and under
``website/src/`` (minus its tests and mocks).

shortcut: prose that names a skill without backticks ("the living-ui skill") is
not read, because "the per-session skill" has the same shape; extend the pattern
when such a reference goes missing.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest
from source_corpus import repo_root

#: One worker owns the whole-tree scan.
pytestmark = pytest.mark.xdist_group(name="tree_scan_referenced_skills_bundled")

_ROOT = repo_root()
_PKG = _ROOT / "src" / "kiro_crew"
_BUNDLED_TREES = (_PKG / "builtin_skills", _PKG / "deploy" / "skills")
_APPS = _PKG / "apps" / "builtins"
_SUFFIXES = frozenset({".md", ".py", ".ts", ".tsx", ".json", ".txt", ".yaml", ".yml"})

_NAME = r"`([a-z0-9][a-z0-9/_-]*)`"
#: Whitespace, which may wrap onto a ``//``, ``#`` or ``*`` comment line.
_GAP = r"\s+(?:(?://|#|\*)\s+)?"
_SEP = rf"(?:\s*,(?:{_GAP}(?:or|and))?{_GAP}|{_GAP}(?:or|and){_GAP})"
_TAIL = re.compile(rf"`{_GAP}skills?\b")
_REFERENCE = re.compile(rf"((?:{_NAME}{_SEP})*{_NAME}){_GAP}skills?\Z")
_ONE_NAME = re.compile(_NAME)
#: How far back from "` skill" a list of names may start.
_WINDOW = 400

#: (path relative to the repo, name) -> why that backticked word is not a skill.
ALLOWED: dict[tuple[str, str], str] = {
    ("src/kiro_crew/docs/agent-spec-fields.md", "resources"): (
        "the spec's `resources` field: 'your `resources` skill selection'"
    ),
}

#: References that predate this guard and break the rule. Only shrinks.
_PREDATES: dict[tuple[str, str], str] = {
    ("src/kiro_crew/builtin_skills/web-verify/SKILL.md", "pod-e2e"): (
        "ships with the Dev Fleet app, which an operator installs; not bundled"
    ),
}


def _skill_keys(tree: Path) -> set[str]:
    """Each skill under *tree* by its path from the tree root and by its folder name."""
    keys: set[str] = set()
    for skill_md in tree.rglob("SKILL.md"):
        rel = skill_md.parent.relative_to(tree).as_posix()
        keys.update({rel, skill_md.parent.name})
    return keys


def _app_skills() -> dict[Path, set[str]]:
    return {skills.parent: _skill_keys(skills) for skills in _APPS.glob("*/skills")}


def _shipped_files() -> list[Path]:
    files = [
        p
        for p in _PKG.rglob("*")
        if p.suffix in _SUFFIXES and "tests_fixtures" not in p.parts and p.is_file()
    ]
    for p in (_ROOT / "website" / "src").rglob("*"):
        if p.suffix not in _SUFFIXES or not p.is_file():
            continue
        if {"test", "__mocks__"} & set(p.parts) or ".test." in p.name:
            continue
        files.append(p)
    return sorted(files)


def references(text: str) -> list[str]:
    """Every skill name *text* references, in order."""
    names: list[str] = []
    for tail in _TAIL.finditer(text):
        match = _REFERENCE.search(text, max(0, tail.end() - _WINDOW), tail.end())
        if match:
            names.extend(_ONE_NAME.findall(match.group(1)))
    return names


@functools.lru_cache(maxsize=1)
def _unbundled() -> tuple[tuple[tuple[str, str], ...], frozenset[tuple[str, str]]]:
    """References that resolve to no bundled skill, and the table rows that matched."""
    bundled: set[str] = set().union(*(_skill_keys(t) for t in _BUNDLED_TREES))
    apps = _app_skills()
    missing: list[tuple[str, str]] = []
    used: set[tuple[str, str]] = set()
    for path in _shipped_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(_ROOT).as_posix()
        own_app = next((skills for app, skills in apps.items() if app in path.parents), set())
        for name in references(text):
            if name in bundled or name in own_app:
                continue
            if (rel, name) in ALLOWED or (rel, name) in _PREDATES:
                used.add((rel, name))
                continue
            missing.append((rel, name))
    return tuple(missing), frozenset(used)


def test_reference_pattern_reads_single_names_and_lists() -> None:
    assert references("load the `dashboard` skill first") == ["dashboard"]
    assert references("the `web-browse`, `web-verify`, or `browser-auth`\nskill") == [
        "web-browse",
        "web-verify",
        "browser-auth",
    ]
    assert references("the `kirocrew-dev/babysit` skill and `a` and `b` skills") == [
        "kirocrew-dev/babysit",
        "a",
        "b",
    ]
    assert references("// the `web-browse` or `web-verify`\n// skills") == [
        "web-browse",
        "web-verify",
    ]
    assert references("run `kirocrew skills list`; the `x` field") == []


def test_every_referenced_skill_is_bundled() -> None:
    missing, _ = _unbundled()
    assert not missing, (
        "Shipped text names a skill no bundled tree holds (AGENTS.md, 'LLM-facing "
        "capabilities'): move the skill into src/kiro_crew/builtin_skills/ (or "
        "deploy/skills/), fix the name, or, when the backticked word is not a skill, "
        f"add an ALLOWED row saying what it is. (file, name): {missing}"
    )


def test_table_rows_still_match() -> None:
    _, used = _unbundled()
    stale = sorted((set(ALLOWED) | set(_PREDATES)) - used)
    assert not stale, f"ALLOWED / _PREDATES rows nothing needs any more; delete them: {stale}"
