"""Owner actions: a late result no tab shows, and who may answer a channel's question (#58639)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard.chat_turn.queue_drain import read_tab_notices
from kiro_crew.messaging.link import driving
from kiro_crew.owner_actions import notes


@pytest.mark.parametrize("presser,answered", [(7, False), (1, True)], ids=["member", "owner"])
def test_only_the_owners_press_answers_a_telegram_owner_question(
    monkeypatch, presser, answered
) -> None:
    from kiro_crew.telegram import transport_dispatch as facade
    from kiro_crew.telegram.dispatch.callbacks import on_callback

    resolved: list[bool] = []

    class _Decider:
        @staticmethod
        def key(session_key: str, rid: str) -> str:
            return f"{session_key}:{rid}"

        @staticmethod
        def is_pending(key: str, nonce: str) -> bool:
            return True

        @staticmethod
        def resolve_global(key: str, approved: bool, *, nonce: str) -> bool:
            resolved.append(approved)
            return True

    async def permitted(channel: str) -> bool:
        return True

    async def quiet(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(facade, "TelegramApprovalDecider", _Decider)
    monkeypatch.setattr(facade, "channel_inbound_permitted", permitted)
    telegram = SimpleNamespace(allow_forum=True, allowed_forum_chat_ids=[5])
    bot = SimpleNamespace(
        client=SimpleNamespace(answer_callback=quiet, edit_message=quiet),
        _authorized=lambda user: True,
        _is_owner=lambda user: user == 1,
        _live_cfg=lambda: SimpleNamespace(telegram=telegram),
        _route_key=lambda **kw: ("r", "c"),
        _route_thread=lambda route: None,
        _callback_session_key=lambda *a: "telegram:k",
    )
    cb = SimpleNamespace(
        user_id=presser,
        chat_id=5,
        chat_type="supergroup",
        message_thread_id=3,
        message_id=9,
        callback_query_id="q",
        data="a:owner:abc:n0nce:0",
    )
    asyncio.run(on_callback(bot, cb))
    assert resolved == ([False] if answered else [])


@pytest.mark.parametrize("presser,answered", [("u2", False), ("u1", True)], ids=["member", "owner"])
def test_only_the_owners_press_answers_a_discord_owner_question(
    monkeypatch, presser, answered
) -> None:
    from kiro_crew.discord import transport_dispatch
    from kiro_crew.discord import transport_dispatch_interactions as interactions

    resolved: list[bool] = []

    class _Decider:
        @staticmethod
        def key(session_key: str, rid: str) -> str:
            return f"{session_key}:{rid}"

        @staticmethod
        def resolve_global(key: str, approved: bool, *, nonce: str) -> bool:
            resolved.append(approved)
            return True

    async def yes(*_a: Any, **_k: Any) -> bool:
        return True

    async def quiet(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(transport_dispatch, "DiscordApprovalDecider", _Decider)
    monkeypatch.setattr(transport_dispatch, "channel_outbound_permitted", yes)
    monkeypatch.setattr(transport_dispatch, "inbound_permitted", yes, raising=False)
    monkeypatch.setattr(transport_dispatch, "channel_inbound_permitted", yes, raising=False)
    bot = SimpleNamespace(
        client=SimpleNamespace(
            ack_component_interaction=quiet,
            edit_message=quiet,
            remember_dm_recipient=lambda *a: None,
        ),
        _authorized=lambda user: True,
        _is_owner=lambda user: user == "u1",
        _interaction_actionable=yes,
        _inbound_session_key=lambda *a: "discord:k",
        _allowed_threads=set(),
    )
    itx = SimpleNamespace(
        user_id=presser,
        guild_id="",
        channel_id="c1",
        message_id="m1",
        interaction_id="i1",
        interaction_token="t",
        is_autocomplete=False,
        is_command=False,
        is_message_command=False,
        custom_id="a:owner:abc:n0nce:0",
    )
    asyncio.run(interactions.on_interaction(bot, itx))
    assert resolved == ([False] if answered else [])


def _req(session_key: str) -> Any:
    return SimpleNamespace(id="r1", slot_key="", session_key=session_key)


def _no_tab() -> Any:
    return SimpleNamespace(get_slot=lambda key: None, chat_slots={})


def test_a_late_result_with_no_tab_is_read_by_the_sessions_next_turn(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state._displaying_slot", lambda state, key: None)
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda state, key: None)
    state = _no_tab()
    assert notes.leave(state, _req("telegram:dm:42"), "done late") is True
    held, settle = read_tab_notices(state, "telegram:dm:42")
    assert held == ["done late"]
    settle(False)
    assert read_tab_notices(state, "telegram:dm:42")[0] == ["done late"]
    settle(True)
    assert read_tab_notices(state, "telegram:dm:42") is None


def test_a_resumed_sessions_turn_reads_what_was_kept_for_its_channel(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state._displaying_slot", lambda state, key: None)
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda state, key: None)
    state = _no_tab()
    notes.leave(state, _req("discord:main:direct:42"), "done late")
    assert read_tab_notices(state, "dashboard:s1") is None
    with driving("dashboard:s1", "discord:main:direct:42"):
        assert read_tab_notices(state, "dashboard:s1")[0] == ["done late"]


def test_a_tab_opened_later_takes_what_was_kept(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state._displaying_slot", lambda state, key: None)
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda state, key: None)
    state = _no_tab()
    notes.queue_kept(state, {"session_key": "dashboard:s9", "text": "restarted"})
    slot = SimpleNamespace(_pending_subagent_failures=[])
    # The globals the function reads: ``chat_runner``'s once that facade is imported.
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda state, key: slot)
    assert read_tab_notices(state, "dashboard:s9")[0] == ["restarted"]
    assert slot._pending_subagent_failures == ["restarted"]


@pytest.mark.asyncio
async def test_the_dashboard_turn_of_a_reopened_chat_carries_the_kept_line(
    tmp_path, monkeypatch
) -> None:
    from test_chat_runner_startup_recall import MESSAGE, _record_embeds, _turn, _turn_state

    state, _provider = _turn_state(tmp_path, monkeypatch, registered=False)
    _record_embeds(monkeypatch)
    line = "[Owner action] done late"
    state.owner_action_held_notes = {"dashboard:notice": [line]}
    await _turn(state, "notice")
    assert state.context_builder.build_message.call_args.args[0] == f"{line}\n\n{MESSAGE}"
