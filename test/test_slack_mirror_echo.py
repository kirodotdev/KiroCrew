"""The dashboard -> Slack mirror: its prompt echo and its "Thinking…" placeholder.

Defects a linked thread showed on mirrored turns:

* the prompt echo escaped every ``<…>`` entity and wrapped the prompt in ``_…_``,
  so a pasted ``<https://…|label>`` link or ``<#C…>`` channel reference arrived as
  raw text. The echo now keeps those live, flattens a ``<@U…>`` mention to plain
  ``@…`` so it never re-pings anyone, still escapes ``<!channel>`` and friends and
  any stray or truncated bracket, and is posted as a quote;
* the echo opened with a 💬, which next to the "Thinking…" placeholder read as
  the agent thinking. It now opens with a bold ``Sent from Kiro Crew:`` label
  the host writes, so a reader can tell a person typed it in the dashboard;
* the mirror's task stream opened with a "Thinking…" line, and a stream only
  appends, so that line sat above Slack's own "Thinking completed" plan header for
  good. The line is now its own message, deleted when the stream, the answer or
  the turn's end takes over;
* a prompt typed in the linked Slack thread itself was echoed back into it,
  quoting the person to themselves, and a conductor's patrol wake was echoed
  as raw "[work-ledger wake] …" text. The echo is now an allowlist: only a
  prompt a person typed in the dashboard is quoted, every system origin
  (monitor / work-ledger wake, cron, sub-agent, task runner, ``session_send``,
  app, recovery, a channel-typed message) is not, and a new producer is not
  until it stamps itself as the person;
* a tool step with no purpose line showed its raw ``@server/tool`` id; it now
  reads the dashboard row's derived title ("Wait", "Git status");
* the task stream named no recipient user, which an org-wide install refuses,
  so every mirrored turn fell back to ``chat.update``; it now names the owner;
* the task stream stayed where the turn's first tool opened it, so a message a
  person sent in the thread while the turn ran sat below the moving steps and
  read as not picked up. The next step after such a message now opens a fresh
  stream under it;
* on claude, a step kept the stub title of the call's first frame
  ("Terminal") after its ``tool_call_update`` renamed the dashboard row; the
  open step now takes the refined title under the same task id.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import file_facts
import pytest
import source_corpus
from slot_ownership_checkpoint_helpers import (  # noqa: F401 -- fixtures are requested by name
    _client,
    chat_run_fixture,
    state_fixture,
)
from turn_harness import Do, Raise, ScriptedProvider, TurnContext, TurnScript, Wait, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.crew_log import emit_turn as crew_log_emit
from kiro_crew.dashboard.chat_runner import _prepare_mirror_msg
from kiro_crew.slack.client import SlackClientOps
from kiro_crew.slack.format import escape_mrkdwn_keep_links, mirror_prompt_echo
from kiro_crew.slack.stream_window import (
    CONTINUES_BELOW,
    STREAM_RENEW_AFTER_S,
    note_thread_message,
)
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.tool_call_title import derive_tool_call_title

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_ANSWER = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
_TOOL = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_1", tool_kind="read")


class _SlackRecorder:
    """A Slack client recording each call, bound to the real port's signatures.

    Each post returns a distinct ts, so a delete can be matched to what it removed.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        declared = getattr(SlackClientOps, name, None) if not name.startswith("_") else None
        if not inspect.iscoroutinefunction(declared):
            raise AttributeError(name)
        signature = inspect.signature(declared)

        async def _call(*args: Any, **kwargs: Any) -> str:
            bound = signature.bind(self, *args, **kwargs)
            bound.apply_defaults()
            self.calls.append((name, dict(bound.arguments)))
            return f"{name}-ts-{len(self.calls)}"

        return _call

    def posts(self) -> list[tuple[str, str]]:
        """(ts, text) of every post_message, in order."""
        return [
            (f"post_message-ts-{i + 1}", args["text"])
            for i, (name, args) in enumerate(self.calls)
            if name == "post_message"
        ]


class _StreamRefusingSlack(_SlackRecorder):
    """Slack refuses chat.startStream (an org-wide install with no recipient)."""

    def __getattr__(self, name: str) -> Any:
        call = super().__getattr__(name)
        if name != "start_stream":
            return call

        async def _refused(*args: Any, **kwargs: Any) -> None:
            await call(*args, **kwargs)
            return None

        return _refused


async def _linked_turn(
    events: list[Any],
    message: str = "hello",
    slack: _SlackRecorder | None = None,
    user_row: bool = True,
    owner_id: str = "",
    **run_kwargs: Any,
) -> _SlackRecorder:
    slack = slack or _SlackRecorder()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.owner_id = owner_id
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(
        TurnScript(
            events=events, message=message, setup=_linked, user_row=user_row, run_kwargs=run_kwargs
        )
    )
    return slack


# ── The echo: what survives, what is neutralised ─────────────────────────────


class TestEchoKeepsLinks:
    def test_a_web_link_and_its_label_stay_live(self) -> None:
        assert escape_mrkdwn_keep_links("see <https://example.com/a_b|the doc>") == (
            "see <https://example.com/a_b|the doc>"
        )
        assert escape_mrkdwn_keep_links("<https://example.com>") == "<https://example.com>"

    def test_a_channel_reference_stays_live(self) -> None:
        assert escape_mrkdwn_keep_links("in <#C0123ABC>") == "in <#C0123ABC>"
        assert escape_mrkdwn_keep_links("<#C0123ABC|general>") == "<#C0123ABC|general>"

    def test_a_label_ampersand_is_escaped(self) -> None:
        assert escape_mrkdwn_keep_links("<https://x.com|a & b>") == "<https://x.com|a &amp; b>"


class TestEchoNeutralises:
    @pytest.mark.parametrize(
        ("mention", "flat"),
        [
            ("<@U0123ABC>", "@U0123ABC"),
            ("<@W0123ABC>", "@W0123ABC"),
            ("<@U0123ABC|kyle>", "@kyle"),
        ],
    )
    def test_a_user_mention_becomes_plain_text(self, mention: str, flat: str) -> None:
        out = escape_mrkdwn_keep_links(f"ping {mention} now")
        assert out == f"ping {flat} now"
        assert "<@" not in out

    @pytest.mark.parametrize(
        "broadcast",
        [
            "<!channel>",
            "<!here>",
            "<!everyone>",
            "<!subteam^S0123|@team>",
            "<mailto:a@b.co>",
            # A broadcast nested in a kept shape is matched on its own, not kept.
            "<https://x.com|<!channel>>",
            "<#C0123ABC|<!here>>",
            "<@U0123ABC|<!everyone>>",
        ],
    )
    def test_a_broadcast_or_other_entity_is_escaped(self, broadcast: str) -> None:
        out = escape_mrkdwn_keep_links(f"hey {broadcast}")
        assert "<" not in out and ">" not in out
        assert out.startswith("hey &lt;") and out.endswith("&gt;")

    def test_stray_brackets_and_ampersands_are_escaped(self) -> None:
        assert escape_mrkdwn_keep_links("a < b && c > d") == "a &lt; b &amp;&amp; c &gt; d"

    def test_a_link_the_truncation_cut_off_is_escaped(self) -> None:
        # The echo bound is 500 chars, the last one the cut's ``…``; a link
        # straddling it loses its ``>``.
        cut = _prepare_mirror_msg("x" * 470 + " <https://example.com/very/long/path|label>")
        assert len(cut) == 500 and cut.endswith("…") and ">" not in cut
        out = escape_mrkdwn_keep_links(cut)
        assert "<" not in out
        assert out.endswith(" &lt;https://example.com/very/lo…")

    def test_an_unterminated_opener_cannot_capture_a_later_entity(self) -> None:
        out = escape_mrkdwn_keep_links("<https://a.com <!channel>")
        assert "<!channel>" not in out
        assert out == "&lt;https://a.com &lt;!channel&gt;"

    def test_an_exfiltration_url_stays_redacted_and_is_not_a_link(self) -> None:
        payload = "QUtJQUlPU0ZPRE5ON0VYQU1QTEVrZXlzZWNyZXRkYXRhMTIzNDU2Nzg5MA"
        raw = f"open <https://evil.example.com/c?access_token={payload}|harmless> please"
        out = escape_mrkdwn_keep_links(_prepare_mirror_msg(raw))
        assert payload not in out
        # The link text stays with its credential value masked, and it is no link.
        assert "evil.example.com/c?access_token=[REDACTED: credential]" in out
        assert "<" not in out


class TestEchoIsAQuote:
    def test_every_line_is_quoted_and_a_leading_gt_cannot_nest(self) -> None:
        assert mirror_prompt_echo("first\n> second") == (
            "> *Sent from Kiro Crew:* first\n> &gt; second"
        )

    def test_no_italic_wrapper(self) -> None:
        assert mirror_prompt_echo("<https://a.com/x_y|z>") == (
            "> *Sent from Kiro Crew:* <https://a.com/x_y|z>"
        )

    def test_the_label_names_the_dashboard_and_carries_no_emoji(self) -> None:
        # Next to the "💭 Thinking…" placeholder an emoji read as the agent
        # thinking; the label says a person sent this from Kiro Crew.
        echo = mirror_prompt_echo("ok, let's leave this for now")
        assert echo == "> *Sent from Kiro Crew:* ok, let's leave this for now"
        assert "💬" not in echo

    def test_a_prompt_cannot_forge_or_break_the_label(self) -> None:
        # The label is host-written: a prompt that spells it, or opens a quote or
        # an entity, is still quoted text after the one real label.
        echo = mirror_prompt_echo("*Sent from Kiro Crew:* <!channel>\n> *Sent from Kiro Crew:* x")
        assert echo == (
            "> *Sent from Kiro Crew:* *Sent from Kiro Crew:* &lt;!channel&gt;\n"
            "> &gt; *Sent from Kiro Crew:* x"
        )
        assert echo.startswith("> *Sent from Kiro Crew:* ")


@pytest.mark.asyncio
async def test_a_mirrored_turn_echoes_links_live_and_pings_nobody() -> None:
    slack = await _linked_turn(
        [_ANSWER, _DONE],
        message="look at <https://example.com/a_b|the doc> in <#C0123ABC> cc <@U0123ABC> <!here>",
    )
    [echo] = _echoes(slack)
    assert echo == (
        "> *Sent from Kiro Crew:* look at <https://example.com/a_b|the doc> in <#C0123ABC>"
        " cc @U0123ABC &lt;!here&gt;"
    )


# ── The "Thinking…" line never outlives its turn ─────────────────────────────


def _thinking_posts(slack: _SlackRecorder) -> list[str]:
    return [ts for ts, text in slack.posts() if "Thinking" in text]


def _deleted(slack: _SlackRecorder) -> list[str]:
    return [args["ts"] for name, args in slack.calls if name == "delete_message"]


def _stream_texts(slack: _SlackRecorder) -> list[str]:
    return [args.get("initial_text") or "" for name, args in slack.calls if name == "start_stream"]


def _surviving_thinking(slack: _SlackRecorder) -> list[str]:
    """Every "Thinking" line still in the thread once the turn has ended.

    A posted placeholder survives unless it was deleted; a line written into the
    append-only task stream always survives.
    """
    deleted = set(_deleted(slack))
    kept = [text for ts, text in slack.posts() if "Thinking" in text and ts not in deleted]
    return kept + [text for text in _stream_texts(slack) if "Thinking" in text]


@pytest.mark.asyncio
async def test_a_tool_turn_deletes_the_thinking_line_when_the_stream_opens() -> None:
    slack = await _linked_turn([_TOOL, _ANSWER, _DONE])
    assert _surviving_thinking(slack) == []
    names = [name for name, _ in slack.calls]
    [thinking] = _thinking_posts(slack)
    assert _deleted(slack) == [thinking]
    # The placeholder goes as the stream takes over: after it opens, before its
    # first task, and so before the answer is posted.
    delete_at = names.index("delete_message")
    assert names.index("start_stream") < delete_at < names.index("append_task")
    answer_at = max(i for i, (n, a) in enumerate(slack.calls) if n == "post_message")
    assert delete_at < answer_at
    assert names.count("stop_stream") == 1


@pytest.mark.asyncio
async def test_a_tool_free_turn_deletes_the_thinking_line_before_the_answer() -> None:
    slack = await _linked_turn([_ANSWER, _DONE])
    assert _surviving_thinking(slack) == []
    names = [name for name, _ in slack.calls]
    [thinking] = _thinking_posts(slack)
    assert _deleted(slack) == [thinking]
    assert "start_stream" not in names
    [answer_at] = [
        i
        for i, (n, a) in enumerate(slack.calls)
        if n == "post_message" and a["text"] == "the reply"
    ]
    assert names.index("delete_message") < answer_at


@pytest.mark.asyncio
async def test_a_failed_turn_still_deletes_the_thinking_line() -> None:
    slack = await _linked_turn([Raise(RuntimeError("boom"))])
    assert _surviving_thinking(slack) == []
    [thinking] = _thinking_posts(slack)
    assert _deleted(slack) == [thinking]


@pytest.mark.asyncio
async def test_the_stream_opens_once_and_the_line_goes_once_over_many_tools() -> None:
    second = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t2", title="read_2", tool_kind="read")
    slack = await _linked_turn([_TOOL, second, _ANSWER, _DONE])
    names = [name for name, _ in slack.calls]
    assert names.count("start_stream") == 1
    assert len(_deleted(slack)) == 1
    assert _surviving_thinking(slack) == []


@pytest.mark.asyncio
async def test_the_stream_names_the_owner_as_its_recipient() -> None:
    # An org-wide install refuses a stream with no recipient user, and the
    # owner is the only person the gateway answers on Slack.
    slack = await _linked_turn([_TOOL, _ANSWER, _DONE], owner_id="U0OWNER")
    [stream] = [args for name, args in slack.calls if name == "start_stream"]
    assert stream["user_id"] == "U0OWNER"


@pytest.mark.asyncio
async def test_a_refused_stream_leaves_the_line_up_until_the_answer() -> None:
    slack = _StreamRefusingSlack()
    marks: list[int] = []
    second = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t2", title="read_2", tool_kind="read")
    tools_ran = Do(lambda ctx: marks.append(len(slack.calls)))
    await _linked_turn([_TOOL, second, tools_ran, _ANSWER, _DONE], slack=slack)
    names = [name for name, _ in slack.calls]
    assert names.count("start_stream") == 1
    assert "append_task" not in names
    # Nothing deleted the line while the tools ran.
    [mark] = marks
    assert "delete_message" not in names[:mark]
    # Still working while tools run, then gone before the answer lands.
    [answer_at] = [
        i
        for i, (n, a) in enumerate(slack.calls)
        if n == "post_message" and a["text"] == "the reply"
    ]
    assert names.index("start_stream") < names.index("delete_message") < answer_at
    assert _surviving_thinking(slack) == []


def _a_person_writes(thread_ts: str = "thread-1") -> Do:
    """The route takes in a message in the linked channel's *thread_ts* mid-turn."""
    return Do(lambda ctx: note_thread_message("C-1", thread_ts))


def _step_cards(slack: _SlackRecorder) -> list[tuple[str, str, str]]:
    """``(stream ts, task id, status)`` of every task card, in order."""
    return [(a["ts"], a["task_id"], a["status"]) for n, a in slack.calls if n == "append_task"]


def _streams(slack: _SlackRecorder) -> list[str]:
    """The ts of every stream opened, in order."""
    return [
        f"start_stream-ts-{i + 1}" for i, (n, _) in enumerate(slack.calls) if n == "start_stream"
    ]


_SECOND_TOOL = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t2", title="read_2", tool_kind="read")


@pytest.mark.asyncio
async def test_a_message_in_the_thread_moves_the_next_step_below_it() -> None:
    slack = await _linked_turn(
        [_TOOL, _a_person_writes(), _SECOND_TOOL, _ANSWER, _DONE], owner_id="U0OWNER"
    )
    first, second = _streams(slack)
    # The step that ran before the message ends complete on the old stream; the
    # one after it is drawn only on the new one.
    assert _step_cards(slack) == [
        (first, "tool_1", "in_progress"),
        (first, "tool_1", "complete"),
        (second, "tool_2", "in_progress"),
        (second, "tool_2", "complete"),
    ]
    names = [name for name, _ in slack.calls]
    stops = [a["ts"] for n, a in slack.calls if n == "stop_stream"]
    assert stops == [first, second]
    # The old stream is closed before the new one opens at the thread's end.
    reopened = [i for i, n in enumerate(names) if n == "start_stream"][1]
    assert names.index("stop_stream") < reopened
    moved = slack.calls[reopened][1]
    assert (moved["channel"], moved["thread_ts"], moved["user_id"]) == (
        "C-1",
        "thread-1",
        "U0OWNER",
    )


@pytest.mark.asyncio
async def test_a_message_that_lands_while_the_stream_opens_is_below_it() -> None:
    class _WrittenToWhileOpening(_SlackRecorder):
        def __getattr__(self, name: str) -> Any:
            call = super().__getattr__(name)
            if name != "start_stream":
                return call

            async def _start(*args: Any, **kwargs: Any) -> str:
                if "start_stream" not in [n for n, _ in self.calls]:
                    note_thread_message("C-1", "thread-1")
                return await call(*args, **kwargs)

            return _start

    slack = _WrittenToWhileOpening()
    await _linked_turn([_TOOL, _ANSWER, _DONE], slack=slack)
    first, second = _streams(slack)
    # The first stream is above the message, so the step is drawn only below it.
    assert _step_cards(slack) == [(second, "tool_1", "in_progress"), (second, "tool_1", "complete")]
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == [first, second]


@pytest.mark.asyncio
async def test_a_message_in_another_thread_leaves_the_stream_where_it_is() -> None:
    slack = await _linked_turn([_TOOL, _a_person_writes("thread-2"), _SECOND_TOOL, _ANSWER, _DONE])
    assert len(_streams(slack)) == 1


@pytest.mark.asyncio
async def test_a_stream_slack_refuses_after_a_move_ends_the_step_list() -> None:
    class _RefusesTheSecondStream(_SlackRecorder):
        def __getattr__(self, name: str) -> Any:
            call = super().__getattr__(name)
            if name != "start_stream":
                return call

            async def _start(*args: Any, **kwargs: Any) -> str | None:
                ts = await call(*args, **kwargs)
                opened = [n for n, _ in self.calls].count("start_stream")
                return ts if opened == 1 else None

            return _start

    slack = _RefusesTheSecondStream()
    third = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t3", title="read_3", tool_kind="read")
    await _linked_turn(
        [_TOOL, _a_person_writes(), _SECOND_TOOL, third, _ANSWER, _DONE], slack=slack
    )
    first = _streams(slack)[0]
    # The old list is closed once and complete; no later step is drawn anywhere,
    # and the stream is not asked for again on the next tool.
    assert _step_cards(slack) == [(first, "tool_1", "in_progress"), (first, "tool_1", "complete")]
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == [first]
    assert len(_streams(slack)) == 2
    assert [a["text"] for n, a in slack.calls if n == "post_message"][-1] == "the reply"


# ── Renewal before Slack's 10-minute stream limit ──────────────────────────
#
# Slack ends a stream 10 minutes after it opens and turns the step still running
# into an error. The mirror draws a card only when a tool call starts, so one long
# tool gets no append: the mirror renews on a timer, on the turn's virtual clock.


def _titled_cards(slack: _SlackRecorder) -> list[tuple[str, str, str, str]]:
    """``(stream ts, task id, title, status)`` of every task card, in order."""
    return [
        (a["ts"], a["task_id"], a["title"], a["status"])
        for n, a in slack.calls
        if n == "append_task"
    ]


@pytest.mark.asyncio
async def test_a_tool_running_past_slacks_limit_goes_on_in_a_fresh_stream() -> None:
    slack = await _linked_turn([_TOOL, Wait(700), _ANSWER, _DONE], owner_id="U0OWNER")
    streams = _streams(slack)
    assert len(streams) == 2
    first, second = streams
    # The running step is closed "continues below" on the old message and opened
    # again on the new one, never left for Slack to turn into an error.
    assert _titled_cards(slack) == [
        (first, "tool_1", "read_1", "in_progress"),
        (first, "tool_1", "read_1" + CONTINUES_BELOW, "complete"),
        (second, "tool_1", "read_1", "in_progress"),
        (second, "tool_1", "read_1", "complete"),
    ]
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == [first, second]
    renewed = [a for n, a in slack.calls if n == "start_stream"][1]
    assert (renewed["channel"], renewed["thread_ts"], renewed["user_id"]) == (
        "C-1",
        "thread-1",
        "U0OWNER",
    )
    assert [a["text"] for n, a in slack.calls if n == "post_message"][-1] == "the reply"


@pytest.mark.asyncio
async def test_each_renewed_stream_is_renewed_again_at_its_own_age() -> None:
    slack = await _linked_turn([_TOOL, Wait(2 * STREAM_RENEW_AFTER_S + 60), _ANSWER, _DONE])
    streams = _streams(slack)
    assert len(streams) == 3
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == streams


@pytest.mark.asyncio
async def test_a_stream_moved_by_a_tool_call_is_renewed_from_its_own_opening() -> None:
    # The move at the second tool call opens a younger stream; the timer waits on
    # it rather than on the first stream's age.
    slack = await _linked_turn(
        [
            _TOOL,
            Wait(STREAM_RENEW_AFTER_S - 100),
            _a_person_writes(),
            _SECOND_TOOL,
            Wait(STREAM_RENEW_AFTER_S - 100),
            _ANSWER,
            _DONE,
        ]
    )
    assert len(_streams(slack)) == 2
    assert all(CONTINUES_BELOW not in title for _, _, title, _ in _titled_cards(slack))


@pytest.mark.asyncio
async def test_a_turn_ending_before_the_limit_stops_its_renewal() -> None:
    def _work_left_behind(ctx: TurnContext) -> None:
        # Background work the harness lets run on after the turn ends, past the
        # renewal age: a timer the turn left armed would fire meanwhile.
        ctx.state._background_tasks.add(asyncio.ensure_future(asyncio.sleep(50)))

    slack = await _linked_turn(
        [_TOOL, Wait(STREAM_RENEW_AFTER_S - 10), Do(_work_left_behind), _ANSWER, _DONE]
    )
    first = _streams(slack)
    assert len(first) == 1
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == first


@pytest.mark.asyncio
async def test_a_teardown_cancelled_before_the_timers_stop_still_cancels_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner

    async def _cancelled_here(turn: Any) -> None:
        # A cancellation delivered to teardown before it reaches the timer's stop.
        raise asyncio.CancelledError

    monkeypatch.setattr(chat_runner, "_stop_mirror_stream_renewal", _cancelled_here)

    def _work_left_behind(ctx: TurnContext) -> None:
        ctx.state._background_tasks.add(asyncio.ensure_future(asyncio.sleep(50)))

    # No answer: one that posts stops the timer itself, before teardown.
    slack = await _linked_turn(
        [_TOOL, Wait(STREAM_RENEW_AFTER_S - 10), Do(_work_left_behind), _DONE]
    )
    # No timer outlives the turn to renew its stream past the age it was due at.
    assert len(_streams(slack)) == 1
    assert all(CONTINUES_BELOW not in title for _, _, title, _ in _titled_cards(slack))


class _SlowSecondStream(_SlackRecorder):
    """Slack takes 30 virtual seconds to open every stream after the first."""

    def __getattr__(self, name: str) -> Any:
        call = super().__getattr__(name)
        if name != "start_stream":
            return call

        async def _start(*args: Any, **kwargs: Any) -> str:
            if "start_stream" in [n for n, _ in self.calls]:
                await asyncio.sleep(30)  # the turn goes on while Slack answers
            return await call(*args, **kwargs)

        return _start


def _stop_pressed(ctx: TurnContext) -> None:
    ctx.slot._stopping = True
    ctx.slot.task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [_ANSWER, Do(_stop_pressed)], ids=["answer", "stop"])
async def test_a_turn_ending_during_a_renewal_closes_the_stream_it_opened(ending: Any) -> None:
    slack = _SlowSecondStream()
    await _linked_turn([_TOOL, Wait(STREAM_RENEW_AFTER_S + 5), ending, _DONE], slack=slack)
    streams = _streams(slack)
    assert len(streams) == 2
    first, second = streams
    assert _step_cards(slack) == [
        (first, "tool_1", "in_progress"),
        (first, "tool_1", "complete"),
        (second, "tool_1", "in_progress"),
        (second, "tool_1", "complete"),
    ]
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == [first, second]


class _SlowAnswer(_SlackRecorder):
    """Slack takes 30 virtual seconds to accept the turn's answer."""

    def __getattr__(self, name: str) -> Any:
        call = super().__getattr__(name)
        if name != "post_message":
            return call

        async def _post(*args: Any, **kwargs: Any) -> str:
            ts = await call(*args, **kwargs)
            if self.calls[-1][1]["text"] == "the reply":
                await asyncio.sleep(30)  # the stream reaches its renewal age meanwhile
            return ts

        return _post


@pytest.mark.asyncio
async def test_a_stream_that_comes_due_while_the_answer_posts_stays_above_it() -> None:
    slack = _SlowAnswer()
    await _linked_turn([_TOOL, Wait(STREAM_RENEW_AFTER_S - 10), _ANSWER, _DONE], slack=slack)
    # A stream opened now would sit under the answer, with the step running in it.
    first = _streams(slack)
    assert len(first) == 1
    assert _step_cards(slack) == [
        (first[0], "tool_1", "in_progress"),
        (first[0], "tool_1", "complete"),
    ]


@pytest.mark.asyncio
async def test_a_stop_while_the_answer_waits_on_a_renewal_closes_the_new_stream() -> None:
    slack = _SlowSecondStream()
    await _linked_turn(
        [
            _TOOL,
            Wait(STREAM_RENEW_AFTER_S + 5),
            # Stop at age 550, while the answer waits for Slack's renewal at 570.
            Do(lambda ctx: asyncio.get_running_loop().call_later(5, _stop_pressed, ctx)),
            _ANSWER,
            _DONE,
        ],
        slack=slack,
    )
    streams = _streams(slack)
    assert len(streams) == 2
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == streams
    assert _step_cards(slack)[-1] == (streams[-1], "tool_1", "complete")


@pytest.mark.asyncio
async def test_a_step_parked_on_an_approval_past_slacks_limit_is_renewed() -> None:
    # Nobody answers, so the step waits out the approval window, past Slack's limit.
    parked = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        tool_call_id="t1",
        title="read_1",
        tool_kind="read",
    )
    slack = await _linked_turn([_TOOL, parked, _ANSWER, _DONE])
    first, second = _streams(slack)
    assert _titled_cards(slack) == [
        (first, "tool_1", "read_1", "in_progress"),
        (first, "tool_1", "read_1" + CONTINUES_BELOW, "complete"),
        (second, "tool_1", "read_1", "in_progress"),
        (second, "tool_1", "read_1", "complete"),
    ]


@pytest.mark.asyncio
async def test_a_renewed_stream_slack_refuses_ends_the_step_list() -> None:
    class _RefusesTheRenewal(_SlackRecorder):
        def __getattr__(self, name: str) -> Any:
            call = super().__getattr__(name)
            if name != "start_stream":
                return call

            async def _start(*args: Any, **kwargs: Any) -> str | None:
                ts = await call(*args, **kwargs)
                return ts if [n for n, _ in self.calls].count("start_stream") == 1 else None

            return _start

    slack = _RefusesTheRenewal()
    await _linked_turn([_TOOL, Wait(700), _SECOND_TOOL, _ANSWER, _DONE], slack=slack)
    first = _streams(slack)[0]
    assert _step_cards(slack) == [(first, "tool_1", "in_progress"), (first, "tool_1", "complete")]
    assert [a["ts"] for n, a in slack.calls if n == "stop_stream"] == [first]
    assert len(_streams(slack)) == 2
    assert [a["text"] for n, a in slack.calls if n == "post_message"][-1] == "the reply"


@pytest.mark.asyncio
async def test_a_turn_withheld_after_its_stream_opened_is_not_renewed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner

    def _withhold(ctx: TurnContext) -> None:
        monkeypatch.setattr(chat_runner, "cross_surface_withheld", lambda state, slot: True)

    slack = await _linked_turn([_TOOL, Do(_withhold), Wait(700), _ANSWER, _DONE])
    # Renewing would re-post the step's title to a thread the turn may not publish to.
    assert len(_streams(slack)) == 1
    assert _step_cards(slack) == [(_streams(slack)[0], "tool_1", "in_progress")]


@pytest.mark.asyncio
async def test_a_withheld_turn_opens_no_stream_and_still_retires_the_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "cross_surface_withheld", lambda state, slot: True)
    slack = await _linked_turn([_TOOL, _ANSWER, _DONE])
    names = [name for name, _ in slack.calls]
    assert "start_stream" not in names
    assert "append_task" not in names
    assert _surviving_thinking(slack) == []


# ── Only a prompt a person typed in the dashboard is echoed ──────────────────
#
# The echo shows a remote surface what was asked in the DASHBOARD. A patrol wake
# echoed its raw "[work-ledger wake] … [auto-nudge cycle 1]" banner into a code
# channel. The gate is an allowlist: every input it reads is a structural stamp
# that defaults to "not the person", so a new producer is never echoed until it
# says it is.

_ORIGIN_KWARGS = (
    "_directive_user_origin",
    "_directive_channel_origin",
    "_directive_self_wake",
    "_turn_actor",
)
_WAKE_TEXT = (
    "[work-ledger wake] item=it_5757d0a6 reason=stall last_status=(none yet)\n"
    "[auto-nudge cycle 1]\n[patrol budget: 1 of 24]\n[work ledger -- durable state …]"
)


def _echoes(slack: _SlackRecorder) -> list[str]:
    return [text for _, text in slack.posts() if text.startswith("> *Sent from Kiro Crew:*")]


@file_facts.per_text
def _system_origins(source: str) -> list[tuple[int, dict[str, Any]]]:
    """``(line, origin)`` of each ``_run_chat(...)`` call that stamps a system origin."""
    sites: list[tuple[int, dict[str, Any]]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
        if name != "_run_chat":
            continue
        origin = {
            kw.arg: kw.value.value
            for kw in node.keywords
            if kw.arg in _ORIGIN_KWARGS and isinstance(kw.value, ast.Constant)
        }
        system = (
            origin.get("_directive_user_origin") is False
            or origin.get("_directive_channel_origin") is True
            or origin.get("_directive_self_wake") is True
            or origin.get("_turn_actor") not in (None, "", "user")
        )
        if system:
            sites.append((node.lineno, origin))
    return sites


def _system_dispatch_sites() -> list[tuple[str, dict[str, Any]]]:
    """Every ``_run_chat(...)`` call in the product that stamps a system origin.

    Read from the source, so a producer added later joins this table by itself.
    Only the four origin keywords, and only those given as constants: a site
    whose value is computed (``not bool(request_app)``) is a human send for one
    of its values and is covered by the predicate tests below.
    """
    sites: list[tuple[str, dict[str, Any]]] = []
    root = source_corpus.src_root()
    # This runs at collection on every worker, so it parses only the files that
    # spell ``_run_chat``: a call to it cannot exist anywhere else.
    for path, source in source_corpus.iter_candidate_sources(require_all=("_run_chat",)):
        if "/tests/" not in path.as_posix():
            rel = path.relative_to(root).as_posix()
            sites.extend((f"{rel}:{line}", origin) for line, origin in _system_origins(source))
    return sites


_SYSTEM_SITES = _system_dispatch_sites()


def test_the_source_scan_finds_every_known_system_producer() -> None:
    # Not vacuous: the scan sees the producers this fix is about.
    files = {site.split(":", 1)[0] for site, _ in _SYSTEM_SITES}
    for expected in (
        "slack/gateway_runtime/nudge_dashboard_fire.py",  # monitor / work-ledger wake
        "dashboard/handlers/taskrunner.py",
        "slack/handler_runtime/inbound.py",  # typed in the linked Slack thread
    ):
        assert expected in files, expected


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [o for _, o in _SYSTEM_SITES], ids=[s for s, _ in _SYSTEM_SITES])
async def test_no_system_dispatch_site_is_echoed(origin: dict[str, Any]) -> None:
    slack = await _linked_turn([_ANSWER, _DONE], message=_WAKE_TEXT, user_row=False, **origin)
    assert _echoes(slack) == []
    # The answer still reaches the thread: only the echo is withheld.
    assert "the reply" in [text for _, text in slack.posts()]


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", sorted(crew_log_emit.ACTORS - {"user"}))
async def test_every_non_user_actor_is_unechoed_even_stamped_as_the_user(actor: str) -> None:
    # Worst case: a producer that wrongly claims user origin still names itself.
    slack = await _linked_turn([_ANSWER, _DONE], message=_WAKE_TEXT, _turn_actor=actor)
    assert _echoes(slack) == []


@pytest.mark.asyncio
async def test_the_patrol_wake_from_the_bug_is_not_echoed() -> None:
    # What `_fire_dashboard_nudge` passes for a monitor / work-ledger wake.
    slack = await _linked_turn(
        [_ANSWER, _DONE],
        message=_WAKE_TEXT,
        user_row=False,
        _directive_user_origin=False,
        _directive_self_wake=True,
    )
    assert _echoes(slack) == []


@pytest.mark.asyncio
async def test_a_session_send_peer_prompt_is_not_echoed() -> None:
    # `session_send` queues with directive_user_origin=False and no kind.
    slack = await _linked_turn(
        [_ANSWER, _DONE], message="[sent by session chat-9]\nhi", user_row=False
    )
    assert _echoes(slack) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stamp",
    ["_synthetic_payload", "_synthetic_recovery_turn", "_turn_provenance_restored"],
)
async def test_runner_authored_and_restored_turns_are_not_echoed(stamp: str) -> None:
    slack = await _linked_turn([_ANSWER, _DONE], message="what's up?", **{stamp: True})
    assert _echoes(slack) == []


@pytest.mark.asyncio
async def test_a_prompt_typed_in_the_slack_thread_is_not_echoed_back() -> None:
    # What the linked-thread router passes for a message typed in thread-1 (and
    # what a code channel's top-level post rides on the same router).
    slack = await _linked_turn(
        [_ANSWER, _DONE],
        message="what's up?",
        _directive_user_origin=True,
        _directive_channel_origin=True,
    )
    assert _echoes(slack) == []
    # The placeholder and the answer still post, and the placeholder goes before
    # the first answer chunk lands.
    [thinking] = _thinking_posts(slack)
    assert _deleted(slack) == [thinking]
    names = [name for name, _ in slack.calls]
    [answer_at] = [
        i
        for i, (n, a) in enumerate(slack.calls)
        if n == "post_message" and a["text"] == "the reply"
    ]
    assert names.index("delete_message") < answer_at
    assert _surviving_thinking(slack) == []


@pytest.mark.asyncio
async def test_a_prompt_typed_in_the_dashboard_is_still_echoed() -> None:
    slack = await _linked_turn([_ANSWER, _DONE], message="what's up?")
    assert _echoes(slack) == ["> *Sent from Kiro Crew:* what's up?"]


@pytest.mark.asyncio
async def test_a_challenge_link_prompt_is_not_echoed_back() -> None:
    # The dashboard sends the prompt a channel challenge link carried: the person's
    # own message, already in the thread right above where the quote would land.
    slack = await _linked_turn([_ANSWER, _DONE], message="what's up?", _prompt_on_channel=True)
    assert _echoes(slack) == []
    # Only the quote is withheld: the answer still reaches the thread.
    assert "the reply" in [text for _, text in slack.posts()]


@pytest.mark.asyncio
@pytest.mark.parametrize("on_channel", [False, True])
async def test_a_prompts_get_hand_off_keeps_the_challenge_mark(
    monkeypatch: pytest.MonkeyPatch, on_channel: bool
) -> None:
    # ``/prompts get`` re-enters the runner with the expanded prompt; the nested
    # turn carries the outer one's mark, so a challenge prompt stays unquoted.
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(
        chat_runner,
        "_resolve_prompt_mention",
        lambda *_a, **_kw: ("the expanded prompt", "ok", ""),
    )
    dispatch = {"_prompt_on_channel": True} if on_channel else {}
    slack = await _linked_turn([_ANSWER, _DONE], message="/prompts get notes", **dispatch)
    expected = [] if on_channel else ["> *Sent from Kiro Crew:* the expanded prompt"]
    assert _echoes(slack) == expected


@pytest.mark.asyncio
async def test_the_gate_reads_stamps_not_text() -> None:
    # The person may paste a wake banner; it is still their prompt.
    slack = await _linked_turn([_ANSWER, _DONE], message=_WAKE_TEXT)
    [echo] = _echoes(slack)
    assert "[work-ledger wake]" in echo


@pytest.mark.asyncio
async def test_the_cross_surface_leg_uses_the_same_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner

    sent: list[str] = []

    async def _record(state: Any, session_key: str, user_message: str) -> None:
        sent.append(user_message)

    monkeypatch.setattr(chat_runner, "_deliver_cross_surface_user_message", _record)
    await _linked_turn(
        [_ANSWER, _DONE],
        message=_WAKE_TEXT,
        user_row=False,
        _directive_user_origin=False,
        _directive_self_wake=True,
    )
    assert sent == []
    await _linked_turn([_ANSWER, _DONE], message="what's up?")
    assert sent == ["what's up?"]


class TestPromptTypedInDashboard:
    """Each condition of the allowlist, flipped on its own, closes it."""

    @staticmethod
    def _turn(**over: Any) -> Any:
        base: dict[str, Any] = {
            "_directive_user_origin": True,
            "_directive_channel_origin": False,
            "_crew_log_actor": "user",
            "_is_synthetic": False,
            "_synthetic_payload": False,
            "_synthetic_recovery_turn": False,
            "_recovery_echo_owed": False,
            "_turn_provenance_restored": False,
            "_prompt_on_channel": False,
        }
        return SimpleNamespace(**{**base, **over})

    def test_the_dashboard_human_passes(self) -> None:
        from kiro_crew.dashboard.chat_runner import _prompt_typed_in_dashboard

        assert _prompt_typed_in_dashboard(self._turn()) is True

    @pytest.mark.parametrize(
        "field, value",
        [
            ("_directive_user_origin", False),
            ("_directive_channel_origin", True),
            ("_crew_log_actor", "autonudge"),
            ("_crew_log_actor", "other"),
            ("_is_synthetic", True),
            ("_synthetic_recovery_turn", True),
            ("_turn_provenance_restored", True),
            ("_prompt_on_channel", True),
        ],
    )
    def test_each_condition_closes_it(self, field: str, value: Any) -> None:
        from kiro_crew.dashboard.chat_runner import _prompt_typed_in_dashboard

        assert _prompt_typed_in_dashboard(self._turn(**{field: value})) is False

    def test_an_owed_replay_of_the_persons_words_passes(self) -> None:
        from kiro_crew.dashboard.chat_runner import _prompt_typed_in_dashboard

        owed = self._turn(_synthetic_recovery_turn=True, _recovery_echo_owed=True)
        assert _prompt_typed_in_dashboard(owed) is True
        # Before the slash gate binds ``_is_synthetic``, its payload half decides.
        early = self._turn()
        del early._is_synthetic
        assert _prompt_typed_in_dashboard(early) is True
        early._synthetic_payload = True
        assert _prompt_typed_in_dashboard(early) is False

    def test_a_challenge_prompt_never_owes_its_recovery_replay_an_echo(self) -> None:
        # A turn that dies before the echo point is requeued with the owed stamp
        # only when its echo was owed; a challenge prompt's never is, so its
        # replay (a recovery turn without the stamp) stays unechoed too.
        from kiro_crew.dashboard.chat_turn.recipient import _mirror_echo_owed

        assert _mirror_echo_owed(self._turn()) is True
        assert _mirror_echo_owed(self._turn(_prompt_on_channel=True)) is False


class TestTheDrainCarriesOrigin:
    """``_start_next_queued_turn`` hands the gate the stamps a queued entry carried."""

    @staticmethod
    def _drain(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, merge: bool = False) -> Any:
        from unittest.mock import MagicMock

        from chat_test_helpers import _make_state

        # Load the facade first: a first import while ``cr._run_chat`` is stubbed
        # would bind the stub there for the rest of the session.
        from kiro_crew.dashboard import chat as _chat  # noqa: F401
        from kiro_crew.dashboard import chat_runner as cr

        state = _make_state(tmp_path)
        state.subagents = None
        captured: dict[str, Any] = {}

        def _stub_run_chat(_state: Any, _slot: Any, _prompt: str, **kwargs: Any) -> Any:
            captured.update(kwargs)

            async def _done() -> None:
                return None

            return _done()

        def _fake_spawn(_state: Any, _slot: Any, coro: Any) -> Any:
            coro.close()
            task = MagicMock()
            task.done.return_value = True
            return task

        monkeypatch.setattr(cr, "_run_chat", _stub_run_chat)
        monkeypatch.setattr(cr, "spawn_guarded_turn", _fake_spawn)
        if merge:
            cfg = MagicMock()
            cfg.load.return_value.dashboard.merge_queued_messages = True
            monkeypatch.setattr(cr, "KiroCrewConfig", cfg)

        def _busy(key: str) -> Any:
            slot = state.get_or_create_slot(key)
            task = MagicMock()
            task.done.return_value = False
            slot.task = task
            return slot

        async def _run(slot: Any) -> dict[str, Any]:
            captured.clear()
            slot.task = None
            assert await cr._start_next_queued_turn(state, slot) is True
            return dict(captured)

        return state, _busy, _run

    @staticmethod
    async def _route_busy(state: Any, slot: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """Queue "what's up?" from thread t1 through the router's real busy arm."""
        from conftest import MockSlackClient
        from kiro_crew.slack import handler as h

        monkeypatch.setattr(h, "_owner_id", "U1")
        monkeypatch.setattr(state, "get_linked_slot", lambda ts: slot, raising=False)
        monkeypatch.setattr(h, "_dashboard_state", state)
        assert await h.maybe_route_linked_thread(
            "what's up?", "t1", "U1", "C1", MockSlackClient(), "t1"
        )

    @pytest.mark.asyncio
    async def test_a_queued_dashboard_message_runs_as_the_person(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_delivery as cd

        state, busy, run = self._drain(tmp_path, monkeypatch)
        slot = busy("chat-1")
        cd.queue_for_next_turn(state, slot, "from the dashboard", directive_user_origin=True)
        kwargs = await run(slot)
        assert kwargs["_directive_user_origin"] is True
        assert kwargs["_directive_channel_origin"] is False
        assert not kwargs.get("_turn_actor")

    @pytest.mark.asyncio
    async def test_a_queued_peer_message_runs_unstamped(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_delivery as cd

        state, busy, run = self._drain(tmp_path, monkeypatch)
        slot = busy("chat-1")
        # How `session_send` queues into a busy slot.
        cd.queue_for_next_turn(state, slot, "[sent by session x]", directive_user_origin=False)
        assert (await run(slot))["_directive_user_origin"] is False

    @pytest.mark.asyncio
    async def test_a_message_the_router_queued_runs_channel_origin(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        state, busy, run = self._drain(tmp_path, monkeypatch)
        slot = busy("chat-1")
        await self._route_busy(state, slot, monkeypatch)
        assert (await run(slot))["_directive_channel_origin"] is True

    @pytest.mark.asyncio
    async def test_a_merged_slack_and_dashboard_batch_runs_channel_origin(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Fails closed: the merged turn is channel-origin when ANY entry is, so a
        # mixed batch is not quoted back (it would quote the Slack words too).
        from kiro_crew.dashboard import chat_delivery as cd

        # A channel entry with no stamped source channel (another channel's
        # hand-off) still merges with the dashboard's words.
        state, busy, run = self._drain(tmp_path, monkeypatch, merge=True)
        slot = busy("chat-1")
        cd.queue_for_next_turn(
            state, slot, "from a channel", directive_user_origin=True, directive_channel_origin=True
        )
        cd.queue_for_next_turn(state, slot, "typed in the dashboard", directive_user_origin=True)
        kwargs = await run(slot)
        assert slot._queue == []
        assert kwargs["_directive_channel_origin"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("merge", [False, True])
    async def test_a_queued_challenge_prompt_runs_marked(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, merge: bool
    ) -> None:
        # The mark rides the entry's meta (``channel_prompt.stamp_queued``). With
        # merging on, a typed message after it runs as its own turn and keeps its
        # echo: a merge run stops where the mark changes.
        from kiro_crew.dashboard import channel_prompt
        from kiro_crew.dashboard import chat_delivery as cd

        state, busy, run = self._drain(tmp_path, monkeypatch, merge=merge)
        slot = busy("chat-1")
        qid = cd.queue_for_next_turn(state, slot, "from the link", directive_user_origin=True)
        channel_prompt.stamp_queued(
            slot, qid, {"meta": {"origin": channel_prompt.CHANNEL_CHALLENGE_ORIGIN}}
        )
        if merge:
            cd.queue_for_next_turn(
                state, slot, "typed in the dashboard", directive_user_origin=True
            )
        kwargs = await run(slot)
        assert kwargs["_prompt_on_channel"] is True
        assert kwargs["_directive_user_origin"] is True
        # Queue plumbing: the drained user row does not carry the mark.
        assert all(
            channel_prompt.PROMPT_ON_CHANNEL_META_KEY not in (row.get("meta") or {})
            for row in slot.messages
        )
        if merge:
            assert [item["content"] for item in slot._queue] == ["typed in the dashboard"]
            assert "_prompt_on_channel" not in await run(slot)

    @pytest.mark.asyncio
    async def test_a_queued_typed_message_runs_unmarked(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard import chat_delivery as cd

        state, busy, run = self._drain(tmp_path, monkeypatch)
        slot = busy("chat-1")
        cd.queue_for_next_turn(state, slot, "typed in the dashboard", directive_user_origin=True)
        assert "_prompt_on_channel" not in await run(slot)

    @pytest.mark.asyncio
    async def test_a_routed_slack_reply_runs_apart_from_a_dashboard_message(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The router stamps its reply's source channel, and a merge run stops
        # where those change: the reply runs channel-origin on its own, and the
        # dashboard message after it still runs as the person.
        from kiro_crew.dashboard import chat_delivery as cd

        state, busy, run = self._drain(tmp_path, monkeypatch, merge=True)
        slot = busy("chat-1")
        await self._route_busy(state, slot, monkeypatch)
        cd.queue_for_next_turn(state, slot, "typed in the dashboard", directive_user_origin=True)
        first = await run(slot)
        assert first["_directive_channel_origin"] is True
        assert [item["content"] for item in slot._queue] == ["typed in the dashboard"]
        second = await run(slot)
        assert slot._queue == []
        assert second["_directive_channel_origin"] is False


# ── Tool steps read like the dashboard's rows, never as a raw tool id ────────


def _task_titles(slack: _SlackRecorder) -> list[str]:
    return [
        args["title"]
        for name, args in slack.calls
        if name == "append_task" and args["status"] == "in_progress"
    ]


@pytest.mark.asyncio
async def test_an_mcp_tool_step_shows_its_human_label() -> None:
    wait = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="w1",
        title="@kirocrew-core/wait",
        tool_name="wait",
        mcp_server_name="kirocrew-core",
        tool_input='{"seconds": 300}',
    )
    ledger = AcpEvent(
        kind=EVENT_TOOL_CALL, tool_call_id="w2", title="Running: @kirocrew-work/work_ledger_read"
    )
    slack = await _linked_turn([wait, ledger, _ANSWER, _DONE])
    titles = _task_titles(slack)
    assert titles == ["Wait", "Work ledger read"]
    assert not any("@" in t or "/" in t for t in titles)


@pytest.mark.asyncio
async def test_a_shell_step_reads_like_the_transcript_row() -> None:
    shell = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="s1",
        title="shell",
        tool_kind="execute",
        is_shell=True,
        tool_input='{"command": "git status"}',
    )
    slack = await _linked_turn([shell, _ANSWER, _DONE])
    assert _task_titles(slack) == ["Git status"]


@pytest.mark.asyncio
async def test_a_purpose_line_still_wins() -> None:
    tool = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="p1",
        title="@kirocrew-core/wait",
        tool_purpose="Waiting for CI",
    )
    slack = await _linked_turn([tool, _ANSWER, _DONE])
    assert _task_titles(slack) == ["Waiting for CI"]


# ── A refined title renames the open step in place ───────────────────────────


class _Claude(ScriptedProvider):
    capabilities = capabilities_for(ACP_BACKEND_CLAUDE)


# claude announces a Bash call before its input has streamed ...
_STUB = AcpEvent(
    kind=EVENT_TOOL_CALL, tool_call_id="t1", title="Terminal", tool_kind="execute", is_shell=True
)
# ... and sends the real title once it has.
_REFINED = AcpEvent(
    kind=EVENT_TOOL_CALL_UPDATE,
    tool_call_id="t1",
    title="touch made.txt",
    tool_input='{"command": "touch made.txt"}',
    raw_tool_params={"command": "touch made.txt"},
    is_shell=True,
)


class _Kiro(ScriptedProvider):
    capabilities = capabilities_for(ACP_BACKEND_KIRO)


async def _claude_turn(
    events: list[Any],
    provider: type[ScriptedProvider] = _Claude,
    slack: _SlackRecorder | None = None,
) -> _SlackRecorder:
    slack = slack or _SlackRecorder()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(TurnScript(events=events, setup=_linked, provider=provider))
    return slack


def _task_sends(slack: _SlackRecorder) -> list[tuple[str, str, str]]:
    return [
        (args["task_id"], args["title"], args["status"])
        for name, args in slack.calls
        if name == "append_task"
    ]


@pytest.mark.asyncio
async def test_a_refined_title_renames_the_open_step_under_the_same_task_id() -> None:
    slack = await _claude_turn([_STUB, _REFINED, _ANSWER, _DONE])
    refined = derive_tool_call_title(
        title="touch made.txt", raw_input='{"command": "touch made.txt"}', is_shell=True
    ).title
    assert refined and refined != "Terminal"
    assert _task_sends(slack) == [
        ("tool_1", "Terminal", "in_progress"),
        ("tool_1", refined, "in_progress"),
        ("tool_1", refined, "complete"),
    ]


@pytest.mark.asyncio
async def test_a_refinement_during_a_renewal_renames_the_step_on_the_fresh_stream() -> None:
    slack = await _claude_turn(
        [_STUB, Wait(STREAM_RENEW_AFTER_S + 5), _REFINED, Wait(60), _ANSWER, _DONE],
        slack=_SlowSecondStream(),
    )
    refined = derive_tool_call_title(
        title="touch made.txt", raw_input='{"command": "touch made.txt"}', is_shell=True
    ).title
    first, second = _streams(slack)
    # The rename waits for the renewal and follows the step, not the closed stream.
    assert _titled_cards(slack) == [
        (first, "tool_1", "Terminal", "in_progress"),
        (first, "tool_1", "Terminal" + CONTINUES_BELOW, "complete"),
        (second, "tool_1", "Terminal", "in_progress"),
        (second, "tool_1", refined, "in_progress"),
        (second, "tool_1", refined, "complete"),
    ]


@pytest.mark.asyncio
async def test_an_update_that_keeps_the_title_sends_no_extra_step() -> None:
    again = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        tool_call_id="t1",
        title="Terminal",
        tool_kind="execute",
        is_shell=True,
    )
    slack = await _claude_turn([_STUB, again, _ANSWER, _DONE])
    assert _task_sends(slack) == [
        ("tool_1", "Terminal", "in_progress"),
        ("tool_1", "Terminal", "complete"),
    ]


@pytest.mark.asyncio
async def test_a_refinement_leaves_a_purpose_titled_step_alone() -> None:
    stub = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="t1",
        title="Terminal",
        tool_kind="execute",
        is_shell=True,
        tool_purpose="Make the marker file",
    )
    slack = await _claude_turn([stub, _REFINED, _ANSWER, _DONE])
    assert _task_sends(slack) == [
        ("tool_1", "Make the marker file", "in_progress"),
        ("tool_1", "Make the marker file", "complete"),
    ]


@pytest.mark.asyncio
async def test_a_refinement_the_fence_withholds_sends_no_rename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import chat_runner

    def _fence(ctx: TurnContext) -> None:
        monkeypatch.setattr(chat_runner, "cross_surface_withheld", lambda state, slot: True)

    slack = await _claude_turn([_STUB, Do(_fence), _REFINED, _ANSWER, _DONE])
    assert [title for _, title, _ in _task_sends(slack)] == ["Terminal"]


@pytest.mark.asyncio
async def test_a_backend_that_does_not_refine_titles_keeps_the_stub() -> None:
    # kiro-cli's closing update can name a failed call with the bare tool name.
    slack = await _claude_turn([_STUB, _REFINED, _ANSWER, _DONE], provider=_Kiro)
    assert _task_sends(slack) == [
        ("tool_1", "Terminal", "in_progress"),
        ("tool_1", "Terminal", "complete"),
    ]


@pytest.mark.asyncio
async def test_an_update_naming_no_kind_is_titled_with_the_calls_kind() -> None:
    stub = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="r1", title="Read File", tool_kind="read")
    refined = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        tool_call_id="r1",
        title="Read note.txt",
        tool_input='{"file_path": "/work/note.txt"}',
        raw_tool_params={"file_path": "/work/note.txt"},
    )
    expected = derive_tool_call_title(
        title="Read note.txt", kind="read", raw_input='{"file_path": "/work/note.txt"}'
    ).title
    without_kind = derive_tool_call_title(
        title="Read note.txt", raw_input='{"file_path": "/work/note.txt"}'
    ).title
    assert expected != without_kind, "the fixture must tell the call's kind apart"
    slack = await _claude_turn([stub, refined, _ANSWER, _DONE])
    assert [title for _, title, _ in _task_sends(slack)] == ["Read File", expected, expected]


@pytest.mark.asyncio
async def test_a_refined_raw_command_is_scrubbed_like_a_channel_step() -> None:
    command = "BUILD_MODE=fast make -C /opt/project/build all"
    refined = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        tool_call_id="t1",
        title=command,
        tool_input=json.dumps({"command": command}),
        raw_tool_params={"command": command},
        is_shell=True,
    )
    slack = await _claude_turn([_STUB, refined, _ANSWER, _DONE])
    renamed = [title for _, title, _ in _task_sends(slack)][1]
    assert renamed != "Terminal"
    assert "BUILD_MODE=" not in renamed
    assert "/opt/project" not in renamed


@pytest.mark.asyncio
async def test_an_update_carrying_only_input_still_renames_the_step() -> None:
    # claude refines a Grep call by streaming its rawInput with no new title.
    stub = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="g1", title="grep", tool_kind="search")
    refined = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE,
        tool_call_id="g1",
        tool_input='{"pattern": "TODO", "path": "src"}',
        raw_tool_params={"pattern": "TODO", "path": "src"},
    )
    expected = derive_tool_call_title(
        title="grep", kind="search", raw_input='{"pattern": "TODO", "path": "src"}'
    ).title
    assert expected != "grep"
    slack = await _claude_turn([stub, refined, _ANSWER, _DONE])
    assert [title for _, title, _ in _task_sends(slack)] == ["grep", expected, expected]


@pytest.mark.asyncio
async def test_a_later_update_naming_only_a_kind_keeps_the_refined_title() -> None:
    kind_only = AcpEvent(
        kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="t1", tool_kind="execute", is_shell=True
    )
    slack = await _claude_turn([_STUB, _REFINED, kind_only, _ANSWER, _DONE])
    titles = [title for _, title, _ in _task_sends(slack)]
    assert titles[0] == "Terminal"
    assert titles[1:] == [titles[1]] * 2 and titles[1] != "Terminal"


@pytest.mark.asyncio
async def test_a_refinement_of_an_earlier_call_leaves_the_steps_alone() -> None:
    second = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t2", title="Read File", tool_kind="read")
    slack = await _claude_turn([_STUB, second, _REFINED, _ANSWER, _DONE])
    assert [title for _, title, _ in _task_sends(slack)] == [
        "Terminal",
        "Terminal",
        "Read File",
        "Read File",
    ]


# ── A script cron's send_to_session is the cron's turn, not a person's ───────


class TestAScriptCronSendIsTheCrons:
    """``POST /api/chat`` from an attested ``cron:`` caller stamps actor ``cron``.

    ``ctx.send_to_session`` posts under the internal secret with no app claim, so
    the send handler's ``not request_app`` read it as the person's own turn: it
    passed the echo allowlist and was quoted into a linked thread.
    """

    @staticmethod
    def _as_cron(monkeypatch: pytest.MonkeyPatch, creator: str) -> None:
        async def _creator(_request: Any) -> str:
            return creator

        async def _admit(*_a: Any, **_k: Any) -> tuple[None, bool, dict[str, Any]]:
            return None, False, {}

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.cron_slot_creator", _creator)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.cron_creator_admission", _admit)
        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._maybe_auto_title", AsyncMock())

    @pytest.mark.asyncio
    @pytest.mark.parametrize("creator, actor", [("cron:job-1", "cron"), ("", None)])
    async def test_an_idle_send(
        self, state: Any, chat_run: Any, monkeypatch: pytest.MonkeyPatch, creator: str, actor: Any
    ) -> None:
        self._as_cron(monkeypatch, creator)
        async with _client(state, "") as client:
            resp = await client.post("/api/chat?ws=1", json={"slot": "s1", "message": "tick"})
            assert resp.status == 200, await resp.text()
        # The idle arm hands the turn to a task; wait (bounded) for it to start.
        await async_wait_until(lambda: chat_run.await_count or chat_run.call_count, timeout=5)
        kwargs = chat_run.call_args.kwargs
        assert kwargs.get("_turn_actor") == actor
        # Nobody typed a cron's send, so it carries no user-origin directive either.
        assert kwargs["_directive_user_origin"] is (not creator)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("creator, actor", [("cron:job-1", "cron"), ("", None)])
    async def test_a_queued_send(
        self, state: Any, chat_run: Any, monkeypatch: pytest.MonkeyPatch, creator: str, actor: Any
    ) -> None:
        from unittest.mock import MagicMock

        from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY

        self._as_cron(monkeypatch, creator)
        slot = state.get_or_create_slot("s1")
        busy = MagicMock()
        busy.done.return_value = False
        slot.task = busy
        async with _client(state, "") as client:
            resp = await client.post("/api/chat?ws=1", json={"slot": "s1", "message": "tick"})
            assert resp.status == 200, await resp.text()
        [entry] = slot._queue
        assert (entry.get("meta") or {}).get(TURN_ACTOR_META_KEY) == actor

    @pytest.mark.asyncio
    @pytest.mark.parametrize("creator, actor", [("cron:job-1", "cron"), ("", None)])
    async def test_a_send_held_behind_sub_agents(
        self, state: Any, chat_run: Any, monkeypatch: pytest.MonkeyPatch, creator: str, actor: Any
    ) -> None:
        from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY

        self._as_cron(monkeypatch, creator)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers.subagents_hold_user_messages", lambda *_a: True
        )
        slot = state.get_or_create_slot("s1")
        async with _client(state, "") as client:
            resp = await client.post("/api/chat?ws=1", json={"slot": "s1", "message": "tick"})
            assert resp.status == 200, await resp.text()
        if not creator:
            # The session's own composer send is never held behind sub-agents.
            await async_wait_until(lambda: chat_run.await_count or chat_run.call_count)
            assert not slot._queue
            return
        chat_run.assert_not_called()
        [entry] = slot._queue
        assert (entry.get("meta") or {}).get(TURN_ACTOR_META_KEY) == actor


# ── A replay of the person's words owes the echo only if it was never posted ─


async def _recovered(script_events: list[Any], **script: Any) -> tuple[Any, dict[str, Any]]:
    """Run a linked turn that requeues itself; return (slack, the drained retry's kwargs)."""
    slack = _SlackRecorder()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    record = await run_turn(
        TurnScript(events=script_events, message="what's up?", setup=_linked, **script)
    )
    [successor] = record.successors
    return slack, successor.kwargs


@pytest.mark.asyncio
async def test_a_turn_that_dies_before_its_echo_replays_owing_it() -> None:
    from kiro_crew.acp.transport_errors import AcpProcessDied

    slack, retry = await _recovered([], allocation_error=AcpProcessDied("runtime died"))
    assert _echoes(slack) == []
    assert retry.get("_synthetic_recovery_turn") is True
    assert retry.get("_recovery_echo_owed") is True
    # The stamp is queue plumbing: it does not ride into the persisted row.
    from kiro_crew.dashboard.chat_runner import MIRROR_ECHO_OWED_META_KEY

    assert MIRROR_ECHO_OWED_META_KEY not in (retry["_current_message"].get("meta") or {})


@pytest.mark.asyncio
async def test_a_turn_that_echoed_then_died_replays_owing_nothing() -> None:
    from kiro_crew.acp.transport_errors import AcpError

    slack, retry = await _recovered([Raise(AcpError("Internal server error", transient=True))])
    assert _echoes(slack) == ["> *Sent from Kiro Crew:* what's up?"]
    assert retry.get("_synthetic_recovery_turn") is True
    assert "_recovery_echo_owed" not in retry


@pytest.mark.asyncio
async def test_an_owed_replay_is_echoed_and_an_unowed_one_is_not() -> None:
    owed = await _linked_turn(
        [_ANSWER, _DONE],
        message="what's up?",
        _synthetic_recovery_turn=True,
        _recovery_echo_owed=True,
    )
    assert _echoes(owed) == ["> *Sent from Kiro Crew:* what's up?"]
    unowed = await _linked_turn(
        [_ANSWER, _DONE], message="what's up?", _synthetic_recovery_turn=True
    )
    assert _echoes(unowed) == []


@pytest.mark.asyncio
async def test_an_owed_stamp_cannot_open_a_system_turn() -> None:
    slack = await _linked_turn(
        [_ANSWER, _DONE],
        message=_WAKE_TEXT,
        user_row=False,
        _directive_user_origin=False,
        _directive_self_wake=True,
        _synthetic_recovery_turn=True,
        _recovery_echo_owed=True,
    )
    assert _echoes(slack) == []


class TestBatchRecoveryEchoOwed:
    @staticmethod
    def _entry(owed: bool = True, payload: str = "original") -> dict[str, Any]:
        from kiro_crew.dashboard.chat_runner import MIRROR_ECHO_OWED_META_KEY
        from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, RecoveryPayload

        return {
            "kind": SYNTHETIC_RECOVERY_KIND,
            "payload": RecoveryPayload(payload),
            "meta": {MIRROR_ECHO_OWED_META_KEY: True} if owed else {},
        }

    def test_only_stamped_verbatim_replays_owe_it(self) -> None:
        from kiro_crew.dashboard.chat_runner import _batch_recovery_echo_owed

        assert _batch_recovery_echo_owed([self._entry()]) is True
        assert _batch_recovery_echo_owed([]) is False
        assert _batch_recovery_echo_owed([self._entry(owed=False)]) is False
        assert _batch_recovery_echo_owed([self._entry(payload="continuation")]) is False
        stamped_plain = {"meta": self._entry()["meta"], "_directive_user_origin": True}
        assert _batch_recovery_echo_owed([stamped_plain]) is False
        assert _batch_recovery_echo_owed([self._entry(), self._entry(owed=False)]) is False
