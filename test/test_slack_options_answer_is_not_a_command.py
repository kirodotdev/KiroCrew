"""An OPTIONS answer (``interpret_commands=False``) is the agent's answer, never a command."""

from __future__ import annotations

import asyncio
import importlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tapped_option_helpers import quick_prompt_cr  # noqa: F401
from tapped_option_helpers import BODY, LABEL, recording_builder

from conftest import MockSlackClient
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY
from kiro_crew.slack import handler
from kiro_crew.slack import interactions as ix
from kiro_crew.slack.format import OPTIONS_ACTION_PREFIX
from kiro_crew.slack.handler_runtime import dispatch
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio


def _turn(text: str, *, interpret_commands: bool) -> MagicMock:
    turn = MagicMock()
    turn.text = text
    turn.interpret_commands = interpret_commands
    turn.route_pinned = False
    turn.target_slot_name = None
    turn.asker_key = None
    turn.action_context = None
    turn.context_builder = None
    turn.channel_agent = None
    turn.channel, turn.user_id = "C1", "UOWNER"
    turn.thread_ts = turn.msg_ts = turn.reply_ts = "100.000001"
    turn.session_key = "slack:100.000001"
    turn.slack = MagicMock()
    turn.slack.post_message = AsyncMock()
    turn.sessions = MagicMock()
    turn.sessions.get_session_for_thread = MagicMock(return_value=None)
    return turn


async def _dispatch(turn: MagicMock) -> tuple[bool, dict[str, AsyncMock]]:
    modifiers = AsyncMock(side_effect=lambda text, cmd, *_a: (text, cmd, False))
    bang, keyword = AsyncMock(return_value=True), AsyncMock(return_value=True)
    linked = AsyncMock(return_value=False)
    with (
        patch.object(handler, "maybe_route_linked_thread", linked),
        patch.object(handler, "expire_slack_options", AsyncMock()),
        patch.object(handler, "get_dashboard_state", lambda: None),
        patch.object(handler, "_get_default_agent", lambda: None),
        patch.object(handler, "maybe_apply_privacy_modifiers", modifiers),
        patch.object(handler, "_route_bang_command", bang),
        patch.object(handler, "maybe_handle_keyword_command", keyword),
    ):
        started = await dispatch._dispatch_before_turn(turn)
    assert linked.await_args.kwargs["interpret_commands"] is turn.interpret_commands
    return started, {"modifiers": modifiers, "bang": bang, "keyword": keyword}


@pytest.mark.parametrize(
    "label", ["!stop", "!incognito", "status", "sessions", "spawn tidy the repo"]
)
async def test_an_options_answer_starts_a_turn_with_its_label(label: str) -> None:
    turn = _turn(label, interpret_commands=False)
    started, commands = await _dispatch(turn)
    assert started is True
    assert [name for name, fn in commands.items() if fn.await_count] == []
    turn.slack.post_message.assert_not_awaited()


async def test_a_typed_message_still_runs_its_command() -> None:
    started, commands = await _dispatch(_turn("!stop", interpret_commands=True))
    assert started is False
    commands["bang"].assert_awaited_once()


def _slot(*, running: bool = False) -> MagicMock:
    slot = MagicMock()
    slot.running = running
    slot.key = "chat-9-1"
    slot.window_pending = False
    slot._has_reader = False
    return slot


async def _route_to_slot(
    text: str, run: AsyncMock, *, interpret_commands: bool, slot: MagicMock | None = None
) -> bool:
    state = MagicMock()
    state._background_tasks = set()
    with (
        patch.object(handler, "_dashboard_state", state),
        patch.object(handler, "is_allowed_user", return_value=True),
        patch("kiro_crew.dashboard.chat._run_chat", run),
        patch("kiro_crew.dashboard.session_control.containment_meta", return_value={}),
    ):
        return await handler.maybe_route_linked_thread(
            text,
            "slack:300.000001",
            "UOWNER",
            "C0CODE",
            AsyncMock(),
            "300.000001",
            target_slot=slot or _slot(),
            route_pinned=True,
            interpret_commands=interpret_commands,
        )


async def test_a_linked_thread_delivers_a_bang_label_to_its_slot() -> None:
    run = AsyncMock()
    assert await _route_to_slot("!stop", run, interpret_commands=False) is True
    assert run.call_args.args[2] == "!stop"
    typed = AsyncMock()
    assert await _route_to_slot("!stop", typed, interpret_commands=True) is False
    typed.assert_not_awaited()


@pytest.mark.parametrize("interpret_commands", [False, True])
async def test_a_linked_slot_reads_a_slash_label_as_content(interpret_commands: bool) -> None:
    """The slot runs a ``/`` command itself, so the answer carries commands-off into
    its turn when idle and onto its queued entry when busy; a typed one does not."""
    run = AsyncMock()
    assert await _route_to_slot("/clear", run, interpret_commands=interpret_commands) is True
    assert run.call_args.kwargs["_commands_off"] is (not interpret_commands)
    busy = _slot(running=True)
    await _route_to_slot("/clear", AsyncMock(), interpret_commands=interpret_commands, slot=busy)
    meta = busy.queue_append.call_args.kwargs["meta"]
    assert (COMMANDS_OFF_META_KEY in meta) is (not interpret_commands)


@pytest.mark.parametrize("interpret_commands", [False, True])
async def test_a_linked_slot_keeps_a_tapped_labels_mentions_as_text(
    interpret_commands: bool,
) -> None:
    """The slot expands ``@prompt`` and ``$skill`` itself, so an answer reaches it
    with expansions off, idle and busy, word for word; a typed message does not."""
    label = "@release-notes then $deploy"
    run = AsyncMock()
    assert await _route_to_slot(label, run, interpret_commands=interpret_commands) is True
    assert run.call_args.args[2] == label
    assert run.call_args.kwargs.get("_expansions_off", False) is (not interpret_commands)
    busy = _slot(running=True)
    await _route_to_slot(label, AsyncMock(), interpret_commands=interpret_commands, slot=busy)
    assert busy.queue_append.call_args.args[0] == label
    meta = busy.queue_append.call_args.kwargs["meta"]
    assert ("expansions_off" in meta) is (not interpret_commands)


async def test_a_linked_slot_on_another_agent_refuses_an_agent_switch_label() -> None:
    """Unpinned: a typed ``/agent <the channel's agent>`` switches the slot, but an
    answer never runs as that switch, so it is refused like any other mismatch."""

    async def routed(*, interpret_commands: bool) -> MagicMock:
        slot, slack = _slot(), MagicMock()
        slack.post_message = AsyncMock()
        state = MagicMock()
        state._background_tasks = set()
        state.get_linked_slot = MagicMock(return_value=slot)
        with (
            patch.object(handler, "_dashboard_state", state),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch.object(handler, "linked_slot_channel_mismatch", AsyncMock(return_value="crew-a")),
            patch("kiro_crew.dashboard.chat._run_chat", AsyncMock()),
            patch.object(handler, "append_and_surface") as appended,
        ):
            await handler.maybe_route_linked_thread(
                "/agent crew-a",
                "slack:300.000001",
                "UOWNER",
                "C0CODE",
                slack,
                "300.000001",
                interpret_commands=interpret_commands,
            )
        return appended

    assert (await routed(interpret_commands=False)).call_count == 0
    assert (await routed(interpret_commands=True)).call_count == 1


async def test_a_closed_owner_on_another_agent_refuses_a_bang_label() -> None:
    """Unpinned (an untokened card): the label would run as a turn on the closed
    dashboard owner's agent, so the pinned channel's agent check applies to it."""
    state = MagicMock()
    state.sessions.get_session_for_thread = MagicMock(return_value="dashboard:chat-1")

    async def refused(*, interpret_commands: bool) -> bool:
        slack = MagicMock()
        slack.post_message = AsyncMock()
        with (
            patch.object(handler, "_dashboard_state", state),
            patch.object(handler, "channel_pinned_agent", lambda _c: "crew-a"),
            patch.object(handler, "is_allowed_user", return_value=True),
            patch.object(handler, "_recorded_selection", side_effect=OSError("unreadable")),
        ):
            return await handler.closed_dashboard_owner_refused(
                "!stop",
                "slack:300.000001",
                "UOWNER",
                "C0CODE",
                slack,
                "300.000001",
                interpret_commands=interpret_commands,
            )

    assert await refused(interpret_commands=False) is True
    assert await refused(interpret_commands=True) is False


def _options_click(label: str) -> tuple[dict, dict]:
    """A single-click OPTIONS press on *label*, in thread ``t1`` (linked to no slot)."""
    button = {
        "type": "button",
        "action_id": f"{OPTIONS_ACTION_PREFIX}0",
        "text": {"type": "plain_text", "text": label},
        "value": label,
    }
    payload = {
        "user": {"id": "U1"},
        "team": {"id": "T1"},
        "message": {
            "ts": "m1",
            "thread_ts": "t1",
            "blocks": [{"type": "actions", "elements": [button]}],
        },
    }
    return payload, dict(button)


@pytest.mark.usefixtures("quick_prompt_cr")
async def test_a_tapped_option_in_an_unlinked_thread_sends_its_quick_prompt_label_as_written(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The press runs the real turn: the prompt the context build returns carries the
    label word for word, while the same text typed still loads the quick prompt."""
    handler.set_owner_id("U1")
    handler.set_allowed_users([{"slack_id": "U1"}])
    builder = recording_builder(tmp_path)
    sessions = importlib.import_module("test_thread_parent_context").FakeSessionManager()
    orch = MagicMock()
    orch.slack = MockSlackClient()
    orch.sessions, orch.ctx_builder, orch.dashboard_state = sessions, builder, None
    orch.cron_svc = orch.conv_log = orch.consolidator = None
    orch.subagent_mgr = orch.task_runner = None
    orch._handler_tasks = set()
    monkeypatch.setattr(ix, "_orch", orch)
    monkeypatch.setattr(ix, "is_allowed_user", lambda uid: True)

    payload, action = _options_click(LABEL)
    await ix._handle_options(payload, action, "C1", "m1")
    await await_until(asyncio.gather(*orch._handler_tasks), what="the tapped option's turn")
    assert builder.requests() == [LABEL]

    await handler.handle_message(
        orch.slack,
        sessions,
        "C1",
        LABEL,
        thread_ts="t2",
        msg_ts="t2.1",
        user_id="U1",
        context_builder=builder,
    )
    assert BODY in builder.built[-1]
