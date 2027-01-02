# SPDX-License-Identifier: Apache-2.0
"""A body read opens the catalog row the caller selected, or nothing.

``load_skill`` finds a body by key, global copy first, so a reader that selected a
project row could be handed another file: a global link the catalog walk refused,
because it points outside every admitted root, still answers to the same key.
Each reader that selects a row and then reads its body is covered here: project
bodies appended to the context, the dashboard search route's project body, the
exact read, trigger loading and the ``skills.select`` size estimate.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from skill_trust_store_helpers import (  # noqa: F401 -- fixtures register by import or by name
    _isolated_home,
    project_fixture,
)

from kiro_crew import skill_trust
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.decisions.points import skills_select
from kiro_crew.skills import SkillsLoader

pytestmark = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="project skills require no-follow directory-descriptor traversal",
)


def _write(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    skill_file = directory / "SKILL.md"
    skill_file.write_text(
        f"---\nname: {name}\ndescription: {name}\ntriggers: zebra crossing\n---\n\n{body}\n",
        encoding="utf-8",
    )
    return skill_file


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")


@pytest.fixture
def shadowed(tmp_path, project):
    """A trusted project skill whose key a refused global link also answers to."""
    _write(project / ".kiro" / "skills" / "shared", "shared", "PROJECT BODY")
    skills_dir = tmp_path / "home-skills"
    skills_dir.mkdir()
    outside = tmp_path / "outside" / "shared"
    _write(outside, "shared", "OUTSIDE BODY, LONGER THAN THE PROJECT ONE")
    _link(skills_dir / "shared", outside)
    skill_trust.grant_project_trust(project)
    loader = SkillsLoader(skills_path=skills_dir, install_builtins=False)
    rows = [row for row in loader._iter_visible(project) if row[0] == "shared"]
    assert [row[2] for row in rows] == [os.path.realpath(project)], "the project row is selected"
    yield loader
    loader.close()


def test_appended_project_bodies_read_the_selected_project_row(shadowed, project):
    rows = [row for row in shadowed.list_skills(project) if row["key"] == "shared"]
    parts: list[str] = []
    shadowed._append_project_skill_bodies(parts, rows, project, None)
    assert len(parts) == 1
    assert "PROJECT BODY" in parts[0]
    assert "OUTSIDE BODY" not in parts[0]


def test_trigger_loading_reads_the_selected_project_row(shadowed, project, tmp_path):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore

    shadowed._max_triggered = 3
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"), skills=shadowed)
    message, _ = builder.build_message(
        "a zebra crossing", is_new_session=False, project=str(project)
    )
    assert "[Skill: shared]" in message
    assert "PROJECT BODY" in message
    assert "OUTSIDE BODY" not in message


def test_the_select_size_estimate_measures_the_selected_project_row(shadowed, project):
    assert skills_select.injected_chars(shadowed, "shared", project) == len("PROJECT BODY")


@pytest.mark.asyncio
async def test_the_dashboard_search_route_reads_the_selected_project_row(
    shadowed, project, monkeypatch
):
    from kiro_crew.dashboard.handlers import prompts

    monkeypatch.setattr(prompts, "_read_session_key", lambda request: "dashboard:chat")
    monkeypatch.setattr(prompts, "_deny_foreign_app_skill_slot", lambda *a, **k: None)
    monkeypatch.setattr(prompts, "_get_skills", lambda state: shadowed)
    monkeypatch.setattr(prompts, "requesting_slot_project", lambda *a: project)
    monkeypatch.setattr(prompts, "_named_slot", lambda *a: SimpleNamespace(agent="kirocrew"))
    monkeypatch.setattr(prompts, "session_skill_globs", lambda *a, **k: None)
    app = web.Application()
    app["state"] = SimpleNamespace(
        sessions=SimpleNamespace(get_agent=lambda key: "", get_provider=lambda key: None)
    )
    request = make_mocked_request("GET", "/api/skills?q=&action=list", app=app)
    answer = json.loads((await prompts.api_skills(request)).body)
    rows = [row for row in answer["matches"] if row["key"] == "shared"]
    assert len(rows) == 1
    assert "PROJECT BODY" in rows[0]["content"]
    assert "OUTSIDE BODY" not in rows[0]["content"]


def test_the_exact_read_reads_the_selected_project_row(shadowed, project):
    body = shadowed.read_scoped_skill("shared", project_dir=project)
    assert body is not None and "PROJECT BODY" in body
    assert "OUTSIDE BODY" not in body


def test_a_link_repointed_out_of_every_admitted_root_after_selection_is_refused(tmp_path):
    skills_dir = tmp_path / "home-skills"
    # Sorted after "linked", so the walk keys the copy under the link's name.
    _write(skills_dir / "zz-store" / "real", "linked", "ADMITTED BODY")
    _link(skills_dir / "linked", skills_dir / "zz-store" / "real")
    outside = tmp_path / "outside" / "evil"
    _write(outside, "linked", "OUTSIDE BODY")
    loader = SkillsLoader(skills_path=skills_dir, install_builtins=False)
    try:
        admitted = skills_select.injected_chars(loader, "linked", None)
        assert admitted == len("ADMITTED BODY")
        (skills_dir / "linked").unlink()
        _link(skills_dir / "linked", outside)
        assert skills_select.injected_chars(loader, "linked", None) == 0
    finally:
        loader.close()


def test_the_body_search_matches_the_selected_project_row(shadowed, project):
    # Without the term index, search matches each row's body by reading it.
    shadowed._search_index.close()
    shadowed._search_index = None
    assert [row["key"] for row in shadowed.search_skills("longer", project_dir=project)] == []
    found = shadowed.search_skills("project body", project_dir=project)
    assert [row["key"] for row in found] == ["shared"]


def test_an_always_on_link_repointed_out_of_every_admitted_root_is_not_delivered(tmp_path):
    skills_dir = tmp_path / "home-skills"
    store = skills_dir / "zz-store" / "pinned"
    store.mkdir(parents=True)
    (store / "SKILL.md").write_text(
        "---\nname: pinned\ndescription: d\nalways: true\n---\n\nADMITTED BODY\n", encoding="utf-8"
    )
    _link(skills_dir / "pinned", store)
    outside = tmp_path / "outside" / "evil"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text(
        "---\nname: pinned\ndescription: d\nalways: true\n---\n\nOUTSIDE BODY\n", encoding="utf-8"
    )
    loader = SkillsLoader(skills_path=skills_dir, install_builtins=False)
    try:
        rows = loader.list_skills()
        assert "ADMITTED BODY" in loader._legacy_context(rows)
        (skills_dir / "pinned").unlink()
        _link(skills_dir / "pinned", outside)
        assert "OUTSIDE BODY" not in loader._legacy_context(rows)
    finally:
        loader.close()


def test_a_selected_row_whose_file_is_gone_reads_nothing(shadowed, project):
    rows = [row for row in shadowed.list_skills(project) if row["key"] == "shared"]
    Path(rows[0]["path"]).unlink()
    parts: list[str] = []
    skipped = shadowed._append_project_skill_bodies(parts, rows, project, None)
    assert parts == []
    assert skipped.count == 1


def test_a_selected_project_row_is_not_read_once_its_trust_is_revoked(shadowed, project):
    rows = [row for row in shadowed.list_skills(project) if row["key"] == "shared"]
    skill_trust.revoke_project_trust(project)
    row = rows[0]
    assert (
        shadowed.load_selected_skill(
            "shared", row["path"], row["confine_root"], project_dir=project
        )
        is None
    )


def test_an_extra_root_skill_file_linked_to_another_name_still_reads(tmp_path, monkeypatch):
    """The walk admits an extra-path ``SKILL.md`` that links to a differently named file."""
    extra = tmp_path / "extra"
    shared = extra / "_bodies"
    shared.mkdir(parents=True)
    (shared / "body.md").write_text(
        "---\nname: aliased\ndescription: d\n---\n\nALIASED BODY\n", encoding="utf-8"
    )
    (extra / "aliased").mkdir()
    _link(extra / "aliased" / "SKILL.md", shared / "body.md")
    config = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(extra)]))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: config))
    loader = SkillsLoader(skills_path=tmp_path / "home-skills", install_builtins=False)
    try:
        assert skills_select.injected_chars(loader, "aliased", None) == len("ALIASED BODY")
    finally:
        loader.close()


def test_a_mapped_skill_whose_folder_name_holds_two_dots_still_reads(tmp_path):
    """A mapped row's key comes from its folder name, which no key screen judges."""
    mapped = tmp_path / "external" / "notes..v2"
    _write(mapped, "notes", "MAPPED BODY")
    only = [str(mapped / "SKILL.md")]
    loader = SkillsLoader(skills_path=tmp_path / "home-skills", install_builtins=False)
    try:
        rows = loader.search_skills("", only=only, browse=True)
        assert len(rows) == 1
        body = loader.read_scoped_skill(rows[0]["key"], only=only)
        assert body is not None and "MAPPED BODY" in body
    finally:
        loader.close()


def test_an_admitted_root_spelled_extended_length_still_reads(tmp_path, monkeypatch):
    """A root spelled with Windows' extended-length prefix fences the read by its plain form."""
    skills_dir = tmp_path / "home-skills"
    _write(skills_dir / "plain", "plain", "PLAIN BODY")
    loader = SkillsLoader(skills_path=skills_dir, install_builtins=False)
    try:
        root = os.path.realpath(skills_dir)
        monkeypatch.setattr(loader, "_snapshot_admitted_roots", lambda: ("\\\\?\\" + root,))
        assert skills_select.injected_chars(loader, "plain", None) == len("PLAIN BODY")
    finally:
        loader.close()


def test_a_plain_global_skill_and_a_missing_key_read_as_before(tmp_path):
    skills_dir = tmp_path / "home-skills"
    _write(skills_dir / "plain", "plain", "PLAIN BODY")
    loader = SkillsLoader(skills_path=skills_dir, install_builtins=False)
    try:
        assert skills_select.injected_chars(loader, "plain", None) == len("PLAIN BODY")
        assert skills_select.injected_chars(loader, "missing", None) == 0
    finally:
        loader.close()
