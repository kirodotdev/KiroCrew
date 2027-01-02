"""The start pass after a restart refuses every session the batch route refuses.

``work_dispatch_batch.restart_unstarted`` acts for a conductor with no request, so it
runs the route's own session-state gates by key (``_session_refusal``). Each case
builds one session state, drives the batch route (``retry_unbound``) through the real
entry gate and the start pass on the same state, and asserts they agree: refused by
the route means nothing started, admitted means started.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_session_control_owner_dm import (
    DISCORD_DM,
    DISCORD_DM_CONVERSATION,
    DISCORD_THREAD,
    THREAD,
    _channel_slot,
    _owner_discord,
    _state,
)
from test_slack_code_channel_dispatch_exemption import TEAM, _cfg, _channel, _owner_turn

from kiro_crew import remote_turn, session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.config import live as live_config_mod
from kiro_crew.dashboard import card_send, create_rate_limit, crew_api_app_turn
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.session_control_parts import code_channel_exemption as cce
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack.code_channels import audience
from kiro_crew.slack.code_channels import binding as cc_binding
from kiro_crew.slack.code_channels import surface as cc_surface
from kiro_crew.slack.code_channels.store import CodeChannelStore, set_store

#: The agent budget and the start pass are the runtime fabric's (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWNER_SLACK = "U0OWNER0001"


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    _floor_monkeypatch.setattr(cc_binding, "code_channels_on", lambda cfg: cfg is not None)
    _floor_monkeypatch.setattr(cce, "_live_config", lambda: _cfg(dispatch=True))
    _floor_monkeypatch.setattr(cc_surface, "workspace_admitted", lambda team: team == TEAM)
    _floor_monkeypatch.setattr(slack_handler, "is_owner", lambda user: user == OWNER_SLACK)
    create_rate_limit.reset_for_tests()
    audience.clear()
    cce.forget_senders()
    live_config_mod._clear_torn_files()
    yield
    set_store(None)
    audience.clear()
    cce.forget_senders()
    live_config_mod._clear_torn_files()
    create_rate_limit.reset_for_tests()


@pytest.fixture
def started(monkeypatch) -> list[str]:
    """The keys either side reached ``retry_unbound`` for; the fence admits."""
    keys: list[str] = []

    async def record(state, key, fence, label, **_kw):
        if _kw.get("dry_run"):
            return 1, 0  # the board has something to start
        if _kw.get("refused"):
            return 1, 0  # said on the items, nothing started
        keys.append(key)
        return 0, 0

    async def passes(state, slot, sk, *, answers=None) -> str:
        return ""

    monkeypatch.setattr(batch_fabric, "retry_unbound_as", record)
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    # The tool gate's own pairing is test_batch_restart_tool_gate.py.
    monkeypatch.setattr(batch, "_tool_gate_refusal", passes)
    return keys


def _with_batch(slot) -> str:
    """Give *slot*'s session a board with one stored batch; its presented key."""
    sk = effective_session_key(slot)
    key = session_ledger.ledger_key(sk)
    wl.ensure_conductor(key, goal="g")
    batch.store_specs(wl.conductor_dir(key), "b_pair", {}, {})
    return sk


def _route(state, sk: str, claim: str = "") -> tuple[int, str]:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/work-ledger/dispatch", app=app, headers={"X-Session-Key": sk}
    )
    req["internal_auth"], req["app"] = True, claim
    req.json = AsyncMock(return_value={"retry_unbound": True})  # type: ignore[method-assign]
    resp = asyncio.run(routes.api_work_dispatch_batch(req))
    return resp.status, str(json.loads(resp.text).get("code") or "")


def _pair(state, sk: str, started: list[str]) -> tuple[bool, bool, str]:
    """``(route started, start pass started, the start pass's reason)``.

    The start pass's side runs first, so a load only the route made cannot help it.
    """
    why = asyncio.run(batch._session_refusal(state, sk))
    asyncio.run(batch.restart_unstarted(state))
    by_pass = bool(started)
    started.clear()
    status, _code = _route(state, sk)
    by_route = bool(started) and status == 200
    started.clear()
    return by_route, by_pass, why


def test_an_unrecognised_session_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-ghost", linked_session_key="subagent:gone")
    sk = _with_batch(slot)
    assert _pair(state, sk, started) == (False, False, "not recognised")


@pytest.mark.parametrize("whose", ["a card's", "a remote credential's", "an app grant's", "own"])
def test_a_turn_that_may_not_hand_work_on_starts_no_batch(
    tmp_path, monkeypatch, started, whose
) -> None:
    """The route creates and seeds sessions, which main refuses these turns one by one."""
    state = _state(tmp_path, monkeypatch)
    remote = whose == "a remote credential's"
    slot = state.get_or_create_slot(f"{remote_turn.SLOT_PREFIX}{'0a' * 16}" if remote else "chat-c")
    sk = _with_batch(slot)
    claim = crew_api_app_turn.GONE_GRANT_CLAIM if whose == "an app grant's" else ""
    if whose == "a card's":
        monkeypatch.setitem(card_send._running_card_turns, sk, 1)

    status, code = _route(state, sk, claim)

    if whose == "own":
        assert (status, bool(started)) == (200, True)
        return
    assert (status, started) == (403, [])
    assert (
        code
        == {
            "a card's": "card_turn_delegation_refused",
            "a remote credential's": remote_turn.CODE,
            "an app grant's": "app_turn_delegation_refused",
        }[whose]
    )


def test_a_restricted_session_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-private")
    sk = _with_batch(slot)
    state._restricted_keys.add(sk)
    assert _pair(state, sk, started) == (False, False, "restricted")


def test_a_channel_caller_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state)
    slot = _channel_slot(state, DISCORD_THREAD, origin=ChannelLink("discord", channel_id=THREAD))
    sk = _with_batch(slot)
    assert _pair(state, sk, started) == (False, False, "channel session")


def test_a_dashboard_session_mirrored_to_a_room_starts_nothing(
    tmp_path, monkeypatch, started
) -> None:
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state)
    slot = state.get_or_create_slot("chat-mirrored")
    sk = _with_batch(slot)
    state.sessions.set_mirror_link(sk, ChannelLink("discord", channel_id=THREAD))
    assert _pair(state, sk, started) == (False, False, "channel session")


def test_a_code_channel_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, _store = _channel(state, tmp_path)
    _owner_turn(slot)
    # Unloaded until the gate's own load: the code-channel answer needs that call.
    set_store(CodeChannelStore(path=tmp_path / "slack-code-channels.json"))
    sk = _with_batch(slot)
    assert _pair(state, sk, started) == (False, False, "code channel")


def test_the_owners_own_dm_is_admitted_and_started(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    _owner_discord(state)
    slot = _channel_slot(state, DISCORD_DM, origin=DISCORD_DM_CONVERSATION)
    sk = _with_batch(slot)
    assert _pair(state, sk, started) == (True, True, "")


def test_a_plain_dashboard_conductor_is_admitted_and_started(
    tmp_path, monkeypatch, started
) -> None:
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-lead")
    sk = _with_batch(slot)
    assert _pair(state, sk, started) == (True, True, "")


def test_a_fence_refusal_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    _with_batch(state.get_or_create_slot("chat-lead"))
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, "member_scope_denied"))
    asyncio.run(batch.restart_unstarted(state))
    assert started == []


def test_a_gate_that_raises_starts_nothing(tmp_path, monkeypatch, started) -> None:
    state = _state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-lead")
    _with_batch(slot)

    def broken(*_a: Any, **_k: Any):
        raise RuntimeError("no answer")

    monkeypatch.setattr(routes, "caller_admission_with_route", broken)
    asyncio.run(batch.restart_unstarted(state))
    assert started == []
