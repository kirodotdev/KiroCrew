"""An unattended run waits for its agent spec's MCP servers, and names the missing ones.

The session's own init drain stops about a second after the first server reports,
so a slow server (a ``node``-launched one, say) can still be booting when the first
prompt goes out, and that turn runs without its tools. In chat a person notices and
retries; in a webhook, cron, workflow or heartbeat run nobody does. So an unattended
run holds its first prompt, bounded, until every server the agent spec declares has
reported, and a run that still lacks one says which, with a distinct webhook outcome.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _bounded, _make_runtime, _register

from kiro_crew import webhooks
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp import runtime_session_load
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import (
    ACP_BACKEND_KIRO,
    EVENT_COMPLETE,
    EVENT_MCP_SERVER_INIT_FAILURE,
    EVENT_MCP_SERVER_INITIALIZED,
    EVENT_TEXT_CHUNK,
    METHOD_KAS_MCP_STATUS,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk import mcp_problems
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.testing.wait import (
    DEFAULT_PROGRESS_WINDOW_SECS,
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)

_SPEC = {"mcpServers": {"atlassian": {"url": "x"}, "azure-devops": {"command": "node"}}}


def _initialized(session_id: str, server: str) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "method": "_kiro.dev/mcp/server_initialized",
            "params": {"sessionId": session_id, "serverName": server},
        }
    )


# ── The report: what the spec declares ──────────────────────────────────────


def test_declared_servers_skip_disabled_ones_and_survive_until_the_next_session():
    report = McpSessionReport()
    report.begin_session([])
    report.record_declared(
        {"mcpServers": {"a": {}, "off": {"disabled": True}, "b": {"disabled": False}}}
    )

    assert report.declared == ("a", "b")
    assert report.declared_unreported() == ("a", "b")

    report.record_event(EVENT_MCP_SERVER_INITIALIZED, "a")
    report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "b", "boom")
    # Failed counts as reported (nothing more to wait for), not as ready.
    assert report.declared_unreported() == ()
    assert report.declared_not_ready() == ("b",)

    report.begin_session([])
    assert report.declared == ()


def test_servers_past_the_cap_are_counted_and_never_read_as_ready():
    from kiro_crew.acp.mcp_session_report import STATUS_CAP

    report = McpSessionReport()
    report.begin_session([])
    names = [f"s{i}" for i in range(STATUS_CAP + 1)]
    report.record_declared({"mcpServers": {name: {} for name in names}})
    for name in names[:STATUS_CAP]:
        report.record_event(EVENT_MCP_SERVER_INITIALIZED, name)

    assert report.declared_omitted == 1
    assert report.declared_not_ready() == ("1 more declared server(s), not tracked",)

    report.begin_session([])
    assert report.declared_omitted == 0


def test_65_declared_servers_that_all_connected_leave_nothing_not_ready():
    """One bound for every reader: the wait, the notice and the live reading agree."""
    report = McpSessionReport()
    report.begin_session([])
    names = [f"s{i}" for i in range(65)]
    report.record_declared({"mcpServers": {name: {} for name in names}})
    for name in names:
        report.record_event(EVENT_MCP_SERVER_INITIALIZED, name)

    assert report.declared_not_ready() == ()
    assert report.declared_never_reported() == ()
    assert report.not_ready() == {}


def test_a_server_muted_with_a_non_boolean_disabled_is_not_waited_for():
    """The launch reads any ``disabled`` but absent or ``false`` as muted."""
    report = McpSessionReport()
    report.begin_session([])
    report.record_declared({"mcpServers": {"odd": {"disabled": "yes"}, "on": {"disabled": False}}})

    assert report.declared == ("on",)


def test_a_spec_with_no_server_mapping_declares_nothing():
    report = McpSessionReport()
    for spec in (None, {}, {"mcpServers": None}, {"mcpServers": ["a"]}):
        report.record_declared(spec)
        assert report.declared == ()


def test_the_runtime_records_the_spec_servers_on_a_host_that_reports_them():
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])

    rt._guard_unresolved_mcp_refs(handle, _SPEC, "kirocrew", [])

    assert handle.mcp_session_report().declared == ("atlassian", "azure-devops")


def test_the_kas_runtime_declares_the_spec_servers_its_wire_array_carries():
    """KAS reports each wire server in ``_kiro/mcp/status``, so a cron waits for
    them; a spec server Crew held back never reports and is not waited for."""
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_KAS)
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])

    rt._guard_unresolved_mcp_refs(handle, _SPEC, "kirocrew", [{"name": "azure-devops"}])

    assert handle.mcp_session_report().declared == ("azure-devops",)


def test_the_kas_runtime_declares_the_spec_servers_its_active_custom_agent_keeps():
    """A third-party server stays in the active agent's ``mcpServers`` on
    session/new rather than the wire array; KAS starts and reports it, so a cron
    waits for it too. Another agent's block delivers nothing to this session."""
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    rt = AcpRuntime(work_dir="/tmp", acp_backend=ACP_BACKEND_KAS)
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])
    handle.kas_projected_agent = "kirocrew"
    handle.kas_registered_agents = [
        {"id": "other", "mcpServers": {"azure-devops": {}}},
        {"id": "kirocrew", "mcpServers": {"atlassian": {"url": "x"}}},
    ]

    rt._guard_unresolved_mcp_refs(handle, _SPEC, "kirocrew", [])

    assert handle.mcp_session_report().declared == ("atlassian",)


def test_the_runtime_records_nothing_when_it_expects_no_mcp_reports():
    """No frame would ever come, so a wait would only burn the bound."""
    rt, _, _ = _make_runtime()
    rt._expect_mcp_reports = False
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])

    rt._guard_unresolved_mcp_refs(handle, _SPEC, "kirocrew", [])

    assert handle.mcp_session_report().declared == ()


def test_the_client_records_the_spec_servers_only_on_a_reporting_host(tmp_path):
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    kiro = AcpClient(work_dir=tmp_path)
    kiro._mcp_ref_spec = _SPEC
    kiro._mcp_report.begin_session([])
    kiro._guard_unresolved_mcp_refs([])
    assert kiro._mcp_report.declared == ("atlassian", "azure-devops")

    claude = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    claude._mcp_ref_spec = _SPEC
    claude._mcp_report.begin_session([])
    claude._guard_unresolved_mcp_refs([])
    assert claude._mcp_report.declared == ()


# ── Servers the spec mounts from mcp.json ───────────────────────────────────

#: A spec that defines no server of its own and opts in to the user's mcp.json.
_OPTED_IN = {"includeMcpJson": True, "mcpServers": {}}


def _global_mcp_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, servers: dict) -> None:
    """A kiro home of the test's own whose ``settings/mcp.json`` holds *servers*."""
    home = tmp_path / "kiro-home"
    (home / "settings").mkdir(parents=True)
    (home / "settings" / "mcp.json").write_text(
        json.dumps({"mcpServers": servers}), encoding="utf-8"
    )
    monkeypatch.setattr("kiro_crew.agent._KIRO_MCP_JSON", home / "settings" / "mcp.json")


def test_the_report_also_waits_for_the_servers_named_from_mcp_json():
    report = McpSessionReport()
    report.begin_session([])
    report.record_declared({"mcpServers": {"own": {}}}, mcp_json=("slow", "own"))

    assert report.declared == ("own", "slow")
    report.record_event(EVENT_MCP_SERVER_INITIALIZED, "own")
    assert report.declared_unreported() == ("slow",)


def test_the_client_waits_for_a_server_only_the_global_mcp_json_defines(tmp_path, monkeypatch):
    _global_mcp_json(tmp_path, monkeypatch, {"slow": {"command": "npx"}})
    monkeypatch.setattr(client_mod, "agent_spec_snapshot", lambda _a, **_k: dict(_OPTED_IN))
    client = AcpClient(work_dir=tmp_path / "work", agent="kirocrew")

    client._prepare_spawn_workspace()
    client._mcp_report.begin_session([])
    client._guard_unresolved_mcp_refs([])

    assert client._mcp_report.declared_unreported() == ("slow",)
    client._mcp_report.record_event(EVENT_MCP_SERVER_INITIALIZED, "slow")
    assert client._mcp_report.declared_unreported() == ()


def test_the_runtime_waits_for_a_server_only_the_global_mcp_json_defines(tmp_path, monkeypatch):
    _global_mcp_json(tmp_path, monkeypatch, {"slow": {"command": "npx"}})
    monkeypatch.setattr(runtime_mod, "agent_spec_snapshot", lambda _a, **_k: dict(_OPTED_IN))
    monkeypatch.setattr(runtime_mod, "pooled_session_servers", lambda *_a, **_k: [])
    servers, spec, mcp_json, _dropped = runtime_mod._pooled_session_servers_and_ref_spec(
        None, "kirocrew", ACP_BACKEND_KIRO, tmp_path / "work"
    )
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session(servers)

    rt._guard_unresolved_mcp_refs(handle, spec, "kirocrew", servers, mcp_json)

    assert handle.mcp_session_report().declared_unreported() == ("slow",)


def test_without_the_opt_in_the_global_mcp_json_is_not_waited_for(tmp_path, monkeypatch):
    _global_mcp_json(tmp_path, monkeypatch, {"slow": {"command": "npx"}})
    monkeypatch.setattr(
        client_mod,
        "agent_spec_snapshot",
        lambda _a, **_k: {**_OPTED_IN, "includeMcpJson": False},
    )
    client = AcpClient(work_dir=tmp_path / "work", agent="kirocrew")

    client._prepare_spawn_workspace()
    client._mcp_report.begin_session([])
    client._guard_unresolved_mcp_refs([])

    assert client._mcp_report.declared == ()


# ── The shared-runtime session handle ───────────────────────────────────────


def _deliver(handle: AcpSessionHandle, frame) -> None:
    """Hand *frame* to the session as the runtime's reader does: report, then queue."""
    handle.mcp_session_report().fold_frame(frame)
    handle._queue.put_nowait(frame)


@pytest.mark.asyncio
async def test_handle_holds_the_first_prompt_for_a_slow_declared_server():
    """drain_init gives up on the slow server; the unattended wait does not."""
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    report = handle.mcp_session_report()
    report.begin_session([])
    report.record_declared(_SPEC)

    _deliver(handle, _initialized("sA", "atlassian"))
    await handle.drain_init(duration=0.2, idle_exit=0.01, no_report_ceiling=0.05)
    # The defect: the session would now prompt without the slow server.
    assert report.declared_unreported() == ("azure-devops",)

    waiter = asyncio.ensure_future(handle.wait_for_declared_mcp(60.0))
    _deliver(handle, _initialized("sA", "azure-devops"))
    missing = await await_until(waiter, what="the wait to end once the server reported")

    assert missing == ()
    assert report.declared_unreported() == ()


@pytest.mark.asyncio
async def test_handle_declared_wait_counts_an_owed_compaction_terminal():
    from kiro_crew.acp import stale_compaction
    from kiro_crew.acp.types import METHOD_COMPACTION_STATUS, JsonRpcMessage

    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    report = handle.mcp_session_report()
    report.begin_session([])
    report.record_declared({"mcpServers": {"atlassian": {}}})
    stale_compaction.discard_stale_compaction_status(handle, within_secs=0.0)
    q["sA"].put_nowait(
        JsonRpcMessage(
            method=METHOD_COMPACTION_STATUS,
            params={"status": {"type": "failed"}},
        )
    )
    _deliver(handle, _initialized("sA", "atlassian"))

    missing = await handle.wait_for_declared_mcp(1.0)

    assert missing == ()
    assert handle._unresolved_compaction_statuses is None
    assert handle._compaction_failed_at is None


@pytest.mark.asyncio
async def test_handle_wait_is_bounded_and_names_the_server_that_never_reported():
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    report = handle.mcp_session_report()
    report.begin_session([])
    report.record_declared(_SPEC)
    _deliver(handle, _initialized("sA", "atlassian"))

    missing = await _bounded(handle.wait_for_declared_mcp(0.05), what="the bounded wait")

    assert missing == ("azure-devops",)


@pytest.mark.asyncio
async def test_handle_wait_returns_at_once_when_nothing_is_declared():
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])

    # A long bound that the wait must not spend: nothing is outstanding.
    missing = await _bounded(handle.wait_for_declared_mcp(3600.0), what="an empty wait")

    assert missing == ()


@pytest.mark.asyncio
async def test_handle_wait_repoisons_a_dead_runtime():
    rt, _, _ = _make_runtime()
    q = _register(rt, "sA")
    handle = AcpSessionHandle("sA", q["sA"], rt)
    handle.mcp_session_report().begin_session([])
    handle.mcp_session_report().record_declared(_SPEC)
    q["sA"].put_nowait(None)

    missing = await _bounded(handle.wait_for_declared_mcp(3600.0), what="a dead runtime")

    assert missing == ("atlassian", "azure-devops")
    assert q["sA"].get_nowait() is None, "the next consumer must still see the death"


# ── A server the host's MCP registry dropped ────────────────────────────────

#: A spec entry for a catalog server. KAS gets it in the active agent's block as
#: a registry pointer (``kas_engine_features.registry_pointer``), in either mode.
_POINTER = {"type": "registry", "command": "npx"}
_GOVERNED_SPEC = {"mcpServers": {"kirocrew-core": {}, "users-hung": _POINTER, "slow": _POINTER}}


def _governed_status(**states: str) -> JsonRpcMessage:
    """The captured snapshot of a registry-governed host: what it dropped, by name."""
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={
            "sessionId": "sA",
            "servers": [{"name": name, "status": status} for name, status in states.items()],
            "accessMode": "registry",
            "accessModeFilteredServers": [{"name": "kirocrew-core"}, {"name": "users-hung"}],
            "unresolvedRegistryServers": [],
        },
    )


def _governed_session(tmp_path: Path, *own: str) -> tuple[AcpSessionHandle, dict]:
    """A KAS session set up as its start sets it up, *own* in the agent's block.

    The report opens with the wire roster and the spec guard declares what KAS
    was handed: Crew's server on the session, the spec's own in the block.
    """
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import ACP_BACKEND_KAS

    rt = AcpRuntime(work_dir=tmp_path, sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    agents = [{"id": "reporter", "mcpServers": {name: _POINTER for name in own}}]
    wire = [{"name": "kirocrew-core"}]
    params = {"sessionId": "sA", "mcpServers": wire, "_meta": {"kiro": {"customAgents": agents}}}
    queue: asyncio.Queue = asyncio.Queue()
    handle = AcpSessionHandle("sA", queue, rt, mcp_report=rt._open_mcp_report("sA", wire))
    rt._session_queues["sA"] = queue
    handle.kas_registered_agents, handle.kas_projected_agent = agents, "reporter"
    rt._guard_unresolved_mcp_refs(handle, _GOVERNED_SPEC, "reporter", wire)
    return handle, params


def _arrive(handle: AcpSessionHandle, frame: JsonRpcMessage) -> None:
    """As the runtime's reader hands a frame on: its own fold, then the queue."""
    handle._runtime._fold_mcp_frame(handle.session_id, frame)
    handle._queue.put_nowait(frame)


@pytest.mark.asyncio
async def test_a_start_nobody_waits_on_does_not_wait_for_a_server_the_registry_dropped(
    tmp_path, monkeypatch
):
    # Registry mode declared: the host dropped Crew's server and a catalog server.
    monkeypatch.setattr(runtime_session_load, "_declared_governed", lambda: True)
    # A cap past the bound below: only the report can end the wait in time.
    monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    handle, params = _governed_session(tmp_path, "users-hung")
    _arrive(handle, _governed_status())

    start = handle._runtime._wait_managed_mcp(handle, params, "reporter", 3600.0, 0)
    await finished(start, "the start's brief wait", timeout=DEFAULT_PROGRESS_WINDOW_SECS)

    report = handle.mcp_session_report()
    assert report.not_ready() == {"registry_dropped": ("kirocrew-core", "users-hung")}


@pytest.mark.asyncio
async def test_an_unattended_run_does_not_wait_for_a_server_the_registry_dropped(tmp_path, caplog):
    handle, _ = _governed_session(tmp_path, "users-hung", "slow")
    _arrive(handle, _governed_status(slow="connecting"))
    # The governed start gives up Crew's own dropped server and goes on.
    await _bounded(
        handle.wait_mcp_ready(("kirocrew-core",), 3600.0, governed=True), what="the start"
    )
    caplog.set_level(logging.WARNING, logger=mcp_problems.__name__)

    waiter = asyncio.ensure_future(mcp_problems.wait_for_declared_mcp(handle, 3600.0))
    # Parked on the queue: the server still connecting keeps the wait.
    await async_wait_until(lambda: bool(handle._queue._getters))
    assert not waiter.done()
    _arrive(handle, _governed_status(slow="connected"))
    await _bounded(waiter, what="the unattended wait once the last server connected")

    assert handle.mcp_session_report().declared_not_ready() == ("kirocrew-core", "users-hung")
    lines = [r.getMessage() for r in caplog.records if r.name == mcp_problems.__name__]
    assert len(lines) == 1 and lines[0].endswith(": kirocrew-core, users-hung"), lines
    # The line says how long the run waited, not the bound it was given.
    waited = re.search(r"after a ([\d.]+)s wait", lines[0])
    assert waited and float(waited.group(1)) < 3600.0, lines[0]


# ── The dedicated-transport client ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_client_keeps_draining_past_the_idle_window_for_a_declared_server(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._mcp_notifications = []
    client._mcp_report.begin_session([])
    client._mcp_report.record_declared({"mcpServers": {"azure-devops": {}}})
    reads = {"n": 0}

    async def quiet_then_report(timeout=2.0):
        # Several empty reads first: a booting server is quiet, which must not
        # end the wait the way it ends the ordinary drain.
        reads["n"] += 1
        return _initialized("s", "azure-devops") if reads["n"] == 4 else None

    client._read_message = quiet_then_report

    missing = await _bounded(client.wait_for_declared_mcp(3600.0), what="the client wait")

    assert missing == ()
    assert reads["n"] == 4, "the wait should end on the report, not read past it"


@pytest.mark.asyncio
async def test_client_wait_is_bounded(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._mcp_notifications = []
    client._mcp_report.begin_session([])
    client._mcp_report.record_declared({"mcpServers": {"azure-devops": {}}})
    client._read_message = AsyncMock(return_value=None)

    missing = await _bounded(client.wait_for_declared_mcp(0.05), what="the bounded client wait")

    assert missing == ("azure-devops",)


@pytest.mark.asyncio
async def test_client_wait_ends_once_the_hosts_registry_dropped_the_server(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._mcp_notifications = []
    client._mcp_ref_spec = {"mcpServers": {"users-hung": {"command": "npx"}}}
    client._mcp_report.begin_session([])
    client._guard_unresolved_mcp_refs([])
    dropped = JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"servers": [], "accessModeFilteredServers": [{"name": "users-hung"}]},
    )
    # Quiet after the drop; a wait that reads on stops at the fourth read.
    client._read_message = AsyncMock(side_effect=[dropped, None, None, AcpError("read on")])

    missing = await _bounded(client.wait_for_declared_mcp(3600.0), what="the client wait")

    assert missing == ("users-hung",)
    assert client._read_message.await_count == 1, "the wait should end on the drop"


# ── A webhook run ───────────────────────────────────────────────────────────

_SESSION_KEY = f"{H._HOOK_SESSION_PREFIX}mcp-wait"


class _FakeClient:
    """A session whose spec declares two servers; one reports only if waited for."""

    def __init__(self, *, slow_reports: bool) -> None:
        self._report = McpSessionReport()
        self._report.begin_session([])
        self._report.record_declared(_SPEC)
        self._report.record_event(EVENT_MCP_SERVER_INITIALIZED, "atlassian")
        self._slow_reports = slow_reports
        self.waits: list[float] = []
        self.prompted_with_tools: bool | None = None
        self._agent = "kirocrew"
        self._model = "test-model"

    def mcp_session_report(self) -> McpSessionReport:
        return self._report

    def is_process_alive(self) -> bool:
        return True

    async def wait_for_declared_mcp(self, timeout: float) -> tuple[str, ...]:
        self.waits.append(timeout)
        if self._slow_reports:
            self._report.record_event(EVENT_MCP_SERVER_INITIALIZED, "azure-devops")
        return self._report.declared_not_ready()

    async def stream(self, _message: str):
        self.prompted_with_tools = not self._report.declared_not_ready()
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the agent answer")
        yield AcpEvent(kind=EVENT_COMPLETE)


def _state(client: _FakeClient, *, is_new: bool = True) -> MagicMock:
    state = MagicMock(memory_startup_task=None)
    state.context_builder = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, is_new, False))
    state.sessions.record_success = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.owner_id = None
    state.slack_client = None
    state.notify = MagicMock()
    return state


@pytest.fixture()
def wired(tmp_path, monkeypatch):
    monkeypatch.setattr(webhooks, "config_dir", lambda: Path(tmp_path))
    monkeypatch.setattr(H, "_HOOK_STORE_PATH", Path(tmp_path) / "hooks.json")
    monkeypatch.setattr(H, "_sel", lambda: MagicMock())
    from kiro_crew.dashboard.handlers import usage

    monkeypatch.setattr(usage, "_write_token_record", lambda *_a, **_k: None)
    H._reset_hook_inflight()
    yield
    H._reset_hook_inflight()


async def _run(state: MagicMock) -> dict:
    await H._hook_semaphore.acquire()
    await H._run_hook_agent(state, _SESSION_KEY, "hi", "Bot", None, True, 600)
    return webhooks.run_store().list_runs()[0]


@pytest.mark.asyncio
async def test_a_webhook_run_waits_for_its_slow_server_before_prompting(wired):
    client = _FakeClient(slow_reports=True)
    row = await _run(_state(client))

    assert client.waits == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]
    assert client.prompted_with_tools is True
    assert row["outcome"] == webhooks.OUTCOME_COMPLETED
    assert row["detail"] == "Delivered to notifications"


@pytest.mark.asyncio
async def test_a_webhook_run_still_missing_a_server_is_degraded_and_names_it(wired):
    state = _state(_FakeClient(slow_reports=False))
    row = await _run(state)

    assert row["outcome"] == webhooks.OUTCOME_DEGRADED
    assert row["missing_servers"] == ["azure-devops"]
    assert "azure-devops" in row["detail"]
    assert "atlassian" not in row["detail"]
    assert "Delivered to notifications" in row["detail"]
    assert "azure-devops" in state.notify.call_args.args[2]


@pytest.mark.asyncio
async def test_a_reused_session_does_not_wait_again(wired):
    client = _FakeClient(slow_reports=True)
    await _run(_state(client, is_new=False))

    assert client.waits == []


@pytest.mark.asyncio
async def test_a_failed_declared_server_is_named_once_in_the_run_detail(wired):
    """The failure line already names it with its reason; the notice does not repeat it."""
    client = _FakeClient(slow_reports=False)
    client._report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "azure-devops", "keytar missing")
    row = await _run(_state(client))

    assert row["outcome"] == webhooks.OUTCOME_DEGRADED
    assert row["detail"].count("azure-devops") == 1
    assert "keytar missing" in row["detail"]


@pytest.mark.asyncio
async def test_a_registry_dropped_server_is_degraded_and_named_as_dropped(wired):
    client = _FakeClient(slow_reports=False)
    client._report.record_frame(
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS,
            params={"servers": [], "accessModeFilteredServers": [{"name": "azure-devops"}]},
        ),
        owned=True,
    )
    client._report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "atlassian", "keytar missing")
    row = await _run(_state(client))

    assert row["outcome"] == webhooks.OUTCOME_DEGRADED
    assert row["missing_servers"] == ["atlassian", "azure-devops"]
    assert row["detail"] == (
        "Declared MCP servers the organization's MCP registry dropped (they will not start): "
        "azure-devops. MCP servers unusable in this run: failed to start: atlassian "
        "(keytar missing) | Delivered to notifications"
    )


def test_degraded_is_a_recordable_outcome():
    assert webhooks.OUTCOME_DEGRADED in webhooks.VALID_OUTCOMES


# ── A cron run ──────────────────────────────────────────────────────────────


def _cron_gateway(client: _FakeClient):
    from kiro_crew.slack.gateway import GatewayOrchestrator

    gw = GatewayOrchestrator.__new__(GatewayOrchestrator)
    gw.sessions = MagicMock()
    gw.sessions.get_pid = MagicMock(return_value=None)
    gw.ctx_builder = MagicMock()
    gw.slack = MagicMock()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    gw.conv_log = None
    gw.dashboard_state = MagicMock()
    gw._owner_id = "U000"
    gw.subagent_mgr = None
    gw._cron_injecting = {}
    gw._cron_runs_holding = set()
    gw._no_crons = False
    gw.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    gw.sessions.release = MagicMock()
    gw.sessions.reset = AsyncMock()
    gw.sessions.cancel_current = AsyncMock()
    gw.sessions.set_thread = AsyncMock()
    gw.sessions.set_channel = AsyncMock()
    gw.ctx_builder.build_message = MagicMock(return_value=("msg", None))
    gw.ctx_builder.hooks = MagicMock()
    gw._interactive_approval = MagicMock(return_value="cb")
    return gw


def _run_cron(
    client: _FakeClient,
    *,
    sequence: list[str] | None = None,
    persistent: bool = True,
    fail_call: int | None = None,
    job=None,
):
    from kiro_crew.cron import CronJob, CronSchedule

    job = job or CronJob(
        id="j1",
        name="poller",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=300),
        approval_mode="auto",
        channel="C123",
        agent_sequence=sequence or [],
        persistent_session=persistent,
    )
    gw = _cron_gateway(client)

    calls = {"n": 0}

    async def fake_stream(provider, msg, **kwargs):
        calls["n"] += 1
        if calls["n"] == fail_call:
            raise RuntimeError("the step failed")
        if sequence and calls["n"] == 2:
            # The server is up by the second step: only step 1 lacked it.
            provider.mcp_session_report().record_event(EVENT_MCP_SERVER_INITIALIZED, "azure-devops")
        provider.prompted_with_tools = not provider.mcp_session_report().declared_not_ready()
        return "the agent answer" if calls["n"] == 1 or not sequence else "the second answer"

    captured_cb = None
    with (
        patch("kiro_crew.slack.gateway.stream_and_collect", fake_stream),
        patch("kiro_crew.slack.gateway.CronService") as mock_cron_cls,
    ):

        def capture_cron(on_job=None, **kw):
            nonlocal captured_cb
            captured_cb = on_job
            svc = MagicMock()
            svc.start = AsyncMock()
            return svc

        mock_cron_cls.create = AsyncMock(side_effect=capture_cron)

        async def _init_and_run():
            await gw._init_cron()
            assert captured_cb is not None
            await captured_cb(job)

        asyncio.run(_init_and_run())
    return job


def test_a_cron_run_waits_for_its_slow_server_before_prompting():
    client = _FakeClient(slow_reports=True)
    job = _run_cron(client)

    assert client.waits == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]
    assert client.prompted_with_tools is True
    assert job.last_result == "the agent answer"


def test_a_cron_run_still_missing_a_server_names_it_in_the_result():
    job = _run_cron(_FakeClient(slow_reports=False))

    assert "azure-devops" in job.last_result
    assert job.last_result.endswith("the agent answer")


def test_the_next_run_of_a_cron_missing_the_same_server_does_not_repeat_the_note():
    first = _run_cron(_FakeClient(slow_reports=False))
    second = _run_cron(_FakeClient(slow_reports=False))

    assert "azure-devops" in first.last_result
    assert second.last_result == "the agent answer"


def test_a_cron_whose_note_drops_out_still_treats_the_same_answer_as_a_duplicate():
    """The warning leads only the first run, so it must not be part of the dedup key."""
    job = _run_cron(_FakeClient(slow_reports=False))
    posted = job.last_posted_hash
    _run_cron(_FakeClient(slow_reports=False), job=job)

    assert posted
    assert job.last_posted_hash == posted
    assert job.consecutive_dupes == 1


def test_a_cron_whose_server_goes_missing_posts_the_same_answer_with_the_warning():
    """A changed missing set is news: the same answer is not a duplicate then."""
    job = _run_cron(_FakeClient(slow_reports=True))
    posted = job.last_posted_hash
    _run_cron(_FakeClient(slow_reports=False), job=job)

    assert posted
    assert job.last_posted_hash != posted
    assert job.consecutive_dupes == 0
    assert "azure-devops" in job.last_result
    assert job.last_result.endswith("the agent answer")


def test_a_stateless_cron_missing_the_same_server_does_not_repeat_the_note():
    """Each fire of a stateless job gets its own session key; the note is the job's."""
    first = _run_cron(_FakeClient(slow_reports=False), persistent=False)
    second = _run_cron(_FakeClient(slow_reports=False), persistent=False)

    assert "azure-devops" in first.last_result
    assert second.last_result == "the agent answer"


def test_a_sequence_cron_keeps_an_early_steps_missing_server_note():
    """The next step's reply replaces result_text; the stored result keeps the note."""
    job = _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"])

    assert "azure-devops" in job.last_result
    assert job.last_result.endswith("the second answer")


def test_a_sequence_cron_whose_later_step_fails_still_names_the_server_next_fire():
    """A run that stored no result printed no note, so the next fire still prints it."""
    with pytest.raises(RuntimeError, match="the step failed"):
        _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"], fail_call=2)
    job = _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"])
    again = _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"])

    assert "azure-devops" in job.last_result
    assert job.last_result.endswith("the second answer")
    assert again.last_result == "the second answer"


def test_a_sequence_cron_repeating_an_agent_does_not_repeat_the_note_next_fire():
    """Both steps share one session key; the later clean step must not clear the run's note."""
    first = _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"])
    second = _run_cron(_FakeClient(slow_reports=False), sequence=["kirocrew", "kirocrew"])

    assert "azure-devops" in first.last_result
    assert "azure-devops" not in second.last_result
    assert second.last_result == "the second answer"


# ── A workflow agent step ───────────────────────────────────────────────────


class _WorkflowClient(_FakeClient):
    """A step session; a reuse's fresh conversation starts its servers again."""

    def __init__(self) -> None:
        super().__init__(slow_reports=True)

    async def new_conversation(self) -> None:
        # A fresh session/new: the slow server has not reported to it yet.
        self.__init__()

    def is_process_alive(self) -> bool:
        return True

    def set_delete_delay(self, _seconds: float) -> None:
        return None


class _WorkflowSessions:
    def __init__(self, client: _WorkflowClient) -> None:
        self.client = client
        self.seen: set[str] = set()

    async def get_or_create(self, key, **_kw):
        is_new = key not in self.seen
        self.seen.add(key)
        return self.client, is_new, False

    async def run_identity_check(self):
        return None

    def is_retiring(self, key):
        return False

    def release(self, key, *, cleanup=False):
        return None

    async def destroy(self, key):
        return None

    async def recycle_if_sandbox_tightened(self, key):
        # The sandbox tier never tightens in these tests.
        return False


@pytest.fixture()
def workflow_stream(monkeypatch):
    """Each prompt's view: the waits its session had made by then."""
    waits: list[list[float]] = []

    async def fake_stream(provider, _prompt, **_kw):
        waits.append(list(provider.waits))
        return "the agent answer"

    monkeypatch.setattr("kiro_crew.workflows.agent_exec.stream_and_collect", fake_stream)
    monkeypatch.setattr("kiro_crew.workflows.agent_pool.stream_and_collect", fake_stream)
    return waits


@pytest.mark.asyncio
async def test_a_workflow_step_waits_on_a_new_session_only(workflow_stream):
    from kiro_crew.workflows.agent_exec import build_agent_fn

    client = _WorkflowClient()
    agent_fn = build_agent_fn(_WorkflowSessions(client), run_id="wf1")
    await agent_fn("first", {"session": "chain"})
    await agent_fn("second", {"session": "chain"})

    assert workflow_stream[0] == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]
    assert client.waits == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]


@pytest.mark.asyncio
async def test_a_pooled_workflow_step_waits_on_each_fresh_conversation(workflow_stream):
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    client = _WorkflowClient()
    agent_fn, pool = build_pooled_agent_fn(
        _WorkflowSessions(client), run_id="wf2", max_workers=1, max_starting=1
    )
    try:
        await agent_fn("first", {})
        await agent_fn("second", {})
    finally:
        await pool.shutdown()

    assert workflow_stream == [[mcp_problems.UNATTENDED_MCP_WAIT_SECS]] * 2


@pytest.mark.asyncio
async def test_an_unpooled_workflow_chain_waits_on_its_new_session_only(workflow_stream):
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    client = _WorkflowClient()
    agent_fn, pool = build_pooled_agent_fn(_WorkflowSessions(client), run_id="wf3")
    try:
        await agent_fn("first", {"session": "chain"})
        await agent_fn("second", {"session": "chain"})
    finally:
        await pool.shutdown()

    assert workflow_stream[0] == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]
    assert client.waits == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]


# ── A heartbeat turn ────────────────────────────────────────────────────────


async def _heartbeat_result(
    client: _FakeClient,
    monkeypatch,
    *,
    is_new: bool = True,
    answer: str = "the agent answer",
    deliver: str = "",
) -> str:
    import kiro_crew.slack.gateway as gw_mod

    orch = gw_mod.GatewayOrchestrator.__new__(gw_mod.GatewayOrchestrator)
    orch.sessions = MagicMock()
    orch.sessions.get_or_create = AsyncMock(return_value=(client, is_new, False))
    orch.ctx_builder = MagicMock(conversation_log=None)
    orch.ctx_builder.build_message = MagicMock(return_value=("full message", None))
    orch.consolidator = None
    orch._heartbeat_approval = AsyncMock(return_value=True)
    orch._deliver_result = AsyncMock()

    async def fake_stream(provider, _message, **_kw):
        provider.prompted_with_tools = not provider.mcp_session_report().declared_not_ready()
        return answer

    started = {}

    async def fake_start(svc):
        started["on_task"] = svc._on_task

    monkeypatch.setattr(gw_mod, "stream_and_collect", fake_stream)
    monkeypatch.setattr(gw_mod, "persist_token_record_async", AsyncMock())
    monkeypatch.setattr(gw_mod.HeartbeatService, "start", fake_start)
    await orch._init_heartbeat()
    return await started["on_task"]("check the queue", deliver)


@pytest.mark.asyncio
async def test_a_heartbeat_turn_waits_for_its_slow_server_before_prompting(monkeypatch):
    client = _FakeClient(slow_reports=True)
    result = await _heartbeat_result(client, monkeypatch)

    assert client.waits == [mcp_problems.UNATTENDED_MCP_WAIT_SECS]
    assert client.prompted_with_tools is True
    assert result == "the agent answer"


@pytest.mark.asyncio
async def test_a_heartbeat_still_missing_a_server_names_it_in_the_result(monkeypatch):
    result = await _heartbeat_result(_FakeClient(slow_reports=False), monkeypatch)

    assert "azure-devops" in result
    assert result.endswith("the agent answer")


@pytest.mark.asyncio
async def test_the_next_heartbeat_missing_the_same_server_does_not_repeat_the_note(monkeypatch):
    await _heartbeat_result(_FakeClient(slow_reports=False), monkeypatch)
    result = await _heartbeat_result(_FakeClient(slow_reports=False), monkeypatch)

    assert result == "the agent answer"


@pytest.mark.asyncio
async def test_same_text_heartbeats_for_two_channels_each_carry_the_note(monkeypatch):
    first = await _heartbeat_result(
        _FakeClient(slow_reports=False), monkeypatch, deliver="slack:C1"
    )
    second = await _heartbeat_result(
        _FakeClient(slow_reports=False), monkeypatch, deliver="slack:C2"
    )

    assert "azure-devops" in first
    assert "azure-devops" in second


@pytest.mark.asyncio
async def test_a_kept_heartbeat_does_not_use_up_the_note_for_the_next_delivered_one(monkeypatch):
    """A HEARTBEAT_KEEP result is not delivered, so the next result still carries the note."""
    await _heartbeat_result(
        _FakeClient(slow_reports=False), monkeypatch, answer="not done yet HEARTBEAT_KEEP"
    )
    result = await _heartbeat_result(_FakeClient(slow_reports=False), monkeypatch)

    assert "azure-devops" in result
    assert result.endswith("the agent answer")


@pytest.mark.asyncio
async def test_a_reused_heartbeat_session_does_not_wait_again(monkeypatch):
    client = _FakeClient(slow_reports=True)
    await _heartbeat_result(client, monkeypatch, is_new=False)

    assert client.waits == []


# ── A sub-agent spawn ───────────────────────────────────────────────────────


def _spawn_coordinator(client: _FakeClient, *, is_new: bool = True) -> MagicMock:
    """A run coordinator whose manager hands *client* out on either arm."""
    manager = MagicMock()
    manager._create_shared_session = AsyncMock(return_value=client)
    manager._ensure_dedicated_start_priced = AsyncMock()
    manager._is_cc_provider = MagicMock(return_value=False)
    manager._sessions.get_or_create = AsyncMock(return_value=(client, is_new, False))
    return MagicMock(_manager=manager)


@pytest.fixture()
def spawn_facade(monkeypatch):
    """The session re-checks ``acquire_session`` reads off ``kiro_crew.subagent``, inert."""
    import kiro_crew.subagent as sa

    async def keep(client, *_a, **_k):
        return client

    async def reproject(_sessions, _key, _agent, claimed, _claim):
        return claimed

    monkeypatch.setattr(sa, "replace_stale_shared_session", keep)
    monkeypatch.setattr(sa, "invalidate_stale_kas_session", AsyncMock())
    monkeypatch.setattr(sa, "reproject_claimed_session", reproject)


async def _acquire(client: _FakeClient, *, shared: bool, is_new: bool = True) -> None:
    from kiro_crew.subagent_manager import turn_session

    info = MagicMock(id="sub1", parent_session_key="parent", root_session_key="")
    await turn_session.acquire_session(
        _spawn_coordinator(client, is_new=is_new),
        info,
        "subagent:sub1",
        "kirocrew",
        parent_policy="auto",
        extra_kwargs={},
        use_session_sharing=shared,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("shared", [True, False], ids=["shared-runtime", "dedicated"])
async def test_a_spawn_waits_for_its_slow_server_before_its_first_prompt(
    request, spawn_facade, shared, fabric
):
    """A spawn prompts as soon as its session opens, so the start's brief wait
    left a routed server that takes a few seconds out of its first turn. On a shared
    process it waits longer with the runtime fabric on: one engine starts every
    co-tenant's servers. With it off it waits main's 30 s either way."""
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    client = _FakeClient(slow_reports=True)
    await _acquire(client, shared=shared)

    want = (
        mcp_problems.SHARED_RUNTIME_MCP_WAIT_SECS
        if shared and fabric
        else mcp_problems.UNATTENDED_MCP_WAIT_SECS
    )
    assert client.waits == [want]
    assert client._report.declared_not_ready() == ()


@pytest.mark.asyncio
async def test_a_spawn_on_a_reused_session_does_not_wait_again(spawn_facade):
    client = _FakeClient(slow_reports=True)
    await _acquire(client, shared=False, is_new=False)

    assert client.waits == []


# ── The run's note: printed when it changes, not on every scheduled run ─────


def test_a_scheduled_run_names_its_missing_servers_once_until_the_set_changes():
    """A cron job runs on its own, so the same note led every result it sent."""
    report = McpSessionReport()
    provider = MagicMock(mcp_session_report=MagicMock(return_value=report))

    def run(ready: tuple[str, ...], key: str = "cron:job-a") -> str:
        report.begin_session([])
        report.record_declared(_SPEC)
        for name in ready:
            report.record_event(EVENT_MCP_SERVER_INITIALIZED, name)
        return mcp_problems.declared_mcp_not_ready_change(provider, key)

    first = run(())
    assert first.endswith("not ready in this run: atlassian, azure-devops")
    assert run(()) == ""
    # Another job is its own run: its first note is printed.
    assert run((), key="cron:job-b") == first
    assert run(("atlassian",)).endswith("not ready in this run: azure-devops")
    assert run(("atlassian", "azure-devops")) == ""
    # The servers fail again after a clean run: that is news, so it is printed.
    assert run(()) == first
