"""An agent's own ``task`` profile turns durable memory writes off for that agent.

The lesson tools ask ``capabilities.memory_writes`` in a process that knows no
agent, so the gateway's write routes ask again for each agent a tool call's key
runs as: ``POST /api/lessons`` (``learn_add``), ``PATCH /api/lessons``
(``learn_update``) and ``pinned_memory``'s ``remember_and_pin``. A ``task`` profile
can refuse there, never permit. Driven through the real routes and the real profile
store; each refusal has a control that gets past the ask (to the body check, or the
pin route's own answer), and the routes' earlier session checks are stubbed.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew import member_memory_auth
from kiro_crew.dashboard.handlers import cron, pinned_memory
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.validation import ValidationError

RUN = "subagent:run1"
CHAT = "dashboard:chat1"
PASSED = (400, "past the ask")


@pytest.fixture(autouse=True)
def _no_policy() -> None:
    _install(None)


@pytest.fixture(autouse=True)
def rows(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """The governance decision rows written; the routes' earlier checks pass."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seen: list[dict[str, Any]] = []
    with (
        patch("kiro_crew.sel.sel") as factory,
        patch.object(cron, "_recognize_session", new=AsyncMock(return_value=None)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "memory_writes_off_key", return_value=None),
        patch.object(
            cron, "validate_tool_args", side_effect=ValidationError("rule", "past the ask")
        ),
        patch.object(member_memory_auth, "session_key_is_attested", return_value=True),
        patch.object(pinned_memory.pm, "configured_mode", return_value="enforce"),
        patch.object(
            pinned_memory,
            "_answer",
            new=AsyncMock(return_value=web.json_response({"error": "past the ask"}, status=400)),
        ),
    ):
        factory.return_value.log_governance_decision = lambda **kw: seen.append(kw)
        yield seen


def _memory_writes(name: str, bind_type: str, bind_id: str, enabled: bool) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": {"memory_writes": {"enabled": enabled}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _state(*, run_agent: str = "", chat_agent: str = "") -> MagicMock:
    state = MagicMock()
    state._slots = {}
    state.get_slot = lambda name: state._slots.get(name)
    if chat_agent:
        slot = MagicMock()
        slot.key, slot.agent, slot.linked_session_key = "chat1", chat_agent, ""
        slot._active_turn_session_key = ""
        state._slots["chat1"] = slot
    run = MagicMock(id="run1", agent=run_agent, done=False, conversation_key=RUN)
    state.subagents._agents = {"run1": run} if run_agent else {}
    return state


ROUTES = {
    "learn_add": ("POST", "/api/lessons", {"rule": "Prefer the staging host"}),
    "learn_update": ("PATCH", "/api/lessons", {"rule": "Prefer the staging host"}),
    "pinned_memory": (
        "POST",
        "/api/pinned-memory",
        {"op": "remember_and_pin", "kind": "fact", "content": "The staging host is up"},
    ),
}


async def _write(
    state: MagicMock, key: str, tool: str = "learn_add", *, tool_call: bool = True
) -> tuple[int, str]:
    """One write to *tool*'s route under *key*: a tool's call carries the internal
    secret, any other is the dashboard's own page."""

    @web.middleware
    async def _transport(request: web.Request, handler: Any) -> web.StreamResponse:
        if tool_call:
            request["internal_auth"] = True
        else:
            request["is_dashboard_user"] = True
        return await handler(request)

    app = web.Application(middlewares=[_transport])
    app["state"] = state
    app.router.add_post("/api/lessons", cron.api_lessons_create)
    app.router.add_patch("/api/lessons", cron.api_lessons_update)
    app.router.add_post("/api/pinned-memory", pinned_memory.api_pinned_memory)
    method, path, body = ROUTES[tool]
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, json=body, headers={"X-Session-Key": key})
        answer = await resp.json()
    if resp.status == 403:
        return resp.status, str(answer.get("code") or "")
    return resp.status, "past the ask" if "past the ask" in str(answer) else json.dumps(answer)


class TestAnAgentsTaskProfile:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", sorted(ROUTES))
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_refuses_only_its_own_agent(self, agent: str, tool: str, rows) -> None:
        _memory_writes("researcher-lock", "task", "researcher", False)
        status, code = await _write(_state(run_agent=agent), RUN, tool)
        if agent == "researcher":
            assert (status, code) == (403, "policy_denied")
            assert [(r["agent"], r["tool_name"], r["outcome"]) for r in rows] == [
                ("researcher", tool, "denied")
            ]
        else:
            assert (status, code) == PASSED
            assert rows == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_binds_a_dashboard_chat_on_its_agent(self, agent: str) -> None:
        _memory_writes("researcher-lock", "task", "researcher", False)
        status, code = await _write(_state(chat_agent=agent), CHAT)
        assert (status, code) == ((403, "policy_denied") if agent == "researcher" else PASSED)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool_call", [True, False], ids=["cli", "memory_page"])
    async def test_a_persons_own_add_is_not_asked(self, tool_call: bool, rows) -> None:
        _memory_writes("researcher-lock", "task", "researcher", False)
        state = _state(chat_agent="researcher")
        state._slots["ui"] = state._slots["chat1"]
        status, code = await _write(state, "dashboard:ui", tool_call=tool_call)
        assert (status, code) == PASSED
        assert rows == []

    @pytest.mark.asyncio
    async def test_a_task_profile_that_allows_writes_changes_nothing(self, rows) -> None:
        _memory_writes("researcher-open", "task", "researcher", True)
        assert await _write(_state(run_agent="researcher"), RUN) == PASSED
        assert [(r["agent"], r["outcome"]) for r in rows] == [("researcher", "allowed")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("misconfigured", [True, False])
    async def test_an_unevaluable_profile_degrades_like_the_tools_ask(
        self, misconfigured: bool, _floor_monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.platform.context import PlatformCompositionError

        def _unreadable(agent: str) -> None:
            if misconfigured:
                raise PlatformCompositionError("composition is invalid")
            raise RuntimeError("profile store unreadable")

        degraded: list[str] = []
        _floor_monkeypatch.setattr(gp, "resolve_task_bound_profile", _unreadable)
        _floor_monkeypatch.setattr(
            gp, "audit_governance_degraded", lambda tool, **kw: degraded.append(tool)
        )
        status, code = await _write(_state(run_agent="researcher"), RUN)
        if misconfigured:
            assert (status, code) == (403, "policy_denied")
            assert degraded == []
        else:
            assert (status, code) == PASSED
            assert degraded == ["learn_add"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", sorted(ROUTES))
    async def test_with_no_profile_every_write_is_unchanged(self, tool: str, rows) -> None:
        assert await _write(_state(run_agent="researcher"), RUN, tool) == PASSED
        assert rows == []
