"""A person's fork opens on their Default Approval Mode, as New chat does.

``POST /api/chat/slots/{slot}/fork`` is a new chat the person opens, so the child takes
``dashboard.default_approval_mode`` through ``chat_default_mode.seed_new_chat``, before
its first ``slots`` frame: never the source chat's own pick (the chat menu sets one
chat only) and never its YOLO. The same gates as New chat hold: the ``approval_modes``
ceiling, a bot's chat (its Profile decides), an app's or a relayed request. An agent's
``session_fork`` keeps the caller's posture and is not seeded.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_default_mode, chat_fork, chat_handlers, mode_scope
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER


@pytest.fixture
def cfg() -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.default_approval_mode = "trust"
    return cfg


@pytest.fixture
def state(tmp_path, cfg, _floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew import approval_mode_policy

    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    loader = SimpleNamespace(load=lambda: cfg)
    _floor_monkeypatch.setattr(chat_fork, "KiroCrewConfig", loader)
    _floor_monkeypatch.setattr(chat_handlers, "KiroCrewConfig", loader)
    _floor_monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda mode: True)
    return _make_state(tmp_path)


def _parent(state: Any, name: str = "parent", **kwargs: Any) -> Any:
    slot = state.get_or_create_slot(name, **kwargs)
    slot.append("user", "hi", "msg msg-u")
    slot.append("assistant", "hello", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return slot


async def _post(
    state: Any, path: str, headers: dict | None = None, body: dict | None = None
) -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/fork", chat_fork.api_chat_slot_fork)
    app.router.add_post("/api/chat/slots/{slot}/promote", chat_fork.api_chat_slot_promote)
    async with TestClient(TestServer(as_owner(app))) as client:
        resp = await client.post(path, json=body or {}, headers=headers or {})
        return resp.status, await resp.json()


async def _fork(
    state: Any, name: str = "parent", headers: dict | None = None, body: dict | None = None
) -> Any:
    status, payload = await _post(state, f"/api/chat/slots/{name}/fork", headers, body)
    assert status == 200, payload
    return state._slots[payload["key"]]


def _mode(slot: Any) -> str:
    if slot._trust:
        return "trust"
    return "trust_reads" if slot._trust_reads else "normal"


@pytest.mark.asyncio
@pytest.mark.parametrize("default", ["trust", "trust_reads"])
async def test_a_normal_chats_fork_opens_on_the_default(state, cfg, default) -> None:
    cfg.dashboard.default_approval_mode = default
    _parent(state)

    child = await _fork(state)

    assert _mode(child) == default
    assert child._trust_owner_set is (default == "trust")


@pytest.mark.asyncio
async def test_the_default_is_on_the_childs_first_frame(state) -> None:
    """Seeded inside the mint's push-suspended block: no frame shows the child on Normal."""
    _parent(state)
    seen: list[str] = []

    def capture(payload: dict) -> None:
        if payload.get("_type") == "slots":
            seen.extend(_mode(s) for k, s in list(state._slots.items()) if k != "parent")

    state._broadcast = capture  # the real coalescer still runs
    state._slots_broadcast_last = float("-inf")

    await _fork(state)

    assert seen and set(seen) == {"trust"}


@pytest.mark.asyncio
async def test_a_trust_chats_fork_takes_the_default_not_the_source(state, cfg) -> None:
    cfg.dashboard.default_approval_mode = "normal"
    parent = _parent(state)
    parent._trust = True
    parent._trust_owner_set = True

    child = await _fork(state)

    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_a_yolo_chats_fork_takes_the_default_not_yolo(state, cfg, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.chat_utils import effective_session_key

    cfg.dashboard.default_approval_mode = "trust_reads"
    parent = _parent(state)
    _floor_monkeypatch.setattr(chat_yolo, "live", lambda s: s == effective_session_key(parent))
    armed: list[Any] = []
    _floor_monkeypatch.setattr(chat_yolo, "arm", lambda *a, **k: armed.append((a, k)))

    child = await _fork(state)

    # The default, not Trust; and no YOLO grant is armed for the child.
    assert _mode(child) == "trust_reads"
    assert armed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("eligible", [True, False])
async def test_approve_for_me_where_the_fork_can_hold_it(
    state, cfg, _floor_monkeypatch, eligible
) -> None:
    cfg.dashboard.default_approval_mode = "approve_for_me"
    _parent(state)
    turned_on: list[Any] = []

    async def is_eligible(_state: Any, _slot: Any) -> bool:
        return eligible

    async def saved(*_a: Any, **_k: Any) -> bool:
        return True

    async def on(_state: Any, slot: Any, _fence: Any = None) -> bool:
        turned_on.append(slot)
        return True

    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_eligible", is_eligible)
    _floor_monkeypatch.setattr(mode_scope, "save_widening", saved)
    _floor_monkeypatch.setattr(mode_scope, "approve_for_me_on", on)

    child = await _fork(state)

    assert turned_on == ([child] if eligible else [])
    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_the_governance_ceiling_holds_the_fork_down(state, _floor_monkeypatch) -> None:
    from kiro_crew import approval_mode_policy

    _floor_monkeypatch.setattr(approval_mode_policy, "clamp_session_mode", lambda m: "normal")
    _parent(state)

    status, payload = await _post(state, "/api/chat/slots/parent/fork")

    assert status == 200, payload
    assert _mode(state._slots[payload["key"]]) == "normal"
    # The reply says so, as New chat's does, for the dashboard's one notice.
    assert payload["default_mode_refused"] == "policy"


@pytest.mark.asyncio
async def test_a_source_that_moves_during_the_seed_is_refused(state, _floor_monkeypatch) -> None:
    """The seed suspends; a source whose workspace moved meanwhile is not copied."""
    parent = _parent(state)
    before = set(state._slots)

    async def moving_seed(*_a: Any, **_k: Any) -> str:
        parent.workspace = "elsewhere"
        return ""

    _floor_monkeypatch.setattr(chat_default_mode, "seed_new_chat", moving_seed)

    status, _payload = await _post(state, "/api/chat/slots/parent/fork")

    assert status != 200
    assert set(state._slots) == before  # the child was withdrawn


@pytest.mark.asyncio
async def test_a_bots_chat_keeps_its_profile_seed(state, _floor_monkeypatch) -> None:
    from kiro_crew.dashboard import crewmate_approval

    seen: list[Any] = []

    def name_for(_cfg: Any, execution: Any) -> str:
        seen.append(execution)
        return "bot"

    _floor_monkeypatch.setattr(crewmate_approval, "crewmate_name_for", name_for)
    _parent(state)

    child = await _fork(state)

    assert _mode(child) == "normal"
    assert seen and all(e is not None for e in seen)  # asked about the fork's own record


@pytest.mark.asyncio
async def test_a_fork_of_an_app_agents_chat_is_not_seeded(state) -> None:
    """New chat skips an app agent's chat; so does its fork, which keeps that agent."""
    _parent(state).app_agent_owner = "some-app"

    child = await _fork(state)

    assert child.app_agent_owner == "some-app"
    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_a_fork_of_a_surface_mode_chat_is_not_seeded(state) -> None:
    """New chat skips a create on a surface mode; the fork keeps the parent's."""
    _parent(state, mode="side")

    child = await _fork(state)

    assert child.mode == "side"
    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_a_surface_mode_chat_forked_as_a_plain_chat_takes_the_default(state) -> None:
    _parent(state, mode="side")

    child = await _fork(state, body={"mode": ""})

    assert child.mode == ""
    assert _mode(child) == "trust"


@pytest.mark.asyncio
@pytest.mark.parametrize("default", ["trust", "trust_reads"])
async def test_a_relayed_request_gets_no_standing_grant(state, cfg, default) -> None:
    """A pane may give no standing grant: Trust reads stays out too."""
    cfg.dashboard.default_approval_mode = default
    _parent(state)

    child = await _fork(state, headers={PANE_RELAY_MARKER: "1"})

    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_an_apps_fork_is_not_seeded(state, _floor_monkeypatch) -> None:
    calls: list[Any] = []

    async def spy(*a: Any, **k: Any) -> str:
        calls.append(a)
        return ""

    _floor_monkeypatch.setattr(chat_default_mode, "seed_new_chat", spy)
    _parent(state, app="some-app")

    child = await _fork(state, headers={"X-Test-App": "some-app"})

    assert calls == []
    assert _mode(child) == "normal"


@pytest.mark.asyncio
async def test_keep_this_chat_opens_on_the_default(state) -> None:
    _parent(state, memory_mode="temporary")

    status, body = await _post(state, "/api/chat/slots/parent/promote")

    assert status == 200, body
    assert _mode(state._slots[body["key"]]) == "trust"


def test_an_agents_session_fork_is_not_seeded(state, _floor_monkeypatch) -> None:
    """``session_fork`` copies the caller's posture (``session_tree``); no default."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils import slot_history_key

    async def refuse(*_a: Any, **_k: Any) -> str:
        raise AssertionError("an agent's fork must not take the person's default")

    _floor_monkeypatch.setattr(chat_default_mode, "seed_new_chat", refuse)
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    _floor_monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(sc, "sel", lambda: MagicMock())
    caller = _parent(state, "chat-1")
    caller.drain()
    _save_slot_to_history(state, caller, closed=False)

    result = asyncio.run(sc.fork_session(state, caller_session_key=slot_history_key(caller)))

    assert _mode(state.get_slot(result["target"])) == "normal"
