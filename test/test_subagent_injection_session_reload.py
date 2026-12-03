"""The session-not-found reload in ``_inject_with_retry`` starts an attempt of its own.

When the live backend has lost the parent's session, the injection resets it and
claims it again in the same task, then replays the announce. That replay is a second
turn inside one claim, so it must not share the first turn's attempt: whatever the
first turn received inline is settled by that turn's own end (it did not land), and
the replay's landing confirms only what the replay received.

The reload is refused once a tool ran, so in production the first turn holds no
marks; the pin drives the attempt rule directly rather than leaning on that guard.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from test_spawn_sub_agents_duplicate_never_loss import (
    _channel_route,
    _mark_under_the_live_turn,
    _new_sessions,
    _returned_child,
    _run_as_far_as_it_goes,
)
from test_spawn_sub_agents_settle_at_release import _nested_gateway, _settled
from test_subagent_injection_live_turn import _HANG_CEILING_S, _provider_factory


@pytest.mark.asyncio
async def test_the_reloaded_replay_does_not_confirm_what_the_lost_turn_received() -> None:
    """Attempt 1 received the nested reply carrying G, then the backend answered that
    it holds no session under that id. The reload resets and re-claims the session in
    the same task and replays X's announce, which lands. G's mark belongs to attempt
    1, which never landed, so the replay's landing must not confirm it: G is
    delivered as a turn of its own."""
    from kiro_crew.acp.client import AcpError

    sessions = _new_sessions()
    key = "slack:C1:1700000000.1"
    x = _returned_child("child-x", key)
    g = _returned_child("child-g", key)
    gateway = _nested_gateway(sessions, x, g)
    seen: dict[str, Any] = {"turns": []}

    async def stream(_client: Any, message: str, **kw: Any) -> str:
        seen["turns"].append(message)
        if len(seen["turns"]) == 1:
            seen["marked"] = _mark_under_the_live_turn(sessions, gateway.subagent_mgr, key, g.id)
            seen["g_route"] = _channel_route(gateway, g, key)
            await _run_as_far_as_it_goes(seen["g_route"])
            raise AcpError("Session not found")  # the backend lost the session
        on_complete = kw.get("on_complete")
        if on_complete is not None:
            on_complete(SimpleNamespace(stop_reason="end_turn"))
        return f"answered {message}"

    with patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream):
        await asyncio.wait_for(_channel_route(gateway, x, key), _HANG_CEILING_S)
        await _settled(gateway)

    assert seen["marked"] == {"child-g"}
    # The reset frees the permit, so G's own turn may run before or after the
    # replay re-claims the session; what matters is that it runs.
    assert seen["turns"][0] == "child-x done"
    assert sorted(seen["turns"]) == ["child-g done", "child-x done", "child-x done"], (
        "the reloaded replay's landing confirmed the inline result the lost turn "
        f"received (turns={seen['turns']!r})"
    )
    assert g._report_delivered is True
    assert gateway._inline_parked == {}


@pytest.mark.asyncio
async def test_the_reload_rebuilds_the_parent_as_the_agent_and_model_the_reset_ended() -> None:
    """A Slack thread on its own agent is claimed with that agent and never with a
    model: the allocation resolves the model from the agent's template. The reload's
    fresh claim names neither, so it carries the identity of the session the reset
    ended; otherwise the thread restarts as the default agent on the default model,
    and a later claim takes that live session as it is. The claim does not pass the
    approval policy: with nothing queued, the reloaded session's policy is empty, as a
    fresh claim's is."""
    from kiro_crew.acp.client import AcpError
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.integration_sections import TemplateSettingsConfig
    from kiro_crew.session import SessionManager

    built: list[tuple[Any, Any]] = []
    build = _provider_factory()

    def factory(session_key: Any = None, agent: Any = None, **kwargs: Any) -> Any:
        built.append((agent, kwargs.get("model_override")))
        return build(session_key, agent=agent, **kwargs)

    cfg = KiroCrewConfig()
    cfg.templates = {"thread-agent": TemplateSettingsConfig(model="thread-model")}
    sessions = SessionManager(cfg, provider_factory=factory)
    key = "slack:C1:1700000000.1"
    await sessions.get_or_create(key, agent="thread-agent", channel_id="C1")
    sessions.release(key)
    sessions.set_approval_policy(key, "auto")
    assert sessions.get_approval_policy(key) == "auto"
    assert built == [("thread-agent", "thread-model")]

    child = _returned_child("child-1", key)
    gateway = _nested_gateway(sessions, child)
    turns: list[str] = []

    async def stream(_client: Any, message: str, **kw: Any) -> str:
        turns.append(message)
        if len(turns) == 1:
            raise AcpError("Session not found")  # the backend lost the session
        on_complete = kw.get("on_complete")
        if on_complete is not None:
            on_complete(SimpleNamespace(stop_reason="end_turn"))
        return f"answered {message}"

    with patch("kiro_crew.slack.gateway.stream_and_collect", side_effect=stream):
        await asyncio.wait_for(_channel_route(gateway, child, key), _HANG_CEILING_S)
        await _settled(gateway)

    assert turns == ["child-1 done", "child-1 done"]
    assert built == [("thread-agent", "thread-model")] * 2, (
        f"the reload rebuilt the parent as (agent, model) {built[1:]!r}, "
        "not as the agent and model the reset ended"
    )
    assert sessions.get_agent(key) == "thread-agent"
    assert (
        sessions.get_approval_policy(key) == ""
    ), "the reload's claim passed the approval policy; it leaves it as a fresh claim does"
