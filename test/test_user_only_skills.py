"""``disable-model-invocation: true``: the user can start the skill, the model is never offered it."""

from __future__ import annotations

import json

import pytest
from kas_skill_scope_helpers import kas_offers, kas_skill_home, skill_rules  # noqa: F401
from skills_helpers import (  # noqa: F401
    _close_skills_loaders,
    _create_skill,
    _isolate_extra_paths,
    _settled,
)

from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.frontmatter import user_only
from kiro_crew.skills import SkillsLoader
from kiro_crew.worker_trigger_skills import scope_keys

HELD = "---\nname: {0}\ndescription: Sharpen a plan\ntriggers: sharpen plan\n{1}---\nBODY {0}\n"
FLAG = "disable-model-invocation: true\n"


@pytest.fixture
def loader(tmp_path):
    root = tmp_path / "skills"
    _create_skill(root, "skillsh/grill-me-0123456789ab", HELD.format("grill-me", FLAG))
    _create_skill(root, "open", HELD.format("open", ""))
    cfg = KiroCrewConfig(skills=SkillsConfig(max_triggered=5))
    return _settled(SkillsLoader(root, install_builtins=False, config=cfg))


KEY = "skillsh/grill-me-0123456789ab"


@pytest.mark.parametrize(
    ("meta", "held"),
    [
        ({"disable-model-invocation": "true"}, True),
        ({"disable-model-invocation": " True "}, True),
        ({"disable-model-invocation": "false"}, False),
        ({}, False),
        ({"disable-model-invocation": "true", "always": "true"}, False),
    ],
)
def test_only_an_explicit_true_holds_a_skill_and_always_wins(meta, held):
    assert user_only(meta) is held


@pytest.mark.parametrize("budget", [None, 20_000])
@pytest.mark.parametrize("discovery_only", [False, True])
def test_the_startup_index_does_not_offer_it(loader, budget, discovery_only):
    text = loader.get_context(budget=budget, discovery_only=discovery_only)

    assert "open" in text
    assert "grill-me" not in text
    # Without this the model loads a listed skill with a similar name instead.
    # The unbudgeted reader has no instructions to add it to.
    assert text.count("skill_search that exact name") == (budget is not None)


def test_the_index_says_nothing_about_held_skills_when_there_are_none(tmp_path):
    _create_skill(tmp_path / "skills", "open", HELD.format("open", ""))
    alone = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert "only the user starts them" not in alone.get_context(budget=20_000)


def test_a_trigger_does_not_load_it(loader):
    assert loader.get_triggered_skills("please sharpen the plan") == ["open"]


def test_a_conductor_cannot_put_it_on_a_workers_trigger_list(loader):
    assert scope_keys(loader, None, None) == {"open"}


@pytest.mark.parametrize("query", ["grill-me", "$grill-me", "Grill-Me skill", KEY])
def test_a_search_that_names_it_finds_it(loader, query):
    assert [r["key"] for r in loader.search_skills_report(query).matches][:1] == [KEY]


@pytest.mark.parametrize("query", ["sharpen plan", "grill my plan", "grill"])
def test_a_search_by_topic_does_not(loader, query):
    assert KEY not in [r["key"] for r in loader.search_skills_report(query).matches]


def test_browsing_still_lists_it_marked(loader):
    rows = {r["key"]: r for r in loader.search_skills_report("", browse=True).matches}

    assert rows[KEY]["user_only"] is True
    assert rows["open"]["user_only"] is False


@pytest.mark.parametrize("typed", [KEY, "grill-me"])
def test_the_user_still_starts_it(loader, typed):
    [(token, key, body)] = loader.resolve_dollar_skills(f"${typed} my plan")

    assert (token, key) == (typed, KEY)
    assert "BODY grill-me" in body
    assert "BODY grill-me" in (loader.read_scoped_skill(KEY) or "")


def test_a_name_two_installs_share_starts_neither(tmp_path):
    root = tmp_path / "skills"
    for digest in ("0123456789ab", "ba9876543210"):
        _create_skill(root, f"skillsh/twin-{digest}", HELD.format("twin", f"license: {digest}\n"))
    twins = _settled(SkillsLoader(root, install_builtins=False))

    assert twins.resolve_dollar_skills("$twin go") == []


def test_a_key_that_ends_in_the_name_wins_over_a_skill_titled_so(tmp_path):
    root = tmp_path / "skills"
    _create_skill(root, "mine/twin", HELD.format("other", ""))
    _create_skill(root, "skillsh/twin-0123456789ab", HELD.format("twin", ""))
    twins = _settled(SkillsLoader(root, install_builtins=False))

    assert [key for _t, key, _b in twins.resolve_dollar_skills("$twin go")] == ["mine/twin"]


def test_the_tool_says_when_the_skill_may_be_used(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools.skills import skill_search

    row = {"key": KEY, "name": "grill-me", "description": "Sharpen a plan"}
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda message: ("s", None))
    monkeypatch.setattr(
        mcp_core,
        "_get",
        lambda path, **k: {"matches": [{**row, "user_only": True}, {**row, "key": "open"}]},
    )

    held, offered = [
        line
        for line in skill_search("skill_search", {"action": "list"}).splitlines()
        if line.startswith("- **")
    ]

    assert "Only when the user asks for this skill by name" in held
    assert "Only when the user asks" not in offered


def _kas_agent(name: str, spec: dict) -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{name}.json").write_text(json.dumps({"name": name, "prompt": "p", **spec}))


def _in_catalog(monkeypatch, home) -> None:
    """Crew's catalog serves ``~/.kiro/skills``: the user added it as an extra skill path."""
    home.skills.mkdir(parents=True, exist_ok=True)
    cfg = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(home.skills)]))
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: cfg)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["kirocrew-worker", "plain", "mapped", "wide"])
async def test_kas_is_told_not_to_offer_it(monkeypatch, kas_skill_home, agent):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    for i in range(3):
        home.skill(f"open-{i}")
    home.skill("held", FLAG)
    home.skill("Held Too", FLAG)  # a name KAS refuses, so Crew would copy it
    spec = {"tools": ["*"]}
    if agent in ("mapped", "wide"):
        spec["resources"] = [f"skill://{home.skills}/*/SKILL.md"]
    for i in range(home.rule_bound if agent == "wide" else 0):
        home.skill(f"many-{i:03d}")
    _kas_agent(agent, spec)

    entry = await home.entry(agent)
    offered = kas_offers(home, entry)

    assert {"open-0", "open-1", "open-2"} <= offered
    assert not {n for n in offered if n.lower().startswith("held")}


@pytest.mark.asyncio
async def test_kas_keeps_one_crew_could_not_load_for_the_user(kas_skill_home):  # noqa: F811
    kas_skill_home.skill("held", FLAG)
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    assert skill_rules(await kas_skill_home.entry("kirocrew-worker")) == []


@pytest.mark.asyncio
async def test_a_name_an_open_skill_shares_is_not_denied(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("one", FLAG, name="same")
    home.skill("two", name="same")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    assert skill_rules(await home.entry("kirocrew-worker")) == []
