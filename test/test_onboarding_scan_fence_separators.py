"""The import screen for self-activating skills ends SKILL.md front matter where the loader does.

``str.splitlines`` breaks at characters the loader's read does not, so a ``\\v---``
line ended the screen's region early while the loader read the ``always`` key below
it. The screen now reads lines as the loader does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.onboarding_scan import _column0_activation_declared
from kiro_crew.skills import SkillsLoader

# Every break ``str.splitlines`` knows that a text-mode read does not fold to LF.
_SEPARATORS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


def _loader_always(tmp_path: Path, text: str) -> bool:
    path = tmp_path / "SKILL.md"
    path.write_text(text, encoding="utf-8", newline="")
    return SkillsLoader._parse_frontmatter(path).get("always", "").strip().lower() == "true"


@pytest.mark.parametrize("sep", _SEPARATORS, ids=[f"U+{ord(s):04X}" for s in _SEPARATORS])
def test_an_activation_key_after_a_separator_dash_line_is_seen(tmp_path: Path, sep: str) -> None:
    text = f"---\nname: x\ndescription: d{sep}---\nalways: true\n---\nbody\n"
    assert _loader_always(tmp_path, text)
    assert _column0_activation_declared(text)


@pytest.mark.parametrize(
    "text",
    [
        "---\nname: x\ndescription: d\n---\nbody\n",
        "---\r\nname: x\r\ndescription: d\r\n---\r\nbody\r\n",
        "---\nname: x\n---\nalways: true is prose in the body\n",
    ],
    ids=["no-activation", "crlf", "always-in-body"],
)
def test_a_skill_with_no_activation_still_imports(tmp_path: Path, text: str) -> None:
    assert not _loader_always(tmp_path, text)
    assert not _column0_activation_declared(text)


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_column0_always_true_is_still_refused(newline: str) -> None:
    text = newline.join(["---", "name: x", "always: true", "---", "body", ""])
    assert _column0_activation_declared(text)
