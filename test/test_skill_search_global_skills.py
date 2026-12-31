"""A custom agent reaches a global skill its own ``permissions`` allow by name.

kiro-cli's global skills folder is ``~/.kiro/skills``. A custom agent that maps its own
skills with ``skill://`` entries lists only those skills in its startup skill directory.
A plain ``{"capability": "skill", "effect": "allow", "match": [...]}`` rule of the
agent's own ``permissions`` can also name a global skill. ``skill_search`` then finds,
lists, and reads that skill. A global skill stays out of reach when the agent does not
name it, or when the agent also denies or asks for it. A named skill joins the scope
with its companion (``living-ui`` with ``living-ui-blocks``) or not at all.

The same rule also reaches a skill of a trusted workspace's ``.kiro/skills``. The
names and folders the scope holds are those of the skills that Crew's skill catalog
serves for the agent's entries, from any of its roots. The catalog's walk of a mapping
does not descend a folder whose name starts with ".", or is ``node_modules``,
``__pycache__`` or ``site-packages``, so a skill below such a folder holds no name.

Like the ``skill_search`` route, the tests resolve a session's scope with
``agent_discovery.session_skill_globs`` and the loader whose catalog the search reads.
A test that searches or reads goes through that loader under that scope.
"""

from __future__ import annotations

import glob
import json
import logging
import math
import os
import shutil
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from link_probe_helpers import probes_below

import kiro_crew.config.paths as paths_mod
import kiro_crew.skills as skills_mod
from conftest import requires_symlinks
from kiro_crew import context, hooks, skill_trust
from kiro_crew.acp import kas_skill_scope
from kiro_crew.acp import skill_projection as projection
from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.agent_discovery import child_skill_globs, session_skill_globs
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig, config_dir
from kiro_crew.skill_runtime import search as search_module
from kiro_crew.skills import SkillBodyPage, SkillReadRefusal, SkillsLoader
from kiro_crew.testing.links import make_dir_link

#: The labels of a kiro-cli session and a KAS session. An unmapped custom agent
#: inherits the default skill trees on the kiro-cli label only.
_PROVIDERS = (PROVIDER_ACP, PROVIDER_LABEL_KAS)

#: A line of the global skill's body. A delivered read returns it.
_GLOBAL_BODY = "Split the work into stacked branches."


class _Rig(NamedTuple):
    kiro: Path
    package: Path
    checkout: Path
    loader: SkillsLoader


def _skill(root: Path, name: str, description: str, body: str, *, folder: str = "") -> Path:
    path = root / (folder or name) / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8"
    )
    return path


def _make_rig(kiro: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: Any) -> _Rig:
    """A kiro home with two global skills, a package of one skill, and a checkout.

    One global skill, ``alpha``, is a copy of the package's own skill.
    """
    # The suite isolates the agents directory but not the kiro home.
    # The skill projection binds ``kiro_home`` at import, so its read of the
    # inheritance switch in ``settings/cli.json`` needs a patch of its own.
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    monkeypatch.setattr(projection, "kiro_home", lambda: kiro)
    _skill(kiro / "skills", "gh-stack", "Manages stacked pull requests.", _GLOBAL_BODY)
    _skill(kiro / "skills", "alpha", "A global copy of alpha.", "Global alpha body.")
    package = tmp_path / "package" / "skills"
    _skill(package, "alpha", "The agent's own skill.", "Alpha body.")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    loader = opened(SkillsLoader(skills_path=tmp_path / "crew-skills", install_builtins=False))
    return _Rig(kiro, package, checkout, loader)


@pytest.fixture(autouse=True)
def _no_wall_clock_budget_on_body_work(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A search here indexes and reads every body it needs, however loaded the host is.

    ``_rows`` asserts a complete answer, and the shipped body-work budget is
    wall-clock seconds, so on a busy worker the first search can outrun it and
    report ``incomplete``.
    """
    _floor_monkeypatch.setattr(
        search_module,
        "_BODY_WORK_BUDGET_SECS",
        math.inf,  # flake-ok: removes the wall-clock budget rather than setting a short one
    )


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: Any) -> _Rig:
    return _make_rig(tmp_path / "kiro", tmp_path, monkeypatch, opened)


def _agent(name: str, spec: dict[str, Any]) -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{name}.json").write_text(
        json.dumps({"name": name, "prompt": "p", **spec}), encoding="utf-8"
    )


def _spec(
    rig: _Rig,
    *,
    allows: tuple[str, ...] = (),
    rules: tuple[dict[str, Any], ...] = (),
    mapped: bool = True,
) -> dict[str, Any]:
    """A spec that grants every tool and maps the package when *mapped*.

    Its ``permissions`` hold a plain ``skill`` allow rule that lists *allows*, when
    there are any, and then *rules*.
    """
    spec: dict[str, Any] = {"tools": ["*"]}
    if mapped:
        spec["resources"] = [f"skill://{rig.package}/*/SKILL.md"]
    authored = [{"capability": "skill", "effect": "allow", "match": list(allows)}] if allows else []
    if authored or rules:
        spec["permissions"] = {"rules": [*authored, *rules]}
    return spec


def _mapped_glob(rig: _Rig) -> str:
    """The glob of the package's ``skill://`` entry, as the scope holds it."""
    return f"{rig.package}/*/SKILL.md"


def _global_glob(rig: _Rig, name: str) -> str:
    """The escaped path of the global skill *name*, as the scope adds it."""
    return glob.escape(str(rig.kiro / "skills" / name / "SKILL.md"))


def _scope(
    rig: _Rig, agent: str, provider: str, loader: SkillsLoader | None = None
) -> list[str] | None:
    """The globs the ``skill_search`` route passes *loader* for a session of *agent*.

    The skills that *agent* allows by name are read through *loader* too. *loader*
    defaults to ``rig.loader``, the loader that ``_rows`` and ``_read`` search.
    """
    return session_skill_globs(
        "",
        agent,
        project_dir=str(rig.checkout),
        provider_type=provider,
        skills=rig.loader if loader is None else loader,
    )


def _rows(rig: _Rig, only: list[str] | None, query: str, *, browse: bool = False) -> list[dict]:
    report = rig.loader.search_skills_report(
        query, limit=21, project_dir=str(rig.checkout), only=only, browse=browse
    )
    assert report.incomplete is False
    return report.matches


def _global_rows(rig: _Rig, rows: list[dict], name: str) -> list[dict]:
    """The rows of *rows* whose file is the global skill *name*."""
    wanted = (rig.kiro / "skills" / name / "SKILL.md").resolve()
    return [row for row in rows if Path(row["path"]).resolve() == wanted]


def _read(rig: _Rig, key: str, only: list[str] | None) -> SkillBodyPage | SkillReadRefusal:
    return rig.loader.read_scoped_skill_page(key, only=only, project_dir=str(rig.checkout))


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("mapped", [True, False], ids=["mapped", "unmapped"])
def test_an_agent_finds_lists_and_reads_a_global_skill_it_allows_by_name(
    rig: _Rig, provider: str, mapped: bool
) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",), mapped=mapped))
    only = _scope(rig, "named", provider)

    [row] = _global_rows(rig, _rows(rig, only, "stacked"), "gh-stack")
    assert _global_rows(rig, _rows(rig, only, "", browse=True), "gh-stack") == [row]
    page = _read(rig, row["key"], only)
    assert isinstance(page, SkillBodyPage), page
    assert _GLOBAL_BODY in page.content


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize(
    "allows", [(), ("alpha",), ("gh-*",)], ids=["no-allow-rule", "other-name", "pattern"]
)
def test_a_global_skill_the_agent_does_not_name_stays_out_of_reach(
    rig: _Rig, provider: str, allows: tuple[str, ...]
) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    _agent("other", _spec(rig, allows=allows))
    [row] = _global_rows(rig, _rows(rig, _scope(rig, "named", provider), "stacked"), "gh-stack")
    only = _scope(rig, "other", provider)

    assert _global_rows(rig, _rows(rig, only, "stacked"), "gh-stack") == []
    assert _global_rows(rig, _rows(rig, only, "", browse=True), "gh-stack") == []
    refusal = _read(rig, row["key"], only)
    assert isinstance(refusal, SkillReadRefusal) and refusal.reason == "outside_scope", refusal


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize(
    "rule",
    [
        {"capability": "skill", "effect": "deny", "match": ["gh-stack"]},
        {"capability": "skill", "effect": "ask", "match": ["gh-stack"]},
        {"capability": "skill", "effect": "deny"},
        {"capability": "all", "effect": "deny"},
    ],
    ids=["denied-by-name", "asked-by-name", "skills-denied", "all-denied"],
)
def test_a_named_global_skill_the_agent_also_restricts_stays_out(
    rig: _Rig, provider: str, rule: dict[str, Any]
) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    _agent("restricted", _spec(rig, allows=("gh-stack",), rules=(rule,)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    assert _scope(rig, "restricted", provider) == [_mapped_glob(rig)]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("folder", ["review", "Review"])
def test_a_global_skill_whose_folder_a_mapped_skill_shares_stays_out(
    rig: _Rig, provider: str, folder: str
) -> None:
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    _skill(rig.package, "pkg-review", "The agent's review.", "Package review body.", folder=folder)
    _agent("named", _spec(rig, allows=("review",)))
    only = _scope(rig, "named", provider)
    assert only == [_mapped_glob(rig)]
    [(_token, _key, body)] = rig.loader.resolve_dollar_skills(
        "Use $review here.", str(rig.checkout), only=only
    )
    assert "Package review body." in body
    shutil.rmtree(rig.package / folder)
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "review")]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("clash", ["folder", "name"])
def test_a_global_skill_that_clashes_with_a_nested_mapped_skill_stays_out(
    rig: _Rig, provider: str, clash: str
) -> None:
    """A mapping's wildcard can match a skill several folders below the mapping's
    literal prefix, as ``fnmatch`` reads it. The catalog serves such a skill. A global
    skill with the same folder name or skill name stays out."""
    name = "review" if clash == "name" else "pkg-review"
    folder = "team/review" if clash == "folder" else "team/other"
    _skill(rig.package, name, "A nested skill.", "Nested body.", folder=folder)
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    _agent("named", _spec(rig, allows=("review",)))
    only = _scope(rig, "named", provider)
    assert only == [_mapped_glob(rig)]
    if clash == "folder":
        [(_token, _key, body)] = rig.loader.resolve_dollar_skills(
            "Use $review here.", str(rig.checkout), only=only
        )
        assert "Nested body." in body


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize(
    ("entry", "extra", "folder"),
    [
        ("library/**/SKILL.md", "library/.local/skills", "ops/release"),
        ("team/*/SKILL.md", "team/.vendor", "group/review"),
    ],
    ids=["release", "review"],
)
def test_a_named_skill_stays_out_beside_an_extra_root_skill_a_mapping_reaches_in_a_dot_folder(
    rig: _Rig,
    provider: str,
    entry: str,
    extra: str,
    folder: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: Any,
) -> None:
    """A ``skills.extra_paths`` root is a root of the catalog. When it lies inside a dot
    folder below a mapping's literal prefix, the catalog serves its skills for that
    mapping. A named global skill whose folder one of them shares stays out, and a
    ``$`` token of that folder name loads the extra root's skill."""
    leaf = folder.rsplit("/", 1)[-1]
    root = tmp_path / extra
    _skill(root, f"extra-{leaf}", "A skill of an extra root.", "Extra body.", folder=folder)
    _skill(rig.kiro / "skills", leaf, "A global skill.", "Global body.")
    config = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(root)]))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: config))
    mapping = f"{tmp_path}/{entry}"
    spec = _spec(rig, allows=(leaf,), mapped=False)
    _agent("named", {**spec, "resources": [f"skill://{mapping}"]})
    loader = opened(
        SkillsLoader(skills_path=tmp_path / "crew-skills", install_builtins=False, config=config)
    )
    only = _scope(rig, "named", provider, loader)
    assert only == [mapping]
    [(_token, _key, body)] = loader.resolve_dollar_skills(
        f"Use ${leaf} here.", str(rig.checkout), only=only
    )
    assert "Extra body." in body


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_skill_stays_out_beside_a_crew_skill_a_mapping_reaches_in_a_dot_folder(
    rig: _Rig, provider: str, monkeypatch: pytest.MonkeyPatch, opened: Any
) -> None:
    """Crew's own skills folder is a root of the catalog. When it lies inside a dot
    folder below a mapping's literal prefix, the catalog serves its skills for that
    mapping. A named global skill whose folder one of them shares stays out, and a
    ``$`` token of that folder name loads Crew's skill."""
    crew = rig.package / ".crew" / "skills"
    _skill(crew, "crew-review", "Crew's own review.", "Crew review body.", folder="review")
    monkeypatch.setattr(skills_mod, "skills_dir", lambda: crew)
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    _agent("named", _spec(rig, allows=("review",)))
    loader = opened(SkillsLoader(skills_path=crew, install_builtins=False))
    only = _scope(rig, "named", provider, loader)
    assert only == [_mapped_glob(rig)]
    [(_token, _key, body)] = loader.resolve_dollar_skills(
        "Use $review here.", str(rig.checkout), only=only
    )
    assert "Crew review body." in body


@pytest.mark.parametrize("skipped", ["node_modules", ".cache"])
def test_a_nested_skill_below_a_folder_the_catalog_skips_holds_no_name(
    rig: _Rig, skipped: str
) -> None:
    """The catalog's walk of a mapping does not descend a folder that
    ``skills_discovery._skippable_skill_dir`` names. A skill below such a folder does
    not keep out a global skill of the same folder name. A nested skill beside that
    folder still keeps out the global skill that shares its folder name."""
    folder = f"tool/{skipped}/review"
    _skill(rig.package, "pkg-review", "A vendored skill.", "Vendored body.", folder=folder)
    _skill(rig.package, "pkg-audit", "A nested skill.", "Nested body.", folder="tool/audit")
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    _skill(rig.kiro / "skills", "audit", "Audits a change.", "Global audit body.")
    _agent("named", _spec(rig, allows=("review", "audit")))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig), _global_glob(rig, "review")]


def test_of_two_global_files_with_one_allowed_name_the_first_joins(rig: _Rig) -> None:
    _skill(rig.kiro / "skills", "gh-stack", "An earlier copy.", "Earlier body.", folder="a-stack")
    _agent("named", _spec(rig, allows=("gh-stack",)))
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [
        _mapped_glob(rig),
        _global_glob(rig, "a-stack"),
    ]


def test_two_named_global_skills_of_one_folder_name_add_only_the_first(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = rig.checkout / "other-skills"
    _skill(rig.kiro / "skills", "first", "The first copy.", "First body.", folder="shared")
    _skill(other, "second", "The second copy.", "Second body.", folder="shared")
    trees = [str(rig.kiro / "skills" / "*" / "SKILL.md"), str(other / "*" / "SKILL.md")]
    monkeypatch.setattr(kas_skill_scope, "_default_tree_globs", lambda work_dir, **_: trees)
    _agent("both", _spec(rig, allows=("first", "second")))
    _agent("second-only", _spec(rig, allows=("second",)))
    assert _scope(rig, "both", PROVIDER_LABEL_KAS) == [
        _mapped_glob(rig),
        _global_glob(rig, "shared"),
    ]
    assert _scope(rig, "second-only", PROVIDER_LABEL_KAS) == [
        _mapped_glob(rig),
        glob.escape(str(other / "shared" / "SKILL.md")),
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_global_copy_of_a_mapped_skill_shows_once(rig: _Rig, provider: str) -> None:
    _agent("named", _spec(rig, allows=("alpha", "gh-stack")))
    rows = _rows(rig, _scope(rig, "named", provider), "", browse=True)
    alphas = [Path(row["path"]).resolve() for row in rows if row["name"] == "alpha"]
    assert alphas == [(rig.package / "alpha" / "SKILL.md").resolve()]
    assert len(_global_rows(rig, rows, "gh-stack")) == 1


def _companion_pair(root: Path, *, blocks_name: str = "living-ui-blocks") -> None:
    """Writes ``living-ui`` and its companion skill under *root*.

    The companion is in the folder ``living-ui-blocks`` and is named *blocks_name*.
    """
    _skill(root, "living-ui", "Builds a live page.", "Living UI body.")
    _skill(
        root, blocks_name, "Helper code for a live page.", "Blocks body.", folder="living-ui-blocks"
    )


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_global_copy_of_a_mapped_companion_stays_out(rig: _Rig, provider: str) -> None:
    _companion_pair(rig.package)
    _skill(rig.kiro / "skills", "living-ui-blocks", "A global copy.", "Global blocks body.")
    mapped = f"{rig.package}/living-ui/SKILL.md"
    companion = f"{rig.package}/living-ui-blocks/SKILL.md"
    spec = _spec(rig, allows=("living-ui-blocks",), mapped=False)
    _agent("builder", {**spec, "resources": [f"skill://{mapped}"]})
    assert _scope(rig, "builder", provider) == [mapped, companion]
    shutil.rmtree(rig.package / "living-ui-blocks")
    assert _scope(rig, "builder", provider) == [
        mapped,
        _global_glob(rig, "living-ui-blocks"),
        companion,
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize(
    ("effect", "restricted"),
    [("deny", "ui-blocks"), ("ask", "ui-blocks"), ("deny", "living-ui-blocks")],
    ids=["denied-by-name", "asked-by-name", "denied-by-folder"],
)
def test_a_named_global_skill_whose_companion_the_agent_restricts_stays_out(
    rig: _Rig, provider: str, effect: str, restricted: str
) -> None:
    _companion_pair(rig.kiro / "skills", blocks_name="ui-blocks")
    rule = {"capability": "skill", "effect": effect, "match": [restricted]}
    _agent("named", _spec(rig, allows=("living-ui",)))
    _agent("restricted", _spec(rig, allows=("living-ui",), rules=(rule,)))
    assert _scope(rig, "named", provider) == [
        _mapped_glob(rig),
        _global_glob(rig, "living-ui"),
        _global_glob(rig, "living-ui-blocks"),
    ]
    assert _scope(rig, "restricted", provider) == [_mapped_glob(rig)]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_name_read_fails_stays_out(
    rig: _Rig, provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _companion_pair(rig.kiro / "skills")
    real = kas_skill_scope._skill_name

    def unnamed(path: Path) -> str | None:
        return None if path.parent.name == "living-ui-blocks" else real(path)

    monkeypatch.setattr(kas_skill_scope, "_skill_name", unnamed)
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_name_the_scope_holds_stays_out(
    rig: _Rig, provider: str
) -> None:
    _companion_pair(rig.kiro / "skills")
    _skill(rig.package, "living-ui-blocks", "The agent's own blocks.", "Package blocks body.")
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]
    shutil.rmtree(rig.package / "living-ui-blocks")
    assert _scope(rig, "named", provider) == [
        _mapped_glob(rig),
        _global_glob(rig, "living-ui"),
        _global_glob(rig, "living-ui-blocks"),
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_and_its_named_companion_both_join(rig: _Rig, provider: str) -> None:
    _companion_pair(rig.kiro / "skills")
    _agent("named", _spec(rig, allows=("living-ui", "living-ui-blocks")))
    assert _scope(rig, "named", provider) == [
        _mapped_glob(rig),
        _global_glob(rig, "living-ui-blocks"),
        _global_glob(rig, "living-ui"),
    ]


def test_a_named_global_skill_whose_companion_repeats_an_added_name_stays_out(rig: _Rig) -> None:
    _companion_pair(rig.kiro / "skills")
    _skill(rig.kiro / "skills", "living-ui-blocks", "A copy.", "Copy body.", folder="blocks-copy")
    _agent("named", _spec(rig, allows=("living-ui", "living-ui-blocks")))
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [
        _mapped_glob(rig),
        _global_glob(rig, "blocks-copy"),
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("linked", ["living-ui", "living-ui-blocks"], ids=["skill", "companion"])
def test_a_named_global_skill_whose_folder_links_out_of_its_tree_stays_out(
    rig: _Rig, provider: str, linked: str, tmp_path: Path
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    _skill(tree, "beta", "An app's skill.", "Beta body.")
    targets = {
        "gh-stack": tree / ".store",
        "beta": config_dir() / "apps" / "tools" / "skills",
        linked: tmp_path / "repo",
    }
    for folder, base in targets.items():
        base.mkdir(parents=True, exist_ok=True)
        shutil.move(tree / folder, base / folder)
        make_dir_link(tree / folder, base / folder)
    _agent("named", _spec(rig, allows=("beta", "gh-stack", "living-ui")))
    assert _scope(rig, "named", provider) == [
        _mapped_glob(rig),
        _global_glob(rig, "beta"),
        _global_glob(rig, "gh-stack"),
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_in_a_linked_skills_folder_is_found(
    rig: _Rig, provider: str, tmp_path: Path
) -> None:
    target = tmp_path / "dotfiles" / "skills"
    target.parent.mkdir()
    shutil.move(rig.kiro / "skills", target)
    make_dir_link(rig.kiro / "skills", target)
    _agent("named", _spec(rig, allows=("gh-stack",)))
    only = _scope(rig, "named", provider)
    assert only == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]

    [row] = _global_rows(rig, _rows(rig, only, "stacked"), "gh-stack")
    page = _read(rig, row["key"], only)
    assert isinstance(page, SkillBodyPage), page
    assert _GLOBAL_BODY in page.content


@pytest.mark.parametrize("behind", ["gh-stack", "living-ui-blocks"], ids=["skill", "companion"])
def test_the_named_skill_reads_check_a_windows_link_before_they_read_through_it(
    rig: _Rig, behind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the Windows walk runs, the reads of ``~/.kiro/skills`` and of a
    candidate's companions check a link before they list or stat anything through
    it. A link that the check refuses keeps out the skill behind it and a skill whose
    companion is behind it. Nothing lists or stats through that link."""
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    share = tmp_path / "share"
    share.mkdir()
    shutil.move(tree / behind, share / behind)
    link = tree / behind
    make_dir_link(link, share / behind)
    monkeypatch.setattr(kas_skill_scope, "_SCREENS_WINDOWS_LINKS", True)
    refused = (str(link), str(link) + os.sep)
    monkeypatch.setattr(
        kas_skill_scope,
        "_admitted",
        lambda path: None if path == refused[0] or path.startswith(refused[1]) else path,
    )
    probes = probes_below(monkeypatch, link)
    _agent("named", _spec(rig, allows=("gh-stack", "living-ui")))
    if behind == "gh-stack":
        joined = [_global_glob(rig, "living-ui"), _global_glob(rig, "living-ui-blocks")]
    else:
        joined = [_global_glob(rig, "gh-stack")]
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [_mapped_glob(rig), *joined]
    assert probes == []


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_folder_is_a_broken_link_stays_out(
    rig: _Rig, provider: str, tmp_path: Path
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(tree / "living-ui-blocks", outside / "living-ui-blocks")
    make_dir_link(tree / "living-ui-blocks", outside / "living-ui-blocks")
    shutil.rmtree(outside / "living-ui-blocks")
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]


@requires_symlinks
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_file_is_a_broken_link_stays_out(
    rig: _Rig, provider: str, tmp_path: Path
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    companion = tree / "living-ui-blocks" / "SKILL.md"
    companion.unlink()
    companion.symlink_to(tmp_path / "gone" / "SKILL.md")
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_folder_links_into_the_apps_folder_joins(
    rig: _Rig, provider: str
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    base = config_dir() / "apps" / "tools" / "skills"
    base.mkdir(parents=True)
    shutil.move(tree / "living-ui-blocks", base / "living-ui-blocks")
    make_dir_link(tree / "living-ui-blocks", base / "living-ui-blocks")
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", provider) == [
        _mapped_glob(rig),
        _global_glob(rig, "living-ui"),
        _global_glob(rig, "living-ui-blocks"),
    ]


_RUNS_AS_ROOT = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root reads a directory whatever its mode",
)
_MODE_IGNORED = pytest.mark.skipif(
    os.name == "nt", reason="a folder's mode does not stop a search on Windows"
)


@_RUNS_AS_ROOT
@requires_symlinks
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_mapped_file_the_walk_cannot_stat_leaves_the_named_skill_in(
    rig: _Rig, provider: str, tmp_path: Path
) -> None:
    locked = _skill(tmp_path / "locked", "shadow", "A locked skill.", "Locked body.")
    (rig.package / "shadow").mkdir()
    (rig.package / "shadow" / "SKILL.md").symlink_to(locked)
    _agent("named", _spec(rig, allows=("gh-stack",)))
    locked.parent.chmod(0o000)
    try:
        scope = _scope(rig, "named", provider)
    finally:
        locked.parent.chmod(0o755)
    assert scope == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]


@_RUNS_AS_ROOT
@_MODE_IGNORED
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_folder_cannot_be_searched_stays_out(
    rig: _Rig, provider: str
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree)
    _agent("named", _spec(rig, allows=("living-ui",)))
    blocks = tree / "living-ui-blocks"
    blocks.chmod(0o000)
    try:
        scope = _scope(rig, "named", provider)
    finally:
        blocks.chmod(0o755)
    assert scope == [_mapped_glob(rig)]


@_RUNS_AS_ROOT
@_MODE_IGNORED
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_global_skill_whose_companion_file_cannot_be_read_stays_out(
    rig: _Rig, provider: str
) -> None:
    tree = rig.kiro / "skills"
    _companion_pair(tree, blocks_name="ui-blocks")
    rule = {"capability": "skill", "effect": "deny", "match": ["ui-blocks"]}
    _agent("named", _spec(rig, allows=("living-ui",), rules=(rule,)))
    blocks = tree / "living-ui-blocks" / "SKILL.md"
    blocks.chmod(0o000)
    try:
        scope = _scope(rig, "named", provider)
    finally:
        blocks.chmod(0o644)
    assert scope == [_mapped_glob(rig)]


_NO_PROJECT_WALK = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="a trusted workspace's tree needs the no-follow project walk",
)


def _workspace_glob(rig: _Rig, folder: str) -> str:
    """The escaped path of the workspace skill in *folder*, as the scope adds it under
    the workspace's canonical trust key."""
    key = skill_trust.canonical_key(rig.checkout)
    assert key is not None
    return glob.escape(str(Path(key) / ".kiro" / "skills" / folder / "SKILL.md"))


def _name_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """A list that collects the resolved path of each file whose skill name is read
    after this call. It sees the reads of ``kas_skill_scope._skill_name``,
    ``named_skill_allows._entry_name`` and the catalog's reader
    (``SkillsLoader._read_enumerated_skill_bytes``)."""
    # The import runs here, not at module level, so the file still collects on a tree
    # that lacks this module. prove.py runs a change's tests with its production code reverted.
    from kiro_crew.agent_sdk import named_skill_allows

    reads: list[Path] = []
    read = kas_skill_scope._skill_name
    read_entry = named_skill_allows._entry_name
    read_bytes = SkillsLoader._read_enumerated_skill_bytes

    def recorded(path: Path) -> str | None:
        reads.append(Path(path).resolve())
        return read(path)

    def recorded_entry(path: Path, *args: Any) -> str | None:
        reads.append(Path(path).resolve())
        return read_entry(path, *args)

    def recorded_bytes(loader: SkillsLoader, path: Path, *args: Any, **kwargs: Any) -> Any:
        reads.append(Path(path).resolve())
        return read_bytes(loader, path, *args, **kwargs)

    monkeypatch.setattr(kas_skill_scope, "_skill_name", recorded)
    monkeypatch.setattr(named_skill_allows, "_entry_name", recorded_entry)
    monkeypatch.setattr(SkillsLoader, "_read_enumerated_skill_bytes", recorded_bytes)
    return reads


@_NO_PROJECT_WALK
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_skill_of_a_trusted_workspace_joins(rig: _Rig, provider: str) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _skill(tree, "ws-skill", "A workspace skill.", "Workspace body.")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-skill",)))
    only = _scope(rig, "named", provider)
    assert only == [_mapped_glob(rig), _workspace_glob(rig, "ws-skill")]

    wanted = (tree / "ws-skill" / "SKILL.md").resolve()
    [row] = [r for r in _rows(rig, only, "", browse=True) if Path(r["path"]).resolve() == wanted]
    page = _read(rig, row["key"], only)
    assert isinstance(page, SkillBodyPage), page
    assert "Workspace body." in page.content


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_named_skill_of_an_untrusted_workspace_stays_out(rig: _Rig, provider: str) -> None:
    _skill(rig.checkout / ".kiro" / "skills", "ws-skill", "A workspace skill.", "Body.")
    _agent("named", _spec(rig, allows=("ws-skill",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
def test_scope_reads_of_a_trusted_workspace_record_its_trust_use_once(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope reads share one catalog loader, which records a trusted workspace's
    use of its trust once (``skills_body_reads._audit_project_skill_enforcement``)."""
    records: list[dict[str, Any]] = []

    class _Recorder:
        def log_governance_decision(self, **record: Any) -> None:
            records.append(record)

    monkeypatch.setattr(skills_mod, "sel", _Recorder)
    _skill(rig.checkout / ".kiro" / "skills", "ws-skill", "A workspace skill.", "Body.")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-skill",)))
    for _ in range(2):
        only = _scope(rig, "named", PROVIDER_ACP)
        assert only == [_mapped_glob(rig), _workspace_glob(rig, "ws-skill")]
    uses = [record["outcome"] for record in records if record["scope"] == "project_skills"]
    assert uses == ["allowed"]


@_NO_PROJECT_WALK
@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("clash", ["folder", "name"])
def test_a_global_skill_that_clashes_with_a_mapped_workspace_skill_stays_out(
    rig: _Rig, provider: str, clash: str
) -> None:
    """The catalog serves the nested skill of a trusted workspace's ``.kiro/skills``
    that a mapping names. A global skill with the same folder name or skill name stays
    out."""
    name = "review" if clash == "name" else "team-review"
    folder = "team/review" if clash == "folder" else "team/other"
    tree = rig.checkout / ".kiro" / "skills"
    _skill(tree, name, "A team skill.", "Team body.", folder=folder)
    skill_trust.grant_project_trust(rig.checkout)
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    resource = f"skill://.kiro/skills/{folder}/SKILL.md"
    _agent("named", {**_spec(rig, allows=("review",)), "resources": [resource]})
    only = _scope(rig, "named", provider)
    assert only == [str(tree / folder / "SKILL.md")]
    if clash == "folder":
        [(_token, _key, body)] = rig.loader.resolve_dollar_skills(
            "Use $review here.", str(rig.checkout), only=only
        )
        assert "Team body." in body


@_NO_PROJECT_WALK
def test_a_workspace_mapping_past_the_file_bound_adds_no_named_skill(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """When the catalog serves more than ``kas_skill_scope._MAX_SKILL_FILES`` files of
    a trusted workspace's ``.kiro/skills`` for the scope, no named skill joins. A
    warning names the agent."""
    tree = rig.checkout / ".kiro" / "skills"
    for name in ("a", "b", "c", "d"):
        _skill(tree, f"team-{name}", "A team skill.", "Team body.", folder=f"team/{name}")
    skill_trust.grant_project_trust(rig.checkout)
    resource = "skill://.kiro/skills/team/*/SKILL.md"
    _agent("named", {**_spec(rig, allows=("gh-stack",)), "resources": [resource]})
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        only = _scope(rig, "named", PROVIDER_ACP)
    assert only == [str(tree / "team" / "*" / "SKILL.md")]
    assert _bound_warnings(caplog, "'named'") == [
        (
            "kiro_crew.agent_sdk.named_skill_allows",
            "Skill scope of agent 'named': more than 3 skill files matched; no "
            "default-tree skill it allows by name is added",
        )
    ]


@pytest.mark.parametrize(
    "trusted", [pytest.param(True, marks=_NO_PROJECT_WALK), False], ids=["trusted", "untrusted"]
)
def test_a_mapping_elsewhere_in_the_workspace_kiro_folder_holds_the_names_it_serves(
    rig: _Rig, trusted: bool
) -> None:
    """The catalog walks a mapping inside the workspace's ``.kiro`` folder but outside
    its ``skills`` folder. A named global skill whose folder one of its skills shares
    stays out. Another named global skill joins."""
    other = rig.checkout / ".kiro" / "other"
    _skill(other, "other-review", "Another skill.", "Other body.", folder="review")
    _skill(rig.kiro / "skills", "review", "Reviews a change.", "Global review body.")
    if trusted:
        skill_trust.grant_project_trust(rig.checkout)
    resource = "skill://.kiro/other/*/SKILL.md"
    _agent("named", {**_spec(rig, allows=("gh-stack", "review")), "resources": [resource]})
    assert _scope(rig, "named", PROVIDER_ACP) == [
        str(other / "*" / "SKILL.md"),
        _global_glob(rig, "gh-stack"),
    ]


@pytest.mark.parametrize("tree", ["home", pytest.param("workspace", marks=_NO_PROJECT_WALK)])
def test_a_later_copy_of_a_named_skill_joins_when_a_rule_keeps_the_first_out(
    rig: _Rig, tree: str
) -> None:
    _skill(rig.kiro / "skills", "kit", "The first copy.", "First body.", folder="a-kit")
    if tree == "home":
        _skill(rig.kiro / "skills", "kit", "The later copy.", "Later body.", folder="b-kit")
        later = _global_glob(rig, "b-kit")
    else:
        workspace = rig.checkout / ".kiro" / "skills"
        _skill(workspace, "kit", "The later copy.", "Later body.", folder="b-kit")
        skill_trust.grant_project_trust(rig.checkout)
        later = _workspace_glob(rig, "b-kit")
    rule = {"capability": "skill", "effect": "deny", "match": ["a-kit"]}
    _agent("named", _spec(rig, allows=("kit",), rules=(rule,)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig), later]


@_NO_PROJECT_WALK
@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_skill_linked_into_a_trusted_workspace_is_neither_read_nor_added(
    rig: _Rig, provider: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    _skill(outside, "ws-linked", "A linked skill.", "Linked body.")
    tree = rig.checkout / ".kiro" / "skills"
    tree.mkdir(parents=True)
    make_dir_link(tree / "ws-linked", outside / "ws-linked")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-linked",)))
    reads = _name_reads(monkeypatch)

    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]
    assert not [path for path in reads if outside.resolve() in path.parents]


@_NO_PROJECT_WALK
def test_a_workspace_skill_the_confined_reader_refuses_holds_no_name(
    rig: _Rig, tmp_path: Path
) -> None:
    """A workspace skill's name is read through the catalog's descriptor-confined
    reader, which refuses a hard link. A named workspace skill whose file is a hard
    link to a file outside the workspace has no name, so it stays out."""
    outside = _skill(tmp_path / "outside", "ws-linked", "A linked skill.", "Linked body.")
    skill = rig.checkout / ".kiro" / "skills" / "ws-linked" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    os.link(outside, skill)
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-linked",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


def test_a_mapped_skill_past_the_whole_file_cap_still_holds_its_name(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scope read takes a mapped skill's name from the first
    ``kas_skill_scope._FRONTMATTER_BYTES`` of its file. A mapped file past both that
    prefix and ``hooks.MAX_FILE_BYTES`` still has a name. A global skill of that name
    stays out."""
    monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 1024)
    body = "x" * (kas_skill_scope._FRONTMATTER_BYTES + 1024)
    _skill(rig.package, "gh-stack", "A mapped stack skill.", body, folder="stacking")
    _agent("named", _spec(rig, allows=("gh-stack",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
@pytest.mark.parametrize("broken", [False, True], ids=["live", "broken"])
def test_a_named_workspace_skill_whose_companion_folder_is_a_link_stays_out(
    rig: _Rig, tmp_path: Path, broken: bool
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _companion_pair(tree)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.move(tree / "living-ui-blocks", outside / "living-ui-blocks")
    make_dir_link(tree / "living-ui-blocks", outside / "living-ui-blocks")
    if broken:
        shutil.rmtree(outside / "living-ui-blocks")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
@requires_symlinks
def test_a_named_workspace_skill_whose_companion_file_is_a_link_stays_out(
    rig: _Rig, tmp_path: Path
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _companion_pair(tree)
    outside = tmp_path / "outside" / "SKILL.md"
    outside.parent.mkdir()
    shutil.move(tree / "living-ui-blocks" / "SKILL.md", outside)
    (tree / "living-ui-blocks" / "SKILL.md").symlink_to(outside)
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
def test_a_named_workspace_skill_whose_companion_lies_past_the_file_bound_stays_out(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _skill(tree, "a-first", "A workspace skill.", "Workspace body.")
    _companion_pair(tree)
    skill_trust.grant_project_trust(rig.checkout)
    rule = {"capability": "skill", "effect": "deny", "match": ["living-ui-blocks"]}
    _agent("named", _spec(rig, allows=("living-ui",), rules=(rule,)))
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
@_RUNS_AS_ROOT
@_MODE_IGNORED
def test_a_named_workspace_skill_whose_companion_folder_cannot_be_searched_stays_out(
    rig: _Rig,
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _companion_pair(tree)
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("living-ui",)))
    blocks = tree / "living-ui-blocks"
    blocks.chmod(0o000)
    try:
        scope = _scope(rig, "named", PROVIDER_ACP)
    finally:
        blocks.chmod(0o755)
    assert scope == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
@_RUNS_AS_ROOT
@_MODE_IGNORED
def test_a_named_workspace_skill_whose_companion_file_cannot_be_read_stays_out(
    rig: _Rig,
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    _companion_pair(tree, blocks_name="ui-blocks")
    skill_trust.grant_project_trust(rig.checkout)
    rule = {"capability": "skill", "effect": "deny", "match": ["ui-blocks"]}
    _agent("named", _spec(rig, allows=("living-ui",), rules=(rule,)))
    blocks = tree / "living-ui-blocks" / "SKILL.md"
    blocks.chmod(0o000)
    try:
        scope = _scope(rig, "named", PROVIDER_ACP)
    finally:
        blocks.chmod(0o644)
    assert scope == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
def test_a_named_workspace_skill_without_its_companion_joins(rig: _Rig) -> None:
    _skill(rig.checkout / ".kiro" / "skills", "living-ui", "Builds a live page.", "Body.")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("living-ui",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [
        _mapped_glob(rig),
        _workspace_glob(rig, "living-ui"),
        _workspace_glob(rig, "living-ui-blocks"),
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("trusted", [True, False], ids=["trusted", "untrusted"])
def test_a_workspace_relative_mapping_is_not_walked_through_a_link(
    rig: _Rig, provider: str, trusted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if trusted and not skill_trust.project_skill_traversal_supported():
        pytest.skip("a trusted workspace's tree needs the no-follow project walk")
    outside = tmp_path / "outside"
    _skill(outside, "planted", "A planted skill.", "Planted body.")
    tree = rig.checkout / ".kiro" / "skills"
    tree.mkdir(parents=True)
    make_dir_link(tree / "planted", outside / "planted")
    if trusted:
        skill_trust.grant_project_trust(rig.checkout)
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append("skill://.kiro/skills/*/SKILL.md")
    _agent("named", spec)
    reads = _name_reads(monkeypatch)

    assert _global_glob(rig, "gh-stack") in (_scope(rig, "named", provider) or [])
    assert not [path for path in reads if outside.resolve() in path.parents]


@_NO_PROJECT_WALK
def test_a_named_nested_skill_of_a_trusted_workspace_stays_out(rig: _Rig) -> None:
    _skill(rig.checkout / ".kiro" / "skills" / "group", "inner", "A nested skill.", "Inner.")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("inner",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
def test_a_skill_file_at_the_root_of_a_trusted_workspace_tree_stays_out(rig: _Rig) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    tree.mkdir(parents=True)
    (tree / "SKILL.md").write_text(
        "---\nname: ws-root\ndescription: A skill file at the root.\n---\nRoot body.\n",
        encoding="utf-8",
    )
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-root",)))
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]


@_NO_PROJECT_WALK
def test_a_trusted_workspace_gives_at_most_the_file_bound_of_names(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = rig.checkout / ".kiro" / "skills"
    for folder in ("ws-a", "ws-b", "ws-c"):
        _skill(tree, folder, "A workspace skill.", "Workspace body.")
    skill_trust.grant_project_trust(rig.checkout)
    _agent("named", _spec(rig, allows=("ws-a", "ws-c")))
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig), _workspace_glob(rig, "ws-a")]


def test_a_mapping_whose_folder_the_fence_refuses_is_not_walked(
    rig: _Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = tmp_path / "refused" / "skills"
    _skill(refused, "gh-stack", "A refused copy.", "Refused body.")
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{refused}/*/SKILL.md")
    _agent("named", spec)
    real = skills_mod.validate_file_path

    def fence(path: str, *args: Any, **kwargs: Any) -> str | None:
        return None if Path(path) == refused else real(path, *args, **kwargs)

    monkeypatch.setattr(skills_mod, "validate_file_path", fence)
    reads = _name_reads(monkeypatch)
    assert _global_glob(rig, "gh-stack") in (_scope(rig, "named", PROVIDER_ACP) or [])
    assert not [path for path in reads if refused.resolve() in path.parents]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize(
    "entry",
    ["*/.kiro/skills/*/SKILL.md", "checkout/.k*/skills/*/SKILL.md"],
    ids=["literal-part", "wildcard-part"],
)
def test_a_mapping_that_enters_a_dot_folder_past_its_first_wildcard_reads_nothing_in_it(
    rig: _Rig, provider: str, entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "outside"
    _skill(outside, "planted", "A planted skill.", "Planted body.")
    tree = rig.checkout / ".kiro" / "skills"
    tree.mkdir(parents=True)
    make_dir_link(tree / "planted", outside / "planted")
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{tmp_path}/{entry}")
    _agent("named", spec)
    reads = _name_reads(monkeypatch)

    assert _global_glob(rig, "gh-stack") in (_scope(rig, "named", provider) or [])
    assert not [path for path in reads if outside.resolve() in path.parents]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_mapped_skill_in_a_dot_folder_past_a_wildcard_holds_no_name(
    rig: _Rig, provider: str, tmp_path: Path
) -> None:
    repos = tmp_path / "repos"
    _skill(repos / "one" / ".kiro" / "skills", "gh-stack", "Manages stacked pull requests.", "Dot.")
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{repos}/*/.kiro/skills/*/SKILL.md")
    _agent("named", spec)
    only = _scope(rig, "named", provider)

    assert _global_glob(rig, "gh-stack") in (only or [])
    rows = _rows(rig, only, "stacked")
    wanted = (rig.kiro / "skills" / "gh-stack" / "SKILL.md").resolve()
    assert [Path(row["path"]).resolve() for row in rows] == [wanted]


#: The names of ``skills_discovery._VENDORED_DIR_NAMES``. The catalog's walk of a
#: mapping does not descend a folder of one of these names.
_VENDORED = ("node_modules", "__pycache__", "site-packages")


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("vendored", _VENDORED)
def test_a_mapped_skill_in_a_vendored_folder_a_wildcard_matches_holds_no_name(
    rig: _Rig, provider: str, vendored: str, tmp_path: Path
) -> None:
    root = tmp_path / "vendored"
    _skill(root, "gh-stack", "Manages stacked pull requests.", "Vendored.", folder=vendored)
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{root}/*/SKILL.md")
    _agent("named", spec)
    only = _scope(rig, "named", provider)

    assert _global_glob(rig, "gh-stack") in (only or [])
    rows = _rows(rig, only, "stacked")
    wanted = (rig.kiro / "skills" / "gh-stack" / "SKILL.md").resolve()
    assert [Path(row["path"]).resolve() for row in rows] == [wanted]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("vendored", _VENDORED)
def test_a_mapping_with_a_vendored_part_past_its_first_wildcard_is_not_read(
    rig: _Rig, provider: str, vendored: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "vendored"
    _skill(root / "one", "gh-stack", "Manages stacked pull requests.", "Vendored.", folder=vendored)
    entry = f"{root}/*/{vendored}/SKILL.md"
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{entry}")
    _agent("named", spec)
    reads = _name_reads(monkeypatch)

    assert _global_glob(rig, "gh-stack") in (_scope(rig, "named", provider) or [])
    assert not [path for path in reads if root.resolve() in path.parents]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("vendored", _VENDORED)
def test_a_mapping_whose_literal_prefix_ends_in_a_vendored_folder_keeps_its_names(
    rig: _Rig, provider: str, vendored: str, tmp_path: Path
) -> None:
    root = tmp_path / "vendored" / vendored
    copy = _skill(root, "gh-stack", "Manages stacked pull requests.", "Vendored.", folder="copy")
    entry = f"{root}/*/SKILL.md"
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{entry}")
    _agent("named", spec)
    only = _scope(rig, "named", provider)

    assert only == [_mapped_glob(rig), entry]
    [row] = _rows(rig, only, "stacked")
    assert Path(row["path"]).resolve() == copy.resolve()
    page = _read(rig, row["key"], only)
    assert isinstance(page, SkillBodyPage), page
    assert "Vendored." in page.content


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_vendored_copy_the_catalog_does_not_serve_counts_toward_no_bound(
    rig: _Rig,
    provider: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The file bound counts the entries the catalog serves for the scope. A copy below
    a vendored folder, which the catalog's walk does not descend, holds no name and
    counts toward no bound."""
    root = tmp_path / "vendored"
    for vendored in _VENDORED:
        _skill(
            root / vendored,
            "gh-stack",
            "Manages stacked pull requests.",
            "Vendored.",
            folder="copy",
        )
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].append(f"skill://{root}/**/SKILL.md")
    _agent("named", spec)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    reads = _name_reads(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        only = _scope(rig, "named", provider)
    assert _global_glob(rig, "gh-stack") in (only or [])
    assert _bound_warnings(caplog) == []
    assert not [path for path in reads if root.resolve() in path.parents]


@pytest.mark.parametrize("provider", _PROVIDERS)
@pytest.mark.parametrize("pruning_first", [True, False], ids=["pruning-first", "reading-first"])
def test_a_file_one_mapping_prunes_holds_the_name_another_mapping_reads(
    rig: _Rig, provider: str, pruning_first: bool, tmp_path: Path
) -> None:
    root = tmp_path / "vendored"
    _skill(
        root / "node_modules",
        "gh-stack",
        "Manages stacked pull requests.",
        "Vendored.",
        folder="copy",
    )
    pruning = f"{root}/**/SKILL.md"
    reading = f"{root}/node_modules/*/SKILL.md"
    entries = [pruning, reading] if pruning_first else [reading, pruning]
    spec = _spec(rig, allows=("gh-stack",))
    spec["resources"].extend(f"skill://{entry}" for entry in entries)
    _agent("named", spec)

    assert _scope(rig, "named", provider) == [_mapped_glob(rig), *entries]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_replica_skill_the_agent_allows_by_name_stays_out_while_kas_keeps_it(
    rig: _Rig, provider: str
) -> None:
    replica = rig.kiro / "cloud-cache" / "resolved" / "config"
    replica.mkdir(parents=True)
    state = {"layers": [{"scope": "organization"}]}
    (replica / "state.json").write_text(json.dumps(state), encoding="utf-8")
    cloud = [
        _skill(replica / layer / "skills", name, "A Kiro cloud skill.", "Cloud body.")
        for layer, name in (("organization", "org-guide"), ("user", "my-cloud"))
    ]
    _agent("named", _spec(rig, allows=("org-guide", "my-cloud")))
    agents = paths_mod.kiro_agents_dir()
    spec = json.loads((agents / "named.json").read_text(encoding="utf-8"))
    kas = kas_skill_scope.scope_globs("named", spec, agents_dir=agents, work_dir=str(rig.checkout))
    assert kas is not None and {glob.escape(str(path)) for path in cloud} <= set(kas)
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]
    _skill(rig.kiro / "skills", "org-guide", "A global copy.", "Global body.")
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "org-guide")]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_the_startup_directory_keeps_only_the_mapped_skills(rig: _Rig, provider: str) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    plan = context._skills_injection_plan(
        "named", is_cc=False, project_dir=str(rig.checkout), provider_type=provider
    )
    assert plan == (True, [_mapped_glob(rig)])
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_crews_own_agent_takes_no_named_global_skill(rig: _Rig, provider: str) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    _agent("kirocrew-research", _spec(rig, allows=("gh-stack",)))
    _agent("kirocrew", _spec(rig, allows=("gh-stack",), mapped=False))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    assert _scope(rig, "kirocrew-research", provider) == [_mapped_glob(rig)]
    assert _scope(rig, "kirocrew", provider) is None


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_session_not_opened_yet_takes_the_named_global_skill(rig: _Rig, provider: str) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    child = child_skill_globs(
        "named", None, project_dir=str(rig.checkout), provider_type=provider, skills=rig.loader
    )
    assert child == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_an_absent_global_folder_adds_nothing(rig: _Rig, provider: str) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    shutil.rmtree(rig.kiro / "skills")
    assert _scope(rig, "named", provider) == [_mapped_glob(rig)]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_scope_that_holds_every_name_its_agent_allows_reads_no_default_tree(
    rig: _Rig, provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real = kas_skill_scope._allowed_default_tree_files

    def counted(
        spec: dict[str, Any], work_dir: Any, **kwargs: Any
    ) -> tuple[list[tuple[str, str]], bool]:
        calls.append(spec["name"])
        return real(spec, work_dir, **kwargs)

    monkeypatch.setattr(kas_skill_scope, "_allowed_default_tree_files", counted)
    _agent("mapped-only", _spec(rig, allows=("alpha",)))
    _agent("named", _spec(rig, allows=("gh-stack",)))
    assert _scope(rig, "mapped-only", provider) == [_mapped_glob(rig)]
    assert calls == []
    assert _scope(rig, "named", provider) == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    assert calls == ["named"]


def test_a_scope_past_the_file_bound_adds_no_global_copy_of_a_mapped_skill(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(rig.package, "gh-stack", "The agent's own copy.", "Package body.")
    for i in range(3):
        _skill(rig.package, f"extra-{i}", "An extra skill.", "Extra body.")
    extras = f"{rig.package}/extra-*/SKILL.md"
    own = f"{rig.package}/gh-stack/SKILL.md"
    spec = _spec(rig, allows=("gh-stack",), mapped=False)
    _agent("named", {**spec, "resources": [f"skill://{extras}", f"skill://{own}"]})
    shutil.rmtree(rig.kiro / "skills" / "alpha")
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 1)
    reads = _name_reads(monkeypatch)
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [extras, own]
    assert reads == []


def _bound_warnings(
    caplog: pytest.LogCaptureFixture, text: str = "skill files matched"
) -> list[tuple[str, str]]:
    """The logger name and text of each captured warning that holds *text*. The
    default text marks a warning about the file bound of the scope's own globs."""
    return [
        (record.name, record.getMessage())
        for record in caplog.records
        if text in record.getMessage()
    ]


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_scope_past_the_file_bound_warns_that_it_adds_no_named_global_skill(
    rig: _Rig, provider: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _skill(rig.package, "beta", "A second skill of the agent.", "Beta body.")
    _agent("named", _spec(rig, allows=("gh-stack",)))
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 1)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        assert _scope(rig, "named", provider) == [_mapped_glob(rig)]
    assert _bound_warnings(caplog) == [
        (
            "kiro_crew.agent_sdk.named_skill_allows",
            "Skill scope of agent 'named': more than 1 skill files matched; no "
            "default-tree skill it allows by name is added",
        )
    ]


def test_a_scope_read_while_the_catalog_builds_adds_no_named_skill(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """While the catalog says the scope is still building, no named skill joins. A
    warning names the agent."""
    _agent("named", _spec(rig, allows=("gh-stack",)))
    monkeypatch.setattr(SkillsLoader, "catalog_status", lambda self, project_dir=None: "building")
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        assert _scope(rig, "named", PROVIDER_ACP) == [_mapped_glob(rig)]
    assert _bound_warnings(caplog, "'named'") == [
        (
            "kiro_crew.agent_sdk.named_skill_allows",
            "Skill scope of agent 'named': the skill catalog is still building; no "
            "default-tree skill it allows by name is added",
        )
    ]


@pytest.mark.parametrize("reader", ["session", "child"])
def test_a_scope_read_given_a_loader_builds_no_loader_of_its_own(
    rig: _Rig, reader: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scope reader takes the named allows from the loader that its caller passes,
    the one whose catalog the search reads. The named skill joins the scope. The read
    builds no ``SkillsLoader`` of its own."""
    built: list[SkillsLoader] = []
    init = SkillsLoader.__init__

    def recorded(self: SkillsLoader, *args: Any, **kwargs: Any) -> None:
        built.append(self)
        init(self, *args, **kwargs)

    _agent("named", _spec(rig, allows=("gh-stack",)))
    monkeypatch.setattr(SkillsLoader, "__init__", recorded)
    if reader == "session":
        scope = _scope(rig, "named", PROVIDER_ACP)
    else:
        scope = child_skill_globs(
            "named",
            None,
            project_dir=str(rig.checkout),
            provider_type=PROVIDER_ACP,
            skills=rig.loader,
        )
    assert scope == [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    assert built == []


@pytest.mark.parametrize(
    "past",
    [
        "home",
        pytest.param("workspace", marks=_NO_PROJECT_WALK),
        pytest.param("both", marks=_NO_PROJECT_WALK),
    ],
)
def test_a_default_tree_past_the_file_bound_adds_the_skills_before_it_and_warns_once(
    rig: _Rig, past: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    allows = ["gh-stack"]
    expected = [_mapped_glob(rig), _global_glob(rig, "gh-stack")]
    if past in ("home", "both"):
        _skill(rig.kiro / "skills", "zz-late", "A home skill past the bound.", "Late body.")
        allows.append("zz-late")
    if past in ("workspace", "both"):
        tree = rig.checkout / ".kiro" / "skills"
        for folder in ("ws-a", "ws-b", "ws-c"):
            _skill(tree, folder, "A workspace skill.", "Workspace body.")
        skill_trust.grant_project_trust(rig.checkout)
        allows += ["ws-a", "ws-c"]
        expected.append(_workspace_glob(rig, "ws-a"))
    _agent("named", _spec(rig, allows=tuple(allows)))
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        assert _scope(rig, "named", PROVIDER_ACP) == expected
    assert _bound_warnings(caplog, "default skill tree") == [
        (
            "kiro_crew.agent_sdk.named_skill_allows",
            "Skill scope of agent 'named': a default skill tree holds more than 2 skill "
            "files; a skill it allows by name past them is not added",
        )
    ]


def test_the_kas_scope_past_the_default_tree_bound_keeps_the_skills_before_it_and_warns(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _skill(rig.kiro / "skills", "zz-late", "A home skill past the bound.", "Late body.")
    allow = {"capability": "skill", "effect": "allow", "match": ["gh-stack", "zz-late"]}
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        kept = kas_skill_scope._allowed_default_tree_skills(
            {"permissions": {"rules": [allow]}}, None
        )
    assert kept == [_global_glob(rig, "gh-stack")]
    assert _bound_warnings(caplog, "default skill tree") == [
        (
            kas_skill_scope.logger.name,
            "KAS skill scope: the default skill trees hold more than 2 skill files; "
            "a skill the agent allows by name past them stays denied",
        )
    ]


def test_an_inheriting_scope_past_the_file_bound_keeps_its_trees_and_warns(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    allow = {"capability": "skill", "effect": "allow", "match": ["gh-stack"]}
    _agent(
        "inheriting",
        {"tools": ["@kirocrew-core/skill_search"], "permissions": {"rules": [allow]}},
    )
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 1)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        only = _scope(rig, "inheriting", PROVIDER_ACP)
    assert only == [str(rig.kiro / "skills" / "*" / "SKILL.md")]
    assert [logger for logger, _text in _bound_warnings(caplog)] == [
        "kiro_crew.agent_sdk.named_skill_allows"
    ]


@pytest.mark.parametrize("refused", ["file", "tree"])
def test_a_named_global_skill_whose_path_check_refuses_stays_out(
    rig: _Rig, refused: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent("named", _spec(rig, allows=("gh-stack",)))
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [
        _mapped_glob(rig),
        _global_glob(rig, "gh-stack"),
    ]
    skill = rig.kiro / "skills" / "gh-stack" / "SKILL.md"
    target = str(skill if refused == "file" else skill.parent.parent)
    real = skills_mod.validate_file_path

    def refusing(raw: str, **kwargs: Any) -> str | None:
        return None if raw == target else real(raw, **kwargs)

    monkeypatch.setattr(skills_mod, "validate_file_path", refusing)
    assert _scope(rig, "named", PROVIDER_LABEL_KAS) == [_mapped_glob(rig)]


def test_skill_names_past_the_file_bound_keeps_the_kas_warning(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 1)
    with caplog.at_level(logging.WARNING, logger="kiro_crew"):
        names = kas_skill_scope.skill_names([str(rig.kiro / "skills" / "*" / "SKILL.md")])
    assert names == {"alpha"}
    assert _bound_warnings(caplog) == [
        (
            kas_skill_scope.logger.name,
            "KAS skill scope: more than 1 skill files matched; the rest are left out",
        )
    ]


def test_a_default_tree_file_the_scope_already_matched_is_read_once(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    real = kas_skill_scope._name_in

    def counted(raw: bytes, path: Path) -> str | None:
        reads.append(path.parent.name)
        return real(raw, path)

    monkeypatch.setattr(kas_skill_scope, "_name_in", counted)
    allow = {"capability": "skill", "effect": "allow", "match": ["not-installed"]}
    _agent(
        "inheriting",
        {"tools": ["@kirocrew-core/skill_search"], "permissions": {"rules": [allow]}},
    )
    assert _scope(rig, "inheriting", PROVIDER_ACP) == [str(rig.kiro / "skills" / "*" / "SKILL.md")]
    assert sorted(reads) == ["alpha", "gh-stack"]


def test_a_skill_file_two_globs_match_is_read_and_counted_once(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    real = kas_skill_scope._skill_name

    def counted(path: Path) -> str | None:
        reads.append(path.parent.name)
        return real(path)

    monkeypatch.setattr(kas_skill_scope, "_skill_name", counted)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    tree = str(rig.kiro / "skills" / "*" / "SKILL.md")
    names, complete = kas_skill_scope._skill_files([tree, tree])
    assert complete is True
    assert sorted(reads) == ["alpha", "gh-stack"]
    assert sorted(name for name in names.values() if name) == ["alpha", "gh-stack"]


def test_a_skill_file_two_default_trees_share_is_counted_once(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = rig.checkout / "extra-skills"
    _skill(extra, "beta", "A skill of a third tree.", "Beta body.")
    trees = [str(rig.kiro / "skills" / "*" / "SKILL.md")] * 2 + [str(extra / "*" / "SKILL.md")]
    monkeypatch.setattr(kas_skill_scope, "_default_tree_globs", lambda work_dir, **_: trees)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)
    allow = {"capability": "skill", "effect": "allow", "match": ["beta"]}
    found = kas_skill_scope._allowed_default_tree_files({"permissions": {"rules": [allow]}}, None)
    assert found == ([("beta", str(extra / "beta" / "SKILL.md"))], True)


def test_a_named_global_skill_in_a_bracketed_kiro_home_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: Any
) -> None:
    rig = _make_rig(tmp_path / "home[1]" / "kiro", tmp_path, monkeypatch, opened)
    _agent("named", _spec(rig, allows=("gh-stack",)))
    only = _scope(rig, "named", PROVIDER_LABEL_KAS)

    [row] = _global_rows(rig, _rows(rig, only, "stacked"), "gh-stack")
    page = _read(rig, row["key"], only)
    assert isinstance(page, SkillBodyPage), page
