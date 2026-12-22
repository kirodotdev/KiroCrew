"""A KAS session whose start stated background jobs on is told how to use them.

Two places of ``config/prompt.md`` change for it: the rule that a process ends with the
runtime, and the ``wait`` advice to watch a background build by its pid. A prompt that
holds no such rule (a conductor's, a custom agent's) gets it at its end. A chat and a
run that reads its own jobs (a cron run, a ``spawn_run`` sub-agent) get the same rule
with their own ending. The contract reads what the session start stated
(``kas_background_jobs.kas_jobs_on``), so the whole gate applies:
``agent_started_turns``, a kind of chat jobs are for or an admitted run, the kiro-cli
floor and the engine's ``initialize`` answer. Every other session (another backend, a
cron run or sub-agent that was not admitted, a messaging channel, an engine without
jobs, a session not started yet) keeps the shipped contract byte for byte. A worker and
a conductor with jobs on: ``test_kas_background_jobs_workers.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import agent_spec, sections
from kiro_crew.worker_guidance import WORKER_AGENT

_PROMPT = (Path(jobs.__file__).parents[1] / "config" / "prompt.md").read_text(encoding="utf-8")
_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}


@pytest.fixture(autouse=True)
def _off_windows(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """These cases pin the POSIX rule on every host. Native Windows swaps the same
    rule for its own, which ``test_windows_command_cron_text.py`` covers."""
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def setting(monkeypatch):
    """Set ``agent.agent_started_turns`` as the session start reads it."""

    def _set(started_turns: bool) -> None:
        monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: started_turns)

    return _set


def _start(key: str, agent: str = "kirocrew", *, caps=_CAPS, floor: bool = True) -> bool:
    """One KAS session start for *key*, through the gate the runtime calls."""
    runtime = SimpleNamespace(
        _agent_capabilities=caps, _harness=SimpleNamespace(jobs_floor_met=floor)
    )
    return asyncio.run(jobs.kas_jobs_on(runtime, key, agent))


def _start_run(monkeypatch: pytest.MonkeyPatch, key: str, agent: str = "kirocrew") -> bool:
    """One KAS session start for a run that reads its own jobs, as the run makes it."""
    monkeypatch.setattr(bt.STORE, "watched", lambda: True)
    background_settle.admit(key)
    try:
        return _start(key, agent)
    finally:
        background_settle.release(key)


def _render(label: str | None, agent: str, key: str, prompt: str = _PROMPT) -> str:
    return agent_spec._render_contract(
        agent,
        prompt,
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
    new = sections.JOBS_RUNTIME_PROCESS_RULE in text and sections.JOBS_WAIT_TOOL_TEXT in text
    old = sections.RUNTIME_PROCESS_RULE in text or sections.WAIT_TOOL_TEXT in text
    assert new is not old
    return new


def test_the_shipped_prompt_holds_each_replaced_text_once():
    assert _PROMPT.count(sections.RUNTIME_PROCESS_RULE + "\n") == 1
    assert _PROMPT.count(sections.WAIT_TOOL_TEXT) == 1


def test_agent_started_turns_off_renders_todays_contract_byte_for_byte(setting):
    setting(False)
    assert _start("dashboard:chat-1") is False
    assert _render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1") == _today(
        "kirocrew", "dashboard:chat-1"
    )


def test_a_session_started_with_jobs_gets_the_job_text(setting):
    setting(True)
    assert _start("dashboard:chat-1") is True
    before = _today("kirocrew", "dashboard:chat-1")
    after = _render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1")
    assert _has_job_text(after) and not _has_job_text(before)
    # Nothing else moves.
    assert after == before.replace(
        sections.RUNTIME_PROCESS_RULE, sections.JOBS_RUNTIME_PROCESS_RULE
    ).replace(sections.WAIT_TOOL_TEXT, sections.JOBS_WAIT_TOOL_TEXT)


@pytest.mark.parametrize(
    ("caps", "floor"),
    [({}, True), ({"_meta": {"kiro": {"extensionMethods": [bt.METHOD_JOB_CANCEL]}}}, True)]
    + [(_CAPS, False)],
)
def test_an_engine_without_jobs_keeps_todays_contract(setting, caps, floor):
    """The engine lists no job methods or the kiro-cli is below the floor."""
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


@pytest.fixture
def auto_background(monkeypatch):
    """Set the person's Auto background switch as the session start reads it."""

    def _set(on: bool) -> None:
        monkeypatch.setattr(jobs, "auto_background_on", lambda key, cfg=None: on)

    return _set


@pytest.mark.parametrize("agent", ["kirocrew", WORKER_AGENT])
def test_with_auto_background_off_the_contract_stays_as_shipped(setting, auto_background, agent):
    """There KAS's shell tool takes no ``start_in_background``: only the person starts a
    job, by moving a call, so the text that tells the agent to start one is not for it."""
    setting(True)
    auto_background(False)
    key = "dashboard:chat-1"
    assert _start(key, agent) is True
    assert bt.session_jobs_record(key) == bt.MOVED_JOBS
    assert jobs.moves_long_calls(key) is False
    assert _render(PROVIDER_LABEL_KAS, agent, key) == _today(agent, key)


def test_the_next_start_with_auto_background_on_gets_the_job_text(setting, auto_background):
    setting(True)
    auto_background(False)
    _start("dashboard:chat-1")
    auto_background(True)
    assert _start("dashboard:chat-1") is True
    assert jobs.moves_long_calls("dashboard:chat-1") is True
    assert _has_job_text(_render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1"))


_BOTH_RULES = [sections.JOBS_RUNTIME_PROCESS_RULE, sections.JOBS_RUN_PROCESS_RULE]


@pytest.mark.parametrize("rule", _BOTH_RULES, ids=["chat", "run"])
def test_the_rule_tells_the_agent_to_start_long_work_as_a_job_and_go_on(rule):
    assert "`start_in_background: true`" in rule
    # KAS's own text says to run builds and tests without the flag.
    assert "although the shell tool's own text keeps that flag for servers" in rule
    assert "go on in this turn" in rule
    assert "each as its own job" in rule
    # KAS hands a running turn the notice between two tool calls.
    assert "between two tool calls of this turn" in rule and "as a new turn" in rule
    assert "Never `sleep`, `wait`, loop `tail` or call `job_list`" in rule
    # A check that reads only a pass would loop for good on a failed CI, and KAS checks
    # in on a job that prints nothing for 5 minutes.
    assert (
        "start one job with `start_in_background: true` that runs `until <check>; do echo "
        "pending; sleep 30; done`, where the check succeeds on any final state, failed included"
    ) in rule
    # The turn that waits for a result ends: a `wait` would hold it.
    assert "When nothing is left to do without a result, end the turn at once" in rule
    assert "instead of calling `wait`" in rule


@pytest.mark.parametrize(
    "rule",
    [*_BOTH_RULES, sections.JOBS_CONDUCTOR_PROCESS_RULE],
    ids=["chat", "run", "conductor"],
)
def test_the_rule_says_what_still_holds(rule):
    # Next to the flag it replaces, not after the rest of the rule: there models still
    # started a check with `&`, heard nothing of its end and polled for it.
    flag = rule.index("keeps that flag for servers. ")
    assert rule[flag:].startswith(
        "keeps that flag for servers. Never start it with `&`, `nohup`, `setsid` or `disown`: "
        "that is no job, so nothing tells you when it ends, and it dies with your runtime. "
    )
    assert rule.count("`disown`") == 1
    assert "A gateway restart ends a job as `outcome_unknown`" in rule
    # A gateway restart stops cron jobs too, so nothing in Kiro Crew is offered as
    # surviving one.
    assert "`cron_add`" not in rule
    assert "survive one belongs outside Kiro Crew" in rule


def test_a_chat_tells_its_person_and_a_run_writes_one_result():
    chat, run = _BOTH_RULES
    assert "you will report it then" in chat and "; or use a monitor." in chat
    # A job draws no output in the chat, so the person is told that one started.
    assert "When you start a job, say so in one line" in chat and "say so in one line" not in run
    # Every turn's text is joined into the run's result, and no monitor outlives a run.
    assert "joined into" in run and "the full report once" in run
    assert "monitor" not in run and "you will report" not in run
    # A check-in on a silent job opens a turn while it still runs.
    assert "can also start while a job still runs" in run and "end that one without text" in run
    assert "time limit stops" in run


def test_the_wait_text_sends_no_agent_to_wait_for_its_own_work_or_ci():
    text = sections.JOBS_WAIT_TOOL_TEXT
    assert "`until_pid`" not in text and "external system" not in text
    assert "only when nothing can notify you and nothing else is left to do" in text
    assert "commands, CI and reviews run in the background" in text


def test_no_jobs_text_says_a_result_waits_for_the_turns_end():
    texts = [*_BOTH_RULES, sections.JOBS_WAIT_TOOL_TEXT]
    texts += [sections.JOBS_WORKER_RULE, sections.JOBS_CONDUCTOR_RULE]
    assert not [t for t in texts if "only after this one ends" in t or "holds this turn" in t]


@pytest.mark.parametrize("key", ["cron:nightly", "cron:nightly:run-7", "subagent:abc"])
def test_a_run_that_reads_its_own_jobs_gets_the_run_text(setting, monkeypatch, key):
    setting(True)
    assert _start_run(monkeypatch, key) is True
    before = _today("kirocrew", key)
    assert _render(PROVIDER_LABEL_KAS, "kirocrew", key) == before.replace(
        sections.RUNTIME_PROCESS_RULE, sections.JOBS_RUN_PROCESS_RULE
    ).replace(sections.WAIT_TOOL_TEXT, sections.JOBS_WAIT_TOOL_TEXT)
    # Another backend's session under the same key never reads it.
    assert _render("claude", "kirocrew", key) == before


@pytest.mark.parametrize("prompt", ["You are a reviewer.", ""])
@pytest.mark.parametrize("run", [False, True])
def test_a_prompt_without_the_rule_gets_it_at_its_end(setting, monkeypatch, prompt, run):
    """A custom agent's prompt, or none: a job behaves the same whoever started it."""
    setting(True)
    key = "subagent:abc" if run else "dashboard:chat-1"
    assert (_start_run(monkeypatch, key, "reviewer") if run else _start(key, "reviewer")) is True
    rule = (_BOTH_RULES[1] if run else _BOTH_RULES[0]).removeprefix("- ")
    after = _render(PROVIDER_LABEL_KAS, "reviewer", key, prompt)
    assert after == (f"{prompt}\n\n{rule}" if prompt else rule)


def test_a_prompt_that_holds_the_rule_keeps_one_copy(setting):
    setting(True)
    _start("dashboard:chat-1")
    after = _render(PROVIDER_LABEL_KAS, "kirocrew", "dashboard:chat-1")
    assert after.count("**Run long commands in the background and keep working.**") == 1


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
def test_every_session_that_gets_no_jobs_keeps_the_shipped_contract(setting, agent, key):
    setting(True)
    assert _start(key, agent) is False
    assert _render(PROVIDER_LABEL_KAS, agent, key) == _today(agent, key)


def test_preview_on_a_bots_own_thread_states_jobs_and_says_how_they_behave(setting):
    setting(True)
    agent = "kirocrew-mate-conductor"
    assert _start("dashboard:member-ada", agent) is True
    assert _has_job_text(_render(PROVIDER_LABEL_KAS, agent, "dashboard:member-ada"))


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
@pytest.mark.parametrize("auto", [True, False])
async def test_the_contract_and_the_request_follow_one_read_of_auto_background(monkeypatch, auto):
    """A switch flipped while a session starts cannot leave the contract telling the agent
    to start jobs in a session whose shell tool takes none, or the other way round."""
    from test_kas_workflows_off_switch_wire import _frames, _settings

    import kiro_crew.acp.session_handle as sh
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    reads: list[str] = []

    def _flips(key, cfg=None):
        reads.append(key)
        return auto if len(reads) % 2 else not auto

    monkeypatch.setattr(jobs, "session_gets_jobs", lambda key, agent, caps: True)
    monkeypatch.setattr(jobs, "auto_background_on", _flips)
    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0, raising=False)
    new, load = await _frames(ACP_BACKEND_KAS, monkeypatch)
    stated = [_settings(params)["universalBackgroundTool"] for params in (new, load)]
    assert [s["autoMoveToBackground"] for s in stated] == [auto, not auto]
    assert reads == ["dashboard:chat-7"] * 2
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "dashboard:chat-7") is (not auto)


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


def test_a_reload_not_applied_puts_a_runs_record_back(setting, monkeypatch):
    """The put-back keeps which text the resident session runs under."""
    setting(True)
    _start_run(monkeypatch, "cron:nightly")
    before = bt.session_jobs_record("cron:nightly")
    # A run's session is not a chat of the person's: its tab offers no jobs panel.
    assert before == bt.RUN_JOBS and before is not True
    bt.record_session_jobs("cron:nightly", False)
    bt.restore_session_jobs("cron:nightly", before)
    assert bt.contract_jobs_on(PROVIDER_LABEL_KAS, "cron:nightly") == bt.RUN_JOBS
    bt.record_session_jobs("cron:nightly", "yes")  # type: ignore[arg-type]
    assert bt.session_jobs_record("cron:nightly") is False


def test_restoring_nothing_removes_the_record():
    bt.record_session_jobs("dashboard:x", True)
    bt.restore_session_jobs("dashboard:x", None)
    assert bt.session_jobs_record("dashboard:x") is None
    bt.restore_session_jobs("dashboard:x", False)
    assert bt.session_jobs_record("dashboard:x") is False


@pytest.mark.asyncio
async def test_a_pool_claim_clears_an_earlier_sessions_record(monkeypatch, setting):
    """A pooled session started for no key and stated jobs off, so the key's earlier
    jobs text goes."""
    from unittest.mock import AsyncMock, MagicMock

    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.session import SessionManager

    setting(False)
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


@pytest.mark.parametrize("on", [True, False])
def test_the_builder_and_the_kas_wire_prompt_agree(setting, tmp_path, monkeypatch, on):
    """The context block and the live render KAS's wire spec takes say the same."""
    setting(on)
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
    assert _has_job_text(block) is on
    assert _has_job_text(live) is on


def test_a_compaction_after_a_load_follows_what_the_load_stated(setting, tmp_path, monkeypatch):
    """An idle chat resumed with jobs off since: the reinjected contract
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
