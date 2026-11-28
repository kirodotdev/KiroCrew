"""SlackRenderer: a long reply shows as it comes, in whole paragraphs.

Reply text is held until the turn ends, because until then it may be narration
before a tool call. Text too long to be narration is sent early, cut only after
a blank line with nothing open. The recording client and scripted provider are
``test_slack_renderer.py``'s.
"""

from __future__ import annotations

import asyncio

import pytest
from redaction_structured_cases import aws_key_id, aws_secret, github_classic
from test_slack_renderer import _Provider, _RecSlack

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_TOOL_CALL, AcpEvent
from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.empty_turn_copy import UNFINISHED_TURN_NOTICE
from kiro_crew.security.redaction_structured.table import ROWS
from kiro_crew.slack.renderer import (
    _NARRATION_MAX_CHARS,
    SlackRenderer,
    _display_safe,
    _reply_construct_open,
)
from kiro_crew.slack.reply_pieces import _EARLY_SCAN_REACH, _early_cut

#: Today's calls for a reply with no tool call: held, then one append.
_HELD = ["set_thread_status", "start_stream", "append_stream", "stop_stream", "set_thread_status"]
_KEY = github_classic()
# Each armour line is two adjacent literals, so a content scanner reads no key here.
_BEGIN = "-----BEGIN PGP " "PRIVATE KEY BLOCK-----"
_END = "-----END PGP " "PRIVATE KEY BLOCK-----"
#: A key id, and in the next paragraph its secret as Slack would draw it whole:
#: the scan joins the two halves only in display form, and only beside the id.
_SECRET = aws_secret()
_PAIR = f"Key id {aws_key_id()} is set.\n\nIts secret is {_SECRET[:20]}**{_SECRET[20:]}**."
#: A whole paragraph wide enough to keep in hand, then the start of the next.
_TAIL = "tail " * 100
_KEPT = f"{_TAIL}\n\nnext"


class _Clock:
    """A clock the test moves by hand; the turn starts at 100."""

    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _paragraphs(count: int, words: int = 80) -> str:
    """*count* paragraphs of about 500 characters, each word unique."""
    return "\n\n".join(" ".join(f"p{p}w{w}" for w in range(words)) for p in range(count))


def _appends(rec: _RecSlack) -> list[str]:
    return [kw["text"] for m, kw in rec.calls if m == "append_stream"]


async def _started(rec: _RecSlack | None = None) -> tuple[_RecSlack, SlackRenderer, _Clock]:
    rec, clock = rec or _RecSlack(), _Clock()
    renderer = SlackRenderer(
        rec, "C1", "t1", reactions_enabled=False, show_thinking=False, now=clock
    )
    await renderer.on_turn_start()
    return rec, renderer, clock


async def _feed(renderer: SlackRenderer, text: str, size: int = 200) -> None:
    for at in range(0, len(text), size):
        await renderer.on_text_chunk(text[at : at + size])


class TestEarlyCut:
    """Where held text may be cut: the rule the early scan rests on."""

    @pytest.mark.parametrize(
        ("text", "head"),
        [
            (f"one\n\ntwo\n\n{_KEPT}", "one\n\ntwo\n\n"),
            (f"one\n\ntwo\n\n{_TAIL[:300]}\n\nnext", ""),  # too little text kept in hand
            (f"one\n\ntwo\n\n{_TAIL}", ""),  # text after the last blank line does not count
            (f"one\n\n[x](https://example.org/{'a/' * 300})\n\nnext", ""),  # shown as "x"
            (f"one\n\n[x](https://example.org/{'a/' * 300}((z)))\n\nnext", ""),  # in one reading
            (f"no blank line: {_KEY} https://example.com/a?sig={'x' * 80} {_KEPT}", ""),
            (f"intro\n\n{_KEY} {_KEPT}", "intro\n\n"),
            (f"intro\n\n```\na\n\n{_KEPT}", ""),  # that blank line is inside the open fence
            (f"```\na\n\nb\n```\n\n{_KEPT}", "```\na\n\nb\n```\n\n"),
            (f"- item\n\n  the item goes on {_KEPT}", ""),
            (f"para\n\n- item\n\n  the item goes on {_KEPT}", "para\n\n"),
            (f"text\n\n[OPTIONS: a | b {_KEPT}", "text\n\n"),
            (f"<thinking>plan\n\n{_KEPT}", ""),
            (f"one\n\n<thinking>{_TAIL}\n\nnext", ""),
            (f"{_BEGIN}\nVersion: 1\n\n{_KEPT}", ""),
            (f"{_BEGIN}\nabcd\n{_END}\n\n{_KEPT}", f"{_BEGIN}\nabcd\n{_END}\n\n"),
            (f"intro\n\n| a | b |\n|---|---|\n| 1 | 2 |\n{_KEPT}", "intro\n\n"),
            (f"{_TAIL}\n\n", ""),
        ],
    )
    def test_a_cut_falls_only_after_a_blank_line_with_nothing_open(self, text, head):
        cut = _early_cut(text)
        assert text[:cut] == head
        if cut:
            assert text[cut - 2 : cut] == "\n\n" and not text[cut].isspace()
            assert not _reply_construct_open(head) and head.count(_BEGIN) == head.count(_END)
        # So the two pieces, scanned alone, read as the whole text scanned once.
        assert _display_safe(text[:cut]) + _display_safe(text[cut:]) == _display_safe(text)

    def test_the_text_kept_in_hand_is_wider_than_any_scan_rule_that_joins_two_runs(self):
        reaches = [row["window"] + row["length"] for row in ROWS if "window" in row]
        assert reaches and max(reaches) < _EARLY_SCAN_REACH


class TestLongReplyShowsEarly:
    def test_a_long_reply_shows_before_the_turn_ends(self):
        async def scenario():
            rec, renderer, clock = await _started()
            text = _paragraphs(6)
            clock.t += 5
            await _feed(renderer, text)
            early = _appends(rec)
            assert len(early) == 1 and early[0].endswith("\n\n") and text.startswith(early[0])
            assert renderer.delivered_text == early[0]
            await renderer.on_done()
            # The finished message: the same text, in order, on one stream.
            assert "".join(_appends(rec)) == text == renderer.delivered_text
            assert [m for m, _ in rec.calls].count("start_stream") == 1

        asyncio.run(scenario())

    @pytest.mark.parametrize(("over", "calls"), [(0, _HELD), (1, _HELD[:3] + _HELD[2:])])
    def test_only_a_reply_over_the_narration_limit_is_sent_early(self, over, calls):
        async def scenario():
            rec, renderer, clock = await _started()
            text = ("x" * 370 + "\n\n") * 4
            text += "y" * (_NARRATION_MAX_CHARS + over - len(text))
            clock.t += 60
            await _feed(renderer, text)
            await renderer.on_done()
            assert [m for m, _ in rec.calls] == calls
            assert "".join(_appends(rec)) == text

        asyncio.run(scenario())

    def test_early_sends_keep_three_seconds_apart_and_from_the_turn_start(self):
        async def scenario():
            rec, renderer, clock = await _started()
            clock.t += 2.9
            await _feed(renderer, _paragraphs(6))
            assert _appends(rec) == [], "a reply that ends before 3 s is sent as today"
            clock.t += 0.1
            await renderer.on_text_chunk("\n\nnext ")
            assert len(_appends(rec)) == 1
            clock.t += 2.9
            await _feed(renderer, _paragraphs(6))
            assert len(_appends(rec)) == 1
            clock.t += 0.1
            await renderer.on_text_chunk("\n\nlast")
            assert len(_appends(rec)) == 2

        asyncio.run(scenario())

    @pytest.mark.parametrize(
        "changed", ["<thinking>aside</thinking>", "![chart](/tmp/chart.png)", _KEY, _PAIR]
    )
    def test_text_the_seal_would_change_is_held_to_the_end(self, changed):
        async def scenario():
            rec, renderer, clock = await _started()
            clock.t += 60
            await _feed(renderer, f"See {changed} here.\n\n" + _paragraphs(6))
            assert _appends(rec) == []
            await renderer.on_done()
            assert len(_appends(rec)) == 1
            assert _KEY not in _appends(rec)[0] and _SECRET[20:] not in _appends(rec)[0]

        asyncio.run(scenario())

    def test_a_key_id_and_its_secret_never_part_at_a_cut(self):
        # The id ends the text in hand; its secret comes with the next chunk.
        key_id, secret = _PAIR.split("\n\n")

        async def scenario():
            rec, renderer, clock = await _started()
            clock.t += 5
            await _feed(renderer, f"{_paragraphs(4)}\n\n{key_id}")
            assert len(_appends(rec)) == 1 and key_id not in _appends(rec)[0]
            clock.t += 5
            await _feed(renderer, f"\n\n{secret}\n\n{_paragraphs(4)}")
            assert len(_appends(rec)) == 1
            await renderer.on_done()
            assert _SECRET[20:] not in "".join(_appends(rec))

        asyncio.run(scenario())

    def test_an_open_thinking_block_is_no_distance_between_a_secret_and_its_key_id(self):
        async def scenario():
            rec, renderer, clock = await _started()
            text = (
                f"{_paragraphs(4)}\n\nIts secret is {_SECRET[:20]}**{_SECRET[20:]}**.\n\n"
                f"<thinking>{'x' * 560}\n\nnext"
            )
            await _feed(renderer, text)
            clock.t += 5
            await renderer.on_text_chunk(" ")
            await _feed(renderer, f"</thinking>Key id {aws_key_id()} is set.")
            await renderer.on_done()
            assert _SECRET[20:] not in "".join(_appends(rec))

        asyncio.run(scenario())

    def test_a_dying_turn_sends_the_unsent_rest_once(self):
        async def scenario():
            rec, renderer, clock = await _started()
            text = _paragraphs(6)
            clock.t += 5
            await _feed(renderer, text)
            await renderer.release_held_text()
            await renderer.release_held_text()
            assert "".join(_appends(rec)) == text == renderer.delivered_text

        asyncio.run(scenario())

    def test_a_refused_early_send_stays_held_and_is_not_tried_again(self):
        class _RefuseFirst(_RecSlack):
            refuse = 2  # the append and its retry after the rotation

            async def append_stream(self, channel, ts, text):
                self.refuse -= 1
                if self.refuse >= 0:
                    return False
                return await super().append_stream(channel, ts, text)

        async def scenario():
            rec, renderer, clock = await _started(_RefuseFirst())
            text = _paragraphs(6)
            for _ in range(3):
                clock.t += 5
                await _feed(renderer, text[: len(text) // 3])
                text = text[len(text) // 3 :]
            assert _appends(rec) == []
            await renderer.on_done()
            # Whole at the end, and no notice of lost text: none was lost.
            assert "".join(_appends(rec)).count("p0w0 ") == 1
            assert not [kw for m, kw in rec.calls if m == "post_message"]

        asyncio.run(scenario())

    def test_a_lost_stream_keeps_the_early_text_of_its_own_message_only(self):
        class _NoSecondStream(_RecSlack):
            async def start_stream(self, channel, thread_ts, **kw):
                starts = [m for m, _ in self.calls].count("start_stream")
                ts = await super().start_stream(channel, thread_ts, **kw)
                return ts if not starts else None

            async def append_stream(self, channel, ts, text):
                if [m for m, _ in self.calls].count("append_stream"):
                    return False  # only the first append lands
                return await super().append_stream(channel, ts, text)

        async def scenario():
            rec, renderer, clock = await _started(_NoSecondStream())
            text = _paragraphs(6)
            clock.t += 5
            await _feed(renderer, text)
            early = _appends(rec)
            assert len(early) == 1
            await renderer.on_done()
            # The edit replaces the message the early text is on, so it carries
            # the whole reply; that text is on no other message.
            updates = [kw["text"] for m, kw in rec.calls if m == "update_message"]
            assert updates and updates[-1] == text
            # The ledger counts the early paragraphs once, with the edit.
            assert renderer.delivered_text == text

        asyncio.run(scenario())


class TestLongTextBeforeAToolCall:
    """Each case drives the real TurnDriver: its redactor holds text across a call."""

    @staticmethod
    def _run(events):
        rec = _RecSlack()
        renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
        asyncio.run(TurnDriver(_Provider(events), renderer, approval_mode="auto").run("x"))
        details = [kw["details"] for m, kw in rec.calls if m == "append_task" and kw["details"]]
        return rec, "".join(_appends(rec)), details

    def test_its_paragraphs_are_the_reply_and_its_end_the_steps_note(self):
        plan, kept = _paragraphs(4), _paragraphs(1)  # the paragraph kept in hand
        rec, reply, details = self._run(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"{plan}\n\n{kept}\n\nLet me check."),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="a", title="gh issue list"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert reply == plan + "\n\nDone."
        assert details == [f"{kept}\n\nLet me check.\ngh issue list"]
        # The plan was on screen before the step opened.
        names = [m for m, _ in rec.calls]
        assert names.index("append_stream") < names.index("append_task")

    @pytest.mark.parametrize("secret_first", [False, True])
    def test_a_long_link_between_a_key_id_and_its_secret_is_no_distance(self, secret_first):
        # A link shows as its label, so its target puts nothing between the two.
        link, intro = f"https://example.org/{'a/' * 300}", "intro " * 300
        first, second = _SECRET[:20], _SECRET[20:]
        text = (
            f"{intro}Value {first}**{second}**.\n\n[x]({link}) {aws_key_id()}"
            if secret_first
            else f"{intro}{aws_key_id()}\n\n[{first}]({link}){second}."
        )
        rec, _, _ = self._run(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=text),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="a", title="gh issue list"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert second not in str(rec.calls)

    def test_text_with_no_blank_line_stays_whole_in_the_reply(self):
        # On a step it would be cut at the narration limit and the rest lost.
        words = " ".join(f"w{n:04d}" for n in range(500))
        _, reply, details = self._run(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=words),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="a", title="gh issue list"),
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert reply == words + "\n\nDone."
        assert details == ["gh issue list"]

    def test_a_turn_that_ends_on_the_call_shows_the_text_once(self):
        text = _paragraphs(5) + "\n\nRunning the last check now."
        _, reply, _ = self._run(
            [
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=text),
                AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="a", title="pytest"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
            ]
        )
        assert reply == text

    def test_early_text_before_the_cut_off_notice_keeps_older_narration_out(self):
        async def scenario():
            rec, renderer, clock = await _started()
            await renderer.on_text_chunk("Let me look.")
            await renderer.on_tool_call("a", "gh issue list")
            clock.t += 60
            text = _paragraphs(5)
            await _feed(renderer, text)
            clock.t += 60
            await renderer.on_text_chunk(f"\n\n{UNFINISHED_TURN_NOTICE}")
            await renderer.on_done()
            assert "".join(_appends(rec)) == f"{text}\n\n{UNFINISHED_TURN_NOTICE}"

        asyncio.run(scenario())
