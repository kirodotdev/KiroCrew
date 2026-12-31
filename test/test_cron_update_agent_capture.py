"""Changing a schedule's agent moves the template it runs, not only the label."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job, _run_llm_callback

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, _session_work_dir
from kiro_crew.cron import CronService, resolve_cron_memory
from kiro_crew.cron_service.identity import cron_run_session_key, rebind_cron_session_template
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    execution_from_record,
    read_session_execution,
)
from kiro_crew.memory_stores import UnknownMemoryStore, provision_member_memory
from kiro_crew.session_agent_selection import record_agent_selection


def _capture(job):
    return execution_from_record({"execution_context": job.execution_context})


def _reloaded(tmp_path, job_id):
    return CronService(base_dir=tmp_path / "cron").get_job(job_id)


def test_update_agent_moves_the_dispatched_template(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    assert resolve_cron_memory(job)[1] == "alpha"

    service.update_job(job.id, agent_id="beta")

    stored = _reloaded(tmp_path, job.id)
    assert stored.agent_id == "beta"
    assert resolve_cron_memory(stored)[1] == "beta"


def test_update_agent_keeps_store_and_mode_of_the_capture(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    before = _capture(job)

    service.update_job(job.id, agent_id="beta")

    after = _capture(_reloaded(tmp_path, job.id))
    assert (after.store, after.member_id, after.memory_mode, after.app) == (
        before.store,
        before.member_id,
        before.memory_mode,
        before.app,
    )


def test_clearing_the_agent_returns_to_the_default_floor(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")

    service.update_job(job.id, agent_id="")

    assert resolve_cron_memory(_reloaded(tmp_path, job.id))[1] == "kirocrew"


def test_resubmitting_the_same_agent_leaves_the_capture_alone(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60)
    # A schedule made from a template chat names its template only in the capture.
    job.execution_context = {**job.execution_context, "template_id": "from-chat"}
    service._save()

    service.update_job(job.id, name="renamed", agent_id="")

    stored = _reloaded(tmp_path, job.id)
    assert stored.name == "renamed"
    assert resolve_cron_memory(stored)[1] == "from-chat"


def _fire_rebind(job):
    """What a fire does before its plain publish of the capture."""
    rebind_cron_session_template(f"cron:{job.id}", _capture(job), job.name)
    bind_session_execution(f"cron:{job.id}", _capture(job))


def test_next_run_after_agent_change_publishes_the_new_template(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    bind_session_execution(key, _capture(job))  # what the previous run published

    service.update_job(job.id, agent_id="beta")
    _fire_rebind(_reloaded(tmp_path, job.id))

    assert read_session_execution(key).template_id == "beta"


def test_a_record_published_after_the_update_is_caught_by_the_next_run(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    old_capture = _capture(job)

    service.update_job(job.id, agent_id="beta")
    # A run still in flight during the update publishes its older capture late.
    bind_session_execution(key, old_capture)
    _fire_rebind(_reloaded(tmp_path, job.id))

    assert read_session_execution(key).template_id == "beta"


def test_agent_change_while_stateless_is_caught_once_persistence_returns(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    bind_session_execution(key, _capture(job))

    service.update_job(job.id, persistent_session=False)
    service.update_job(job.id, agent_id="beta")
    service.update_job(job.id, persistent_session=True)
    _fire_rebind(_reloaded(tmp_path, job.id))

    assert read_session_execution(key).template_id == "beta"


def test_a_session_record_naming_another_execution_is_left_alone(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    other = replace(_capture(job), app="some-app")
    bind_session_execution(key, other)

    service.update_job(job.id, agent_id="beta")
    rebind_cron_session_template(key, _capture(_reloaded(tmp_path, job.id)), job.name)

    assert read_session_execution(key) == other


def _switch_tab_agent(key, agent):
    """What the cron tab's agent picker publishes under the cron key.

    ``api_chat_slot_agent`` resolves the tab to ``effective_session_key`` --
    the schedule's own ``cron:<id>`` -- and records the pick through
    ``_record_explicit_agent_selection`` -> ``record_agent_selection(replace=True)``,
    which writes the new template, the picked name and a fresh revision.
    """
    bindings = SimpleNamespace(
        selection_kind="template",
        resolved_alias="",
        kiro_agent=agent,
        requested_resolved=True,
        memory_store_name="default",
        selection_revision=None,
        execution_context=ExecutionContext(
            None, MemoryStoreRef("default"), "template", agent, "persistent", "", agent
        ),
    )
    record_agent_selection(key, agent, bindings, replace=True, memory_mode="persistent")


@pytest.mark.parametrize("picked", ["gamma", "alpha"], ids=["other-agent", "same-agent"])
def test_a_dashboard_agent_switch_on_the_cron_tab_does_not_wedge_the_schedule(tmp_path, picked):
    # A tab switch leaves `selection_name`/`selection_revision` different from
    # the capture; the rebind must still restore the capture, or the plain bind
    # at dispatch refuses every fire and `cron update` cannot clear it.
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    bind_session_execution(key, _capture(job))
    _switch_tab_agent(key, picked)

    service.update_job(job.id, agent_id="beta")
    _fire_rebind(_reloaded(tmp_path, job.id))

    assert read_session_execution(key) == _capture(_reloaded(tmp_path, job.id))


@pytest.mark.asyncio
@pytest.mark.parametrize("live_agent", ["gamma", None], ids=["its-session-lives", "it-ended"])
@pytest.mark.parametrize("picked", ["gamma", "alpha"])
async def test_a_job_fires_and_leaves_its_chat_to_the_picked_agent(picked, live_agent):
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="alpha", hide_in_chat=True)
    chat = f"cron:{job.id}"
    bind_session_execution(
        chat, ExecutionContext(None, MemoryStoreRef("default"), "template", "alpha")
    )
    _switch_tab_agent(chat, picked)
    record = read_session_execution(chat)
    live = {chat: live_agent and picked}
    gw.sessions._get_session_agent = MagicMock(side_effect=live.get)
    gw._deliver_cron_agent_result = AsyncMock(return_value="done")

    with patch("kiro_crew.slack.gateway.context_meter_reading", return_value={"pct": 40.0}):
        await _run_llm_callback(gw, job)

    beside = picked != "alpha"
    key = f"{chat}:alpha" if beside else chat
    (claim,) = gw.sessions.get_or_create.call_args_list
    assert (claim.args[0], claim.kwargs["agent"]) == (key, "alpha")
    assert claim.kwargs["cwd"] == (str(_session_work_dir(chat)) if beside else None)
    assert gw.cron_svc.register_active_session_key.call_args.args == (job.id, key)
    reading = gw._deliver_cron_agent_result.await_args.args[5]
    assert reading == (None if beside else {"pct": 40.0})
    if beside:
        gw.cron_svc.clear_active_session_key.assert_any_call(job.id, chat)
        assert chat not in [call.args[0] for call in gw.sessions.reset.call_args_list]
        assert read_session_execution(chat) == record


_JOB = ExecutionContext(None, MemoryStoreRef("default"), "template", "alpha")
_PICKED = replace(_JOB, selection_name="alpha", selection_revision="r1")
_BOT = replace(_PICKED, selection_kind="member", selection_name="scout")


@pytest.mark.parametrize(
    ("current", "dispatched", "beside"),
    [
        pytest.param(replace(_PICKED, template_id="gamma"), "alpha", True, id="other-template"),
        pytest.param(replace(_BOT, template_id="gamma"), "alpha", True, id="shared-memory-bot"),
        pytest.param(_BOT, "alpha", True, id="shared-memory-bot-on-the-job-s-template"),
        pytest.param(replace(_PICKED, template_id="dflt"), "dflt", True, id="the-default"),
        pytest.param(_PICKED, "dflt", True, id="the-stored-agent-under-a-default"),
        pytest.param(None, "alpha", False, id="never-ran"),
        pytest.param(_PICKED, "alpha", False, id="own-agent"),
        pytest.param(replace(_JOB, template_id="gamma"), "alpha", False, id="before-an-update"),
        pytest.param(
            replace(_BOT, store=MemoryStoreRef("elsewhere")), "alpha", False, id="other-store"
        ),
    ],
)
def test_a_run_steps_aside_only_for_another_pick(current, dispatched, beside):
    key = "cron:0a1b2c3d"
    with patch("kiro_crew.execution_context.read_session_execution", return_value=current):
        got = cron_run_session_key(key, _JOB, dispatched)
    assert got == (f"{key}:{dispatched}" if beside else key)


def test_a_run_leaves_an_unreadable_record_to_dispatch():
    with patch(
        "kiro_crew.execution_context.read_session_execution", side_effect=UnknownMemoryStore("x")
    ):
        assert cron_run_session_key("cron:0a1b2c3d", _JOB, "alpha") == "cron:0a1b2c3d"


def test_a_session_record_on_another_store_is_left_alone(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    other = replace(_capture(job), store=MemoryStoreRef("elsewhere"), selection_name="x")
    bind_session_execution(key, other)

    rebind_cron_session_template(key, _capture(job), job.name)

    assert read_session_execution(key) == other
    with pytest.raises(UnknownMemoryStore, match="belongs to another execution"):
        bind_session_execution(key, _capture(job))


def test_a_legacy_member_named_only_by_selection_is_left_alone(tmp_path):
    # With no persisted member_id, selection_kind + selection_name ARE the member.
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    capture = replace(_capture(job), selection_kind="member", selection_name="writer")
    other = replace(capture, selection_name="reader")
    bind_session_execution(key, other)

    rebind_cron_session_template(key, capture, job.name)

    assert read_session_execution(key) == other


def test_an_unchanged_record_is_not_rewritten(tmp_path):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, agent_id="alpha")
    key = f"cron:{job.id}"
    bind_session_execution(key, _capture(job))

    with patch("kiro_crew.execution_context.bind_session_execution") as bind:
        rebind_cron_session_template(key, _capture(job), job.name)

    bind.assert_not_called()
    assert read_session_execution(key) == _capture(job)


@pytest.fixture
def writer_member():
    cfg = KiroCrewConfig.load()
    cfg.agents["writer"] = KiroCrewAgentConfig(kiro_agent="writer-template", triggers="write")
    store = provision_member_memory(cfg, "writer")
    cfg.save()
    return store


def test_member_schedule_agent_change_keeps_the_member(tmp_path, writer_member):
    service = CronService(base_dir=tmp_path / "cron")
    job = service.add_job("daily", "task", every_secs=60, member_id="writer", agent_id="alpha")
    assert resolve_cron_memory(job) == (writer_member, "alpha")

    service.update_job(job.id, agent_id="beta")
    assert resolve_cron_memory(_reloaded(tmp_path, job.id)) == (writer_member, "beta")

    service.update_job(job.id, agent_id="")
    stored = _reloaded(tmp_path, job.id)
    assert resolve_cron_memory(stored) == (writer_member, "writer-template")
    assert _capture(stored).member_id == _capture(job).member_id
