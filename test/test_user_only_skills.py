"""``disable-model-invocation: true``: the user can start the skill, the model is never offered it."""

from __future__ import annotations

import asyncio
import glob
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from kas_skill_scope_helpers import kas_offers, kas_skill_home, skill_rules  # noqa: F401
from skills_helpers import (  # noqa: F401
    _close_skills_loaders,
    _create_skill,
    _isolate_extra_paths,
    _settled,
)

from conftest import requires_symlinks
from kiro_crew import agent as agent_mod
from kiro_crew import skill_trust
from kiro_crew import skills as skills_mod
from kiro_crew.acp import kas_agents, kas_skill_scope
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_engine_subagent_target import KAS_HELPER_AGENT
from kiro_crew.acp.kas_engine_subagents import KAS_SUBAGENTS_PREVIEW
from kiro_crew.acp.kas_user_only_skills import (
    as_subagent_parent,
    session_reach,
    user_only_names,
)
from kiro_crew.agent_discovery import session_skill_globs
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import KiroCrewConfig, SkillsConfig
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.frontmatter import user_only
from kiro_crew.skill_runtime import search
from kiro_crew.skill_runtime.served import readable_user_only_files
from kiro_crew.skills import AutoSkillProvenance, SkillsLoader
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
        ({"disable-model-invocation": "true # start it yourself"}, True),
        ({"disable-model-invocation": "'true' # quoted"}, True),
        ({"disable-model-invocation": "true#no"}, False),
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
    assert KEY not in text and "Sharpen a plan" not in text.replace("Sharpen a plan", "", 1)
    # Without its name the model loads a listed skill with a similar name instead.
    # The unbudgeted reader has no instructions to add it to.
    assert text.count("Only the user starts these skills: grill-me.") == (budget is not None)
    assert text.count("grill-me") == (budget is not None)


@pytest.mark.parametrize("discovery_only", [False, True])
def test_the_sentence_never_costs_a_listed_skill_its_row(tmp_path, discovery_only):
    keys = [f"open-{i}" for i in range(6)]
    for root in ("skills-0", "skills-1"):  # one length, so the rows are too
        for key in keys:
            _create_skill(tmp_path / root, key, HELD.format(key, ""))
    _create_skill(tmp_path / "skills-1", "held", HELD.format("held", FLAG))
    before = _settled(SkillsLoader(tmp_path / "skills-0", install_builtins=False))
    after = _settled(SkillsLoader(tmp_path / "skills-1", install_builtins=False))
    budgets = range(300, 3_600, 20)
    listed = {b: before.get_context(budget=b, discovery_only=discovery_only) for b in budgets}
    named = 0

    for budget, text in listed.items():
        now = after.get_context(budget=budget, discovery_only=discovery_only)
        assert len(now) <= budget
        # Counted: which one fits a tiny budget follows the files' own times.
        assert sum(k in now for k in keys) == sum(k in text for k in keys), budget
        if "Only the user starts" in now:
            named += 1
    assert named


def test_the_sentence_never_costs_the_discovery_index_a_line(tmp_path):
    for root in ("skills-0", "skills-1"):
        for key in [f"open-{i:02d}" for i in range(8)] + [f"zoo/{i}" for i in range(4)]:
            _create_skill(tmp_path / root, key, HELD.format(key, ""))
            os.utime(tmp_path / root / key / "SKILL.md", (1_700_000_000, 1_700_000_000))
    _create_skill(tmp_path / "skills-1", "held", HELD.format("held", FLAG))
    before = _settled(SkillsLoader(tmp_path / "skills-0", install_builtins=False))
    after = _settled(SkillsLoader(tmp_path / "skills-1", install_builtins=False))
    seen = set()

    for budget in range(300, 2_400, 10):
        now = after.get_context(budget=budget, discovery_only=True)
        rest = [li for li in now.splitlines() if not li.startswith("Only the user starts")]
        assert rest == before.get_context(budget=budget, discovery_only=True).splitlines(), budget
        seen.add(
            (" of 12 skills" in now, "More families" in now, len(rest) < len(now.splitlines()))
        )
    assert {(True, True, False), (True, True, True)} <= seen


def test_the_index_names_a_bounded_number_of_held_skills(tmp_path):
    _create_skill(tmp_path / "skills", "open", HELD.format("open", ""))
    for i in range(23):
        _create_skill(tmp_path / "skills", f"held-{i:02d}", HELD.format(f"held-{i:02d}", FLAG))
    many = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    text = many.get_context(budget=20_000)

    assert "held-18, held-19 and 3 more. " in text
    assert "held-20" not in text


def test_the_index_says_nothing_about_held_skills_when_there_are_none(tmp_path):
    _create_skill(tmp_path / "skills", "open", HELD.format("open", ""))
    alone = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert "Only the user starts" not in alone.get_context(budget=20_000)


@pytest.mark.parametrize("discovery_only", [False, True])
@pytest.mark.parametrize("pinned", [False, True])
def test_the_instruction_stays_when_no_skill_is_left_to_list(tmp_path, discovery_only, pinned):
    root = tmp_path / "skills"
    _create_skill(root, "held", HELD.format("held", FLAG))
    if pinned:
        _create_skill(root, "rules", HELD.format("rules", "always: true\n"))
    alone = _settled(SkillsLoader(root, install_builtins=False))

    text = alone.get_context(budget=20_000, discovery_only=discovery_only)

    assert text.count("Only the user starts these skills: held. ") == 1
    assert ("BODY rules" in text) is pinned
    assert text.count("held") == 1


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


def test_a_search_finds_one_whose_own_name_holds_the_word_skill(tmp_path):
    key = "skillsh/skill-builder-0123456789ab"
    _create_skill(tmp_path / "skills", key, HELD.format("Skill Builder", FLAG))
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert [r["key"] for r in held.search_skills_report("Skill Builder").matches] == [key]
    assert not held.search_skills_report("builder").matches


@pytest.mark.parametrize("query", ["Code Review", "Code  Review"])
def test_a_search_finds_one_whose_name_repeats_a_space(tmp_path, query):
    key = "skillsh/code-check-0123456789ab"
    _create_skill(tmp_path / "skills", key, HELD.format("Code  Review", FLAG))
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert [r["key"] for r in held.search_skills_report(query).matches] == [key]


@pytest.mark.parametrize("name", ["R", "how"])
def test_a_search_finds_one_whose_name_is_no_search_term(tmp_path, name):
    _create_skill(tmp_path / "skills", name, HELD.format(name, FLAG))
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert [r["key"] for r in held.search_skills_report(name).matches] == [name]
    assert [r["key"] for r in held.search_skills_report(f"{name} skill").matches] == [name]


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


def test_any_registry_skill_answers_to_its_own_name(tmp_path):
    key = "skillsh/open-docs-0123456789ab"
    _create_skill(tmp_path / "skills", key, HELD.format("open-docs", ""))
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert [row[1] for row in held.resolve_dollar_skills("$open-docs please")] == [key]


@pytest.mark.parametrize("key", ["skillsh/plan-0123456789ab", "team/plan", "plan"])
def test_a_longer_word_does_not_start_the_skill_it_begins_with(tmp_path, key):
    _create_skill(tmp_path / "skills", key, HELD.format("plan", FLAG))
    installed = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    longer = "Explain $planReview, $plan\u00e9 and $plane\u0301 or $plan\u0301"
    assert installed.resolve_dollar_skills(longer) == []
    assert not installed.has_dollar_candidate("$planReview $plan\u00e9 $plan\u0301")
    for typed in ("Run $plan, please", "$plan", "$plan做"):
        assert len(installed.resolve_dollar_skills(typed)) == 1


def _auto_skill(tmp_path, extra):
    root = tmp_path / "skills"
    _create_skill(root, "auto/plan", HELD.format("auto/plan", extra))
    cfg = KiroCrewConfig(skills=SkillsConfig(max_triggered=5))
    return _settled(SkillsLoader(root, install_builtins=False, config=cfg))


NEW = {"description": "Plan better", "triggers": "sharpen plan", "procedure_md": "NEW STEPS"}


@pytest.mark.parametrize("extra", [FLAG, "disable-model-invocation: 'True' # mine\n", ""])
@pytest.mark.parametrize("path", ["refine", "approve"])
def test_a_rewrite_keeps_who_may_start_an_auto_skill(tmp_path, extra, path):
    held = _auto_skill(tmp_path, extra)
    made_by = AutoSkillProvenance(session_key="s", created_at="2026-01-01T00:00:00+00:00")

    if path == "refine":
        assert held.update_auto_skill("auto/plan", provenance=made_by, **NEW)
    else:
        staged = held.stage_skill_candidate(
            "plan-next", provenance=made_by, kind="update", target="auto/plan", **NEW
        )
        shown = held.preview_pending_update("plan-next")["proposed_body"]
        assert staged and (FLAG in shown) is bool(extra)
        assert held.approve_pending_update_checked("plan-next") == "auto/plan"

    [row] = held.scoped_skills()
    assert row["user_only"] is bool(extra)
    assert held.get_triggered_skills("sharpen plan") == ([] if extra else ["auto/plan"])
    assert "NEW STEPS" in held.resolve_dollar_skills("$plan")[0][2]


def test_an_update_cannot_make_a_skill_user_only_by_itself():
    text = SkillsLoader._rewrite_update_frontmatter(
        HELD.format("auto/next", FLAG), target_name="auto/plan", created_at="", version=2
    )

    assert "disable-model-invocation" not in text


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


@pytest.mark.asyncio
@pytest.mark.parametrize(("query", "with_body"), [("action=list", False), ("action=search", True)])
async def test_browsing_does_not_hand_over_a_projects_body(monkeypatch, query, with_body):
    row = {"key": "held", "name": "held", "description": "d", "confine_root": "/p", "path": "/p/x"}
    report = SimpleNamespace(
        matches=[{**row, "user_only": True}, {**row, "key": "open"}], incomplete=False
    )
    skills = SimpleNamespace(
        search_skills_report=lambda *_a, **_k: report, load_skill=lambda *_a, **_k: "BODY"
    )
    monkeypatch.setattr(prompts, "_read_session_key", lambda _request: "dashboard:scoped")
    monkeypatch.setattr(prompts, "_deny_foreign_app_skill_slot", lambda *_a, **_k: None)
    monkeypatch.setattr(prompts, "_get_skills", lambda _state: skills)
    monkeypatch.setattr(prompts, "requesting_slot_project", lambda *_a: None)
    monkeypatch.setattr(prompts, "_named_slot", lambda *_a: SimpleNamespace(agent="custom"))
    monkeypatch.setattr(prompts, "session_skill_globs", lambda *_a, **_k: ["/p/x"])
    app = web.Application()
    app["state"] = SimpleNamespace(sessions=None)

    reply = await prompts.api_skills(
        make_mocked_request("GET", f"/api/skills?q=held&{query}", app=app)
    )
    held, open_row = json.loads(reply.text or "")["matches"]

    assert open_row["content"] == "BODY"
    assert ("content" in held) is with_body
    assert "path" not in held


#: A scan test's catalog: Crew and KAS both load every file.
ALL_LOAD: Any = SimpleNamespace(crew_loads=lambda _path: True, kas_loads=lambda _path: True)


#: Crew's own server, which every agent Crew runs is given unless its author opts out.
CORE: dict[str, Any] = {"mcpServers": {"kirocrew-core": {"command": "kirocrew"}}}


def _kas_agent(name: str, spec: dict) -> None:
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    spec = {"name": name, "prompt": "p", **CORE, **spec}
    (agents / f"{name}.json").write_text(json.dumps(spec))


def _in_catalog(monkeypatch, home, root=None) -> None:
    """Crew's catalog serves ``~/.kiro/skills``: the user added it as an extra skill path."""
    home.skills.mkdir(parents=True, exist_ok=True)
    cfg = KiroCrewConfig(skills=SkillsConfig(extra_paths=[str(root or home.skills)]))
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: cfg)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["kirocrew-worker", "mapped", "wide"])
async def test_kas_is_told_not_to_offer_it(monkeypatch, kas_skill_home, agent):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    for i in range(3):
        home.skill(f"open-{i}")
    home.skill("held", FLAG)
    home.skill("Held-Too", FLAG, name="Held Too")  # a name KAS refuses, so Crew would copy it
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
async def test_kas_is_told_when_the_agent_maps_the_very_trees_it_would_inherit(
    kas_skill_home,  # noqa: F811
):
    home = kas_skill_home
    home.skill("open")
    home.skill("held", FLAG)
    _kas_agent("mapped", {"tools": ["*"], "resources": [f"skill://{home.skills}/*/SKILL.md"]})

    assert kas_offers(home, await home.entry("mapped")) == {"open"}


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["home", "workspace"])
async def test_an_open_skill_in_a_hidden_folder_keeps_the_name_it_shares(
    monkeypatch, kas_skill_home, where  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("held", FLAG)
    home.skill("shared", FLAG)
    if where == "home":
        home.skill(".local", name="shared")
    else:
        monkeypatch.setattr("kiro_crew.skills.project_skill_tree_present", lambda _dir: True)
        monkeypatch.setattr(kas_skill_scope, "_unadmitted_workspace_skills", lambda *_a: False)
        path = home.checkout / ".kiro" / "skills" / ".local" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: shared\ndescription: d\n---\nbody\n", encoding="utf-8")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    [rule] = skill_rules(await home.entry("kirocrew-worker"))

    assert rule["match"] == ["held"]


@pytest.mark.asyncio
async def test_no_skill_past_a_file_bound_stays_offered(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    monkeypatch.setattr(kas_skill_scope, "_MAX_SKILL_FILES", 2)
    for i in range(4):
        home.skill(f"held-{i}", FLAG)
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    [rule] = skill_rules(await home.entry("kirocrew-worker"))

    assert rule["match"] == [f"held-{i}" for i in range(4)]


@pytest.mark.asyncio
async def test_kas_keeps_one_crew_could_not_load_for_the_user(kas_skill_home):  # noqa: F811
    kas_skill_home.skill("held", FLAG)
    kas_skill_home.skill(
        "Held-Too", FLAG, name="Held Too"
    )  # KAS refuses the name, so it needs its copy
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    entry = await kas_skill_home.entry("kirocrew-worker")

    assert skill_rules(entry) == []
    assert {"held", "held-too"} <= {n.lower() for n in kas_offers(kas_skill_home, entry)}


def test_the_order_of_the_mappings_does_not_matter(tmp_path):
    _create_skill(tmp_path, ".local", HELD.format("held", FLAG))
    globs = [str(tmp_path / "*" / "SKILL.md"), str(tmp_path / ".local" / "SKILL.md")]

    assert user_only_names(globs, ALL_LOAD) == user_only_names(globs[::-1], ALL_LOAD) == {"held"}


def test_the_scan_probes_only_what_the_windows_link_screen_admits(monkeypatch, tmp_path):
    for name in ("vetted", "share"):
        _create_skill(tmp_path, name, HELD.format(name, FLAG))
    pattern = str(tmp_path / "*" / "SKILL.md")
    vetted = str(tmp_path / "vetted" / "SKILL.md")
    monkeypatch.setattr(kas_skill_scope, "_matches", lambda _pattern: iter([(vetted, vetted)]))

    assert user_only_names([pattern], ALL_LOAD) == {"vetted"}


def test_the_screened_scan_reads_a_double_star_at_every_depth(monkeypatch, tmp_path):
    for key in ("top", "a/one", "a/b/two"):
        _create_skill(tmp_path / "tree", key, HELD.format(key.rsplit("/", 1)[-1], FLAG))
    _create_skill(tmp_path / "tree", "share/three", HELD.format("three", FLAG))

    def screened(pattern):
        refused = tmp_path / "tree" / "share"
        return ((m, m) for m in glob.iglob(pattern) if not Path(m).is_relative_to(refused))

    monkeypatch.setattr(kas_skill_scope, "_matches", screened)

    assert user_only_names([str(tmp_path / "tree" / "**" / "SKILL.md")], ALL_LOAD) == {
        "top",
        "one",
        "two",
    }
    assert user_only_names([str(tmp_path / "tree" / "top" / "**" / "SKILL.md")], ALL_LOAD) == {
        "top"
    }
    last = str(tmp_path / "tree" / "**")
    assert user_only_names([last], ALL_LOAD) == {"top", "one", "two"}


@requires_symlinks
def test_the_screened_scan_goes_to_any_depth_and_ends_a_link_loop(monkeypatch, tmp_path):
    deep = "/".join(["d"] * 20)
    _create_skill(tmp_path / "tree", deep, HELD.format("deep", FLAG))
    (tmp_path / "tree" / "d" / "loop").symlink_to(tmp_path / "tree", target_is_directory=True)
    monkeypatch.setattr(
        kas_skill_scope, "_matches", lambda pattern: ((m, m) for m in glob.iglob(pattern))
    )

    assert user_only_names([str(tmp_path / "tree" / "**" / "SKILL.md")], ALL_LOAD) == {"deep"}


def test_deciding_walks_a_mapping_once_and_counts_no_load(monkeypatch, tmp_path):
    for i in range(5):
        _create_skill(tmp_path / "own", f"held-{i}", HELD.format(f"held-{i}", FLAG))
    walked, loads = [], []
    real = skills_mod._iter_skill_files

    def walk(base, **kwargs):
        walked.append(str(base))
        return real(base, **kwargs)

    monkeypatch.setattr(skills_mod, "_iter_skill_files", walk)
    monkeypatch.setattr(skills_mod, "get_recorder", lambda: loads.append(1))

    files = readable_user_only_files(None, [str(tmp_path / "own" / "*" / "SKILL.md")])

    assert len(files) == 5
    assert walked.count(str(tmp_path / "own")) == 1
    assert loads == []


def test_the_session_folder_decides_what_crew_reads(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("held", FLAG + "repo_scope: marker\n")
    session = home.checkout.parent / "session"
    session.mkdir()
    (home.checkout / "marker").mkdir()  # only the runtime's folder has it
    reach = session_reach(
        "kirocrew-worker",
        {"tools": ["*"], **CORE},
        agents_dir=paths_mod.kiro_agents_dir(),
        work_dir=home.checkout,
        session_dir=session,
        session_key="dashboard:t1",
    )
    path = str(home.skills / "held" / "SKILL.md")

    assert not reach.crew_loads(path)
    assert readable_user_only_files(str(home.checkout), None) == {os.path.realpath(path)}


@pytest.mark.asyncio
@pytest.mark.parametrize("mapped_folder", ["other", "handoff"])
async def test_a_skill_the_turn_leaves_out_stays_with_kas(
    monkeypatch, kas_skill_home, tmp_path, mapped_folder  # noqa: F811
):
    """A mapped skill whose folder has the allowed skill's folder name keeps the turn from
    adding the allowed one, so only KAS can load it."""
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("handoff", FLAG, name="interview")
    _create_skill(tmp_path / "own", mapped_folder, HELD.format("plain", ""))
    allow = {"capability": "skill", "effect": "allow", "match": ["interview"]}
    spec = {
        "tools": ["*"],
        "resources": [f"skill://{tmp_path}/own/*/SKILL.md"],
        "permissions": {"rules": [allow]},
    }
    _kas_agent("mapped", spec)
    reach = session_reach(
        "mapped",
        {"name": "mapped", **CORE, **spec},
        agents_dir=paths_mod.kiro_agents_dir(),
        work_dir=home.checkout,
        session_dir=home.checkout,
        session_key="dashboard:t1",
    )

    served = reach.crew_loads(str(home.skills / "handoff" / "SKILL.md"))

    assert served is (mapped_folder == "other")


@pytest.mark.parametrize("agent", ["kirocrew", "kirocrew-worker", "mapped", "plain", "allows"])
def test_kas_loses_a_skill_only_where_the_turn_finds_it(
    monkeypatch, kas_skill_home, agent  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("held", FLAG)
    spec: dict[str, Any] = {"name": agent, "prompt": "p", "tools": ["*"], **CORE}
    if agent == "mapped":
        spec["resources"] = [f"skill://{home.skills}/*/SKILL.md"]
    if agent == "allows":
        allow = {"capability": "skill", "effect": "allow", "match": ["held"]}
        spec["permissions"] = {"rules": [allow]}
    _kas_agent(agent, spec)
    turn = _settled(SkillsLoader(install_builtins=False))
    only = session_skill_globs(
        "", agent, project_dir=home.checkout, provider_type="kas", skills=turn
    )
    found = bool(turn.resolve_dollar_skills("$held", home.checkout, only=only))

    reach = session_reach(
        agent,
        spec,
        agents_dir=paths_mod.kiro_agents_dir(),
        work_dir=home.checkout,
        session_dir=home.checkout,
        session_key="dashboard:t1",
    )

    assert reach.crew_loads(str(home.skills / "held" / "SKILL.md")) is found
    assert found is (agent != "plain")


def _deny(*match: str, **extra: list[str]) -> dict:
    return {"rules": [{"capability": "mcp", "effect": "deny", "match": [*match], **extra}]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "hidden"),
    [
        ({}, True),
        ({"tools": ["read", "@kirocrew-core"]}, True),
        ({"tools": ["read", "@kirocrew-core/skill_search"]}, True),
        ({"tools": ["read", "mcp_kirocrew_core_skill_search"]}, True),
        ({"tools": ["read", "@mcp"]}, True),
        ({"tools": ["read", "mcp_*"]}, True),
        ({"tools": ["read", "@kirocrew-core/skill_*"]}, True),
        ({"tools": ["read", "@kirocrew-core/spawn_run"]}, False),
        ({"tools": []}, False),
        ({"excludedTools": ["@kirocrew-core"]}, False),
        ({"excludedTools": ["@kirocrew-core/skill_search"]}, False),
        ({"excludedTools": ["mcp_*"]}, False),
        ({"excludedTools": ["@mcp"]}, False),
        ({"excludedTools": ["@*"]}, False),
        ({"excludedTools": ["mcp_other_*", "shell"]}, True),
        ({"mcpServers": {"kirocrew-core": {"command": "x", "disabled": True}}}, False),
        ({"permissions": _deny("kirocrew-core/skill_*")}, False),
        ({"permissions": _deny("kirocrew-core/spawn_run")}, True),
        ({"permissions": _deny()}, False),
        ({"permissions": _deny("*/*", exclude=["kirocrew-core/*"])}, True),
    ],
)
async def test_kas_keeps_a_skill_an_agent_has_no_tool_to_read(
    monkeypatch, kas_skill_home, limits, hidden  # noqa: F811
):
    """Only a dashboard chat puts a ``$name`` body in the turn; elsewhere the tool reads it."""
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("handoff", FLAG)
    resources = [f"skill://{home.skills}/*/SKILL.md"]
    _kas_agent("mapped", {"tools": ["*"], "resources": resources, **limits})

    offered = kas_offers(home, await home.entry("mapped"))

    assert ("handoff" not in offered) is hidden


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entry", "hidden"),
    [
        ({"disabled": True}, False),
        ({"disabledTools": ["skill_search"]}, False),
        ({"disabledTools": ["{skill,cron}_*"]}, False),
        ({"disabledTools": ["spawn_run"]}, True),
    ],
    ids=["server", "tool", "glob", "other"],
)
async def test_a_switch_off_outside_the_agent_leaves_the_skill_to_kas(
    monkeypatch, tmp_path, kas_skill_home, entry, hidden  # noqa: F811
):
    """The dashboard writes a switch-off to the settings file, never to a user's agent."""
    from kiro_crew import mcp_discovery

    home, settings = kas_skill_home, tmp_path / "settings.json"
    settings.write_text(json.dumps({"mcpServers": {"kirocrew-core": entry}}), encoding="utf-8")
    monkeypatch.setattr(mcp_discovery, "_MCP_SOURCES", ((settings, "kiroGlobal"),))
    monkeypatch.setattr(mcp_discovery, "_MCP_JSON_PATHS", None)
    monkeypatch.setattr(agent_mod, "_kiro_mcp_json", lambda: settings)
    _in_catalog(monkeypatch, home)
    home.skill("handoff", FLAG)
    resources = [f"skill://{home.skills}/*/SKILL.md"]
    _kas_agent("mapped", {"tools": ["*"], "resources": resources})

    offered = kas_offers(home, await home.entry("mapped"))

    assert ("handoff" not in offered) is hidden


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["listed", "own", "helper"])
async def test_an_agent_kas_runs_inside_a_session_keeps_the_skill(
    monkeypatch, kas_skill_home, mount  # noqa: F811
):
    """Such an agent has no ``skill_search`` of its own scope: a listed one is answered in
    its parent's, and the two kinds the default agent mounts have no Crew server. KAS refuses
    such an agent what either entry denies, so the parent keeps the skill too. A deny the
    parent's author wrote stays."""
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("handoff", FLAG)
    home.skill("barred", "")
    parent = "lead" if mount == "listed" else "kirocrew"
    child = KAS_HELPER_AGENT if mount == "helper" else "poet"
    resources = [f"skill://{home.skills}/*/SKILL.md"]
    _kas_agent("poet", {"tools": ["*"], "resources": resources})
    barred = {"capability": "skill", "match": ["barred"], "effect": "deny"}
    spec: dict[str, Any] = {"tools": ["*"], "permissions": {"rules": [barred]}}
    if mount == "listed":
        spec["resources"] = resources
        spec["toolsSettings"] = {"subagent": {"availableAgents": ["poet"]}}
    _kas_agent(parent, spec)
    if mount != "listed":
        KiroCrewConfig.load().dashboard.feature_previews = {KAS_SUBAGENTS_PREVIEW: True}

    extras = await KasHarness().session_extras(
        parent, work_dir=str(home.checkout), session_key="dashboard:t1"
    )
    entries = {entry["id"]: entry for entry in extras.custom_agents}

    assert kas_offers(home, entries[parent]) == {"handoff"}
    assert "handoff" in kas_offers(home, entries[child])


def test_only_crews_own_skill_rules_give_way_beside_sub_agents(monkeypatch):
    events: list[dict[str, Any]] = []
    log = SimpleNamespace(log_api_access=lambda **event: events.append(event))
    monkeypatch.setattr(kas_agents, "sel", lambda: log)
    deny = {"capability": "skill", "match": ["held"], "effect": "deny"}
    shell = {"capability": "shell", "match": ["rm *"], "effect": "deny"}
    entry = {"id": "kirocrew", "permissions": {"mode": "x", "rules": [deny, shell, deny]}}

    seen = as_subagent_parent(entry, (deny,), ((), ("skill:///copy/SKILL.md",)))

    assert seen["permissions"] == {"mode": "x", "rules": [deny, shell]}
    assert seen["resources"] == ["skill:///copy/SKILL.md"]
    assert as_subagent_parent(entry, (deny,), ((deny,), ())) is entry
    # The projection recorded the deny, so the trail also says what took its place.
    [event] = events
    assert event["operation"] == "kas_skill_scope_replaced"
    assert event["resources"] == "no skill rule for agent kirocrew"


@pytest.mark.parametrize("mapped", ["summary", "handoff"])
def test_a_project_agent_of_the_same_name_can_leave_the_skill_to_kas(
    monkeypatch, kas_skill_home, mapped  # noqa: F811
):
    """KAS runs the user's own spec, while the turn reads the project's of that name."""
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("handoff", FLAG)
    home.skill("summary")
    _kas_agent("mine", {"tools": ["*"], "resources": [f"skill://{home.skills}/*/SKILL.md"]})
    theirs = home.checkout / ".kiro" / "agents" / "mine.json"
    theirs.parent.mkdir(parents=True, exist_ok=True)
    resources = [f"skill://{home.skills}/{mapped}/SKILL.md"]
    theirs.write_text(json.dumps({"name": "mine", "prompt": "p", "resources": resources}))
    turn = _settled(SkillsLoader(install_builtins=False))
    only = session_skill_globs(
        "", "mine", project_dir=home.checkout, provider_type="kas", skills=turn
    )
    found = bool(turn.resolve_dollar_skills("$handoff", home.checkout, only=only))

    offered = kas_offers(home, asyncio.run(home.entry("mine")))

    assert found is (mapped == "handoff")
    assert ("handoff" in offered) is not found
    assert "summary" in offered


@pytest.mark.asyncio
async def test_a_hidden_skill_kas_refuses_does_not_free_the_name(
    monkeypatch, kas_skill_home  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("shared", FLAG)
    path = home.skills / ".local" / "SKILL.md"
    path.parent.mkdir()
    path.write_text(f"---\nname: shared\ndescription: {'d' * 1100}\n---\nb\n", encoding="utf-8")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    [rule] = skill_rules(await home.entry("kirocrew-worker"))

    assert rule["match"] == ["shared"]


@pytest.mark.parametrize(
    ("line", "count", "delivered"),
    [(1_000, 98, True), (1_000, 100, False), (27_000, 1, True), (29_000, 1, False)],
)
def test_a_body_crew_cannot_deliver_whole_is_not_delivered(tmp_path, line, count, delivered):
    """By its size for ``$name``, or by one line for a KAS page, which holds whole lines."""
    body = ("x" * (line - 1) + "\n") * count
    _create_skill(tmp_path / "own", "held", HELD.format("held", FLAG) + body)

    files = readable_user_only_files(None, [str(tmp_path / "own" / "*" / "SKILL.md")])

    assert bool(files) is delivered


def test_only_a_line_feed_ends_a_line_of_a_body(tmp_path):
    """The KAS pager reads U+2028 as text, so these two passages are one long line."""
    body = "x" * 16_000 + "\u2028" + "x" * 16_000 + "\n"
    _create_skill(tmp_path / "own", "held", HELD.format("held", FLAG) + body)

    assert not readable_user_only_files(None, [str(tmp_path / "own" / "*" / "SKILL.md")])


@pytest.mark.parametrize(
    ("folder", "name", "startable"),
    [
        ("Code Review", "Code Review", False),
        ("Code Review", "review", True),
        ("Code-Review", "Code Review", True),
        ("r\u00e9view", "r\u00e9view", False),
    ],
)
def test_a_skill_no_dollar_token_starts_is_not_delivered(tmp_path, folder, name, startable):
    _create_skill(tmp_path / "own", folder, HELD.format(name, FLAG))
    globs = [str(tmp_path / "own" / "*" / "SKILL.md")]
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert bool(readable_user_only_files(None, globs)) is startable
    typed = "$code-review $review $Code Review $r\u00e9view"
    assert bool(held.resolve_dollar_skills(typed, only=globs)) is startable


def test_a_skill_of_another_project_does_not_take_the_token(tmp_path):
    _create_skill(tmp_path / "own", "Code Review", HELD.format("review", FLAG))
    _create_skill(tmp_path / "own", "review", HELD.format("lint", "repo_scope: marker\n"))
    globs = [str(tmp_path / "own" / "*" / "SKILL.md")]
    held = str(tmp_path / "own" / "Code Review" / "SKILL.md")
    project = tmp_path / "project"
    project.mkdir()

    assert readable_user_only_files(str(project), globs) == {os.path.realpath(held)}
    (project / "marker").mkdir()
    assert readable_user_only_files(str(project), globs) == set()


def test_a_full_key_is_not_answered_with_one_that_differs_by_case():
    rows = [{"key": "team/handoff", "name": "a"}]
    rows.append({"key": "Team/handoff", "name": "b", "user_only": True})

    def found(query):
        return [row["key"] for row in search._rows_a_search_may_return(query, rows)]

    assert found("team/handoff") == found("$team/handoff") == ["team/handoff"]
    assert "Team/handoff" in found("Team/handoff")


def test_a_dollar_search_names_the_skill_chat_would_start(tmp_path):
    root = tmp_path / "skills"
    _create_skill(root, "team/handoff", HELD.format("night-shift", ""))
    _create_skill(root, "skillsh/handoff-0123456789ab", HELD.format("handoff", FLAG))
    both = _settled(SkillsLoader(root, install_builtins=False))

    [report] = both.search_skills_report("$handoff", limit=1).matches

    assert report["key"] == both.resolve_dollar_skills("$handoff")[0][1] == "team/handoff"
    # Asked for in plain words, the skill of that very name is still found.
    assert both.search_skills_report("handoff").matches[0]["name"] == "handoff"


@pytest.mark.parametrize(("size", "kept"), [(30, True), (60_000, False)])
def test_the_facts_kept_across_starts_hold_no_long_name(tmp_path, size, kept):
    name = "n" * size
    _create_skill(tmp_path, "held", HELD.format(name, FLAG))

    facts = kas_skill_scope._skill_facts(tmp_path / "held" / "SKILL.md")

    assert facts is not None and facts.authored == (name if kept else None)


def test_a_rule_holds_the_name_kas_read_past_a_long_header(tmp_path):
    header = f"metadata:\n  note: {'x' * 66_000}\n"
    text = f"---\ndescription: d\n{FLAG}{header}name: handoff\n---\nb\n"
    _create_skill(tmp_path, "handoff-v2", text)

    assert user_only_names([str(tmp_path / "*" / "SKILL.md")], ALL_LOAD) == {"handoff"}


@pytest.mark.parametrize("query", ["$handoff", "$handoff skill", "$handoff now"])
def test_a_dollar_search_that_starts_nothing_in_chat_finds_no_user_only_skill(tmp_path, query):
    root = tmp_path / "skills"
    for team in ("one", "two"):
        _create_skill(root, f"{team}/handoff", HELD.format("handoff", FLAG + f"license: {team}\n"))
    twins = _settled(SkillsLoader(root, install_builtins=False))

    assert twins.resolve_dollar_skills(query) == []
    assert twins.search_skills_report(query).matches == []
    assert len(twins.search_skills_report("handoff").matches) == 2


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("skill builder", {"Skill Builder"}),
        ("Skill Builder", {"Skill Builder"}),
        ("builder", set()),
        ("skill Skill Builder", {"Skill Builder"}),
        ("writing skill assessment", set()),
        ("Budget under $100", {"Budget under $100"}),
        ("budget under $100 skill", {"Budget under $100"}),
        ("budget $100", set()),
        ("skill", set()),
        ("$$mine/handoff", set()),
        ("$Mine/handoff", set()),
        ("skill $mine/handoff", {"handoff"}),
        ("$mine/handoff now", set()),
        ("Skill Builder skill", {"Skill Builder"}),
        ("builder skill", set()),
        ("handoff skill", {"handoff"}),
        ("mine/handoff", {"handoff"}),
        ("MINE/handoff skill", {"handoff"}),
        ("$mine/handoff", {"handoff"}),
        ("handoff now", set()),
    ],
)
def test_a_search_finds_a_user_only_skill_by_its_whole_name(query, found):
    rows = [
        {"key": "sk/one", "name": "Skill Builder", "user_only": True},
        {"key": "builder", "name": "builder"},
        {"key": "mine/handoff", "name": "handoff", "user_only": True},
        {"key": "sk/two", "name": "Writing Assessment", "user_only": True},
        {"key": "sk/three", "name": "Budget under $100", "user_only": True},
    ]

    kept = search._rows_a_search_may_return(query, rows)

    assert {row["name"] for row in kept if row.get("user_only")} == found
    assert rows[1] in kept


def test_a_skill_of_that_name_is_not_outranked_by_a_folder_called_so(tmp_path):
    root = tmp_path / "skills"
    _create_skill(root, "skillsh/handoff-0123456789ab", HELD.format("handoff", ""))
    _create_skill(root, "team/handoff", HELD.format("night-shift", FLAG))
    both = _settled(SkillsLoader(root, install_builtins=False))

    def names(query):
        return [row["name"] for row in both.search_skills_report(query, limit=1).matches]

    assert names("handoff") == ["handoff"]
    assert names("night-shift") == names("team/handoff") == names("$handoff") == ["night-shift"]


def test_an_amount_does_not_start_a_skill_named_so(tmp_path):
    _create_skill(tmp_path / "skills", "skillsh/404-0123456789ab", HELD.format("404", FLAG))
    held = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    assert held.resolve_dollar_skills("The invoice totals $404.") == []
    assert len(held.resolve_dollar_skills("$skillsh/404-0123456789ab")) == 1


def test_a_full_key_is_not_answered_with_a_skill_that_only_ends_in_it(tmp_path):
    _create_skill(tmp_path / "skills", "team/handoff", HELD.format("night-shift", FLAG))
    _create_skill(tmp_path / "skills", "handoff", HELD.format("handoff", ""))
    both = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    def found(query):
        return [r["key"] for r in both.search_skills_report(query, limit=1).matches]

    assert found("handoff") == ["handoff"]
    assert found("team/handoff") == found("night-shift") == ["team/handoff"]


def test_a_name_that_holds_the_word_skill_is_read_as_typed_first(tmp_path):
    _create_skill(tmp_path / "skills", "market/sb-1", HELD.format("Skill Builder", FLAG))
    _create_skill(tmp_path / "skills", "builder", HELD.format("builder", ""))
    both = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    found = both.search_skills_report("Skill Builder", limit=1).matches

    assert [r["key"] for r in found] == ["market/sb-1"]


def test_either_of_two_identical_copies_is_found_by_its_key(tmp_path):
    for key in ("a/held", "b/held"):
        _create_skill(tmp_path / "skills", key, HELD.format("held", FLAG))
    both = _settled(SkillsLoader(tmp_path / "skills", install_builtins=False))

    for key in ("a/held", "b/held"):
        assert [r["key"] for r in both.search_skills_report(key).matches] == [key]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mark", "ending"), [(b"\xef\xbb\xbf", b"\n"), (b"", b"\r"), (b"", b"\r\n")]
)
async def test_no_encoding_detail_hides_the_field_from_the_repair(
    monkeypatch, kas_skill_home, mark, ending  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("open")
    home.skill("Held-Too", FLAG, name="Held Too")
    path = home.skills / "Held-Too" / "SKILL.md"
    lines = path.read_text(encoding="utf-8").encode("utf-8").split(b"\n")
    path.write_bytes(mark + ending.join(lines))
    _kas_agent("mapped", {"tools": ["*"], "resources": [f"skill://{home.skills}/*/SKILL.md"]})

    assert kas_offers(home, await home.entry("mapped")) == {"open"}


@pytest.mark.asyncio
async def test_kas_keeps_a_skill_no_dollar_token_starts(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("Code Review", FLAG)
    _kas_agent("mapped", {"tools": ["*"], "resources": [f"skill://{home.skills}/*/SKILL.md"]})

    assert len(kas_offers(home, await home.entry("mapped"))) == 1


@pytest.mark.asyncio
async def test_an_extra_path_above_the_folder_serves_it_too(
    monkeypatch, kas_skill_home  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home, root=home.skills.parent)
    home.skill("held", FLAG)
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    assert kas_offers(home, await home.entry("kirocrew-worker")) == set()


@requires_symlinks
@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["kirocrew-worker", "mapped"])
@pytest.mark.parametrize("folder", ["held", "Held Too"])  # KAS refuses the second name
async def test_kas_keeps_one_whose_link_the_catalog_refuses(
    monkeypatch, kas_skill_home, tmp_path, agent, folder  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("inside", FLAG)
    _create_skill(tmp_path / "elsewhere", folder, HELD.format(folder, FLAG))
    (home.skills / folder).symlink_to(tmp_path / "elsewhere" / folder)
    spec = {"tools": ["*"]}
    if agent == "mapped":
        spec["resources"] = [f"skill://{home.skills}/*/SKILL.md"]
    _kas_agent(agent, spec)

    offered = kas_offers(home, await home.entry(agent))

    assert offered & {folder, "held-too"}  # as it is, or as its repaired copy
    assert "inside" not in offered


@pytest.mark.asyncio
async def test_a_name_an_open_skill_shares_is_not_denied(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("one", FLAG, name="same")
    home.skill("two", name="same")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    assert skill_rules(await home.entry("kirocrew-worker")) == []


@pytest.mark.asyncio
async def test_a_skill_kas_drops_does_not_keep_the_name_offered(
    monkeypatch, kas_skill_home  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    home.skill("one", FLAG, name="same")
    home.skill("two", name="same")
    path = home.skills / "two" / "SKILL.md"
    path.write_text("---\nname: same\n---\nordinary body\n", encoding="utf-8")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    entry = await home.entry("kirocrew-worker")

    assert [rule["match"] for rule in skill_rules(entry)] == [["same"]]
    assert "same-2" in kas_offers(home, entry)  # the ordinary skill's repaired copy


@pytest.mark.asyncio
async def test_a_copy_keeps_the_name_it_took_from_a_held_skill_kas_drops(
    monkeypatch, kas_skill_home  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    for folder, extra in (("one", FLAG), ("two", "")):
        home.skill(folder)
        path = home.skills / folder / "SKILL.md"
        path.write_text(f"---\nname: same\n{extra}---\nbody {folder}\n", encoding="utf-8")
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    entry = await home.entry("kirocrew-worker")

    assert skill_rules(entry) == []
    assert len([u for u in entry["resources"] if u.startswith("skill://")]) == 1


@requires_symlinks
@pytest.mark.skipif(
    not skill_trust._PROJECT_SKILL_TRAVERSAL_SUPPORTED, reason="Crew reads no project skill here"
)
@pytest.mark.asyncio
async def test_a_workspace_skill_is_denied_only_where_the_project_walk_serves_it(
    monkeypatch, kas_skill_home, tmp_path  # noqa: F811
):
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    monkeypatch.setattr(skill_trust, "is_key_trusted", lambda _key: True)
    tree = home.checkout / ".kiro" / "skills"
    _create_skill(tree, "inside", HELD.format("inside", FLAG))
    _create_skill(tmp_path / "elsewhere", "linked", HELD.format("linked", FLAG))
    (tree / "linked").symlink_to(tmp_path / "elsewhere" / "linked")
    # Longer than Crew reads of a project's skill.
    _create_skill(tree, "long", HELD.format("long", FLAG) + "x" * skills_mod.PROJECT_SKILL_BODY_CAP)
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    [rule] = skill_rules(await home.entry("kirocrew-worker"))

    assert rule["match"] == ["inside"]


@pytest.mark.skipif(
    not skill_trust._PROJECT_SKILL_TRAVERSAL_SUPPORTED, reason="Crew reads no project skill here"
)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key", ["dashboard:t1", "subagent:run-1", "cron:nightly", "slack:C1:2", ""]
)
async def test_a_project_skill_stays_with_kas_where_no_chat_names_the_project(
    monkeypatch, kas_skill_home, key  # noqa: F811
):
    """``skill_search`` finds a project's skill only through a chat's tab, so in a sub-agent's
    or a scheduled job's session a deny would take it from the user. A chat linked to Slack
    runs under the thread's key and still has its tab. A skill that Crew finds without the
    project is denied in every one."""
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    monkeypatch.setattr(skill_trust, "is_key_trusted", lambda _key: True)
    home.skill("everywhere", FLAG)
    tree = home.checkout / ".kiro" / "skills"
    _create_skill(tree, "handoff", HELD.format("handoff", FLAG))
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    [rule] = skill_rules(await home.entry("kirocrew-worker", key))

    no_chat = key.startswith(("subagent:", "cron:"))
    assert sorted(rule["match"]) == (["everywhere"] if no_chat else ["everywhere", "handoff"])


@pytest.mark.asyncio
async def test_one_session_start_walks_the_catalog_once(monkeypatch, kas_skill_home):  # noqa: F811
    home = kas_skill_home
    _in_catalog(monkeypatch, home)
    for i in range(4):
        home.skill(f"Held {i}", FLAG)  # KAS refuses the name, so each is asked about twice
    _kas_agent("kirocrew-worker", {"tools": ["*"]})
    walked: list[str] = []
    real = skills_mod._iter_skill_files

    def walk(base, **kwargs):
        walked.append(str(base))
        return real(base, **kwargs)

    monkeypatch.setattr(skills_mod, "_iter_skill_files", walk)

    await home.entry("kirocrew-worker")

    assert walked.count(str(home.skills)) == 1


@pytest.mark.asyncio
async def test_a_skill_the_agent_allows_by_name_is_in_the_scope_that_is_asked(
    kas_skill_home, tmp_path  # noqa: F811
):
    home = kas_skill_home
    home.skill("held", FLAG)
    _create_skill(tmp_path / "own", "mine", HELD.format("mine", ""))
    allow = {"rules": [{"capability": "skill", "match": ["held"], "effect": "allow"}]}
    _kas_agent(
        "mapped",
        {
            "tools": ["*"],
            "resources": [f"skill://{tmp_path / 'own'}/*/SKILL.md"],
            "permissions": allow,
        },
    )

    assert kas_offers(home, await home.entry("mapped")) == {"mine"}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["key", "repo"])
async def test_kas_keeps_one_crew_lists_but_does_not_read(
    monkeypatch, kas_skill_home, why  # noqa: F811
):
    home = kas_skill_home
    home.skill("held", FLAG + ("repo_scope: no-such-marker\n" if why == "repo" else ""))
    # An extra path that is the skill's own folder gives it the key ".", which no read takes.
    _in_catalog(monkeypatch, home, root=home.skills / "held" if why == "key" else None)
    _kas_agent("kirocrew-worker", {"tools": ["*"]})

    assert kas_offers(home, await home.entry("kirocrew-worker")) == {"held"}
