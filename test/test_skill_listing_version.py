"""What the skills page may ask a loader for: has its list moved since an answer was built?

A kept answer stands while these read the same, so each writer of a skill in this process
must have moved them by the time it answers, and the delivery fields written from them must
be the ones the loader's own listing writes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from skills_home_helpers import skill_text, write_skill

from kiro_crew import skill_live_loaders, skill_trust, skills
from kiro_crew.skill_listing_version import (
    deliveries_seen,
    listing_version,
    usage_fields,
    writes_seen,
)
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import default_timeout


@pytest.fixture
def loader(tmp_path, monkeypatch):
    """A loader over one skill, its list read once."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    write_skill(tmp_path / ".kiro" / "crew" / "skills", "alpha", "first")
    made = SkillsLoader(install_builtins=False)
    assert [row["name"] for row in made.list_skills()] == ["alpha"]
    yield made
    made.close()


_WRITERS: dict[str, Callable[[SkillsLoader], object]] = {
    "create": lambda loader: loader.create_skill("beta", skill_text("beta", "made")),
    "update": lambda loader: loader.update_skill("alpha", skill_text("alpha", "again")),
    "delete": lambda loader: loader.delete_skill("alpha"),
    "another-owner": lambda loader: skill_live_loaders.invalidate_loaders_of(loader._dir),
}


@pytest.mark.parametrize("write", list(_WRITERS.values()), ids=list(_WRITERS))
def test_a_write_has_moved_the_count_before_it_returns(loader, write):
    before = writes_seen(loader)
    assert before is not None and writes_seen(loader) == before, "nothing was written yet"
    assert write(loader)
    assert writes_seen(loader) != before


def test_reading_the_list_moves_nothing(loader):
    writes, version = writes_seen(loader), listing_version(loader)
    assert version is not None
    loader.list_skills()
    assert writes_seen(loader) == writes
    assert listing_version(loader) == version


def test_a_list_still_being_walked_has_no_version(loader, monkeypatch):
    """The first walk of a large home answers a partial list; nothing may be kept under it."""
    monkeypatch.setattr(skills, "_COLD_CATALOG_WAIT_SECS", 0.0)
    release = threading.Event()
    real = loader._iter_uncached

    def held(*args, **kwargs):
        assert release.wait(default_timeout()), "the walk was never released"
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "_iter_uncached", held)
    loader._invalidate_iter_cache()
    try:
        assert listing_version(loader) is None
    finally:
        release.set()


def test_the_usage_fields_are_the_loaders_own(loader):
    loader._usage.record("alpha")
    loader.create_skill("beta", skill_text("beta", "never delivered"))
    seen = deliveries_seen(loader)
    assert seen is not None
    rows = {row["name"]: row for row in loader.list_skills()}
    assert rows["alpha"]["deliveries"] == 1 and rows["beta"]["deliveries"] is None
    for name, row in rows.items():
        assert usage_fields(seen, name) == {k: row[k] for k in ("deliveries", "last_used_at")}


@pytest.mark.parametrize("ask", [writes_seen, listing_version, deliveries_seen])
def test_nothing_is_known_about_a_stand_in(ask):
    assert ask(SimpleNamespace(list_skills=lambda: [])) is None


@pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="no-follow project traversal is unsupported on this platform",
)
def test_a_grant_and_a_revocation_each_count_as_a_trust_write(loader, tmp_path):
    project = tmp_path / "project"
    write_skill(project / ".kiro" / "skills", "local", "of the project")
    counts = [skill_trust.trust_writes()]
    skill_trust.grant_project_trust(project)
    counts.append(skill_trust.trust_writes())
    assert skill_trust.revoke_project_trust(str(project))
    counts.append(skill_trust.trust_writes())
    assert counts == sorted(set(counts)), "each write moves the count"
