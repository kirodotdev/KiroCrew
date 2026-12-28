"""A person's re-save of the uninstalled record with a UTF-8 byte-order mark keeps it.

``<skills dir>/.uninstalled-builtins.json`` holds every shipped skill the person
deleted. An editor that saves UTF-8 with a byte-order mark (Notepad before
Windows 10 1903, PowerShell 5's ``Set-Content -Encoding UTF8``, several IDEs with
"UTF-8 with BOM" picked) must not turn the same names into "no skill deleted":
the next delete would rewrite the record with one name and the next start would
reinstall every other deleted skill.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import skills as skills_mod
from kiro_crew import skills_uninstalled
from kiro_crew.skills import SkillsLoader, _ensure_builtin_skills

_SHIPPED = ("shipped-a", "shipped-b", "shipped-c")


def _make_skill(root: Path, name: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name}\n---\n{name}\n", encoding="utf-8"
    )


@pytest.fixture()
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "packaged-builtins"
    for name in _SHIPPED:
        _make_skill(root, name)
    monkeypatch.setattr(skills_mod, "_BUILTIN_SKILLS_DIR", root)
    monkeypatch.setattr(skills_mod, "_project_skills_dir", lambda: None)
    monkeypatch.setattr(skills_mod, "_packaged_skill_names", lambda: frozenset(_SHIPPED))
    dest = tmp_path / "skills"
    dest.mkdir()
    _ensure_builtin_skills(dest)
    return dest


def _record(base: Path) -> Path:
    return base / skills_uninstalled.UNINSTALLED_RECORD


def test_a_bom_saved_record_keeps_every_delete_across_the_next_delete_and_start(
    base: Path,
) -> None:
    loader = SkillsLoader(skills_path=base, install_builtins=False)
    assert loader.delete_skill("shipped-a")
    assert loader.delete_skill("shipped-b")
    # The person opens the record and saves it unchanged from a BOM-writing editor.
    _record(base).write_bytes(b"\xef\xbb\xbf" + _record(base).read_bytes())

    assert loader.uninstalled_builtins() == ["shipped-a", "shipped-b"]
    assert loader.delete_skill("shipped-c")
    _ensure_builtin_skills(base)  # the next gateway start

    reinstalled = [n for n in _SHIPPED if (base / n / "SKILL.md").is_file()]
    assert reinstalled == []
    assert loader.uninstalled_builtins() == list(_SHIPPED)
    # The rewrite is plain JSON, as the writer always wrote it.
    assert not _record(base).read_bytes().startswith(b"\xef\xbb\xbf")


def test_a_bom_saved_record_is_restored_one_name_at_a_time(base: Path) -> None:
    loader = SkillsLoader(skills_path=base, install_builtins=False)
    assert loader.delete_skill("shipped-a")
    assert loader.delete_skill("shipped-b")
    _record(base).write_bytes(b"\xef\xbb\xbf" + _record(base).read_bytes())

    assert loader.restore_builtin("shipped-a") is True
    assert (base / "shipped-a" / "SKILL.md").is_file()
    assert json.loads(_record(base).read_text(encoding="utf-8")) == ["shipped-b"]


def test_a_record_without_a_bom_reads_as_on_the_pin(base: Path) -> None:
    _record(base).write_text('["shipped-a"]\n', encoding="utf-8")
    assert skills_uninstalled.read_uninstalled(base) == frozenset({"shipped-a"})


@pytest.mark.parametrize(
    "raw",
    [
        b'["shipped-a",]',
        b"\xef\xbb\xbf{}",
        b'\xef\xbb\xbf\xef\xbb\xbf["shipped-a"]',
        b"\xff\xfe[\x00]\x00",
        b'["shipped-\xe9"]',
    ],
    ids=["trailing-comma", "bom-object", "double-bom", "utf16", "not-utf8"],
)
def test_a_damaged_record_still_fails_open(base: Path, raw: bytes) -> None:
    _record(base).write_bytes(raw)
    assert skills_uninstalled.read_uninstalled(base) == frozenset()
