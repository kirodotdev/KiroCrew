"""A session that maps no skills does not take the skills an installed agent owns.

The edition names the ``extra_skills()`` roots whose skills came with an installed
agent (``agent_owned_skill_roots()``). A whole-catalog view (``only=None``) leaves
them out; a mapped agent still gets them; a root the person installed for every
agent, the loader's own skills and a root the edition did not advertise stay.
"""

from __future__ import annotations

from pathlib import Path

from skills_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _close_skills_loaders,
    _create_skill,
    _isolate_extra_paths,
    _settled,
)

from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.skills import SkillsLoader


def _skill(root: Path, name: str, *, always: bool = False) -> Path:
    extra = "always: true\n" if always else ""
    _create_skill(
        root,
        name,
        f"---\nname: {name}\ndescription: {name} helper\n{extra}---\n# {name}\n{name.upper()} BODY",
    )
    return root / name / "SKILL.md"


def _loader(
    tmp_path: Path, monkeypatch, *, owned: list[Path] | None = None, bundled_first: bool = False
):
    installed = tmp_path / "pm" / "skills"
    bundled = tmp_path / "pm" / "packages" / "Pkg-1.0" / "v1" / "skills"
    _skill(installed, "for-everyone")
    agent_file = _skill(bundled, "agent-only")
    _skill(bundled, "agent-pinned", always=True)
    local = tmp_path / "skills"
    _skill(local, "mine")
    roots = [bundled, installed] if bundled_first else [installed, bundled]
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: roots)
    monkeypatch.setattr(
        DefaultMcpToolingProvider,
        "agent_owned_skill_roots",
        lambda self: [bundled] if owned is None else owned,
    )
    loader = _settled(SkillsLoader(skills_path=local, install_builtins=False))
    return loader, agent_file


def _names(rows: list[dict]) -> set[str]:
    return {str(r["name"]) for r in rows}


def test_whole_catalog_leaves_out_agent_owned_skills(tmp_path, monkeypatch):
    loader, _ = _loader(tmp_path, monkeypatch)

    names = _names(loader.scoped_skills(only=None))

    assert {"mine", "for-everyone"} <= names
    assert not names & {"agent-only", "agent-pinned"}
    assert loader.resolve_dollar_skills("run $agent-only") == []
    assert [r[1] for r in loader.resolve_dollar_skills("run $for-everyone")] == ["for-everyone"]
    context = loader.get_context(budget=None)
    assert "AGENT-PINNED BODY" not in context and "agent-only" not in context
    assert loader._agent_owned_keys(None) == {"agent-only", "agent-pinned"}


def test_an_agent_that_maps_the_skill_still_gets_it(tmp_path, monkeypatch):
    loader, agent_file = _loader(tmp_path, monkeypatch)

    rows = loader.scoped_skills(only=[str(agent_file)])

    assert _names(rows) == {"agent-only"}
    assert (
        "AGENT-ONLY BODY"
        in loader.resolve_dollar_skills("run $agent-only", only=[str(agent_file)])[0][2]
    )


def test_skills_page_listing_keeps_every_row(tmp_path, monkeypatch):
    loader, _ = _loader(tmp_path, monkeypatch)

    assert {"agent-only", "agent-pinned", "for-everyone", "mine"} <= _names(loader.list_skills())


def test_a_root_the_edition_did_not_advertise_is_not_left_out(tmp_path, monkeypatch):
    loader, _ = _loader(tmp_path, monkeypatch, owned=[tmp_path / "skills", tmp_path / "elsewhere"])

    assert {"mine", "agent-only", "for-everyone"} <= _names(loader.scoped_skills(only=None))
    assert loader._agent_owned_keys(None) == set()


def test_no_owned_roots_changes_nothing(tmp_path, monkeypatch):
    loader, _ = _loader(tmp_path, monkeypatch, owned=[])

    assert {"agent-only", "agent-pinned", "for-everyone", "mine"} <= _names(
        loader.scoped_skills(only=None)
    )


def test_a_folder_holding_the_roots_counts(tmp_path, monkeypatch):
    loader, _ = _loader(tmp_path, monkeypatch, owned=[tmp_path / "pm" / "packages"])

    names = _names(loader.scoped_skills(only=None))

    assert "for-everyone" in names
    assert not names & {"agent-only", "agent-pinned"}


def test_a_skill_the_person_also_has_elsewhere_stays(tmp_path, monkeypatch):
    """The package copy wins the key, but the person's own copy keeps it visible."""
    _skill(tmp_path / "pm" / "skills", "agent-only")
    loader, agent_file = _loader(tmp_path, monkeypatch, bundled_first=True)
    assert [
        p
        for _k, p, _w in loader._iter_visible()
        if p.name == "SKILL.md" and p.parent.name == "agent-only"
    ] == [agent_file], "precondition: package copy wins"

    assert "agent-only" in _names(loader.scoped_skills(only=None))
    assert loader._agent_owned_keys(None) == {"agent-pinned"}


def test_an_exact_read_while_building_refuses_an_owned_copy(tmp_path, monkeypatch):
    loader, agent_file = _loader(tmp_path, monkeypatch)
    monkeypatch.setattr(SkillsLoader, "catalog_status", lambda self, project=None: "building")

    assert loader._exact_read_while_building("agent-only", None, None, 10_000) is None
    assert "FOR-EVERYONE BODY" in (
        loader._exact_read_while_building("for-everyone", None, None, 10_000) or ""
    )
    assert "AGENT-ONLY BODY" in (
        loader._exact_read_while_building("agent-only", [str(agent_file)], None, 10_000) or ""
    )
