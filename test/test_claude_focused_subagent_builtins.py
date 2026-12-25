"""A claude sub-agent's session leaves out the built-ins it cannot use.

A run whose spawn named no registered agent is *focused*: it sends its task under
``_SYSTEM_PREFIX`` ("Do NOT create other agents", "Do NOT use the AskUserQuestion tool").
Claude Code still mounted ``Agent``, ``Workflow`` and ``AskUserQuestion`` on that
session, and each schema rode every request of it (5,494 B, 5,863 B and 4,639 B in the
audit capture). The session now names them in ``_meta.claudeCode.options.disallowedTools``.
A run on a *named* agent leaves out ``AskUserQuestion`` alone: its agent's own prompt may
ask for the other two. Nothing is lost: the prefix forbids what a focused run leaves out,
and no sub-agent's consumer accepts an elicitation, so every ``AskUserQuestion`` was
answered ``decline``.

Only the run's own start decides it (``subagent_run``), never the session key. Every other
session keeps every built-in: a ``subagent:<id>`` key also carries the dashboard turns of a
workflow result tab linked to it, which put a question to the person, and a cron tab or a
channel thread is a dashboard chat slot too (``linked_session_key``).

Pinned here: the start states ``"focused"`` exactly when the prompt carries the prefix and
``"named"`` otherwise, the prefix still forbids what the focused list leaves out, a
continuation re-derives the kind, the factory names it, the run's compaction restart keeps
it and every other successor drops it, the ``session/new`` and ``session/load`` envelopes
carry the list only on such a session, the list keeps every other built-in, an adapter
below the options floor still starts the session, a sub-agent run never opts in to an
elicitation, and a run's session ends with the run. So no dashboard turn runs on a run's
session. A claude sub-agent never takes a shared chat runtime, so the kind needs no carrier
there.

The adapter honours the list on the wire: ``focused-subagent-tools-live.jsonl`` under
``test/fixtures/acp_frames/claude/`` is a live claude-agent-acp 0.115.0 session over
Claude Code 2.1.357 started with this envelope. Neither its init message nor any of its
model requests offers a listed built-in, a control session with the same envelope minus
the list offers each of them, and every other built-in of the control stays.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest import mock

import pytest
import test_acp_session_mcp_client_seam as client_seam
import test_claude_auto_memory_envelope as memory_envelope
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _write_spec

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_claude_session import _CLAUDE_SUBAGENT_WITHHELD
from kiro_crew.acp.harness_tool_names import CLAUDE_TOOL_IDS_BY_KIRO_TOOL
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

# The runs below build ``SubagentManager``s, each holding ``tasks.db`` open until closed.
pytestmark = pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")

#: The list a focused sub-agent's envelope carries.
_WITHHELD = ["Agent", "AskUserQuestion", "Task", "Workflow"]
_FOCUSED_WITHHELD = _CLAUDE_SUBAGENT_WITHHELD["focused"]


def _client(tmp_path, **kw) -> AcpClient:
    return AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, **kw)


def _options(client: AcpClient) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]


# -- The envelope ---------------------------------------------------------------


def test_a_focused_subagent_session_withholds_the_prefixed_built_ins(tmp_path):
    client = _client(tmp_path, session_key="subagent:s1", subagent_run="focused")
    assert _options(client)["disallowedTools"] == _WITHHELD


def test_a_named_agents_run_withholds_only_the_question_nobody_can_answer(tmp_path):
    """No prefix forbids it ``Agent`` or ``Workflow``, which its own prompt may ask for.
    ``AskUserQuestion`` is answered ``decline`` in every run
    (``test_a_subagent_run_never_opts_in_to_an_elicitation``)."""
    client = _client(tmp_path, session_key="subagent:s1", subagent_run="named")
    assert _options(client)["disallowedTools"] == ["AskUserQuestion"]


@pytest.mark.parametrize(
    "key",
    ["subagent:s1", "chat-1-1785445181", "cron:nightly", "slack:C1:171.1", "subagent_s1", None],
)
def test_any_other_session_withholds_nothing(tmp_path, key):
    """A person's turn on a sub-agent's key, a chat, a cron run, a channel session (each can
    be a dashboard tab's) and a session with no key keep every built-in. The key alone
    decides nothing."""
    assert "disallowedTools" not in _options(_client(tmp_path, session_key=key))


def test_a_workflow_result_tab_on_a_subagent_key_keeps_every_built_in(tmp_path):
    """A ``subagent:`` key carries a person's turns too. A workflow a sub-agent started
    opens its result in a ``workflow-<run_id>`` tab linked to the sub-agent's key, and that
    tab's chat turns run on the key and accept an elicitation. The session such a turn
    starts passes no flag, so it keeps ``AskUserQuestion`` and the rest."""
    from test_workflows_inject import _FakeState

    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.workflow_inject import inject_workflow_result

    state = _FakeState({})
    snapshot = {
        "name": "wf",
        "run_id": "wf_1",
        "status": "finished",
        "session_key": "subagent:s1",
        "result": {"ok": True},
    }
    assert inject_workflow_result(state, "wf_1", snapshot) is True
    key = effective_session_key(state.get_slot("workflow-wf_1"))
    assert key == "subagent:s1"

    started = memory_envelope._claude_factory(tmp_path)(key, cwd=str(tmp_path))
    assert started._client._subagent_run == ""
    assert "disallowedTools" not in _options(started._client)


def test_a_zero_tool_or_side_chat_session_carries_no_list(tmp_path):
    """Neither mounts these built-ins, so the list would only lengthen the envelope."""
    zero = _client(tmp_path, session_key="subagent:s1", subagent_run="focused")
    zero._spec_zero_tools = True
    side = _client(tmp_path, session_key="subagent:s2", subagent_run="named", side_read_only=True)
    side._claude_side_read_denies = ("Read(//etc/shadow)",)
    assert "disallowedTools" not in _options(zero)
    assert "disallowedTools" not in _options(side)


def test_the_withheld_builtins_are_the_ones_the_brief_forbids():
    """The list's warrant is the prefix. Deleting either sentence fails here, and the list
    must then be decided again: a run told nothing could have a use for the tools."""
    from kiro_crew.subagent import _SYSTEM_PREFIX

    assert "Do NOT create other agents unless the task tells you to." in _SYSTEM_PREFIX
    assert "Do NOT use the AskUserQuestion tool" in _SYSTEM_PREFIX


def test_the_list_keeps_every_other_built_in():
    """The tools a focused sub-agent's task may still use stay mounted. ``ScheduleWakeup``,
    ``ListAgents`` and ``SendMessage`` stay too: ``ListAgents`` and ``SendMessage`` reach
    other local Claude sessions as well as this one's children, and the client reads a turn
    a wakeup starts while the run's process lives."""
    assert set(_FOCUSED_WITHHELD) == set(_WITHHELD)
    assert set(CLAUDE_TOOL_IDS_BY_KIRO_TOOL["use_subagent"]) <= set(_FOCUSED_WITHHELD)
    kept = {
        "Bash",
        "Read",
        "Edit",
        "Write",
        "Grep",
        "Glob",
        "Skill",
        "ToolSearch",
        "ReportFindings",
        "ScheduleWakeup",
        "ListAgents",
        "SendMessage",
        "CronCreate",
        "TodoWrite",
        "WebFetch",
        "WebSearch",
    }
    assert kept.isdisjoint(_FOCUSED_WITHHELD)


def test_the_list_costs_the_envelope_a_few_bytes():
    """Budget: the list is all the envelope gains; the three schemas it removes from every
    request of the session measured 15,996 B on Claude Code 2.1.357 (the audit capture)."""
    added = len(json.dumps({"disallowedTools": _WITHHELD}, separators=(",", ":")))
    assert added <= 72


def test_the_list_composes_with_a_named_agents_built_ins(tmp_path):
    """A worker whose file narrows ``tools`` keeps that narrowing beside the list."""
    client = _client(tmp_path, session_key="subagent:s1", subagent_run="focused")
    client._claude_worker_builtin_tools = ("Read", "Grep")
    options = _options(client)
    assert options["tools"] == ["Read", "Grep"]
    assert options["disallowedTools"] == _WITHHELD


def test_the_factory_names_the_kind(tmp_path):
    """Swallowed by the factory's catch-all, the session would mount them again."""
    factory = memory_envelope._claude_factory(tmp_path)
    focused = factory("subagent:s1", cwd=str(tmp_path), subagent_run="focused")
    named = factory("subagent:s2", cwd=str(tmp_path), subagent_run="named")
    plain = factory("subagent:s3", cwd=str(tmp_path))
    assert _options(focused._client)["disallowedTools"] == _WITHHELD
    assert _options(named._client)["disallowedTools"] == ["AskUserQuestion"]
    assert plain._client._subagent_run == ""
    assert "disallowedTools" not in _options(plain._client)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["new", "load"])
async def test_the_start_request_carries_the_list(tmp_path, agents_dir, monkeypatch, path):
    """What goes on the wire for ``session/new``, and for the ``session/load`` that
    restores the session, is the envelope built above."""
    _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
    client = _client(tmp_path, agent="kirocrew", session_key="subagent:s1", subagent_run="focused")
    client._write_claude_local_settings()
    if path == "load":
        client._resume_session_id = "s-old"
    sent, killed = client_seam.TestClientSeam._adapter_transport(
        client, monkeypatch, started_mode="default"
    )

    await client._initialize_session()

    assert killed == []
    assert client._session_id == ("s-old" if path == "load" else "s-new")
    options = dict(sent)[f"session/{path}"]["_meta"]["claudeCode"]["options"]
    assert options["disallowedTools"] == _WITHHELD


@pytest.mark.asyncio
async def test_below_the_options_floor_a_focused_subagent_still_starts(
    tmp_path, agents_dir, monkeypatch
):
    """No new refusal: the flag adds no need of the session options, so an adapter too old
    to honour them still starts the session. It ignores the list and keeps the four
    built-ins mounted, which costs bytes and widens nothing."""
    _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
    client = _client(tmp_path, agent="kirocrew", session_key="subagent:s1", subagent_run="focused")
    client._write_claude_local_settings()
    plain = _client(tmp_path, agent="kirocrew", session_key="subagent:s2")
    assert client._claude_session_needs_options() is plain._claude_session_needs_options()
    assert client._claude_session_needs_options() is False
    client._refuse_claude_session_below_floor_before_spawn("0.83.0")
    sent, killed = client_seam.TestClientSeam._adapter_transport(
        client, monkeypatch, started_mode="default", version="0.83.0"
    )

    await client._initialize_session()

    assert killed == []
    assert client._session_id == "s-new"


# -- The live capture -------------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures" / "acp_frames" / "claude"
CAPTURE = FIXTURES / "focused-subagent-tools-live.jsonl"


def _capture() -> tuple[dict, list[dict]]:
    first, *rest = CAPTURE.read_text(encoding="utf-8").splitlines()
    return json.loads(first)["_meta"], [json.loads(line) for line in rest]


def _updates(frames: list[dict]) -> list[dict]:
    return [f["params"]["update"] for f in frames if f.get("method") == "session/update"]


def _tool_name(update: dict) -> str:
    return update["_meta"]["claudeCode"]["toolName"]


@pytest.mark.parametrize("offered", ["offered_tools", "request_tools"])
def test_the_live_session_was_offered_no_listed_built_in_and_every_other(offered):
    """``offered_tools`` is Claude Code's init list, which names the Agent tool ``Task``;
    ``request_tools`` is what the session's model requests carried, which name it
    ``Agent``. Each is held to the control session's, whose envelope lacks the list."""
    meta, _ = _capture()
    session, control = set(meta[offered]), set(meta[f"control_{offered}"])
    withheld = set(_FOCUSED_WITHHELD)
    # Each built-in the list names, under either name, was there to withhold.
    agent = set(CLAUDE_TOOL_IDS_BY_KIRO_TOOL["use_subagent"])
    for names in (agent, *({name} for name in withheld - agent)):
        assert names & control, f"the control was offered none of {sorted(names)}"
    assert not withheld & control & session
    assert session == control - withheld, "every other built-in of the control stays"


def test_the_live_list_is_the_one_crew_builds_for_a_focused_subagent(tmp_path):
    meta, _ = _capture()
    focused = _options(_client(tmp_path, session_key="subagent:s1", subagent_run="focused"))
    assert meta["options"]["disallowedTools"] == focused["disallowedTools"]


def test_the_live_session_ran_its_built_ins_and_loaded_no_listed_one():
    """The capture's turn: a ``ToolSearch`` naming every listed built-in loads none of
    them, ``Read`` runs unasked, and ``Bash`` (an ask rule of the envelope) asks first.
    No tool call of the session is a listed built-in."""
    meta, frames = _capture()
    updates = _updates(frames)
    calls = {u["toolCallId"]: _tool_name(u) for u in updates if u["sessionUpdate"] == "tool_call"}
    assert sorted(calls.values()) == ["Bash", "Read", "ToolSearch"]
    assert not set(calls.values()) & set(_FOCUSED_WITHHELD)
    (search,) = [
        u["_meta"]["claudeCode"]["toolResponse"]
        for u in updates
        if _tool_name(u) == "ToolSearch" and "toolResponse" in u["_meta"]["claudeCode"]
    ]
    assert set(search["query"].removeprefix("select:").split(",")) == set(_FOCUSED_WITHHELD)
    assert search["matches"] == []
    done = {u["toolCallId"] for u in updates if u.get("status") == "completed"}
    assert done == set(calls)
    asked = [
        f["params"]["toolCall"]["name"]
        for f in frames
        if f.get("method") == "session/request_permission"
    ]
    assert asked == ["Bash"] and "Bash" in meta["options"]["settings"]["permissions"]["ask"]
    assert frames[-1]["result"]["stopReason"] == "end_turn"


# -- The flag's source: the same test the prompt's prefix follows ----------------


def _run_kwargs(info) -> tuple[dict, str, mock.MagicMock]:
    """``(kwargs the run hands get_or_create, the prompt it sends, its session)`` for
    *info*. The session starts with ``accepts_elicitation`` off, as every provider does."""
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent
    from kiro_crew.subagent import SubagentManager

    sessions = mock.MagicMock()
    sessions.get_pid.return_value = None
    sessions.get_approval_policy.return_value = ""
    sessions.get_agent.return_value = ""
    sessions.get_agent_selection.return_value = ("template", "")
    sessions.parent_work_scratch_dir.return_value = None
    ctx_builder = mock.MagicMock()
    ctx_builder.build_message.side_effect = lambda message, *_a, **_kw: (message, None)
    ctx_builder.hooks.auto_approve_subagent_tools = False
    client = mock.MagicMock()
    client.accepts_elicitation = False
    captured: dict = {}
    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def _get_or_create(key, agent=None, approval_policy="", **kwargs):
        captured.update(kwargs)
        return client, True, False

    client.stream = _stream
    sessions.get_or_create = _get_or_create
    runner = SubagentManager(sessions=sessions, ctx_builder=ctx_builder)
    runner._log_spawned(info)
    cfg = KiroCrewConfig(agent=AgentConfig())
    with (
        mock.patch.object(runner, "_should_use_session_sharing", return_value=False),
        mock.patch("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda c: cfg)),
    ):
        asyncio.run(runner._run_inner(info, f"subagent:{info.id}"))
    return captured, "".join(sent), client


def _info(**kw):
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo

    return SubagentInfo(
        execution_context=execution_for_store(""),
        id=kw.pop("id", "sub1"),
        task="test",
        parent_session_key="parent-key",
        **kw,
    )


@pytest.mark.parametrize("agent, kind", [("", "focused"), ("reviewer", "named")])
def test_a_run_states_its_kind_to_its_session(agent, kind):
    """By the test its prompt's prefix follows, so the two cannot disagree."""
    from kiro_crew.subagent import _SYSTEM_PREFIX

    kwargs, prompt, _ = _run_kwargs(_info(agent=agent))
    assert kwargs.get("subagent_run") == kind
    assert (_SYSTEM_PREFIX in prompt) is (kind == "focused")


@pytest.mark.parametrize("agent", ["", "reviewer"], ids=["unnamed", "named"])
def test_a_subagent_run_never_opts_in_to_an_elicitation(agent):
    """The decline the list relies on, pinned on the run itself: nothing a sub-agent's run
    does turns ``accepts_elicitation`` on for its session, so a question the session asks
    is answered ``decline`` and reaches no person."""
    _, _, session = _run_kwargs(_info(agent=agent))
    assert session.accepts_elicitation is False


@pytest.mark.parametrize("agent", ["", "reviewer"], ids=["unnamed", "named"])
def test_a_continued_run_keeps_the_kind_its_first_run_had(monkeypatch, agent):
    """A follow-up queued on a run continues it under the run's own agent
    (``continuation`` passes ``agent=info.agent``), and the kind is derived from that
    again, by the test its prompt's prefix follows."""
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    sessions = mock.MagicMock()
    sessions.get_approval_policy.return_value = "auto"
    mgr = SubagentManager(sessions=sessions, ctx_builder=mock.MagicMock())
    mgr._agents["conv1"] = SubagentInfo(id="conv1", task="t", agent=agent)
    monkeypatch.setattr(mgr, "_conversation_busy", lambda _k: None)
    monkeypatch.setattr(mgr._sessions, "resumable_sid", lambda _k: "sid-1")
    monkeypatch.setattr(mgr, "_promote_conversation", lambda *_a: None)
    spawned: dict = {}
    monkeypatch.setattr(mgr, "spawn", lambda *_a, **kw: spawned.update(kw))
    mgr.continue_conversation("conv1", "follow up", agent=mgr._agents["conv1"].agent)
    assert spawned["agent"] == agent and spawned["conversation_key"] == "subagent:conv1"

    # The run the follow-up starts, from those kwargs. Its resume of the conversation
    # (``conversation_key``) reads records this test does not write, and reads no kind.
    kwargs, _, _ = _run_kwargs(_info(id="conv2", agent=spawned["agent"], keep=spawned["keep"]))
    assert kwargs.get("subagent_run") == ("named" if agent else "focused")


@pytest.mark.asyncio
async def test_a_kept_runs_session_ends_with_its_run():
    """A later claim takes a live session as it is, so a run's must not outlive the run: the
    run holds its session's lease until its teardown, which resets the session even when
    the run is kept. The next claim on the key, a result tab's turn among them, starts its
    own session, and that start states no kind. Should a kept run's session outlive the
    run, this fails and the list is decided again."""
    from subagent_continuable_helpers import _mock_sessions
    from subagent_force_stop_audit_helpers import _mock_ctx_builder
    from subagent_stop_reason_helpers import _single_turn

    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.subagent import SubagentManager

    sessions = _mock_sessions()
    sessions._sessions = {}
    sessions.tearing_down = mock.MagicMock(return_value=[])
    stream, _calls = _single_turn(STOP_REASON_END_TURN, chunks=("done",))
    sessions.get_or_create.return_value[0].stream = mock.MagicMock(side_effect=stream)
    order: list[tuple[str, str]] = []
    sessions.release.side_effect = lambda key, **_kw: order.append(("release", key))

    async def _reset(key, **_kw):
        order.append(("reset", key))

    sessions.reset.side_effect = _reset
    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=_mock_ctx_builder(),
        on_done=mock.AsyncMock(),
        on_event=mock.AsyncMock(),
        is_yolo=lambda: True,
    )
    with (
        mock.patch("kiro_crew.subagent.Stats"),
        mock.patch("kiro_crew.subagent.sel"),
        mock.patch("kiro_crew.subagent.mark_delivered"),
    ):
        info = manager.spawn("answer", keep=True)
        assert info is not None and not info.error
        await await_until(manager._tasks[info.id], what="the run finishing")

    key = f"subagent:{info.id}"
    assert sessions.get_or_create.await_args.kwargs.get("subagent_run") == "focused"
    assert order == [("release", key), ("reset", key)]


KEY = "subagent:s1"


def _managed_sessions():
    """A real ``SessionManager`` over doubled providers, and each start's factory kwargs."""
    from kiro_crew.session import SessionManager

    starts: list[dict] = []

    def _provider(*_a, **kw):
        starts.append(kw)
        p = mock.MagicMock()
        p.start = mock.AsyncMock()
        p.shutdown = mock.AsyncMock()
        p.cancel = mock.AsyncMock(return_value="timeout")  # a cancel nothing acknowledges
        p.is_process_alive = mock.MagicMock(return_value=True)
        p.exit_code = None
        p.cwd = p.owning_app = ""
        p.sandbox_mode = "off"
        return p

    cfg = mock.MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = "kirocrew"
    cfg.session.pool_ttl_secs = 1800
    cfg.session.timeout_secs = 3600
    cfg.agent.default_agent = ""
    cfg.agent.model = "auto"
    cfg.agent.sandbox = "off"
    cfg.agent.soft_stop_budget_secs = 0.01
    with mock.patch("kiro_crew.session.default_project_dir", return_value=""):
        return SessionManager(cfg, provider_factory=mock.MagicMock(side_effect=_provider)), starts


async def _run_starts(mgr, kind="focused"):
    """The run's own start: it holds the lease from here to its teardown."""
    await mgr.get_or_create(KEY, agent="kirocrew", subagent_run=kind)
    return mgr._sessions[KEY]


async def _a_person_writes(mgr):
    """A chat turn in a tab linked to the run's key: a plain claim, which states no kind."""
    await mgr.get_or_create(KEY, agent="kirocrew")
    return mgr._sessions[KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [True, False], ids=["second-press", "unanswered-cancel"])
async def test_a_persons_turn_after_a_hard_stop_has_every_built_in(force):
    """The hard Stop starts the successor before the person writes, and their turn takes a
    live session as it is. So that start must not carry the stopped run's kind."""
    mgr, starts = _managed_sessions()
    try:
        run_session = await _run_starts(mgr)
        assert await mgr.stop_turn(KEY, force=force) == "hard"
        await async_wait_until(lambda: mgr._sessions.get(KEY) not in (None, run_session))
        assert (await _a_person_writes(mgr)).subagent_run == ""
    finally:
        await mgr.close_all()
    assert [start.get("subagent_run") for start in starts] == ["focused", None]


@pytest.mark.asyncio
async def test_a_persons_turn_after_a_tightened_sandbox_has_every_built_in():
    """A claim that waited on the run's lease ends its session when ``agent.sandbox`` is
    now stricter, and keeps that session's identity. The kind is the run's, not the key's."""
    mgr, starts = _managed_sessions()
    try:
        run_session = await _run_starts(mgr)
        waiting = asyncio.create_task(_a_person_writes(mgr))
        await until_parked(run_session.semaphore)
        mgr._cfg.agent.sandbox = "strict"
        mgr.release(KEY)
        served = await await_until(waiting, what="the person's claim")
        assert served is not run_session and served.agent == "kirocrew"
        assert served.subagent_run == ""
    finally:
        await mgr.close_all()
    assert [start.get("subagent_run") for start in starts] == ["focused", None]


@pytest.mark.asyncio
async def test_a_message_queued_behind_the_run_is_answered_with_every_built_in():
    """A reset that finds a queued message starts the successor that answers it."""
    mgr, starts = _managed_sessions()
    try:
        run_session = await _run_starts(mgr)
        assert mgr.enqueue(KEY, "m1", "a person's follow-up")
        assert await mgr.reset(KEY)
        await async_wait_until(lambda: mgr._sessions.get(KEY) not in (None, run_session))
        assert mgr._sessions[KEY].subagent_run == ""
    finally:
        await mgr.close_all()
    assert [start.get("subagent_run") for start in starts] == ["focused", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["focused", "named", ""], ids=["focused", "named", "plain"])
async def test_the_runs_compaction_restart_keeps_the_kind(kind):
    """The same run goes on in the restarted session. A session started without a kind
    gets none from it."""
    mgr, starts = _managed_sessions()
    try:
        session = await (_run_starts(mgr, kind) if kind else _a_person_writes(mgr))
        assert await mgr._compaction._restart_held(KEY, session, 85.0) == "recycled"
        assert mgr._sessions[KEY] is not session
        assert mgr._sessions[KEY].subagent_run == kind
    finally:
        await mgr.close_all()
    assert [start.get("subagent_run") for start in starts] == [kind or None, kind or None]


def test_a_claude_subagent_never_takes_a_shared_runtime():
    """Absence: no claude start on a shared runtime can state a kind, so none needs to.
    A claude sub-agent is not in the sub-agent session-sharing set, and its key is refused
    a chat runtime by origin."""
    from kiro_crew.acp.chat_runtime_sharing import chat_sharing_ineligible_reason
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SESSION_SHARING

    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_SESSION_SHARING
    reason = chat_sharing_ineligible_reason(
        session_key="subagent:s1",
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_CLAUDE,
        member_context=False,
        harness_enabled=True,
    )
    assert reason == "origin_not_dashboard"
