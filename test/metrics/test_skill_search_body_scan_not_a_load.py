"""A ``skill_search`` body scan is not a skill load.

``kirocrew.skill.lazy_load.count`` is "each on-demand skill body load"
(``docs/system-specs/modules/metrics.md``), and the ``skill_custom`` feature day is
"a loaded skill labelled custom". The search reads bodies only to match the query
terms; it delivers no body. Counted here: lazy-load points and ``skill_custom``
feature-day calls while one search runs. No clock is read.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import skill_trust
from kiro_crew.metrics.feature_usage import SKILL_LAZY_LOAD_COUNT
from kiro_crew.skills import PROJECT_SKILL_BODY_CAP, SkillsLoader

SKILLS = ("deploy-notes", "release-steps", "oncall-guide", "db-runbook", "style-rules")

_needs_project_walk = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="project skills need the no-follow directory-descriptor walk",
)


class _Rec:
    def __init__(self) -> None:
        self.counters: list[tuple[str, dict]] = []
        self.durations: list[dict] = []

    def histogram(self, name, value, *, attrs=None, **kwargs) -> None:
        if name == "kirocrew.skill.lazy_load.duration":
            self.durations.append(dict(attrs or {}))

    def counter(self, name, attrs=None, **kwargs) -> None:
        self.counters.append((name, dict(attrs or {})))

    def loads(self) -> list[dict]:
        return [attrs for name, attrs in self.counters if name == SKILL_LAZY_LOAD_COUNT]


def _seed(root: Path) -> None:
    for name in SKILLS:
        folder = root / name
        folder.mkdir(parents=True)
        body = "Mentions quartzmill once.\n" if name == "db-runbook" else "Nothing to see.\n"
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: the {name} skill\n---\n\n{body}", encoding="utf-8"
        )


def _counting():
    rec = _Rec()
    days: list[str] = []
    patches = (
        patch("kiro_crew.skills.get_recorder", return_value=rec),
        patch("kiro_crew.skills_body_reads.record_feature", side_effect=days.append),
    )
    return rec, days, patches


def _search(loader: SkillsLoader, project: Path | None):
    rec, days, (recorder, feature) = _counting()
    with recorder, feature:
        report = loader.search_skills_report("quartzmill", project_dir=project)
    return [row["key"] for row in report.matches], rec.loads() + rec.durations, days


@pytest.fixture
def home_loader(tmp_path: Path):
    _seed(tmp_path / "skills")
    loader = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    loader._search_index = None  # the state an index init failure leaves: every body is read
    yield loader
    loader.close()


@pytest.fixture
def project_loader(tmp_path: Path):
    project = tmp_path / "repo"
    _seed(project / ".kiro" / "skills")
    (tmp_path / "home-skills").mkdir()
    skill_trust.grant_project_trust(project)
    loader = SkillsLoader(skills_path=tmp_path / "home-skills", install_builtins=False)
    yield loader, project
    loader.close()
    skill_trust.revoke_project_trust(project)


def test_a_search_that_reads_bodies_from_disk_counts_no_skill_load(home_loader):
    keys, loads, days = _search(home_loader, None)

    assert keys == ["db-runbook"]
    assert len(loads) == 0, (
        f"one skill_search that loaded no skill recorded {len(loads)} "
        f"kirocrew.skill.lazy_load point(s): {loads}"
    )
    assert days.count("skill_custom") == 0


@_needs_project_walk
def test_a_search_over_a_trusted_projects_skills_counts_no_skill_load(project_loader):
    """A trusted project's own skills are always read from disk by the search."""
    loader, project = project_loader
    keys, loads, days = _search(loader, project)

    assert keys == ["db-runbook"]
    assert len(loads) == 0, (
        f"one skill_search over {len(SKILLS)} project skills that loaded none recorded "
        f"{len(loads)} kirocrew.skill.lazy_load point(s): {loads}"
    )
    assert days.count("skill_custom") == 0


@_needs_project_walk
def test_a_search_that_delivers_its_one_project_match_counts_one_load(project_loader):
    """The route's shape: search, then load each confined match to put it in the reply."""
    loader, project = project_loader
    rec, days, (recorder, feature) = _counting()
    with recorder, feature:
        report = loader.search_skills_report("quartzmill", project_dir=project)
        for row in report.matches:
            if row.get("confine_root"):
                loader.load_skill(row["key"], project, max_bytes=PROJECT_SKILL_BODY_CAP)

    assert [row["key"] for row in report.matches] == ["db-runbook"]
    assert rec.loads() == [{"hit": True, "skill": "custom"}]
    assert rec.durations == [{"hit": True}]
    assert days == ["skill_custom"]


def test_a_load_and_a_miss_after_a_search_are_still_counted(home_loader):
    rec, days, (recorder, feature) = _counting()
    with recorder, feature:
        home_loader.search_skills_report("quartzmill")
        body = home_loader.load_skill("db-runbook")
        missing = home_loader.load_skill("no-such-skill")

    assert body is not None and "quartzmill" in body
    assert missing is None
    assert rec.loads() == [
        {"hit": True, "skill": "custom"},
        {"hit": False, "skill": "custom"},
    ]
    assert rec.durations == [{"hit": True}, {"hit": False}]
    assert days == ["skill_custom"]


def test_the_scope_ends_when_its_block_raises(home_loader):
    from kiro_crew.skills_body_reads import reads_are_not_loads

    with pytest.raises(RuntimeError):
        with reads_are_not_loads():
            raise RuntimeError("the scan failed")
    rec, days, (recorder, feature) = _counting()
    with recorder, feature:
        home_loader.load_skill("db-runbook")

    assert rec.loads() == [{"hit": True, "skill": "custom"}]
    assert rec.durations == [{"hit": True}]
    assert days == ["skill_custom"]
