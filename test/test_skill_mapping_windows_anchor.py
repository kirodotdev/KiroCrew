from __future__ import annotations

from pathlib import PureWindowsPath

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.skill_runtime import catalog
from kiro_crew.skills import SkillsLoader


class _ParentLoop(Exception):
    pass


class _AnchorBoundPath(PureWindowsPath):
    @property
    def parent(self) -> PureWindowsPath:
        parent = super().parent
        if parent == self:
            raise _ParentLoop(str(self))
        return parent


@pytest.mark.parametrize(
    "pattern",
    [
        r"\\?\C:\Users\u\skills\*",
        "//?/C:/Users/u/skills/*",
        r"\\se*rver\share\skills\*",
        r"\\server\sha*re\skills\*",
        r"\\?\C:\Users\u\skills\demo\SKILL.md",
    ],
)
def test_a_glob_in_the_windows_anchor_returns_no_mapped_rows(
    tmp_path, opened, monkeypatch, pattern
):
    root = tmp_path / "extra"
    skill = root / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: demo\ndescription: d\n---\nB\n", encoding="utf-8")
    cfg = KiroCrewConfig()
    cfg.skills.extra_paths = [str(root)]
    loader = opened(
        SkillsLoader(skills_path=tmp_path / "builtin", install_builtins=False, config=cfg)
    )
    real_path = catalog.Path
    monkeypatch.setattr(
        catalog,
        "Path",
        lambda *args: _AnchorBoundPath(*args) if args == (pattern,) else real_path(*args),
    )

    try:
        rows: object = catalog._scoped_entries(loader, None, [pattern])
    except _ParentLoop as exc:
        rows = exc

    assert rows == []
