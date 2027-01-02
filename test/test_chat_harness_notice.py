# SPDX-License-Identifier: Apache-2.0
"""A live chat says once when new chats start on another harness than it runs.

A chat's session keeps its harness while it lives, so a change of the Settings
harness leaves an open chat on the old one. The config watcher's applier gives
each such chat one ``notice`` row naming both harnesses, claimed once per chat and
pair on the chat transcript's metadata line; a chat whose next session would start on the
harness it runs, or that has no live session, is told nothing. A session whose
start began before the change and registered after the sweep is told at its turn,
through the same claim, so no chat is told twice.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from chat_agent_selection_helpers import _finished, _turn_state
from chat_test_helpers import _make_state, drain_background_tasks

from kiro_crew import members as members_mod
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import chat_harness_notice as notice
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import default_timeout

_SELECTABLE = frozenset({"kas", "claude", "codex"})


@pytest.fixture
def harnesses(monkeypatch):
    """KAS, Claude Code and Codex selectable; no chat was created on a harness of its own."""
    from kiro_crew.agent_sdk import backends

    monkeypatch.setattr(backends, "selectable_backends", lambda: _SELECTABLE)
    monkeypatch.setattr(members_mod, "_CREWMATE_WORKER_SLOTS", set())
    monkeypatch.setattr(members_mod, "_CREWMATE_WORKER_MEMBERS", {})
    monkeypatch.setattr(members_mod, "_SESSION_BACKEND_PICKS", {})


def _config(default: str) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = default
    cfg.agent.member_acp_backend = default
    return cfg


def _bare_chat(tmp_path, live: str | None, name: str = "chat-1"):
    """A dashboard chat whose live session runs *live* (``None``: none), its transcript unwritten."""
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    slot = state.get_or_create_slot(name)
    key = effective_session_key(slot)
    provider = None if live is None else SimpleNamespace(capabilities=capabilities_for(live))
    state.sessions.get_provider.side_effect = lambda k: provider if k == key else None
    return state, slot


def _seed_transcript(state, slot) -> None:
    """Write *slot*'s metadata line, which a claim needs. Blocking: off the loop in a coroutine."""
    state.conversation_log.update_metadata(effective_session_key(slot), {"title": "a chat"})


def _chat(tmp_path, live: str | None, name: str = "chat-1"):
    """:func:`_bare_chat` with its transcript written, for a test that runs no loop of its own."""
    state, slot = _bare_chat(tmp_path, live, name)
    _seed_transcript(state, slot)
    return state, slot


async def _live_chat(tmp_path, live: str | None, name: str = "chat-1"):
    """:func:`_chat` for a coroutine: the transcript is written on a worker thread."""
    state, slot = _bare_chat(tmp_path, live, name)
    await asyncio.to_thread(_seed_transcript, state, slot)
    return state, slot


def _told(slot) -> list[dict]:
    return [
        m
        for m in slot.messages
        if (m.get("meta") or {}).get("kind") == notice.NEW_CHAT_HARNESS_NOTICE_KIND
    ]


def _apply(state, default: str) -> int:
    return asyncio.run(notice.surface_new_chat_harness_notices(state, _config(default)))


def test_a_live_chat_on_another_harness_than_new_chats_says_so_once(tmp_path, harnesses):
    state, slot = _chat(tmp_path, "kas")
    assert _apply(state, "claude") == 1
    rows = _told(slot)
    assert len(rows) == 1
    row = rows[0]
    assert row["role"] == "notice"
    assert row["content"] == "ℹ This chat runs on Kiro Agent. Start a new chat to use Claude Code."
    assert row["meta"]["notice"] == gn.GATEWAY_NOTICE_NEW_CHAT_HARNESS
    assert row["meta"]["notice_args"] == {
        "chat_harness": "Kiro Agent",
        "new_harness": "Claude Code",
    }
    # The same change seen again, and after a restart that reads the claim back.
    assert _apply(state, "claude") == 0
    state.conversation_log = ConversationLog()
    assert _apply(state, "claude") == 0
    assert len(_told(slot)) == 1


@pytest.mark.asyncio
async def test_an_unbound_channel_chat_claims_and_releases_its_transcript(tmp_path, harnesses):
    state, slot = _bare_chat(tmp_path, "kas", name="slack_1700000000.1")
    slot.channel_origin = True
    slot.linked_session_key = ""
    session_key = effective_session_key(slot)
    transcript_key = slot_history_key(slot)
    assert transcript_key != session_key
    await asyncio.to_thread(
        state.conversation_log.update_metadata, transcript_key, {"title": "a channel chat"}
    )
    provider = state.sessions.get_provider(session_key)

    # A reset after the claim puts the marker back on the channel transcript.
    state.sessions.get_provider.side_effect = [provider, None]
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 0
    metadata = await asyncio.to_thread(state.conversation_log.get_metadata, transcript_key)
    assert metadata.get(notice.NEW_CHAT_HARNESS_NOTICE_FIELD) is None

    # The live session keeps its dashboard key, while the claim stays with its transcript.
    state.sessions.get_provider.side_effect = lambda key: provider if key == session_key else None
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 1
    metadata = await asyncio.to_thread(state.conversation_log.get_metadata, transcript_key)
    assert metadata[notice.NEW_CHAT_HARNESS_NOTICE_FIELD] == {
        "chat": "kas",
        "new": "claude",
    }
    assert await asyncio.to_thread(state.conversation_log.get_metadata, session_key) == {}
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 0
    assert len(_told(slot)) == 1


def test_another_pair_is_told_again_and_a_match_says_nothing(tmp_path, harnesses):
    state, slot = _chat(tmp_path, "kas")
    _apply(state, "claude")
    assert _apply(state, "kas") == 0
    assert _apply(state, "codex") == 1
    told = [row["meta"]["notice_args"]["new_harness"] for row in _told(slot)]
    assert told == ["Claude Code", "OpenAI Codex"]


def test_a_chat_with_no_live_session_says_nothing(tmp_path, harnesses):
    # Its next session starts on the harness new chats get, which its chip names.
    state, slot = _chat(tmp_path, None)
    assert _apply(state, "claude") == 0
    assert _told(slot) == []


def test_a_chat_created_on_its_harness_says_nothing(tmp_path, harnesses):
    state, slot = _chat(tmp_path, "kas")
    members_mod.note_session_backend_pick(effective_session_key(slot), "kas")
    assert _apply(state, "claude") == 0
    assert _told(slot) == []


def test_a_bots_own_chat_and_its_workers_say_nothing(tmp_path, harnesses):
    # Their next session starts on the Bot's harness, and a Bot's chat draws no notice row.
    for key in ("dashboard:member-pebble-0123456789ab", "dashboard_member-pebble-0123456789ab"):
        assert notice.harnesses_apart(key, "kas", _config("claude")) is None
    assert notice.harnesses_apart("dashboard:chat-1", "kas", _config("claude")) == ("kas", "claude")
    state, slot = _chat(tmp_path, "kas", name="chat-7")
    members_mod._CREWMATE_WORKER_SLOTS.add("chat-7")
    assert _apply(state, "claude") == 0
    assert _told(slot) == []


@pytest.mark.asyncio
async def test_the_applier_sweep_runs_as_a_tracked_task(tmp_path, harnesses):
    # Off the applier, so no later applier waits on it.
    state, slot = await _live_chat(tmp_path, "kas")
    state._background_tasks = set()
    task = notice.schedule_new_chat_harness_notices(state, _config("claude"))
    assert task in state._background_tasks
    await asyncio.wait_for(task, default_timeout())
    assert len(_told(slot)) == 1
    assert task not in state._background_tasks


@pytest.mark.asyncio
async def test_a_cancel_during_the_claim_still_draws_its_row(monkeypatch, tmp_path, harnesses):
    # The claim's worker thread commits the pair whatever its awaiter does, so a
    # Stop during the claim waits for the row and is raised after it.
    state, slot = await _live_chat(tmp_path, "kas")
    provider = state.sessions.get_provider(effective_session_key(slot))
    loop = asyncio.get_running_loop()
    claiming, go_on = asyncio.Event(), threading.Event()
    real_claim = notice.claim_notice

    def slow_claim(*args):
        # On the claim's worker thread: say it is in, then hold until the cancel landed.
        loop.call_soon_threadsafe(claiming.set)
        assert go_on.wait(default_timeout())
        return real_claim(*args)

    monkeypatch.setattr(notice, "claim_notice", slow_claim)
    monkeypatch.setattr(live, "snapshot", lambda: _config("claude"))
    key = effective_session_key(slot)
    turn = asyncio.ensure_future(notice.surface_on_start(state, slot, key, provider))
    await asyncio.wait_for(claiming.wait(), default_timeout())
    turn.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(turn, default_timeout())
    assert len(_told(slot)) == 1


@pytest.mark.asyncio
async def test_a_change_back_during_the_claim_tells_nothing_and_loses_nothing(
    monkeypatch, tmp_path, harnesses
):
    # The factory moves back to the chat's harness while the claim runs: no row, and
    # the claim is put back, so the next real switch still tells this chat.
    state, slot = await _live_chat(tmp_path, "kas")
    state.sessions._factory_cfg = _config("claude")
    loop = asyncio.get_running_loop()
    claiming, go_on = asyncio.Event(), threading.Event()
    real_claim = notice.claim_notice

    def slow_claim(*args):
        loop.call_soon_threadsafe(claiming.set)
        assert go_on.wait(default_timeout())
        return real_claim(*args)

    monkeypatch.setattr(notice, "claim_notice", slow_claim)
    sweep = asyncio.ensure_future(notice.surface_new_chat_harness_notices(state, _config("claude")))
    await asyncio.wait_for(claiming.wait(), default_timeout())
    state.sessions._factory_cfg = _config("kas")
    go_on.set()
    assert await asyncio.wait_for(sweep, default_timeout()) == 0
    assert _told(slot) == []
    monkeypatch.setattr(notice, "claim_notice", real_claim)
    state.sessions._factory_cfg = _config("claude")
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 1
    assert len(_told(slot)) == 1


@pytest.mark.asyncio
async def test_a_claim_put_back_restores_the_newer_claim_it_wrote_over(
    monkeypatch, tmp_path, harnesses
):
    # A turn claims Codex while an older sweep's Claude claim waits. The sweep then
    # writes over Codex, finds Codex in force and puts Codex back, so the Codex
    # sweep after it tells this chat nothing twice.
    state, slot = await _live_chat(tmp_path, "kas")
    key = effective_session_key(slot)
    provider = state.sessions.get_provider(key)
    state.sessions._factory_cfg = _config("claude")
    loop = asyncio.get_running_loop()
    claiming, go_on, held = asyncio.Event(), threading.Event(), threading.Event()
    real_claim = notice.claim_notice

    def slow_first_claim(*args):
        if not held.is_set():
            held.set()
            loop.call_soon_threadsafe(claiming.set)
            assert go_on.wait(default_timeout())
        return real_claim(*args)

    monkeypatch.setattr(notice, "claim_notice", slow_first_claim)
    sweep = asyncio.ensure_future(notice.surface_new_chat_harness_notices(state, _config("claude")))
    await asyncio.wait_for(claiming.wait(), default_timeout())
    state.sessions._factory_cfg = _config("codex")
    monkeypatch.setattr(live, "snapshot", lambda: _config("codex"))
    assert await notice.surface_on_start(state, slot, key, provider)
    go_on.set()
    assert await asyncio.wait_for(sweep, default_timeout()) == 0
    assert await notice.surface_new_chat_harness_notices(state, _config("codex")) == 0
    assert [row["meta"]["notice_args"]["new_harness"] for row in _told(slot)] == ["OpenAI Codex"]


@pytest.mark.asyncio
async def test_a_session_replaced_during_the_claim_tells_nothing_and_loses_nothing(
    monkeypatch, tmp_path, harnesses
):
    # A reset ends the chat's KAS session while the sweep's claim runs: no row names
    # the ended session's harness, and the claim is put back.
    state, slot = await _live_chat(tmp_path, "kas")
    key = effective_session_key(slot)
    loop = asyncio.get_running_loop()
    claiming, go_on = asyncio.Event(), threading.Event()
    real_claim = notice.claim_notice

    def slow_claim(*args):
        loop.call_soon_threadsafe(claiming.set)
        assert go_on.wait(default_timeout())
        return real_claim(*args)

    monkeypatch.setattr(notice, "claim_notice", slow_claim)
    sweep = asyncio.ensure_future(notice.surface_new_chat_harness_notices(state, _config("claude")))
    await asyncio.wait_for(claiming.wait(), default_timeout())
    state.sessions.get_provider.side_effect = lambda _key: None
    go_on.set()
    assert await asyncio.wait_for(sweep, default_timeout()) == 0
    assert _told(slot) == []
    metadata = await asyncio.to_thread(state.conversation_log.get_metadata, key)
    assert metadata.get(notice.NEW_CHAT_HARNESS_NOTICE_FIELD) is None


@pytest.mark.asyncio
async def test_the_watcher_schedules_one_sweep_for_a_default_harness_change(monkeypatch):
    # The session manager's applier runs first, so the sweep judges each chat against
    # the config its factory took; the catalog's own frame makes the chips re-read.
    from aiohttp import web

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.dashboard.server import _register_config_watch

    swept: list[KiroCrewConfig] = []
    frames: list[str] = []
    monkeypatch.setattr(
        notice, "schedule_new_chat_harness_notices", lambda _state, config: swept.append(config)
    )
    state = SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        set_dynamic_cards_enabled=lambda *_a: None,
        push_refresh=frames.append,
    )
    app = web.Application()
    _register_config_watch(app, state, None)
    sub = next(s for s in app["config_watch_subscriptions"] if s.name == "chat.new_chat_harness")
    assert sub.prefixes == ("agent.acp_backend",)
    new = _config("claude")
    sub.callback()(
        ConfigChange(old=_config("kas"), new=new, changed=frozenset({"agent.acp_backend"}))
    )
    assert swept == [new]
    assert frames == []


@pytest.mark.asyncio
async def test_a_session_started_before_the_switch_is_told_at_its_turn(
    tmp_path, monkeypatch, harnesses
):
    # The start began on the old factory and registered after the switch's sweep
    # passed this chat by: its turn compares it with the config in force now.
    state = _turn_state(tmp_path, monkeypatch)
    state.conversation_log = ConversationLog()
    slot = state.get_or_create_slot("racing")
    provider = state.sessions.get_or_create.return_value[0]
    provider.capabilities = capabilities_for("kas")
    # The session the turn claims is the one registered under its key.
    state.sessions.get_provider.side_effect = lambda key: provider
    monkeypatch.setattr(live, "snapshot", lambda: _config("claude"))
    slot.append("user", "first")
    await _finished(chat_runner._run_chat(state, slot, "first"), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")
    rows = _told(slot)
    assert [row["meta"]["notice_args"] for row in rows] == [
        {"chat_harness": "Kiro Agent", "new_harness": "Claude Code"}
    ]
    # The sweep that lands once the session is registered claims nothing more.
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 0
    assert len(_told(slot)) == 1


@pytest.mark.asyncio
async def test_a_chat_the_sweep_finds_mid_turn_is_told_at_its_next_turn(
    tmp_path, monkeypatch, harnesses
):
    # The claim rewrites the transcript's first line under the lock a running turn
    # appends under, so the sweep leaves that chat to its next turn.
    state = _turn_state(tmp_path, monkeypatch)
    state.conversation_log = ConversationLog()
    slot = state.get_or_create_slot("busy")
    provider = state.sessions.get_or_create.return_value[0]
    provider.capabilities = capabilities_for("kas")
    provider.has_active_turn = lambda: True
    state.sessions.get_provider.side_effect = lambda key: provider
    slot.append("user", "first")
    await asyncio.to_thread(_seed_transcript, state, slot)
    assert await notice.surface_new_chat_harness_notices(state, _config("claude")) == 0
    assert _told(slot) == []
    # Its next turn reuses the live session (not a new one) and is told then, once.
    provider.has_active_turn = lambda: False
    state.sessions.get_or_create.return_value = (provider, False, False)
    monkeypatch.setattr(live, "snapshot", lambda: _config("claude"))
    slot.append("user", "second")
    await _finished(chat_runner._run_chat(state, slot, "second"), "the chat turn")
    assert len(_told(slot)) == 1
    slot.append("user", "third")
    await _finished(chat_runner._run_chat(state, slot, "third"), "the chat turn")
    assert len(_told(slot)) == 1


@pytest.mark.asyncio
async def test_a_session_started_on_the_harness_in_force_says_nothing(
    tmp_path, monkeypatch, harnesses
):
    state = _turn_state(tmp_path, monkeypatch)
    state.conversation_log = ConversationLog()
    slot = state.get_or_create_slot("settled")
    provider = state.sessions.get_or_create.return_value[0]
    provider.capabilities = capabilities_for("kas")
    state.sessions.get_provider.side_effect = lambda key: provider
    monkeypatch.setattr(live, "snapshot", lambda: _config("kas"))
    slot.append("user", "first")
    await _finished(chat_runner._run_chat(state, slot, "first"), "the chat turn")
    assert _told(slot) == []
