"""Main's own tests for ``test_acp_runtime.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import (
    _feed,
    _make_runtime,
    _next,
    _start_reader,
    _stop_reader,
)

from kiro_crew.acp.harness import SessionExtras
from kiro_crew.acp.kas_permissions import CREW_ONLY_ENTRY_KEYS
from kiro_crew.acp.kas_settings_mcp import finish_settings_mcp
from kiro_crew.acp.kas_start_agent import START_AGENT_ID, with_start_agent
from kiro_crew.acp.runtime import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
)
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


# ── Harness ──


@pytest.fixture
def kas_readiness_wire(monkeypatch, tmp_path):
    """Real demux and session startup; only the subprocess and clock are fake.

    The fake stdout (``_RunningLoopStreamReader``) binds its loop on the first suspending
    read, so it uses the test's loop, not the fixture-setup loop.
    """
    from types import SimpleNamespace

    import kiro_crew.acp.runtime as runtime_mod
    import kiro_crew.acp.session_handle as sh

    rt, reader, proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._work_dir = tmp_path
    clock = [0.0]
    monkeypatch.setattr(sh, "time", SimpleNamespace(time=time.time, monotonic=lambda: clock[0]))
    monkeypatch.setattr(rt, "_session_start_budget", AsyncMock(return_value=30.0))
    monkeypatch.setattr(
        rt,
        "_kas_custom_agents",
        AsyncMock(
            return_value=SessionExtras(
                custom_agents=[
                    {
                        "id": "worker",
                        "tools": ["@kirocrew-core", "@kirocrew-dashboard"],
                        "mcpServers": {"kirocrew-core": {}, "external": {}},
                    },
                    {"id": "inactive", "mcpServers": {"kirocrew-work": {}}},
                ]
            )
        ),
    )
    sent = asyncio.Queue()
    reads = asyncio.Queue()
    proc.stdin.write.side_effect = lambda raw: sent.put_nowait(json.loads(raw))
    original_init = AcpSessionHandle.__init__

    def observe_queue(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        get = self._queue.get

        async def observed_get():
            reads.put_nowait(None)
            return await get()

        monkeypatch.setattr(self._queue, "get", observed_get)

    monkeypatch.setattr(AcpSessionHandle, "__init__", observe_queue)

    async def take(queue):
        return await _next(queue, what="the next frame on the wire")

    def status(
        state="connecting", sid="ready-session", *, origin="client", extra_servers=(), **extra
    ):
        # ``origin=None`` reproduces the captured kiro-cli 2.18.0 wire: no
        # ``_meta`` on ANY entry, not a foreign origin on one of them.
        meta = (
            {}
            if origin is None
            else {"_meta": {"kiro": {"resource": {"source": {"origin": origin}}}}}
        )
        _feed(
            reader,
            {
                "method": "_kiro/mcp/status",
                "params": {
                    "sessionId": sid,
                    "servers": [
                        {"name": "kirocrew-core", "status": state, **meta, **extra},
                        {"name": "kirocrew-dashboard", "status": "connected", **meta},
                        {"name": "external", "status": "failed", "errorMessage": "irrelevant"},
                        *({"name": name, "status": "connected", **meta} for name in extra_servers),
                    ],
                },
            },
        )

    def tags(*names, sid="ready-session"):
        _feed(
            reader,
            {
                "method": "_kiro/tools/didChange",
                "params": {
                    "sessionId": sid,
                    "tags": [{"source": "mcp", "tag": f"@{name}/some_tool"} for name in names],
                },
            },
        )

    async def handshake(
        resume,
        *,
        switch=True,
        pre_ready=False,
        pre_frames=(),
        injected=None,
        session_key="",
        agent_name="worker",
    ):
        kwargs = {"cwd": tmp_path, "agent": agent_name, "session_key": session_key}
        servers = injected if injected is not None else [{"name": "kirocrew-dashboard"}]
        if resume:
            # Load gets the session injection through the existing overlay seam.
            # ``**_kw``: the real signature takes the session's checkout as
            # ``work_dir``, and a double that refuses it makes ``load_session``
            # raise before it ever reaches the wire, so every assertion below
            # fails as a handshake timeout instead of naming the double.
            monkeypatch.setattr(
                runtime_mod,
                "pooled_session_servers",
                lambda *_, **_kw: servers,
            )
            start = rt.load_session("", "ready-session", **kwargs)
        else:
            start = rt.create_session(mcp_servers=servers, **kwargs)
        task = asyncio.create_task(start)
        request = await take(sent)
        assert request["method"] == (METHOD_SESSION_LOAD if resume else METHOD_SESSION_NEW)
        # The projection reaches the wire with the ACTIVE agent's hoistable
        # managed declarations carried in the session-level array instead of the
        # block (``hoist_servers_for_session``); everything else is byte-identical.
        projection = rt._kas_custom_agents.return_value.custom_agents
        sent_agents = request["params"]["_meta"]["kiro"]["customAgents"]
        # A batch whose agent keeps servers in its block also registers the start
        # agent, after the batch (kas_start_agent). A new session starts in it; a
        # load names no mode, since the engine resumes in the one it stored.
        own = [a for a in sent_agents if a.get("id") != START_AGENT_ID]
        held = with_start_agent(own) is not None
        assert sent_agents == (with_start_agent(own) or own)
        if resume:
            assert "modeId" not in request["params"]["_meta"]["kiro"]
        else:
            started_in = request["params"]["_meta"]["kiro"]["modeId"]
            assert started_in == (START_AGENT_ID if held else own[0]["id"])
        sent_agents = own
        assert len(sent_agents) == len(projection)
        wire_names = [entry["name"] for entry in request["params"]["mcpServers"]]
        assert len(wire_names) == len(set(wire_names)), "a name must appear once on the wire"
        for sent_agent, projected in zip(sent_agents, projection):
            hoisted = {
                name
                for name, entry in (projected.get("mcpServers") or {}).items()
                if projected.get("id") == agent_name
                and name in KIROCREW_BIN_MCP_SERVERS
                and isinstance(entry.get("command"), str)
                and entry.get("command")
                and name not in {e["name"] for e in servers}
            }
            expected = dict(projected)
            kept = {
                k: v for k, v in (projected.get("mcpServers") or {}).items() if k not in hoisted
            }
            if kept:
                expected["mcpServers"] = kept
            else:
                expected.pop("mcpServers", None)
            # The envelope applies the mcp.json stamp, then drops Crew-only keys.
            expected = {
                k: v
                for k, v in finish_settings_mcp(expected).items()
                if k not in CREW_ONLY_ENTRY_KEYS
            }
            assert sent_agent == expected
            for name in hoisted:
                assert name in wire_names
                element = next(e for e in request["params"]["mcpServers"] if e["name"] == name)
                assert element["type"] == "stdio"
                # The resume path owns its array, so its session token rides on
                # the hoisted element; create_session is handed an explicit array
                # here, which mints none.
                tokens = [pair for pair in element["env"] if pair["name"] == STUB_SESSION_TOKEN_ENV]
                assert len(tokens) == (1 if resume else 0) and all(p["value"] for p in tokens)
                declared_env = [
                    {"name": k, "value": str(v)}
                    for k, v in (projected["mcpServers"][name].get("env") or {}).items()
                ]
                if not tokens:
                    assert element["command"] == projected["mcpServers"][name]["command"]
                    assert element["env"] == declared_env
                    continue
                # A tokened element launches the managed invocation, never the
                # spec's (KAS spawns it; gatewayd's own-binary check never runs).
                from kiro_crew.agent import _managed_mcp_env, managed_mcp_spec_entry

                managed = managed_mcp_spec_entry(name, include_opt_in=True)
                assert element["command"] == managed["command"]
                assert element["args"] == [str(a) for a in managed.get("args", [])]
                assert [p for p in element["env"] if p not in tokens] == [
                    p
                    for p in declared_env
                    if p["name"] in ("KIROCREW_PORT", "KIROCREW_SESSION_KEY")
                ] + [{"name": k, "value": v} for k, v in _managed_mcp_env().items()]
        if pre_ready:
            status("connected")
            tags("kirocrew-core", "kirocrew-dashboard")
        for frame in pre_frames:
            _feed(reader, frame)
        _feed(
            reader,
            {
                "id": request["id"],
                "result": {
                    "sessionId": "ready-session",
                    "modes": {
                        "currentModeId": "before" if switch else agent_name,
                        "availableModes": [{"id": agent_name}],
                    },
                },
            },
        )
        mode = await take(sent)
        assert mode["method"] == METHOD_SET_MODE
        _feed(reader, {"id": mode["id"], "result": {}})
        return task

    return SimpleNamespace(
        runtime=rt,
        reader=reader,
        sent=sent,
        reads=reads,
        take=take,
        clock=clock,
        status=status,
        tags=tags,
        handshake=handshake,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["new", "load"])
@pytest.mark.parametrize(
    "state",
    [
        "failed",
        "disabled",
        "authorization",
        "timeout",
        "unreported",
        "foreign-only",
        "missing-catalog",
        "legacy-provenance",
    ],
)
async def test_kas_readiness_refuses_failure_or_missing_report(
    kas_readiness_wire, monkeypatch, resume, state
):
    import kiro_crew.acp.runtime_session_load as load_mod
    from kiro_crew.acp.session_handle import AcpRequestTimeout

    monkeypatch.setattr(load_mod, "_declared_governed", lambda: False)
    wire = kas_readiness_wire
    reader_task = await _start_reader(wire.runtime)
    start = None
    try:
        start = await wire.handshake(resume)
        await wire.take(wire.reads)
        if state in ("timeout", "missing-catalog"):
            wire.clock[0] = 31.0
            wire.status("connected" if state == "missing-catalog" else "connecting")
        elif state == "unreported":
            # No report at all and registry mode off: silence is not proof of a
            # governed drop, so the start still fails.
            wire.clock[0] = 31.0
            _feed(
                wire.reader, {"method": "session/update", "params": {"sessionId": "ready-session"}}
            )
        elif state == "foreign-only":
            # Only a same-named server that is not this session's own: it stays
            # pending and must never pass for a server the host did not start.
            wire.clock[0] = 31.0
            wire.status("connected", origin="global")
        elif state == "authorization":
            wire.status(
                "connecting", failedAuthorization=True, errorMessage="authorization required"
            )
        elif state == "legacy-provenance":
            # Captured kiro-cli 2.18.0: connected with a catalog, tag to follow,
            # no origin anywhere. ``kirocrew-core`` reached the backend only via
            # the agent block (the fixture injects just ``kirocrew-dashboard``),
            # so it is refused before the timeout, naming the limit.
            wire.status("connected", origin=None, tools=[{"name": "ping", "disabled": False}])
            wire.tags("kirocrew-core", "kirocrew-dashboard")
        else:
            wire.status(state, errorMessage="managed test failure")
        expected = (
            AcpRequestTimeout
            if state in ("timeout", "unreported", "foreign-only", "missing-catalog")
            else AcpRuntimeError
        )
        if not resume:
            deletion = await wire.take(wire.sent)
            assert deletion["method"] == "_kiro/session/delete"
            assert deletion["params"] == {"sessionId": "ready-session"}
            _feed(wire.reader, {"id": deletion["id"], "result": {}})
        with pytest.raises(expected, match="kirocrew-core") as raised:
            await await_until(start, what="the session start")
        if state == "legacy-provenance":
            assert "connected without provenance" in str(raised.value)
            assert "reports no MCP server origin" in str(raised.value)
        assert wire.sent.empty(), "A failed startup must not prompt or delete a retained session"
        assert "ready-session" not in wire.runtime._session_queues
    finally:
        if start is not None and not start.done():
            start.cancel()
        if start is not None:
            await asyncio.gather(start, return_exceptions=True)
        await _stop_reader(reader_task)


# ── The _await_routed helper itself ──


# ── Notification routing by sessionId ──


# ── Response routing by id ──
