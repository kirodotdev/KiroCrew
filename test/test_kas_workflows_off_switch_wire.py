"""With Kiro Workflows off, a Kiro Agent chat's frames are main's plus ``workflows.enabled:false``.

Every ``session/new`` and ``session/load`` of a chat states the switch: KAS resolves
``enabled ?? persisted ?? false``, so a frame stating nothing keeps a saved ``true``.

Drives the real ``create_session`` / ``load_session`` against the fake subprocess of
``test_acp_harness_wire_parity``, whose golden (``fixtures/acp_harness_wire/kas.json``,
unchanged by this PR) is main's frame.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_acp_harness_wire_parity import (  # noqa: F401 - the fixture is used by name
    _AGENT,
    _CWD,
    _KAS_AGENTS,
    _MCP_ROSTER,
    _MODES,
    _RESUME_SID,
    _SESSION_FILE,
    _SESSION_TOKEN,
    GOLDEN_DIR,
    _fast_no_report_ceiling,
    _runtime,
)

from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.kas_engine_features import KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
    JsonRpcMessage,
)
from kiro_crew.kas_workflows import chat as kas_chat

#: An engine at Kiro Crew's minimum for workflows (``KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION``).
_AT_FLOOR = ".".join(map(str, KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION)) + "-node22.23.4"


async def _session_new(backend: str, monkeypatch: pytest.MonkeyPatch) -> dict:
    return (await _frames(backend, monkeypatch))[0]


async def _frames(
    backend: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    roster: list[dict] = _MCP_ROSTER,
    extra_env: dict[str, str] | None = None,
) -> tuple[dict, dict]:
    """A switched-off dashboard chat's ``session/new``, then a ``session/load``, with the
    MCP servers *roster* on a process whose own env is *extra_env*."""
    from pathlib import PurePosixPath

    from kiro_crew.acp.harness import SessionExtras

    rt = _runtime(backend)
    # An engine at Kiro Crew's minimum for workflows.
    rt._harness.bundle_engine_version = _AT_FLOOR
    rt._extra_env = dict(extra_env or {})
    sent: list[dict] = []

    async def _fake_send(method, params, timeout=None):
        sent.append({"method": method, "params": params})
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "pinned-new-sid", "modes": _MODES}
        if method == METHOD_SESSION_LOAD:
            return {"modes": _MODES}
        if method == METHOD_SET_MODE and backend == ACP_BACKEND_KAS:
            # KAS reports its servers ready after the mode switch, as in the wire gate.
            sid = params["sessionId"]
            names = [entry["name"] for entry in roster]
            origin = {"kiro": {"resource": {"source": {"origin": "client"}}}}
            status = [{"name": n, "status": "connected", "_meta": origin} for n in names]
            tags = [{"source": "mcp", "tag": f"@{n}/tool"} for n in names]
            for method_name, payload in (
                ("_kiro/mcp/status", {"servers": status}),
                ("_kiro/tools/didChange", {"tags": tags}),
            ):
                rt._session_queues[sid].put_nowait(
                    JsonRpcMessage(method=method_name, params={"sessionId": sid, **payload})
                )
        return {}

    async def _fake_work_dir(cwd=None):
        return PurePosixPath(_CWD)

    async def _fake_kas_agents(
        agent,
        *,
        member_dispatch=False,
        crew_panel=False,
        session_key="",
        session_cwd=None,
        worker_stub_names=None,
    ):
        return SessionExtras(custom_agents=_KAS_AGENTS if backend == ACP_BACKEND_KAS else None)

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_session_work_dir", _fake_work_dir)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_kas_agents)
    monkeypatch.setattr(runtime_mod, "mint_stub_session_token", lambda: "pinned-token")
    monkeypatch.setattr(runtime_mod, "publish_session_token", lambda token, key: None)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    monkeypatch.setattr(runtime_mod, "pooled_session_servers", lambda overlay, agent, **_kw: roster)
    # The golden's own token, so the frames compare whole.
    monkeypatch.setattr(runtime_mod, "mint_stub_session_token", lambda: _SESSION_TOKEN)

    handle = await rt.create_session(
        cwd=_CWD, agent=_AGENT, mcp_servers=roster, session_key="dashboard:chat-7"
    )
    await handle.destroy()
    loaded = await rt.load_session(
        session_file=_SESSION_FILE,
        resume_sid=_RESUME_SID,
        cwd=_CWD,
        agent=_AGENT,
        session_key="dashboard:chat-7",
    )
    await loaded.destroy()
    (new,) = [r["params"] for r in sent if r["method"] == METHOD_SESSION_NEW]
    (load,) = [r["params"] for r in sent if r["method"] == METHOD_SESSION_LOAD]
    return new, load


def _settings(params: dict):
    return ((params.get("_meta") or {}).get("kiro") or {}).get("settings")


def _workflow_key(params: dict):
    return (_settings(params) or {}).get("workflows")


@pytest.mark.asyncio
async def test_a_switched_off_kas_chats_frames_are_mains_byte_for_byte(monkeypatch):
    # The golden is main's capture (this PR leaves it unchanged); a switched-off
    # dashboard chat's session/new and session/load must serialize to the same bytes.
    golden = json.loads(Path(GOLDEN_DIR, "kas.json").read_text(encoding="utf-8"))
    mains = {r["method"]: r["params"] for r in golden["requests"]}
    new, load = await _frames(ACP_BACKEND_KAS, monkeypatch)
    for method, params in ((METHOD_SESSION_NEW, new), (METHOD_SESSION_LOAD, load)):
        assert _settings(params).pop("workflows") == {"enabled": False}, "then main's bytes"
        assert json.dumps(params, sort_keys=True) == json.dumps(mains[method], sort_keys=True)


@pytest.mark.parametrize("backend, asked", [(ACP_BACKEND_KIRO, False), (ACP_BACKEND_KAS, True)])
@pytest.mark.asyncio
async def test_only_a_kas_start_asks_whether_the_chat_wants_workflows(monkeypatch, backend, asked):
    # harness-parity H13: a kiro-cli start awaits nothing it did not await before.
    from kiro_crew.kas_workflows import chat as kas_chat

    calls: list[str] = []

    async def _wants(session_key: str) -> bool:
        calls.append(session_key)
        return False

    monkeypatch.setattr(kas_chat, "wants_workflows", _wants)
    await _session_new(backend, monkeypatch)
    # The helper starts the chat's session and then loads it: a KAS chat asks at each.
    assert calls == (["dashboard:chat-7"] * 2 if asked else [])


@pytest.mark.asyncio
async def test_a_kiro_cli_chat_with_the_switch_off_is_sent_no_kas_setting(monkeypatch):
    params = await _session_new(ACP_BACKEND_KIRO, monkeypatch)
    assert _settings(params) is None
    assert "workflows" not in str(params.get("_meta"))


# ── The switch changes nothing until the dashboard is wired ──
#
# The real gate (config AND the router's turn starter) on the real create_session and
# load_session: with no dashboard wiring no turn starter is installed, so a switched-on KAS
# chat is sent workflows.enabled:false and no workflow tools, exactly as switched off.

_TOOLED_AGENTS = [
    {
        "id": _AGENT,
        "name": _AGENT,
        "prompt": "pinned",
        "tools": ["execute_bash", "fs_read", "fs_write"],
    }
]


def _break_router(monkeypatch: pytest.MonkeyPatch, how: str) -> Callable[[], None]:
    """Make building the router fail; return what makes it work again.

    *how*: ``"import"``, its entry point cannot be imported; ``"constructor"``, the
    router's constructor raises.
    """
    from kiro_crew.kas_workflows import router as router_mod

    if how == "import":
        real_get_router = router_mod.get_router
        monkeypatch.delattr(router_mod, "get_router")
        return lambda: setattr(router_mod, "get_router", real_get_router)

    def _unbuildable(*_args, **_kwargs):
        raise RuntimeError("the router could not be built")

    real_router_class = router_mod.KasWorkflowRouter
    monkeypatch.setattr(router_mod, "KasWorkflowRouter", _unbuildable)
    return lambda: setattr(router_mod, "KasWorkflowRouter", real_router_class)


async def _new_and_load(
    monkeypatch: pytest.MonkeyPatch,
    *,
    starter: bool,
    router_fails: str = "",
    failed_before_start: bool = False,
    router_recovers: bool = False,
    recorded: list[bool] | None = None,
) -> tuple[dict, dict]:
    """The chat's ``session/new`` and ``session/load`` on a Kiro Agent runtime with the stand-in.

    *router_fails* says how building the router fails (:func:`_break_router`). A
    ``get_router()`` call elsewhere, such as a chat turn's, fails that way before the
    runtime starts when *failed_before_start*, else after it started. The failure lasts
    through the chat's session start and load unless *router_recovers*. *recorded*
    gets whether the chat is recorded with the workflow tools on each of the two
    sessions (``chat.started_with_workflows``) once its start or load returned.
    """
    from pathlib import PurePosixPath

    from kiro_crew.acp.harness import SessionExtras
    from kiro_crew.acp.types import METHOD_SESSION_LOAD
    from kiro_crew.acp.workflow_sink import _SinkUntilRouter
    from kiro_crew.config import live
    from kiro_crew.kas_workflows import router as router_mod

    monkeypatch.setattr(
        live,
        "snapshot",
        lambda: SimpleNamespace(
            agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS, kas_workflows=True)
        ),
    )
    monkeypatch.setattr(router_mod, "_TURN_STARTER", object() if starter else None)

    def _fail_elsewhere() -> None:
        restore = _break_router(monkeypatch, router_fails)
        with pytest.raises((ImportError, RuntimeError)):
            from kiro_crew.kas_workflows.router import get_router

            get_router()
        if router_recovers:
            restore()

    if router_fails and failed_before_start:
        _fail_elsewhere()
    rt = _runtime(ACP_BACKEND_KAS)
    rt._harness.bundle_engine_version = _AT_FLOOR
    sent: list[dict] = []

    async def _fake_send(method, params, timeout=None):
        sent.append({"method": method, "params": params})
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "pinned-new-sid", "modes": _MODES}
        if method == METHOD_SESSION_LOAD:
            return {"modes": _MODES}
        if method == METHOD_SET_MODE:
            sid = params["sessionId"]
            names = [entry["name"] for entry in _MCP_ROSTER]
            origin = {"kiro": {"resource": {"source": {"origin": "client"}}}}
            status = [{"name": n, "status": "connected", "_meta": origin} for n in names]
            tags = [{"source": "mcp", "tag": f"@{n}/tool"} for n in names]
            for method_name, payload in (
                ("_kiro/mcp/status", {"servers": status}),
                ("_kiro/tools/didChange", {"tags": tags}),
            ):
                rt._session_queues[sid].put_nowait(
                    JsonRpcMessage(method=method_name, params={"sessionId": sid, **payload})
                )
        return {}

    async def _fake_work_dir(cwd=None):
        return PurePosixPath(_CWD)

    async def _fake_kas_agents(
        agent,
        *,
        member_dispatch=False,
        crew_panel=False,
        session_key="",
        session_cwd=None,
        worker_stub_names=None,
    ):
        return SessionExtras(custom_agents=[dict(a) for a in _TOOLED_AGENTS])

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_session_work_dir", _fake_work_dir)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_kas_agents)
    monkeypatch.setattr(runtime_mod, "mint_stub_session_token", lambda: "pinned-token")
    monkeypatch.setattr(runtime_mod, "publish_session_token", lambda token, key: None)
    monkeypatch.setattr(
        runtime_mod, "pooled_session_servers", lambda overlay, agent, **_kw: _MCP_ROSTER
    )
    # No router yet: the runtime carries the stand-in that builds it at a run's first frame.
    assert router_mod.built_router() is None
    assert isinstance(rt._workflow_sink, _SinkUntilRouter)
    if router_fails and not failed_before_start:
        _fail_elsewhere()

    handle = await rt.create_session(
        cwd=_CWD, agent=_AGENT, mcp_servers=_MCP_ROSTER, session_key="dashboard:chat-7"
    )
    if recorded is not None:
        recorded.append(kas_chat.started_with_workflows("dashboard:chat-7", "pinned-new-sid"))
    await handle.destroy()
    loaded = await rt.load_session(
        session_file="/tmp/pinned-session.json",
        resume_sid="pinned-resume-sid",
        cwd=_CWD,
        agent=_AGENT,
        session_key="dashboard:chat-7",
    )
    if recorded is not None:
        recorded.append(kas_chat.started_with_workflows("dashboard:chat-7", "pinned-resume-sid"))
    await loaded.destroy()
    (new,) = [r["params"] for r in sent if r["method"] == METHOD_SESSION_NEW]
    (load,) = [r["params"] for r in sent if r["method"] == METHOD_SESSION_LOAD]
    return new, load


def _tools(params: dict) -> list[str]:
    agents = ((params.get("_meta") or {}).get("kiro") or {}).get("customAgents") or []
    return [t for a in agents if a.get("id") == _AGENT for t in a.get("tools") or []]


@pytest.mark.asyncio
async def test_a_switched_on_chat_with_no_dashboard_wiring_is_sent_workflows_off(monkeypatch):
    from kiro_crew.kas_workflows import router as router_mod

    for params in await _new_and_load(monkeypatch, starter=False):
        assert _workflow_key(params) == {"enabled": False}
        # The names, which Kiro Agent places only while workflows are on, so the
        # switch can turn them on from a later turn.
        assert "run_workflow" in _tools(params)
    # A session start that states workflows off builds no router.
    assert router_mod.built_router() is None


@pytest.mark.asyncio
async def test_a_switched_on_chat_with_the_dashboard_wired_is_sent_workflows_on(monkeypatch):
    recorded: list[bool] = []
    for params in await _new_and_load(monkeypatch, starter=True, recorded=recorded):
        assert _settings(params)["workflows"]["enabled"] is True
        assert "run_workflow" in _tools(params)
    # Each start records that the session has the workflow tools.
    assert recorded == [True, True]


@pytest.mark.parametrize("router_fails", ["import", "constructor"])
@pytest.mark.asyncio
async def test_a_chat_whose_router_could_not_be_built_is_not_recorded_as_having_the_tools(
    monkeypatch, router_fails
):
    # Given: a switched-on chat on a Kiro Agent runtime whose router cannot be built
    from aiohttp.test_utils import make_mocked_request
    from kas_workflow_helpers import ChatProvider, FakeRuntime

    from kiro_crew.dashboard.chat_runner import _turn_kas_workflows
    from kiro_crew.dashboard.handlers.workflows import _kas_chat_redirect
    from kiro_crew.kas_workflows import router as router_mod

    real_get_router = router_mod.get_router
    real_router_class = router_mod.KasWorkflowRouter

    # When: the chat's session starts and loads without the workflow tools, the router
    # can be built again, and the chat's next turn reads the switch off at admission
    recorded: list[bool] = []
    await _new_and_load(monkeypatch, starter=True, router_fails=router_fails, recorded=recorded)
    monkeypatch.setattr(router_mod, "get_router", real_get_router, raising=False)
    monkeypatch.setattr(router_mod, "KasWorkflowRouter", real_router_class)
    refused = await _kas_chat_redirect(
        make_mocked_request(
            "POST", "/api/workflows/run_intent", headers={"X-Session-Key": "dashboard:chat-7"}
        )
    )
    turn = SimpleNamespace(
        client=ChatProvider(FakeRuntime()),
        is_new=False,
        message="hello",
        slot=SimpleNamespace(key="chat-7", append=lambda *_row: None),
        state=SimpleNamespace(push_slots_update=lambda: None),
        _kas_observe=False,
        session_key="dashboard:chat-7",
    )
    off = SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS, kas_workflows=False))
    flow = await _turn_kas_workflows(turn, off, reconnect=False, observes_run_parent=False)

    # Then: neither start recorded the tools, Crew's authoring route takes the chat's
    # request, and the turn builds no router and names no chat
    assert recorded == [False, False]
    assert refused is None
    assert flow is None and router_mod.built_router() is None


@pytest.mark.parametrize(
    "failed_before_start", [False, True], ids=["runtime-before", "runtime-after"]
)
@pytest.mark.parametrize("router_fails", ["import", "constructor"])
@pytest.mark.asyncio
async def test_a_router_that_cannot_be_built_leaves_the_chats_session_without_workflow_tools(
    monkeypatch, router_fails, failed_before_start
):
    # Given: a switched-on chat on a Kiro Agent runtime with the stand-in sink, and a
    # router whose import or constructor fails, first in a call elsewhere made before or
    # after the runtime started
    # When: the chat's session starts and loads
    frames = await _new_and_load(
        monkeypatch,
        starter=True,
        router_fails=router_fails,
        failed_before_start=failed_before_start,
    )
    # Then: each is sent workflows off, as with no sink at all, with the tool names
    # Kiro Agent places only while workflows are on
    for params in frames:
        assert _workflow_key(params) == {"enabled": False}
        assert "run_workflow" in _tools(params)


@pytest.mark.asyncio
async def test_a_router_that_builds_after_an_earlier_failure_offers_the_workflow_tools(
    monkeypatch,
):
    # Given: a switched-on chat on a Kiro Agent runtime with the stand-in sink, and a
    # get_router() call elsewhere whose router constructor failed once
    from kiro_crew.kas_workflows import router as router_mod

    # When: the chat's session starts and loads, and the router now builds
    frames = await _new_and_load(
        monkeypatch, starter=True, router_fails="constructor", router_recovers=True
    )
    # Then: each is sent the workflow tools, and the session start built the router
    for params in frames:
        assert _settings(params)["workflows"]["enabled"] is True
        assert "run_workflow" in _tools(params)
    assert router_mod.built_router() is not None


@pytest.mark.asyncio
async def test_on_then_off_then_a_gateway_restart_then_a_load_says_off(monkeypatch):
    from kiro_crew.kas_workflows import router as router_mod

    for params in await _new_and_load(monkeypatch, starter=True):
        assert _workflow_key(params) == {"enabled": True}
    # What a gateway restart leaves: no process state and no router, Kiro Agent's saved true.
    monkeypatch.setattr(kas_chat, "_ENABLED_CHATS", {})
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    for _ in range(2):
        new, load = await _new_and_load(monkeypatch, starter=False)
        assert _workflow_key(new) == {"enabled": False}
        assert _workflow_key(load) == {"enabled": False}, "said on every load"


@pytest.mark.asyncio
async def test_the_workflow_setting_rides_beside_the_memory_setting(monkeypatch):
    # Both write ``_meta.kiro.settings``; neither may replace the other's key.
    from kiro_crew.acp import kas_memory

    def _disabled(_backend, _mode):
        return kas_memory.MODE_DISABLED

    monkeypatch.setattr(kas_memory, "runtime_memory_mode", _disabled)
    for params in await _new_and_load(monkeypatch, starter=True):
        settings = _settings(params)
        assert settings["workflows"]["enabled"] is True
        assert settings["memory"] == kas_memory.memory_settings(kas_memory.MODE_DISABLED)["memory"]
        assert "run_workflow" in _tools(params)


@pytest.mark.asyncio
async def test_a_kiro_cli_resume_reads_no_workflow_record(monkeypatch):
    # harness-parity H13: the kiro load path does no KAS workflow bookkeeping.
    from kiro_crew.kas_workflows import chat as kas_chat

    asked: list[str] = []
    monkeypatch.setattr(kas_chat, "wants_workflows", asked.append)
    _new, load = await _frames(ACP_BACKEND_KIRO, monkeypatch)
    assert asked == []
    assert "workflows" not in json.dumps(load)
