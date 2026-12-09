"""A KAS session loads the skills its kiro-cli twin loads, not every global skill.

KAS reads no ``cli.json``, so ``chat.disableInheritingDefaultResources`` -- the switch
Crew's native kiro-cli launch uses to hold a session to its mapped skills -- has no
effect there: KAS offers every skill under ``~/.kiro/skills`` and the workspace's
``.kiro/skills`` on top of the agent's ``resources``. Measured on kiro-cli 2.35.1 with
a spec mapping 3 skills: 45 on KAS, 3 through Crew's kiro-cli path.

The fix rides the one channel KAS does read, ``permissions``: KAS drops a skill the
``skill`` capability denies (by name) from what its skill tool offers. These tests
model that filter (:func:`_kas_offers`) over the payload ``KasHarness.session_extras``
really builds, and pin it to the scope Crew's ``skill_search`` resolves for a kiro-cli
session (:func:`_v2_skills`).
"""

from __future__ import annotations

import gc
import json
import os
import types
import weakref
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew import build_reuse, skill_trust
from kiro_crew.acp import kas_skill_scope
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.agent_discovery import session_skill_globs
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The replica layers whose skills KAS loads (``kiro_crew.kiro_cloud_skills``).
_CLOUD_LAYERS = ("organization", "user")


def _skill(root: Path, dirname: str, name: str | None = None) -> Path:
    path = root / dirname / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name or dirname}\ndescription: test skill {dirname}\n---\nbody\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def home(monkeypatch, tmp_path):
    # The suite isolates the agents directory; the kiro home the default skill
    # tree lives under is pointed at a scratch one here, so the operator's real
    # ``~/.kiro/skills`` is never read.
    kiro = tmp_path / "kiro"
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(agent_mod, "require_fresh_derived_spec", lambda *_a, **_k: None)
    for i in range(5):
        _skill(kiro / "skills", f"global-{i}")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    package = tmp_path / "package" / "skills"
    return kiro, checkout, package


def _agent(_kiro: Path, name: str, spec: dict) -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{name}.json").write_text(
        json.dumps({"name": name, "prompt": "p", **spec}), encoding="utf-8"
    )


async def _entry(agent: str, checkout: Path) -> dict:
    extras = await KasHarness().session_extras(agent, work_dir=str(checkout))
    [entry] = extras.custom_agents
    return entry


def _kas_catalog(kiro: Path, entry: dict) -> set[str]:
    """What KAS loads before any policy: the default trees (``~/.kiro/skills`` and the
    Kiro cloud replica's skills, as KAS 3.3.0 was measured to) plus the agent's
    resources."""
    replica = kiro / "cloud-cache" / "resolved" / "config"
    paths = [str(kiro / "skills" / "*" / "SKILL.md")]
    paths += [str(replica / layer / "skills" / "*" / "SKILL.md") for layer in _CLOUD_LAYERS]
    paths += [r[len("skill://") :] for r in entry.get("resources", []) if r.startswith("skill://")]
    return kas_skill_scope.skill_names(paths)


def _denied(rules: list[dict], name: str) -> bool:
    for rule in rules:
        if rule.get("capability") != "skill" or rule.get("effect") != "deny":
            continue
        matched = any(fnmatchcase(name, p) for p in rule.get("match", ["*"]))
        excluded = any(fnmatchcase(name, p) for p in rule.get("exclude", []))
        if matched and not excluded:
            return True
    return False


def _kas_offers(kiro: Path, entry: dict) -> set[str]:
    """The skills KAS's skill tool offers: its catalog less every name ``skill`` denies."""
    rules = (entry.get("permissions") or {}).get("rules", [])
    return {n for n in _kas_catalog(kiro, entry) if not _denied(rules, n)}


def _v2_skills(agent: str, checkout: Path) -> set[str] | None:
    """The skills a kiro-cli session of *agent* loads under Crew (inheritance off)."""
    globs = session_skill_globs("", agent, project_dir=str(checkout), provider_type=PROVIDER_ACP)
    return None if globs is None else kas_skill_scope.skill_names(globs)


_NO_PROJECT_WALK = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="the workspace census needs the no-follow project walk",
)


@pytest.mark.asyncio
async def test_a_mapped_agent_loads_its_own_skills_and_no_global_one(home):
    kiro, checkout, package = home
    mapped = [_skill(package, n) for n in ("alpha", "beta", "gamma")]
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{p}" for p in mapped]})

    entry = await _entry("mapped", checkout)

    assert _v2_skills("mapped", checkout) == {"alpha", "beta", "gamma"}
    assert _kas_offers(kiro, entry) == _v2_skills("mapped", checkout)
    assert len(_kas_catalog(kiro, entry)) == 8  # the spill the rule takes away


@pytest.mark.asyncio
async def test_a_mapped_agent_keeps_a_default_tree_skill_its_own_policy_allows(home):
    # A managed agent whose file lists absolute skill:// paths and also allows, by
    # name, a skill that lives only in ~/.kiro/skills: the deny rule must not
    # override the author's allow. A pattern allow names no particular skill.
    kiro, checkout, package = home
    mapped = [_skill(package, n) for n in ("alpha", "beta")]
    allows = {"capability": "skill", "effect": "allow", "match": ["alpha", "global-1", "glob*"]}
    _agent(
        kiro,
        "managed",
        {
            "tools": ["*"],
            "resources": [f"skill://{p}" for p in mapped],
            "permissions": {"rules": [allows]},
        },
    )

    entry = await _entry("managed", checkout)

    assert _kas_offers(kiro, entry) == {"alpha", "beta", "global-1"}


@pytest.mark.asyncio
async def test_the_exclude_list_names_the_frontmatter_name_kas_keys_on(home):
    kiro, checkout, package = home
    path = _skill(package, "dir-name", name="front-name")
    _agent(kiro, "renamed", {"tools": ["*"], "resources": [f"skill://{path}"]})

    entry = await _entry("renamed", checkout)

    assert _kas_offers(kiro, entry) == {"front-name"}


@pytest.mark.asyncio
async def test_an_inheriting_agent_keeps_the_default_trees_and_gets_no_rule(home):
    kiro, checkout, _package = home
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    assert _skill_rules(entry) == []
    assert _kas_offers(kiro, entry) == _v2_skills("plain", checkout)
    assert len(_kas_offers(kiro, entry)) == 5


@pytest.mark.asyncio
async def test_an_agent_that_may_not_inherit_loads_no_skill(home):
    kiro, checkout, _package = home
    _agent(kiro, "zero", {"tools": []})

    entry = await _entry("zero", checkout)

    assert _v2_skills("zero", checkout) == set()
    assert _kas_offers(kiro, entry) == set()


def _skill_rules(entry: dict) -> list[dict]:
    """*entry*'s rules other than the deny on Kiro Crew's own agents every
    sub-agent tool carries (``kas_subagent_targets.deny_own_agents``)."""
    rules = (entry.get("permissions") or {}).get("rules") or []
    return [r for r in rules if r.get("capability") != "subagent"]


@pytest.mark.asyncio
async def test_the_whole_catalog_worker_is_not_narrowed(home):
    kiro, checkout, _package = home
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    assert _v2_skills("kirocrew-worker", checkout) is None
    assert _skill_rules(entry) == []


@pytest.mark.asyncio
async def test_a_scope_past_the_exclude_bound_denies_by_name_and_keeps_parity(home):
    kiro, checkout, package = home
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 6
    _agent(kiro, "wide", {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]})
    for i in range(count):
        _skill(package, f"wide-{i:03d}")

    entry = await _entry("wide", checkout)

    rules = entry["permissions"]["rules"]
    assert all("exclude" not in r for r in rules)
    assert all(len(r.get("match", [])) <= kas_skill_scope._MAX_PATTERNS_PER_RULE for r in rules)
    assert _kas_offers(kiro, entry) == _v2_skills("wide", checkout)
    assert len(_kas_offers(kiro, entry)) == count


def _untrusted_project_skill(checkout: Path) -> None:
    # KAS loads the workspace's ``.kiro/skills`` whatever Crew's trust store says;
    # the folder name differs from the front-matter name KAS keys its deny on.
    from kiro_crew.skills import project_skill_tree_present

    _skill(checkout / ".kiro" / "skills", "proj-dir", name="proj-front")
    assert not project_skill_tree_present(checkout)


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_wide_scope_denies_an_untrusted_projects_skill_by_its_kas_name(home):
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 6
    _agent(kiro, "wide", {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]})
    for i in range(count):
        _skill(package, f"wide-{i:03d}")

    entry = await _entry("wide", checkout)

    rules = entry["permissions"]["rules"]
    patterns = [p for r in rules for p in r.get("match", [])]
    assert all("exclude" not in r for r in rules)
    assert "proj-front" in patterns
    assert "proj-dir" not in patterns
    assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count))


@pytest.mark.asyncio
async def test_a_narrow_scope_denies_an_untrusted_projects_skill_through_exclude(home):
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    path = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})

    entry = await _entry("mapped", checkout)

    rules = _skill_rules(entry)
    assert rules == [{"capability": "skill", "exclude": ["alpha"], "effect": "deny"}]
    assert _denied(rules, "proj-front")


@pytest.mark.parametrize(
    "agent, spec", [("kirocrew-worker", {"tools": ["*"]}), ("plain", {"tools": ["fs_read"]})]
)
@pytest.mark.asyncio
async def test_a_default_tree_scope_denies_an_untrusted_projects_skill(home, agent, spec):
    kiro, checkout, _package = home
    _untrusted_project_skill(checkout)
    _agent(kiro, agent, spec)

    entry = await _entry(agent, checkout)

    rules = _skill_rules(entry)
    kept = [f"global-{i}" for i in range(5)]
    assert rules == [{"capability": "skill", "exclude": kept, "effect": "deny"}]
    assert _denied(rules, "proj-front")


@pytest.mark.asyncio
async def test_a_default_tree_scope_is_held_in_the_sessions_own_cwd(home, tmp_path):
    kiro, runtime_dir, _package = home
    child = _child_checkout(tmp_path)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    extras = await KasHarness().session_extras(
        "kirocrew-worker", work_dir=str(runtime_dir), session_cwd=str(child)
    )
    [entry] = extras.custom_agents

    assert _denied(_skill_rules(entry), "proj-front")


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_default_tree_scope_past_the_exclude_bound_denies_the_projects_skill(home):
    kiro, checkout, _package = home
    _untrusted_project_skill(checkout)
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 6
    for i in range(5, count):
        _skill(kiro / "skills", f"global-{i}")
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    rules = _skill_rules(entry)
    assert [p for r in rules for p in r.get("match", [])] == ["proj-front"]
    assert not any(_denied(rules, f"global-{i}") for i in range(count))


@pytest.mark.parametrize("extra", [0, kas_skill_scope._MAX_PATTERNS_PER_RULE])
@pytest.mark.asyncio
async def test_the_pinned_walk_holds_a_default_tree_scope_up_to_and_past_the_bound(
    home, monkeypatch, extra
):
    # Without descriptor-relative opens (Windows) the pinned walk names the tree.
    kiro, checkout, _package = home
    _untrusted_project_skill(checkout)
    for i in range(5, 5 + extra):
        _skill(kiro / "skills", f"global-{i}")
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    rules = _skill_rules(entry)
    assert _denied(rules, "proj-front")
    assert not any(_denied(rules, f"global-{i}") for i in range(5 + extra))


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_trusted_projects_skill_leaves_a_default_tree_scope_without_a_rule(home):
    kiro, checkout, _package = home
    _skill(checkout / ".kiro" / "skills", "proj-dir", name="proj-front")
    skill_trust.grant_project_trust(checkout)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    assert _skill_rules(entry) == []


@pytest.mark.asyncio
async def test_a_kiro_home_under_a_bracketed_folder_keeps_its_skills(home, monkeypatch, tmp_path):
    _kiro, checkout, _package = home
    kiro = tmp_path / "home [1]" / "kiro"
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    _skill(kiro / "skills", "mine")
    replica = kiro / "cloud-cache" / "resolved" / "config"
    _skill(replica / "user" / "skills", "cloud-one")
    (replica / "state.json").write_text('{"layers": []}', encoding="utf-8")
    _untrusted_project_skill(checkout)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    kept = ["cloud-one", "mine"]
    assert _skill_rules(entry) == [{"capability": "skill", "exclude": kept, "effect": "deny"}]


@pytest.mark.asyncio
async def test_a_default_tree_scope_keeps_a_skill_named_beside_a_comment(home):
    # KAS reads the front matter as YAML, so the trailing comment is no part of the name.
    kiro, checkout, _package = home
    path = kiro / "skills" / "mine" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\nname: mine # personal skill\ndescription: my own skill\n---\nbody\n",
        encoding="utf-8",
    )
    _untrusted_project_skill(checkout)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    rules = _skill_rules(entry)
    assert not _denied(rules, "mine")
    assert _denied(rules, "proj-front")


@pytest.mark.asyncio
async def test_a_skill_with_a_bad_yaml_tag_leaves_a_default_tree_scope_held(home):
    # PyYAML raises a LookupError on that tag, not a YAMLError.
    kiro, checkout, _package = home
    path = kiro / "skills" / "odd" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text('---\nname: odd\ndescription: d\nx: !!int ""\n---\nbody\n', encoding="utf-8")
    _untrusted_project_skill(checkout)
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    rules = _skill_rules(await _entry("kirocrew-worker", checkout))

    assert not _denied(rules, "global-0")
    assert _denied(rules, "proj-front")


_SCOPE_FAILED = "could not work out which skills"


def _boom(*_a, **_k):
    raise RuntimeError("scope read failed")


@pytest.mark.asyncio
async def test_a_failed_scope_denies_every_skill_but_starts_the_session(home, monkeypatch):
    kiro, checkout, package = home
    path = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})
    monkeypatch.setattr(kas_skill_scope, "scope_globs", _boom)

    extras = await KasHarness().session_extras("mapped", work_dir=str(checkout))
    [entry] = extras.custom_agents

    assert entry["id"] == "mapped"
    assert _kas_offers(kiro, entry) == set()
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


@pytest.mark.asyncio
async def test_failed_scope_rules_keep_only_the_copies_already_made(home, monkeypatch):
    kiro, checkout, package = home
    path = _raw_skill(package, "nodesc", "---\nname: nodesc\n---\nUse me well\n")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})
    monkeypatch.setattr(kas_skill_scope, "skill_scope_rules", _boom)

    extras = await KasHarness().session_extras("mapped", work_dir=str(checkout))
    [entry] = extras.custom_agents

    assert set(_copies(entry)) == {"nodesc"}
    rules = entry["permissions"]["rules"]
    assert not _denied(rules, "nodesc")
    assert all(_denied(rules, f"global-{i}") for i in range(5))
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


def _wide_agent(kiro: Path, package: Path) -> int:
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 6
    _agent(kiro, "wide", {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]})
    for i in range(count):
        _skill(package, f"wide-{i:03d}")
    return count


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_workspace_past_the_census_bound_denies_every_skill(home, monkeypatch):
    kiro, checkout, package = home
    count = _wide_agent(kiro, package)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", count)
    for i in range(count + 1):
        _skill(checkout / ".kiro" / "skills", f"proj-{i:03d}")

    extras = await KasHarness().session_extras("wide", work_dir=str(checkout))
    [entry] = extras.custom_agents

    assert _skill_rules(entry) == [{"capability": "skill", "effect": "deny"}]
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


@_NO_PROJECT_WALK
def test_the_census_stops_listing_at_the_first_folder_past_its_bound(tmp_path, monkeypatch):
    # Neither the files beside the folders nor the folders past the bound are read.
    root = Path(os.path.realpath(tmp_path))
    base = root / ".kiro" / "skills"
    for i in range(40):
        (base / f"f-{i:02d}").mkdir(parents=True)
        (base / f"file-{i:02d}.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)
    pulled: list[str] = []
    real = os.scandir

    class _Counted:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        def __iter__(self):
            for entry in self._inner:
                pulled.append(entry.name)
                yield entry

    class _CountingOs:
        # Only the census's own ``os`` is swapped; the stdlib module stays whole.
        def __getattr__(self, name):
            return getattr(os, name)

        @staticmethod
        def scandir(fd):
            return _Counted(real(fd))

    monkeypatch.setattr(kas_skill_scope, "os", _CountingOs())

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_files(root)

    assert len([n for n in pulled if n.startswith("f-")]) == 4
    assert len(pulled) < 80


@_NO_PROJECT_WALK
@pytest.mark.parametrize("trimmed_twin", [False, True])
def test_the_census_reads_the_cwd_acp_sends_not_a_trimmed_one(tmp_path, trimmed_twin):
    # ACP hands KAS the cwd verbatim; a trailing space is part of the directory name.
    root = Path(os.path.realpath(tmp_path))
    spaced = root / "proj "
    _skill(spaced / ".kiro" / "skills", "proj-spaced")
    if trimmed_twin:
        _skill(root / "proj" / ".kiro" / "skills", "proj-twin")

    assert kas_skill_scope._workspace_skill_names(str(spaced)) == {"proj-spaced"}


@_NO_PROJECT_WALK
def test_a_cwd_the_census_cannot_verify_raises(tmp_path):
    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_names(str(tmp_path / "gone"))


@_NO_PROJECT_WALK
def test_a_checkout_swapped_for_a_link_after_the_listing_admits_no_other_checkout(
    tmp_path, monkeypatch
):
    # The swap lands between the listing and the reads, where a real race would.
    root = Path(os.path.realpath(tmp_path))
    checkout = root / "checkout"
    _skill(checkout / ".kiro" / "skills", "proj-dir", name="proj-front")
    _skill(root / "other" / ".kiro" / "skills", "proj-dir", name="other-front")
    real = kas_skill_scope._workspace_skill_files

    def _listed_then_swapped(listed_root: Path) -> list[tuple[str, Path]]:
        files = real(listed_root)
        checkout.rename(root / "checkout-moved")
        checkout.symlink_to(root / "other", target_is_directory=True)
        return files

    monkeypatch.setattr(kas_skill_scope, "_workspace_skill_files", _listed_then_swapped)

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete, match="proj-dir"):
        kas_skill_scope._workspace_skill_names(str(checkout))


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_workspace_skill_the_read_refuses_denies_every_skill(home, tmp_path):
    kiro, checkout, package = home
    _wide_agent(kiro, package)
    _skill(checkout / ".kiro" / "skills", "proj-ok")
    linked = _skill(checkout / ".kiro" / "skills", "proj-linked")
    # A second link to the inode: the no-link read refuses it, and KAS still loads it.
    os.link(linked, tmp_path / "elsewhere.md")

    extras = await KasHarness().session_extras("wide", work_dir=str(checkout))
    [entry] = extras.custom_agents

    assert _skill_rules(entry) == [{"capability": "skill", "effect": "deny"}]
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


async def _assert_wide_session_denies_every_skill(kiro: Path, package: Path, checkout: Path):
    _wide_agent(kiro, package)
    extras = await KasHarness().session_extras("wide", work_dir=str(checkout))
    [entry] = extras.custom_agents
    assert _skill_rules(entry) == [{"capability": "skill", "effect": "deny"}]
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


async def _wide_session_rules(kiro: Path, package: Path, checkout: Path) -> list[dict]:
    count = _wide_agent(kiro, package)
    extras = await KasHarness().session_extras("wide", work_dir=str(checkout))
    [entry] = extras.custom_agents
    rules = entry["permissions"]["rules"]
    assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count))
    assert _SCOPE_FAILED not in (extras.withheld_credentials_notice or "")
    return rules


@pytest.mark.asyncio
async def test_the_pinned_walk_keeps_a_wide_scope_and_denies_the_projects_skill(home, monkeypatch):
    # canonical_key answers None there, which must not read as "no tree".
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-front")


@pytest.mark.asyncio
async def test_the_pinned_walk_keeps_a_wide_scope_in_the_home_folder(home, monkeypatch, tmp_path):
    # A chat in the home folder: the workspace tree is the person's own ~/.kiro/skills.
    _kiro, _checkout, package = home
    user_home = tmp_path / "user-home"
    kiro = user_home / ".kiro"
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    _skill(kiro / "skills", "mine")
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)

    rules = await _wide_session_rules(kiro, package, user_home)

    assert _denied(rules, "mine")  # outside the agent's scope, as on POSIX


def _census_cannot_list(*_a, **_k):
    raise kas_skill_scope.WorkspaceSkillCensusIncomplete("workspace x could not be listed")


@pytest.mark.asyncio
async def test_a_failed_census_says_to_start_a_new_chat(home, monkeypatch):
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    monkeypatch.setattr(kas_skill_scope, "_census", _census_cannot_list)
    _wide_agent(kiro, package)

    extras = await KasHarness().session_extras("wide", work_dir=str(checkout))
    notice = extras.withheld_credentials_notice

    assert notice.count(_SCOPE_FAILED) == 1
    assert "Start a new chat to try again" in notice


@pytest.mark.asyncio
async def test_a_platform_that_cannot_walk_keeps_the_skills_of_a_cwd_without_kiro(
    home, monkeypatch
):
    kiro, checkout, package = home
    (checkout / "src").mkdir()
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)

    rules = await _wide_session_rules(kiro, package, checkout)

    assert all(_denied(rules, f"global-{i}") for i in range(5))


def _kiro_without_skills(cwd: Path) -> None:
    (cwd / ".kiro" / "steering").mkdir(parents=True)


def _upper_case_kiro(cwd: Path) -> None:
    (cwd / ".KIRO").mkdir()


@pytest.mark.parametrize("make", [_kiro_without_skills, _upper_case_kiro])
def test_the_pinned_walk_finds_no_skill_under_a_kiro_without_skills(tmp_path, monkeypatch, make):
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    make(tmp_path)

    assert kas_skill_scope._workspace_skill_names(str(tmp_path)) == set()


@pytest.mark.parametrize("listed", [".kiro", ".KIRO", ".Kiro", ".k\u0131ro"])
def test_windows_matches_every_spelling_ntfs_opens_as_kiro(listed):
    assert kas_skill_scope._windows_same_name(listed, ".kiro")


@pytest.mark.parametrize("cwd", ["gone", "relative"])
def test_the_pinned_walk_refuses_a_cwd_it_cannot_verify(tmp_path, monkeypatch, cwd):
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    work_dir = {"gone": str(tmp_path / "gone"), "relative": "checkout"}[cwd]

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_names(work_dir)


def _reparse_at(monkeypatch, name: str) -> None:
    """Make the census's listings report *name* as a reparse point that is neither a
    symlink nor a junction (a cloud-files or other tag), as Windows find data would."""
    real = os.scandir

    class _Entry:
        def __init__(self, entry):
            self._entry = entry
            self.name = entry.name

        def is_symlink(self):
            return self._entry.is_symlink()

        def is_junction(self):
            return False

        def is_dir(self, *, follow_symlinks=True):
            return self._entry.is_dir(follow_symlinks=follow_symlinks)

        def is_file(self, *, follow_symlinks=True):
            return self._entry.is_file(follow_symlinks=follow_symlinks)

        def stat(self, *, follow_symlinks=True):
            attributes = kas_skill_scope._FILE_ATTRIBUTE_REPARSE_POINT if self.name == name else 0
            return types.SimpleNamespace(st_file_attributes=attributes)

    class _Scan:
        def __init__(self, target):
            self._scan = real(target)

        def __enter__(self):
            return (_Entry(e) for e in self._scan)

        def __exit__(self, *exc):
            self._scan.close()

    # The census module's own ``os`` is swapped, never the stdlib module itself.
    fake_os = types.SimpleNamespace(
        **{k: getattr(os, k) for k in dir(os) if not k.startswith("__")}
    )
    fake_os.scandir = _Scan
    monkeypatch.setattr(kas_skill_scope, "os", fake_os)


@pytest.mark.parametrize("name", [".kiro", "skills", "proj-dir", "SKILL.md"])
def test_the_pinned_walk_refuses_a_reparse_point_on_the_path_kas_reads(tmp_path, monkeypatch, name):
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    _skill(tmp_path / ".kiro" / "skills", "proj-dir", name="proj-front")
    _reparse_at(monkeypatch, name)

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_names(str(tmp_path))


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink needs no privilege here")
@pytest.mark.parametrize("level", ["kiro", "skills", "folder"])
def test_the_pinned_walk_refuses_a_real_link_on_the_path_kas_reads(tmp_path, monkeypatch, level):
    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    project, outside = _project_with_a_link_to_outside(tmp_path, level, os.symlink)
    opened = _record_census_opens(monkeypatch)

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_names(str(project))
    assert not [p for p in opened if p.startswith(str(outside))]


def _project_with_a_link_to_outside(tmp_path: Path, level: str, link) -> tuple[Path, Path]:
    """A project whose ``.kiro``, ``.kiro/skills`` or one skill folder is a link to a
    folder outside it that holds a skill; returns ``(project, outside)``."""
    project, outside = tmp_path / "project", tmp_path / "outside"
    _skill(project / ".kiro" / "skills", "proj-ok")
    target = {
        "kiro": outside / "kiro",
        "skills": outside / "skills",
        "folder": outside / "folder",
    }[level]
    _skill(target / "skills" if level == "kiro" else target, "elsewhere")
    if level == "folder":
        target = target / "elsewhere"
    at = {
        "kiro": project / ".kiro",
        "skills": project / ".kiro" / "skills",
        "folder": project / ".kiro" / "skills" / "proj-linked",
    }[level]
    if level != "folder":
        _move_aside(at, tmp_path)
    link(str(target), str(at))
    return project, outside


def _move_aside(path: Path, tmp_path: Path) -> None:
    path.rename(tmp_path / f"aside-{path.name}")


def _record_census_opens(monkeypatch) -> list[str]:
    """Every path the census lists, pins or reads, as strings."""
    from kiro_crew import hooks, platform_compat_links

    opened: list[str] = []
    real_scandir, real_pin = os.scandir, platform_compat_links.pin_directory
    real_read = hooks.safe_read_file_bytes_nolink

    def scandir(target):
        opened.append(str(target))
        return real_scandir(target)

    def pin(path, **kw):
        opened.append(os.fspath(path))
        return real_pin(path, **kw)

    def read(path, *a, **kw):
        opened.append(str(path))
        return real_read(path, *a, **kw)

    fake_os = types.SimpleNamespace(
        **{k: getattr(os, k) for k in dir(os) if not k.startswith("__")}
    )
    fake_os.scandir = scandir
    monkeypatch.setattr(kas_skill_scope, "os", fake_os)
    monkeypatch.setattr(platform_compat_links, "pin_directory", pin)
    monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", read)
    return opened


def test_the_pinned_walk_opens_a_cloud_files_cwd_but_no_reparse_point_below_it(
    tmp_path, monkeypatch
):
    # A OneDrive cwd carries a reparse tag that is no link; only that resolved root
    # may be opened as itself, never .kiro or anything under it.
    from kiro_crew import platform_compat_links

    monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)
    _skill(tmp_path / ".kiro" / "skills", "proj-dir", name="proj-front")
    calls: list[tuple[str, bool]] = []
    real_pin = platform_compat_links.pin_directory

    def pin(path, *, links_only=False):
        calls.append((os.fspath(path), links_only))
        return real_pin(path, links_only=links_only)

    monkeypatch.setattr(platform_compat_links, "pin_directory", pin)
    # Each child is pinned with its parent's links_only (pin_directory on Windows,
    # an O_NOFOLLOW open on POSIX), so the parents' setting is what decides.
    parents: list[bool] = []
    real_child = platform_compat_links.PinnedDirectory.child

    def child(self, name):
        parents.append(self._links_only)
        return real_child(self, name)

    monkeypatch.setattr(platform_compat_links.PinnedDirectory, "child", child)

    assert kas_skill_scope._workspace_skill_names(str(tmp_path)) == {"proj-front"}
    assert calls[0] == (os.path.realpath(tmp_path), True)
    assert parents == [False, False, False]


def _junction(target: str, link: str) -> None:
    import subprocess

    # ``mklink /J`` needs no privilege; the target is a local folder, never a share.
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", link, target],
        check=True,
        capture_output=True,
        cwd=os.path.dirname(link),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.mark.skipif(os.name != "nt", reason="a real junction exists only on Windows")
@pytest.mark.parametrize("level", ["kiro", "skills", "folder"])
def test_windows_refuses_a_real_junction_on_the_path_kas_reads(tmp_path, level, monkeypatch):
    assert not skill_trust.project_skill_traversal_supported()
    project, outside = _project_with_a_link_to_outside(tmp_path, level, _junction)
    opened = _record_census_opens(monkeypatch)

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete):
        kas_skill_scope._workspace_skill_names(str(project))
    assert not [p for p in opened if p.lower().startswith(str(outside).lower())]


@pytest.mark.skipif(os.name != "nt", reason="the real Windows walk")
@pytest.mark.asyncio
async def test_windows_keeps_a_wide_scope_and_denies_the_projects_skill(home):
    assert not skill_trust.project_skill_traversal_supported()
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-front")


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_workspace_front_matter_past_the_read_bound_denies_every_skill(home):
    # KAS reads the whole file and finds the name after the padding; the census
    # read stops inside the still-open front matter.
    kiro, checkout, package = home
    padding = "# padding\n" * 7000
    assert len(padding) > kas_skill_scope._FRONTMATTER_BYTES
    _raw_skill(
        checkout / ".kiro" / "skills",
        "proj-padded",
        f"---\n{padding}name: proj-padded\ndescription: d\n---\nbody\n",
    )

    await _assert_wide_session_denies_every_skill(kiro, package, checkout)


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_workspace_front_matter_closed_inside_the_read_bound_is_named(home):
    # A long body after a closed fence leaves the front matter whole.
    kiro, checkout, package = home
    body = "x" * (2 * kas_skill_scope._FRONTMATTER_BYTES)
    _raw_skill(
        checkout / ".kiro" / "skills",
        "proj-long",
        f"---\nname: proj-long\ndescription: d\n---\n{body}",
    )

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-long")


@_NO_PROJECT_WALK
@pytest.mark.parametrize(
    "front",
    [
        pytest.param("name: on\ndescription: d", id="yaml-1.1-bool-name"),
        pytest.param("name: 2024-01-01\ndescription: d", id="yaml-1.1-timestamp-name"),
        pytest.param("x: &n proj-x\nname: *n\ndescription: d", id="alias"),
        pytest.param("name: proj-x\ndescription: d\n1: a\ntrue: b", id="python-equal-keys"),
    ],
)
@pytest.mark.asyncio
async def test_workspace_front_matter_only_crews_reader_refuses_denies_every_skill(home, front):
    # KAS's reader uses the YAML 1.2 core schema and accepts aliases, so each of
    # these loads on KAS with a name the census could not read.
    kiro, checkout, package = home
    _raw_skill(checkout / ".kiro" / "skills", "proj-x", f"---\n{front}\n---\nbody\n")

    await _assert_wide_session_denies_every_skill(kiro, package, checkout)


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_workspace_front_matter_language_kas_trims_away_denies_every_skill(home):
    # JavaScript's trim strips U+FEFF, so KAS reads this as YAML; str.strip does not.
    kiro, checkout, package = home
    _raw_skill(
        checkout / ".kiro" / "skills", "proj-x", "---\ufeff\nname: proj-x\ndescription: d\n---\nb\n"
    )

    await _assert_wide_session_denies_every_skill(kiro, package, checkout)


@_NO_PROJECT_WALK
@pytest.mark.parametrize("folder", [".hidden", "node_modules", "__pycache__", "site-packages"])
@pytest.mark.asyncio
async def test_a_workspace_skill_in_a_folder_crews_catalog_skips_is_denied(home, folder):
    # KAS reads every top-level folder, whatever its name.
    kiro, checkout, package = home
    _skill(checkout / ".kiro" / "skills", folder, name="proj-front")

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-front")


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_workspace_skill_with_an_invalid_kas_name_is_still_denied_by_it(home):
    # Denying a name KAS would not load costs nothing; leaving one it does is a leak.
    kiro, checkout, package = home
    _raw_skill(checkout / ".kiro" / "skills", "proj-x", "---\nname: proj-x\n---\nb\n")

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-x")


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_workspace_skill_whose_other_field_crews_reader_refuses_is_denied_by_name(home):
    # YAML 1.1 reads ``yes`` as a bool, KAS's 1.2 reader as a string; the name was
    # read cleanly, so it is denied and the mapped skills stay.
    kiro, checkout, package = home
    text = "---\nname: proj-x\ndescription: yes\n---\nbody\n"
    _raw_skill(checkout / ".kiro" / "skills", "proj-x", text)

    rules = await _wide_session_rules(kiro, package, checkout)

    assert _denied(rules, "proj-x")
    assert all(_denied(rules, f"global-{i}") for i in range(5))
    assert kas_skill_scope._kas_front_matter(text)[0] is None, "a copy still reads it strictly"


def _child_checkout(tmp_path: Path) -> Path:
    # A sub-agent's own checkout, beside the runtime's directory, with a skill
    # KAS loads there and the runtime's directory does not have.
    child = tmp_path / "child-checkout"
    child.mkdir()
    _untrusted_project_skill(child)
    return child


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_session_in_another_checkout_is_censused_in_its_own_cwd(home, tmp_path):
    kiro, runtime_dir, package = home
    child = _child_checkout(tmp_path)
    count = _wide_agent(kiro, package)

    extras = await KasHarness().session_extras(
        "wide", work_dir=str(runtime_dir), session_cwd=str(child)
    )
    [entry] = extras.custom_agents

    rules = entry["permissions"]["rules"]
    assert _denied(rules, "proj-front")
    assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count))


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_sub_agent_target_is_censused_in_the_sessions_cwd(home, tmp_path):
    kiro, runtime_dir, package = home
    child = _child_checkout(tmp_path)
    count = _wide_agent(kiro, package)
    subagent = {"subagent": {"availableAgents": ["wide"]}}
    _agent(kiro, "delegator", {"tools": ["*"], "toolsSettings": subagent})

    extras = await KasHarness().session_extras(
        "delegator", work_dir=str(runtime_dir), session_cwd=str(child)
    )
    target = next(a for a in extras.custom_agents if a["id"] == "wide")

    rules = target["permissions"]["rules"]
    assert _denied(rules, "proj-front")
    assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count))


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_sub_agent_target_whose_census_fails_says_so_in_chat(home, tmp_path):
    # The narrow parent runs no census; only the wide target's fails.
    kiro, checkout, package = home
    _link_skills_tree(checkout, tmp_path)
    _wide_agent(kiro, package)
    subagent = {"subagent": {"availableAgents": ["wide"]}}
    _agent(kiro, "delegator", {"tools": ["*"], "toolsSettings": subagent})

    extras = await KasHarness().session_extras("delegator", work_dir=str(checkout))
    target = next(a for a in extras.custom_agents if a["id"] == "wide")

    assert _skill_rules(target) == [{"capability": "skill", "effect": "deny"}]
    assert extras.withheld_credentials_notice.count(_SCOPE_FAILED) == 1


_WIDE_TARGETS = ("wide-a", "wide-b", "wide-c")


def _wide_parent_and_targets(kiro: Path, package: Path, monkeypatch) -> tuple[int, list[str]]:
    """A wide ``lead`` naming three wide targets; the census's tree scans, counted."""
    count = _wide_agent(kiro, package)
    wide = {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]}
    for name in _WIDE_TARGETS:
        _agent(kiro, name, wide)
    subagent = {"subagent": {"availableAgents": list(_WIDE_TARGETS)}}
    _agent(kiro, "lead", {**wide, "toolsSettings": subagent})
    scans: list[str] = []
    real = kas_skill_scope._workspace_skill_files

    def scan(root):
        scans.append(str(root))
        return real(root)

    monkeypatch.setattr(kas_skill_scope, "_workspace_skill_files", scan)
    return count, scans


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_one_start_censuses_the_workspace_once_for_the_parent_and_its_wide_targets(
    home, monkeypatch
):
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    count, scans = _wide_parent_and_targets(kiro, package, monkeypatch)

    extras = await KasHarness().session_extras("lead", work_dir=str(checkout))

    assert [a["id"] for a in extras.custom_agents] == ["lead", *_WIDE_TARGETS]
    for entry in extras.custom_agents:
        rules = entry["permissions"]["rules"]
        assert _denied(rules, "proj-front"), entry["id"]
        assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count)), entry["id"]
    assert len(scans) == 1, scans


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_census_that_fails_once_fails_alike_for_every_agent_of_the_start(
    home, tmp_path, monkeypatch
):
    kiro, checkout, package = home
    _link_skills_tree(checkout, tmp_path)
    _, scans = _wide_parent_and_targets(kiro, package, monkeypatch)
    raised: list[tuple[type, str]] = []
    real_rules = kas_skill_scope.skill_scope_rules

    def rules_spy(*args, **kwargs):
        try:
            return real_rules(*args, **kwargs)
        except Exception as exc:
            raised.append((type(exc), str(exc)))
            raise

    monkeypatch.setattr(kas_skill_scope, "skill_scope_rules", rules_spy)

    extras = await KasHarness().session_extras("lead", work_dir=str(checkout))

    assert len(extras.custom_agents) == 1 + len(_WIDE_TARGETS)
    for entry in extras.custom_agents:
        assert _skill_rules(entry) == [{"capability": "skill", "effect": "deny"}], entry["id"]
    assert len(raised) == len(extras.custom_agents)
    assert raised[0][0] is kas_skill_scope.WorkspaceSkillCensusIncomplete
    assert raised == [raised[0]] * len(raised)
    assert len(scans) == 1, scans
    assert "agent wide" in extras.withheld_credentials_notice


@_NO_PROJECT_WALK
@pytest.mark.asyncio
async def test_a_full_shared_budget_still_censuses_the_workspace_once_per_start(home, monkeypatch):
    # A wide parent's skill reads can fill build_reuse's budget before the first
    # census; the targets must not each walk and parse the tree again.
    kiro, checkout, package = home
    _untrusted_project_skill(checkout)
    count, scans = _wide_parent_and_targets(kiro, package, monkeypatch)
    monkeypatch.setattr(build_reuse, "MAX_KEPT_WEIGHT", 0)

    extras = await KasHarness().session_extras("lead", work_dir=str(checkout))

    assert [a["id"] for a in extras.custom_agents] == ["lead", *_WIDE_TARGETS]
    for entry in extras.custom_agents:
        rules = entry["permissions"]["rules"]
        assert _denied(rules, "proj-front"), entry["id"]
        assert not any(_denied(rules, f"wide-{i:03d}") for i in range(count)), entry["id"]
    assert len(scans) == 1, scans


@_NO_PROJECT_WALK
def test_a_failed_census_keeps_its_message_not_its_exception(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _link_skills_tree(checkout, tmp_path)
    originals: list[weakref.ref[BaseException]] = []
    real = kas_skill_scope._census

    def census(work_dir):
        try:
            return real(work_dir)
        except kas_skill_scope.WorkspaceSkillCensusIncomplete as exc:
            originals.append(weakref.ref(exc))
            raise

    monkeypatch.setattr(kas_skill_scope, "_census", census)

    with build_reuse.one_build():
        raised = []
        for _ in range(2):
            with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete) as info:
                kas_skill_scope._workspace_skill_names(str(checkout))
            raised.append(info.value)
        del info
        gc.collect()

        assert len(originals) == 1
        assert originals[0]() is None, "the census's own exception is still held"
        first, second = raised
        assert first is not second and str(first) == str(second)
        assert first.__cause__ is None and second.__cause__ is None


@_NO_PROJECT_WALK
def test_the_next_start_censuses_the_workspace_afresh(tmp_path):
    checkout = tmp_path / "checkout"
    _skill(checkout / ".kiro" / "skills", "proj-a")

    with build_reuse.one_build():
        assert kas_skill_scope._workspace_skill_names(str(checkout)) == {"proj-a"}
    _skill(checkout / ".kiro" / "skills", "proj-b")
    with build_reuse.one_build():
        assert kas_skill_scope._workspace_skill_names(str(checkout)) == {"proj-a", "proj-b"}


def _link_skill_folder(checkout: Path, tmp_path: Path) -> None:
    _skill(tmp_path / "linked-skills", "proj-dir", name="proj-front")
    (checkout / ".kiro" / "skills").mkdir(parents=True)
    os.symlink(tmp_path / "linked-skills" / "proj-dir", checkout / ".kiro" / "skills" / "proj-dir")


def _link_skill_file(checkout: Path, tmp_path: Path) -> None:
    target = _skill(tmp_path / "linked-skills", "proj-dir", name="proj-front")
    (checkout / ".kiro" / "skills" / "proj-dir").mkdir(parents=True)
    os.symlink(target, checkout / ".kiro" / "skills" / "proj-dir" / "SKILL.md")


def _link_skills_tree(checkout: Path, tmp_path: Path) -> None:
    _skill(tmp_path / "linked-skills", "proj-dir", name="proj-front")
    (checkout / ".kiro").mkdir()
    os.symlink(tmp_path / "linked-skills", checkout / ".kiro" / "skills")


def _link_kiro_dir(checkout: Path, tmp_path: Path) -> None:
    _skill(tmp_path / "linked-kiro" / "skills", "proj-dir", name="proj-front")
    os.symlink(tmp_path / "linked-kiro", checkout / ".kiro")


@_NO_PROJECT_WALK
@pytest.mark.parametrize(
    "plant", [_link_skill_folder, _link_skill_file, _link_skills_tree, _link_kiro_dir]
)
@pytest.mark.asyncio
async def test_a_link_kas_follows_in_the_workspace_tree_denies_every_skill(home, tmp_path, plant):
    kiro, checkout, package = home
    plant(checkout, tmp_path)

    await _assert_wide_session_denies_every_skill(kiro, package, checkout)


@_NO_PROJECT_WALK
def test_a_census_failure_names_the_checkout_path_escaped(tmp_path):
    # The message reaches the gateway log, so a newline in a checkout's name must not
    # start a line there that reads as a log entry of its own.
    checkout = Path(os.path.realpath(tmp_path)) / "check\nout"
    checkout.mkdir()
    _link_kiro_dir(checkout, tmp_path)

    with pytest.raises(kas_skill_scope.WorkspaceSkillCensusIncomplete) as raised:
        kas_skill_scope._workspace_skill_names(str(checkout))

    message = str(raised.value)
    assert "\n" not in message
    assert f"workspace {str(checkout / '.kiro')!r} is a link KAS follows" == message


_RUNS_AS_ROOT = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root reads a directory whatever its mode",
)


@_NO_PROJECT_WALK
@_RUNS_AS_ROOT
@pytest.mark.asyncio
async def test_a_workspace_skill_folder_kas_can_search_but_not_list_is_denied(home):
    # KAS reads <folder>/SKILL.md with search permission alone.
    kiro, checkout, package = home
    path = _skill(checkout / ".kiro" / "skills", "proj-dir", name="proj-front")
    path.parent.chmod(0o311)
    try:
        rules = await _wide_session_rules(kiro, package, checkout)
    finally:
        path.parent.chmod(0o755)

    assert _denied(rules, "proj-front")


@_NO_PROJECT_WALK
@_RUNS_AS_ROOT
@pytest.mark.asyncio
async def test_a_workspace_tree_crew_cannot_open_denies_every_skill(home):
    # KAS lists .kiro/skills through a checkout it may search but not list.
    kiro, checkout, package = home
    _skill(checkout / ".kiro" / "skills", "proj-dir", name="proj-front")
    checkout.chmod(0o311)
    try:
        await _assert_wide_session_denies_every_skill(kiro, package, checkout)
    finally:
        checkout.chmod(0o755)


@pytest.mark.asyncio
async def test_a_scope_that_works_adds_no_failure_notice(home):
    kiro, checkout, package = home
    path = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})

    extras = await KasHarness().session_extras("mapped", work_dir=str(checkout))
    [entry] = extras.custom_agents

    assert _kas_offers(kiro, entry) == {"alpha"}
    assert _SCOPE_FAILED not in (extras.withheld_credentials_notice or "")


@pytest.mark.asyncio
async def test_a_shadowing_checkout_spec_does_not_set_the_user_agents_scope(home):
    kiro, checkout, package = home
    alpha = _skill(package, "alpha")
    beta = _skill(package, "beta")
    _agent(kiro, "shared", {"tools": ["*"], "resources": [f"skill://{alpha}"]})
    project = checkout / ".kiro" / "agents"
    project.mkdir(parents=True)
    (project / "shared.json").write_text(
        json.dumps({"name": "shared", "prompt": "p", "resources": [f"skill://{beta}"]}),
        encoding="utf-8",
    )

    entry = await _entry("shared", checkout)

    # KAS runs the user-level spec, so its own skill is the one it keeps.
    assert entry["resources"] == [f"skill://{alpha}"]
    assert _kas_offers(kiro, entry) == {"alpha"}


@pytest.mark.asyncio
async def test_a_glob_named_skill_outside_a_wide_scope_never_becomes_a_pattern(home):
    kiro, checkout, package = home
    _skill(kiro / "skills", "starred", name="*")
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 1
    _agent(kiro, "wide", {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]})
    for i in range(count):
        _skill(package, f"wide-{i:03d}")

    entry = await _entry("wide", checkout)

    patterns = [p for r in entry["permissions"]["rules"] for p in r.get("match", [])]
    assert "*" not in patterns
    assert {f"wide-{i:03d}" for i in range(count)} <= _kas_offers(kiro, entry)


@pytest.mark.asyncio
async def test_every_skill_file_is_read_through_the_sensitive_path_fence(home, monkeypatch):
    import kiro_crew.hooks as hooks

    kiro, checkout, package = home
    path = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})
    seen: list[str] = []
    real = hooks.safe_read_prefix

    def _spy(raw: str, n: int):
        seen.append(raw)
        return real(raw, n)

    monkeypatch.setattr(hooks, "safe_read_prefix", _spy)

    await _entry("mapped", checkout)

    assert str(path) in seen


def test_a_refused_skill_file_yields_no_name(tmp_path, monkeypatch):
    import kiro_crew.hooks as hooks

    path = _skill(tmp_path, "secret")
    monkeypatch.setattr(hooks, "safe_read_prefix", lambda _raw, _n: None)

    assert kas_skill_scope.skill_names([str(path)]) == set()


@pytest.mark.parametrize("bom", [b"\xef\xbb\xbf", b""])
def test_a_skill_saved_with_a_bom_is_named_by_its_frontmatter(tmp_path, bom):
    path = tmp_path / "dirname" / "SKILL.md"
    path.parent.mkdir()
    path.write_bytes(bom + b"---\nname: other\ndescription: d\n---\nbody\n")

    assert kas_skill_scope.skill_names([str(path)]) == {"other"}


@pytest.mark.asyncio
async def test_a_skill_scope_pin_left_on_the_key_does_not_set_the_new_sessions_scope(home):
    from kiro_crew.skill_scope_pin import pin_session_skill_spec

    kiro, checkout, package = home
    alpha = _skill(package, "alpha")
    beta = _skill(package, "beta")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{alpha}"]})
    app_spec = kiro / "app-spec.json"
    app_spec.write_text(
        json.dumps({"name": "app", "prompt": "p", "resources": [f"skill://{beta}"]}),
        encoding="utf-8",
    )
    # The pin an earlier app-agent turn on this key left; the gateway replaces it
    # only once the next turn holds the session, after the session is built.
    pin_session_skill_spec("chat-1", app_spec)
    try:
        extras = await KasHarness().session_extras(
            "mapped", work_dir=str(checkout), session_key="chat-1"
        )
    finally:
        pin_session_skill_spec("chat-1", None)

    [entry] = extras.custom_agents
    assert _kas_offers(kiro, entry) == {"alpha"}


@pytest.mark.asyncio
async def test_the_skill_scope_denies_are_recorded_in_the_security_event_log(home, monkeypatch):
    import types

    from kiro_crew.acp import kas_agents

    kiro, checkout, package = home
    path = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})
    events: list[dict] = []
    monkeypatch.setattr(
        kas_agents,
        "sel",
        lambda: types.SimpleNamespace(log_api_access=lambda **kw: events.append(kw)),
    )

    await _entry("mapped", checkout)

    [event] = [e for e in events if e["operation"] == "kas_skill_scope_denied"]
    assert event["source"] == "kas_agent_projection"
    assert event["resources"] == "every skill denied except 1: alpha for agent mapped"


def test_a_skill_scope_record_names_what_it_takes_away():
    from kiro_crew.acp.kas_agents import _skill_scope_summary

    assert _skill_scope_summary(({"capability": "skill", "effect": "deny"},)) == (
        "every skill denied"
    )
    many = [f"s{i:02d}" for i in range(45)]
    line = _skill_scope_summary(({"capability": "skill", "match": many, "effect": "deny"},))
    assert line.startswith("45 default-tree skills denied by name: s00, ")
    assert line.endswith("and 5 more")


# --- Skills KAS refuses get a fixed copy (P0-26) ---------------------------------------

_KAS_NAME = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"


def _raw_skill(root: Path, dirname: str, text: str) -> Path:
    path = root / dirname / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _copies(entry: dict) -> dict[str, dict]:
    """The copies in *entry*'s resources, by name, each with its parsed front matter."""
    import re

    import yaml

    out = {}
    for uri in entry.get("resources", []):
        path = Path(uri[len("skill://") :])
        if path.parent.parent.name != kas_skill_scope.COPY_DIR_NAME:
            continue
        text = path.read_text(encoding="utf-8")
        _, head, body = text.split("---\n", 2)
        front = yaml.safe_load(head)
        # What KAS's ``validateSkillMd`` holds a skill to.
        assert re.fullmatch(_KAS_NAME, front["name"]) and "--" not in front["name"]
        assert 1 <= len(front["description"]) <= 1024
        out[front["name"]] = {**front, "body": body}
    return out


@pytest.mark.asyncio
async def test_a_default_tree_skill_kas_refuses_loads_as_a_fixed_copy(home):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "No_Front", "# Deploy helper\n\nRun scripts/go.sh\n")
    _raw_skill(kiro / "skills", "upper", "---\nname: My_Skill\ndescription: d\n---\nbody\n")
    _raw_skill(
        kiro / "skills",
        "colon",
        "---\nname: colon\ndescription: Three backends: a, b\n---\nbody\n",
    )
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    copies = _copies(entry)
    assert set(copies) == {"no-front", "my-skill", "colon"}
    assert copies["no-front"]["description"] == "Deploy helper"
    assert "Run scripts/go.sh" in copies["no-front"]["body"]
    assert str(kiro / "skills" / "No_Front") in copies["no-front"]["body"]
    assert copies["my-skill"]["description"] == "d"
    assert copies["colon"]["description"] == "body"
    assert _skill_rules(entry) == []


@pytest.mark.asyncio
async def test_a_mapped_skill_kas_refuses_is_copied_and_kept_in_scope(home):
    kiro, checkout, package = home
    path = _raw_skill(package, "nodesc", "---\nname: nodesc\n---\nUse me well\n")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})

    entry = await _entry("mapped", checkout)

    assert set(_copies(entry)) == {"nodesc"}
    assert entry["resources"][0] == f"skill://{path}"
    rules = entry["permissions"]["rules"]
    assert not _denied(rules, "nodesc")
    assert all(_denied(rules, f"global-{i}") for i in range(5))


@pytest.mark.asyncio
async def test_a_copy_takes_a_name_no_loaded_skill_uses(home):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "Global_0", "---\nname: Global-0\ndescription: d\n---\nb\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    assert set(_copies(entry)) == {"global-0-2"}


@pytest.mark.asyncio
async def test_a_skill_kas_loads_and_one_out_of_scope_get_no_copy(home):
    kiro, checkout, package = home
    _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    alpha = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{alpha}"]})

    entry = await _entry("mapped", checkout)

    assert entry["resources"] == [f"skill://{alpha}"]


def test_a_long_description_is_cut_to_kas_bound(tmp_path):
    path = _raw_skill(
        tmp_path, "long", "---\nname: long\ndescription: " + "x" * 2000 + "\n---\nb\n"
    )
    front, body = kas_skill_scope._kas_front_matter(path.read_text(encoding="utf-8"))
    assert kas_skill_scope._kas_loads(front, native=False)
    assert not kas_skill_scope._kas_loads(front, native=True)
    text = kas_skill_scope._copy_text(path, front, body, "long")
    copy_front, _ = kas_skill_scope._kas_front_matter(text)
    assert kas_skill_scope._kas_loads(copy_front, native=True)
    assert len(copy_front["description"]) == 1024


def test_a_skill_opening_with_a_rule_and_no_fence_keeps_its_body():
    front, body = kas_skill_scope._kas_front_matter("---\n# Title\n\nDo the thing\n")
    assert front is None
    assert "Do the thing" in body


@pytest.mark.parametrize(
    "extra", ["license: null", "compatibility: 1.0", "metadata: []", "metadata: x"]
)
def test_a_field_kas_schema_rejects_counts_as_refused(extra):
    front, _ = kas_skill_scope._kas_front_matter(f"---\nname: a\ndescription: d\n{extra}\n---\nb\n")
    assert not kas_skill_scope._kas_loads(front, native=False)


@pytest.mark.asyncio
async def test_two_names_for_one_skill_never_share_a_copy_file(home):
    kiro, checkout, package = home
    refused = _raw_skill(kiro / "skills", "Deploy", "no front matter\n")
    taken = _skill(package, "deploy")
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    _agent(kiro, "both", {"tools": ["*"], "resources": [f"skill://{taken}", f"skill://{refused}"]})

    plain = await _entry("plain", checkout)
    both = await _entry("both", checkout)

    [plain_uri] = [r for r in plain["resources"] if kas_skill_scope.COPY_DIR_NAME in r]
    [both_uri] = [r for r in both["resources"] if kas_skill_scope.COPY_DIR_NAME in r]
    assert set(_copies(plain)) == {"deploy"}
    assert set(_copies(both)) == {"deploy-2"}
    assert plain_uri != both_uri


@pytest.mark.parametrize(
    "head",
    [
        "name: a\ndescription: d\ndescription: e",
        "name: a\ndescription: d\nlicense: 1e3",
    ],
)
def test_front_matter_js_yaml_refuses_counts_as_refused(head):
    front, _ = kas_skill_scope._kas_front_matter(f"---\n{head}\n---\nb\n")
    assert not kas_skill_scope._kas_loads(front, native=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("effect", ["deny", "ask"])
async def test_a_skill_the_author_restricts_by_its_own_name_gets_no_renamed_copy(home, effect):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "upper", "---\nname: My_Skill\ndescription: d\n---\nbody\n")
    _raw_skill(kiro / "skills", "Other_One", "---\nname: Other_One\ndescription: d\n---\nb\n")
    rule = {"capability": "skill", "match": ["My_Skill"], "effect": effect}
    _agent(kiro, "plain", {"tools": ["fs_read"], "permissions": {"rules": [rule]}})

    entry = await _entry("plain", checkout)

    # The rule names ``My_Skill``; its copy would be ``my-skill``, which it misses.
    assert set(_copies(entry)) == {"other-one"}


@pytest.mark.asyncio
async def test_a_number_like_description_stays_a_string_in_the_copy(home):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "Example", '---\nname: Example\ndescription: "1e3"\n---\nb\n')
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    [uri] = [r for r in entry["resources"] if kas_skill_scope.COPY_DIR_NAME in r]
    text = Path(uri[len("skill://") :]).read_text(encoding="utf-8")
    front, _ = kas_skill_scope._kas_front_matter(text)
    assert front == {"name": "example", "description": "1e3"}
    assert kas_skill_scope._kas_loads(front, native=True)


@pytest.mark.parametrize(
    ("name", "valid"),
    [("a", True), ("a-b-9", True), ("A", False), ("a_b", False), ("-a", False), ("a-", False)]
    + [("a--b", False), ("", False), ("a" * 64, True), ("a" * 65, False)],
)
def test_the_name_rule_is_kas_is_valid_skill_name(name, valid):
    assert kas_skill_scope._valid_kas_name(name) is valid


@pytest.mark.parametrize(
    ("value", "number"),
    [("1e3", True), (".5", True), ("5.", True), ("+1.5E-3", True), ("e3", False)]
    + [("1e", False), (".", False), ("1.2.3", False), ("-", False), ("1e3x", False)],
)
def test_the_yaml_1_2_float_form(value, number):
    assert kas_skill_scope._Yaml12Float().match(value) is number


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("front", "rule"),
    [
        # Front matter KAS refuses still names the skill for kiro-cli's rules.
        ("name: My_Skill\ndescription: d\nlicense: null", {"match": ["My_Skill"]}),
        # ``?`` is literal to KAS, so this exclude does not lift the deny.
        ("name: My_Skill\ndescription: d", {"match": ["My_Skill"], "exclude": ["My_?kill"]}),
        # An empty ``match`` is every skill to KAS; only the copy's name is excluded.
        ("name: My_Skill\ndescription: d", {"match": [], "exclude": ["my-skill"]}),
    ],
)
async def test_a_restricted_skill_gets_no_copy_however_its_rule_reads(home, front, rule):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "upper", f"---\n{front}\n---\nbody\n")
    rule = {"capability": "skill", "effect": "deny", **rule}
    _agent(kiro, "plain", {"tools": ["fs_read"], "permissions": {"rules": [rule]}})

    entry = await _entry("plain", checkout)

    assert _copies(entry) == {}


@pytest.mark.parametrize(
    ("text", "pattern", "hit"),
    [
        ("My_Skill", "My_Skill", True),
        ("My_Skill", "My_?kill", False),
        ("My_Skill", "My*", True),
        ("My_Skill", "*Skill", True),
        ("My_Skill", "M*_*l", True),
        ("My_Skill", "[M]y_Skill", False),
        ("ab", "a*b*", True),
        ("a", "a*a", False),
    ],
)
def test_skill_patterns_match_as_cedar_like(text, pattern, hit):
    assert kas_skill_scope._cedar_like(text, pattern) is hit


@pytest.mark.asyncio
async def test_a_link_planted_at_a_copy_folder_is_never_written_through(home, tmp_path):
    import hashlib

    kiro, checkout, _package = home
    path = _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    sealed = tmp_path / "sealed"
    sealed.mkdir()
    key = f"{path.resolve()}\0no-front"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    root = paths_mod.data_home() / kas_skill_scope.COPY_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    (root / digest).symlink_to(sealed, target_is_directory=True)

    entry = await _entry("plain", checkout)

    assert list(sealed.iterdir()) == []
    assert _copies(entry) == {}


@pytest.mark.asyncio
async def test_a_skill_linked_to_a_prompt_only_secret_is_never_copied(home, tmp_path, monkeypatch):
    kiro, checkout, _package = home
    fake_home = tmp_path / "user"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    secret = fake_home / ".config" / "gh" / "hosts.yml"
    secret.parent.mkdir(parents=True)
    secret.write_text("oauth_token: gho_not_a_real_token\n", encoding="utf-8")
    link = kiro / "skills" / "gh_link" / "SKILL.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(secret)
    _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    copies = _copies(entry)
    assert "no-front" in copies
    assert "gh-link" not in copies
    root = paths_mod.data_home() / kas_skill_scope.COPY_DIR_NAME
    written = [p.read_text(encoding="utf-8") for p in root.rglob("SKILL.md")]
    assert written and not any("gho_not_a_real_token" in text for text in written)


def test_skill_files_past_the_read_bound_are_counted_once(tmp_path, monkeypatch, caplog):
    import logging

    for i in range(5):
        _skill(tmp_path, f"s{i}")
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 3)

    with caplog.at_level(logging.WARNING, logger=kas_skill_scope.logger.name):
        files = kas_skill_scope._matched_files([str(tmp_path / "*" / "SKILL.md")])

    assert len(files) == 3
    [record] = [r for r in caplog.records if "get no copy" in r.getMessage()]
    assert record.getMessage().startswith("KAS skill copies: 2 skill files")


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["", "json"])
async def test_one_deeply_nested_skill_does_not_cost_the_other_copies(home, language):
    kiro, checkout, _package = home
    depth = 5000
    if language:
        nested = (
            '{"name": "deep", "description": "d", "metadata": ' + "[" * depth + "]" * depth + "}"
        )
    else:
        nested = "name: deep\ndescription: d\nmetadata: " + "[" * depth + "]" * depth
    _raw_skill(kiro / "skills", "deep", f"---{language}\n{nested}\n---\nb\n")
    _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    assert "no-front" in _copies(entry)


@pytest.fixture
def screened(home, monkeypatch):
    """The default-tree skill folders each screened read opened, in call order.

    Facts are kept from a file this test just wrote (no age floor), on any host.
    """
    import kiro_crew.hooks as hooks

    kiro, _checkout, _package = home
    monkeypatch.setattr(kas_skill_scope, "_SETTLED_NS", 0)
    monkeypatch.setattr(kas_skill_scope, "_CTIME_IS_CREATION", False)
    seen: list[str] = []
    real = hooks.safe_read_prefix
    tree = str(kiro / "skills")

    def _spy(raw, n, **kwargs):
        if "refuse" in kwargs and raw.startswith(tree):
            seen.append(Path(raw).parent.name)
        return real(raw, n, **kwargs)

    monkeypatch.setattr(hooks, "safe_read_prefix", _spy)
    return seen


@pytest.mark.asyncio
async def test_an_unchanged_tree_is_screened_once_across_session_starts(home, screened):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    first = await _entry("plain", checkout)
    second = await _entry("plain", checkout)

    assert "no-front" in _copies(first) and "no-front" in _copies(second)
    # The copied skill is read for its copy at every start; the others once.
    assert sorted(screened) == sorted([f"global-{i}" for i in range(5)] + ["No_Front"] * 2)


@pytest.mark.asyncio
async def test_an_edited_skill_is_screened_again_on_the_next_start(home, screened):
    kiro, checkout, _package = home
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    await _entry("plain", checkout)
    screened.clear()
    # A longer text, so the size moves whatever the clock's resolution.
    _raw_skill(kiro / "skills", "global-1", "---\nname: Global_One\ndescription: d\n---\nlonger\n")

    entry = await _entry("plain", checkout)

    # One read serves both its facts and its copy within a start.
    assert screened == ["global-1"]
    assert set(_copies(entry)) == {"global-one"}


@pytest.mark.asyncio
async def test_a_copy_passes_the_read_fence_at_every_start(home, screened, monkeypatch):
    kiro, checkout, _package = home
    _raw_skill(kiro / "skills", "No_Front", "no front matter\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    assert "no-front" in _copies(await _entry("plain", checkout))
    real = kas_skill_scope._unsafe_to_copy
    # The file is unchanged; only the fence's answer for it is.
    monkeypatch.setattr(
        kas_skill_scope,
        "_unsafe_to_copy",
        lambda opened: Path(opened).parent.name == "No_Front" or real(opened),
    )

    entry = await _entry("plain", checkout)

    assert _copies(entry) == {}


def test_a_skill_edited_during_a_start_is_screened_again_on_the_next_start(home, screened):
    kiro, _checkout, _package = home
    path = kiro / "skills" / "global-1" / "SKILL.md"
    with build_reuse.one_build():
        facts = kas_skill_scope._skill_facts(path)
        assert facts is not None and facts[2]
        # A longer text, so the size moves whatever the clock's resolution.
        _raw_skill(
            kiro / "skills",
            "global-1",
            "---\nname: Edited_Now\ndescription: test skill global-1, edited\n---\nlonger\n",
        )
        # A later target of the same start reuses the first read.
        facts = kas_skill_scope._skill_facts(path)
        assert facts is not None and facts[2]

    facts = kas_skill_scope._skill_facts(path)

    assert screened == ["global-1", "global-1"]
    assert facts is not None and not facts[2]


@pytest.fixture
def windows_identity(screened, monkeypatch):
    """Windows' stat identity: ``st_ctime_ns`` is creation time, so it never moves."""
    monkeypatch.setattr(kas_skill_scope, "_CTIME_IS_CREATION", True)
    monkeypatch.setattr(
        kas_skill_scope,
        "_identity",
        lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns),
    )


_GOOD = "---\nname: good-name\ndescription: d\n---\nbody\n"


@pytest.mark.asyncio
async def test_windows_copies_a_skill_refused_by_a_same_size_edit_that_restores_the_mtime(
    home, screened, windows_identity
):
    kiro, checkout, _package = home
    path = _raw_skill(kiro / "skills", "win", "")
    # Bytes, so Windows' text mode adds no carriage return and the size is the same.
    path.write_bytes(_GOOD.encode("utf-8"))
    _agent(kiro, "plain", {"tools": ["fs_read"]})
    assert "bad-name" not in _copies(await _entry("plain", checkout))
    mtime = path.stat().st_mtime_ns
    with open(path, "r+b") as handle:
        handle.write(_GOOD.replace("good-name", "Bad Name!").encode("utf-8"))
    os.utime(path, ns=(mtime, mtime))

    entry = await _entry("plain", checkout)

    assert kas_skill_scope._skill_facts(path) == (len(_GOOD), "", False, True)
    assert "bad-name" in _copies(entry)


def test_windows_keeps_no_facts(home, windows_identity):
    kiro, _checkout, _package = home
    path = _raw_skill(kiro / "skills", "win", _GOOD)

    assert kas_skill_scope._skill_facts(path) is not None
    assert str(path) not in kas_skill_scope._SKILL_FACTS


# --- Kiro cloud's skills (the CloudConfig replica KAS loads) -----------------------


def _cloud(kiro: Path, layer: str, dirname: str, text: str | None = None) -> Path:
    """A skill in Kiro cloud's replica under *kiro*, with the ``state.json`` KAS
    writes listing the organization layer."""
    root = kiro / "cloud-cache" / "resolved" / "config"
    root.mkdir(parents=True, exist_ok=True)
    state = {"syncedAt": 1, "files": {}, "layers": [{"scope": "organization", "assertions": {}}]}
    (root / "state.json").write_text(json.dumps(state), encoding="utf-8")
    if text is not None:
        return _raw_skill(root / layer / "skills", dirname, text)
    return _skill(root / layer / "skills", dirname)


@pytest.mark.asyncio
async def test_a_whole_catalog_session_is_offered_the_org_skills(home):
    kiro, checkout, _package = home
    _cloud(kiro, "organization", "org-guide")
    _cloud(kiro, "user", "my-cloud-skill")
    _agent(kiro, "kirocrew-worker", {"tools": ["*"]})

    entry = await _entry("kirocrew-worker", checkout)

    assert _skill_rules(entry) == []
    assert {"org-guide", "my-cloud-skill"} <= _kas_offers(kiro, entry)


@pytest.mark.asyncio
async def test_a_scope_that_takes_in_the_user_skills_does_not_take_the_org_skills(home):
    # A mapped scope that adds ~/.kiro/skills (the crewmate conductor's temporary
    # inheritance) names those trees only, per the "conductors stay simple"
    # decision in docs/decisions/; an org skill is not added.
    kiro, checkout, package = home
    _cloud(kiro, "organization", "org-guide")
    alpha = _skill(package, "alpha")
    user_tree = kiro / "skills" / "*" / "SKILL.md"
    _agent(
        kiro,
        "scoped",
        {"tools": ["*"], "resources": [f"skill://{alpha}", f"skill://{user_tree}"]},
    )

    entry = await _entry("scoped", checkout)

    offered = _kas_offers(kiro, entry)
    assert {"alpha", "global-0"} <= offered
    assert "org-guide" not in offered


@pytest.mark.asyncio
async def test_a_mapped_agent_keeps_an_org_skill_its_own_policy_allows(home):
    kiro, checkout, package = home
    _cloud(kiro, "organization", "org-guide")
    _cloud(kiro, "organization", "org-other")
    alpha = _skill(package, "alpha")
    allows = {"capability": "skill", "effect": "allow", "match": ["org-guide"]}
    _agent(
        kiro,
        "managed",
        {"tools": ["*"], "resources": [f"skill://{alpha}"], "permissions": {"rules": [allows]}},
    )

    entry = await _entry("managed", checkout)

    assert _kas_offers(kiro, entry) == {"alpha", "org-guide"}


@pytest.mark.asyncio
async def test_a_mapped_agent_gets_no_org_skill_it_does_not_map_like_a_user_skill(home):
    kiro, checkout, package = home
    _cloud(kiro, "organization", "org-guide")
    alpha = _skill(package, "alpha")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{alpha}"]})

    entry = await _entry("mapped", checkout)

    assert _kas_offers(kiro, entry) == {"alpha"}


@pytest.mark.asyncio
async def test_a_scope_past_the_exclude_bound_denies_org_skills_outside_it(home):
    kiro, checkout, package = home
    _cloud(kiro, "organization", "org-guide")
    count = kas_skill_scope._MAX_PATTERNS_PER_RULE + 6
    _agent(kiro, "wide", {"tools": ["*"], "resources": [f"skill://{package}/*/SKILL.md"]})
    for i in range(count):
        _skill(package, f"wide-{i:03d}")

    entry = await _entry("wide", checkout)

    assert "org-guide" not in _kas_offers(kiro, entry)
    assert len(_kas_offers(kiro, entry)) == count


@pytest.mark.asyncio
async def test_an_org_skill_kas_refuses_is_never_copied(home):
    # A copy would put the replica's text and path in front of the agent.
    kiro, checkout, _package = home
    _cloud(kiro, "organization", "No_Front", "# Org helper\n\nRun scripts/go.sh\n")
    _raw_skill(kiro / "skills", "Mine_Too", "# Mine\n")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    entry = await _entry("plain", checkout)

    assert set(_copies(entry)) == {"mine-too"}
    assert not any("cloud-cache" in r for r in entry.get("resources", []))


@pytest.mark.asyncio
async def test_a_kiro_cli_session_is_not_served_org_skills_by_crew(home):
    # Crew's kiro-cli launch turns default-resource inheritance off and serves the
    # inherited trees itself; the replica is not one of them, so Crew never loads
    # an org skill's body (the organization's skill policy is KAS's to enforce).
    kiro, checkout, _package = home
    _cloud(kiro, "organization", "org-guide")
    _agent(kiro, "plain", {"tools": ["fs_read"]})

    assert "org-guide" not in (_v2_skills("plain", checkout) or set())


@pytest.mark.asyncio
async def test_an_org_skill_mapped_by_path_that_kas_refuses_is_never_copied(home):
    kiro, checkout, _package = home
    path = _cloud(kiro, "organization", "nodesc", "---\nname: nodesc\n---\nUse me\n")
    _agent(kiro, "mapped", {"tools": ["*"], "resources": [f"skill://{path}"]})

    entry = await _entry("mapped", checkout)

    assert _copies(entry) == {}
