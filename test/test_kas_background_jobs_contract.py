"""A KAS chat whose session start stated background jobs on is told how its jobs behave.

Two places of ``config/prompt.md`` change for that chat: the rule that a process ends
with the runtime, and the ``wait`` advice to watch a background build by its pid. The
contract reads what the session start stated (``kas_background_jobs.kas_jobs_on``), so
the whole gate applies: the ``kas_background_jobs`` preview, ``agent_started_turns``,
a kind of chat jobs are for, the kiro-cli floor and the engine's ``initialize`` answer.
Every other chat (preview off, another backend, a cron run, a sub-agent, a messaging
channel, a Bot, an engine without jobs, a session not started yet) keeps today's
contract byte for byte. A worker and a conductor with jobs on:
``test_kas_background_jobs_workers.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import agent_spec, sections

_PROMPT = (Path(jobs.__file__).parents[1] / "config" / "prompt.md").read_text(encoding="utf-8")
_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}


@pytest.fixture(autouse=True)
def _off_windows(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases pin the POSIX rule on every host. Native Windows swaps the same
    rule for its own, which ``test_windows_command_cron_text.py`` covers."""
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def setting(monkeypatch):
    """Set the preview and ``agent.agent_started_turns`` as the session start reads them."""

    def _set(preview: bool, started_turns: bool = True) -> None:
        monkeypatch.setattr(jobs, "preview_on", lambda cfg=None: preview)
        monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: started_turns)

    return _set


def _start(key: str, agent: str = "kirocrew", *, caps=_CAPS, floor: bool = True) -> bool:
    """One KAS session start for *key*, through the gate the runtime calls."""
    runtime = SimpleNamespace(
        _agent_capabilities=caps, _harness=SimpleNamespace(jobs_floor_met=floor)
    )
    return asyncio.run(jobs.kas_jobs_on(runtime, key, agent))


def _render(label: str | None, agent: str, key: str) -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        key,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
        background_jobs=lambda: agent_spec._live_background_jobs(label, key),
    )


def _today(agent: str, key: str) -> str:
    return agent_spec._render_contract(
        agent,
        _PROMPT,
        key,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
    )


def _has_job_text(text: str) -> bool:
    new = sections.JOBS_RUNTIME_PROCESS_RULE in text and sections.JOBS_WAIT_SENTENCE in text
    old = sections.RUNTIME_PROCESS_RULE in text or sections.WAIT_UNTIL_PID_SENTENCE in text
    assert new is not old
    return new


def test_the_shipped_prompt_holds_each_replaced_text_once():
    assert _PROMPT.count(sections.RUNTIME_PROCESS_RULE + "\n") == 1
    assert _PROMPT.count(sections.WAIT_UNTIL_PID_SENTENCE) == 1


def test_preview_off_renders_todays_contract_byte_for_byte(setting):
    setting(False)
    assert _start("dashboard:chat-1") is False
    assert _render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1") == _today(
        "kirocrew", "dashboard:chat-1"
    )


def test_agent_started_turns_off_renders_todays_contract(setting):
    setting(True, started_turns=False)
    assert _start("dashboard:chat-1") is False
    assert not _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1"))


def test_a_session_started_with_jobs_gets_the_job_text(setting):
    setting(True)
    assert _start("dashboard:chat-1") is True
    before = _today("kirocrew", "dashboard:chat-1")
    after = _render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1")
    assert _has_job_text(after) and not _has_job_text(before)
    # Nothing else moves.
    assert after == before.replace(
        sections.RUNTIME_PROCESS_RULE, sections.JOBS_RUNTIME_PROCESS_RULE
    ).replace(sections.WAIT_UNTIL_PID_SENTENCE, sections.JOBS_WAIT_SENTENCE)


@pytest.mark.parametrize(
    ("caps", "floor"),
    [({}, True), ({"_meta": {"kiro": {"extensionMethods": [bt.METHOD_JOB_CANCEL]}}}, True)]
    + [(_CAPS, False)],
)
def test_an_engine_without_jobs_keeps_todays_contract(setting, caps, floor):
    """Preview on, but the engine lists no job methods or the kiro-cli is below the floor."""
    setting(True)
    assert _start("dashboard:chat-1", caps=caps, floor=floor) is False
    assert not _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1"))


def test_a_session_not_started_yet_keeps_todays_contract(setting):
    setting(True)
    assert not _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-new"))


def test_a_later_start_with_jobs_off_takes_the_text_away(setting):
    setting(True)
    assert _start("dashboard:chat-1") is True
    setting(False)
    assert _start("dashboard:chat-1") is False
    assert not _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1"))


def test_the_job_text_says_what_still_holds():
    rule = sections.JOBS_RUNTIME_PROCESS_RULE
    assert "`nohup`, `&`, `setsid` or `disown`" in rule
    assert "not recycled" in rule
    assert "A gateway restart still ends it" in rule and "`outcome_unknown`" in rule
    # A gateway restart stops cron jobs too, so nothing in Kiro Crew is offered as
    # surviving one.
    assert "`cron_add`" not in rule
    assert "survive a gateway restart belongs outside Kiro Crew" in rule
    assert "`until_pid`" not in sections.JOBS_WAIT_SENTENCE
    assert "end your turn" in sections.JOBS_WAIT_SENTENCE


def test_the_job_text_says_what_to_do_with_a_command_known_to_be_slow():
    rule = sections.JOBS_RUNTIME_PROCESS_RULE
    # The wait is the shell tool's own, so the rule names no number that could drift from it.
    assert "the wait the shell tool's own description names" in rule
    assert "stops waiting for it" not in rule
    # A known-slow command goes to the background at once only where the tool offers it.
    assert "longer than that wait" in rule and "use that way at once" in rule
    assert "otherwise run it as a plain command" in rule
    # The person sees nothing while a call runs, so one line comes first.
    assert "write one line saying so" in rule


@pytest.mark.parametrize(
    ("agent", "key"),
    [
        ("kirocrew-mate-worker", "dashboard:member-ada"),
        ("kirocrew", "cron:nightly"),
        ("kirocrew", "subagent:abc"),
        ("kirocrew", "slack:C:T"),
        # A Bot still on a shared agent, and an app's turn for a Bot; the Bot's own
        # thread on its conductor gets jobs (below).
        ("kirocrew", "dashboard:member-ada"),
        ("kirocrew-mate-conductor", "dashboard:member-ada.memory-ada-g1.app-planner"),
    ],
)
def test_preview_on_every_chat_that_gets_no_jobs_keeps_todays_contract(setting, agent, key):
    setting(True)
    assert _start(key, agent) is False
    assert _render(PROVIDER_LABEL_KAS, agent, key) == _today(agent, key)


def test_preview_on_a_bots_own_thread_states_jobs_and_says_how_they_behave(setting):
    setting(True)
    agent = "kirocrew-mate-conductor"
    assert _start("dashboard:member-ada", agent) is True
    assert _has_job_text(_render(PROVIDER_LABEL_KAS, agent, "dashboard:member-ada"))


def test_preview_on_a_conductor_gets_the_job_text(setting, monkeypatch):
    import kiro_crew.crew_mode as crew_mode

    setting(True)
    monkeypatch.setattr(crew_mode, "conductor_agents", lambda: frozenset({"kirocrew-conductor"}))
    assert _start("dashboard:chat-2", "kirocrew-conductor") is True
    assert _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew-conductor", "dashboard:chat-2"))


@pytest.mark.parametrize("label", ["claude", "codex", "kiro", None])
def test_another_backend_keeps_todays_contract(setting, label):
    """Even under a key a KAS session once started with jobs on."""
    setting(True)
    assert _start("dashboard:chat-1") is True
    assert bt.contract_jobs_on(label, "dashboard:chat-1") is False
    assert _render(label, "kirocrew", "dashboard:chat-1") == _today("kirocrew", "dashboard:chat-1")


def test_the_record_is_bounded(monkeypatch):
    monkeypatch.setattr(bt, "_STARTED_WITH_JOBS_CAP", 2)
    for key in ("dashboard:a", "dashboard:b", "dashboard:c"):
        bt.record_session_jobs(key, True)
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:a") is False
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:c") is True
    bt.record_session_jobs("", True)
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "") is False


@pytest.mark.asyncio
async def test_a_start_and_a_load_state_jobs_before_the_agent_batch_is_built(monkeypatch):
    """The session head and the wire prompt are rendered with the agent batch, so the
    value they read must already be this start's (a gateway restart's first load)."""
    from test_kas_workflows_off_switch_wire import _frames

    import kiro_crew.acp.session_handle as sh
    from kiro_crew.acp import runtime_session_create, runtime_session_load
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    steps: list[str] = []

    async def _stated(runtime, key, agent):
        steps.append("jobs")
        bt.record_session_jobs(key, True)
        return True

    import kiro_crew.acp.harness as harness

    real_extras = harness.SessionExtras

    def _extras(**kwargs):
        # The helper's agent-batch fake builds one per start, so this is that moment.
        steps.append(f"agents:{bt.contract_jobs_on(PROVIDER_LABEL_KAS, 'dashboard:chat-7')}")
        return real_extras(**kwargs)

    for module in (runtime_session_create, runtime_session_load):
        monkeypatch.setattr(module, "kas_jobs_on", _stated)
    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0, raising=False)
    monkeypatch.setattr(harness, "SessionExtras", _extras)
    await _frames(ACP_BACKEND_KAS, monkeypatch)
    assert steps == ["jobs", "agents:True", "jobs", "agents:True"]


@pytest.mark.asyncio
async def test_a_skipped_load_keeps_the_resident_sessions_record(monkeypatch):
    """An MCP write that changes nothing skips the load, so the resident session, which
    still runs jobs, keeps its jobs text even though the preview was turned off since."""
    from test_kas_mcp_reinject_unchanged_set import _reinject, _session

    from kiro_crew.acp import runtime_session_load

    answers = iter([True, False])

    async def _stated(runtime, key, agent):
        on = next(answers)
        bt.record_session_jobs(key, on)
        return on

    monkeypatch.setattr(runtime_session_load, "kas_jobs_on", _stated)
    provider, sent, _batch = _session(monkeypatch)
    await _reinject(provider)  # applied: jobs on
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:abc") is True
    sent.clear()
    await _reinject(provider)  # skipped: the set is unchanged
    assert sent == []
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:abc") is True


@pytest.mark.asyncio
async def test_a_refused_reload_keeps_the_resident_sessions_record(monkeypatch):
    """A compose that fails before the close refuses the turn and keeps the session,
    which still runs jobs, so its jobs text stays."""
    from test_kas_mcp_reinject_unchanged_set import _reinject, _session

    from kiro_crew.acp import runtime_session_load
    from kiro_crew.acp.client import AcpError

    answers = iter([True, False])

    async def _stated(runtime, key, agent):
        on = next(answers)
        bt.record_session_jobs(key, on)
        return on

    monkeypatch.setattr(runtime_session_load, "kas_jobs_on", _stated)
    provider, _sent, _batch = _session(monkeypatch)
    await _reinject(provider)
    runtime = provider._runtime

    async def _fails(agent, **kwargs):
        raise RuntimeError("compose said no")

    monkeypatch.setattr(runtime, "_kas_custom_agents", _fails)
    provider.mark_mcp_config_changed()
    with pytest.raises(AcpError):
        await provider.apply_pending_mcp_reinjection()
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:abc") is True


def test_restoring_nothing_removes_the_record():
    bt.record_session_jobs("dashboard:x", True)
    bt.restore_session_jobs("dashboard:x", None)
    assert bt.session_jobs_record("dashboard:x") is None
    bt.restore_session_jobs("dashboard:x", False)
    assert bt.session_jobs_record("dashboard:x") is False


@pytest.mark.asyncio
async def test_a_pool_claim_clears_an_earlier_sessions_record(monkeypatch, setting):
    """A pooled session started for no key and stated jobs off, so the key's earlier
    jobs text goes (the preview was turned off since that session started)."""
    from unittest.mock import AsyncMock, MagicMock

    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.session import SessionManager

    setting(False)
    monkeypatch.setattr(bt, "preview_on", lambda cfg=None: False)
    bt.record_session_jobs("dashboard:chat-1", True)
    cfg = _cfg({}, pool_size=2)
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    factory = _recording_factory([])
    manager = SessionManager(cfg, provider_factory=factory)
    manager._drain_and_claim = AsyncMock(return_value=factory())
    manager._schedule_replenish = MagicMock()
    try:
        await manager.get_or_create("dashboard:chat-1")
    finally:
        await manager.close_all()
    assert manager._drain_and_claim.await_count == 1
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:chat-1") is False


def test_a_prompt_without_the_texts_is_unchanged():
    custom = "You are a custom agent.\n- `wait` — pause.\n"
    assert sections.names_background_jobs_rules(custom) is False
    assert sections.background_jobs_section(custom) == custom


def _builder(tmp_path, monkeypatch):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    shipped = Path(jobs.__file__).parents[1] / "config" / "prompt.md"
    # The SHIPPED contract, not a data-home override a host may carry.
    monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: shipped)
    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


@pytest.mark.parametrize("preview", [True, False])
def test_the_builder_and_the_kas_wire_prompt_agree(setting, tmp_path, monkeypatch, preview):
    """The context block and the live render KAS's wire spec takes say the same."""
    setting(preview)
    _start("dashboard:chat-1")
    builder = _builder(tmp_path, monkeypatch)
    block = builder._resolve_agent_prompt(
        "kirocrew",
        project=None,
        mode="",
        session_key="dashboard:chat-1",
        provider_type=PROVIDER_LABEL_KAS,
        private_owner=False,
        session_start=True,
    )
    live = agent_spec.render_live_contract(
        "kirocrew", _PROMPT, "dashboard:chat-1", PROVIDER_LABEL_KAS
    )
    assert _has_job_text(block) is preview
    assert _has_job_text(live) is preview


def test_a_compaction_after_a_load_follows_what_the_load_stated(setting, tmp_path, monkeypatch):
    """An idle chat resumed with the preview off since: the reinjected contract
    (``session_start=False``) follows the load, not the earlier start."""
    builder = _builder(tmp_path, monkeypatch)

    def block(start: bool) -> str:
        return builder._resolve_agent_prompt(
            "kirocrew",
            project=None,
            mode="",
            session_key="dashboard:chat-1",
            provider_type=PROVIDER_LABEL_KAS,
            private_owner=False,
            session_start=start,
        )

    setting(True)
    _start("dashboard:chat-1")
    assert _has_job_text(block(True))
    assert _has_job_text(block(False))
    setting(False)
    _start("dashboard:chat-1")  # the load
    assert not _has_job_text(block(False))
