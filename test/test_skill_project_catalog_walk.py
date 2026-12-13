"""A project's skill listing walks the project root, once the loader holds the catalog.

``catalog_project_skills`` lists only the project's own rows, but it learns which of
them an operator-installed skill shadows from the names the skills dir and the extra
paths hold. Those names are the global catalog this loader already serves from
memory (the rows ``list_skills`` lists beside the project's), so only the project
root is walked then. With no catalog in memory the whole walk runs, as before.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import skill_trust
from kiro_crew import skills as skills_module
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.memory_sections import SkillsConfig
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="project skills need the no-follow directory-descriptor walk",
)


def _skill(root: Path, name: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: the {name} skill\n---\n\nsteps\n", encoding="utf-8"
    )


class _Layout:
    """A skills dir, one extra path and a project, each with skills of their own."""

    def __init__(self, tmp_path: Path) -> None:
        self.skills_dir = tmp_path / "home-skills"
        self.extra = tmp_path / "extra-skills"
        self.project = tmp_path / "repo"
        self.project_skills = self.project / ".kiro" / "skills"
        for name in ("global-one", "shared-with-home"):
            _skill(self.skills_dir, name)
        for name in ("extra-one", "shared-with-extra"):
            _skill(self.extra, name)
        for name in ("project-only", "shared-with-home", "shared-with-extra"):
            _skill(self.project_skills, name)
        self._loaders: list[SkillsLoader] = []

    def loader(self) -> SkillsLoader:
        config = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(self.extra)]))
        loader = SkillsLoader(skills_path=self.skills_dir, install_builtins=False, config=config)
        self._loaders.append(loader)
        return loader

    def close(self) -> None:
        for loader in self._loaders:
            loader.close()
            worker = loader._catalog_worker
            if worker is not None:
                worker.join(timeout=default_timeout())
                assert not worker.is_alive(), "a refresh worker outlived its loader"


@pytest.fixture
def layout(tmp_path: Path) -> Iterator[_Layout]:
    built = _Layout(tmp_path)
    try:
        yield built
    finally:
        built.close()


def _hold_the_catalog(loader: SkillsLoader, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patient:
        patient.setattr(skills_module, "_COLD_CATALOG_WAIT_SECS", default_timeout())
        loader.list_skills()
    assert loader.catalog_status() == "complete"


def _walked_roots(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The roots this thread's skill walks open; the catalog worker's walks are its own."""
    walked: list[Path] = []
    real = skills_module._iter_skill_files
    test_thread = threading.get_ident()

    def recording(root, *args, **kwargs):
        if threading.get_ident() == test_thread:
            walked.append(Path(root))
        return real(root, *args, **kwargs)

    monkeypatch.setattr(skills_module, "_iter_skill_files", recording)
    return walked


def _keys(rows: list[dict]) -> list[str]:
    return sorted(row["key"] for row in rows)


def _resolved(paths: list[Path]) -> list[Path]:
    return [path.resolve() for path in paths]


def test_a_project_listing_walks_only_the_project_once_the_catalog_is_held(layout, monkeypatch):
    loader = layout.loader()
    _hold_the_catalog(loader, monkeypatch)
    walked = _walked_roots(monkeypatch)

    rows = loader.catalog_project_skills(layout.project)

    assert _resolved(walked) == _resolved([layout.project_skills])
    assert _keys(rows) == ["project-only"]


def test_the_listing_is_the_project_part_of_the_whole_walk(layout, monkeypatch):
    loader = layout.loader()
    _hold_the_catalog(loader, monkeypatch)
    key = str(layout.project.resolve())

    listed = loader.catalog_project_skills(layout.project)
    whole_walk = [name for name, _path, within in loader._iter_uncached(key) if within == key]

    assert _keys(listed) == sorted(whole_walk) == ["project-only"]
    assert {row["confine_root"] for row in listed} == {key}


def test_with_no_catalog_held_the_whole_walk_runs(layout, monkeypatch):
    loader = layout.loader()
    walked = _walked_roots(monkeypatch)

    rows = loader.catalog_project_skills(layout.project)

    assert _resolved(walked) == _resolved([layout.skills_dir, layout.extra, layout.project_skills])
    assert _keys(rows) == ["project-only"]


def test_a_skill_this_loader_writes_shadows_the_project_copy_at_once(layout, monkeypatch):
    loader = layout.loader()
    _hold_the_catalog(loader, monkeypatch)
    assert _keys(loader.catalog_project_skills(layout.project)) == ["project-only"]

    assert loader.create_skill(
        "project-only", "---\nname: project-only\ndescription: now global\n---\n\nsteps\n"
    )

    assert loader.catalog_project_skills(layout.project) == []
