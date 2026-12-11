"""A sub-agent's live browser card is driven from the chat that started it.

The run browses under its own hub key, ``subagent_<id>``; the card's routes accept
that key when a slot this dashboard owns started the run, through nested runs, and
the run's end folds its card.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_browser_live_routes import _app, _live, _post

from kiro_crew import session_surface
from kiro_crew.browser_harness import live_hub as lh
from kiro_crew.dashboard.handlers import browser_live as mod
from kiro_crew.dashboard.handlers.browser_ops import live_session_key


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        mod, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )
    lh.reset_live_hub()
    yield
    lh.reset_live_hub()


def _runs(**parents: str | tuple[str, str]) -> SimpleNamespace:
    def run(p: str | tuple[str, str]) -> SimpleNamespace:
        parent, root = (p, "") if isinstance(p, str) else p
        return SimpleNamespace(parent_session_key=parent, root_session_key=root)

    return SimpleNamespace(_agents={i: run(p) for i, p in parents.items()})


def test_the_hub_key_of_a_run_is_the_prefix_the_card_names() -> None:
    assert live_session_key("subagent:a1b2") == "subagent_a1b2"


def test_a_run_a_chat_started_is_owned_through_its_root() -> None:
    state = SimpleNamespace(
        _slots={"chat-1": object()},
        subagents=_runs(
            a1="dashboard:chat-1",
            b2=("subagent:gone", "dashboard:chat-1"),  # its parent run has left
            c3="dashboard:chat-9",
        ),
    )
    assert mod.owns_live_key(state, "chat-1")
    assert mod.owns_live_key(state, "subagent_a1")
    assert mod.owns_live_key(state, "subagent_b2")
    assert not mod.owns_live_key(state, "subagent_c3")  # another chat's run
    assert not mod.owns_live_key(state, "subagent_zz")  # no run by that id
    assert not mod.owns_live_key(state, "other")
    assert not mod.owns_live_key(SimpleNamespace(_slots={}), "subagent_a1")


def test_a_run_a_cron_chat_started_is_owned_by_its_tab(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    _floor_monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({"cron:1234abcd"}))
    state = SimpleNamespace(_slots={"cron-1234abcd": object()}, subagents=_runs(a1="cron:1234abcd"))
    assert mod.owns_live_key(state, "subagent_a1")


@pytest.mark.asyncio
async def test_the_card_routes_take_a_run_the_chat_started() -> None:
    app, _wire = _app()
    app["state"].subagents = _runs(a1="dashboard:chat-1", c3="dashboard:chat-9")
    await _live("subagent_a1")
    async with TestClient(TestServer(app)) as client:
        status, body = await _post(
            client, "/api/browser/live/ack", {"session_key": "subagent_a1", "seq": 1}
        )
        assert status == 200 and body["session_key"] == "subagent_a1"
        status, body = await _post(
            client, "/api/browser/input/claim", {"session_key": "subagent_c3"}
        )
        assert status == 404 and body["code"] == "unknown_session"
        resp = await client.get("/api/browser/live/subagent_a1/recordings")
        assert resp.status == 200
        resp = await client.get("/api/browser/live/subagent_c3/recordings")
        assert resp.status == 404
