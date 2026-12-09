"""A skill names only reply-verbosity levels a user can pick.

``explain-for`` tells an agent how to behave under each Response Verbosity level,
and names `ultra` beside `concise`. The levels are code:
``config.sections_dashboard.VERBOSITY_LEVELS``. `ultra` sits in
``LEGACY_VERBOSITY_ALIASES`` and reads as ``answer_only``, so a sentence keyed on
it gives an agent a rule for a level no user can choose, and one that disagrees
with the rule the skill gives for ``answer_only``. This scans every packaged
skill's markdown for a paragraph about verbosity levels and fails on a backticked
retired level.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.config.sections_dashboard import LEGACY_VERBOSITY_ALIASES, VERBOSITY_LEVELS

PKG = Path(kiro_crew.__file__).resolve().parent
ROOTS = [PKG / "builtin_skills", PKG / "deploy" / "skills"]
ROOTS += sorted((PKG / "apps" / "builtins").glob("*/skills"))

_TICKED = re.compile(r"`([a-z_]+)`")

# Shrink-only: (repo-relative file, retired level) pairs named on main today.
# Rewording the skill means deleting its row.
RETIRED_BASELINE = frozenset({("builtin_skills/explain-for/SKILL.md", "ultra")})


def _retired_levels_named(text: str) -> set[str]:
    """Retired levels backticked in a paragraph that is about verbosity levels.

    A paragraph is about them when it says "verbosity" or backticks a current
    level, so a stray `ultra` in unrelated prose is not read as a level.
    """
    named: set[str] = set()
    for para in re.split(r"\n\s*\n|\n(?=\s*[-*] )", text):
        ticked = set(_TICKED.findall(para))
        if "verbosity" not in para.lower() and not ticked & set(VERBOSITY_LEVELS):
            continue
        named |= ticked & set(LEGACY_VERBOSITY_ALIASES)
    return named


def _retired_in_skills() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for root in ROOTS:
        for path in sorted(root.rglob("*.md")):
            rel = path.relative_to(PKG).as_posix()
            for level in _retired_levels_named(path.read_text(encoding="utf-8")):
                found.add((rel, level))
    return found


def test_skills_name_only_current_verbosity_levels() -> None:
    found = _retired_in_skills()
    new = sorted(found - RETIRED_BASELINE)
    assert not new, (
        f"a skill names a retired verbosity level; the levels a user can pick are "
        f"{VERBOSITY_LEVELS} (LEGACY_VERBOSITY_ALIASES maps the old ones): {new}"
    )
    fixed = sorted(RETIRED_BASELINE - found)
    assert not fixed, f"not named any more; delete from RETIRED_BASELINE: {fixed}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("- `ultra` and `concise`: keep the register.", {"ultra"}),
        ("Under the `ultra` verbosity level, be terse.", {"ultra"}),
        ("- `answer_only` and `concise`: keep the register.", set()),
        ("Pick the `ultra` preset in the image tool.", set()),
    ],
)
def test_retired_levels_named(text: str, expected: set[str]) -> None:
    assert _retired_levels_named(text) == expected
