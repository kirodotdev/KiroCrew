"""A chat on the default template whose record says ``member`` stays executable.

A legacy record of a plain chat can carry ``selection_kind="member"``, no member
id, the shared ``default`` store and the default template as its name. Read in the
member namespace, a template that is only a spec file matches no ``config.agents``
row, so every turn was refused with "Bot ... is unavailable; restore it or choose a
member". The record decoder re-reads exactly that shape as the template it names,
so the resolve, the prompt builder and the turn all get the same answer. Any other
identity-less member gone from ``config.agents`` keeps refusing.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import execution_context as ec
from kiro_crew.config import loader_snapshots
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

TEMPLATE = "house-agent"


def _config(*names: str, default_agent: str = TEMPLATE) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agents = {name: KiroCrewAgentConfig(kiro_agent=name) for name in names}
    cfg.agent.default_agent = default_agent
    return cfg


def _record(*, name=TEMPLATE, template=TEMPLATE, store="default", member_id=None) -> dict:
    execution = ec.ExecutionContext(
        member_id,
        ec.MemoryStoreRef(store, member_id),
        "member",
        template,
        selection_name=name,
    )
    return {ec.EXECUTION_CONTEXT_KEY: execution.to_record()}


def _publish_snapshot(cfg: KiroCrewConfig) -> None:
    ticket = loader_snapshots._DEFAULT_TEMPLATE_MEMBER_RECORD_SNAPSHOT[4]
    loader_snapshots.publish_default_template_member_record_snapshot(cfg, ticket)


@pytest.fixture
def config(monkeypatch):
    holder = {"cfg": _config("default")}
    _publish_snapshot(holder["cfg"])
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: holder["cfg"]))
    monkeypatch.setattr(
        "kiro_crew.crewmate_prune_migration.removed_crewmate_names", lambda: frozenset()
    )
    return holder


def test_decoder_reads_the_default_template_as_a_template(config):
    execution = ec.execution_from_record(_record())
    assert execution.selection_kind == "template"
    assert execution.template_id == TEMPLATE
    assert execution.selection_name == TEMPLATE
    assert execution.store.store_id == "default"
    assert execution.member_id is None


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"store": "private-store"}, id="own-store"),
        pytest.param({"store": "member-store", "member_id": "m-1"}, id="identity"),
        pytest.param({"name": "default", "template": TEMPLATE}, id="default-alias"),
    ],
)
def test_decoder_keeps_every_other_member_record(config, kwargs):
    assert ec.execution_from_record(_record(**kwargs)).selection_kind == "member"


def test_decoder_keeps_a_gone_member_that_is_not_the_default_template(config):
    """A member deleted by hand that names some other agent keeps refusing."""
    config["cfg"] = _config("default", default_agent="kirocrew")
    _publish_snapshot(config["cfg"])
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_decoder_keeps_a_crewmate_row_resolved_by_member_id(config):
    cfg = _config("default", "House Agent")
    cfg.agents["House Agent"].member_id = TEMPLATE
    config["cfg"] = cfg
    _publish_snapshot(cfg)
    execution = ec.ExecutionContext(
        None,
        ec.MemoryStoreRef("default", None),
        "member",
        TEMPLATE,
        selection_name=TEMPLATE,
    )
    assert ec.adopt_removed_synced_crewmate(execution, cfg).selection_kind == "member"
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_decoder_keeps_a_name_two_members_claim_as_their_id(config):
    """An ambiguous id may still be the member, so the record keeps refusing."""
    cfg = _config("default", "House Agent", "Home Agent")
    cfg.agents["House Agent"].member_id = TEMPLATE
    cfg.agents["Home Agent"].member_id = TEMPLATE
    config["cfg"] = cfg
    _publish_snapshot(cfg)
    execution = ec.ExecutionContext(
        None,
        ec.MemoryStoreRef("default", None),
        "member",
        TEMPLATE,
        selection_name=TEMPLATE,
    )
    assert ec.adopt_removed_synced_crewmate(execution, cfg).selection_kind == "member"
    assert ec.execution_from_record(_record()).selection_kind == "member"


@pytest.mark.parametrize(
    "attr, value",
    [
        pytest.param("_overlay_unreadable", True, id="overlay-unreadable"),
        pytest.param("_read_degraded_sections", frozenset({"agents"}), id="agents-discarded"),
        pytest.param("_read_degraded_sections", frozenset({"agent"}), id="agent-discarded"),
    ],
)
def test_decoder_keeps_the_record_when_config_is_unreadable(config, attr, value):
    cfg = _config("default")
    setattr(cfg, attr, value)
    config["cfg"] = cfg
    _publish_snapshot(cfg)
    execution = ec.ExecutionContext(
        None,
        ec.MemoryStoreRef("default", None),
        "member",
        TEMPLATE,
        selection_name=TEMPLATE,
    )
    assert ec.adopt_removed_synced_crewmate(execution, cfg).selection_kind == "member"
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_a_malformed_member_id_affects_only_its_own_row(config):
    cfg = _config("default", "other")
    cfg.agents["other"].member_id = []
    config["cfg"] = cfg
    _publish_snapshot(cfg)
    assert ec.execution_from_record(_record()).selection_kind == "template"


def test_a_publish_that_raises_leaves_the_snapshot_not_ready(config, monkeypatch):
    assert ec.execution_from_record(_record()).selection_kind == "template"

    def unreadable(cfg):
        raise RuntimeError("default template unreadable")

    monkeypatch.setattr("kiro_crew.config.loader.default_template", unreadable)
    with pytest.raises(RuntimeError):
        _publish_snapshot(config["cfg"])
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_decoder_uses_the_published_snapshot_without_file_reads(config, monkeypatch):
    reads: list[str] = []

    def load(cls, *a, **k):
        reads.append("config")
        return config["cfg"]

    def removed():
        reads.append("prune-marker")
        return frozenset()

    def same_agent(name, template):
        reads.append("skill-view")
        return name == template

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(load))
    monkeypatch.setattr("kiro_crew.crewmate_prune_migration.removed_crewmate_names", removed)
    monkeypatch.setattr(ec, "_same_agent", same_agent)
    assert ec.execution_from_record(_record()).selection_kind == "template"
    assert reads == []


def test_decoder_keeps_the_record_when_snapshot_is_not_ready(config, monkeypatch):
    _, _, _, _, ticket = loader_snapshots._DEFAULT_TEMPLATE_MEMBER_RECORD_SNAPSHOT
    monkeypatch.setattr(
        loader_snapshots,
        "_DEFAULT_TEMPLATE_MEMBER_RECORD_SNAPSHOT",
        (frozenset(), frozenset(), TEMPLATE, False, ticket),
    )
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_older_config_load_cannot_replace_the_member_snapshot(config):
    current_ticket = loader_snapshots._DEFAULT_TEMPLATE_MEMBER_RECORD_SNAPSHOT[4]
    newer = _config("default", "House Agent")
    newer.agents["House Agent"].member_id = TEMPLATE
    stale = _config("default")
    loader_snapshots.publish_default_template_member_record_snapshot(newer, current_ticket + 2)
    loader_snapshots.publish_default_template_member_record_snapshot(stale, current_ticket + 1)
    assert ec.execution_from_record(_record()).selection_kind == "member"


def test_prompt_builder_sees_no_member(config):
    """``member_context_identity`` raised for the template name read as a member."""
    from kiro_crew.context_assembly.member import resolve_turn_owner
    from kiro_crew.member_essential_context import member_context_identity

    execution = ec.execution_from_record(_record())
    _, _, member, _, _ = resolve_turn_owner(execution, None, "", None, False)
    assert member == ""
    assert member_context_identity(member, member_is_id=False) == ("", "")


def test_session_resolve_runs_the_template(config, monkeypatch):
    from kiro_crew import session_agent_selection as sas
    from kiro_crew.config.loader_agents import resolve_agent_bindings

    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name == TEMPLATE else "",
    )
    monkeypatch.setattr("kiro_crew.mate_worker.note_worker_session", lambda *a, **k: None)
    record = ec.execution_from_record(_record())
    monkeypatch.setattr(sas, "read_session_execution", lambda *a, **k: record)
    bindings = sas.resolve_session_agent_bindings(
        resolve_agent_bindings, config["cfg"], "cron:job", TEMPLATE
    )
    assert bindings.requested_resolved
    assert bindings.selection_kind == "template"
    assert bindings.kiro_agent == TEMPLATE
    assert bindings.memory_store_name == "default"


def _write_member_shaped_record(key: str) -> None:
    from kiro_crew.history import ConversationLog

    ConversationLog().update_metadata(
        key,
        {**_record(), "agent": TEMPLATE, "memory_store": "default", "memory_mode": "persistent"},
    )


@pytest.mark.asyncio
async def test_a_reply_in_the_chat_is_admitted(tmp_path, monkeypatch):
    """A follow-up in a chat on the default template reaches the provider.

    The chat's record is rewritten to the legacy ``member`` shape after the slot
    is created, as a cron job's chat tab carried it, so the slot still names the
    template and turn admission resolves the record.
    """
    from chat_test_helpers import _make_app_with_agent_routes, drain_background_tasks
    from dashboard_owner_helpers import as_owner
    from test_chat_agent_selection import _turn_state

    from kiro_crew.agent_discovery import AgentInfo
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.handlers import agents

    cfg = KiroCrewConfig.load()
    cfg.agent.default_agent = TEMPLATE
    assert TEMPLATE not in cfg.agents
    cfg.save()
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: TEMPLATE if name == TEMPLATE else "",
    )
    monkeypatch.setattr(
        agents,
        "list_agents",
        lambda: [
            AgentInfo(
                name=TEMPLATE,
                filename=f"{TEMPLATE}.json",
                description="",
                model="auto",
                source="builtin",
            )
        ],
    )
    state = _turn_state(tmp_path, monkeypatch)
    app = _make_app_with_agent_routes(state)
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    async with TestClient(TestServer(as_owner(app))) as client:
        response = await client.post(
            "/api/chat/slots", json={"name": "job-chat", "agent": TEMPLATE}
        )
        assert response.status == 200, await response.text()
        key = "dashboard:job-chat"
        await asyncio.to_thread(_write_member_shaped_record, key)
        response = await client.post(
            "/api/chat?ws=1", json={"slot": "job-chat", "message": "a follow-up"}
        )
        body = await response.text()
        assert response.status == 200, body
        await drain_background_tasks(state)
    # Refused at admission, the turn never asks for a provider.
    state.sessions.get_or_create.assert_awaited()
