"""Each startup index row shows the key ``skill_search`` reads, and how to load the skill.

An agent loads a skill by key through ``skill_search``, or by path when its tools leave
``skill_search`` out (a custom agent without Crew's own MCP server). A row that shows only
a name and a path makes the model pass the path as the key, which the reader refuses.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import pytest

from kiro_crew.skills import SkillsLoader

_ROW = re.compile(r"^- \*\*(?P<label>[^*]+)\*\*(?P<name> \([^)]*\))?: .* -> `(?P<path>[^`]+)`$")
_KEY_HINT = "skill_search(action='read', key='<key>') with the key, not the path"


def _write(root: Path, key: str, *, name: str | None = None) -> Path:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name or PurePosixPath(key).name}\ndescription: Use for {key}.\n---\nbody of {key}\n",
        encoding="utf-8",
    )
    return path


def _rows(text: str) -> dict[str, str]:
    """``{bold label: path}`` for every row of a rendered index."""
    return {m["label"]: m["path"] for line in text.splitlines() if (m := _ROW.match(line))}


@pytest.fixture
def loader(tmp_path, opened) -> SkillsLoader:
    skills = tmp_path / "skills"
    for key in ("alpha", "beta", "team/nested"):
        _write(skills, key)
    _write(skills, "folder-name", name="display-name")
    return opened(SkillsLoader(skills_path=skills, install_builtins=False))


def test_every_row_shows_the_key_the_reader_accepts_and_its_file(loader):
    text = loader.get_context(budget=6000)
    assert _KEY_HINT in text
    rows = _rows(text)
    assert set(rows) == {"alpha", "beta", "team/nested", "folder-name"}
    for key, path in rows.items():
        assert f"body of {key}" in (loader.read_scoped_skill(key) or "")
        assert f"body of {key}" in Path(path).read_text(encoding="utf-8")


def test_a_display_name_that_differs_from_the_key_is_kept(loader):
    assert "- **folder-name** (display-name): " in loader.get_context(budget=6000)


def test_a_skill_with_no_name_of_its_own_shows_its_key_once(tmp_path, opened):
    """The listing names such a skill by its whole key, even in a folder called ``mapped``."""
    skills = tmp_path / "skills"
    path = skills / "mapped" / "run" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\ndescription: Use to run.\n---\nbody\n", encoding="utf-8")
    loader = opened(SkillsLoader(skills_path=skills, install_builtins=False))
    text = loader.get_context(budget=6000)
    assert f"- **mapped/run**: Use to run. -> `{path}`" in text
    assert _KEY_HINT in text


def test_a_package_skill_keeps_its_name_and_the_header_offers_no_key(loader, tmp_path):
    """An agent package's keys carry a digest: a row would grow for nothing, and a bold
    name is not a key, so the header must not say it is one."""
    outside = _write(tmp_path / "elsewhere", "outside")
    text = loader.get_context(
        budget=6000, only=[str(tmp_path / "skills" / "*" / "SKILL.md"), str(outside)]
    )
    assert _rows(text)["outside"] == str(outside)
    assert "mapped/" not in text
    assert _KEY_HINT not in text


def test_a_small_allowance_spends_its_room_on_rows(loader):
    """The key instructions alone must not use up an allowance that has room for a skill."""
    texts = [loader.get_context(budget=budget) for budget in range(300, 1500, 5)]
    listed = [text for text in texts if text]
    smallest = next(text for text in listed if _rows(text))
    assert _KEY_HINT not in smallest
    assert _KEY_HINT in listed[-1]
