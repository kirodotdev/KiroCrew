"""An agent's own ``task`` profile turns the browser off for that agent's ops.

The shim asks ``capabilities.browse`` in a process that knows no agent, and the op
route asked it for the caller's key alone. So the route asks again for each agent
the key runs as, whose ``task`` profile can refuse but never permit what the key's
answer refused. Driven through the real op route and the real profile store; every
refusal has a control that reaches the engine.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew.browser_harness import governance as gov
from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.dashboard.handlers import browser_ops, browser_policy
from kiro_crew.platform import governance_profiles as gp

RUN = "subagent:run1"
CHAT = "dashboard:chat1"


@pytest.fixture(autouse=True)
def _no_policy() -> None:
    _install(None)


@pytest.fixture(autouse=True)
def rows(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """The governance decision rows written, with the route's own audit muted."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(browser_ops, "_sel", lambda: MagicMock())
    lh.reset_live_hub()
    seen: list[dict[str, Any]] = []
    with patch("kiro_crew.sel.sel") as factory:
        factory.return_value.log_governance_decision = lambda **kw: seen.append(kw)
        yield seen
    lh.reset_live_hub()


@pytest.fixture
def engine(_floor_monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """The keys whose op reached the engine, and every browser stop scheduled."""
    seen: dict[str, list[Any]] = {"reached": [], "stops": []}

    async def _supervisor(hub: Any, key: str) -> Any:
        seen["reached"].append(key)
        raise RuntimeError("engine reached")

    _floor_monkeypatch.setattr(browser_ops, "_supervisor", _supervisor)
    for module in (browser_ops, browser_policy):
        _floor_monkeypatch.setattr(module, "stop_running_harness", lambda: seen["stops"].append(1))
    return seen


def _browse(name: str, bind_type: str, bind_id: str, enabled: bool) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": {"browse": {"enabled": enabled}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _state(*, run_agent: str = "", chat_agent: str = "", chat_app: str = "") -> MagicMock:
    state = MagicMock()
    state._slots = {}
    state.get_slot = lambda name: state._slots.get(name)
    if chat_agent:
        slot = MagicMock()
        slot.key, slot.agent, slot._app, slot.linked_session_key = "chat1", chat_agent, chat_app, ""
        slot._active_turn_session_key = ""
        state._slots["chat1"] = slot
    run = MagicMock(id="run1", agent=run_agent, done=False, conversation_key=RUN)
    state.subagents._agents = {"run1": run} if run_agent else {}
    return state


async def _op(state: MagicMock, key: str) -> tuple[int, str]:
    app = web.Application()
    app["state"] = state
    # The browser tool sends its body key as the X-Session-Key header too.
    req = make_mocked_request("POST", "/api/browser/op", app=app, headers={"X-Session-Key": key})
    req["internal_auth"] = True
    req._read_bytes = json.dumps({"op": "snapshot", "args": {}, "session_key": key}).encode()
    resp = await browser_ops.api_browser_op(req)
    return resp.status, str(json.loads(resp.text).get("code") or "")


def _refused(status: int, code: str, engine: dict[str, list[Any]]) -> None:
    assert (status, code) == (403, gov.DENIED_CODE)
    assert engine["reached"] == []
    assert engine["stops"] == [], "only this op ends; the browser keeps serving other chats"


class TestAnAgentsTaskProfile:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_refuses_only_its_own_agent(self, agent: str, engine, rows) -> None:
        _browse("researcher-lock", "task", "researcher", False)
        status, code = await _op(_state(run_agent=agent), RUN)
        if agent == "researcher":
            _refused(status, code, engine)
            assert [(r["agent"], r["tool_name"], r["outcome"]) for r in rows] == [
                ("researcher", gov.AUDIT_TOOL, "denied")
            ]
        else:
            assert (status, code) == (200, "browser_error")
            assert len(engine["reached"]) == 1
            assert rows == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_binds_a_dashboard_chat_on_its_agent(self, agent: str, engine) -> None:
        _browse("researcher-lock", "task", "researcher", False)
        status, code = await _op(_state(chat_agent=agent), CHAT)
        if agent == "researcher":
            _refused(status, code, engine)
        else:
            assert (status, code) == (200, "browser_error")
            assert len(engine["reached"]) == 1

    @pytest.mark.asyncio
    async def test_it_refuses_under_an_apps_own_profile(self, engine) -> None:
        _browse("helper-app", "app", "helper", True)
        _browse("researcher-lock", "task", "researcher", False)
        status, code = await _op(_state(chat_agent="researcher", chat_app="helper"), CHAT)
        _refused(status, code, engine)

    @pytest.mark.asyncio
    async def test_it_cannot_turn_on_what_the_surface_turns_off(self, engine) -> None:
        _browse("subagent", "surface", "subagent", False)
        _browse("researcher-open", "task", "researcher", True)
        status, code = await _op(_state(run_agent="researcher"), RUN)
        assert (status, code) == (403, gov.DENIED_CODE)
        assert engine["reached"] == []

    @pytest.mark.asyncio
    async def test_an_unreadable_task_profile_refuses(
        self, engine, _floor_monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _unreadable(agent: str) -> None:
            raise RuntimeError("profile store unreadable")

        _floor_monkeypatch.setattr(gp, "resolve_task_bound_profile", _unreadable)
        status, code = await _op(_state(run_agent="researcher"), RUN)
        _refused(status, code, engine)

    @pytest.mark.asyncio
    async def test_with_no_profile_the_op_reaches_the_engine(self, engine, rows) -> None:
        status, code = await _op(_state(run_agent="researcher"), RUN)
        assert (status, code) == (200, "browser_error")
        assert len(engine["reached"]) == 1
        assert rows == []
