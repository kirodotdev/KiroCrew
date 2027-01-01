"""Every new crewmate gets its own-record tools, and the text it hears matches what it has.

``member_mate_tools.grant_mate_tools_to_new_member`` adds ``kirocrew-mate`` to a
just-created crewmate by editing its OWNED config file in ``mates/agents/`` in
place (no fork, no enroll) -- see the grant-mechanism tests in
``test_mate_owned_config.py``. Here we cover the WORDING that follows from whether
the tools are present, plus the spec predicate and project-shadow reads.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from agent_capabilities_helpers import _accepting_kiro_cli  # noqa: F401

from kiro_crew import agent
from kiro_crew import context as ctx
from kiro_crew import member_mate_tools
from kiro_crew.context_assembly import member as member_ctx
from kiro_crew.dashboard import goal_setup, mate_welcome

MATE_TOOLS = ("set_goal", "set_key_results", "set_check_ins", "update_self")

TRANSPORT = {"command": "/opt/kirocrew", "args": ["mcp", "mate"]}


def test_a_project_template_shadows_the_global_one(tmp_path, monkeypatch) -> None:
    project = tmp_path / "proj"
    (project / ".kiro" / "agents").mkdir(parents=True)
    glob = tmp_path / "glob"
    glob.mkdir()
    monkeypatch.setattr("kiro_crew.config.loader.default_project_dir", lambda _: str(project))
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: glob)
    parent = {
        "name": "parent",
        "prompt": "original",
        "tools": ["read"],
        "mcpServers": {"search": {"command": "search", "args": ["old"]}},
    }
    with_mate = {
        **parent,
        "tools": ["@kirocrew-mate"],
        "mcpServers": {"kirocrew-mate": dict(TRANSPORT)},
    }
    (glob / "parent.json").write_text(json.dumps(with_mate), encoding="utf-8")
    shadow = project / ".kiro" / "agents" / "parent.json"
    shadow.write_text(json.dumps(parent), encoding="utf-8")
    binding = SimpleNamespace(kiro_agent="parent", workspace="default")
    assert member_mate_tools.binding_has_mate_tools(binding) is False
    # An unreadable project copy keeps the default wording and never reads the
    # global template in its place.
    shadow.write_bytes(b"\xff")
    monkeypatch.setattr(
        agent, "agent_spec_path", lambda *a, **k: pytest.fail("fell back to a scan")
    )
    assert member_mate_tools.binding_has_mate_tools(binding) is True
    traversal = SimpleNamespace(kiro_agent="../parent", workspace="default")
    assert member_mate_tools.binding_has_mate_tools(traversal) is True


def test_spec_has_mate_tools_needs_the_server_and_a_tools_ref() -> None:
    entry = {"kirocrew-mate": dict(TRANSPORT)}
    assert member_mate_tools.spec_has_mate_tools({"mcpServers": entry, "tools": ["*"]})
    assert member_mate_tools.spec_has_mate_tools(
        {"mcpServers": entry, "tools": ["@kirocrew-mate/set_goal"]}
    )
    assert not member_mate_tools.spec_has_mate_tools({"mcpServers": entry, "tools": ["read"]})
    assert not member_mate_tools.spec_has_mate_tools({"tools": ["@kirocrew-mate"]})
    muted = {"kirocrew-mate": {**TRANSPORT, "disabled": True}}
    assert not member_mate_tools.spec_has_mate_tools({"mcpServers": muted, "tools": ["*"]})


def test_the_identity_sentence_names_the_tools_only_when_they_are_there() -> None:
    assert all(t in member_ctx._MATE_TOOLS_IDENTITY for t in MATE_TOOLS)
    assert not any(t in member_ctx._NO_MATE_TOOLS_IDENTITY for t in MATE_TOOLS)
    assert "Proactive on your Schedules tab" in member_ctx._NO_MATE_TOOLS_IDENTITY


@pytest.mark.parametrize(
    ("has_tools", "expected"),
    [(True, "_MATE_TOOLS_IDENTITY"), (False, "_NO_MATE_TOOLS_IDENTITY")],
)
def test_the_desk_hears_the_identity_sentence_its_tools_pick(
    monkeypatch, tmp_path, has_tools, expected
) -> None:
    """Without the tools, the page sentence."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    cfg = ctx.KiroCrewConfig()
    cfg.agents["Ada"] = SimpleNamespace(
        description="", triggers="", kiro_agent="", workspace="", member_id=""
    )
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", staticmethod(lambda *a, **k: cfg))
    monkeypatch.setattr(member_mate_tools, "binding_has_mate_tools", lambda *a, **k: has_tools)
    text = member_ctx.build_member_section("Ada")
    names = ("_MATE_TOOLS_IDENTITY", "_NO_MATE_TOOLS_IDENTITY")
    assert [name for name in names if getattr(member_ctx, name) in text] == [expected]


def test_the_first_welcomes_follow_the_tools() -> None:
    entry = SimpleNamespace(display_name="Scout", description="")
    with_tools = mate_welcome.goal_kickoff(entry, "scout")
    without = mate_welcome.goal_kickoff(entry, "scout", has_mate_tools=False)
    assert "set_goal" in with_tools
    assert "set_goal" not in without and "Goals tab" in without
    described = SimpleNamespace(display_name="Scout", description="ship notes")
    known = mate_welcome.goal_kickoff(described, "scout", has_mate_tools=False)
    assert "ship notes" in known and "set_goal" not in known
    for others in (False, True):
        mate = mate_welcome.welcome_kickoff(entry, has_other_crewmates=others)
        plain = mate_welcome.welcome_kickoff(
            entry, has_other_crewmates=others, has_mate_tools=False
        )
        assert "update_self" in mate
        assert "update_self" not in plain and "Bot page" in plain


GOAL = {"id": "g1", "text": "Keep the release notes current"}


def test_the_goal_nudges_follow_the_tools() -> None:
    rec = {"goals": [GOAL], "key_results": [], "schedules": {}}
    assert "set_key_results" in goal_setup.kickoff_prompt(rec, "g1")
    bare = goal_setup.kickoff_prompt(rec, "g1", has_mate_tools=False)
    assert bare is not None and "set_key_results" not in bare and "KAS as Agent harness" in bare
    krs = {**rec, "key_results": [{"id": "k1", "text": "notes out", "goal_ids": ["g1"]}]}
    assert "set_check_ins" in goal_setup.milestones_prompt(krs)
    off = goal_setup.milestones_prompt(krs, has_mate_tools=False)
    assert off is not None and "set_check_ins" not in off and "Schedules tab" in off
    removed = {
        "goals": [],
        "key_results": [{"id": "k1", "text": "notes out", "goal_ids": []}],
        "removed_goal": {"goal": GOAL, "index": 0, "at": 1, "key_result_ids": ["k1"]},
    }
    assert "set_key_results" in goal_setup.removed_prompt(removed, "g1")
    gone = goal_setup.removed_prompt(removed, "g1", has_mate_tools=False)
    assert gone is not None and "set_key_results" not in gone and "Goals tab" in gone


def test_the_shipped_defaults_auto_approve_every_mate_grant() -> None:
    from importlib import resources

    defaults = json.loads(
        resources.files("kiro_crew.config").joinpath("defaults.json").read_text(encoding="utf-8")
    )
    shipped = {t for t in defaults["allowedTools"] if t.startswith("@kirocrew-mate/")}
    assert shipped == set(agent._MATE_AUTO_GRANTS)


def test_a_found_capability_goes_straight_to_its_card():
    """The card is the question to the user, so nothing asks first in chat."""
    from kiro_crew import mcp_mate

    assert "request_capabilities right away" in member_ctx._MATE_TOOLS_IDENTITY
    identity = member_ctx._MATE_TOOLS_IDENTITY
    assert "before you tell the user something is not available" in identity
    # The hand-off result and a worker's MISSING CAPABILITY line both lead to the catalog.
    assert "session_create" in identity and "MISSING CAPABILITY" in identity
    assert "card is your question to the user" in member_ctx._MATE_TOOLS_IDENTITY
    find = next(t for t in mcp_mate._tool_definitions() if t["name"] == "find_capabilities")
    assert "straight away" in find["description"]


def test_every_mate_tool_says_first_that_it_works_only_in_a_bots_own_chat():
    """Each one refuses elsewhere, so the agent must not learn it by calling."""
    from kiro_crew import mcp_mate

    tools = mcp_mate._tool_definitions()
    assert {"key_result_progress", "request_capabilities"} <= {t["name"] for t in tools}
    for tool in tools:
        first = tool["description"].split(". ", 1)[0] + "."
        assert first == "Only in a Bot's own dashboard chat.", tool["name"]


def test_an_unreadable_or_missing_template_keeps_the_default_wording(monkeypatch) -> None:
    def boom(*_a):
        raise OSError("unreadable")

    monkeypatch.setattr(member_mate_tools, "_read_template", boom)
    row = SimpleNamespace(kiro_agent="parent", workspace="")
    assert member_mate_tools.binding_has_mate_tools(row)
    assert member_mate_tools.binding_has_file_write(row)
    assert member_mate_tools.binding_has_mate_tools(SimpleNamespace(kiro_agent=""))
    assert member_mate_tools.binding_has_file_write(SimpleNamespace(kiro_agent=None))
    load = "kiro_crew.config.loader.KiroCrewConfig.load"
    monkeypatch.setattr(load, boom)
    assert member_mate_tools.member_has_mate_tools("atlas")
    monkeypatch.setattr(load, lambda: SimpleNamespace(agents={}))
    assert member_mate_tools.member_has_mate_tools("atlas")
    monkeypatch.setattr(load, lambda: SimpleNamespace(agents={"atlas": row}))
    assert member_mate_tools.member_has_mate_tools("atlas")


def test_a_template_file_outside_its_folder_is_not_read(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.config.loader.default_project_dir", lambda _: "")
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    (tmp_path / "parent.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(agent, "_spec_path_is_safe", lambda *_a: False)
    assert member_mate_tools._read_template("parent", "default") is None
    assert member_mate_tools._read_template("nobody", "default") is None


def _agents_dir(monkeypatch):
    """The user-level agents folder, with no project folder in front of it."""
    from kiro_crew.config import paths

    monkeypatch.setattr("kiro_crew.config.loader.default_project_dir", lambda _: "")
    agents = paths.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    return agents


def _write_spec(agents, stem: str, name: str, **over) -> None:
    spec = {
        "name": name,
        "mcpServers": {"kirocrew-work": {"command": "kirocrew", "args": ["mcp-work"]}},
        "tools": ["@kirocrew-work"],
        **over,
    }
    (agents / f"{stem}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("bound", ["app--cos", "cos"])
def test_a_bot_on_an_app_agent_reads_the_file_its_chat_runs(monkeypatch, bound) -> None:
    """An app's agent is written as ``<app>--<name>.json`` declaring ``<name>``, and a
    Bot bound by either name chats on that file."""
    agents = _agents_dir(monkeypatch)
    _write_spec(agents, "app--cos", "cos")
    binding = SimpleNamespace(kiro_agent=bound, workspace="")
    assert member_mate_tools.binding_ledger_off_reason(binding) == ""
    _write_spec(agents, "app--cos", "cos", excludedTools=["@kirocrew-work"])
    off = member_mate_tools.binding_ledger_off_reason(binding)
    assert off == member_mate_tools.LEDGER_OFF_CONFIG


def test_a_bot_on_an_agent_named_after_its_file_reads_that_file(monkeypatch) -> None:
    agents = _agents_dir(monkeypatch)
    _write_spec(agents, "plain", "plain")
    binding = SimpleNamespace(kiro_agent="plain", workspace="")
    assert member_mate_tools.binding_ledger_off_reason(binding) == ""
    _write_spec(agents, "plain", "plain", excludedTools=["@kirocrew-work"])
    off = member_mate_tools.binding_ledger_off_reason(binding)
    assert off == member_mate_tools.LEDGER_OFF_CONFIG


@pytest.mark.parametrize("bound", ["app--cos", "cos"])
def test_a_missing_or_broken_agent_file_still_reads_as_unreadable(monkeypatch, bound) -> None:
    agents = _agents_dir(monkeypatch)
    binding = SimpleNamespace(kiro_agent=bound, workspace="")
    unreadable = member_mate_tools.LEDGER_OFF_UNREADABLE
    assert member_mate_tools.binding_ledger_off_reason(binding) == unreadable
    (agents / "app--cos.json").write_text('{"name": "cos", ', encoding="utf-8")
    assert member_mate_tools.binding_ledger_off_reason(binding) == unreadable


@pytest.mark.parametrize("bound", ["app--cos", "cos"])
def test_two_files_declaring_the_name_differently_read_as_unreadable(monkeypatch, bound) -> None:
    """A session refuses to pick one of them, so the chat runs neither."""
    agents = _agents_dir(monkeypatch)
    _write_spec(agents, "app--cos", "cos")
    _write_spec(agents, "other--cos", "cos", excludedTools=["@kirocrew-work"])
    binding = SimpleNamespace(kiro_agent=bound, workspace="")
    off = member_mate_tools.binding_ledger_off_reason(binding)
    assert off == member_mate_tools.LEDGER_OFF_UNREADABLE


@pytest.mark.parametrize(
    "opt_out",
    [{"excludedTools": ["@mcp"]}, {"managedToolPolicy": {"excludeServers": ["kirocrew-work"]}}],
    ids=["excludedTools-@mcp", "managedToolPolicy-excludeServers"],
)
def test_an_app_agent_that_withholds_the_ledger_server_whole_reads_as_config(
    monkeypatch, opt_out
) -> None:
    """A session mutes a server its spec withholds whole, so the chat is not taught it."""
    agents = _agents_dir(monkeypatch)
    _write_spec(agents, "app--cos", "cos", tools=["*"], **opt_out)
    binding = SimpleNamespace(kiro_agent="app--cos", workspace="")
    off = member_mate_tools.binding_ledger_off_reason(binding)
    assert off == member_mate_tools.LEDGER_OFF_CONFIG


def test_a_project_spec_declaring_the_name_does_not_replace_the_app_agent(
    monkeypatch, tmp_path
) -> None:
    """A session runs the user-level agent and takes only switch-offs from the project."""
    agents = _agents_dir(monkeypatch)
    _write_spec(agents, "app--cos", "cos", excludedTools=["@kirocrew-work"])
    project = tmp_path / "proj"
    (project / ".kiro" / "agents").mkdir(parents=True)
    _write_spec(project / ".kiro" / "agents", "team--cos", "cos")
    monkeypatch.setattr("kiro_crew.config.loader.default_project_dir", lambda _: str(project))
    binding = SimpleNamespace(kiro_agent="app--cos", workspace="default")
    off = member_mate_tools.binding_ledger_off_reason(binding)
    assert off == member_mate_tools.LEDGER_OFF_CONFIG


@pytest.mark.parametrize(
    "name,row,owned,outcome",
    [
        ("default", SimpleNamespace(kiro_agent="default"), True, member_mate_tools.NOT_A_MEMBER),
        ("pixel", None, True, member_mate_tools.NOT_A_MEMBER),
        ("pixel", SimpleNamespace(kiro_agent="kirocrew"), True, member_mate_tools.DEFAULT_TEMPLATE),
        ("pixel", SimpleNamespace(kiro_agent="shared"), True, member_mate_tools.MATE_FILE_MISSING),
        ("pixel", SimpleNamespace(kiro_agent="pixel"), False, member_mate_tools.MATE_FILE_MISSING),
        ("pixel", SimpleNamespace(kiro_agent="pixel"), True, member_mate_tools.PLATFORM_PROVIDED),
    ],
)
def test_the_new_member_grant_writes_nothing(monkeypatch, name, row, owned, outcome) -> None:
    agents = {name: row} if row is not None else {}
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load", lambda: SimpleNamespace(agents=agents)
    )
    monkeypatch.setattr("kiro_crew.mate_config.has_mate_config", lambda _m: owned)
    assert member_mate_tools.grant_mate_tools_to_new_member(name) == outcome


def test_a_grant_that_raises_reports_failed(monkeypatch) -> None:
    def boom():
        raise RuntimeError("config")

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", boom)
    assert member_mate_tools.grant_mate_tools_to_new_member("pixel") == member_mate_tools.FAILED
