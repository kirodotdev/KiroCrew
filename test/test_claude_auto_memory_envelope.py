"""An incognito or temporary claude session runs with Claude Code's auto-memory off.

Claude Code's auto-memory reads ``<config dir>/projects/<project key>/memory/MEMORY.md``
into every session and writes memory files there with no permission request, so
Crew's gate never sees them. A restricted session (``memory_mode`` incognito or
temporary) carries ``CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`` in
``_meta.claudeCode.options.env``, which claude-agent-acp spreads over its own
process env, and in the flag tier's ``settings.env``, which no other settings
tier's ``env`` overrides; a persistent session's envelope is unchanged. A
sub-agent spawned with ``include_memory=false`` carries the same switch in any mode,
and so does a Side Chat or reply thread opened on an incognito or temporary chat, and
a chat that others read. The writing style rewrite's session also carries
``persistSession: false``, settings that turn hooks off, and Claude Code's telemetry
off in both env tiers.
"""

from __future__ import annotations

import asyncio
import json
from unittest import mock

import pytest
import test_acp_session_mcp_client_seam as client_seam
import test_chat_threads as threads_tests
import test_side_turn_confinement as side_tests
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _write_spec

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.raw_sdk_tasks import RAW_SDK_MESSAGE_FILTER
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.handlers import side as side_mod

_OFF = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
_RESTRICTED = ["incognito", "temporary"]

#: What a claude session asks for beside its options (``acp.raw_sdk_tasks``).
_RAW_SDK_FILTER = list(RAW_SDK_MESSAGE_FILTER)
#: The ask rules every claude session envelope but a zero-tool or Side Chat one
#: carries for Claude Code's own scheduler tools.
_SCHEDULER_ASKS = ["CronCreate", "CronDelete", "ScheduleWakeup"]
#: The shell, file-write and web-fetch asks every session that did not request
#: Claude's ``auto`` mode carries after them (``_CLAUDE_GATE_ASK_RULES``).
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]
_CREW_ASKS = [*_SCHEDULER_ASKS, *_GATE_ASKS]
#: The adapter's own idle compaction, off in every claude session's settings.
_IDLE_OFF = {"idleCompaction": False}


def _client(tmp_path, mode: str, **kw) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, **kw)
    client.memory_mode = mode
    return client


def _options(client: AcpClient) -> dict:
    return client._claude_session_meta()["claudeCode"]["options"]


@pytest.mark.parametrize("mode", _RESTRICTED)
def test_a_restricted_session_turns_auto_memory_off(tmp_path, mode):
    """Both the process env and the flag tier carry the switch."""
    assert _options(_client(tmp_path, mode)) == {
        "settingsDelivery": "argv",
        "env": _OFF,
        "settings": {"env": _OFF, "permissions": {"ask": _CREW_ASKS}, **_IDLE_OFF},
    }


@pytest.mark.parametrize("mode", _RESTRICTED)
def test_a_settings_tier_cannot_turn_the_switch_back_on(tmp_path, mode):
    """Claude Code copies each settings tier's ``env`` over the process env, so a
    user tier forcing the switch off (here carried inline on the exclusion path)
    is overridden in the flag tier, and the inline dict is not mutated."""
    client = _client(tmp_path, mode)
    inline = {"env": {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "0", "AWS_REGION": "us-west-2"}}
    client._claude_local_settings_excluded = True
    client._claude_inline_settings = inline
    options = _options(client)
    assert options["settings"]["env"] == {**_OFF, "AWS_REGION": "us-west-2"}
    assert inline["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "0"


def test_a_persistent_session_keeps_its_empty_envelope(tmp_path):
    assert _client(tmp_path, "persistent")._claude_session_meta() == {
        "claudeCode": {
            "options": {
                "settingsDelivery": "argv",
                "settings": {"permissions": {"ask": _CREW_ASKS}, **_IDLE_OFF},
            },
            "emitRawSDKMessages": _RAW_SDK_FILTER,
        }
    }


def test_the_writing_style_rewrite_keeps_no_transcript(tmp_path):
    """The rewrite's prompt holds the owner's writing style, so its session asks the SDK
    to write no transcript, turns hooks off as a Side Chat's settings do, and turns
    Claude Code's telemetry off in both env tiers, without changing the shared inline
    settings. Another stateless background key's session and an ordinary chat's get
    none of it."""
    from kiro_crew.session_parts.policy import CONSOLIDATE_KEY, WRITING_STYLE_KEY

    telemetry_off = {"CLAUDE_CODE_ENABLE_TELEMETRY": "0", "ENABLE_BETA_TRACING_DETAILED": "0"}
    client = _client(tmp_path, "temporary")
    client._spec_zero_tools = True
    inline = {"env": {"AWS_REGION": "us-west-2"}}
    client._claude_local_settings_excluded = True
    client._claude_inline_settings = inline
    client._session_key = WRITING_STYLE_KEY
    options = _options(client)
    assert options["persistSession"] is False
    assert options["settings"]["disableAllHooks"] is True
    assert options["env"] == {**_OFF, **telemetry_off}
    assert options["settings"]["env"] == {"AWS_REGION": "us-west-2", **_OFF, **telemetry_off}
    assert inline == {"env": {"AWS_REGION": "us-west-2"}}
    client._session_key = CONSOLIDATE_KEY
    for other in (_options(client), _options(_client(tmp_path, "persistent"))):
        assert "persistSession" not in other
        assert "disableAllHooks" not in other["settings"]
        for env in (other.get("env") or {}, other["settings"].get("env") or {}):
            assert not set(telemetry_off) & set(env)


@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
def test_the_switch_composes_with_a_zero_tool_session(tmp_path, mode):
    client = _client(tmp_path, mode)
    client._spec_zero_tools = True
    options = _options(client)
    assert options["strictMcpConfig"] is True
    assert options.get("env") == (None if mode == "persistent" else _OFF)
    assert options.get("settings") == (
        _IDLE_OFF if mode == "persistent" else {"env": _OFF, **_IDLE_OFF}
    )


@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
def test_the_switch_composes_with_a_side_chat_session(tmp_path, mode):
    client = _client(tmp_path, mode, side_read_only=True)
    client._claude_side_read_denies = ("Read(//secret)", "Read(//secret/**)")
    options = _options(client)
    assert options["strictMcpConfig"] is True
    assert options["allowDangerouslySkipPermissions"] is False
    assert options["settings"]["disableAllHooks"] is True
    assert "Read(//secret)" in options["settings"]["permissions"]["deny"]
    assert options.get("env") == (None if mode == "persistent" else _OFF)
    assert options["settings"].get("env") == (None if mode == "persistent" else _OFF)


@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
def test_the_switch_composes_with_the_exclusion_path(tmp_path, mode):
    """The inline settings ride beside the switch: their env gains only the switch."""
    client = _client(tmp_path, mode)
    inline = {"env": {"AWS_REGION": "us-west-2"}, "permissions": {"deny": ["Bash(rm:*)"]}}
    client._claude_local_settings_excluded = True
    client._claude_inline_settings = inline
    options = _options(client)
    assert options["settingSources"] == ["user"]
    assert options["allowDangerouslySkipPermissions"] is False
    asked = {
        **inline,
        "permissions": {**inline["permissions"], "ask": _CREW_ASKS},
        **_IDLE_OFF,
    }
    if mode == "persistent":
        assert options["settings"] == asked
    else:
        assert options["settings"] == {**asked, "env": {"AWS_REGION": "us-west-2", **_OFF}}
    assert inline == {"env": {"AWS_REGION": "us-west-2"}, "permissions": {"deny": ["Bash(rm:*)"]}}
    assert options.get("env") == (None if mode == "persistent" else _OFF)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
async def test_the_session_new_request_carries_the_switch(tmp_path, agents_dir, monkeypatch, mode):
    """What goes on the wire for ``session/new`` is the envelope built above."""
    _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
    client = _client(tmp_path, mode, agent="kirocrew")
    client._write_claude_local_settings()
    sent, killed = client_seam.TestClientSeam._adapter_transport(
        client, monkeypatch, started_mode="default"
    )

    await client._initialize_session()

    assert killed == []
    options = dict(sent)["session/new"]["_meta"]["claudeCode"]["options"]
    assert options.get("env") == (None if mode == "persistent" else _OFF)
    assert (options.get("settings") or {}).get("env") == (None if mode == "persistent" else _OFF)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
async def test_the_provider_sets_the_mode_before_the_session_starts(tmp_path, monkeypatch, mode):
    """``AcpProvider.start`` hands its mode to the client before ``session/new``.

    Read at the moment the client starts its process and session, on the first
    start and on a restart of the same provider (a respawn, a model switch).
    """
    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, memory_mode=mode)
    client = provider._client
    seen: list[dict] = []

    async def _ensure_ready():
        seen.append(_options(client))

    monkeypatch.setattr(client, "ensure_ready", _ensure_ready)
    monkeypatch.setattr(client, "confirm_member_projection", mock.AsyncMock())
    monkeypatch.setattr(provider, "_apply_effort_overlay", lambda: None)
    monkeypatch.setattr(provider, "_apply_tool_search_overlay", lambda: None)
    monkeypatch.setattr(provider, "_bind_unbound_effort", mock.AsyncMock())
    monkeypatch.setattr(provider, "_apply_initial_effort", mock.AsyncMock())

    await provider.start()
    await provider.start()

    expected = None if mode == "persistent" else _OFF
    assert [options.get("env") for options in seen] == [expected, expected]


# -- A sub-agent spawned with include_memory=false -----------------------------


def _claude_factory(tmp_path):
    """The real provider factory on the claude backend, its config in *tmp_path*."""
    cfg_file = tmp_path / "kirocrew.json"
    cfg_file.write_text(
        json.dumps({"agent": {"provider": "acp", "acp_backend": ACP_BACKEND_CLAUDE}}),
        encoding="utf-8",
    )
    with mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        return KiroCrewConfig.load().create_provider_factory()


def test_a_memory_withholding_subagent_turns_auto_memory_off(tmp_path):
    """The factory names the flag, so its catch-all cannot swallow it, and the
    client's envelope then carries the switch in a persistent session too."""
    provider = _claude_factory(tmp_path)("subagent:s1", cwd=str(tmp_path), include_memory=False)
    assert provider._client.backend == ACP_BACKEND_CLAUDE
    assert provider._client.memory_mode == "persistent"
    assert _options(provider._client) == {
        "settingsDelivery": "argv",
        "env": _OFF,
        "settings": {"env": _OFF, "permissions": {"ask": _CREW_ASKS}, **_IDLE_OFF},
        "strictMcpConfig": True,
    }


def _run_kwargs(include_memory: bool) -> dict:
    """The kwargs a dedicated sub-agent run hands ``get_or_create``."""
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    sessions = mock.MagicMock()
    sessions.get_pid.return_value = None
    sessions.get_approval_policy.return_value = ""
    sessions.get_agent.return_value = ""
    sessions.get_agent_selection.return_value = ("template", "")
    sessions.parent_work_scratch_dir.return_value = None
    ctx_builder = mock.MagicMock()
    ctx_builder.build_message.return_value = ("msg", None)
    ctx_builder.hooks.auto_approve_subagent_tools = False
    client = mock.MagicMock()
    captured: dict = {}

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def _get_or_create(key, agent=None, approval_policy="", **kwargs):
        captured.update(kwargs)
        return client, True, False

    client.stream = _stream
    sessions.get_or_create = _get_or_create
    runner = SubagentManager(sessions=sessions, ctx_builder=ctx_builder)
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id="sub1",
        task="test",
        parent_session_key="parent-key",
        include_memory=include_memory,
    )
    runner._log_spawned(info)
    cfg = KiroCrewConfig(agent=AgentConfig())
    with (
        mock.patch.object(runner, "_should_use_session_sharing", return_value=False),
        mock.patch("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda c: cfg)),
    ):
        asyncio.run(runner._run_inner(info, "subagent:sub1"))
    return captured


def test_a_memory_withholding_run_hands_the_flag_to_its_session():
    assert _run_kwargs(include_memory=False).get("include_memory") is False
    kept = _run_kwargs(include_memory=True)
    assert "include_memory" not in kept
    # The run names no agent, so it is a focused sub-agent as well
    # (test_claude_focused_subagent_builtins.py).
    assert kept.get("subagent_run") == "focused"


@pytest.mark.asyncio
async def test_a_memory_withholding_session_keeps_the_flag_across_starts():
    """It never takes a warm-pool child, whose ``session/new`` went out without the
    switch, and the identity a reset successor or a compaction restart is rebuilt
    from carries the flag."""
    from kiro_crew.session import SessionManager
    from kiro_crew.session_lifecycle import allocation_identity

    def _provider():
        p = mock.MagicMock()
        p.start = mock.AsyncMock()
        p.shutdown = mock.AsyncMock()
        p.is_process_alive = mock.MagicMock(return_value=True)
        p.exit_code = None
        p.cwd = ""
        return p

    cfg = mock.MagicMock()
    cfg.session.pool_size = 2
    cfg.session.pool_agent = "kirocrew"
    cfg.session.pool_ttl_secs = 1800
    cfg.session.timeout_secs = 3600
    cfg.agent.default_agent = ""
    cfg.agent.model = "auto"
    factory = mock.MagicMock(side_effect=lambda *_a, **_kw: _provider())
    with mock.patch("kiro_crew.session.default_project_dir", return_value=""):
        mgr = SessionManager(cfg, provider_factory=factory)
    mgr._drain_and_claim = mock.AsyncMock(return_value=_provider())
    mgr._schedule_replenish = mock.MagicMock()
    try:
        await mgr.get_or_create("chat-1", agent="kirocrew", include_memory=False)
        identity = allocation_identity(mgr, "chat-1", mgr._sessions["chat-1"])
    finally:
        await mgr.close_all()
    mgr._drain_and_claim.assert_not_awaited()
    assert factory.call_args.kwargs["include_memory"] is False
    assert identity["include_memory"] is False


# -- A chat that others read ----------------------------------------------------


@pytest.mark.parametrize(
    "key, off",
    [
        ("webex:kirocrew:forum:space:R1", True),
        ("whatsapp:kirocrew-guest:forum:1-2@g.us:guest", True),
        ("webex:kirocrew:direct:ann@example.com", False),
        ("dashboard:chat-1", False),
    ],
)
def test_a_chat_others_read_turns_auto_memory_off(tmp_path, key, off):
    """The project's memory holds what the owner's own chats saved there."""
    provider = _claude_factory(tmp_path)(key, cwd=str(tmp_path))
    options = _options(provider._client)
    assert options.get("env", {}) == (_OFF if off else {})
    assert options["settings"].get("env", {}) == (_OFF if off else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("backend, claims", [(ACP_BACKEND_CLAUDE, 0), ("", 1)])
async def test_a_chat_others_read_takes_no_pooled_claude_process(backend, claims):
    """A pooled claude process started with auto-memory on; another harness has none."""
    from test_aws_project_profiles import _cfg, _recording_factory

    from kiro_crew.session import SessionManager

    cfg = _cfg({}, pool_size=2)
    cfg.agent.acp_backend = backend
    manager = SessionManager(cfg, provider_factory=_recording_factory([]))
    manager._drain_and_claim = mock.AsyncMock(return_value=None)
    manager._schedule_replenish = mock.MagicMock()
    try:
        await manager.get_or_create("webex:kirocrew:forum:space:R1")
    finally:
        await manager.close_all()
    assert manager._drain_and_claim.await_count == claims


# -- A Side Chat or reply thread on an incognito or temporary chat -------------


def _claude_side_turn(tmp_path, monkeypatch, mode: str):
    """A claude Side Chat whose parent chat runs in *mode*; returns
    ``(state, parent, created)``, ``created`` the kwargs of each acquisition."""
    side_tests._configure_backend(monkeypatch, ACP_BACKEND_CLAUDE)
    monkeypatch.setattr(side_mod, "claude_adapter_honours_session_options", lambda: True)
    monkeypatch.setattr(side_mod, "stream_and_collect", mock.AsyncMock(return_value="ok"))
    state, parent, _events, created = side_tests._side_turn_fixture(tmp_path, "run-1")
    parent.memory_mode = mode
    return state, parent, created


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
async def test_a_side_chat_withholds_memory_on_a_restricted_chat(tmp_path, monkeypatch, mode):
    state, parent, created = _claude_side_turn(tmp_path, monkeypatch, mode)
    await side_mod._run_side_turn(state, parent, "run-1", "q?", is_first_turn=True)
    assert created[0]["side_read_only"] is True
    assert created[0].get("include_memory", True) is (mode == "persistent")


@pytest.mark.asyncio
async def test_a_side_session_kept_from_before_a_tightening_is_rebound(tmp_path, monkeypatch):
    """The parent turned incognito after its Side Chat's session started: the next
    side turn destroys that session and starts one with memory withheld."""
    state, parent, created = _claude_side_turn(tmp_path, monkeypatch, "persistent")
    await side_mod._run_side_turn(state, parent, "run-1", "q?", is_first_turn=True)
    state.sessions.get_provider = mock.MagicMock(return_value=mock.MagicMock())
    state.sessions.destroy = mock.AsyncMock()
    parent.memory_mode = "incognito"
    parent._side.append_user("q2?")
    parent._side.last_run_id = "run-2"
    parent._side.is_complete = False

    await side_mod._run_side_turn(state, parent, "run-2", "q2?", is_first_turn=False)

    state.sessions.destroy.assert_awaited_once_with(f"side:parent:{parent._side.gen}")
    assert "include_memory" not in created[0]
    assert created[1]["include_memory"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [*_RESTRICTED, "persistent"])
async def test_a_reply_thread_withholds_memory_on_a_restricted_chat(tmp_path, monkeypatch, mode):
    state = threads_tests._make_state(tmp_path)
    slot, mid = threads_tests._member_slot(state)
    slot.memory_mode = mode
    calls = threads_tests._arm_turn(state, monkeypatch, answer="ok", backend="claude")
    monkeypatch.setattr(chat_threads, "claude_adapter_honours_session_options", lambda: True)
    assert threads_tests._seed_reply(state, slot, mid, "user", "hi") == "ok"
    identity = threads_tests._identity(state, slot)

    await chat_threads._run_thread_turn(
        state, slot, mid, "run-1", "hi", threads_tests._parent(), [], f"{slot.key}:{mid}", identity
    )

    acquired = next(c for c in calls if "key" in c)
    assert acquired["side_read_only"] is True
    assert acquired.get("include_memory", True) is (mode == "persistent")
