"""The linked-slot Slack mirror publishes the turn's WHOLE answer.

A dashboard turn linked to a Slack thread flushes its answer to a finalized
transcript row at every tool boundary and resets ``turn.assistant_text``
(``_on_tool_call``). The reply-publication block (``_turn_stop_hook``) must
mirror the turn's full answer, not ``turn.assistant_text`` alone: a turn that
answers BEFORE its last tool call keeps only the trailing fragment (or nothing)
in that accumulator, so mirroring it would drop the rest of the reply while the
dashboard keeps the whole thing. These drive a REAL turn through
``turn_harness.run_turn`` with a Slack client whose ``start_stream`` returns
``None`` (a workspace that requires a stream recipient) and assert the full
answer reaches the thread.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
from image_destination_helpers import md_image_dest
from turn_harness import Do, ScriptedProvider, TurnContext, TurnRecord, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard.chat_turn.recipient import _MIRROR_THINKING
from kiro_crew.messaging.renderer import MIRROR_ECHO_LABEL
from kiro_crew.slack.client import SlackClientOps

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

# The answer is emitted BEFORE a tool call, so the tool boundary flushes it to a
# finalized row and resets assistant_text; only the tail + OPTIONS follow.
_ANSWER_BODY = "Here is the full analysis the user asked for.\n\n" + ("detail line. " * 40)
_TAIL = "Done.\n\n[OPTIONS: Merge it now | Show me the diff]"


def _tool(n: int) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"t{n}", title=f"read_{n}", tool_kind="read")


class _NoRecipientSlack:
    """Slack client whose ``start_stream`` returns ``None`` (missing recipient).

    Records each call bound to the real port signature so arguments are read by
    name; ``post_message``/``post_blocks`` return a ts, ``start_stream`` None.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        declared = getattr(SlackClientOps, name, None) if not name.startswith("_") else None
        if not inspect.iscoroutinefunction(declared):
            raise AttributeError(name)
        signature = inspect.signature(declared)

        async def _call(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(self, *args, **kwargs)
            bound.apply_defaults()
            self.calls.append((name, dict(bound.arguments)))
            return None if name == "start_stream" else f"{name}-ts"

        return _call

    def thread_text(self) -> str:
        """Everything post_message put on the thread, concatenated in order."""
        return "\n".join(a.get("text", "") for n, a in self.calls if n == "post_message")

    def posted_blocks_json(self) -> str:
        """Every post_blocks payload rendered to JSON, for choice assertions."""
        import json

        return json.dumps([a.get("blocks") for n, a in self.calls if n == "post_blocks"])


async def _run_linked_turn_with_answer_before_last_tool() -> _NoRecipientSlack:
    slack = _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER_BODY),
                _tool(1),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=_TAIL),
                _DONE,
            ],
            setup=_linked,
        )
    )
    return slack


class TestMirrorReplyPublishesFullAnswer:
    @pytest.mark.asyncio
    async def test_full_answer_reaches_thread_when_answer_preceded_last_tool(self) -> None:
        slack = await _run_linked_turn_with_answer_before_last_tool()
        names = [n for n, _ in slack.calls]
        # The no-recipient stream was attempted and demoted (returned None)...
        assert "start_stream" in names
        posted = slack.thread_text()
        # ...but the WHOLE answer still reaches the thread, not just the remnant.
        assert "full analysis" in posted  # the body emitted before the last tool
        assert "Done." in posted  # the trailing segment after it
        # The OPTIONS block still posts.
        assert "post_blocks" in names

    @pytest.mark.asyncio
    async def test_options_tag_is_not_mirrored_as_literal_text(self) -> None:
        slack = await _run_linked_turn_with_answer_before_last_tool()
        # The OPTIONS tag is pulled into Block Kit, never posted as literal text.
        assert "[OPTIONS:" not in slack.thread_text()


async def _run_linked_turn_that_wrote_a_file(tmp_path: Path) -> _NoRecipientSlack:
    """A turn whose answer precedes a tracked file write, then a short tail.

    The injected ``_file_changes`` entry makes ``_flush_file_changes`` CLEAR the
    live ``slot._turn_reply_mids`` before the mirror leg runs, so the mirror
    must read the pre-flush snapshot of those ids rather than the emptied list.
    """
    slack = _NoRecipientSlack()
    changed = tmp_path / "touched.txt"
    changed.write_text("after content\n", encoding="utf-8")

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    def _inject_file_change(ctx: TurnContext) -> None:
        fc = getattr(ctx.slot, "_file_changes", None)
        if not isinstance(fc, list):
            fc = []
            ctx.slot._file_changes = fc
        fc.append({"path": str(changed), "content": ""})

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER_BODY),
                _tool(1),
                # The write happened during that tool call: record its change.
                Do(_inject_file_change),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=_TAIL),
                _DONE,
            ],
            setup=_linked,
        )
    )
    return slack


class TestMirrorReplySurvivesFileChangeFlush:
    @pytest.mark.asyncio
    async def test_full_answer_reaches_thread_on_a_turn_that_wrote_a_file(self, tmp_path) -> None:
        # _flush_file_changes clears slot._turn_reply_mids before the mirror leg
        # runs on a file-writing turn. Without the pre-flush snapshot the mirror
        # falls back to the trailing fragment and the body is lost.
        slack = await _run_linked_turn_that_wrote_a_file(tmp_path)
        posted = slack.thread_text()
        assert "full analysis" in posted
        assert "Done." in posted


async def _run_linked_turn_with_two_options_markers() -> _NoRecipientSlack:
    """A turn with an OPTIONS line in an early segment and another in the final.

    The early marker precedes a tool call (so it lands in its own reply row);
    the final segment carries the real ask. Only the final choices may become
    actionable controls, and neither marker may post as literal text.
    """
    slack = _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="First pass.\n\n[OPTIONS: Alpha | Beta]"),
                _tool(1),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Final answer.\n\n[OPTIONS: Gamma | Delta]"),
                _DONE,
            ],
            setup=_linked,
        )
    )
    return slack


class TestMirrorReplyOptionsComeFromTheFinalSegment:
    @pytest.mark.asyncio
    async def test_only_the_final_options_render_and_no_marker_is_literal(self) -> None:
        slack = await _run_linked_turn_with_two_options_markers()
        # No OPTIONS marker is posted to the thread as literal text.
        assert "[OPTIONS:" not in slack.thread_text()
        # The actionable control carries the FINAL segment's choices, not the
        # earlier segment's stale ones.
        blocks = slack.posted_blocks_json()
        assert "Gamma" in blocks and "Delta" in blocks
        assert "Alpha" not in blocks and "Beta" not in blocks
        # Both bodies still reach the thread.
        posted = slack.thread_text()
        assert "First pass." in posted
        assert "Final answer." in posted


async def _run_linked_turn_options_then_markerless_tail() -> _NoRecipientSlack:
    """A turn that asks via OPTIONS in an early segment, calls a tool, then ends
    with plain text and NO marker (the turn moved past the question).

    No actionable control may be posted: the final segment carries no ask, and a
    button for the earlier choices would let a click send a superseded answer.
    """
    slack = _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Which one? [OPTIONS: Alpha | Beta]"),
                _tool(1),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done, I picked Alpha."),
                _DONE,
            ],
            setup=_linked,
        )
    )
    return slack


class TestMirrorReplyOptionsOnlyFromFinalSegment:
    @pytest.mark.asyncio
    async def test_a_markerless_final_segment_posts_no_control(self) -> None:
        slack = await _run_linked_turn_options_then_markerless_tail()
        names = [n for n, _ in slack.calls]
        # The turn ended without an OPTIONS line, so no control is minted...
        assert "post_blocks" not in names
        # ...and the earlier marker is stripped, never posted as literal text,
        # while both bodies still reach the thread.
        posted = slack.thread_text()
        assert "[OPTIONS:" not in posted
        assert "Which one?" in posted
        assert "Done, I picked Alpha." in posted


async def _run_linked_turn_final_options_then_textless_tool() -> _NoRecipientSlack:
    """The turn's LAST text is an OPTIONS ask, then a tool runs and the turn
    ends with no further text.

    `_on_tool_call` flushes the ask to a reply row and clears
    ``turn.assistant_text``, so the control must come from the newest reply row,
    not the emptied accumulator.
    """
    slack = _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(
        TurnScript(
            events=[
                AcpEvent(
                    kind=EVENT_TEXT_CHUNK, text="Which target? [OPTIONS: Staging | Production]"
                ),
                _tool(1),
                _DONE,
            ],
            setup=_linked,
        )
    )
    return slack


class TestMirrorReplyOptionsFromNewestRowEvenWhenFlushed:
    @pytest.mark.asyncio
    async def test_final_options_flushed_before_a_textless_tool_still_render(self) -> None:
        slack = await _run_linked_turn_final_options_then_textless_tool()
        names = [n for n, _ in slack.calls]
        # The ask IS the turn's final reply row, so the control is minted...
        assert "post_blocks" in names
        blocks = slack.posted_blocks_json()
        assert "Staging" in blocks and "Production" in blocks
        # ...and the marker is not posted as literal text, while the question is.
        posted = slack.thread_text()
        assert "[OPTIONS:" not in posted
        assert "Which target?" in posted


# kiro-cli's receipt for a message folded into the running turn, as the model writes it.
_ACK = "[STEERING steer-1a2b3c4d-0e5f: Posted both comments on the PR.]"
_ACK_2 = "[STEERING steer-5e6f7a8b-9c0d: Left the second task alone.]"


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


async def _run_linked_reply(*events: AcpEvent) -> tuple[_NoRecipientSlack, TurnRecord]:
    """One linked turn made of *events*: what reached the thread, and what was stored."""
    slack = _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    record = await run_turn(TurnScript(events=[*events, _DONE], setup=_linked))
    return slack, record


def _reply_posts(slack: _NoRecipientSlack) -> list[str]:
    """What the reply leg posted: the thread's posts but the user echo and the placeholder."""
    posts = [a.get("text", "") for n, a in slack.calls if n == "post_message"]
    return [p for p in posts if MIRROR_ECHO_LABEL not in p and p != _MIRROR_THINKING]


def _stored_reply(record: TurnRecord) -> str:
    return "\n".join(str(row.get("content", "")) for row in record.rows("assistant"))


class TestMirrorReplyDropsTheSteerAck:
    """The thread gets the answer without the ack; the stored row keeps it for the chip."""

    @pytest.mark.asyncio
    async def test_an_ack_on_the_last_line_is_not_posted_and_the_row_keeps_it(self) -> None:
        slack, record = await _run_linked_reply(_text("Both are started.\n\n" + _ACK))
        assert _reply_posts(slack) == ["Both are started."]
        assert _ACK in _stored_reply(record)

    @pytest.mark.asyncio
    async def test_an_ack_above_the_options_is_dropped_and_the_buttons_still_post(self) -> None:
        slack, _record = await _run_linked_reply(
            _text("No worker is on it.\n\n" + _ACK + "\n\n[OPTIONS: Start one | Leave it]")
        )
        assert _reply_posts(slack) == ["No worker is on it."]
        blocks = slack.posted_blocks_json()
        assert "Start one" in blocks and "Leave it" in blocks

    @pytest.mark.asyncio
    async def test_a_reply_that_is_only_the_ack_posts_nothing(self) -> None:
        slack, record = await _run_linked_reply(_text(_ACK))
        assert _reply_posts(slack) == []
        assert "post_blocks" not in [n for n, _ in slack.calls]
        assert _ACK in _stored_reply(record)

    @pytest.mark.asyncio
    async def test_two_acks_in_one_reply_are_both_dropped(self) -> None:
        slack, _record = await _run_linked_reply(
            _text("Both are started.\n\n" + _ACK + "\n\n" + _ACK_2)
        )
        assert _reply_posts(slack) == ["Both are started."]

    @pytest.mark.asyncio
    async def test_an_ack_in_the_middle_leaves_the_text_on_both_sides(self) -> None:
        slack, _record = await _run_linked_reply(
            _text("Before the note.\n\n" + _ACK + "\n\nAfter the note.")
        )
        (posted,) = _reply_posts(slack)
        assert "[STEERING" not in posted
        assert posted.startswith("Before the note.") and posted.endswith("After the note.")

    @pytest.mark.asyncio
    async def test_an_ack_flushed_before_a_textless_last_tool_is_dropped(self) -> None:
        # The tool boundary flushes the answer and its ack to a reply row and
        # empties the accumulator, so the mirror reads both back from the row.
        slack, _record = await _run_linked_reply(
            _text("Which target?\n\n" + _ACK + "\n\n[OPTIONS: Staging | Production]"),
            _tool(1),
        )
        assert _reply_posts(slack) == ["Which target?"]
        assert "Staging" in slack.posted_blocks_json()

    @pytest.mark.asyncio
    async def test_a_reply_keeps_the_indentation_of_its_first_line(self) -> None:
        slack, _record = await _run_linked_reply(_text("    indented = True\n\n" + _ACK))
        assert _reply_posts(slack) == ["    indented = True"]

    @pytest.mark.asyncio
    async def test_a_complete_ack_quoted_in_a_code_block_is_dropped_too(self) -> None:
        # The shared remover reads frames, not fences, on every channel that uses it.
        slack, _record = await _run_linked_reply(_text("Look:\n\n```\n" + _ACK + "\n```\n\nDone."))
        (posted,) = _reply_posts(slack)
        assert "[STEERING" not in posted
        assert posted.startswith("Look:") and posted.endswith("Done.")

    @pytest.mark.asyncio
    async def test_a_bracket_line_that_is_no_ack_is_posted_as_written(self) -> None:
        # No ``steer-<id>``, so the remover does not read it as a frame.
        slack, _record = await _run_linked_reply(_text("The tag [STEERING notes] is my own."))
        assert _reply_posts(slack) == ["The tag [STEERING notes] is my own."]


_TABLE = "| PR | Merged |\n|---|---|\n| [#1](https://example.com/pull/1) | Oct 29 |"
_TABLE_REPLY = f"Here is the list.\n\n{_TABLE}\n\nThat is all."
_TABLE_AS_TEXT = "Here is the list.\n\n*PR | Merged*\n• *<https://example.com/pull/1|#1>:* Oct 29\n\nThat is all."


class _RefusingSlack(_NoRecipientSlack):
    """A Slack whose ``post_blocks`` fails with *error* for a ``markdown`` block."""

    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self._error = error

    async def post_blocks(self, channel: str, blocks: list[dict], text: str, thread_ts=None) -> str:
        self.calls.append(("post_blocks", {"blocks": blocks, "text": text, "thread_ts": thread_ts}))
        if blocks[0]["type"] == "markdown":
            raise self._error
        return "post_blocks-ts"


async def _run_table_reply(reply: str, slack: _NoRecipientSlack | None = None) -> _NoRecipientSlack:
    slack = slack or _NoRecipientSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    await run_turn(TurnScript(events=[_text(reply), _DONE], setup=_linked))
    return slack


def _markdown_posts(slack: _NoRecipientSlack) -> list[dict[str, Any]]:
    """The arguments of each post that carried one ``markdown`` block."""
    return [
        a
        for n, a in slack.calls
        if n == "post_blocks" and [b["type"] for b in a["blocks"]] == ["markdown"]
    ]


class TestMirrorReplyWithATableIsAMarkdownBlock:
    """Slack draws a table from a ``markdown`` block, never from mrkdwn text."""

    @pytest.mark.asyncio
    async def test_the_table_is_posted_as_written_in_one_markdown_block(self) -> None:
        slack = await _run_table_reply(_TABLE_REPLY)
        (post,) = _markdown_posts(slack)
        assert post["blocks"] == [{"type": "markdown", "text": _TABLE_REPLY}]
        assert post["thread_ts"] == "thread-1"
        assert _reply_posts(slack) == []

    @pytest.mark.asyncio
    async def test_a_code_channel_reply_posts_the_block_top_level(self, monkeypatch) -> None:
        from kiro_crew.dashboard import chat_runner

        # A code channel's own session posts top-level (``mirror_post_thread``).
        monkeypatch.setattr(chat_runner, "code_channel_post_thread", lambda *_: None)
        (post,) = _markdown_posts(await _run_table_reply(_TABLE_REPLY))
        assert post["blocks"] == [{"type": "markdown", "text": _TABLE_REPLY}]
        assert post["thread_ts"] is None

    @pytest.mark.asyncio
    async def test_the_options_line_still_becomes_buttons(self) -> None:
        slack = await _run_table_reply(_TABLE_REPLY + "\n\n[OPTIONS: Merge it now | Hold]")
        (post,) = _markdown_posts(slack)
        assert post["text"] == _TABLE_REPLY
        assert "Merge it now" in slack.posted_blocks_json()

    @pytest.mark.asyncio
    async def test_a_reply_without_a_table_is_posted_as_text(self) -> None:
        slack = await _run_table_reply("Both are **started**.")
        assert _reply_posts(slack) == ["Both are *started*."]
        assert _markdown_posts(slack) == []

    @pytest.mark.asyncio
    async def test_a_secret_named_column_is_posted_as_redacted_text(self) -> None:
        from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

        slack = await _run_table_reply(
            f"| Profile | SecretAccessKey |\n|---|---|\n| prod | {SAMPLE_AWS_SECRET} |"
        )
        assert _markdown_posts(slack) == []
        assert _reply_posts(slack) == [
            "• *Profile:* prod | *SecretAccessKey:* [REDACTED: credential]"
        ]

    @pytest.mark.asyncio
    async def test_a_secret_named_by_its_row_is_posted_as_redacted_text(self) -> None:
        from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET

        slack = await _run_table_reply(
            f"| Setting | Value |\n|---|---|\n| SecretAccessKey | {SAMPLE_AWS_SECRET} |"
        )
        assert _markdown_posts(slack) == []
        assert _reply_posts(slack) == [
            "*Setting | Value*\n• *SecretAccessKey:* [REDACTED: credential]"
        ]
        assert SAMPLE_AWS_SECRET not in str(slack.calls)

    @pytest.mark.asyncio
    async def test_a_refused_block_is_posted_as_text(self) -> None:
        from slack_sdk.errors import SlackApiError

        refusal = SlackApiError("chat.postMessage", {"ok": False, "error": "invalid_blocks"})
        slack = await _run_table_reply(_TABLE_REPLY, _RefusingSlack(refusal))
        assert len(_markdown_posts(slack)) == 1
        assert _reply_posts(slack) == [_TABLE_AS_TEXT]

    @pytest.mark.asyncio
    async def test_a_block_that_may_have_landed_is_not_posted_again(self) -> None:
        from types import SimpleNamespace

        from slack_sdk.errors import SlackApiError

        unknown = SlackApiError("chat.postMessage", SimpleNamespace(status_code=503, data={}))
        slack = await _run_table_reply(_TABLE_REPLY, _RefusingSlack(unknown))
        assert len(_markdown_posts(slack)) == 1
        assert _reply_posts(slack) == []


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class _SlackKeepingUploads(_NoRecipientSlack):
    """Also keeps what each upload carried: the staged file is gone once the call returns."""

    def __init__(self) -> None:
        super().__init__()
        self.uploads: list[tuple[str, bytes]] = []

    async def upload_file(
        self, channel: str, thread_ts: str, file: str | bytes, filename: str, title: str
    ) -> None:
        data = file if isinstance(file, bytes) else Path(file).read_bytes()
        self.uploads.append((filename, data))


async def _run_linked_reply_from(
    work: Path, text: str, *, channel: str, typed: bool
) -> tuple[_SlackKeepingUploads, TurnRecord]:
    """One turn answering *text*, in a session working in *work* and linked to *channel*."""
    slack = _SlackKeepingUploads()

    class _WorkingIn(ScriptedProvider):
        cwd = str(work)

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", channel)

    script = TurnScript(
        events=[_text(text), _DONE], setup=_linked, provider=_WorkingIn, user_row=typed
    )
    return slack, await run_turn(script)


class TestMirrorSendsThePictureTheAgentWrote:
    """The save points a reply's picture at the session's copy; the mirror judges the path written."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("channel", "typed"),
        [
            pytest.param("C-1", True, id="channel-thread"),
            pytest.param("D-OWNER", True, id="owner-dm"),
            pytest.param("C-1", False, id="turn-nobody-typed"),
        ],
    )
    async def test_a_working_folder_picture_is_uploaded_and_one_from_elsewhere_refused(
        self, tmp_path: Path, channel: str, typed: bool
    ) -> None:
        work = tmp_path / "work"
        work.mkdir()
        (work / "chart.png").write_bytes(_PNG)
        elsewhere = tmp_path / "elsewhere.png"
        elsewhere.write_bytes(_PNG + b"\x01")

        slack, record = await _run_linked_reply_from(
            work,
            f"Both:\n\n![chart]({md_image_dest(work / 'chart.png')})\n\n![other]({md_image_dest(elsewhere)})",
            channel=channel,
            typed=typed,
        )

        # The save ran: the stored row names the session's copy of both pictures.
        stored = _stored_reply(record)
        assert (
            stored.count(".attachments/") == 2
            and md_image_dest(work, angle_wrapped=True) not in stored
        )
        # The working-folder picture reached the thread, with the bytes the agent wrote.
        assert slack.uploads == [("chart.png", _PNG)]
        # The other is named and refused, and no path on this host is posted.
        posted = "\n".join(_reply_posts(slack))
        assert "elsewhere.png not sent: outside the approved workspace" in posted
        assert (
            md_image_dest(tmp_path, angle_wrapped=True) not in posted
            and ".attachments" not in posted
        )
