"""``worker_capabilities`` answers for skills: what the worker's own scope holds.

A conductor's skill scope is its mapping, so a skill only its worker reaches is one
it cannot see. Pinned here, over the real installed worker spec and a real skills
loader: the answer is true for a Bot whose Abilities add no skill (the whole
catalog, plus on KAS the skills KAS loads by itself), for an unmapped worker on
Kiro CLI beside a ``~/.kiro/skills`` tree (only that tree), and for a Bot with
skills added (only those); a skill the worker lacks is answered with who can add
it; and a scope that cannot be read is said so instead of answered "no".

A Bot's worker never runs on Kiro CLI (``mate_worker.worker_kit_backend_refusal``),
so the Kiro CLI case is a custom agent's worker.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import agent, mate_worker
from kiro_crew import mcp_worker_capabilities as tool_mod
from kiro_crew.agent_materialization import service_agents
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config import paths
from kiro_crew.dashboard.handlers import worker_capabilities as route_mod
from kiro_crew.skills import SkillsLoader, skills_dir

BOT = "pixel"
WORKER = mate_worker.MATE_WORKER_AGENT


def _skill(root, folder: str, name: str = "") -> None:
    """A skill file at ``root/folder/SKILL.md`` named *name* (the folder's last part)."""
    name = name or folder.rsplit("/", 1)[-1]
    (root / folder).mkdir(parents=True, exist_ok=True)
    (root / folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill named {name}\n---\nbody of {name}\n",
        encoding="utf-8",
    )


def _bot_file(*skills: str) -> None:
    """The Bot's own file, its Abilities: the *skills* added to its worker."""
    resources = [f"skill://{skills_dir()}/{name}/SKILL.md" for name in skills]
    spec = {"name": BOT, "prompt": "p", "tools": [], "mcpServers": {}, "resources": resources}
    (paths.mate_agents_dir() / f"{BOT}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """A Bot's chat about to dispatch its own worker, on KAS.

    The installed worker spec, two skills in the data home's catalog and a kiro home
    under ``tmp_path``. Returns ``ask(query)``: the skill fields of the route's answer
    for that caller. Its ``agent`` and its server answer (``worker_has``, ``matches``)
    are checked here: every query in this file is a whole skill name that no server
    or tool name contains, so the server answer is always a no.
    """
    home = tmp_path / "kiro-home"
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: home)
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path / "agents")
    (tmp_path / "agents").mkdir()
    service_agents._install_mate_worker_agent()
    for name in ("aws-ada", "zeta-notes"):
        _skill(skills_dir(), name)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, **_: BOT)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda _cfg, _crew: ACP_BACKEND_KAS)
    monkeypatch.setattr(route_mod, "_own_worker_member", lambda *_a: BOT)
    loader = SkillsLoader(install_builtins=False)
    slot = SimpleNamespace(key="chat-1", agent=mate_worker.MATE_CONDUCTOR_AGENT, project="")

    def ask(query: str, backend: str = "") -> dict:
        answer = route_mod._answer(slot, "", query, False, backend, loader)
        assert answer is not None and answer.pop("agent") == WORKER
        assert answer.pop("matches") == [] and answer.pop("worker_has") is False
        return answer

    return ask


def _custom_agent(tmp_path, monkeypatch, backend: str, **fields) -> route_mod._Worker:
    """A custom agent ``reviewer`` as a plain conductor's worker on *backend*."""
    agents = tmp_path / "user-agents"
    agents.mkdir()
    spec = {"name": "reviewer", "prompt": "p", "tools": ["fs_read"], "mcpServers": {}, **fields}
    (agents / "reviewer.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent_discovery_parts.spec_reads._KIRO_AGENTS_DIR", agents)
    return route_mod._Worker("reviewer", "", None, backend, spec)


def test_a_bot_with_no_skill_added_reaches_the_whole_catalog(bot):
    """The report this exists for: the Bot cannot see ``aws-ada``, its worker can."""
    _bot_file()
    assert bot("aws-ada") == {"skills": ["aws-ada"]}
    assert bot("zeta-notes") == {"skills": ["zeta-notes"]}


def test_on_kas_it_also_reaches_the_skills_kas_loads_by_itself(bot):
    """KAS loads ``~/.kiro/skills`` for a worker no rule narrows; the catalog does not
    list that tree, so without it the answer for such a skill would be a false no."""
    _bot_file()
    _skill(paths.kiro_home() / "skills", "home-skill")
    assert bot("home-skill") == {"skills": ["home-skill"]}


def test_on_kiro_cli_beside_a_home_skills_tree_a_worker_reaches_only_that_tree(
    bot, tmp_path, monkeypatch
):
    """An unmapped custom agent on Kiro CLI inherits ``~/.kiro/skills`` and nothing of
    the catalog, so a catalog skill is a no that names the agent to map it on."""
    worker = _custom_agent(tmp_path, monkeypatch, ACP_BACKEND_KIRO)
    _skill(paths.kiro_home() / "skills", "home-skill")
    loader = SkillsLoader(install_builtins=False)
    assert route_mod._skill_answer(loader, worker, "aws-ada") == {
        "gateway_only_skills": ["aws-ada"],
        "skill_added_by": "agent",
        "skill_agent": "reviewer",
    }
    reached = route_mod._skill_answer(loader, worker, "home-skill")
    (key,) = reached.pop("skills")
    assert key.endswith("/home-skill") and reached == {}


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE])
def test_a_bot_with_skills_added_reaches_only_those(bot, monkeypatch, backend):
    """Abilities that add one skill hold the worker to it, on either harness, and
    the skill it lacks is named with the way to add it, never a bare no."""
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda _cfg, _crew: backend)
    _bot_file("zeta-notes")
    _skill(paths.kiro_home() / "skills", "home-skill")
    assert bot("zeta-notes") == {"skills": ["zeta-notes"]}
    lacks = bot("aws-ada")
    assert lacks == {"gateway_only_skills": ["aws-ada"], "skill_added_by": "bot"}
    said = tool_mod.render(
        {"agent": WORKER, "worker_has": False, "matches": [], **lacks}, "aws-ada"
    )
    assert said == (
        f"Worker ({WORKER}) has 'aws-ada': no. Installed here, outside your worker's "
        "skills: aws-ada. To add one: request_capabilities, or the user adds it in "
        "the Bot's Abilities."
    )
    assert bot("home-skill") == {}


def test_a_mapped_worker_reaches_a_skill_its_own_permissions_allow(bot, tmp_path, monkeypatch):
    """A default-tree skill that a mapped agent's own ``permissions`` allow by name is in
    the worker's ``skill_search`` scope on every harness. The answer lists its scope key.
    KAS also loads the skill by itself, so a KAS worker's answer adds its name too."""
    _skill(paths.kiro_home() / "skills", "home-skill")
    fields = {
        "resources": [f"skill://{skills_dir()}/zeta-notes/SKILL.md"],
        "permissions": {
            "rules": [{"capability": "skill", "effect": "allow", "match": ["home-skill"]}]
        },
    }
    loader = SkillsLoader(install_builtins=False)
    on_kas = _custom_agent(tmp_path, monkeypatch, ACP_BACKEND_KAS, **fields)
    on_kiro_cli = on_kas._replace(backend=ACP_BACKEND_KIRO)
    [searched] = route_mod._skill_answer(loader, on_kiro_cli, "home-skill")["skills"]
    assert searched != "home-skill" and searched.endswith("/home-skill")
    assert route_mod._skill_answer(loader, on_kas, "home-skill") == {
        "skills": ["home-skill", searched]
    }
    for worker in (on_kas, on_kiro_cli):
        assert route_mod._skill_answer(loader, worker, "zeta-notes") == {"skills": ["zeta-notes"]}


def test_a_catalog_skill_the_harness_loads_by_name_is_not_one_to_add(bot, tmp_path, monkeypatch):
    """KAS names a skill by its front matter and the catalog by its key. A catalog
    skill KAS already loads under that name is reached, never offered for mapping."""
    _skill(paths.kiro_home() / "skills", "ada-kit")
    _skill(skills_dir(), "team/ada-kit")
    worker = _custom_agent(tmp_path, monkeypatch, ACP_BACKEND_KAS)
    answer = route_mod._skill_answer(SkillsLoader(install_builtins=False), worker, "ada-kit")
    assert answer == {"skills": ["ada-kit", "team/ada-kit"]}


def test_the_bots_own_backend_decides_unless_the_caller_names_one(bot, monkeypatch):
    """With no pick the worker starts on its Bot's backend, never the global one."""
    asked: list[object] = []

    def bots_backend(_cfg, crew):
        asked.append(crew)
        return ACP_BACKEND_CLAUDE

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", bots_backend)
    monkeypatch.setattr(route_mod, "_backend", lambda backend: ACP_BACKEND_KAS)
    _bot_file()
    # Only KAS loads this tree by itself, so the answer shows which harness was read.
    _skill(paths.kiro_home() / "skills", "home-skill")
    assert bot("home-skill") == {}
    assert asked == [BOT]
    assert bot("home-skill", backend="kas") == {"skills": ["home-skill"]}
    assert asked == [BOT]


@pytest.mark.parametrize(
    ("worker", "mapped_on"),
    [("kirocrew-worker", "kirocrew"), ("reviewer", "reviewer")],
)
def test_a_plain_workers_missing_skill_names_the_agent_to_map_it_on(
    bot, monkeypatch, worker, mapped_on
):
    """Not a Bot's worker: the skill is mapped on the worker's agent, and the stock
    worker mirrors the default agent's mapping."""
    monkeypatch.setattr("kiro_crew.agent_discovery.child_skill_globs", lambda *_a, **_kw: [])
    spec = {"name": worker, "tools": [], "mcpServers": {}}
    answer = route_mod._skill_answer(
        SkillsLoader(install_builtins=False),
        route_mod._Worker(worker, "", None, ACP_BACKEND_CLAUDE, spec),
        "aws-ada",
    )
    assert answer == {
        "gateway_only_skills": ["aws-ada"],
        "skill_added_by": "agent",
        "skill_agent": mapped_on,
    }


def test_a_scope_that_cannot_be_read_is_said_so_not_answered_no(bot, monkeypatch):
    from kiro_crew.agent_discovery import SkillScopeResolutionError

    def unreadable(*_a, **_kw):
        raise SkillScopeResolutionError("Cannot read skill scope")

    _bot_file()
    monkeypatch.setattr("kiro_crew.agent_discovery.child_skill_globs", unreadable)
    assert bot("aws-ada") == {"skills_unread": True}


def test_a_catalog_still_building_is_not_read_as_missing(bot, monkeypatch):
    _bot_file()
    monkeypatch.setattr(SkillsLoader, "catalog_status", lambda self, project=None: "building")
    assert bot("aws-ada") == {"skills_unread": True}


def test_only_kas_is_handed_skills_outside_skill_search(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk.harness_skills import self_loaded_skill_names

    home = tmp_path / "kiro-home"
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: home)
    _skill(home / "skills", "home-skill")

    def names(label, agent, **spec):
        return self_loaded_skill_names(
            label, agent, {"name": agent, **spec}, agents_dir=tmp_path, work_dir=None
        )

    # A whole-catalog template, and an unmapped agent that may inherit: KAS loads
    # the default trees for both. One that may not inherit is held to no skill.
    assert names("kas", WORKER) == {"home-skill"}
    assert names("kas", "reviewer", tools=["read"]) == {"home-skill"}
    assert names("kas", "reviewer", tools=[]) == set()
    for label in ("acp", "claude_code", "", None):
        assert names(label, WORKER) == set()


def test_a_skill_another_installed_agent_owns_is_installed_not_reached(bot, tmp_path, monkeypatch):
    """The stock worker's whole catalog leaves out an installed agent's own skill, and
    the answer still names it as installed, with the agent to map it on."""
    from kiro_crew.platform.defaults import DefaultMcpToolingProvider

    owned = tmp_path / "packages" / "Pkg" / "skills"
    _skill(owned, "pkg-only")
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: [owned])
    monkeypatch.setattr(
        DefaultMcpToolingProvider, "agent_owned_skill_roots", lambda self: [owned.parent]
    )
    monkeypatch.setattr("kiro_crew.agent_discovery.child_skill_globs", lambda *_a, **_kw: None)
    spec = {"name": "kirocrew-worker", "tools": [], "mcpServers": {}}
    answer = route_mod._skill_answer(
        SkillsLoader(install_builtins=False),
        route_mod._Worker("kirocrew-worker", "", None, ACP_BACKEND_CLAUDE, spec),
        "pkg-only",
    )
    assert answer == {
        "gateway_only_skills": ["pkg-only"],
        "skill_added_by": "agent",
        "skill_agent": "kirocrew",
    }
