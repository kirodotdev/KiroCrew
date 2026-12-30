"""An app chat's ``kas_session``: its settings on every KAS start, its mode only when offered.

Drives the real ``create_session`` / ``load_session`` against the fake subprocess of
``test_acp_harness_wire_parity`` for the wire, and the request store in a test home.
"""

from __future__ import annotations

import ast
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest
from test_acp_harness_wire_parity import (  # noqa: F401 - the fixture is used by name
    _AGENT,
    _CWD,
    _KAS_AGENTS,
    _MCP_ROSTER,
    _RESUME_SID,
    _SESSION_FILE,
    _SESSION_TOKEN,
    _fast_no_report_ceiling,
    _runtime,
)

from kiro_crew import kas_session_request as ksr
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
    JsonRpcMessage,
)
from kiro_crew.kas_workflows import chat as kas_chat

CHAT = "dashboard:app-specboard-1"
SPEC = {"_specWorkflowTasks": {"enabled": True}}


def _settings(params: dict) -> dict:
    return ((params.get("_meta") or {}).get("kiro") or {}).get("settings") or {}


@pytest.mark.parametrize(
    "raw",
    [
        "spec",
        {"mode": "spec", "extra": 1},
        {"mode": "has space"},
        {"settings": []},
        {"settings": {"_x": True}},
        {"settings": {"not-a-key": {}}},
        {"settings": {"workflows": {"enabled": True}}},
        {"settings": {f"_k{i}": {} for i in range(ksr.MAX_SETTINGS + 1)}},
        {"settings": {"_big": {"v": "x" * ksr.MAX_SETTINGS_JSON_BYTES}}},
    ],
)
def test_a_bad_request_is_refused(raw: Any) -> None:
    assert isinstance(ksr.parse_request(raw), str)


def test_a_request_names_the_grant_entries_it_needs() -> None:
    parsed = ksr.parse_request({"mode": "spec", "settings": SPEC})
    assert parsed == ksr.KasSessionRequest(mode="spec", settings=SPEC)
    assert ksr.grant_entries(parsed) == ["mode:spec", "setting:_specWorkflowTasks"]


def test_the_request_is_read_back_from_disk_and_dropped_with_its_chat() -> None:
    request = ksr.KasSessionRequest(mode="spec", settings=SPEC)
    ksr.remember(CHAT, request)
    # Nothing is held in memory, so a restarted gateway reads the same file.
    assert ksr.request_for(CHAT) == request
    assert ksr.request_for(CHAT.removeprefix("dashboard:")) == request
    ksr.forget(["dashboard_" + CHAT, CHAT.removeprefix("dashboard:")])
    assert ksr.request_for(CHAT) is None


def test_an_empty_request_forgets_the_earlier_one() -> None:
    ksr.remember(CHAT, ksr.KasSessionRequest(mode="spec"))
    ksr.remember(CHAT, ksr.KasSessionRequest())
    assert ksr.request_for(CHAT) is None


def test_kiro_crews_own_keys_win_over_the_apps() -> None:
    params = {"_meta": {"kiro": {"settings": {"memory": {"mode": "disabled"}}}}}
    request = ksr.KasSessionRequest(settings={**SPEC, "memory": {"mode": "read_only"}})
    merged = ksr.under_settings(params, request)
    assert _settings(merged) == {**SPEC, "memory": {"mode": "disabled"}}
    assert _settings(params) == {"memory": {"mode": "disabled"}}


def test_every_caller_that_sets_a_kas_setting_is_known() -> None:
    # A new caller sets a key Kiro Crew owns: add it to crew_owned_settings, then here.
    package = Path(ksr.__file__).resolve().parent
    callers = set()
    for path in package.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "with_client_meta_settings(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == (
                "with_client_meta_settings"
            ):
                callers.add(path.relative_to(package).as_posix())
    assert callers == {
        "acp/_dispatch.py",
        "acp/runtime_session_create.py",
        "acp/runtime_session_load.py",
        "acp/runtime_spawn_launch.py",
    }
    assert {
        "memory",
        "workflows",
        "universalBackgroundTool",
        "codeIntelligence",
        "knowledge",
        "toolSearch",
        "userMemoryOptIn",
    } <= ksr.crew_owned_settings()


async def _frames(monkeypatch: pytest.MonkeyPatch, modes: dict) -> tuple[list[dict], Any, Any]:
    """A dashboard chat's KAS ``session/new``, then a ``session/load``, with every request."""
    from kiro_crew.acp.harness import SessionExtras

    rt = _runtime(ACP_BACKEND_KAS)
    sent: list[dict] = []

    async def _fake_send(method, params, timeout=None):
        sent.append({"method": method, "params": params})
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "pinned-new-sid", "modes": modes}
        if method == METHOD_SESSION_LOAD:
            return {"modes": modes}
        if method == METHOD_SET_MODE and params["modeId"] == _AGENT:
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

    async def _fake_kas_agents(agent, **_kw):
        return SessionExtras(custom_agents=_KAS_AGENTS)

    monkeypatch.setattr(rt, "_send_and_await", _fake_send)
    monkeypatch.setattr(rt, "_session_work_dir", _fake_work_dir)
    monkeypatch.setattr(rt, "_kas_custom_agents", _fake_kas_agents)
    monkeypatch.setattr(runtime_mod, "publish_session_token", lambda token, key: None)
    monkeypatch.setattr(kas_chat, "chat_workflows_enabled", lambda: False)
    monkeypatch.setattr(
        runtime_mod, "pooled_session_servers", lambda overlay, agent, **_kw: _MCP_ROSTER
    )
    monkeypatch.setattr(runtime_mod, "mint_stub_session_token", lambda: _SESSION_TOKEN)

    handle = await rt.create_session(
        cwd=_CWD, agent=_AGENT, mcp_servers=_MCP_ROSTER, session_key=CHAT
    )
    new_notice = handle.kas_session_mode_notice
    await handle.destroy()
    loaded = await rt.load_session(
        session_file=_SESSION_FILE,
        resume_sid=_RESUME_SID,
        cwd=_CWD,
        agent=_AGENT,
        session_key=CHAT,
    )
    load_notice = loaded.kas_session_mode_notice
    await loaded.destroy()
    return sent, new_notice, load_notice


def _sent(sent: list[dict], method: str) -> list[dict]:
    return [r["params"] for r in sent if r["method"] == method]


@pytest.mark.asyncio
async def test_the_settings_ride_every_start_and_the_offered_mode_follows_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ksr.remember(CHAT, ksr.KasSessionRequest(mode="spec", settings=SPEC))
    modes = {"currentModeId": "other", "availableModes": [{"id": _AGENT}, {"id": "spec"}]}
    sent, new_notice, load_notice = await _frames(monkeypatch, modes)
    (new,) = _sent(sent, METHOD_SESSION_NEW)
    (load,) = _sent(sent, METHOD_SESSION_LOAD)
    for params in (new, load):
        assert _settings(params)["_specWorkflowTasks"] == {"enabled": True}
        assert _settings(params)["workflows"] == {"enabled": False}
    switched = [p["modeId"] for p in _sent(sent, METHOD_SET_MODE)]
    assert switched == [_AGENT, "spec", _AGENT, "spec"]
    assert new_notice == load_notice == ""


@pytest.mark.asyncio
async def test_a_mode_the_session_does_not_offer_is_not_switched_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ksr.remember(CHAT, ksr.KasSessionRequest(mode="spec"))
    modes = {"currentModeId": "other", "availableModes": [{"id": _AGENT}]}
    sent, new_notice, load_notice = await _frames(monkeypatch, modes)
    assert [p["modeId"] for p in _sent(sent, METHOD_SET_MODE)] == [_AGENT, _AGENT]
    assert "'spec'" in new_notice and new_notice == load_notice


@pytest.mark.asyncio
async def test_a_chat_with_no_request_is_sent_nothing_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modes = {"currentModeId": "other", "availableModes": [{"id": _AGENT}, {"id": "spec"}]}
    sent, _new, _load = await _frames(monkeypatch, modes)
    (new,) = _sent(sent, METHOD_SESSION_NEW)
    assert "_specWorkflowTasks" not in _settings(new)
    assert [p["modeId"] for p in _sent(sent, METHOD_SET_MODE)] == [_AGENT, _AGENT]


@pytest.mark.asyncio
async def test_a_switch_kas_refuses_leaves_a_notice() -> None:
    class _Runtime:
        async def _send_and_await(self, method, params, timeout=None):
            raise RuntimeError("Mode 'spec' not found")

    handle = SimpleNamespace(kas_session_mode_notice="")
    switched = await ksr.switch_to_requested_mode(
        _Runtime(),
        handle,
        "sid",
        ksr.KasSessionRequest(mode="spec"),
        {"modes": {"availableModes": [{"id": "spec"}]}},
        1.0,
    )
    assert switched is False
    assert "'spec'" in handle.kas_session_mode_notice


APP = "specboard"


def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from unittest.mock import MagicMock

    from chat_test_helpers import _make_state

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path / "sessions")
    state.broadcast_ws = MagicMock()
    return state


def _client(state: Any, caller_app: str) -> Any:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app

    from kiro_crew.dashboard.chat import api_chat_slot_create

    app = _make_app(state)
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    if caller_app:

        @web.middleware
        async def as_app(request, handler):
            request["app"] = caller_app
            return await handler(request)

        app.middlewares.insert(0, as_app)
    return TestClient(TestServer(app))


def _approve(monkeypatch: pytest.MonkeyPatch, entries: set[str]) -> None:
    from kiro_crew.apps import kas_session_grant

    monkeypatch.setattr(
        kas_session_grant,
        "approved_entries",
        lambda app: frozenset(entries) if app == APP else frozenset(),
    )


@pytest.mark.asyncio
async def test_an_app_creates_its_chat_with_what_it_was_approved_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state(tmp_path, monkeypatch)
    _approve(monkeypatch, {"mode:spec", "setting:_specWorkflowTasks"})
    body = {"name": f"{APP}-1", "kas_session": {"mode": "spec", "settings": SPEC}}
    async with _client(state, APP) as client:
        resp = await client.post("/api/chat/slots", json=body)
        assert resp.status == 200, await resp.text()
    assert ksr.request_for(f"dashboard:{APP}-1") == ksr.KasSessionRequest("spec", SPEC)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "kas_session", "code"),
    [
        (APP, {"mode": "spec", "settings": SPEC}, "kas_session_not_declared"),
        (APP, {"mode": "vibe"}, "kas_session_not_declared"),
        ("", {"mode": "spec"}, "kas_session_not_declared"),
        (APP, {"settings": {"workflows": {"enabled": True}}}, "invalid_kas_session"),
        (APP, {"settings": {"_specWorkflowTasks": True}}, "invalid_kas_session"),
        (APP, "spec", "invalid_kas_session"),
    ],
    ids=["undeclared-setting", "undeclared-mode", "no-app", "crew-key", "not-object", "shape"],
)
async def test_a_request_outside_the_approval_is_refused_and_makes_no_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str, kas_session: Any, code: str
) -> None:
    state = _state(tmp_path, monkeypatch)
    _approve(monkeypatch, {"mode:spec"})
    name = f"{APP}-2"
    async with _client(state, caller) as client:
        resp = await client.post("/api/chat/slots", json={"name": name, "kas_session": kas_session})
        assert resp.status == 400
        assert (await resp.json())["code"] == code
    assert state.get_slot(name) is None
    assert ksr.request_for(f"dashboard:{name}") is None
