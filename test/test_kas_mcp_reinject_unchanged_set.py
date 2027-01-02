"""A KAS re-inject sends nothing when the composed load carries the set the session runs.

A dashboard MCP write marks every live KAS session, and the next turn closes and
re-loads it, which restarts every MCP server it has. These tests pin that a write
which leaves a session's set as it is closes nothing, and that every real change
(a server added or removed, its config, its env, switched off, its tool grants)
still closes and re-loads. The runtime is a real ``AcpRuntime`` on a fake process
that records the verbs; the projection is a stub returning a fixed batch.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp.kas_engine_features import KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD

_SID = "sess-unchanged-1"

_BATCH: list[dict[str, Any]] = [
    {
        "id": "kirocrew",
        "prompt": "p",
        "tools": ["fs_read", "@docs"],
        "allowedTools": ["@docs/read"],
        "mcpServers": {
            "docs": {
                "command": "/usr/bin/python3",
                "args": ["-I", "-m", "docs_server"],
                "env": {"DOCS_MODE": "live"},
            }
        },
    }
]


def _old_handle() -> SimpleNamespace:
    """A session handle as a start that recorded no MCP set leaves it."""
    return SimpleNamespace(
        session_id=_SID,
        active_agent="kirocrew",
        _bound_cwd="/work",
        _crew_agent="kirocrew",
        model="",
        keep_transcript=False,
        memory_mode="persistent",
        child_fidelity_aware=False,
        delete_delay_secs=0.0,
        keepalive_routed=False,
        set_model=AsyncMock(),
        mcp_session_report=MagicMock(return_value=McpSessionReport()),
    )


def _session(monkeypatch: pytest.MonkeyPatch) -> tuple[AcpSessionProvider, list[str], list]:
    """A provider on a real KAS runtime, the verbs it sends, and what it projects.

    The third value is ``[batch, prereg_clients]``: replace either to change what
    the next composition returns.
    """
    from kiro_crew.acp.harness import SessionExtras

    runtime, _, _ = _make_runtime()
    runtime._can_load_session = True
    runtime._acp_backend = ACP_BACKEND_KAS
    sent: list[str] = []
    batch: list[Any] = [copy.deepcopy(_BATCH), {}]

    async def send(method: str, params: dict, timeout: float | None = None) -> dict:
        # The two verbs that decide whether the session's servers restart.
        if method in (METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD):
            sent.append(method)
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {}

    async def agents(agent: str, **_kwargs: object) -> SessionExtras:
        return SessionExtras(
            custom_agents=copy.deepcopy(batch[0]), mcp_prereg_clients=dict(batch[1])
        )

    monkeypatch.setattr(runtime, "_send_and_await", send)
    monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
    # The fake engine reports no server, so the load's wait for the mounted ones
    # would run to its ceiling on every load.
    from kiro_crew.acp import runtime_session_load

    monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0)
    provider = AcpSessionProvider(
        _old_handle(),  # type: ignore[arg-type]
        runtime,
        session_key="dashboard:abc",
        kas_memory_mode="",
    )
    provider.reclaim = MagicMock()  # type: ignore[method-assign]
    return provider, sent, batch


async def _reinject(provider: AcpSessionProvider) -> None:
    provider.mark_mcp_config_changed()
    await provider.apply_pending_mcp_reinjection()


@pytest.mark.asyncio
async def test_a_write_that_changes_nothing_closes_and_loads_nothing(monkeypatch) -> None:
    provider, sent, _batch = _session(monkeypatch)
    await _reinject(provider)
    # The handle a start left recorded no set, so this apply closes and loads.
    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    loaded = provider._handle
    sent.clear()

    await _reinject(provider)

    assert sent == []
    assert provider._handle is loaded
    assert provider._mcp_reinject_pending is False
    provider.reclaim.assert_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_server_dropped_for_a_missing_program_closes_nothing(monkeypatch) -> None:
    """An add whose program is not installed: the spec rebuild leaves the server out
    and records the drop (``mcp_dropped_servers``). The batch is unchanged, so the
    re-inject keeps the session as it runs; the drop record is not part of the set."""
    from kiro_crew.acp import mcp_prune

    provider, sent, _batch = _session(monkeypatch)
    await _reinject(provider)
    loaded = provider._handle
    sent.clear()
    reads: list[int] = []

    def dropped() -> dict[str, dict[str, str]]:
        reads.append(1)
        return {"nope-mcp": {"command": "nope-mcp", "reason": "command_not_found"}}

    monkeypatch.setattr(mcp_prune, "load_dropped", dropped)

    await _reinject(provider)

    assert reads, "the load composed with the drop record in place"
    assert sent == []
    assert provider._handle is loaded


def _add_server(agent: dict) -> None:
    agent["mcpServers"]["extra"] = {"command": "/usr/bin/extra", "args": []}


def _remove_server(agent: dict) -> None:
    agent["mcpServers"].pop("docs")


def _change_args(agent: dict) -> None:
    agent["mcpServers"]["docs"]["args"] = ["-I", "-m", "docs_server", "--v2"]


def _change_env(agent: dict) -> None:
    agent["mcpServers"]["docs"]["env"]["DOCS_MODE"] = "cached"


def _switch_off(agent: dict) -> None:
    agent["mcpServers"]["docs"]["disabled"] = True


def _change_grants(agent: dict) -> None:
    agent["allowedTools"] = ["@docs"]


#: Main's refusal, word for word: the line a turn gets when its reload fails
#: before anything is closed.
_NOT_APPLIED = (
    "The MCP change could not be applied to this chat yet; "
    "send again, or restart the session to apply it."
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [_add_server, _remove_server, _change_args, _change_env, _switch_off, _change_grants],
)
async def test_a_compose_that_fails_before_the_close_refuses_the_turn(monkeypatch, change) -> None:
    """The new set was never composed, so nothing shows the change only adds: the turn
    is refused with main's line, the session is not closed, and the change stays owed.
    The next reload that works sends the changed set."""
    from kiro_crew.acp.client import AcpError

    provider, sent, batch = _session(monkeypatch)
    await _reinject(provider)
    loaded = provider._handle
    runtime = provider._runtime
    sent.clear()
    loads: list[dict] = []
    real_send = runtime._send_and_await

    async def send(method: str, params: dict, timeout: float | None = None) -> dict:
        if method == METHOD_SESSION_LOAD:
            loads.append(copy.deepcopy(params))
        return await real_send(method, params, timeout)

    monkeypatch.setattr(runtime, "_send_and_await", send)
    real_agents = runtime._kas_custom_agents
    failures = [RuntimeError("compose said no")]

    async def agents(agent: str, **kwargs: object):
        if failures:
            raise failures.pop()
        return await real_agents(agent, **kwargs)

    monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
    before = json.dumps(batch[0][0], sort_keys=True)
    change(batch[0][0])
    assert json.dumps(batch[0][0], sort_keys=True) != before

    provider.mark_mcp_config_changed()
    with pytest.raises(AcpError) as refused:
        await provider.apply_pending_mcp_reinjection()
    assert str(refused.value) == _NOT_APPLIED
    assert getattr(refused.value, "session_unknown", False) is not True
    assert sent == []
    assert provider._handle is loaded
    assert provider._mcp_reinject_pending is True

    await provider.apply_pending_mcp_reinjection()
    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert provider._mcp_reinject_pending is False
    if change is _remove_server:
        # No server keyed ``docs`` in what the load sent (its ``@docs`` tool refs may stay).
        assert '"docs":' not in json.dumps(loads[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [_add_server, _remove_server, _change_args, _change_env, _switch_off, _change_grants],
)
async def test_a_real_change_still_closes_and_reloads(monkeypatch, change) -> None:
    provider, sent, batch = _session(monkeypatch)
    await _reinject(provider)
    loaded = provider._handle
    sent.clear()
    change(batch[0][0])

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert provider._handle is not loaded
    assert provider._mcp_reinject_pending is False


@pytest.mark.asyncio
async def test_a_change_only_crew_enforces_still_reloads(monkeypatch) -> None:
    """A Crew-only key never reaches the engine, but the handle enforces it."""
    from kiro_crew.acp.kas_permissions import CREW_ANSWERED_WRITES_KEY

    provider, sent, batch = _session(monkeypatch)
    batch[0][0][CREW_ANSWERED_WRITES_KEY] = ["/work/a"]
    await _reinject(provider)
    sent.clear()
    batch[0][0][CREW_ANSWERED_WRITES_KEY] = ["/work/b"]

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
async def test_a_rotated_client_secret_still_reloads(monkeypatch) -> None:
    """The secret travels after the load, never in the request, and only a sent load delivers it."""
    from kiro_crew.acp.kas_client_secret import PreregClient

    provider, sent, batch = _session(monkeypatch)
    batch[1] = {"docs": PreregClient(value="first", url="https://docs.example", client_id="c")}
    await _reinject(provider)
    sent.clear()
    batch[1] = {"docs": PreregClient(value="second", url="https://docs.example", client_id="c")}

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
async def test_a_kept_session_is_sent_a_secret_an_earlier_send_failed(monkeypatch) -> None:
    """The kept session is resident, so a secret the engine refused once is sent again."""
    from kiro_crew.acp.kas_client_secret import METHOD_KAS_MCP_SET_CLIENT_SECRET, PreregClient

    provider, sent, batch = _session(monkeypatch)
    runtime = provider._runtime
    engine = runtime._send_and_await
    secrets_sent: list[str] = []

    async def send(method: str, params: dict, timeout: float | None = None, **kw: object) -> dict:
        if method == METHOD_KAS_MCP_SET_CLIENT_SECRET:
            secrets_sent.append(params["serverName"])
            if len(secrets_sent) == 1:
                raise RuntimeError("engine refused")
            return {}
        return await engine(method, params, timeout=timeout)

    monkeypatch.setattr(runtime, "_send_and_await", send)
    batch[1] = {"docs": PreregClient(value="s", url="https://docs.example", client_id="c")}
    await _reinject(provider)
    loaded = provider._handle
    sent.clear()

    await _reinject(provider)

    assert sent == []
    assert provider._handle is loaded
    assert secrets_sent == ["docs", "docs"]


@pytest.mark.asyncio
async def test_a_host_that_does_not_re_inject_records_no_digest(monkeypatch) -> None:
    """Only a re-injecting host compares the set, so no other host computes it."""
    from kiro_crew.acp import runtime_session_load
    from kiro_crew.acp.types import ACP_BACKEND_KIRO

    calls: list[object] = []
    monkeypatch.setattr(
        runtime_session_load, "projection_fingerprint", lambda *a, **k: calls.append(a) or "x"
    )
    provider, _sent, _batch = _session(monkeypatch)
    provider._runtime._acp_backend = ACP_BACKEND_KIRO

    handle = await provider._runtime.load_session("", _SID, agent="kirocrew")

    assert calls == []
    assert handle.mcp_projection_fingerprint == ""


@pytest.mark.asyncio
async def test_a_failed_load_after_the_close_reloads_even_an_equal_set(monkeypatch) -> None:
    """After the close, the old handle names nothing the engine holds."""
    from kiro_crew.acp.client import AcpError

    old = _old_handle()
    old.mcp_projection_fingerprint = "a" * 64
    evicted: list[str] = []
    composed = ["b" * 64, "a" * 64]

    async def load_session(*_args: object, before_send: Any, **_kwargs: object) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import McpProjectionUnchanged

        if not await before_send(composed.pop(0)):
            raise McpProjectionUnchanged([])
        raise RuntimeError("engine said no")

    async def evict(sid: str) -> None:
        evicted.append(sid)

    runtime, _, _ = _make_runtime()
    runtime._acp_backend = ACP_BACKEND_KAS
    monkeypatch.setattr(runtime, "load_session", load_session)
    monkeypatch.setattr(runtime, "evict_session", evict)
    provider = AcpSessionProvider(old, runtime, session_key="dashboard:abc")  # type: ignore[arg-type]
    provider.reclaim = MagicMock()  # type: ignore[method-assign]

    with pytest.raises(AcpError):
        await _reinject(provider)
    # The failure spent the mark; the next write marks the session again.
    assert provider._mcp_reinject_pending is False
    with pytest.raises(AcpError):
        await _reinject(provider)

    assert evicted == [_SID, _SID]
    assert provider._mcp_reinject_pending is False


@pytest.mark.asyncio
async def test_a_retry_after_the_close_sends_even_an_equal_set(monkeypatch) -> None:
    """A fallback retry recomposes the load and calls the hook again after the close."""
    old = _old_handle()
    old.mcp_projection_fingerprint = "a" * 64
    evicted: list[str] = []
    answers: list[bool] = []

    async def load_session(*_args: object, before_send: Any, **_kwargs: object) -> Any:
        # The first compose differs; the retry's compose equals the recorded set.
        answers.append(await before_send("b" * 64))
        answers.append(await before_send("a" * 64))
        return _old_handle()

    async def evict(sid: str) -> None:
        evicted.append(sid)

    runtime, _, _ = _make_runtime()
    runtime._acp_backend = ACP_BACKEND_KAS
    monkeypatch.setattr(runtime, "load_session", load_session)
    monkeypatch.setattr(runtime, "evict_session", evict)
    provider = AcpSessionProvider(old, runtime, session_key="dashboard:abc")  # type: ignore[arg-type]
    provider.reclaim = MagicMock()  # type: ignore[method-assign]

    await _reinject(provider)

    assert answers == [True, True]
    assert evicted == [_SID]


@pytest.mark.asyncio
async def test_the_kept_session_takes_the_composed_snapshot_holds(monkeypatch) -> None:
    """The composition took holds on launch snapshots; the kept handle releases them."""
    from kiro_crew.acp.mcp_projection_fingerprint import McpProjectionUnchanged

    old = _old_handle()
    old.mcp_projection_fingerprint = "f" * 64
    old.kas_launch_snapshots = ["snap-first"]
    evicted: list[str] = []

    async def load_session(*_args: object, before_send: Any, **_kwargs: object) -> None:
        assert await before_send("f" * 64) is False
        raise McpProjectionUnchanged(["snap-second"])

    async def evict(sid: str) -> None:
        evicted.append(sid)

    runtime, _, _ = _make_runtime()
    runtime._acp_backend = ACP_BACKEND_KAS
    monkeypatch.setattr(runtime, "load_session", load_session)
    monkeypatch.setattr(runtime, "evict_session", evict)
    provider = AcpSessionProvider(old, runtime, session_key="dashboard:abc")  # type: ignore[arg-type]
    provider.reclaim = MagicMock()  # type: ignore[method-assign]

    await _reinject(provider)

    assert evicted == []
    assert provider._handle is old
    assert old.kas_launch_snapshots == ["snap-first", "snap-second"]
    provider.reclaim.assert_called_once_with()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_refresh_that_keeps_the_session_keeps_its_workflow_tools_on_record(
    monkeypatch,
) -> None:
    """A kept session keeps the workflow tools it was loaded with on record, so the
    switch still reaches it once it is off."""
    from kiro_crew.kas_workflows import chat as kas_chat

    # Given: a chat loaded on Kiro Agent with the workflow tools, then the switch off
    monkeypatch.setattr(kas_chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(kas_chat, "_SWITCHABLE_CHATS", {})
    switch = SimpleNamespace(on=True)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: switch.on)
    provider, sent, batch = _session(monkeypatch)
    batch[0][0]["tools"] = "*"
    provider._runtime._workflow_sink = MagicMock()
    # An engine at Kiro Crew's minimum for workflows.
    floor = ".".join(map(str, KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION))
    provider._runtime._harness.bundle_engine_version = f"{floor}-node22.23.4"
    await _reinject(provider)
    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert kas_chat.started_with_workflows("dashboard:abc", provider._handle.session_id)
    sent.clear()
    switch.on = False

    # When: a refresh that changes no tools applies
    await _reinject(provider)

    # Then: the session is kept, and the record still says it has the tools
    assert sent == []
    assert kas_chat.has_kas_workflows("dashboard:abc", SimpleNamespace(client=provider))


class TestTheFingerprint:
    @staticmethod
    def _params(token: str, *, priority: str | None = None) -> dict[str, Any]:
        env = [{"name": "KIROCREW_STUB_SESSION_TOKEN", "value": token}]
        if priority is not None:
            env.append({"name": "KIROCREW_STUB_START_PRIORITY", "value": priority})
        agent = copy.deepcopy(_BATCH[0])
        agent["mcpServers"]["docs"]["env"]["TOKEN_ECHO"] = token
        return {
            "sessionId": _SID,
            "cwd": "/work",
            "mcpServers": [{"name": "crew-core", "command": "stub", "args": [], "env": env}],
            "_meta": {"kiro": {"customAgents": [agent]}},
        }

    def test_a_fresh_token_alone_digests_alike(self) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        first = projection_fingerprint(self._params("a" * 64), "a" * 64)
        second = projection_fingerprint(self._params("b" * 64), "b" * 64)
        assert first == second

    def test_the_start_priority_alone_digests_alike(self) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        waiting = projection_fingerprint(self._params("a" * 64, priority="foreground"), "a" * 64)
        background = projection_fingerprint(self._params("a" * 64), "a" * 64)
        assert waiting == background

    def test_a_session_level_server_change_digests_differently(self) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        params = self._params("a" * 64)
        before = projection_fingerprint(params, "a" * 64)
        params["mcpServers"][0]["args"] = ["--other"]
        assert projection_fingerprint(params, "a" * 64) != before

    def test_an_unknown_token_is_not_normalized(self) -> None:
        """A token the caller did not name is part of what the request carries."""
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        assert projection_fingerprint(self._params("a" * 64), "") != projection_fingerprint(
            self._params("b" * 64), ""
        )


class TestTheNativeFiles:
    """KAS reads the mcp.json files itself on load, so their content is in the digest."""

    @staticmethod
    def _stamp(tmp_path, monkeypatch, entry: dict[str, Any]) -> str:
        import json

        import kiro_crew.agent as agent_mod
        from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY, stamp_settings_mcp
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        settings = tmp_path / "home" / ".kiro" / "settings"
        settings.mkdir(parents=True, exist_ok=True)
        (settings / "mcp.json").write_text(
            json.dumps({"mcpServers": {"inherited": entry}}), encoding="utf-8"
        )
        monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", settings / "mcp.json")
        # Both settings readers stay in this directory: an inherited KIRO_HOME
        # would add the developer's own file.
        monkeypatch.setenv("KIRO_HOME", str(settings.parent))
        monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
        work = tmp_path / "work"
        work.mkdir(exist_ok=True)
        agent = {"id": "a", "tools": ["*"], "mcpServers": {"own": {"command": "x"}}}
        (stamped,) = stamp_settings_mcp([agent], "a", work, opted_in=True)
        assert CREW_SETTINGS_MCP_KEY in stamped
        return projection_fingerprint({"mcpServers": []}, "", projection=[stamped])

    def test_switching_off_an_inherited_server_digests_differently(self, tmp_path, monkeypatch):
        on = self._stamp(tmp_path, monkeypatch, {"command": "/usr/bin/inherited"})
        off = self._stamp(
            tmp_path, monkeypatch, {"command": "/usr/bin/inherited", "disabled": True}
        )
        assert on != off

    def test_an_unchanged_file_digests_alike(self, tmp_path, monkeypatch):
        first = self._stamp(tmp_path, monkeypatch, {"command": "/usr/bin/inherited"})
        second = self._stamp(tmp_path, monkeypatch, {"command": "/usr/bin/inherited"})
        assert first == second


def _hold_a_job(monkeypatch: pytest.MonkeyPatch, session_id: str = _SID) -> Any:
    """A store of its own in which *session_id* runs one background job."""
    from kiro_crew.agent_sdk import background_tasks as bt

    store = bt.BackgroundTaskStore()
    monkeypatch.setattr(bt, "STORE", store)
    store.upsert(session_id, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
    return store


def _add_granted_server(agent: dict) -> None:
    """What adding a server on the MCP Servers page changes in the projection."""
    _add_server(agent)
    agent["tools"].append("@extra")
    agent["allowedTools"].append("@extra")


def _tool_off(agent: dict) -> None:
    agent["excludedTools"] = ["@docs/write"]


def _back_to_ask(agent: dict) -> None:
    agent["allowedTools"].remove("@docs/read")


def _add_one_and_switch_a_tool_off(agent: dict) -> None:
    _add_granted_server(agent)
    _tool_off(agent)


@pytest.mark.asyncio
async def test_an_added_server_waits_for_a_running_background_job(monkeypatch) -> None:
    """``session/close`` stops the session's background jobs, so an added server waits
    while a job runs or its wake may still come, and the first turn after that has it."""
    from kiro_crew.agent_sdk import background_tasks as bt

    provider, sent, batch = _session(monkeypatch)
    await _reinject(provider)
    resident = provider._handle
    sent.clear()
    store = _hold_a_job(monkeypatch)
    _add_granted_server(batch[0][0])

    await _reinject(provider)
    await provider.apply_pending_mcp_reinjection()  # a second message, same job

    assert sent == []
    assert provider._handle is resident
    assert provider._mcp_reinject_pending is True

    store.upsert(_SID, bt.BACKEND_KAS, "job-1", status=bt.STATUS_COMPLETED)
    await provider.apply_pending_mcp_reinjection()
    assert sent == []  # the turn that reports the job may still come

    monkeypatch.setattr(bt, "WAKE_GRACE_SECS", 0)
    await provider.apply_pending_mcp_reinjection()
    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert provider._handle is not resident
    assert provider._mcp_reinject_pending is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        _tool_off,
        _remove_server,
        _switch_off,
        _change_env,
        _change_args,
        _back_to_ask,
        _add_one_and_switch_a_tool_off,
    ],
)
async def test_a_change_that_may_take_access_away_does_not_wait_for_a_job(
    monkeypatch, change
) -> None:
    provider, sent, batch = _session(monkeypatch)
    await _reinject(provider)
    sent.clear()
    _hold_a_job(monkeypatch)
    change(batch[0][0])

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert provider._mcp_reinject_pending is False


@pytest.mark.asyncio
async def test_a_changed_credential_does_not_wait_for_a_job(monkeypatch) -> None:
    """Also while an added server already waits: each turn compares with what was sent."""
    from kiro_crew.acp.kas_client_secret import PreregClient

    provider, sent, batch = _session(monkeypatch)
    batch[1] = {"docs": PreregClient(value="first", url="https://docs.example", client_id="c")}
    await _reinject(provider)
    sent.clear()
    _hold_a_job(monkeypatch)
    _add_granted_server(batch[0][0])
    await _reinject(provider)
    assert sent == []
    batch[1] = {"docs": PreregClient(value="second", url="https://docs.example", client_id="c")}

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
async def test_another_sessions_job_does_not_hold_an_added_server(monkeypatch) -> None:
    provider, sent, batch = _session(monkeypatch)
    await _reinject(provider)
    sent.clear()
    _hold_a_job(monkeypatch, "another-session")
    _add_granted_server(batch[0][0])

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


class TestOnlyAddsServers:
    """The comparison alone, on the shapes a real KAS projection has."""

    @staticmethod
    def _digest(change: Any = None, *, servers: list | None = None) -> Any:
        from kiro_crew.acp.mcp_projection_fingerprint import projection_fingerprint

        agent: dict[str, Any] = copy.deepcopy(_BATCH[0])
        agent["permissions"] = {
            "rules": [
                {"capability": "mcp", "match": ["docs/read"], "effect": "allow"},
                {"capability": "shell", "match": ["ls"], "effect": "allow"},
            ]
        }
        agent["_crewSettingsMcp"] = {"declared": ["docs"], "fileServers": {}, "filesDigest": "f"}
        if change is not None:
            change(agent)
        params = {"mcpServers": servers or [], "_meta": {"kiro": {"customAgents": [agent]}}}
        return projection_fingerprint(params, "", projection=[agent], spec=agent)

    def _adds(self, change: Any, **kwargs: Any) -> bool:
        from kiro_crew.acp.mcp_projection_fingerprint import only_adds_servers

        return only_adds_servers(self._digest(), self._digest(change, **kwargs))

    @staticmethod
    def _add(agent: dict, name: str = "extra") -> None:
        agent["mcpServers"][name] = {"command": "x"}
        agent["tools"].append(f"@{name}")
        agent["permissions"]["rules"][0]["match"].append(f"{name}/*")
        agent["_crewSettingsMcp"]["declared"].append(name)

    def test_an_added_server_with_its_grants_only_adds(self) -> None:
        assert self._adds(self._add)
        assert self._adds(None, servers=[{"name": "pooled", "command": "stub", "env": []}])

    def test_the_first_server_of_an_agent_only_adds(self) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import (
            only_adds_servers,
            projection_fingerprint,
        )

        def digest(agent: dict) -> Any:
            return projection_fingerprint({"mcpServers": []}, "", projection=[agent])

        rule = {"capability": "mcp", "match": ["extra/*"], "effect": "allow"}
        before = {"id": "a", "tools": ["fs_read"], "permissions": {"rules": []}}
        after = {
            "id": "a",
            "tools": ["fs_read", "@extra"],
            "allowedTools": ["@extra"],
            "mcpServers": {"extra": {"command": "x"}},
            "permissions": {"rules": [rule]},
        }
        assert only_adds_servers(digest(before), digest(after))
        assert not only_adds_servers(digest(after), digest(before))

    def test_only_the_agent_a_load_starts_in_is_no_difference(self) -> None:
        from kiro_crew.acp.kas_start_agent import START_AGENT_ID, with_start_agent
        from kiro_crew.acp.mcp_projection_fingerprint import (
            only_adds_servers,
            projection_fingerprint,
        )

        def digest(batch: Any) -> Any:
            return projection_fingerprint({"_meta": {"kiro": {"customAgents": batch}}}, "")

        assert only_adds_servers(digest(_BATCH), digest(with_start_agent(_BATCH)))

        # A person's own agent of that id is compared like any other.
        def named(url: str) -> list[dict]:
            return [*_BATCH, {"id": START_AGENT_ID, "mcpServers": {"r": {"url": url}}}]

        assert not only_adds_servers(
            digest(named("https://old.example")), digest(named("https://new.example"))
        )

    def test_an_added_server_with_a_tool_off_only_adds(self) -> None:
        def change(agent: dict) -> None:
            self._add(agent)
            agent["excludedTools"] = ["@extra/write"]

        assert self._adds(change)

    @pytest.mark.parametrize("name", ["mcp", "builtin", "powers", "subagent", "*", "a/b"])
    def test_a_name_that_reads_as_more_than_one_server_does_not_only_add(self, name) -> None:
        assert not self._adds(lambda agent: self._add(agent, name))

    def test_a_new_reference_to_a_server_it_has_does_not_only_add(self) -> None:
        def change(agent: dict) -> None:
            self._add(agent)
            agent["excludedTools"] = ["@docs"]

        assert not self._adds(change)

    def test_a_shell_rule_that_reads_like_a_server_is_compared(self) -> None:
        def change(agent: dict) -> None:
            self._add(agent, "bin")
            agent["permissions"]["rules"][1]["match"].append("bin/tool")

        assert not self._adds(change)

    def test_a_plain_digest_never_only_adds(self) -> None:
        from kiro_crew.acp.mcp_projection_fingerprint import only_adds_servers

        assert not only_adds_servers("a" * 64, self._digest(self._add))

    def test_the_parts_hold_no_value(self) -> None:
        def change(agent: dict) -> None:
            for name in ("DOCS_KEY", "name", "id"):
                agent["mcpServers"]["docs"]["env"][name] = "plain-text-secret"
            agent["mcpServers"]["docs"]["args"] = ["--key=plain-text-secret"]

        assert "plain-text-secret" not in json.dumps(self._digest(change).parts)
