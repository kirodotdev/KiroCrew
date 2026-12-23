"""A runner picked while a chat runs on a server runner takes over with its next message."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_coder_session_launch import sync
from test_session_environment_handlers import _choose, _client, _env_of, _has_a_message

from kiro_crew import session_environment as se
from kiro_crew.dashboard import chat_utils_completion
from kiro_crew.dashboard.environment_switch import apply_next_environment
from kiro_crew.dashboard.handlers import session_environments as handlers

KEY = "dashboard:main"
POOL_A, POOL_B = "ps-0123456789ab_p-a", "ps-0123456789ab_p-b"
LEASE = {"label": "A on Srv", "lease": "l-1"}


@pytest.fixture(autouse=True)
def _developer_flag_on(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


class _Sessions:
    """A session registry holding at most the chat's own session."""

    def __init__(self, *, live=True, busy=False):
        self.live, self.busy, self.resets = live, busy, 0

    def has_session(self, _key):
        return self.live

    async def reset(self, _key, *, skip_if_busy, forget_unused_start):
        assert skip_if_busy and forget_unused_start
        self.resets += 1
        if self.busy or not self.live:
            return False
        self.live = False
        return True

    async def remove(self, *_a, **_k):
        raise AssertionError("a pick must not end the running session")


@pytest.fixture
def pools(monkeypatch):
    async def rows():
        return [
            {"id": i, "name": n, "server": "Srv", "provider": "connected_server_pool"}
            for i, n in ((POOL_A, "A"), (POOL_B, "B"))
        ]

    monkeypatch.setattr(handlers, "_server_pool_rows", rows)


def _on_pool_a():
    se._choices().set(KEY, POOL_A, "connected_server_pool", placement=LEASE)


async def _apply(monkeypatch, sessions, *, children=False):
    async def attached(*_a):
        return children

    monkeypatch.setattr(chat_utils_completion, "subagents_attached_async", attached)
    slot = SimpleNamespace(key="main", forget_session_model_state=lambda: None)
    await apply_next_environment(SimpleNamespace(sessions=sessions), slot, KEY)


@sync
async def test_a_pick_on_a_working_chat_waits_and_leaves_its_runner_alone(
    tmp_path, monkeypatch, pools
):
    async with _client(tmp_path, monkeypatch) as client:
        _on_pool_a()
        _has_a_message(client.slot)
        client.server.app["state"].sessions = _Sessions()
        r = await _choose(client, POOL_B)
        assert r.status == 200 and (await r.json())["applies"] == "next_message"
        body = await _env_of(client)
        assert body["profile"] == POOL_A and body["placement"]["lease"] == "l-1"
        assert body["next"] == {"profile": POOL_B, "name": "B on Srv"}
        # The start still in progress records its lease: the pick keeps waiting.
        se._choices().set(KEY, POOL_A, "connected_server_pool", placement={**LEASE, "lease": "l-2"})
        assert (await _env_of(client))["next"]["profile"] == POOL_B
        # Picking the runner it is on takes the pick back.
        assert (await _choose(client, POOL_A)).status == 200
        body = await _env_of(client)
        assert body["next"] is None and body["placement"]["lease"] == "l-2"
        assert (await _choose(client, None)).status == 200
        assert (await _env_of(client))["next"] == {"profile": None, "name": None}


@sync
async def test_a_pick_does_not_wait_for_a_start_that_waits_for_a_runner(
    tmp_path, monkeypatch, pools
):
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    async with _client(tmp_path, monkeypatch) as client:
        _on_pool_a()
        _has_a_message(client.slot)
        async with slot_switch_session_lock(KEY):
            assert (await (await _choose(client, POOL_B)).json())["applies"] == "next_message"


@sync
async def test_a_chat_with_no_message_still_switches_at_once(tmp_path, monkeypatch, pools):
    async with _client(tmp_path, monkeypatch) as client:
        _on_pool_a()
        assert (await (await _choose(client, POOL_B)).json())["applies"] == "next_start"
        body = await _env_of(client)
        assert body["profile"] == POOL_B and body["next"] is None


@pytest.mark.parametrize("target", [POOL_B, None])
@sync
async def test_the_next_message_moves_the_chat(tmp_path, monkeypatch, pools, target):
    async with _client(tmp_path, monkeypatch) as client:
        _on_pool_a()
        _has_a_message(client.slot)
        await _choose(client, target)
        sessions = _Sessions()
        await _apply(monkeypatch, sessions)
        body = await _env_of(client)
        assert body["profile"] == target and body["next"] is None
        assert not sessions.live
        # Moved once: the message after it keeps the session.
        after = _Sessions()
        await _apply(monkeypatch, after)
        assert after.live and after.resets == 0


@pytest.mark.parametrize("held_by", ["children", "busy"])
@sync
async def test_the_chat_stays_while_work_on_its_runner_would_be_stopped(
    tmp_path, monkeypatch, pools, held_by
):
    async with _client(tmp_path, monkeypatch) as client:
        _on_pool_a()
        _has_a_message(client.slot)
        await _choose(client, POOL_B)
        sessions = _Sessions(busy=held_by == "busy")
        await _apply(monkeypatch, sessions, children=held_by == "children")
        body = await _env_of(client)
        assert sessions.live and body["placement"]["lease"] == "l-1"
        assert body["profile"] == POOL_A and body["next"]["profile"] == POOL_B
