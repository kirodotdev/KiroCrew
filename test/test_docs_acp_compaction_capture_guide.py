"""The compaction-capture guide names only tests that exist.

``docs/guides/acp-compaction-capture.md`` is a checklist for landing a harness's
``/compact`` capture, and the tests it names are the part a reader goes looking
for: each one is where a half-done move fails. A test that was renamed or folded
into another keeps its old name in the guide, and the reader then searches for
something that is not there. docs-lint's ``dead-identifier`` check does not look
inside ``test/``, so that drift needs its own pin.

Every ``test_<name>`` and ``Test<Name>`` the guide spells must be a test module
under ``test/``, a ``def`` in one, or a ``class`` in one.
"""

from __future__ import annotations

import re
from pathlib import Path

from source_corpus import texts_with

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GUIDE = _REPO_ROOT / "docs" / "guides" / "acp-compaction-capture.md"
_TEST_ROOT = _REPO_ROOT / "test"

_NAME = re.compile(r"\b(test_[a-z0-9_]+|Test[A-Z][A-Za-z0-9]+)\b")


def _cited_names() -> set[str]:
    return set(_NAME.findall(_GUIDE.read_text(encoding="utf-8")))


def _existing(cited: set[str]) -> set[str]:
    """Those of *cited* that are a test module under ``test/``, or a ``def`` or ``class`` in one."""
    names = sorted(cited)
    modules = texts_with(under=[f"**/{name}.py" for name in names])
    known = {path.stem for path, _ in modules if path.is_relative_to(_TEST_ROOT)}
    definition = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)", re.MULTILINE)
    for path, text in texts_with(names, under="test"):
        if path.name.startswith("test_"):
            known.update(definition.findall(text))
    return cited & known


def test_the_guide_cites_at_least_one_test() -> None:
    """Keeps the check below from passing on a guide whose names stopped matching."""
    assert _cited_names()


def test_every_test_the_guide_names_exists() -> None:
    cited = _cited_names()
    missing = sorted(cited - _existing(cited))
    assert not missing, (
        f"{_GUIDE.relative_to(_REPO_ROOT)} names tests that do not exist under test/: "
        f"{missing}. Cite the test that holds the rule today."
    )
