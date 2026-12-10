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

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD
from kiro_crew.agent_sdk.tool_search import with_client_meta_settings
from kiro_crew.kas_workflows import chat
from kiro_crew.testing.ids import UNALLOCATABLE_PID


@pytest.fixture(autouse=True)
def _clean_enabled_chats(_floor_monkeypatch):
    _floor_monkeypatch.setattr(chat, "_ENABLED_CHATS", {})


@pytest.fixture(autouse=True)
def _fast_runtime_start(_floor_monkeypatch):
    """The same two pins test_acp_runtime applies to a faked session start."""
    import kiro_crew.acp.session_handle as sh
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05, raising=False)
    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )


def _kas_runtime(monkeypatch, *, sink: bool = True):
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
    sent: list[tuple[str, dict]] = []

    async def _fake_send(method, params, timeout=None):
        sent.append((method, params))
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def _fake_agents(
        agent, *, member_dispatch=False, crew_panel=False, session_key="", session_cwd=None
    ):
        return SessionExtras(custom_agents=[{"id": agent, "prompt": "p", "tools": []}])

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
        {"id": "kirocrew", "prompt": "p", "tools": list(chat.WORKFLOW_CHAT_TOOLS)}
    ]
    # The chat is recorded as running on that very session with the tools.
    assert chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    assert chat.has_kas_workflows("dashboard:chat-abc", ChatProvider(FakeRuntime(), "sid-1"))
    assert not chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-2"))


@pytest.mark.asyncio
async def test_the_setting_off_sends_enabled_false_and_forgets_the_chat(monkeypatch):
    chat.note_workflow_chat("chat-abc", "sid-1")
    monkeypatch.setattr(chat, "chat_workflows_enabled", lambda: False)
    rt, sent = _kas_runtime(monkeypatch)
    await rt.load_session("", "sid-1", cwd="/work", agent="kirocrew", session_key="chat-abc")
    # Gap 5b: the switch-off state is sent EXPLICITLY. Without it KAS falls back
    # to the persisted value, and a chat that ran with the surface on would keep
    # its /workflow-* commands and steering across a reload. The agent batch
    # still names no workflow tools.
    assert _workflows_meta(sent[0][1]) == {"enabled": False}
    assert sent[0][1]["_meta"]["kiro"]["customAgents"][0]["tools"] == []
    assert not chat.has_kas_workflows("chat-abc", ChatProvider(FakeRuntime(), "sid-1"))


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
    assert sent[0][1]["_meta"]["kiro"]["customAgents"][0]["tools"] == []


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
    assert list(chat._ENABLED_CHATS) == ["chat-1", "chat-2"]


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

    def yolo_reaches(self, slot, *, channel_origin=False):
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
