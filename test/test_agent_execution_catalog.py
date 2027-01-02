"""Execution discovery never enrolls, prunes or allocates a member."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from redaction_structured_cases import github_classic
from teammate_caller import TEAMMATE_INVITE, enable_teammates, publish_teammate

from kiro_crew import agent_files, member_goals, member_notes, members
from kiro_crew.agent_discovery import AgentInfo
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard.handlers import agent_catalog
from kiro_crew.platform import build_default_context, set_context
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.defaults import DefaultProviderRegistry


def _template(name: str, **kwargs) -> AgentInfo:
    return AgentInfo(
        name=name, filename=f"{name}.json", description="Test helper", model="", **kwargs
    )


def _owned(name: str, **kwargs) -> AgentInfo:
    """A spec the runtime writes itself, as global discovery reports it."""
    source = "kirocrew" if name in ("kirocrew", "kirocrew-lite", "kirocrew-guest") else "builtin"
    return _template(name, source=source, kirocrew_owned=True, **kwargs)


@pytest.fixture
def catalog(monkeypatch, tmp_path):
    config = KiroCrewConfig()
    config.agents = {
        "reviewer": KiroCrewAgentConfig(kiro_agent="reviewer", memory_store="retained-store"),
        "retained-member": KiroCrewAgentConfig(kiro_agent="missing-template", source="package"),
    }
    config.default_agent = "reviewer"
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    discovery = Mock(return_value=[_template("reviewer"), _template("test-writer")])
    monkeypatch.setattr(agent_catalog, "list_agents", discovery)
    # The refresh scans the real agents dir and would replace a snapshot a test
    # arranged; stubbed here, asserted by its own test.
    refresh = Mock(return_value=True)
    monkeypatch.setattr(agent_catalog, "refresh_materialized_agents", refresh)
    heal = Mock(return_value=False)
    monkeypatch.setattr(agent_catalog, "reset_dangling_default_agent", heal)
    monkeypatch.setattr(agent_catalog, "materialized_snapshot_complete", lambda: True)
    monkeypatch.setattr(agent_catalog.agent_state, "all_fork_info", lambda: {})
    save = Mock(side_effect=AssertionError("Catalog must not persist config"))
    allocate = Mock(side_effect=AssertionError("Catalog must not allocate member memory"))
    monkeypatch.setattr(KiroCrewConfig, "save", save)
    monkeypatch.setattr("kiro_crew.dashboard.handlers.agents.provision_member_memory", allocate)
    state = SimpleNamespace(
        owner_id="catalog-owner",
        _slots={
            "chat-project": SimpleNamespace(project=str(tmp_path), _app=""),
            "chat-empty": SimpleNamespace(project="", _app=""),
        },
    )
    caller = SimpleNamespace(user="catalog-owner", app="")

    @web.middleware
    async def identity(request, handler):
        request["user"] = caller.user
        request["app"] = caller.app
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = state
    app.router.add_get("/api/agents/catalog", agent_catalog.api_agent_catalog)
    return SimpleNamespace(
        app=app,
        config=config,
        discovery=discovery,
        refresh=refresh,
        heal=heal,
        save=save,
        allocate=allocate,
        state=state,
        caller=caller,
    )


@pytest.mark.asyncio
async def test_catalog_keeps_namespaces_and_never_changes_registry(catalog):
    before = dataclasses.asdict(catalog.config)
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        result = await response.json()
    identities = [(row["selection_kind"], row["name"]) for row in result["agents"]]
    assert identities == [
        ("member", "reviewer"),
        ("member", "retained-member"),
        ("template", "reviewer"),
        ("template", "test-writer"),
    ]
    # The picker's default is the one for NEW SESSIONS: the default template, not
    # the roster's default crewmate alias (`config.default_agent == "reviewer"`).
    assert result["default_agent"] == "kirocrew"
    assert result["agents"][0]["memory_store"] == "retained-store"
    assert "memory_store" not in result["agents"][-1]
    assert dataclasses.asdict(catalog.config) == before
    catalog.save.assert_not_called()
    catalog.allocate.assert_not_called()


@pytest.mark.asyncio
async def test_catalog_fetch_refreshes_the_snapshot_before_reading_the_default(
    catalog, monkeypatch
):
    # The picker's fetch is the moment an agent removed outside the gateway is
    # noticed: the refresh (whose landed scan resets a dangling default) runs off
    # the loop with the template scan, and the config is read AFTER it so the
    # response names the default the user will get.
    import threading

    order: list[str] = []
    loop_thread = threading.get_ident()
    catalog.refresh.side_effect = lambda **_: order.append(
        "refresh-off-loop" if threading.get_ident() != loop_thread else "refresh-on-loop"
    )

    def discover(**kwargs):
        order.append("templates")
        return [_template("reviewer")]

    def load_config():
        order.append("config")
        return catalog.config

    catalog.discovery.side_effect = discover
    monkeypatch.setattr(KiroCrewConfig, "load", load_config)
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
    # Later loads (the roster rows) may follow; the first comes after the scan.
    assert order[:3] == ["refresh-off-loop", "templates", "config"]
    assert set(order[3:]) <= {"config"}


@pytest.mark.asyncio
@pytest.mark.parametrize("session_key", [None, "dashboard:ui", "chat-empty"])
async def test_catalog_never_borrows_another_slots_project(catalog, session_key):
    headers = {"X-Session-Key": session_key} if session_key else {}
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", headers=headers)
        assert response.status == 200
    catalog.discovery.assert_called_once_with(project_dir=None)


@pytest.mark.asyncio
async def test_catalog_uses_requesting_project_and_preserves_scope(catalog, tmp_path):
    catalog.discovery.return_value = [_template("project-helper", scope="project")]
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get(
            "/api/agents/catalog", headers={"X-Session-Key": " dashboard:chat-project "}
        )
        assert response.status == 200
        rows = (await response.json())["agents"]
    catalog.discovery.assert_called_once_with(project_dir=tmp_path)
    assert rows[-1]["scope"] == "project"
    assert rows[-1]["selection_kind"] == "template"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user, key, expected",
    [
        # The owner's read of a chat names the agent and the project its rows were
        # listed for, as the slot holds them (a trailing space kept, a field the
        # slot lacks answered empty).
        (
            "catalog-owner",
            "dashboard:chat-spaced",
            {"agent": "reviewer", "agent_kind": "template", "project": "SPACED"},
        ),
        ("catalog-owner", "dashboard:chat-empty", {"agent": "", "agent_kind": "", "project": ""}),
        # No chat, or a reader outside the owner gate, gets none of it.
        ("catalog-owner", None, None),
        ("someone-else", "dashboard:chat-spaced", None),
    ],
)
async def test_the_owners_chat_read_names_the_binding_it_listed(
    catalog, tmp_path, user, key, expected
):
    spaced = f"{tmp_path} "
    catalog.state._slots["chat-spaced"] = SimpleNamespace(
        project=spaced, agent="reviewer", agent_kind="template", _app=""
    )
    catalog.caller.user = user
    headers = {"X-Session-Key": key} if key else {}
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", headers=headers)
        assert response.status == 200
        body = await response.json()
    if expected is None:
        assert "session_source" not in body
    else:
        if expected["project"] == "SPACED":
            expected = {**expected, "project": spaced}
        assert body["session_source"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["teammate", "relayed-pane"])
async def test_a_teammates_chat_read_names_the_binding_and_a_relayed_panes_does_not(
    catalog, tmp_path, monkeypatch, reader
):
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
    from kiro_crew.shared_crew import ssm_invites

    enable_teammates(monkeypatch)
    monkeypatch.setattr(ssm_invites, "_cache", {TEAMMATE_INVITE: {"secret_sha256": "x"}})
    catalog.state._slots["chat-project"] = SimpleNamespace(
        project=str(tmp_path), agent="reviewer", agent_kind="template", _app=""
    )

    async def served(request):
        if reader == "teammate":
            publish_teammate(request)
        return await agent_catalog.api_agent_catalog(request)

    catalog.app.router.add_get("/catalog", served)
    headers = {"X-Session-Key": "dashboard:chat-project"}
    if reader == "relayed-pane":
        headers[PANE_RELAY_MARKER] = "1"
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/catalog", headers=headers)
        assert response.status == 200
        body = await response.json()
    if reader == "relayed-pane":
        assert "session_source" not in body
    else:
        assert body["session_source"] == {
            "agent": "reviewer",
            "agent_kind": "template",
            "project": str(tmp_path),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, scoped",
    [
        ("owner", True),
        ("sensitive", False),
        ("other-user", False),
        ("app", False),
        ("chat-key", False),
    ],
)
async def test_the_owner_names_a_project_no_chat_runs_in(catalog, tmp_path, case, scoped):
    # The folder settings modal lists the agents of the folder's project
    # directory, which no chat is bound to yet; only the owner may name one, a
    # request naming a chat keeps that chat's project, and a path a folder save
    # would refuse lists the global templates only.
    repo = tmp_path / "repo"
    repo.mkdir()
    named = {"sensitive": "~/.ssh"}
    headers = {"X-Session-Key": "chat-empty"} if case == "chat-key" else {}
    if case == "other-user":
        catalog.caller.user = "another-user"
    elif case == "app":
        catalog.caller.app = "caller-app"
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get(
            "/api/agents/catalog",
            params={"project_path": named.get(case, str(repo))},
            headers=headers,
        )
        assert response.status == 200
    expected = Path(os.path.realpath(repo)) if scoped else None
    catalog.discovery.assert_called_once_with(project_dir=expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "named, screen_refuses", [(r"\\remote-host\share", True), ("relative/repo", False)]
)
async def test_a_named_project_the_path_screen_refuses_is_never_resolved(
    catalog, monkeypatch, named, screen_refuses
):
    # On Windows `realpath` on a UNC share is itself the outbound SMB probe, so
    # the shared path screen runs first and the folder validator, which
    # resolves, is never reached for a refused or relative path. The screen
    # also fences sensitive paths, so its refusal is the one that is audited.
    if screen_refuses:
        monkeypatch.setattr("kiro_crew.hooks.validate_file_path", lambda raw: None)
    validator = Mock(side_effect=AssertionError("resolved before the path screen"))
    monkeypatch.setattr(agent_catalog, "_resolve_project_dir", validator)
    audit = Mock()
    monkeypatch.setattr(agent_catalog, "sel", lambda: audit)
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", params={"project_path": named})
        assert response.status == 200
    validator.assert_not_called()
    catalog.discovery.assert_called_once_with(project_dir=None)
    calls = [
        (c.kwargs["outcome"], c.kwargs["resources"]) for c in audit.log_api_access.call_args_list
    ]
    assert calls == ([("denied", named)] if screen_refuses else [])


@pytest.mark.asyncio
async def test_unknown_slot_is_not_a_global_fallback(catalog):
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", headers={"X-Session-Key": "missing"})
        assert response.status == 404
        assert (await response.json())["code"] == "slot_not_found"
    catalog.discovery.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot_app", ["", "another-app"])
async def test_app_cannot_discover_a_foreign_slots_project(catalog, slot_app):
    catalog.caller.app = "caller-app"
    catalog.state._slots["chat-project"]._app = slot_app
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get(
            "/api/agents/catalog", headers={"X-Session-Key": "chat-project"}
        )
        assert response.status == 404
        assert (await response.json())["code"] == "slot_not_found"
    catalog.discovery.assert_not_called()


@pytest.mark.asyncio
async def test_app_can_discover_its_own_slots_project(catalog, tmp_path):
    catalog.caller.app = "caller-app"
    catalog.state._slots["chat-project"]._app = "caller-app"
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get(
            "/api/agents/catalog", headers={"X-Session-Key": "chat-project"}
        )
        assert response.status == 200
    catalog.discovery.assert_called_once_with(project_dir=tmp_path)


@pytest.mark.asyncio
async def test_private_and_background_templates_are_not_standalone_choices(catalog, monkeypatch):
    catalog.discovery.return_value = [
        _template("shared"),
        _template("private", private_to="reviewer"),
        _template("hidden-by-lineage"),
        _owned("kirocrew"),
        _owned("kirocrew-lite"),
        _owned("kirocrew-conductor"),
    ]
    monkeypatch.setattr(
        agent_catalog.agent_state,
        "all_fork_info",
        lambda: {"hidden-by-lineage": {"private_to": "reviewer", "forked_from": "shared"}},
    )
    async with TestClient(TestServer(catalog.app)) as client:
        rows = (await (await client.get("/api/agents/catalog")).json())["agents"]
    # A chat session is a template choice, so the primary managed agent is
    # offered and leads the list. The background-only cheap agent is withheld;
    # a shipped-but-ordinary owned spec (the conductor) stays selectable.
    assert [row["name"] for row in rows if row["selection_kind"] == "template"] == [
        "kirocrew",
        "shared",
        "kirocrew-conductor",
    ]
    kirocrew = next(row for row in rows if row["name"] == "kirocrew")
    assert kirocrew["selection_kind"] == "template"
    assert kirocrew["kiro_agent"] == "kirocrew"
    assert kirocrew["source"] == "kirocrew"


def test_background_exclusion_is_by_owned_file_not_by_name():
    # A project checkout's own ``kirocrew-lite.json`` is the user's template,
    # not the runtime's background agent, so it remains an ordinary choice.
    project_lite = _template("kirocrew-lite", scope="project", kirocrew_owned=False)
    assert not agent_catalog._is_background_only(project_lite)
    assert agent_catalog._is_background_only(_owned("kirocrew-lite"))
    assert agent_catalog._is_background_only(_owned("kirocrew-guest"))
    # Withheld for what it CANNOT do: the panel server and ``fs_read`` and nothing
    # else, so a chat run as it would be an agent that cannot answer anything.
    assert agent_catalog._is_background_only(_owned("kirocrew-dashboard-manager"))
    # Withheld because it is not a deliberate pick: it is the default template
    # under its own filename (rfc-mate-owned-agent-config.md, migration step 1),
    # reached only through a crewmate's own binding.
    assert agent_catalog._is_background_only(_owned("kirocrew-mate-conductor"))
    assert not agent_catalog._is_background_only(_owned("kirocrew"))
    assert not agent_catalog._is_background_only(_owned("kirocrew-worker"))


def test_every_owned_spec_is_classified_for_the_picker():
    # Every managed spec the runtime writes is either a chat choice or a
    # background-only file, on purpose. A new entry in OWNED_KIRO_AGENT_FILES
    # fails here until its author sorts it into one of the two sets.
    picker_rows = {
        agent_files.AGENT_FILENAME,
        agent_files.CONDUCTOR_AGENT_FILENAME,
        agent_files.PIPELINE_CONDUCTOR_AGENT_FILENAME,
        agent_files.LEDGER_CONDUCTOR_AGENT_FILENAME,
        agent_files.SECURITY_CONDUCTOR_AGENT_FILENAME,
        agent_files.WORKER_AGENT_FILENAME,
        agent_files.DASHBOARD_AUTHOR_AGENT_FILENAME,
        agent_files.KNOWLEDGE_AGENT_FILENAME,
        agent_files.RESEARCH_AGENT_FILENAME,
        agent_files.TEAM_LEAD_AGENT_FILENAME,
        agent_files.HEARTBEAT_AGENT_FILENAME,
    }
    background = set(agent_catalog._BACKGROUND_ONLY_FILES)
    assert not picker_rows & background
    assert set(agent_files.OWNED_KIRO_AGENT_FILES) == picker_rows | background


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["discovery", "lineage", "config"])
async def test_catalog_failure_is_explicit_without_partial_success(catalog, monkeypatch, failure):
    broken = Mock(side_effect=OSError("sensitive filesystem detail"))
    if failure == "discovery":
        monkeypatch.setattr(agent_catalog, "list_agents", broken)
    elif failure == "lineage":
        monkeypatch.setattr(agent_catalog.agent_state, "all_fork_info", broken)
    else:
        monkeypatch.setattr(KiroCrewConfig, "load", broken)
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 503
        body = await response.json()
    assert body["code"] == "agent_catalog_unavailable"
    assert "sensitive filesystem detail" not in json.dumps(body)
    assert "agents" not in body


def test_template_projection_omits_runtime_and_file_details():
    row = agent_catalog._template_row(_template("reviewer"))
    assert set(row) == {
        "name",
        "selection_kind",
        "scope",
        "kiro_agent",
        "description",
        "source",
        "markdown_only",
    }
    assert "filename" not in row


def test_lineage_stem_cannot_be_published_as_an_alias(monkeypatch):
    agent = AgentInfo(name="declared-alias", filename="private-stem.json", description="", model="")
    monkeypatch.setattr(agent_catalog, "list_agents", lambda **kwargs: [agent])
    monkeypatch.setattr(agent_catalog.agent_state, "all_fork_info", lambda: {"private-stem": {}})
    assert agent_catalog._templates(Path("project")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_identity", ["review-engine", ""])
async def test_member_rows_carry_the_companion_runtime_policy(catalog, engine_identity):
    catalog.config.agents["reviewer"].kiro_agent = engine_identity
    policy = {"runtime": "engine-a", "model": "selectable"}
    lookup_key = engine_identity or "reviewer"
    policy_getter = Mock(side_effect=lambda key: policy if key == lookup_key else None)
    provider = SimpleNamespace(agent_runtime_policy=policy_getter)
    set_context(dataclasses.replace(build_default_context(catalog.config), providers=provider))
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    members = [r for r in rows if r["selection_kind"] == "member"]
    templates = [r for r in rows if r["selection_kind"] == "template"]
    assert members[0]["runtime_policy"] == policy
    assert all("runtime_policy" not in r for r in members[1:])
    assert all("runtime_policy" not in r for r in templates)
    assert [call.args[0] for call in policy_getter.call_args_list] == [
        lookup_key,
        "missing-template",
    ]


@pytest.mark.asyncio
async def test_file_name_bound_member_asks_the_policy_for_the_declared_agent(catalog, monkeypatch):
    # A row that recorded the engine's FILE name runs the agent that file
    # declares, so the companion is asked about that agent, not the file name.
    import kiro_crew.config.loader as loader

    catalog.config.agents["reviewer"].kiro_agent = "Pkg-review-engine"
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset({"review-engine"}))
    monkeypatch.setattr(loader, "_MATERIALIZED_STEMS", {"Pkg-review-engine": "review-engine"})
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", True)
    policy = {"runtime": "engine-a", "model": "selectable"}
    policy_getter = Mock(side_effect=lambda key: policy if key == "review-engine" else None)
    provider = SimpleNamespace(agent_runtime_policy=policy_getter)
    set_context(dataclasses.replace(build_default_context(catalog.config), providers=provider))
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    members = [r for r in rows if r["selection_kind"] == "member"]
    assert members[0]["runtime_policy"] == policy
    assert policy_getter.call_args_list[0].args == ("review-engine",)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["other-user", "anonymous", "app", "missing-state"])
async def test_redacted_catalog_neither_reads_nor_emits_runtime_policy(catalog, caller):
    if caller == "other-user":
        catalog.caller.user = "another-user"
    elif caller == "anonymous":
        catalog.caller.user = ""
    elif caller == "app":
        catalog.caller.app = "caller-app"
    else:
        del catalog.app["state"]
    policy_getter = Mock(return_value={"runtime": "private-engine", "model": "selectable"})
    provider = SimpleNamespace(agent_runtime_policy=policy_getter)
    set_context(dataclasses.replace(build_default_context(catalog.config), providers=provider))
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    assert all("runtime_policy" not in row for row in rows)
    policy_getter.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["other-user", "anonymous", "app", "missing-state"])
async def test_only_the_owner_s_catalog_fetch_may_reset_the_default(catalog, caller):
    # The refresh may write the owner's ``default_agent``. A caller who is not the
    # owner still gets a fresh template list, but its fetch never writes config.
    if caller == "other-user":
        catalog.caller.user = "another-user"
    elif caller == "anonymous":
        catalog.caller.user = ""
    elif caller == "app":
        catalog.caller.app = "caller-app"
    else:
        del catalog.app["state"]
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
    catalog.refresh.assert_called_once_with(heal_default=False)
    catalog.heal.assert_not_called()


@pytest.mark.asyncio
async def test_the_owner_s_catalog_fetch_resets_a_dangling_default(catalog):
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
    catalog.refresh.assert_called_once_with(heal_default=False)
    catalog.heal.assert_called_once_with()


@pytest.mark.asyncio
async def test_catalog_fetches_share_the_refresh_memo(catalog, monkeypatch, tmp_path):
    # Two owner fetches and one non-owner fetch over unchanged agents
    # directories: the real refresh on each fetch, one scan between them, and
    # the heal on each owner fetch.
    from kiro_crew import agent_discovery
    from kiro_crew.config import loader

    monkeypatch.setattr(agent_discovery, "AGENTS_DIR_MEMO_ENABLED", True)
    monkeypatch.setattr(loader, "kiro_agents_dir", lambda: tmp_path / "no-agents")
    monkeypatch.setattr(loader, "mate_agents_dir", lambda: tmp_path / "no-mates")
    scans: list[Path] = []
    real_scan = loader._scan_materialized_index

    def counted(agents_dir: Path):
        scans.append(agents_dir)
        return real_scan(agents_dir)

    monkeypatch.setattr(loader, "_scan_materialized_index", counted)
    catalog.refresh.side_effect = loader.refresh_materialized_agents
    async with TestClient(TestServer(catalog.app)) as client:
        assert (await client.get("/api/agents/catalog")).status == 200
        assert (await client.get("/api/agents/catalog")).status == 200
        catalog.caller.user = "another-user"
        assert (await client.get("/api/agents/catalog")).status == 200
    assert catalog.refresh.call_args_list == [call(heal_default=False)] * 3
    assert scans == [tmp_path / "no-agents", tmp_path / "no-mates"]
    assert catalog.heal.call_count == 2


@pytest.mark.asyncio
async def test_catalog_rows_omit_runtime_policy_without_a_companion(catalog):
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    assert all("runtime_policy" not in r for r in rows)


def test_public_provider_has_no_runtime_policy():
    assert DefaultProviderRegistry().agent_runtime_policy("reviewer") is None


@pytest.mark.parametrize("failure", [OSError, PlatformCompositionError])
def test_runtime_policy_lookup_preserves_composition_failures(catalog, failure, caplog):
    provider = SimpleNamespace(agent_runtime_policy=Mock(side_effect=failure("lookup failed")))
    set_context(dataclasses.replace(build_default_context(catalog.config), providers=provider))

    if failure is PlatformCompositionError:
        with pytest.raises(PlatformCompositionError, match="lookup failed"):
            agent_catalog._agent_runtime_policy("reviewer", "review-engine")
    else:
        with caplog.at_level("DEBUG", logger="kiro_crew.platform.context"):
            assert agent_catalog._agent_runtime_policy("reviewer", "review-engine") is None
        assert "Failed to read runtime policy for crew reviewer" in caplog.text
    provider.agent_runtime_policy.assert_called_once_with("review-engine")


# ── markdown-only agents ──
# The picker badges a ``markdown_only`` row whose chat runs on a harness outside
# ``markdown_spec_backends``. The catalog carries the facts; it gates nothing.


def test_template_row_carries_markdown_only():
    assert agent_catalog._template_row(_template("md", markdown_only=True))["markdown_only"] is True
    assert agent_catalog._template_row(_template("js"))["markdown_only"] is False


@pytest.mark.asyncio
async def test_catalog_marks_markdown_only_templates_and_the_members_bound_to_them(catalog):
    catalog.config.agents["reviewer"].kiro_agent = "md-engine"
    # A crewmate's agent may be one the template list withholds (here a
    # background-only owned file), so membership is read from the whole scan.
    catalog.discovery.return_value = [
        _template("test-writer", markdown_only=True),
        dataclasses.replace(
            _owned("md-engine", markdown_only=True), filename=agent_files.LITE_AGENT_FILENAME
        ),
    ]
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    by_id = {(r["selection_kind"], r["name"]): r["markdown_only"] for r in rows}
    assert by_id == {
        ("member", "reviewer"): True,
        ("member", "retained-member"): False,
        ("template", "test-writer"): True,
    }


@pytest.mark.asyncio
async def test_catalog_names_the_harness_facts_without_hard_coding_one(catalog):
    from kiro_crew.acp_backends import ACP_BACKENDS_MARKDOWN_AGENT_SPECS, backend_to_stored

    catalog.config.agent.acp_backend = ""  # the runtime id for kiro-cli
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        body = await response.json()
    assert body["markdown_spec_backends"] == sorted(
        backend_to_stored(b) for b in ACP_BACKENDS_MARKDOWN_AGENT_SPECS
    )
    assert body["session_backend"] == "kiro"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_key", "expected"),
    [
        (None, "kiro"),  # no chat: a new session runs agent.acp_backend
        ("chat-empty", "kiro"),  # an ordinary chat
        ("dashboard:member-reviewer", "kas"),  # a crewmate DM: agent.member_acp_backend
    ],
)
async def test_session_backend_follows_the_member_split(catalog, session_key, expected):
    catalog.config.agent.acp_backend = ""
    catalog.config.agent.member_acp_backend = "kas"
    catalog.state._slots["member-reviewer"] = SimpleNamespace(project="", _app="")
    headers = {"X-Session-Key": session_key} if session_key else {}
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", headers=headers)
        assert response.status == 200
        assert (await response.json())["session_backend"] == expected


@pytest.mark.parametrize(
    "session_key",
    [
        "",
        "chat-1",
        "crew-ops",
        "member-reviewer",
        "dashboard:member-reviewer",
        "dashboard_member-reviewer",
    ],
)
@pytest.mark.parametrize(("default", "member"), [("", "kas"), ("kas", ""), ("kas", "kas")])
def test_session_backend_matches_the_provider_selection(session_key, default, member):
    """The picker's harness is the one the provider factory starts for that key."""
    from kiro_crew.acp_backends import backend_to_stored
    from kiro_crew.members import select_provider_backend

    config = KiroCrewConfig()
    config.agent.acp_backend = default
    config.agent.member_acp_backend = member
    expected = backend_to_stored(select_provider_backend(session_key, member, default))
    assert agent_catalog._session_backend(config, session_key) == expected


@pytest.mark.parametrize("stored,expected", [("nope", "unknown"), ("claude", "claude")])
def test_session_backend_shows_an_unstartable_pin_without_raising(monkeypatch, stored, expected):
    """A display read names known pins even when this gateway cannot start them."""
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"", "kas"}))
    config = KiroCrewConfig()
    config.agents = {
        "atlas": KiroCrewAgentConfig(
            member_id="atlas-0123456789ab", kiro_agent="atlas", acp_backend=stored
        ),
    }
    key = "dashboard:member-atlas-0123456789ab"
    assert agent_catalog._session_backend(config, key) == expected


@pytest.mark.asyncio
async def test_catalog_answers_for_a_crewmate_whose_pin_cannot_start(catalog, monkeypatch):
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"", "kas"}))
    catalog.config.agents["atlas"] = KiroCrewAgentConfig(
        member_id="atlas-0123456789ab", kiro_agent="atlas", acp_backend="nope"
    )
    catalog.state._slots["member-atlas-0123456789ab"] = SimpleNamespace(project="", _app="")
    headers = {"X-Session-Key": "dashboard:member-atlas-0123456789ab"}
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog", headers=headers)
        assert response.status == 200
        assert (await response.json())["session_backend"] == "unknown"


def test_refused_backends_are_the_hosts_whose_activation_guard_refuses():
    """The routing-table answer equals the harness answer, host by host.

    A host refuses a markdown-only agent when its harness verifies activation and
    cannot read markdown. The catalog derives the set from the routing table (the
    dashboard may not import the ACP layer), so this pins the two to one answer.
    """
    from kiro_crew.acp.harness import harness_for
    from kiro_crew.acp_backends import ACP_BACKENDS_KNOWN, backend_to_stored

    expected = set()
    for backend in ACP_BACKENDS_KNOWN:
        try:
            harness = harness_for(backend)
        except ValueError:
            continue
        if harness.verifies_agent_activation and not harness.reads_markdown_agent_specs:
            expected.add(backend_to_stored(backend))
    refused = agent_catalog._markdown_refused_backends()
    assert set(refused) == expected
    assert "kiro" in refused
    assert not set(refused) & {
        backend_to_stored(b) for b in agent_catalog.ACP_BACKENDS_MARKDOWN_AGENT_SPECS
    }


@pytest.mark.asyncio
async def test_catalog_sends_the_refused_backends(catalog):
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        body = await response.json()
    assert body["markdown_refused_backends"] == agent_catalog._markdown_refused_backends()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [False, True], ids=["non-owner", "owner"])
@pytest.mark.parametrize(
    "name",
    [
        # An AWS key ID is an Identifier with the structured detectors on, so the
        # credential-shaped name is a GitHub token.
        pytest.param(github_classic(seed=19), id="credential"),
        "kirocrew-conductor",
    ],
)
async def test_catalog_masks_crew_mode_names_only_for_non_owners(catalog, monkeypatch, owner, name):
    from kiro_crew.dashboard.handlers.core import _SENSITIVE_MASK

    crew_mode = agent_catalog.crew_mode
    monkeypatch.setattr(crew_mode, "_configured", crew_mode.DEFAULT_CREW_MODE_AGENT)
    monkeypatch.setattr(crew_mode, "_unusable", {})
    catalog.config.agent.crew_mode_agent = name
    if not owner:
        catalog.caller.user = "another-user"
    expected = name if owner or name == "kirocrew-conductor" else _SENSITIVE_MASK
    async with TestClient(TestServer(catalog.app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        body = await response.json()
    assert body["crew_mode_agent"] == expected
    assert expected in body["conductor_agents"]
    assert "kirocrew-conductor" in body["conductor_agents"]
    if expected != name:
        assert name not in body["conductor_agents"]
    assert catalog.config.agent.crew_mode_agent == name


@pytest.mark.asyncio
async def test_catalog_names_the_configured_crew_mode_agent_and_the_conductor_family(
    catalog, request
):
    from types import SimpleNamespace

    from kiro_crew import crew_mode

    # The catalog read remembers the configured agent for config-less readers; put
    # the default back so the next test in this worker does not inherit it.
    request.addfinalizer(
        lambda: crew_mode.remember(SimpleNamespace(agent=SimpleNamespace(crew_mode_agent="")))
    )
    catalog.config.agent.crew_mode_agent = "better-conductor"
    async with TestClient(TestServer(catalog.app)) as client:
        body = await (await client.get("/api/agents/catalog")).json()
    assert body["crew_mode_agent"] == "better-conductor"
    # Every conductor stays out of a normal chat's picker.
    assert "better-conductor" in body["conductor_agents"]
    assert "kirocrew-pipeline-conductor" in body["conductor_agents"]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [False, True])
@pytest.mark.parametrize(
    "stored,expected", [("sk-test-not-a-real-secret-0000", "unknown"), ("claude", "claude")]
)
async def test_catalog_pin_display_is_safe_for_every_caller(
    catalog, owner, stored, expected, caplog
):
    if not owner:
        catalog.caller.user = "another-user"
    catalog.config.agents["atlas"] = KiroCrewAgentConfig(
        member_id="atlas-0123456789ab", kiro_agent="atlas", acp_backend=stored
    )
    catalog.state._slots["member-atlas-0123456789ab"] = SimpleNamespace(project="", _app="")
    async with TestClient(TestServer(catalog.app, host="127.0.0.1")) as client:
        response = await client.get(
            "/api/agents/catalog", headers={"X-Session-Key": "dashboard:member-atlas-0123456789ab"}
        )
        assert response.status == 200
        text = await response.text()
        body = await response.json()
    assert body["session_backend"] == expected
    if stored != expected:
        assert stored not in text + caplog.text
    assert catalog.config.agents["atlas"].acp_backend == stored


# ── own setup a crewmate row does not carry ──
# The chat picker withholds a crewmate on the shared store whose template is
# listed only when it has nothing of its own. The browser judges the row's own
# fields; ``own_setup`` answers for the rest, so a crewmate set up through its
# rules, goals or briefing on the default workspace stays reachable from a chat.

_TRACKER = "atzptl-tracker"


@pytest.fixture
def tracker(catalog):
    """A crewmate upgraded from shared memory: default store and workspace, a listed
    template, and nothing on its row. Returns its slug."""
    catalog.config.agents[_TRACKER] = KiroCrewAgentConfig(kiro_agent="reviewer")
    return members.member_slug(_TRACKER, catalog.config)


async def _member_own_setup(app) -> dict[str, object]:
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/agents/catalog")
        assert response.status == 200
        rows = (await response.json())["agents"]
    return {
        row["name"]: row.get("own_setup", "absent")
        for row in rows
        if row["selection_kind"] == "member"
    }


@pytest.mark.asyncio
async def test_only_shared_store_crewmates_carry_own_setup(catalog, tracker):
    # `reviewer` keeps memory of its own, so the picker never withholds it and
    # its records are not read.
    assert await _member_own_setup(catalog.app) == {
        "reviewer": "absent",
        "retained-member": False,
        _TRACKER: False,
    }


def _write_goal(slug: str, name: str) -> None:
    path = member_goals.member_goals_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"member": name, "slug": slug, "goals": [{"id": "g0000000a", "text": "Ship"}]}
    path.write_text(json.dumps(record), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(
            lambda slug, name: members.write_member_rules(
                slug, member=name, text="Only touch the ATZ portal queue."
            ),
            id="permanent-rules",
        ),
        pytest.param(
            lambda slug, name: member_notes.write_member_notes(slug, "Working the ATZ queue."),
            id="briefing",
            marks=pytest.mark.skipif(
                not members.member_briefing_supported(),
                reason="briefing reads fail closed without O_NOFOLLOW",
            ),
        ),
        pytest.param(_write_goal, id="goal"),
    ],
)
async def test_a_crewmate_record_on_disk_is_own_setup(catalog, tracker, write, caplog):
    write(tracker, _TRACKER)
    with caplog.at_level("DEBUG", logger=agent_catalog.logger.name):
        result = await _member_own_setup(catalog.app)
    assert result[_TRACKER] is True
    assert result["retained-member"] is False
    # Read, not guessed: an unreadable record also counts, and must not be why.
    assert "records unreadable" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pin",
    [
        {"acp_backend": "kas"},
        {"worker_model": "auto"},
        {"worker_reasoning_effort": "low"},
        {"approval_mode": "trust_reads"},
    ],
    ids=lambda pin: next(iter(pin)),
)
async def test_a_choice_the_row_does_not_carry_is_own_setup(catalog, tracker, pin):
    for field, value in pin.items():
        setattr(catalog.config.agents[_TRACKER], field, value)
    assert (await _member_own_setup(catalog.app))[_TRACKER] is True


@pytest.mark.asyncio
async def test_unreadable_rules_count_as_own_setup(catalog, tracker, caplog):
    # A record that cannot be read may hold the crewmate's setup, and withholding
    # the row is the only way to err that hides a crewmate.
    path = members.member_rules_path(tracker)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with caplog.at_level("DEBUG", logger=agent_catalog.logger.name):
        assert (await _member_own_setup(catalog.app))[_TRACKER] is True
    assert "records unreadable" in caplog.text
