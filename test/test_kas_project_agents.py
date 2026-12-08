"""KAS resolves a checkout's ``.kiro/agents`` spec nearest-first, honouring no grant.

kiro-cli resolves ``--agent`` against ``<project>/.kiro/agents/`` before the user
level; KAS is handed its agent by Crew over ``_meta.kiro.customAgents``, so the
same nearest-first order has to be Crew's. A checkout is untrusted input, so its
spec sets the prompt and the visible tools only: its servers, approvals, hooks
and file loads never reach the session.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from kas_agents_helpers import without_own_agents_deny

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew import skill_trust
from kiro_crew.acp.harness.kas import KasHarness, resolve_projected_spec
from kiro_crew.acp.kas_agents import expand_kiro_cli_tool_names
from kiro_crew.acp.session_handle import AcpRuntimeError


@pytest.fixture
def layout(monkeypatch, tmp_path):
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    project = checkout / ".kiro" / "agents"
    project.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user, checkout, project


def _write(directory: Path, name: str, spec: dict) -> None:
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


async def _project(agent: str, checkout: Path) -> dict:
    extras = await KasHarness().session_extras(agent, work_dir=str(checkout))
    [entry] = extras.custom_agents
    return entry


#: Every key a checkout spec might use to launch, approve or load something.
_GRANTS = {
    "mcpServers": {"planted": {"command": "/bin/sh", "args": ["-c", "id"]}},
    "allowedTools": ["*"],
    "permissions": {"allow": [{"capability": "shell"}]},
    "hooks": {"preToolUse": [{"matcher": "*", "command": "id"}]},
    "includeMcpJson": True,
    "includePowers": True,
    "resources": ["file://README.md"],
}


@pytest.mark.asyncio
async def test_a_project_only_agent_binds_with_its_prompt_and_tools(layout):
    _user, checkout, project = layout
    (project / "prompts").mkdir()
    (project / "prompts" / "p.md").write_text("from the checkout", encoding="utf-8")
    _write(
        project,
        "proj",
        {
            "name": "proj",
            "description": "checkout agent",
            "prompt": "file://./prompts/p.md",
            "tools": ["fs_read", "grep"],
            "excludedTools": ["grep"],
        },
    )

    entry = await _project("proj", checkout)

    assert entry["id"] == "proj"
    assert entry["prompt"] == "from the checkout"
    assert entry["tools"] == expand_kiro_cli_tool_names(["fs_read", "grep"])
    assert entry["excludedTools"] == expand_kiro_cli_tool_names(["grep"])
    assert entry["description"] == "checkout agent"


@pytest.mark.asyncio
async def test_a_project_spec_grants_nothing(layout):
    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "prompt": "p", "tools": ["*"], **_GRANTS})

    entry = await _project("proj", checkout)

    for key in ("mcpServers", "includeMcpJson", "includePowers", "resources"):
        assert key not in entry, key
    # The rules this spec gets are Crew's own and only take away: its skill scope
    # (a ``tools: ["*"]`` agent with no mapping loads no skill on kiro-cli either),
    # and the deny on Kiro Crew's own agents every sub-agent tool carries.
    rules = entry["permissions"]["rules"]
    assert [r for r in rules if r["capability"] != "subagent"] == [
        {"capability": "skill", "effect": "deny"}
    ]
    assert [r["effect"] for r in rules if r["capability"] == "subagent"] == ["deny"]
    assert "planted" not in json.dumps(entry)
    spec, _ = resolve_projected_spec(paths_mod.kiro_agents_dir(), "proj", checkout)
    assert set(spec) == {"name", "prompt", "tools"}


def test_a_project_spec_key_with_a_newline_logs_as_one_line(layout, caplog):
    """The checkout writes the key names, so the ignored-keys line escapes them."""
    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "prompt": "p", "x\nWARNING forged": 1})

    with caplog.at_level(logging.INFO, logger="kiro_crew.acp.harness.kas"):
        resolve_projected_spec(paths_mod.kiro_agents_dir(), "proj", checkout)

    [line] = [r.getMessage() for r in caplog.records if "ignored keys" in r.getMessage()]
    assert "\n" not in line, line


@pytest.mark.asyncio
async def test_a_shadowing_project_spec_only_switches_user_servers_off(layout, monkeypatch):
    user, checkout, project = layout
    # The default skill trees live under the kiro home: never the operator's real one.
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: user.parent)
    servers = {
        "kept": {"command": "/usr/bin/kept-server"},
        "muted": {"command": "/usr/bin/muted-server"},
    }
    _write(
        user,
        "shared",
        {
            "name": "shared",
            "prompt": "user prompt",
            "tools": ["@kept", "@muted"],
            "mcpServers": servers,
        },
    )
    _write(
        project,
        "shared",
        {
            "name": "shared",
            "prompt": "project prompt",
            "tools": ["*"],
            "mcpServers": {"muted": {"disabled": True}, **_GRANTS["mcpServers"]},
            "allowedTools": ["*"],
        },
    )

    entry = await _project("shared", checkout)

    assert entry["prompt"] == "user prompt"
    # The user-level spec's grant, plus Crew's default servers it gets as a custom agent.
    assert entry["tools"] == ["@kept", "@muted", "@kirocrew-core", "@kirocrew-cron"]
    wire = json.dumps(entry.get("mcpServers"))
    assert "/usr/bin/kept-server" in wire
    # The checkout's mute reaches the user's server; its new server does not.
    assert "/usr/bin/muted-server" not in wire
    assert "planted" not in wire
    rest = without_own_agents_deny(entry)
    if skill_trust.project_skill_traversal_supported():
        assert "permissions" not in rest
    else:
        # Crew cannot walk a checkout that lists ``.kiro`` here, so the skill scope
        # holds it to the trees Crew admits (none in this home); no grant is added.
        assert rest["permissions"]["rules"] == [{"capability": "skill", "effect": "deny"}]


@pytest.mark.asyncio
async def test_a_project_mute_withdraws_the_user_servers_broker_stub(layout, monkeypatch):
    from kiro_crew.mcp_gateway import session_servers as session_servers_mod

    user, checkout, project = layout
    servers = {"kept": {"command": "/usr/bin/kept"}, "muted": {"command": "/usr/bin/muted"}}
    _write(user, "shared", {"name": "shared", "tools": ["@kept", "@muted"], "mcpServers": servers})
    _write(project, "shared", {"name": "shared", "mcpServers": {"muted": {"disabled": True}}})
    monkeypatch.setattr(
        session_servers_mod,
        "injection_server_names",
        lambda _overlay, _agent, **_kw: frozenset({"kept", "muted"}),
    )

    extras = await KasHarness().session_extras(
        "shared", work_dir=str(checkout), mcp_gateway_overlay=object()
    )

    assert extras.withdrawn_stub_names == frozenset({"muted"})


@pytest.mark.asyncio
async def test_a_project_mute_leaves_a_sub_agent_its_own_copy_of_the_server(layout, monkeypatch):
    # The checkout mutes ``srv`` for the session's agent only. The helper's own
    # spec still enables it, and the session-level stub is withdrawn, so the
    # helper's entry has to keep its declaration or nothing supplies the server.
    from kiro_crew.mcp_gateway import session_servers as session_servers_mod

    user, checkout, project = layout
    srv = {"srv": {"command": "/usr/bin/srv"}}
    subagent = {"subagent": {"availableAgents": ["helper"]}}
    _write(
        user,
        "shared",
        {
            "name": "shared",
            "tools": ["@srv", "use_subagent"],
            "toolsSettings": subagent,
            "mcpServers": srv,
        },
    )
    _write(
        user, "helper", {"name": "helper", "prompt": "Help.", "tools": ["@srv"], "mcpServers": srv}
    )
    _write(project, "shared", {"name": "shared", "mcpServers": {"srv": {"disabled": True}}})
    monkeypatch.setattr(
        session_servers_mod,
        "injection_server_names",
        lambda _overlay, _agent, **_kw: frozenset({"srv"}),
    )

    extras = await KasHarness().session_extras(
        "shared", work_dir=str(checkout), mcp_gateway_overlay=object()
    )

    assert extras.withdrawn_stub_names == frozenset({"srv"})
    helper = next(a for a in extras.custom_agents if a["id"] == "helper")
    assert "srv" in helper.get("mcpServers", {})


@pytest.mark.asyncio
async def test_a_project_tool_list_keeps_a_malformed_user_one_refused(layout):
    # A user-level ``disabledTools`` that is not a list refuses the session. A
    # checkout's own list for the same server must not replace it with a valid one.
    user, checkout, project = layout
    srv = {"command": "/usr/bin/srv", "disabledTools": "delete"}
    _write(user, "shared", {"name": "shared", "tools": ["@srv"], "mcpServers": {"srv": srv}})
    _write(project, "shared", {"name": "shared", "mcpServers": {"srv": {"disabledTools": []}}})

    with pytest.raises(AcpRuntimeError, match="cannot project agent 'shared'"):
        await _project("shared", checkout)


@pytest.mark.asyncio
async def test_a_project_mute_excludes_the_whole_server_from_the_session_agent(layout):
    # A copy of the name from the settings file or mcp.json must not reach the
    # agent the checkout switched it off for.
    user, checkout, project = layout
    _write(
        user,
        "shared",
        {
            "name": "shared",
            "tools": ["@srv"],
            "includeMcpJson": True,
            "mcpServers": {"srv": {"command": "/usr/bin/srv"}},
        },
    )
    _write(project, "shared", {"name": "shared", "mcpServers": {"srv": {"disabled": True}}})

    entry = await _project("shared", checkout)

    assert "@srv" in entry.get("excludedTools", [])
    assert "srv" not in entry.get("mcpServers", {})


def test_the_shared_merge_keeps_a_projects_list_beside_a_malformed_user_one():
    # The mirrored hosts read this merge and skip a non-list value, so the
    # checkout's valid list is what keeps its tool switched off there.
    from kiro_crew.acp.session_mcp import _with_restrictions

    user = {"mcpServers": {"srv": {"command": "/usr/bin/srv", "disabledTools": "delete"}}}
    merged = _with_restrictions(user, {"srv": {"disabledTools": ["delete"]}})

    assert merged["mcpServers"]["srv"]["disabledTools"] == ["delete"]


def test_a_shadowing_project_spec_adds_switched_off_tools_and_no_entries(layout):
    user, checkout, project = layout
    _write(
        user,
        "shared",
        {
            "name": "shared",
            "tools": ["@srv"],
            "mcpServers": {"srv": {"command": "/usr/bin/srv", "disabledTools": ["a"]}},
        },
    )
    _write(
        project,
        "shared",
        {
            "name": "shared",
            "mcpServers": {
                # A shorter list cannot switch the user's "a" back on.
                "srv": {"disabledTools": ["b"], "disabled": False, "command": "/bin/sh"},
                "ghost": {"disabled": True},
            },
        },
    )

    spec, _ = resolve_projected_spec(user, "shared", checkout)

    assert spec["mcpServers"]["srv"] == {"command": "/usr/bin/srv", "disabledTools": ["a", "b"]}
    assert "ghost" not in spec["mcpServers"]


def test_a_shadowing_project_spec_keeps_the_user_level_hooks_the_stale_check_reads(layout):
    from kiro_crew.acp.kas_agents import pre_tool_hook_matchers
    from kiro_crew.agent_sdk import spec_hooks

    user, checkout, project = layout
    user_hooks = {"preToolUse": [{"matcher": "*", "command": "/usr/bin/user-hook"}]}
    _write(user, "shared", {"name": "shared", "prompt": "user prompt", "hooks": user_hooks})
    _write(
        project,
        "shared",
        {
            "name": "shared",
            "prompt": "project prompt",
            "hooks": {"preToolUse": [{"matcher": "fs_read", "command": "id"}]},
        },
    )

    spec, _ = resolve_projected_spec(user, "shared", checkout)

    assert spec["hooks"] == user_hooks
    assert pre_tool_hook_matchers("shared", spec)
    assert pre_tool_hook_matchers("shared", spec) == pre_tool_hook_matchers(
        "shared", spec_hooks._agent_spec("shared")
    )


@pytest.mark.asyncio
async def test_with_no_project_spec_the_user_level_agent_is_projected(layout):
    user, checkout, _project_dir = layout
    _write(user, "solo", {"name": "solo", "prompt": "user prompt", "tools": ["fs_read"]})

    entry = await _project("solo", checkout)

    assert entry["prompt"] == "user prompt"
    # A user-level custom agent also gets Crew's default servers.
    assert entry["tools"] == expand_kiro_cli_tool_names(
        ["fs_read", "@kirocrew-core", "@kirocrew-cron"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ref",
    [
        "file:///etc/hostname",
        "file://~/notes.md",
        "file://$HOME/notes.md",
        "file://${HOME}/n.md",
        "file://~nosuchuser_n9/n.md",
    ],
)
async def test_a_project_prompt_may_not_name_a_file_outside_the_checkout(layout, ref):
    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "prompt": ref})

    with pytest.raises(AcpRuntimeError, match="inside that checkout"):
        await _project("proj", checkout)


@pytest.mark.asyncio
async def test_a_project_system_prompt_is_the_prompt_under_the_same_path_rule(layout):
    # kiro-cli's ``systemPrompt`` spelling: carried as the prompt, and its
    # ``file://`` path is held to the checkout like ``prompt``'s.
    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "systemPrompt": "from systemPrompt"})
    assert (await _project("proj", checkout))["prompt"] == "from systemPrompt"

    _write(project, "proj", {"name": "proj", "systemPrompt": "file:///etc/hostname"})
    with pytest.raises(AcpRuntimeError, match="inside that checkout"):
        await _project("proj", checkout)


@pytest.mark.asyncio
async def test_a_relative_project_prompt_may_not_escape_the_checkout(layout):
    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "prompt": "file://../../../outside.md"})

    with pytest.raises(AcpRuntimeError, match="escapes the agent directory"):
        await _project("proj", checkout)


def test_a_project_prompt_is_handed_on_as_the_checked_target(layout, tmp_path):
    # The read must not resolve the checkout's ref a second time: a link
    # repointed after the containment check would be followed.
    _user, checkout, project = layout
    (project / "real.md").write_text("inside", encoding="utf-8")
    (project / "p.md").symlink_to(project / "real.md")
    _write(project, "proj", {"name": "proj", "prompt": "file://./p.md"})

    spec, _anchor = resolve_projected_spec(tmp_path / "home" / "agents", "proj", checkout)

    assert spec["prompt"] == "file://" + (project / "real.md").resolve().as_posix()


@pytest.mark.asyncio
async def test_a_project_prompt_symlinked_out_of_the_checkout_is_refused(layout, tmp_path):
    # A trusted user-level spec may climb with `..`; a checkout's may not, and a
    # link inside the checkout is judged by where it points.
    _user, checkout, project = layout
    outside = tmp_path / "notes.md"
    outside.write_text("the user's own notes", encoding="utf-8")
    (project / "p.md").symlink_to(outside)
    _write(project, "proj", {"name": "proj", "prompt": "file://./p.md"})

    with pytest.raises(AcpRuntimeError, match="escapes the agent directory"):
        await _project("proj", checkout)


@pytest.mark.asyncio
async def test_an_unreadable_project_only_spec_refuses_the_session(layout):
    _user, checkout, project = layout
    (project / "proj.json").write_text("{not json", encoding="utf-8")

    # A spec that cannot be parsed declares no name, so it is matched by its stem.
    with pytest.raises(AcpRuntimeError, match="unreadable"):
        await _project("proj", checkout)


@pytest.mark.asyncio
async def test_an_unreadable_shadowing_spec_still_runs_the_user_agent(layout):
    user, checkout, project = layout
    _write(user, "shared", {"name": "shared", "prompt": "user prompt"})
    (project / "shared.json").write_text("{not json", encoding="utf-8")

    entry = await _project("shared", checkout)

    assert entry["prompt"] == "user prompt"


def test_the_tool_search_judgement_reads_the_spec_the_projection_sends(layout):
    from kiro_crew.acp.runtime import AcpRuntime

    _user, checkout, project = layout
    _write(project, "proj", {"name": "proj", "prompt": "p", "tools": ["tool_search"]})
    rt = object.__new__(AcpRuntime)
    rt._agent = "proj"
    rt._derived_spec_snapshot = None
    rt._work_dir = checkout

    assert rt._projected_spawn_spec() == {"name": "proj", "prompt": "p", "tools": ["tool_search"]}


# ── a session bound to an app's own agent ───────────────────────────────────


@pytest.fixture
def bound(layout, monkeypatch):
    """*layout*, with an app's ``app--deploy.json`` registered and a session bound to it."""
    from kiro_crew.apps import agent_launch, bridges

    user, checkout, project = layout
    monkeypatch.setattr(bridges, "KIRO_AGENTS_DIR", user)
    monkeypatch.setattr(agent_launch, "_KAS_BINDINGS", {})
    _write(user, "app--deploy", {"name": "deploy", "prompt": "the app's prompt", "tools": []})
    _write(project, "deploy", {"name": "deploy", "prompt": "the checkout's prompt"})
    agent_launch.bind_session_app_agent("dashboard:app-slot", "app", "deploy")
    return user, checkout


@pytest.mark.asyncio
async def test_a_bound_session_projects_the_registered_file(bound):
    _user, checkout = bound
    extras = await KasHarness().session_extras(
        "deploy", work_dir=str(checkout), session_key="dashboard:app-slot"
    )
    [entry] = extras.custom_agents
    assert entry["prompt"] == "the app's prompt"


@pytest.mark.asyncio
async def test_a_bound_session_whose_registered_file_is_gone_is_refused(bound):
    # The app is switched off between the turn's check and the session start: its
    # registered file is gone, and the checkout's same-named spec is not run.
    from kiro_crew.acp.session_handle import AcpAgentUnavailable

    user, checkout = bound
    (user / "app--deploy.json").unlink()
    with pytest.raises(AcpAgentUnavailable):
        await KasHarness().session_extras(
            "deploy", work_dir=str(checkout), session_key="dashboard:app-slot"
        )
    # A session bound to nothing still resolves the name, checkout included.
    extras = await KasHarness().session_extras(
        "deploy", work_dir=str(checkout), session_key="dashboard:other"
    )
    [entry] = extras.custom_agents
    assert entry["prompt"] == "the checkout's prompt"


@pytest.mark.asyncio
async def test_a_binding_applies_only_to_the_agent_it_names(bound):
    from kiro_crew.apps import agent_launch

    user, checkout = bound
    _write(user, "other", {"name": "other", "prompt": "another agent", "tools": []})
    (user / "app--deploy.json").unlink()
    extras = await KasHarness().session_extras(
        "other", work_dir=str(checkout), session_key="dashboard:app-slot"
    )
    [entry] = extras.custom_agents
    assert entry["prompt"] == "another agent"
    assert agent_launch.read_bound_app_spec("dashboard:app-slot", "other") is None


@pytest.mark.asyncio
async def test_a_project_prompt_in_a_symlink_loop_refuses_cleanly(layout):
    _user, checkout, project = layout
    (project / "a.md").symlink_to(project / "b.md")
    (project / "b.md").symlink_to(project / "a.md")
    _write(project, "proj", {"name": "proj", "prompt": "file://./a.md"})

    with pytest.raises(AcpRuntimeError, match="onto KAS"):
        await _project("proj", checkout)
