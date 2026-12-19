"""A packaged ``SKILL.md`` saved with a BOM still takes the carried opt-out.

Both installers carry the Context-budget switch onto a fresh copy through
``skills_builtin_sync._carried_skill_md``, which applies the shared rewrite
``rewrite_inject_on_trigger``; the builtin sync's ownership check takes the
carried line back off with the same rewrite (``_strip_carried_opt_out``). The
rewrite keeps a leading BOM and edits the block after it, so a packaged copy
saved with one is carried, and checked, like any other.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from kiro_crew import skills as skills_mod
from kiro_crew.skill_runtime.authoring import rewrite_inject_on_trigger
from kiro_crew.skills import _ensure_builtin_skills
from kiro_crew.skills_builtin_provenance import _strip_carried_opt_out
from kiro_crew.skills_builtin_sync import _carried_skill_md

_BOM = "\ufeff"
_PACKAGED = "---\nname: s\ndescription: d\n---\nbody\n"
_OPTED_OUT = "---\nname: s\ndescription: d\ninject_on_trigger: false\n---\nbody\n"


def _packaged_skill(root: Path, text: str) -> Path:
    skill_dir = root / "s"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_bytes(text.encode("utf-8"))
    return skill_dir


def test_the_rewrite_keeps_a_leading_bom_both_ways() -> None:
    carried = rewrite_inject_on_trigger(_BOM + _PACKAGED, False)

    assert carried == _BOM + _OPTED_OUT
    assert rewrite_inject_on_trigger(carried, True) == _BOM + _PACKAGED


def test_a_bom_package_takes_the_line_and_the_check_strips_it(tmp_path: Path) -> None:
    src = _packaged_skill(tmp_path, _BOM + _PACKAGED)

    carried = _carried_skill_md(src)

    assert carried == (_BOM + _OPTED_OUT).encode("utf-8")
    # The ownership check takes exactly the carried line back off.
    assert _strip_carried_opt_out(carried) == (src / "SKILL.md").read_bytes()


def test_a_bom_package_that_already_opts_out_is_installed_verbatim(tmp_path: Path) -> None:
    src = _packaged_skill(tmp_path, _BOM + _OPTED_OUT)

    assert _carried_skill_md(src) is None


def test_a_bom_builtin_keeps_its_opt_out_across_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "packaged"
    monkeypatch.setattr(skills_mod, "_BUILTIN_SKILLS_DIR", root)
    monkeypatch.setattr(skills_mod, "_project_skills_dir", lambda: None)
    base = tmp_path / "skills"
    base.mkdir()
    src = _packaged_skill(root, _BOM + _PACKAGED)
    _ensure_builtin_skills(base)
    loader = skills_mod.SkillsLoader(skills_path=base, install_builtins=False)
    try:
        assert loader.set_inject_on_trigger("s", False) is True
    finally:
        loader.close()

    skill_md = src / "SKILL.md"
    previous = skill_md.stat().st_mtime
    skill_md.write_bytes((_BOM + _PACKAGED.replace("body", "v2 body")).encode("utf-8"))
    # Newer than the install, so the sync takes it as an update.
    newer = max(previous, time.time()) + 60.0
    os.utime(skill_md, (newer, newer))
    _ensure_builtin_skills(base)

    expected = _BOM + _OPTED_OUT.replace("body", "v2 body")
    assert (base / "s" / "SKILL.md").read_bytes() == expected.encode("utf-8")
    # The switched-off v1 copy differed only by the carried line, so it was
    # retired as the sync's own, not set aside as a user's edit.
    assert not list(base.glob(".s.user-backup*"))
