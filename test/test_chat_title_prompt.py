"""The title prompts carry one set of title instructions, set in the instruction section."""

from __future__ import annotations

import re

import pytest

from kiro_crew.dashboard.chat_title_prompt import (
    DEFAULT_TITLE_INSTRUCTIONS,
    TITLE_MAX_CHARS,
    first_title_prompt,
    refresh_prompt,
)
from kiro_crew.label_guard import TITLE_MAX_UNSPACED_CHARS, TITLE_MAX_WORDS

_DELIMITER = "===== CONVERSATION TO NAME ====="
_TRANSCRIPT = "user: fix the dictation caret jump"
_CUSTOM_INSTRUCTIONS = "Sentence case, a leading verb, then {repo}."


def _first(instructions: str) -> str:
    return first_title_prompt(_TRANSCRIPT, instructions=instructions, ui_language="", truncation="")


def _refresh(instructions: str) -> str:
    return refresh_prompt(
        _TRANSCRIPT, "Dictation fix", instructions=instructions, ui_language="", truncation=""
    )


@pytest.mark.parametrize("build", [_first, _refresh], ids=["first", "refresh"])
class TestTitleInstructions:
    def test_the_instructions_sit_before_the_transcript_ahead_of_the_control_words(self, build):
        head, transcript = build(_CUSTOM_INSTRUCTIONS).split(_DELIMITER, 1)
        assert _CUSTOM_INSTRUCTIONS in head
        assert _CUSTOM_INSTRUCTIONS not in transcript
        control_word = "SKIP" if build is _first else "KEEP"
        assert head.index(_CUSTOM_INSTRUCTIONS) < head.index(f"exactly {control_word}")

    def test_custom_instructions_replace_the_built_in_ones(self, build):
        assert DEFAULT_TITLE_INSTRUCTIONS in build(DEFAULT_TITLE_INSTRUCTIONS)
        assert DEFAULT_TITLE_INSTRUCTIONS not in build(_CUSTOM_INSTRUCTIONS)

    def test_the_reply_limits_follow_custom_instructions(self, build):
        head = build(_CUSTOM_INSTRUCTIONS).split(_DELIMITER, 1)[0]
        limits = head[head.index(_CUSTOM_INSTRUCTIONS) :]
        for limit in (TITLE_MAX_WORDS, TITLE_MAX_UNSPACED_CHARS, TITLE_MAX_CHARS):
            assert re.search(rf"\b{limit}\b", limits)


class TestUnspacedLanguages:
    def test_custom_instructions_meet_no_built_in_length_under_a_ui_language(self):
        localized = first_title_prompt(
            _TRANSCRIPT, instructions=_CUSTOM_INSTRUCTIONS, ui_language="ja", truncation=""
        )
        assert "BCP-47 tag ja" in localized
        assert "3-6" not in localized and "4-14" not in localized
