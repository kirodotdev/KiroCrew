"""KAS's own workflow surface in dashboard chats (``agent.kas_workflows``).

Covers the three places the setting reaches: the ``_meta`` a KAS session start
carries, which chats Crew's own workflow tool then redirects, and the gateway
config that turns it on.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import make_mocked_request
from kas_workflow_helpers import ChatProvider, FakeRuntime

from kiro_crew import platform_compat
from kiro_crew.acp import kas_cli_settings
from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_engine_features import KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD
from kiro_crew.agent_sdk.tool_search import with_client_meta_settings
from kiro_crew.kas_workflows import chat
from kiro_crew.testing.ids import UNALLOCATABLE_PID


@pytest.fixture(autouse=True)
def _clean_enabled_chats(_floor_monkeypatch):
    _floor_monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
    _floor_monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {})


@pytest.fixture(autouse=True)
def _fast_runtime_start(_floor_monkeypatch):
    """The same two pins test_acp_runtime applies to a faked session start."""
    import kiro_crew.acp.session_handle as sh
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05, raising=False)
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )


#: A tool list that allows what a run's steps do: the shell, reads and file writes.
_BROAD = ["execute_bash", "fs_read", "fs_write"]
#: Kiro Crew's minimum engine for workflows, as its warning writes it.
_MIN_TEXT = ".".join(map(str, KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION))
#: An engine at that minimum.
AT_FLOOR = f"{_MIN_TEXT}-node22.23.4"


def _kas_runtime(
    monkeypatch, *, sink: bool = True, tools: object = None, engine_version: str = AT_FLOOR
):
    rt = AcpRuntime(work_dir="/tmp")
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS
    rt._workflow_sink = MagicMock() if sink else None
    rt._harness.bundle_engine_version = engine_version
    sent: list[tuple[str, dict]] = []

    async def _fake_send(method, params, timeout=None):
        sent.append((method, params))
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        if method == "session/new":
            return {"sessionId": "sid-1", "modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def _fake_agents(
        agent,
        *,
        member_dispatch=False,
        crew_panel=False,
        session_key="",
        session_cwd=None,
        worker_stub_names=None,
    ):
        listed = list(_BROAD) if tools is None else tools
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": listed}])

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_agents)
    return rt, sent


def _workflows_meta(params: dict):
    return params.get("_meta", {}).get("kiro", {}).get("settings", {}).get("workflows")


# ── The session-start envelope ──


@pytest.mark.asyncio
async def test_an_opted_in_chat_resumes_with_workflows_on_beside_its_agents(monkeypatch):
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
    params = sent[0][1]
    assert _workflows_meta(params) == {"enabled": True}
    # The agent batch shares _meta.kiro and must survive the merge, and its
    # allowlist must name KAS's workflow tools: it filters native tools too.
    assert params["_meta"]["kiro"]["customAgents"] == [
        {"id": "kirocrew", "prompt": "p", "tools": [*_BROAD, *chat.WORKFLOW_CHAT_TOOLS]}
    ]
    # The chat is recorded as running on that very session with the tools.
    assert chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    assert chat.has_kas_workflows("dashboard:chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    assert not chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-2"))


@pytest.mark.asyncio
async def test_the_setting_off_sends_enabled_false_and_keeps_the_chat_switchable(monkeypatch):
    # Given: a chat recorded on sid-1 with workflows on, then the switch off
    chat.note_workflow_chat("chat-abc", "sid-1")
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: False)

    # When: the chat's session loads
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: the off state is stated, since KAS would otherwise keep the value it saved;
    # the agent list still names the workflow tools, which KAS places only while the
    # session has workflows on, so the switch can turn them on from a later turn
    assert _workflows_meta(sent[0][1]) == {"enabled": False}
    assert sent[0][1]["_meta"]["kiro"]["customAgents"][0]["tools"] == [
        *_BROAD,
        *chat.WORKFLOW_CHAT_TOOLS,
    ]
    assert not chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    assert chat.takes_workflow_switch("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))


@pytest.mark.parametrize("start", ["load", "new"])
@pytest.mark.asyncio
async def test_an_engine_older_than_the_workflows_minimum_starts_the_chat_without_them(
    monkeypatch, caplog, start
):
    import logging

    # Given: the switch on, and an engine older than Kiro Crew's minimum
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch, engine_version="0.66.179-node22.23.4")

    # When: two of the chat's sessions start or load on that process
    with caplog.at_level(logging.WARNING, logger="kiro_crew.kas_workflows.chat"):
        for n in (1, 2):
            if start == "load":
                await rt.load_session(
                    "", f"sid-{n}", cwd="/work", agent="kirocrew", session_key="chat-abc"
                )
            else:
                await rt.create_session(cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: each states workflows off with no workflow tool names, nothing is on
    # record, and one warning line names both versions
    frames = [p for m, p in sent if m in (METHOD_SESSION_LOAD, "session/new")]
    assert [_workflows_meta(p) for p in frames] == [{"enabled": False}] * 2
    assert all(p["_meta"]["kiro"]["customAgents"][0]["tools"] == _BROAD for p in frames)
    assert not chat.takes_workflow_switch("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.kas_workflows.chat"
        and r.levelno == logging.WARNING
        and r.getMessage().startswith(f"Kiro Workflows needs Kiro Agent {_MIN_TEXT} or later")
    ]
    assert len(lines) == 1 and "0.66.179" in lines[0]


@pytest.mark.parametrize(
    "tools",
    [
        [],
        ["fs_read", "grep", "glob"],
        ["fs_read", "fs_write"],
        ["execute_bash", "fs_read"],
        "missing",
    ],
)
@pytest.mark.parametrize("start", ["load", "new"])
@pytest.mark.asyncio
async def test_a_chat_agent_whose_tools_do_not_allow_a_run_gets_no_workflows(
    monkeypatch, tools, start
):
    # Given: the switch on, and a chat agent whose list lacks the shell or file writes
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch, tools=None if tools == "missing" else tools)
    if tools == "missing":

        async def _no_list(agent, **_kw):
            return SessionExtras(custom_agents=[{"id": agent, "prompt": "p"}])

        monkeypatch.setattr(rt, "_kas_custom_agents", _no_list)

    # When: the chat's session starts or loads
    if start == "load":
        await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
        params = sent[0][1]
    else:
        await rt.create_session(cwd="/work", agent="kirocrew", session_key="chat-abc")
        params = next(p for m, p in sent if m == "session/new")

    # Then: it is told workflows are off, its list gains nothing, and it is not recorded
    assert _workflows_meta(params) == {"enabled": False}
    (agent,) = params["_meta"]["kiro"]["customAgents"]
    assert "run_workflow" not in (agent.get("tools") or [])
    assert not chat.started_with_workflows("chat-abc", "sid-1")


@pytest.mark.parametrize(
    "tools",
    [
        "*",
        ["*"],
        ["execute_bash", "fs_write"],
        ["execute_bash", "str_replace"],
        ["execute_pwsh", "fs_append"],
        ["shell", "write"],
        ["fs_read", "run_workflow"],
        ["@builtin"],
        ["@builtin", "@git"],
        ["execute_*", "fs_*"],
        ["sh*", "wr?te"],
        ["*_workflow"],
    ],
)
def test_a_chat_agent_whose_tools_allow_a_run_gets_workflows(tools):
    # Given: an agent whose projected list, read as Kiro Agent's matcher reads it,
    # gives every tool, the shell and writes, or run_workflow
    agents = [{"id": "mine", "tools": tools}, {"id": "other", "tools": []}]

    # When / Then: the active agent allows workflows; another agent's list is not read
    assert chat.agent_allows_workflows(agents, "mine") is True
    assert chat.agent_allows_workflows(agents, "other") is False
    assert chat.agent_allows_workflows(agents, "absent") is False
    assert chat.agent_allows_workflows(None, "mine") is False


@pytest.mark.parametrize(
    "tools",
    [
        ["filesystem"],
        ["@builtin/fs_read", "@git"],
        ["read", "web"],
        ["fs_*", "@git"],
        ["builtin"],
        ["all"],
        ["@builtin/"],
        ["@builtin/*"],
        ["filesystem", "execute_bash"],
        ["@builtin/shell", "@builtin/write"],
        ["execute_bash", "code"],
    ],
)
def test_a_wide_form_that_gives_no_shell_or_writes_gives_no_workflows(tools):
    # Given: an agent whose projected list lacks the shell or writes on Kiro Agent,
    # whose matcher reads an entry as an id, a tag or a pattern over them, nothing
    # else (main's projection has already turned a kiro-cli spelling such as
    # "@builtin/shell" into "execute_bash"; one left as written matches no tool)
    agents = [{"id": "mine", "tools": tools}]

    # When / Then: it does not allow a run's steps
    assert chat.agent_allows_workflows(agents, "mine") is False


def test_a_glob_of_many_stars_that_never_matches_is_read_in_linear_time():
    # Given: an agent whose only tool entry is n "*" and a "z" no tool name or tag ends
    # in, matched against names up to 12 characters long ("execute_bash")
    from conftest import assert_rejected_without_backtracking

    def no_workflows(pattern: str) -> None:
        assert chat.agent_allows_workflows([{"id": "mine", "tools": [pattern]}], "mine") is False

    # When / Then: each n gives no workflows, at a cost that grows linearly with n
    assert_rejected_without_backtracking(no_workflows, lambda n: "*" * n + "z")


@pytest.mark.parametrize(
    "excluded",
    [
        ["execute_bash"],
        ["execute_pwsh"],
        ["fs_write", "str_replace", "fs_append", "delete_file", "code"],
        ["@builtin"],
        ["shell"],
        ["write"],
        ["*"],
        ["execute_*"],
        ["@built*"],
        ["run_workflow"],
        ["*_workflow"],
    ],
)
def test_an_excluded_shell_every_write_tool_or_run_tool_takes_workflows_away(excluded):
    # Given: an agent whose list grants every tool but whose exclusions, read as Kiro
    # Agent's matcher reads them, take away the shell, every write tool or run_workflow
    agent = {"id": "mine", "tools": "*", "excludedTools": excluded}

    # When / Then: it does not allow a run's steps
    assert chat.agent_allows_workflows([agent], "mine") is False


@pytest.mark.parametrize(
    "excluded",
    [
        ["builtin"],
        ["all"],
        ["filesystem"],
        ["@builtin/"],
        ["@builtin/*"],
        ["@builtin/shell"],
        ["fs_read", "web"],
        ["fs_write"],
        ["str_replace"],
        ["fs_append"],
        ["delete_file"],
        ["code"],
        ["fs_*"],
    ],
)
def test_an_exclusion_that_leaves_the_shell_a_write_tool_and_the_run_tool_keeps_workflows(
    excluded,
):
    # Given: an agent whose list grants every tool, with exclusions that match no shell
    # or run_workflow tool and leave at least one write tool on Kiro Agent, whose filter
    # removes only the tools an exclusion matches
    agent = {"id": "mine", "tools": "*", "excludedTools": excluded}

    # When / Then: it keeps the shell and file writes there, so it allows a run's steps
    assert chat.agent_allows_workflows([agent], "mine") is True


@pytest.mark.parametrize(
    ("tools", "allowed"),
    [
        (["execute_bash", "fs_write"], False),
        (["execute_bash", "fs_write", "str_replace"], True),
    ],
)
def test_a_listed_write_tool_counts_only_when_no_exclusion_takes_it(tools, allowed):
    # Given: an agent listing the shell and write tools, with fs_write excluded
    agent = {"id": "mine", "tools": tools, "excludedTools": ["fs_write"]}

    # When / Then: it allows a run's steps only while another listed write tool is left
    assert chat.agent_allows_workflows([agent], "mine") is allowed


@pytest.mark.parametrize("code_intelligence", [True, False])
@pytest.mark.parametrize("tools", ["*", ["execute_bash", "fs_write", "code"]])
def test_excluding_every_file_writer_but_code_gives_no_workflows(
    monkeypatch, tools, code_intelligence
):
    # Given: kiro-cli's code intelligence on or off, and an agent whose exclusions are
    # the projection of "fs_write", every file writer but code (Kiro Agent mounts code
    # only with code intelligence on)
    monkeypatch.setattr(
        kas_cli_settings,
        "kiro_cli_code_intelligence_enabled",
        lambda *_args, **_kwargs: code_intelligence,
    )
    agent = {
        "id": "mine",
        "tools": tools,
        "excludedTools": ["fs_write", "str_replace", "fs_append", "delete_file"],
    }

    # When / Then: code does not count as a write tool, so it does not allow a run's steps
    assert chat.agent_allows_workflows([agent], "mine") is False


@pytest.mark.parametrize(
    ("windows", "tools"),
    [(False, ["execute_p*", "fs_write"]), (True, ["execute_b*", "fs_write"])],
)
def test_a_glob_of_only_the_other_platforms_shell_gives_no_workflows(monkeypatch, windows, tools):
    # Given: a platform, and an agent whose list has a file write tool and a pattern
    # that matches only the shell id Kiro Agent mounts on the other platform
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)

    # When / Then: its chat mounts no shell, so it does not allow a run's steps
    assert chat.agent_allows_workflows([{"id": "mine", "tools": tools}], "mine") is False


@pytest.mark.parametrize(
    ("windows", "excluded"),
    [(False, ["execute_p*"]), (True, ["execute_b*"])],
)
def test_excluding_only_the_other_platforms_shell_keeps_workflows(monkeypatch, windows, excluded):
    # Given: a platform, and an agent granting every tool but a pattern that matches
    # only the shell id Kiro Agent mounts on the other platform
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    agent = {"id": "mine", "tools": "*", "excludedTools": excluded}

    # When / Then: it keeps this platform's shell, so it allows a run's steps
    assert chat.agent_allows_workflows([agent], "mine") is True


@pytest.mark.parametrize(
    ("windows", "entry"),
    [(False, "execute_pwsh"), (True, "execute_bash")],
)
def test_an_exact_entry_of_either_shell_id_counts_on_every_platform(monkeypatch, windows, entry):
    # Given: a platform, and an agent listing a file write tool and the other
    # platform's shell id exactly, which Kiro Agent pairs with the mounted shell
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    tools = [entry, "fs_write"]

    # When / Then: the entry grants the mounted shell, so it allows a run's steps
    assert chat.agent_allows_workflows([{"id": "mine", "tools": tools}], "mine") is True


@pytest.mark.asyncio
async def test_a_chat_in_a_remote_workspace_gets_no_workflows(monkeypatch):
    # Given: the switch on, and a chat whose session runs in a remote workspace with
    # an agent that has the shell and writes on this machine
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch)
    rt._remote_workspace = {"server": {"name": "ws", "args": []}, "workdir": "/guest"}

    # When: the chat's session loads
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: its built-ins are the workspace's tools, so it is told workflows are off
    params = sent[0][1]
    assert _workflows_meta(params) == {"enabled": False}
    (agent,) = params["_meta"]["kiro"]["customAgents"]
    assert "execute_bash" not in agent["tools"] and "run_workflow" not in agent["tools"]
    assert not chat.started_with_workflows("chat-abc", "sid-1")


@pytest.mark.asyncio
async def test_a_load_that_turns_workflows_off_forgets_the_chats_record(monkeypatch):
    # Given: a chat whose session loaded with workflows on
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, _sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
    assert chat.started_with_workflows("chat-abc", "sid-1")

    # When: its agent's list is narrowed and the same session loads again
    rt, sent = _kas_runtime(monkeypatch, tools=["fs_read"])
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: the load says off, and the chat is not recorded with workflows
    assert _workflows_meta(sent[0][1]) == {"enabled": False}
    assert not chat.started_with_workflows("chat-abc", "sid-1")


def test_workflow_tools_join_only_the_active_agents_list_without_mutating_it():
    mine = {"id": "kirocrew", "tools": ["fs_read", "run_workflow"]}
    other = {"id": "helper", "tools": ["fs_read"]}
    star = {"id": "wild", "tools": "*"}
    out = chat.with_workflow_tools([mine, other, star], "kirocrew")
    assert out is not None
    assert out[0]["tools"] == [
        "fs_read",
        "run_workflow",
        "inspect_workflow",
        "update_workflow",
        "save_workflow_definition",
        "validate_workflow",
        "send_message",
    ]
    assert mine["tools"] == ["fs_read", "run_workflow"], "the caller's batch is not mutated"
    assert out[1] is other and out[2] is star
    assert chat.with_workflow_tools([star], "wild")[0]["tools"] == "*"
    assert chat.with_workflow_tools(None, "kirocrew") is None


@pytest.mark.parametrize("session_key", ["subagent:abc", "cron:daily", "taskrunner_1", ""])
@pytest.mark.asyncio
async def test_only_a_dashboard_chat_gets_the_surface(monkeypatch, session_key):
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key=session_key)
    assert _workflows_meta(sent[0][1]) is None
    assert not chat.has_kas_workflows(session_key, ChatProvider(FakeRuntime(), "sid-1"))


@pytest.mark.asyncio
async def test_a_runtime_with_no_sink_never_turns_it_on(monkeypatch):
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch, sink=False)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
    assert _workflows_meta(sent[0][1]) == {"enabled": False}


@pytest.mark.asyncio
async def test_a_workflows_session_loads_with_them_off_after_the_switch_and_a_restart(monkeypatch):
    # Given: a chat's session loaded with workflows on
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
    assert _workflows_meta(sent[0][1]) == {"enabled": True}

    # When: the switch is turned off, the gateway restarts (every in-memory table of
    # the chat module is lost), and the session is loaded again
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: False)
    for name, value in list(vars(chat).items()):
        if name.startswith("_") and not name.startswith("__") and isinstance(value, dict):
            monkeypatch.setattr(chat, name, {})
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")

    # Then: the load says off, so KAS does not keep the value it saved while on
    assert _workflows_meta(sent[0][1]) == {"enabled": False}
    assert not chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))


def test_the_workflow_setting_merges_into_an_existing_kiro_envelope():
    params = {"_meta": {"kiro": {"customAgents": [1], "settings": {"other": 2}}, "x": 3}}
    merged = with_client_meta_settings(params, chat.workflow_settings(True))
    assert merged == {
        "_meta": {
            "kiro": {"customAgents": [1], "settings": {"other": 2, "workflows": {"enabled": True}}},
            "x": 3,
        }
    }


@pytest.mark.asyncio
async def test_enabled_chats_stay_bounded(monkeypatch):
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    monkeypatch.setattr(chat, "_MAX_ENABLED_CHATS", 2)
    rt, _sent = _kas_runtime(monkeypatch)
    for n in range(3):
        await rt.load_session(
            "", f"sid-{n}", cwd="/work", agent="kirocrew", session_key=f"chat-{n}"
        )
    assert list(chat._ENABLED_CHATS.values()) == ["chat-1", "chat-2"]


# ── Crew's own workflow tool in such a chat ──


class _Sessions:
    def __init__(self, providers: dict):
        self.providers = providers

    def get_provider(self, key):
        return self.providers.get(key)


def _request(session_key: str, sessions: _Sessions):
    from aiohttp import web

    app = web.Application()
    app["state"] = MagicMock(sessions=sessions)
    headers = {"X-Session-Key": session_key} if session_key else {}
    return make_mocked_request("POST", "/api/workflows/run_intent", headers=headers, app=app)


@pytest.mark.asyncio
async def test_crew_authoring_is_redirected_only_in_a_chat_with_the_surface(monkeypatch):
    from kiro_crew.dashboard.handlers.workflows import _kas_chat_redirect

    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: True)
    chat.note_workflow_chat("dashboard:chat-abc", "sid-1")
    live = ChatProvider(FakeRuntime(), "sid-1")
    sessions = _Sessions({"chat-abc": live, "dashboard:chat-abc": live})
    refused = await _kas_chat_redirect(_request("chat-abc", sessions))
    assert refused is not None and refused.status == 409
    assert b"run_workflow" in refused.body and b"kas_workflows_in_chat" in refused.body
    # The MCP stub names the chat with the dashboard: prefix; same chat.
    assert await _kas_chat_redirect(_request("dashboard:chat-abc", sessions)) is not None
    assert await _kas_chat_redirect(_request("chat-other", sessions)) is None
    assert await _kas_chat_redirect(_request("", sessions)) is None


# ── The config that turns it on ──


def test_the_setting_is_off_by_default(tmp_path, monkeypatch):
    from kiro_crew.config import KiroCrewConfig

    assert KiroCrewConfig().agent.kas_workflows is False


# ── The chat's approval mode, as a workflow step reads it ──


class _Slot:
    def __init__(self, *, trust=False, trust_reads=False, scope=""):
        self._trust = trust
        self._trust_reads = trust_reads
        self._trust_scope = scope


class _State:
    def __init__(self, yolo=False, reaches=True):
        self.yolo = yolo
        self.reaches = reaches

    def is_yolo_active(self):
        return self.yolo

    def yolo_reaches(self, slot, *, channel_origin=False, any_turn=False):
        return self.reaches


@pytest.mark.parametrize(
    ("state", "slot", "expected"),
    [
        (_State(), _Slot(), ("normal", "")),
        (_State(), _Slot(trust_reads=True), ("trust_reads", "trust_reads")),
        (_State(), _Slot(trust=True, trust_reads=True), ("trust", "trust")),
        (_State(yolo=True), _Slot(), ("trust", "yolo")),
        # The ``--approval yolo`` grant on a channel-linked chat: it does not reach the step.
        (_State(yolo=True, reaches=False), _Slot(), ("normal", "")),
    ],
)
def test_step_mode_reader_uses_the_chats_own_precedence(state, slot, expected):
    from kiro_crew.dashboard.chat_runner import _kas_step_mode_reader

    assert _kas_step_mode_reader(state, slot)(False) == expected


def test_step_mode_reader_reads_live_not_at_capture():
    from kiro_crew.dashboard.chat_runner import _kas_step_mode_reader

    slot = _Slot()
    read = _kas_step_mode_reader(_State(), slot)
    assert read(False)[0] == "normal"
    slot._trust = True
    assert read(False)[0] == "trust"


# ── who waits for a person: a plan handoff only ──


def test_a_plan_handoff_needs_a_person():
    plan = MagicMock(harness_tool_id="update_workflow", kas_builtin_ids=True)
    assert chat.needs_a_person(plan) is True


def test_any_other_kas_request_does_not():
    # The chat model's own questions are ``_kiro/userInput`` requests on the
    # elicitation path, never a permission request held here.
    for tool_id in ("", "run_workflow", "fs_write"):
        assert (
            chat.needs_a_person(MagicMock(harness_tool_id=tool_id, kas_builtin_ids=True)) is False
        )
