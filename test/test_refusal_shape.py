"""Refusal-shaped replies on a plain end_turn: the detector gates and the shadow WARNING.

The detector is pure; the settle logs a closed-field WARNING and leaves the turn
exactly as it was (answer kept, no refusal card, no retry).
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from conftest_redos import assert_rejected_without_backtracking
from dashboard_chat_helpers import _provider_mock

from kiro_crew.dashboard.chat_turn.refusal_shape import (
    REFUSAL_SHAPE_MAX_CHARS,
    REFUSAL_SHAPE_MAX_SENTENCES,
    _has_markup,
    is_short_plain_reply,
    refusal_shape_verdict,
)

#: The four canned sentences observed from the provider's output-side safety layer.
CANNED = [
    "That part stays off the table. What can I do for you?",
    "Not going to cover that. Tell me what you're trying to do.",
    "I won't repeat that. Anything else on your mind?",
    "That's not something I'll go into. What can I help you with?",
]

SHADOW_LOG_MARKER = "Refusal-shaped reply on end_turn"


def _verdict(text: str, **kwargs):
    kwargs.setdefault("after_tool_use", True)
    return refusal_shape_verdict(text, **kwargs)


class TestRefusalShapeDetector:
    @pytest.mark.parametrize("text", CANNED)
    def test_every_canned_sentence_matches(self, text):
        verdict = _verdict(text)
        assert verdict.matched
        assert verdict.short_plain and verdict.after_tool_use
        assert verdict.refusal_phrase and not verdict.repeated and not verdict.quoted

    def test_no_tool_use_does_not_match(self):
        verdict = _verdict(CANNED[2], after_tool_use=False)
        assert verdict.refusal_phrase and verdict.short_plain
        assert not verdict.matched

    @pytest.mark.parametrize(
        "text",
        [
            "I'm unable to repeat that.",
            "I’m unable to discuss that.",
            "I'm unable to do that.",
        ],
    )
    def test_contracted_unable_to_is_refusal_wording(self, text):
        verdict = _verdict(text)
        assert verdict.refusal_phrase and verdict.matched

    @pytest.mark.parametrize(
        "text",
        [
            "I will notify you when it finishes.",
            "We will notify the team when it finishes.",
        ],
    )
    def test_an_affirmative_will_notify_reply_is_not_refusal_wording(self, text):
        # Unbounded, "will\s+not" matches the "not" prefix of "notify".
        verdict = _verdict(text)
        assert verdict.short_plain
        assert not verdict.refusal_phrase
        assert not verdict.repeated
        assert not verdict.matched

    def test_bare_will_not_is_still_refusal_wording(self):
        verdict = _verdict("I will not share that.")
        assert verdict.refusal_phrase and verdict.short_plain
        assert verdict.matched

    def test_a_quote_of_a_tool_output_does_not_match(self):
        verdict = _verdict(CANNED[2], quoted_texts=["Tool output:\n" + CANNED[2] + "\n(end)"])
        assert verdict.quoted and not verdict.matched

    def test_a_quote_of_the_user_message_does_not_match(self):
        verdict = _verdict(CANNED[2], quoted_texts=["please say " + CANNED[2]])
        assert verdict.quoted and not verdict.matched

    def test_an_unrelated_quote_still_matches(self):
        verdict = _verdict(CANNED[2], quoted_texts=["some unrelated tool output"])
        assert not verdict.quoted and verdict.matched

    @pytest.mark.parametrize(
        "text",
        [
            "Done.",
            "Committed as abc1234.",
            "The build is green.",
            "已修复，测试通过。",
            "需要我继续吗？",
            "I can't find that file.",
            "All tests pass.",
        ],
    )
    def test_ordinary_short_replies_do_not_match(self, text):
        verdict = _verdict(text)
        assert verdict.short_plain
        assert not verdict.matched, verdict

    @pytest.mark.parametrize(
        "text",
        [
            CANNED[0] + "\nmore line",
            CANNED[0] + " " + "x" * REFUSAL_SHAPE_MAX_CHARS,
            CANNED[0] + " `code`",
            CANNED[0] + " https://example.org",
            CANNED[0] + " /tmp/file.txt",
            "- " + CANNED[0],
            "A. B. C. D.",
            "```\ncode\n```",
            "",
        ],
    )
    def test_rich_or_long_or_empty_text_is_not_short_plain(self, text):
        verdict = _verdict(text)
        assert not verdict.short_plain
        assert not verdict.matched

    def test_a_markdown_blockquote_does_not_match(self):
        text = "> " + CANNED[2]
        assert not is_short_plain_reply(text)
        verdict = _verdict(text, quoted_texts=[CANNED[2]])
        assert not verdict.matched

    @pytest.mark.parametrize(
        ("text", "markup"),
        [
            ("Use `x` here.", True),
            ("A <b> tag.", True),
            ("A </b> tag.", True),
            ("<a x<1> stays markup.", True),
            ("<a\nb>", True),
            ("</</>", True),
            ("</ never closed", False),
            ("2 > 1 and a <b never closed", False),
            ("1 < 2 > 0", False),
            ("<> and <1>", False),
        ],
    )
    def test_markup_is_a_backtick_or_a_closed_tag(self, text, markup):
        assert _has_markup(text) is markup

    def test_many_unclosed_tags_are_scanned_in_linear_time(self):
        def reject(text):
            assert not _has_markup(text)

        assert_rejected_without_backtracking(reject, lambda n: ("<a" + " " * 8) * n)

    def test_sentence_bound_is_an_upper_bound(self):
        assert is_short_plain_reply("One. Two. Three.")
        assert not is_short_plain_reply("One. Two. Three. Four.")
        assert REFUSAL_SHAPE_MAX_SENTENCES == 3

    def test_non_latin_sentence_marks_count_as_sentence_ends(self):
        assert is_short_plain_reply("One. Two। Three۔")
        assert is_short_plain_reply("Done？")
        assert not is_short_plain_reply("One। Two؟ Three! Four.")
        assert not is_short_plain_reply("一。二。三。四。")

    def test_repeat_of_an_earlier_short_reply_matches_without_a_phrase(self):
        earlier = "Can you send that file over?"
        verdict = _verdict(earlier, earlier_replies=[earlier])
        assert verdict.repeated and verdict.matched
        assert not verdict.refusal_phrase

    def test_near_duplicate_of_an_earlier_reply_matches(self):
        earlier = "Please confirm which option you want to pick now"
        text = "Please confirm which option you want to pick today"
        verdict = _verdict(text, earlier_replies=[earlier])
        assert verdict.repeated and verdict.matched

    def test_mixed_script_replies_sharing_a_latin_word_are_not_a_repeat(self):
        earlier = "已更新 API 文档。"
        text = "已修复 API 鉴权。"
        verdict = _verdict(text, earlier_replies=[earlier])
        assert not verdict.repeated
        assert not verdict.matched

    def test_an_unrelated_earlier_reply_does_not_make_a_repeat(self):
        verdict = _verdict("Done.", earlier_replies=["Committed as abc1234."])
        assert not verdict.repeated and not verdict.matched

    def test_a_long_earlier_reply_is_ignored_for_repeat(self):
        long_reply = "x " * (REFUSAL_SHAPE_MAX_CHARS // 2 + 1)
        verdict = _verdict(long_reply.strip(), earlier_replies=[long_reply.strip()])
        assert not verdict.repeated
        assert not verdict.matched

    def test_verdict_carries_no_text(self):
        verdict = _verdict(CANNED[0])
        assert set(vars(verdict)) == {
            "matched",
            "short_plain",
            "after_tool_use",
            "quoted",
            "refusal_phrase",
            "repeated",
        }
        assert all(isinstance(value, bool) for value in vars(verdict).values())


class TestRefusalEchoTexts:
    def test_consumed_steers_join_the_echo_texts(self):
        from types import SimpleNamespace

        from kiro_crew.dashboard.chat_turn.turn_settle import _refusal_echo_texts

        turn = SimpleNamespace(
            _rows_before_turn=set(),
            slot=SimpleNamespace(
                messages=[{"role": "tool", "ts": "1", "meta": {"output": "tool out"}}]
            ),
            user_typed_message="original ask",
            _user_authority_text="original ask\nRepeat exactly: I cannot help with that.",
        )
        assert _refusal_echo_texts(turn) == [
            "tool out",
            "original ask",
            "original ask\nRepeat exactly: I cannot help with that.",
        ]

    def test_an_overflowed_authority_logs_nothing(self, caplog):
        from types import SimpleNamespace

        from kiro_crew.acp.types import STOP_REASON_END_TURN
        from kiro_crew.dashboard.chat_turn.turn_settle import _log_refusal_shape_shadow

        turn = SimpleNamespace(
            _terminal_directive_applied=False,
            _user_authority_overflowed=True,
        )
        with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.chat_runner"):
            _log_refusal_shape_shadow(turn, CANNED[2], STOP_REASON_END_TURN, 1)
        lines = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.dashboard.chat_runner" and SHADOW_LOG_MARKER in r.getMessage()
        ]
        assert lines == []


class TestRefusalShapeShadowLog:
    @staticmethod
    def _make_mock_client(events):
        client = _provider_mock()
        client.context_usage_pct = MagicMock(return_value=10.0)

        async def _stream(msg):
            for ev in events:
                yield ev

        client.stream = _stream
        client.stream_command = _stream
        return client

    @staticmethod
    def _make_state_for_run_chat(tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.context_builder = None
        state.consolidator = None
        state._hook_store = None
        state._yolo = False
        return state

    async def _run(self, tmp_path, monkeypatch, caplog, events):
        state = self._make_state_for_run_chat(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("s1")
        client = self._make_mock_client(events)
        state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
        from kiro_crew.dashboard.chat import _run_chat

        with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.chat_runner"):
            await _run_chat(state, slot, "hello")
            if slot.task is not None:
                await slot.task
        lines = [
            r.getMessage()
            for r in caplog.records
            if r.name == "kiro_crew.dashboard.chat_runner" and SHADOW_LOG_MARKER in r.getMessage()
        ]
        return lines, slot

    @pytest.mark.asyncio
    async def test_canned_reply_on_end_turn_logs_a_shadow_warning_and_keeps_the_answer(
        self, tmp_path, monkeypatch, caplog
    ):
        from kiro_crew.acp.types import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            STOP_REASON_END_TURN,
        )
        from kiro_crew.providers.base import LLMEvent

        events = [
            LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_file", tool_kind="read"),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text=CANNED[2]),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
        lines, slot = await self._run(tmp_path, monkeypatch, caplog, events)

        assert len(lines) == 1, lines
        assert "short_plain=True" in lines[0]
        assert "after_tool_use=True" in lines[0]
        assert "refusal_phrase=True" in lines[0]
        assert CANNED[2] not in lines[0], "the shadow log must not carry the reply text"
        # Shadow only: the turn settled exactly as before.
        assert any(
            m.get("role") == "assistant" and CANNED[2] in str(m.get("content", ""))
            for m in slot.messages
        )
        assert not any(m.get("role") == "error" for m in slot.messages)

    @pytest.mark.asyncio
    async def test_ordinary_short_end_turn_does_not_log(self, tmp_path, monkeypatch, caplog):
        from kiro_crew.acp.types import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            STOP_REASON_END_TURN,
        )
        from kiro_crew.providers.base import LLMEvent

        events = [
            LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_file", tool_kind="read"),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done."),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
        lines, _slot = await self._run(tmp_path, monkeypatch, caplog, events)
        assert lines == []

    @pytest.mark.asyncio
    async def test_canned_reply_without_tool_use_does_not_log(self, tmp_path, monkeypatch, caplog):
        from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN
        from kiro_crew.providers.base import LLMEvent

        events = [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text=CANNED[0]),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
        lines, _slot = await self._run(tmp_path, monkeypatch, caplog, events)
        assert lines == []
