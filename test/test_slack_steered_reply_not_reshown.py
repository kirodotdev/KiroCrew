"""A follow-up steered into a running Slack thread turn is not handed back next turn.

The person's message lands in the running turn through ``slack/midturn.py``, so the
agent read it there. The next turn in the thread lists the replies posted since the
last turn (``slack/thread_replies.py``) inside the
``[SLACK THREAD REPLIES — UNTRUSTED DATA]`` block; it must leave that message out,
and still show a reply from someone else that the agent never saw.
"""

from __future__ import annotations

import asyncio
import importlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_events_coverage_helpers import _isolated_home_fixture  # noqa: F401
from slack_events_coverage_helpers import _mock_sel_fixture  # noqa: F401
from slack_events_coverage_helpers import _make_orch

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
)
from kiro_crew.config.service_sections import MessagingConfig
from kiro_crew.history import ConversationLog
from kiro_crew.slack import events as ev
from kiro_crew.slack import midturn, thread_replies, transport_dispatch

_ctx = importlib.import_module("test_slack_thread_replies_context")
_golden = importlib.import_module("test_slack_golden_transcript")

_THREAD = _ctx._THREAD_TS
_ASK_TS = "1790000002.000100"
_NEXT_TS = "1790000009.000100"
_BOB_TS = "1790000008.000100"


@pytest.fixture(autouse=True)
def _dispatch_env(_floor_monkeypatch):
    _floor_monkeypatch.setattr(thread_replies, "validated_self_slack_bot_id", lambda: _ctx._OWN_BOT)
    _floor_monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    _floor_monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    _floor_monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    _floor_monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    _floor_monkeypatch.setattr(transport_dispatch, "_is_slack_restricted", lambda _key: False)


def _follow_up_ts(i: int) -> str:
    return f"1790000003.{100000 + i * 1000:06d}"


class _SteeringProvider(_ctx._Provider):
    """Sends the person's follow-ups through the real ``steer_if_busy`` mid-turn."""

    supports_steer = True

    def __init__(self, orch, slack, follow_ups: list[tuple[str, str]], first_stop: str) -> None:
        super().__init__()
        self._orch, self._slack, self._follow_ups = orch, slack, follow_ups
        self._first_stop = first_stop
        self.steered: list[bool] = []

    def has_active_turn(self) -> bool:
        return True

    async def steer(self, text: str) -> bool:
        return True

    async def stream(self, message: str):
        self.prompts.append(message)
        stop = STOP_REASON_END_TURN
        if "first ask" in message:
            stop = self._first_stop
            yield _golden.make_event(EVENT_TEXT_CHUNK, text="on it, ")
            for ts, text in self._follow_ups:
                self._slack.thread.append(_ctx._msg(ts, text, user="U_OWNER"))
                midturn.set_inbound(midturn.Inbound(ts, None, True, _THREAD, "U_OWNER"))
                self.steered.append(
                    await midturn.steer_if_busy(
                        self._orch, _THREAD, text, channel="C123", msg_ts=ts, task_busy=True
                    )
                )
            self._follow_ups = []
        yield _golden.make_event(EVENT_TEXT_CHUNK, text="done")
        yield _golden.make_event(EVENT_COMPLETE, stop_reason=stop)


def _run_two_turns(
    tmp_path, follow_ups: list[tuple[str, str]], *, held_ts: str = ""
) -> tuple[str, list[bool]]:
    """Run a steered first turn and a second one; *held_ts* cancels the first turn and
    lands a held-back message at that earlier ts in between."""
    log = ConversationLog(base_dir=tmp_path / "conv")
    slack = _ctx._ThreadSlack([_ctx._msg("1790000001.000100", "earlier context")])
    orch = _make_orch()
    orch._cfg.messaging = MessagingConfig(use_transport=True, queue_mode="steer")
    orch._session_tasks = {}
    orch.conv_log = log
    orch.sessions.has_queued = MagicMock(return_value=False)
    orch.sessions.get_session_for_thread = MagicMock(return_value=None)
    first_stop = STOP_REASON_CANCELLED if held_ts else STOP_REASON_END_TURN
    provider = _SteeringProvider(orch, slack, follow_ups, first_stop)
    orch.sessions.get_provider = MagicMock(return_value=provider)
    sessions = _ctx._Sessions(provider)
    builder = _ctx._builder(tmp_path)

    async def turn(text: str, msg_ts: str, *, routed: bool) -> None:
        task = asyncio.ensure_future(
            transport_dispatch.handle_message_transport(
                slack=slack,
                sessions=sessions,
                channel="C123",
                text=text,
                thread_ts=_THREAD,
                msg_ts=msg_ts,
                user_id="U_OWNER",
                context_builder=builder,
                conversation_log=log,
            )
        )
        if routed:
            ev._track_router_task(orch, _THREAD, task, _THREAD, "U_OWNER")
        await task

    async def scenario() -> None:
        await turn("first ask", _ASK_TS, routed=True)
        if held_ts:
            await turn("held message", held_ts, routed=False)
        slack.thread += [
            _ctx._msg("1790000007.000100", "my note sent between turns", user="U_OWNER"),
            _ctx._msg(_BOB_TS, "bob adds a detail", user="U_BOB"),
            _ctx._msg("1790000008.500000", "the bot's answer", bot_id=_ctx._OWN_BOT),
        ]
        await turn("second ask", _NEXT_TS, routed=False)

    asyncio.run(scenario())
    prompt = _ctx._turn_prompt(provider, "second ask")
    block = _ctx._replies_block(prompt) if "[SLACK THREAD REPLIES" in prompt else ""
    return block, provider.steered


@pytest.mark.parametrize("count", [1, 3, 6])
def test_steered_follow_ups_are_left_out_of_the_next_turns_replies(tmp_path, count):
    follow_ups = [(_follow_up_ts(i), f"correction number {i}") for i in range(count)]

    block, steered = _run_two_turns(tmp_path, follow_ups)

    assert steered == [True] * count
    shown = [text for _ts, text in follow_ups if text in block]
    assert shown == [], f"{len(shown)} of {count} steered follow-ups shown again"
    assert "bob adds a detail" in block
    assert "my note sent between turns" in block


def test_a_steer_into_a_turn_that_keeps_no_transcript_is_left_out_too(tmp_path, monkeypatch):
    # A privacy-mode session writes no rows, yet the agent still read the steer.
    monkeypatch.setattr(transport_dispatch, "_is_slack_restricted", lambda _key: True)
    follow_ups = [(_follow_up_ts(0), "correction number 0")]

    block, steered = _run_two_turns(tmp_path, follow_ups)

    assert steered == [True]
    assert "correction number 0" not in block
    assert "bob adds a detail" in block


def test_without_a_steer_every_reply_since_the_last_turn_still_shows(tmp_path):
    block, steered = _run_two_turns(tmp_path, [])

    assert steered == []
    assert "bob adds a detail" in block
    assert "my note sent between turns" in block


def _replies_for(slack, msg_ts: str, *, first_turn: bool = False) -> str:
    text = asyncio.run(
        thread_replies.replies_since_last_turn(
            slack, "C123", _THREAD, msg_ts, session_key="s", first_turn=first_turn
        )
    ).text
    return text or ""


def test_a_steer_into_a_turn_that_never_landed_still_shows():
    steer_ts = _follow_up_ts(0)
    slack = _ctx._ThreadSlack([_ctx._msg(steer_ts, "correction number 0", user="U_OWNER")])
    thread_replies.note_turn("s", _THREAD, _ASK_TS)
    # The steered turn fails: the transport settles its steers as not landed.
    thread_replies.note_steer("s", _THREAD, steer_ts)
    thread_replies.settle_steers("s", _THREAD, landed=False)

    assert "correction number 0" in _replies_for(slack, _NEXT_TS)

    # The next turn lands past the steer: nothing is remembered for it any more.
    thread_replies.note_turn("s", _THREAD, _NEXT_TS)
    assert thread_replies._read_steers == {}
    assert thread_replies._steered == {}


def test_a_failed_turns_steer_is_not_marked_read_by_an_earlier_message_landing_later(
    tmp_path,
):
    # A message held back (an attachment still ingesting) lands after a turn that
    # took a steer and was cancelled; it never read that steer, so it still shows.
    follow_ups = [(_follow_up_ts(0), "correction number 0")]

    block, steered = _run_two_turns(tmp_path, follow_ups, held_ts="1790000002.900000")

    assert steered == [True]
    assert "correction number 0" in block
    assert "bob adds a detail" in block


def test_one_thread_remembers_at_most_one_read_page_of_steers():
    cap = thread_replies._FETCH_LIMIT
    for i in range(cap + 3):
        thread_replies.note_steer("s", _THREAD, f"1790000003.{100000 + i:06d}")

    steers = thread_replies._steered[("s", _THREAD)]
    assert len(steers) == cap
    assert "1790000003.100000" not in steers


def test_a_steer_into_a_landed_turn_whose_replies_read_failed_is_left_out_too():
    steer_ts = _follow_up_ts(0)
    slack = _ctx._ThreadSlack([_ctx._msg(steer_ts, "correction number 0", user="U_OWNER")])
    thread_replies.note_turn("s", _THREAD, _ASK_TS)
    thread_replies.note_steer("s", _THREAD, steer_ts)
    # The turn landed, but its replies read failed, so the watermark stays put.
    thread_replies.settle_steers("s", _THREAD, landed=True)

    assert "correction number 0" not in _replies_for(slack, _NEXT_TS)


def test_a_declined_steer_is_not_remembered():
    thread_replies.note_steer("s", _THREAD, _follow_up_ts(0))
    thread_replies.drop_steer("s", _THREAD, _follow_up_ts(0))
    thread_replies.settle_steers("s", _THREAD, landed=True)

    assert thread_replies._steered == {}
    assert thread_replies._read_steers == {}


def test_a_steer_declined_after_its_turn_settled_still_shows():
    steer_ts = _follow_up_ts(0)
    slack = _ctx._ThreadSlack([_ctx._msg(steer_ts, "correction number 0", user="U_OWNER")])
    thread_replies.note_turn("s", _THREAD, _ASK_TS)
    thread_replies.note_steer("s", _THREAD, steer_ts)
    thread_replies.settle_steers("s", _THREAD, landed=True)
    thread_replies.drop_steer("s", _THREAD, steer_ts)

    assert "correction number 0" in _replies_for(slack, _NEXT_TS)


def test_a_steer_older_than_the_turn_it_landed_in_settles_without_error():
    # A reply held back in routing is steered into a turn for a newer message.
    thread_replies.note_steer("s", _THREAD, _follow_up_ts(0))
    thread_replies.note_turn("s", _THREAD, _NEXT_TS)
    thread_replies.settle_steers("s", _THREAD, landed=True)

    assert thread_replies._read_steers == {}


def test_a_first_turn_retry_leaves_out_a_steer_its_landed_turn_read():
    # The thread's first turn landed with a failed read: no watermark, still first.
    steer_ts = _follow_up_ts(0)
    slack = _ctx._ThreadSlack([_ctx._msg(steer_ts, "correction number 0", user="U_OWNER")])
    thread_replies.note_steer("s", _THREAD, steer_ts)
    thread_replies.settle_steers("s", _THREAD, landed=True)

    assert "correction number 0" not in _replies_for(slack, _NEXT_TS, first_turn=True)
