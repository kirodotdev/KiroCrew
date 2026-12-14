"""MCP Apps for servers the KAS engine connects itself (``acp.kas_mcp_apps``, ``mcp_apps_kas``).

The capability declaration and its gates, the ``_meta.kiro.mcpApp`` record on a
terminal tool-call update, which path owns a render, the view fetch and its retry
schedule, the KAS spool record and its render, and ``/api/mcp-apps/call`` for a
KAS record (``dashboard.handlers.kas_app_calls``): capability, governance, the
agent-not-running refusal, the engine's gate errors and the cancel of a call
Crew stops waiting for.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from mcp_apps_render_helpers import _FakeState

from kiro_crew import mcp_apps_kas, mcp_apps_render
from kiro_crew.acp import kas_mcp_apps, runtime_spawn_launch
from kiro_crew.acp._dispatch_parts.tool_result_events import _build_tool_result_event
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.dashboard.handlers import mcp_apps as mcp_apps_handlers
from kiro_crew.mcp_gateway import app_call
from kiro_crew.mcp_gateway.apps import MCP_APPS_MIME_TYPE, write_spool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_APP = {
    "serverName": "drawio",
    "toolName": "create_diagram",
    "resourceUri": "ui://drawio/app.html",
    "result": {"content": [{"type": "text", "text": "drawn"}], "structuredContent": {"n": 1}},
}
_HTML = [{"mimeType": MCP_APPS_MIME_TYPE, "text": "<p>d</p>", "_meta": {"ui": {"csp": "c"}}}]


@pytest.fixture
def spool_tmp(tmp_path, monkeypatch):
    d = tmp_path / "mcp-apps"
    monkeypatch.setenv("KIROCREW_MCP_APPS_SPOOL", str(d))
    monkeypatch.delenv("KIROCREW_MCP_APPS", raising=False)
    monkeypatch.setattr("kiro_crew.mcp_gateway.backend_mcp_apps._mcp_apps_enabled", lambda: True)
    return d


class _Report:
    def __init__(self, names: frozenset[str]) -> None:
        self.gateway_stub_names = names


class _Runtime:
    """A runtime whose engine answers getResource and callTool from scripted answers."""

    def __init__(self, *, resource: list[Any] | None = None, call: Any = None) -> None:
        self._mcp_apps_declared = True
        self._dead = False
        self._session_mcp_reports: dict[str, _Report] = {"sess-1": _Report(frozenset())}
        self._mcp_app_ask_routes: dict[Any, Any] = {}
        self._session_queues: dict[str, Any] = {}
        self.resource = resource if resource is not None else [{"contents": _HTML}]
        self.call = call
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def _send_and_await(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        self.sent.append((method, params))
        if method == kas_mcp_apps.METHOD_KAS_MCP_GET_RESOURCE:
            answer = self.resource.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return {}

    async def send_request_for_answer(self, method: str, params: dict[str, Any]) -> Any:
        self.sent.append((method, params))
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        if isinstance(self.call, Exception):
            future.set_exception(self.call)
        elif self.call is not None:
            future.set_result(self.call)
        return future


class _Client:
    kas_projected_agent = "kirocrew"

    def __init__(self, runtime: _Runtime | None) -> None:
        self.runtime = runtime

    def kas_mcp_app_channel(self) -> Any:
        return kas_mcp_apps.app_channel(self.runtime, "sess-1")


def _rpc_error(code: int, message: str, data: Any = None) -> AcpRuntimeError:
    exc = AcpRuntimeError(message)
    exc.rpc_error = {"code": code, "message": message, **({"data": data} if data else {})}
    return exc


# ── declaration ─────────────────────────────────────────────────────────────


def test_the_declaration_is_added_to_a_copy() -> None:
    base: dict[str, Any] = {"_meta": {"kiro": {"settings": {}}}}
    caps = kas_mcp_apps.with_mcp_apps(base)
    assert caps["_meta"]["kiro"]["mcpApps"] == {"mimeTypes": ["text/html;profile=mcp-app"]}
    assert caps["_meta"]["kiro"]["settings"] == {}
    assert "mcpApps" not in base["_meta"]["kiro"]


@pytest.mark.parametrize(
    "renders, enabled, declared", [(True, True, True), (True, False, False), (False, True, False)]
)
@pytest.mark.asyncio
async def test_a_spawn_declares_apps_only_when_its_harness_renders_and_the_switches_allow(
    monkeypatch, renders: bool, enabled: bool, declared: bool
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_gateway.backend_mcp_apps._mcp_apps_enabled", lambda: enabled)

    class _Harness:
        renders_mcp_apps = renders

    class _Rt:
        _harness = _Harness()
        _mcp_apps_declared = True

    rt = _Rt()
    caps = await runtime_spawn_launch._with_mcp_apps(rt, {})  # type: ignore[arg-type]
    assert rt._mcp_apps_declared is declared
    assert ("mcpApps" in caps.get("_meta", {}).get("kiro", {})) is declared


# ── the record on the update ────────────────────────────────────────────────


def _update(status: str, app: Any = _APP) -> dict[str, Any]:
    return {
        "toolCallId": "tc-1",
        "status": status,
        "rawInput": {"title": "t"},
        "content": [{"type": "content", "content": {"type": "text", "text": "drawn"}}],
        "_meta": {"kiro": {"serverName": "drawio", "mcpApp": app}},
    }


def test_a_completed_update_carries_its_app_and_arguments() -> None:
    event = _build_tool_result_event(_update("completed"))
    assert event is not None
    assert event.mcp_app == _APP
    assert event.mcp_app_input == {"title": "t"}


@pytest.mark.parametrize("status", ["in_progress", "failed"])
def test_a_running_or_failed_update_carries_no_app(status: str) -> None:
    event = _build_tool_result_event(_update(status))
    assert event is not None and event.mcp_app is None and event.mcp_app_input is None


@pytest.mark.parametrize(
    "meta",
    [
        None,
        {**_APP, "resourceUri": "https://drawio/app.html"},
        {**_APP, "serverName": ""},
        {**_APP, "toolName": 7},
    ],
)
def test_a_record_that_names_no_renderable_view_is_dropped(meta: Any) -> None:
    assert kas_mcp_apps.app_from_meta(meta) is None


# ── which path renders ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "marker, stubs, is_error, owns",
    [
        (False, frozenset(), False, True),
        (True, frozenset(), False, False),
        (False, frozenset({"drawio"}), False, False),
        (False, frozenset(), True, False),
    ],
)
def test_one_tool_call_renders_on_one_path(
    marker: bool, stubs: frozenset[str], is_error: bool, owns: bool
) -> None:
    app = kas_mcp_apps.app_from_meta({**_APP, "result": {"content": [], "isError": is_error}})
    assert app is not None
    assert kas_mcp_apps.owns_render(app, gateway_marker=marker, gateway_stubs=stubs) is owns


def test_only_a_stub_entry_on_the_session_array_is_the_gateways() -> None:
    servers = [
        {"name": "excalidraw", "command": "kirocrew-stub", "args": ["--target-command", "npx"]},
        {"name": "probe-app", "command": "python3", "args": ["probe.py"]},
        {"name": "broken", "command": "x", "args": ["--stub-flags-b64"]},
        "not-an-entry",
    ]
    assert kas_mcp_apps.gateway_stub_names(servers) == frozenset({"excalidraw"})
    assert kas_mcp_apps.gateway_stub_names(None) == frozenset()


def test_a_runtime_that_declared_no_apps_gives_no_channel() -> None:
    rt = _Runtime()
    rt._mcp_apps_declared = False
    assert kas_mcp_apps.app_channel(rt, "sess-1") is None
    rt._mcp_apps_declared, rt._dead = True, True
    assert kas_mcp_apps.app_channel(rt, "sess-1") is None


# ── the fetch ───────────────────────────────────────────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        self.now += secs


async def _fetch(rt: _Runtime, clock: _Clock) -> Any:
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None
    from kiro_crew.mcp_gateway.apps import parse_ui_contents

    return await kas_mcp_apps.fetch_ui_resource(
        channel.send,
        session_id="sess-1",
        server_name="drawio",
        uri="ui://drawio/app.html",
        app_tool_call_id="tc-1",
        parse=parse_ui_contents,
        sleep=clock.sleep,
        clock=clock,
    )


@pytest.mark.asyncio
async def test_a_failed_fetch_is_retried_on_the_schedule() -> None:
    rt = _Runtime(resource=[RuntimeError("down"), RuntimeError("down"), {"contents": _HTML}])
    clock = _Clock()
    assert await _fetch(rt, clock) == ("<p>d</p>", "c", None)
    assert clock.slept == [0.5, 1.0]
    method, params = rt.sent[0]
    assert method == "_kiro/mcp/getResource"
    assert params == {
        "sessionId": "sess-1",
        "serverName": "drawio",
        "uri": "ui://drawio/app.html",
        "appToolCallId": "tc-1",
    }


@pytest.mark.asyncio
async def test_retries_stop_inside_the_deadline() -> None:
    rt = _Runtime(resource=[RuntimeError("down")] * 10)
    clock = _Clock()
    with pytest.raises(kas_mcp_apps.FetchFailed):
        await _fetch(rt, clock)
    # 0.5 + 1 + 2 + 4 = 7.5 s; the 8 s wait would end at 15.5 s, inside 20 s.
    assert clock.slept == list(kas_mcp_apps.FETCH_RETRY_DELAYS_SECS)
    assert len(rt.sent) == 6


@pytest.mark.asyncio
async def test_a_view_that_does_not_parse_is_not_retried() -> None:
    rt = _Runtime(resource=[{"contents": [{"mimeType": "text/html", "text": "x"}]}])
    clock = _Clock()
    with pytest.raises(kas_mcp_apps.FetchFailed, match="refused"):
        await _fetch(rt, clock)
    assert clock.slept == [] and len(rt.sent) == 1


_FORGED = "x\n12:00:00 WARNING kiro_crew.security [PID 1]: SECURITY: forged"


def _one_line_logs(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every captured message, asserted to sit on one physical log line."""
    messages = [record.getMessage() for record in caplog.records]
    assert messages and all("\n" not in m for m in messages), messages
    return messages


@pytest.mark.asyncio
async def test_a_server_declared_uri_cannot_split_the_retry_log_line(caplog) -> None:
    rt = _Runtime(resource=[RuntimeError("down"), {"contents": _HTML}])
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None
    from kiro_crew.mcp_gateway.apps import parse_ui_contents

    clock = _Clock()
    caplog.set_level("INFO", logger="kiro_crew.acp.kas_mcp_apps")
    await kas_mcp_apps.fetch_ui_resource(
        channel.send,
        session_id="sess-1",
        server_name="drawio",
        uri="ui://" + _FORGED,
        app_tool_call_id="tc-1",
        parse=parse_ui_contents,
        sleep=clock.sleep,
        clock=clock,
    )
    assert any("retrying getResource" in m for m in _one_line_logs(caplog))
    # The engine still gets the URI exactly as the server declared it.
    assert rt.sent[0][1]["uri"] == "ui://" + _FORGED


# ── the spool record and its render ─────────────────────────────────────────


async def _spool(client: _Client, text: str = "drawn") -> str | None:
    return await mcp_apps_kas.spool_kas_app(
        client,
        mcp_app=_APP,
        tool_input={"title": "t"},
        text=text,
        tool_call_id="tc-1",
        producing_session_key="dashboard:7",
        agent="kirocrew",
    )


@pytest.mark.asyncio
async def test_a_kas_app_is_spooled_and_renders_through_the_shared_seam(spool_tmp) -> None:
    sid = await _spool(_Client(_Runtime()))
    assert sid is not None
    record = json.loads((spool_tmp / f"{sid}.json").read_text(encoding="utf-8"))
    assert {k: record[k] for k in ("origin", "server", "tool", "kas_session_id")} == {
        "origin": "kas",
        "server": "drawio",
        "tool": "create_diagram",
        "kas_session_id": "sess-1",
    }
    assert record["app_tool_call_id"] == "tc-1" and record["pool_digest"] == ""
    assert record["result_content"] == [{"type": "text", "text": "drawn"}]
    st = _FakeState()
    out, claimed = await mcp_apps_render.handle_tool_result(
        st,
        slot_key="7",
        tool_call_id="tc-1",
        text="drawn",
        producing_session_key="dashboard:7",
        spool_id=sid,
    )
    assert (out, claimed) == ("drawn", True)
    [(kind, payload)] = st.calls
    assert kind == "mcp_app_render" and payload["html"] == "<p>d</p>"
    assert payload["tool_input"] == {"title": "t"}


@pytest.mark.asyncio
async def test_a_server_declared_uri_cannot_split_the_spool_log_line(spool_tmp, caplog) -> None:
    caplog.set_level("INFO", logger="kiro_crew.mcp_apps_kas")
    sid = await mcp_apps_kas.spool_kas_app(
        _Client(_Runtime()),
        mcp_app=dict(_APP, resourceUri="ui://" + _FORGED),
        tool_input=None,
        text="drawn",
        tool_call_id="tc-1",
        producing_session_key="dashboard:7",
        agent="kirocrew",
    )
    assert sid is not None
    assert any("spooled KAS app" in m for m in _one_line_logs(caplog))


@pytest.mark.asyncio
async def test_a_chat_on_the_default_agent_records_the_agent_its_session_runs(spool_tmp) -> None:
    sid = await mcp_apps_kas.spool_kas_app(
        _Client(_Runtime()),
        mcp_app=_APP,
        tool_input=None,
        text="drawn",
        tool_call_id="tc-1",
        producing_session_key="dashboard:7",
        agent="",
    )
    assert sid is not None
    record = json.loads((spool_tmp / f"{sid}.json").read_text(encoding="utf-8"))
    assert record["agent"] == "kirocrew"


@pytest.mark.asyncio
async def test_no_record_when_the_gateway_owns_the_call(spool_tmp) -> None:
    marked = await _spool(_Client(_Runtime()), text=f"[kirocrew-mcp-app:{'a' * 32}] drawn")
    rt = _Runtime()
    rt._session_mcp_reports["sess-1"] = _Report(frozenset({"drawio"}))
    stubbed = await _spool(_Client(rt))
    assert marked is None and stubbed is None
    assert not spool_tmp.exists() or not any(spool_tmp.glob("*.json"))


@pytest.mark.asyncio
async def test_no_record_without_a_channel_or_with_the_switch_off(spool_tmp, monkeypatch) -> None:
    assert await _spool(_Client(None)) is None
    monkeypatch.setattr("kiro_crew.mcp_gateway.backend_mcp_apps._mcp_apps_enabled", lambda: False)
    rt = _Runtime()
    assert await _spool(_Client(rt)) is None
    assert rt.sent == []


# ── the call route ──────────────────────────────────────────────────────────


@pytest.fixture
def call_env(monkeypatch):
    @web.middleware
    async def _identity(request, handler):
        request["user"] = "local-app"
        request["app"] = ""
        return await handler(request)

    class _Sessions:
        def __init__(self) -> None:
            self.provider: Any = None

        def get_provider(self, key: str) -> Any:
            return self.provider if key == "dashboard:sess-cb" else None

    class _State:
        _restricted_keys: set = set()
        _slots: dict = {}
        owner_id = ""
        sessions = _Sessions()

    app = web.Application(middlewares=[_identity])
    app["state"] = _State()
    app.router.add_post("/api/mcp-apps/call", mcp_apps_handlers.api_mcp_apps_call)
    monkeypatch.setattr(app_call, "_governance_denial", lambda *a, **k: None)
    return app


def _kas_record(**over: Any) -> str:
    fields = {
        "origin": "kas",
        "server": "drawio",
        "tool": "create_diagram",
        "session_key": "dashboard:sess-cb",
        "agent": "kirocrew",
        "html": "<p>d</p>",
        "kas_session_id": "sess-1",
        "app_tool_call_id": "tc-1",
        **over,
    }
    return write_spool(fields)


async def _post(app: web.Application, sid: str, *, secret: str | None = None) -> Any:
    record = mcp_apps_render.load_spool(sid) or {}
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/mcp-apps/call",
            headers={"X-Session-Key": "dashboard:sess-cb"},
            json={
                "spool_id": sid,
                "callback_secret": record.get("callback_secret") if secret is None else secret,
                "tool": "poll",
                "arguments": {"k": 1},
            },
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_kas_record_call_goes_to_the_engine(call_env, spool_tmp) -> None:
    rt = _Runtime(call={"content": [{"type": "text", "text": "ok"}]})
    call_env["state"].sessions.provider = _Client(rt)
    status, body = await _post(call_env, _kas_record())
    assert status == 200 and body == {"result": {"content": [{"type": "text", "text": "ok"}]}}
    method, params = rt.sent[0]
    assert method == "_kiro/mcp/callTool"
    assert {k: v for k, v in params.items() if k != "callId"} == {
        "sessionId": "sess-1",
        "serverName": "drawio",
        "toolName": "poll",
        "arguments": {"k": 1},
        "appToolCallId": "tc-1",
    }


@pytest.mark.asyncio
async def test_a_gate_refusal_reaches_the_app_as_its_rpc_error(call_env, spool_tmp) -> None:
    gate = _rpc_error(-32602, "not visible to apps", {"gate": "not-app-visible"})
    call_env["state"].sessions.provider = _Client(_Runtime(call=gate))
    status, body = await _post(call_env, _kas_record())
    assert status == 200
    assert body["error"]["code"] == -32602
    assert body["error"]["data"] == {"gate": "not-app-visible"}


@pytest.mark.asyncio
@pytest.mark.parametrize("session", ["", "other"])
async def test_an_agent_not_running_is_refused_and_not_resumed(
    call_env, spool_tmp, session: str
) -> None:
    rt = _Runtime(call={"content": []})
    call_env["state"].sessions.provider = _Client(rt) if session else None
    sid = _kas_record(kas_session_id="sess-1" if not session else "sess-old")
    status, body = await _post(call_env, sid)
    assert status == 409 and body["code"] == "agent_not_running"
    assert "Send a message in the chat" in body["error"]
    assert rt.sent == []


@pytest.mark.asyncio
async def test_a_wrong_secret_or_a_governance_denial_is_refused(
    call_env, spool_tmp, monkeypatch
) -> None:
    rt = _Runtime(call={"content": []})
    call_env["state"].sessions.provider = _Client(rt)
    status, body = await _post(call_env, _kas_record(), secret="forged")
    assert (status, body["code"]) == (403, "invalid_callback_secret")
    monkeypatch.setattr(app_call, "_governance_denial", lambda *a, **k: "blocked by policy")
    status, body = await _post(call_env, _kas_record())
    assert (status, body["code"]) == (403, "governance_denied")
    status, body = await _post(call_env, _kas_record(agent=""))
    assert (status, body["code"]) == (403, "governance_denied")
    assert rt.sent == []


@pytest.mark.asyncio
async def test_a_call_crew_stops_waiting_for_is_cancelled_on_the_engine() -> None:
    rt = _Runtime(call=None)  # never answered
    channel = kas_mcp_apps.app_channel(rt, "sess-1")
    assert channel is not None
    task = asyncio.ensure_future(
        kas_mcp_apps.call_tool(
            channel.send_for_answer,
            channel.send,
            session_id="sess-1",
            server_name="drawio",
            tool_name="poll",
            arguments={},
            app_tool_call_id="tc-1",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    )
    while not rt.sent:
        await asyncio.sleep(0)
    # The caller is cancelled, as a stopping gateway cancels its handlers.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (call_method, call), (cancel_method, cancel) = rt.sent
    assert call_method == "_kiro/mcp/callTool"
    assert cancel_method == "_kiro/mcp/cancelCallTool"
    assert cancel == {"sessionId": "sess-1", "callId": call["callId"]}


@pytest.mark.asyncio
async def test_the_call_is_judged_against_the_ceiling_this_process_composed(
    call_env, spool_tmp, monkeypatch
) -> None:
    composed = object()
    seen: list[Any] = []

    def _denial(*args: Any, **kwargs: Any) -> str:
        seen.append(kwargs.get("composed_ceiling"))
        return "blocked by governance policy: bundled deny"

    class _Ctx:
        governance = composed

    monkeypatch.setattr(app_call, "_governance_denial", _denial)
    monkeypatch.setattr("kiro_crew.platform.context.current_context", lambda: _Ctx())
    call_env["state"].sessions.provider = _Client(_Runtime(call={"content": []}))
    status, body = await _post(call_env, _kas_record())
    assert (status, body["code"]) == (403, "governance_denied")
    assert seen == [composed]


@pytest.mark.asyncio
async def test_a_call_cancelled_after_it_was_sent_is_cancelled_on_the_engine_and_audited(
    call_env, spool_tmp, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import kas_app_calls

    audits: list[str] = []
    monkeypatch.setattr(kas_app_calls, "_audit", lambda outcome, *a: audits.append(outcome))
    rt = _Runtime(call=None)  # never answered
    call_env["state"].sessions.provider = _Client(rt)

    class _Req:
        app = call_env

    record = mcp_apps_render.load_spool(_kas_record()) or {}
    task = asyncio.ensure_future(
        kas_app_calls.kas_app_call(
            _Req(),  # type: ignore[arg-type]
            record,
            spool_id="s",
            callback_secret=record["callback_secret"],
            tool="poll",
            arguments={},
            caller_session="dashboard:sess-cb",
            redact=lambda v: v,
        )
    )
    while not rt.sent:
        await asyncio.sleep(0)
    # The handler is cancelled, as a stopping gateway cancels its handlers.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [method for method, _ in rt.sent] == ["_kiro/mcp/callTool", "_kiro/mcp/cancelCallTool"]
    assert audits == ["cancelled"]


@pytest.mark.asyncio
async def test_an_app_chosen_tool_name_cannot_split_the_call_failure_log_line(
    call_env, spool_tmp, caplog
) -> None:
    from kiro_crew.dashboard.handlers import kas_app_calls

    # No JSON-RPC answer: the engine's pipe broke, so the failure is only logged.
    call_env["state"].sessions.provider = _Client(_Runtime(call=RuntimeError("pipe closed")))

    class _Req:
        app = call_env

    record = mcp_apps_render.load_spool(_kas_record()) or {}
    caplog.set_level("INFO", logger="kiro_crew.dashboard.handlers.kas_app_calls")
    resp = await kas_app_calls.kas_app_call(
        _Req(),  # type: ignore[arg-type]
        record,
        spool_id="s",
        callback_secret=record["callback_secret"],
        tool="poll" + _FORGED,
        arguments={},
        caller_session="dashboard:sess-cb",
        redact=lambda v: v,
    )
    assert resp.status == 409
    assert any("KAS app call for" in m for m in _one_line_logs(caplog))


def test_the_dashboard_path_never_rereads_the_policy(monkeypatch) -> None:
    from kiro_crew.platform import governance

    def _reload() -> Any:
        raise AssertionError("the composition process must not re-read the policy")

    monkeypatch.setattr(governance, "load_security_policy", _reload)
    # No composed ceiling and no profile: an ungoverned host permits.
    assert (
        app_call._governance_denial(
            "drawio", "poll", "dashboard:sess-cb", agent="kirocrew", composed_ceiling=None
        )
        is None
    )


def test_a_crewmate_worker_is_governed_as_its_crewmate(monkeypatch) -> None:
    from kiro_crew import mate_worker
    from kiro_crew.mcp_gateway import mate_overlays

    worker = mate_overlays.MATE_WORKER_AGENT
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: type("E", (), {"member_id": "m-1"})(),
    )
    monkeypatch.setattr(mate_worker, "is_own_worker_execution", lambda e: True)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda m: "mate-file")
    identity = mate_overlays.session_governance_identity("dashboard:w", worker)
    assert identity == "crewmate:mate-file"
    assert mate_overlays.governance_agents(identity) == (worker, "crewmate:mate-file")
    # Any other agent is itself; a worker whose crewmate owns no file stays the worker.
    assert mate_overlays.session_governance_identity("dashboard:w", "kirocrew") == "kirocrew"
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda m: "")
    assert mate_overlays.session_governance_identity("dashboard:w", worker) == worker

    def _unreadable(key: str) -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", _unreadable)
    assert mate_overlays.session_governance_identity("dashboard:w", worker) == ""
