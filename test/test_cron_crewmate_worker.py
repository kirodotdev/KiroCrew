"""A crewmate's scheduled agent turn runs on its worker, not on its conductor.

A cron job bound to a crewmate captures a ``member`` selection, and a member
selection chats on the conductor, which mounts none of the crewmate's own
servers. The fire runs the turn on the crewmate's worker instead
(``mate_worker.cron_worker_execution``): the same record shape a hand-off gives
the worker, under the job's own ``cron:`` key, so the worker projection reads
that crewmate's kit. A job captured under 1.0 (``template_id`` ``kirocrew`` with
a member id) takes the same path. A non-crewmate job is unchanged.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from member_memory_helpers import write_member_home

from kiro_crew import mate_worker
from kiro_crew.config import loader
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import KiroCrewConfig, config_dir
from kiro_crew.cron import CronJob
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    read_session_execution,
)
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import await_until

SLACK = {
    "name": "alpha",
    "prompt": "",
    "tools": ["@slack-mcp"],
    "mcpServers": {"slack-mcp": {"command": "slack-mcp"}},
}


async def _cron_callback(monkeypatch, cfg, acquire_errors=None):
    from kiro_crew.slack import gateway

    monkeypatch.setattr(gateway.live, "snapshot", lambda: cfg)
    gw = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.sessions.get_or_create = AsyncMock(
        side_effect=acquire_errors or RuntimeError("stop before the provider")
    )
    gw.sessions.get = MagicMock(return_value=None)
    gw.ctx_builder = MagicMock()
    gw.slack = gw.conv_log = gw.dashboard_state = gw.subagent_mgr = None
    gw._owner_id = "owner"
    gw._cron_injecting = {}
    gw._cron_runs_holding = set()
    gw._no_crons = False
    gw._cfg = cfg
    gw.cron_svc = None
    callbacks = []

    async def create(on_job=None, **kwargs):
        callbacks.append(on_job)
        service = MagicMock()
        service.start = AsyncMock()
        return service

    monkeypatch.setattr(gateway.CronService, "create", create)
    monkeypatch.setattr(
        gateway, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False))
    )
    await gw._init_cron()
    return gw, callbacks[0]


async def _fire(
    monkeypatch,
    *,
    owns_file: bool,
    prior_run: bool = False,
    file_present: bool = True,
    user_spec: str = "",
    on_record: bool = True,
    bound_agent: str = "",
    user_doc: str = "",
    agent_fields: dict | None = None,
    job_model: str = "",
    acquire_errors: list | None = None,
    record_calls: list | None = None,
):
    write_member_home(config_dir(), "alpha")
    if owns_file or bound_agent or agent_fields:
        # A crewmate owns its file when its binding names it (``mate_file_for_member``).
        path = config_dir() / "config.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        if owns_file or bound_agent:
            doc["agents"]["alpha"]["kiro_agent"] = "alpha" if owns_file else bound_agent
        doc["agents"]["alpha"].update(agent_fields or {})
        path.write_text(json.dumps(doc), encoding="utf-8")
    if bound_agent:
        # The member's shared template: an installed user-level agent.
        user = paths_mod.kiro_agents_dir()
        user.mkdir(parents=True, exist_ok=True)
        (user / f"{bound_agent}.json").write_text(
            json.dumps({"name": bound_agent, "prompt": ""}), encoding="utf-8"
        )
    loader._invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    mates = paths_mod.mate_agents_dir()
    mates.mkdir(parents=True, exist_ok=True)
    if file_present:
        (mates / "alpha.json").write_text(json.dumps(SLACK), encoding="utf-8")
    if owns_file and on_record:
        # What every crewmate file write leaves behind, kept after a delete.
        from kiro_crew import mate_config

        mate_config._owners_path().write_text(
            json.dumps({"alpha": mate_config._this_home()}), encoding="utf-8"
        )
    if user_spec:
        # An installed agent: the user-level folder declares "alpha" under this file.
        user = paths_mod.kiro_agents_dir()
        user.mkdir(parents=True, exist_ok=True)
        (user / user_spec).write_text(
            user_doc or json.dumps({"name": "alpha", "prompt": ""}), encoding="utf-8"
        )
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])
    gw, callback = await _cron_callback(monkeypatch, cfg, acquire_errors)
    # The 1.0 capture: a member selection on the shared template.
    captured = ExecutionContext(
        "alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew"
    )
    job = CronJob(
        id="hourly",
        name="hourly",
        message="read slack",
        execution_context=captured.to_record(),
        model=job_model,
    )
    if prior_run:
        # What a fire under 1.0 left under the job's stable key.
        await asyncio.to_thread(bind_session_execution, "cron:hourly", captured)
    with pytest.raises(RuntimeError, match="stop before the provider"):
        await callback(job)
    if record_calls is not None:
        record_calls.extend(gw.sessions.get_or_create.call_args_list)
    return gw.sessions.get_or_create.call_args, captured


@pytest.mark.asyncio
async def test_a_crewmates_cron_turn_runs_on_its_worker_with_its_servers(monkeypatch):
    call, captured = await _fire(monkeypatch, owns_file=True)

    assert call.args[0] == "cron:hourly"  # the job keeps its own key
    assert call.kwargs["agent"] == MATE_WORKER_AGENT
    record = read_session_execution("cron:hourly")
    assert mate_worker.is_own_worker_execution(record)
    # Same member, store and mode as the capture: only the selection moved.
    assert (record.member_id, record.store, record.memory_mode) == (
        captured.member_id,
        captured.store,
        captured.memory_mode,
    )
    base = {"name": MATE_WORKER_AGENT, "prompt": "base", "tools": [], "mcpServers": {}}
    spec = mate_worker.worker_session_spec(base, "cron:hourly")
    assert "slack-mcp" in spec["mcpServers"]


@pytest.mark.asyncio
async def test_a_cron_of_a_crewmate_without_its_own_file_is_unchanged(monkeypatch):
    call, captured = await _fire(monkeypatch, owns_file=False)

    assert call.kwargs["agent"] != MATE_WORKER_AGENT
    assert call.kwargs["crew_agent"] == "alpha"
    _same_member_run(read_session_execution("cron:hourly"), captured, call.kwargs["agent"])


@pytest.mark.asyncio
async def test_a_crewmate_whose_own_file_was_deleted_fails_closed_on_its_worker(monkeypatch):
    """The binding still claims its own file but the file is gone: the turn goes to
    the worker, which refuses, instead of the conductor running it without limits."""
    call, captured = await _fire(monkeypatch, owns_file=True, file_present=False)

    assert call.kwargs["agent"] == MATE_WORKER_AGENT
    record = read_session_execution("cron:hourly")
    assert mate_worker.is_own_worker_execution(record)
    assert record.member_id == captured.member_id
    base = {"name": MATE_WORKER_AGENT, "prompt": "base", "tools": [], "mcpServers": {}}
    with pytest.raises(mate_worker.WorkerKitUnreadable, match="missing or shadowed"):
        mate_worker.worker_session_spec(base, "cron:hourly")


def _same_member_run(record, captured, dispatched):
    """*record* is *captured*'s member run, naming the agent the fire dispatched."""
    assert (record.member_id, record.store, record.memory_mode, record.selection_kind) == (
        captured.member_id,
        captured.store,
        captured.memory_mode,
        captured.selection_kind,
    )
    assert record.template_id == dispatched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fire",
    [
        {"owns_file": False, "bound_agent": "helper"},
        {"owns_file": True, "file_present": True, "user_spec": "alpha.json"},
    ],
    ids=["member-route", "shadowing-template-route"],
)
async def test_the_spawn_gate_reads_the_agent_a_member_cron_dispatches(monkeypatch, fire):
    """The 1.0 capture names ``kirocrew``; the fire dispatches the Bot's own
    agent. A ``spawn_run`` from the turn is vetted against the agent's allowlist,
    on the record-reading gate and on ``/api/spawn``'s scheduler capture."""
    from kiro_crew import agent_discovery
    from kiro_crew.subagent_parts.agent_policy import (
        _parent_template_for_spawn,
        _vet_parent_available_agents,
        parent_spawn_policy,
        parent_template_spawn_policy,
        with_cron_dispatched_policy,
    )

    call, captured = await _fire(monkeypatch, **fire)

    dispatched = call.kwargs["agent"]
    assert dispatched and dispatched != captured.template_id
    assert _parent_template_for_spawn("cron:hourly") == dispatched
    spec = {"name": dispatched, "prompt": ""}
    spec["toolsSettings"] = {"subagent": {"availableAgents": ["scout"]}}
    (paths_mod.kiro_agents_dir() / f"{dispatched}.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    agent_discovery.clear_list_agents_cache()
    scheduler = parent_template_spawn_policy("cron:hourly", captured.template_id)
    for policy in (
        parent_spawn_policy("cron:hourly"),
        with_cron_dispatched_policy("cron:hourly", captured, scheduler),
    ):
        assert _vet_parent_available_agents(policy, "other")
        assert _vet_parent_available_agents(policy, "scout") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("file_present", [True, False])
async def test_a_crewmate_shadowed_by_a_user_level_template_runs_its_cron_there(
    monkeypatch, file_present
):
    """A Bot on record whose name a user-level template also declares. Its chats
    run on that template (``member_chat_agent``), so its cron turn keeps the same
    member route instead of the worker, which refuses a shadowed file."""
    call, captured = await _fire(
        monkeypatch, owns_file=True, file_present=file_present, user_spec="alpha.json"
    )

    assert call.kwargs["agent"] != MATE_WORKER_AGENT
    assert call.kwargs["crew_agent"] == "alpha"
    _same_member_run(read_session_execution("cron:hourly"), captured, call.kwargs["agent"])


@pytest.mark.asyncio
@pytest.mark.parametrize("file_present", [True, False])
@pytest.mark.parametrize(
    "user_doc",
    [json.dumps({"name": "beta", "prompt": ""}), "{not json"],
    ids=["misnamed", "unparseable"],
)
async def test_a_same_stem_file_that_does_not_declare_the_bot_keeps_its_worker(
    monkeypatch, file_present, user_doc
):
    """A user-level ``alpha.json`` that names another agent, or does not parse, does
    not answer ``alpha``: the turn stays on the worker, which refuses a shadowed or
    missing own file rather than the conductor running it without the Bot's limits."""
    call, _ = await _fire(
        monkeypatch,
        owns_file=True,
        file_present=file_present,
        user_spec="alpha.json",
        user_doc=user_doc,
    )

    assert call.kwargs["agent"] == MATE_WORKER_AGENT
    assert mate_worker.is_own_worker_execution(read_session_execution("cron:hourly"))


@pytest.mark.asyncio
@pytest.mark.parametrize("user_spec", ["alpha.json", "someapp--alpha.json"])
async def test_an_installed_agent_named_like_its_member_keeps_its_cron(monkeypatch, user_spec):
    """``kiro_agent`` == alias with no crewmate file is a crewmate only when no other
    spec answers that name: an installed (or an app's namespaced) agent is not."""
    call, captured = await _fire(
        monkeypatch, owns_file=True, file_present=False, user_spec=user_spec, on_record=False
    )

    assert call.kwargs["agent"] != MATE_WORKER_AGENT
    assert call.kwargs["crew_agent"] == "alpha"
    _same_member_run(read_session_execution("cron:hourly"), captured, call.kwargs["agent"])


@pytest.mark.asyncio
@pytest.mark.parametrize("declared_in_workspace", [False, True])
async def test_a_self_named_binding_that_never_had_a_crewmate_file_keeps_its_cron(
    monkeypatch, tmp_path, declared_in_workspace
):
    """No user-level spec and no crewmate file on record: a built-in mode the
    harness knows by name, or an agent only its workspace's ``.kiro/agents``
    declares. Neither was ever a crewmate file, so the cron keeps its route."""
    if declared_in_workspace:
        agents = tmp_path / "project" / ".kiro" / "agents"
        agents.mkdir(parents=True)
        (agents / "alpha.json").write_text(json.dumps({"name": "alpha"}), encoding="utf-8")
        monkeypatch.chdir(tmp_path / "project")
    call, captured = await _fire(monkeypatch, owns_file=True, file_present=False, on_record=False)

    assert call.kwargs["agent"] != MATE_WORKER_AGENT
    _same_member_run(read_session_execution("cron:hourly"), captured, call.kwargs["agent"])


@pytest.mark.asyncio
async def test_another_instances_deleted_crewmate_does_not_refuse_this_ones_cron(
    monkeypatch, tmp_path
):
    """Two gateways share one Kiro home with separate data homes. The other one
    owned a crewmate ``alpha``; this one binds ``alpha`` to an installed agent."""
    from kiro_crew import mate_config

    path = mate_config._owners_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"alpha": str(tmp_path / "other-data-home")}), encoding="utf-8")
    call, captured = await _fire(monkeypatch, owns_file=True, file_present=False, on_record=False)

    assert call.kwargs["agent"] != MATE_WORKER_AGENT
    _same_member_run(read_session_execution("cron:hourly"), captured, call.kwargs["agent"])


@pytest.mark.asyncio
async def test_an_unreadable_owner_record_keeps_a_self_named_binding_refused(monkeypatch):
    from kiro_crew import mate_config

    path = mate_config._owners_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    call, _captured = await _fire(monkeypatch, owns_file=True, file_present=False, on_record=False)

    assert call.kwargs["agent"] == MATE_WORKER_AGENT


@pytest.mark.asyncio
async def test_a_record_a_1_0_run_left_moves_onto_the_worker_once(monkeypatch):
    call, captured = await _fire(monkeypatch, owns_file=True, prior_run=True)

    assert call.kwargs["agent"] == MATE_WORKER_AGENT
    record = read_session_execution("cron:hourly")
    assert mate_worker.is_own_worker_execution(record)
    assert (record.member_id, record.store) == (captured.member_id, captured.store)


@pytest.mark.asyncio
async def test_a_crewmate_cron_on_kiro_with_kas_members_runs_on_the_member_backend(monkeypatch):
    """``acp_backend`` kiro with ``member_acp_backend`` kas (the shipped member default):
    kiro-cli cannot find the worker spec, so the cron key takes the worker's member route."""
    from kiro_crew import members
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", set())
    assert KiroCrewConfig().agent.member_acp_backend == "kas"

    await _fire(monkeypatch, owns_file=True)

    assert members.is_crewmate_worker_session("cron:hourly")
    assert members.select_provider_backend("cron:hourly", "kas", "kiro") == "kas"


@pytest.mark.asyncio
async def test_a_non_crewmate_cron_keeps_the_configured_backend(monkeypatch):
    from kiro_crew import members
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", set())
    await _fire(monkeypatch, owns_file=False)
    assert not members.is_crewmate_worker_session("cron:hourly")


_CLAUDE_LIST = ["claude-opus-4.8", "claude-sonnet-4.6"]
_FOREIGN_PIN = "gpt-5.6-sol"


def _model_rows(models: list[str]) -> list[dict[str, str]]:
    return [{"modelId": m, "name": m} for m in models]


@pytest.fixture
def another_harness_owns_the_pin(monkeypatch):
    """Kiro's catalog lists the pin, and the Claude harness lists only its own models."""
    from kiro_crew import model_registry

    monkeypatch.setattr(
        model_registry,
        "_ADVERTISED_MODELS",
        {"claude_code": list(_CLAUDE_LIST), "acp": [_FOREIGN_PIN, "claude-opus-4.8"]},
    )


async def _acquire_silent_model_refusal(
    monkeypatch,
    *,
    carried_model: str = "bot-model",
    carried_effort: str = "low",
    retry_effort: str = "",
    job_model: str = "",
    refused: bool = True,
    change_error: Exception | None = None,
    is_new: bool = True,
    change_effort=None,
    claim: asyncio.Semaphore | None = None,
    session_fields: dict | None = None,
    on_worker: bool = True,
):
    from kiro_crew.slack import gateway

    client = SimpleNamespace(
        change_effort=change_effort or AsyncMock(side_effect=change_error),
        is_kas_backend=False,
        model_pin_refused=(job_model or carried_model) if refused else "",
        # What the session's start left on it: a scoped-out pin, its harness, its models.
        **(session_fields or {}),
    )
    gw = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.sessions.get_or_create = AsyncMock(return_value=(client, is_new, False))
    if claim is not None:
        # One caller holds the session at a time, as the manager's own claim does.
        async def _claimed(*_args, **_kwargs):
            await claim.acquire()
            return client, is_new, False

        gw.sessions.get_or_create = _claimed
        gw.sessions.release = MagicMock(side_effect=lambda _key: claim.release())
    gw.ctx_builder = SimpleNamespace(_session_memory_modes=None)
    gw._cfg = None
    if on_worker:
        execution = ExecutionContext(
            "alpha", MemoryStoreRef("member-alpha", "alpha"), "template", MATE_WORKER_AGENT
        )
    else:
        execution = ExecutionContext(
            "alpha", MemoryStoreRef("member-alpha", "alpha"), "member", "kirocrew"
        )
    job = CronJob(
        id="hourly",
        name="hourly",
        message="read slack",
        execution_context=execution.to_record(),
        model=job_model,
    )
    monkeypatch.setattr(
        gateway,
        "_worker_run_pick",
        lambda config, bound, scheduled: (carried_model, carried_effort, retry_effort),
    )

    result = await gateway.GatewayOrchestrator._acquire_with_model_fallback(
        gw,
        job,
        execution,
        f"worker:silent-refusal:{id(client)}",
        MATE_WORKER_AGENT if on_worker else "kirocrew",
        execution=execution,
    )
    return result, client, gw


class TestWorkerCronPick:
    """A Bot's scheduled turn on its worker starts on the pair its hand-offs take.

    The worker allocation carries no crew name, so the factory's crew-pin tier
    finds no Bot there. The fire hands the worker's model and effort over as
    explicit arguments, the pick ``session_create`` makes for a worker it opens
    (``worker_session_defaults``), through the same guards.
    """

    @pytest.mark.asyncio
    async def test_a_credential_shaped_carried_model_is_not_logged(self, monkeypatch, caplog):
        from kiro_crew.dashboard.session_control_parts.session_create_pins import (
            _child_model_pin,
        )

        model = "sk-" + "proj-" + "a1B2c3D4e5" * 4
        _, reason = _child_model_pin(model, "kas")
        assert reason == "model id looks like a credential and was refused"

        with caplog.at_level("WARNING"):
            await _fire(monkeypatch, owns_file=True, agent_fields={"model": model})

        messages = [record.getMessage() for record in caplog.records]
        assert all(model not in message for message in messages)
        assert any(
            record.levelname == "WARNING"
            and "cron 'hourly': the Bot's model is not carried" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.asyncio
    async def test_a_silently_refused_carried_model_pushes_the_worker_effort(self, monkeypatch):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch, carried_effort="high", retry_effort="high"
        )

        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is False

    @pytest.mark.asyncio
    async def test_a_silently_refused_job_model_pushes_the_worker_effort(self, monkeypatch):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="",
            carried_effort="high",
            retry_effort="high",
            job_model="job-model",
        )

        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is True

    @pytest.mark.asyncio
    async def test_a_silently_refused_carried_model_drops_the_bots_own_effort(self, monkeypatch):
        result, client, gw = await _acquire_silent_model_refusal(monkeypatch, carried_effort="low")

        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is False

    @pytest.mark.asyncio
    async def test_an_accepted_carried_model_does_not_push_effort(self, monkeypatch):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch, carried_effort="high", retry_effort="high", refused=False
        )

        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is False

    @pytest.mark.asyncio
    async def test_a_failed_live_effort_push_does_not_stop_the_acquire(self, monkeypatch, caplog):
        with caplog.at_level("WARNING"):
            result, client, gw = await _acquire_silent_model_refusal(
                monkeypatch,
                carried_effort="high",
                retry_effort="high",
                change_error=RuntimeError("push failed"),
            )

        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.get_or_create.assert_awaited_once()
        gw.sessions.release.assert_not_called()
        assert result[0] is client
        assert any(
            "hourly" in record.getMessage() and "RuntimeError" in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.asyncio
    async def test_a_cancelled_effort_push_gives_the_claim_back(self, monkeypatch):
        """The caller records the claim only after the acquire returns. A deadline
        that cancels the effort push releases it, or the job's next fire waits."""
        claim = asyncio.Semaphore(1)
        pushing = asyncio.Event()

        async def _hung_push(_level):
            pushing.set()
            await asyncio.Event().wait()

        fire = asyncio.create_task(
            _acquire_silent_model_refusal(
                monkeypatch,
                carried_effort="high",
                retry_effort="high",
                change_effort=_hung_push,
                claim=claim,
            )
        )
        await await_until(pushing, what="the effort push to start")
        fire.cancel()
        with pytest.raises(asyncio.CancelledError):
            await fire

        next_fire = asyncio.ensure_future(
            _acquire_silent_model_refusal(
                monkeypatch, carried_effort="high", retry_effort="high", claim=claim
            )
        )
        try:
            result, client, gw = await await_until(
                next_fire, what="the next fire's acquire of the same session"
            )
        finally:
            next_fire.cancel()
            await asyncio.gather(next_fire, return_exceptions=True)

        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.release.assert_not_called()
        assert result[0] is client

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_model, downgraded",
        [
            pytest.param("", False, id="a-carried-model"),
            pytest.param("job-model", True, id="a-job-model"),
        ],
    )
    async def test_a_retained_session_keeps_its_effort_after_a_startup_refusal(
        self, monkeypatch, job_model, downgraded
    ):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="" if job_model else "bot-model",
            carried_effort="high",
            retry_effort="high",
            job_model=job_model,
            is_new=False,
        )

        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[1] is False
        assert result[3] is downgraded

    @pytest.mark.asyncio
    async def test_a_run_that_sends_no_model_does_not_read_the_refusal(self, monkeypatch):
        from kiro_crew.slack import gateway

        def _must_not_read(*_args):
            raise AssertionError("the pin refusal was read for a run that sent no model")

        monkeypatch.setattr(gateway, "provider_model_pin_refused", _must_not_read)
        monkeypatch.setattr(gateway, "_start_scoped_out", _must_not_read)
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch, carried_model="", carried_effort="high", retry_effort="high"
        )

        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[0] is client
        assert result[3] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_model, downgraded",
        [
            pytest.param("", False, id="a-carried-model"),
            pytest.param(_FOREIGN_PIN, True, id="a-job-model"),
        ],
    )
    async def test_a_model_the_start_recorded_as_scoped_out_counts_as_refused(
        self, monkeypatch, job_model, downgraded
    ):
        """The factory left the pin off as another harness's model: no refusal is recorded."""
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="" if job_model else _FOREIGN_PIN,
            carried_effort="high",
            retry_effort="high",
            job_model=job_model,
            refused=False,
            session_fields={"model_pin_scoped_out": _FOREIGN_PIN},
        )

        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is downgraded

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("another_harness_owns_the_pin")
    @pytest.mark.parametrize(
        "job_model, downgraded",
        [
            pytest.param("", False, id="a-carried-model"),
            pytest.param(_FOREIGN_PIN, True, id="a-job-model"),
        ],
    )
    async def test_a_model_a_cold_start_withholds_counts_as_refused(
        self, monkeypatch, job_model, downgraded
    ):
        """A pin from the Bot's previous harness, on a catalog the factory had not read.

        The session's start judges the pin against its own model list, sends
        nothing and records nothing. The fire asks the same question again.
        """
        from kiro_crew.acp.session_handle_model_selection import apply_configured_model

        rows = _model_rows(_CLAUDE_LIST)
        handle = SimpleNamespace(available_models=rows, model_pin_refused="", set_model=AsyncMock())
        assert await apply_configured_model(handle, _FOREIGN_PIN, backend="claude") is None
        handle.set_model.assert_not_awaited()
        assert handle.model_pin_refused == ""

        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="" if job_model else _FOREIGN_PIN,
            carried_effort="high",
            retry_effort="high",
            job_model=job_model,
            refused=False,
            session_fields={"backend": "claude", "available_models": lambda: rows},
        )

        assert client.model_pin_refused == ""
        client.change_effort.assert_awaited_once_with("high")
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is downgraded

    @pytest.mark.asyncio
    async def test_a_retained_session_keeps_its_effort_after_a_scoped_out_job_model(
        self, monkeypatch
    ):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="",
            carried_effort="high",
            retry_effort="high",
            job_model=_FOREIGN_PIN,
            refused=False,
            is_new=False,
            session_fields={"model_pin_scoped_out": _FOREIGN_PIN},
        )

        client.change_effort.assert_not_awaited()
        assert result[1] is False
        assert result[3] is True

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("another_harness_owns_the_pin")
    @pytest.mark.parametrize(
        "session_fields",
        [
            pytest.param({"model_pin_scoped_out": _FOREIGN_PIN}, id="a-recorded-scope-out"),
            pytest.param(
                {"backend": "claude", "available_models": lambda: _model_rows(_CLAUDE_LIST)},
                id="a-model-the-harness-does-not-list",
            ),
        ],
    )
    async def test_a_run_not_on_the_worker_does_not_count_a_scoped_out_job_model(
        self, monkeypatch, session_fields
    ):
        """Off the Bot's worker the fire reads only ``model_pin_refused``."""
        from kiro_crew.slack import gateway

        # The real reader answers True for this session: the job model was left off.
        scope_reads = MagicMock(side_effect=gateway._start_scoped_out)
        monkeypatch.setattr(gateway, "_start_scoped_out", scope_reads)
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="",
            carried_effort="",
            retry_effort="",
            job_model=_FOREIGN_PIN,
            refused=False,
            session_fields=session_fields,
            on_worker=False,
        )

        assert scope_reads.side_effect(client, _FOREIGN_PIN) is True
        scope_reads.assert_not_called()
        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[0] is client
        assert result[3] is False

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("another_harness_owns_the_pin")
    @pytest.mark.parametrize(
        "job_model, session_fields",
        [
            pytest.param(
                _FOREIGN_PIN,
                {"model_pin_scoped_out": "claude-opus-4.8"},
                id="a-record-of-another-pin",
            ),
            pytest.param(
                "claude-opus-4.8",
                {"backend": "claude", "available_models": lambda: _model_rows(_CLAUDE_LIST)},
                id="a-model-the-harness-lists",
            ),
        ],
    )
    async def test_a_model_the_session_took_is_not_scoped_out(
        self, monkeypatch, job_model, session_fields
    ):
        result, client, gw = await _acquire_silent_model_refusal(
            monkeypatch,
            carried_model="",
            carried_effort="high",
            retry_effort="high",
            job_model=job_model,
            refused=False,
            session_fields=session_fields,
        )

        client.change_effort.assert_not_awaited()
        gw.sessions.get_or_create.assert_awaited_once()
        assert result[3] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields, model, effort",
        [
            pytest.param({"reasoning_effort": "low"}, None, "low", id="the-bots-own-effort"),
            pytest.param(
                {"reasoning_effort": "low", "worker_reasoning_effort": "high"},
                None,
                "high",
                id="the-worker-effort-wins",
            ),
            pytest.param(
                {"reasoning_effort": "low", "worker_model": "auto"},
                "auto",
                None,
                id="a-worker-model-drops-the-bots-own-effort",
            ),
            pytest.param(
                {
                    "reasoning_effort": "low",
                    "worker_model": "auto",
                    "worker_reasoning_effort": "max",
                },
                "auto",
                "max",
                id="a-worker-model-keeps-the-worker-effort",
            ),
            pytest.param(
                {"model": "bot-model", "reasoning_effort": "low"},
                "bot-model",
                "low",
                id="the-bots-own-model-and-effort",
            ),
            pytest.param(
                {"model": "bot-model", "worker_model": "worker-model"},
                "worker-model",
                None,
                id="the-worker-model-wins-over-the-bots-own",
            ),
            pytest.param({}, None, None, id="no-pin-leaves-the-default-to-the-factory"),
        ],
    )
    async def test_the_worker_run_starts_on_the_pair_the_hand_off_takes(
        self, monkeypatch, fields, model, effort
    ):
        call, _ = await _fire(monkeypatch, owns_file=True, agent_fields=fields)

        assert call.kwargs["agent"] == MATE_WORKER_AGENT
        assert call.kwargs["model"] == model
        assert call.kwargs.get("reasoning_effort_override") == effort

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields, effort",
        [
            pytest.param(
                {"model": "bot-model", "reasoning_effort": "low"}, None, id="no-worker-effort"
            ),
            pytest.param(
                {"model": "bot-model", "worker_model": "auto", "reasoning_effort": "low"},
                None,
                id="a-worker-model-with-no-worker-effort",
            ),
            pytest.param(
                {"model": "bot-model", "worker_reasoning_effort": "high"},
                "high",
                id="the-worker-effort",
            ),
        ],
    )
    async def test_a_job_that_names_its_model_keeps_it_and_takes_only_the_worker_effort(
        self, monkeypatch, fields, effort
    ):
        call, _ = await _fire(
            monkeypatch, owns_file=True, agent_fields=fields, job_model="job-model"
        )

        assert call.kwargs["model"] == "job-model"
        assert call.kwargs.get("reasoning_effort_override") == effort

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields, effort",
        [
            pytest.param({"model": "bot-model", "reasoning_effort": "low"}, None, id="bots-own"),
            pytest.param(
                {
                    "model": "bot-model",
                    "reasoning_effort": "low",
                    "worker_reasoning_effort": "high",
                },
                "high",
                id="worker-effort-kept",
            ),
        ],
    )
    async def test_a_carried_model_the_guard_refuses_is_dropped_and_the_run_starts(
        self, monkeypatch, fields, effort
    ):
        from kiro_crew.dashboard import session_control

        asked = []

        def unserved(model, backend):
            asked.append(model)
            return "not served"

        monkeypatch.setattr(session_control, "_unserved_model_reason", unserved)
        call, _ = await _fire(monkeypatch, owns_file=True, agent_fields=fields)

        assert asked == ["bot-model"]
        assert call.kwargs["model"] is None
        assert call.kwargs.get("reasoning_effort_override") == effort

    @pytest.mark.asyncio
    async def test_a_model_the_worker_harness_does_not_serve_is_dropped(self, monkeypatch):
        from kiro_crew.dashboard import session_control

        asked = []

        def foreign(model, *args, **kwargs):
            asked.append(model)
            return "the worker's harness does not serve it"

        monkeypatch.setattr(session_control, "_inherited_pin_foreign_to_child", foreign)
        call, _ = await _fire(
            monkeypatch,
            owns_file=True,
            agent_fields={"model": "bot-model", "reasoning_effort": "low"},
        )

        assert asked == ["bot-model"]
        assert call.kwargs["model"] is None
        assert "reasoning_effort_override" not in call.kwargs

    @pytest.mark.asyncio
    async def test_the_pair_is_the_one_the_hand_offs_helper_answers(self, monkeypatch):
        """One rule for both paths: the fire asks ``worker_start_pair`` and adds no guard."""
        from kiro_crew.dashboard.session_control_parts import session_create_pins

        asked = []

        def helper(bot, cfg, crew, backend):
            asked.append((bot.model, crew, backend))
            return "helper-model", "max"

        monkeypatch.setattr(session_create_pins, "worker_start_pair", helper)
        call, _ = await _fire(
            monkeypatch,
            owns_file=True,
            agent_fields={"model": "bot-model", "reasoning_effort": "low"},
        )

        assert [(model, crew) for model, crew, _ in asked] == [("bot-model", "alpha")]
        assert asked[0][2]
        assert call.kwargs["model"] == "helper-model"
        assert call.kwargs["reasoning_effort_override"] == "max"

    @pytest.mark.asyncio
    async def test_a_helper_error_keeps_only_the_worker_effort(self, monkeypatch, caplog):
        from kiro_crew.dashboard.session_control_parts import session_create_pins

        secret = "sk-" + "proj-" + "a1B2c3D4e5" * 4

        def helper(*_args):
            raise RuntimeError(f"guard failed on {secret}")

        monkeypatch.setattr(session_create_pins, "worker_start_pair", helper)
        with caplog.at_level("WARNING"):
            call, _ = await _fire(
                monkeypatch,
                owns_file=True,
                agent_fields={
                    "model": "bot-model",
                    "reasoning_effort": "low",
                    "worker_reasoning_effort": "high",
                },
            )

        assert call.kwargs["model"] is None
        assert call.kwargs["reasoning_effort_override"] == "high"
        messages = [record.getMessage() for record in caplog.records]
        assert all(secret not in message for message in messages)
        assert any("hourly" in message and "RuntimeError" in message for message in messages)

    @pytest.mark.asyncio
    async def test_the_model_retry_of_a_job_model_keeps_the_worker_effort(self, monkeypatch):
        """A pinned job model the backend refuses retries on the default model."""
        call, _ = await _fire(
            monkeypatch,
            owns_file=True,
            agent_fields={"model": "bot-model", "worker_reasoning_effort": "high"},
            job_model="gpt-6.3-astra",
            acquire_errors=[
                RuntimeError("model gpt-6.3-astra is not available"),
                RuntimeError("stop before the provider"),
            ],
        )

        assert "model" not in call.kwargs
        assert call.kwargs["reasoning_effort_override"] == "high"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "fields, effort",
        [
            pytest.param({"model": "bot-model", "reasoning_effort": "low"}, None, id="bots-own"),
            pytest.param(
                {
                    "model": "bot-model",
                    "reasoning_effort": "low",
                    "worker_reasoning_effort": "high",
                },
                "high",
                id="worker-effort-kept",
            ),
        ],
    )
    async def test_the_model_retry_of_a_carried_model_drops_the_bots_own_effort(
        self, monkeypatch, fields, effort
    ):
        """The first acquire asks for the Bot's model and the backend refuses it at start."""
        gw_calls = []

        call, _ = await _fire(
            monkeypatch,
            owns_file=True,
            agent_fields=fields,
            acquire_errors=[
                RuntimeError("model bot-model is not available"),
                RuntimeError("stop before the provider"),
            ],
            record_calls=gw_calls,
        )

        first, retry = gw_calls
        assert first.kwargs["model"] == "bot-model"
        assert first.kwargs["reasoning_effort_override"] == fields.get(
            "worker_reasoning_effort", "low"
        )
        assert "model" not in retry.kwargs
        assert retry.kwargs.get("reasoning_effort_override") == effort
        assert call is retry

    @pytest.mark.asyncio
    async def test_a_run_not_on_the_worker_leaves_the_pin_to_the_factory(self, monkeypatch):
        """The member route names the Bot (``crew_agent``), so the factory reads its pin."""
        call, _ = await _fire(
            monkeypatch,
            owns_file=False,
            agent_fields={"model": "bot-model", "reasoning_effort": "low"},
        )

        assert call.kwargs["crew_agent"] == "alpha"
        assert call.kwargs["model"] is None
        assert "reasoning_effort_override" not in call.kwargs
