"""A Slack task card titled with a tool's purpose is one bounded line.

Slack shows a collapsed card's title on one line, and the renderer appends
the elapsed time (``⏱ 1m 30s``) to the end of that same string: a purpose
longer than a line, or one with a line break, pushes the timer out of sight.
The purpose takes the same cut a raw-command label does
(``format_raw_command``: first line, word boundary, ``…``), in the channel
renderer, the native handler's stream and the dashboard's Slack mirror alike,
and the cut runs after redaction so it never leaves a partial key the
redactor cannot match.
"""

from __future__ import annotations

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from test_slack_renderer import _FakeClock, _RecSlack  # noqa: E402

import kiro_crew.dashboard.chat_runner  # noqa: E402,F401  (binds tool_rows' runtime names)
from kiro_crew.dashboard.chat_turn.tool_rows import _mirror_step_title  # noqa: E402
from kiro_crew.slack.renderer import SlackRenderer  # noqa: E402
from kiro_crew.testing.synthetic_credentials import github_classic  # noqa: E402
from kiro_crew.tool_call_title import MAX_RAW_TITLE_CHARS  # noqa: E402

LONG_PURPOSE = (
    "Check whether the nightly export finished and, if it did, compare the row "
    "counts of every table it wrote against the source database before anyone "
    "reads the report\nThen post the differences to the thread"
)
SHORT_PURPOSE = "Check the build"
SHORT_TWO_LINES = "Check the build\nThen post the result"
SHORT_TWO_LINES_CUT = "Check the build …"


def _card_titles(rec: _RecSlack) -> list[str]:
    return [kw["title"] for m, kw in rec.calls if m == "append_task"]


def _renderer(rec: _RecSlack, now=None) -> SlackRenderer:
    return SlackRenderer(rec, "C1", "t1", reactions_enabled=False, now=now)


def _assert_one_bounded_line(title: str) -> None:
    assert "\n" not in title, title
    # ``first + " …"`` for a short first line with more lines after it.
    assert len(title) <= MAX_RAW_TITLE_CHARS + 2, title
    assert title.endswith("…"), title


def _purpose_with_a_key_across_the_cut() -> tuple[str, str]:
    """A purpose whose markup-split key straddles the 80-character cut.

    The lead has no space in its first 37 characters, so the word-boundary
    search finds none and the cut falls inside the key: a cut taken before the
    display redaction would hand the sink a key fragment it cannot match.
    """
    key = github_classic()
    purpose = f"{'x' * 37} {key[:10]}**{key[10:]}** and then post the result"
    return purpose, key


class TestChannelCardTitle:
    def test_a_long_two_line_purpose_titles_the_card_as_one_cut_line(self):
        assert len(LONG_PURPOSE) > 200 and "\n" in LONG_PURPOSE
        rec = _RecSlack()
        renderer = _renderer(rec)
        asyncio.run(renderer.on_tool_call("a", "Running: shell", "execute", LONG_PURPOSE))
        titles = _card_titles(rec)
        assert titles, rec.calls
        _assert_one_bounded_line(titles[0])
        assert titles[0].startswith("Check whether the nightly export finished")

    def test_a_short_first_line_with_more_lines_keeps_only_the_first(self):
        rec = _RecSlack()
        renderer = _renderer(rec)
        asyncio.run(renderer.on_tool_call("a", "Running: shell", "execute", SHORT_TWO_LINES))
        assert _card_titles(rec) == [SHORT_TWO_LINES_CUT]

    def test_the_elapsed_suffix_rides_on_the_cut_title(self):
        rec = _RecSlack()
        # Clock reads: the tool's start, then its close 90 s later.
        renderer = _renderer(rec, now=_FakeClock([1000.0, 1090.0]))
        asyncio.run(renderer.on_tool_call("a", "Running: shell", "execute", LONG_PURPOSE))
        asyncio.run(renderer._finalize_active_task())
        closed = _card_titles(rec)[-1]
        head, _, elapsed = closed.rpartition("  ")
        assert elapsed.startswith("⏱"), closed
        _assert_one_bounded_line(head)

    def test_a_short_one_line_purpose_is_unchanged(self):
        rec = _RecSlack()
        renderer = _renderer(rec)
        asyncio.run(renderer.on_tool_call("a", "Running: shell", "execute", SHORT_PURPOSE))
        assert _card_titles(rec) == [SHORT_PURPOSE]

    def test_a_key_the_cut_would_split_is_redacted_whole_first(self):
        purpose, key = _purpose_with_a_key_across_the_cut()
        rec = _RecSlack()
        renderer = _renderer(rec)
        asyncio.run(renderer.on_tool_call("a", "Running: shell", "execute", purpose))
        title = _card_titles(rec)[0]
        assert key[10:20] not in title and key[:10] not in title, title
        _assert_one_bounded_line(title)


class TestNativeStreamCardTitle:
    @staticmethod
    def _answer():
        from conftest import MockSlackClient
        from kiro_crew.slack.handler_runtime.stream import _AnswerStream

        slack = MockSlackClient()
        answer = _AnswerStream(
            slack,
            "C1",
            "1700.1",
            team_id="T1",
            user_id="U1",
            channel_activation=None,
            show_thinking=False,
        )
        answer.use_slack_stream, answer.stream_ts = True, "1700.2"
        return slack, answer

    @staticmethod
    def _titles(slack) -> list[str]:
        return [a["title"] for kind, a in slack.actions if kind == "append_task"]

    @pytest.mark.asyncio
    async def test_a_long_two_line_purpose_titles_the_card_as_one_cut_line(self):
        from kiro_crew.providers.base import LLMEvent

        slack, answer = self._answer()
        await answer.on_tool_call(
            LLMEvent(kind="tool_call", title="Running: shell", tool_purpose=LONG_PURPOSE)
        )
        titles = self._titles(slack)
        assert titles, slack.actions
        _assert_one_bounded_line(titles[0])
        assert titles[0].startswith("Check whether the nightly export finished")

    @pytest.mark.asyncio
    async def test_a_short_one_line_purpose_is_unchanged(self):
        from kiro_crew.providers.base import LLMEvent

        slack, answer = self._answer()
        await answer.on_tool_call(
            LLMEvent(kind="tool_call", title="Running: shell", tool_purpose=SHORT_PURPOSE)
        )
        assert self._titles(slack) == [SHORT_PURPOSE]


class TestMirrorStepTitle:
    @staticmethod
    def _event(purpose: str) -> SimpleNamespace:
        return SimpleNamespace(
            tool_purpose=purpose,
            title="shell",
            tool_kind="execute",
            tool_input="",
            is_shell=True,
            tool_name="",
            mcp_server_name="",
        )

    def test_a_long_two_line_purpose_is_one_cut_line(self):
        title = _mirror_step_title(self._event(LONG_PURPOSE))
        _assert_one_bounded_line(title)
        assert title.startswith("Check whether the nightly export finished")

    def test_a_short_first_line_with_more_lines_keeps_only_the_first(self):
        assert _mirror_step_title(self._event(SHORT_TWO_LINES)) == SHORT_TWO_LINES_CUT

    def test_a_short_one_line_purpose_is_unchanged(self):
        assert _mirror_step_title(self._event(SHORT_PURPOSE)) == SHORT_PURPOSE
