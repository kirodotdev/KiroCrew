"""Tests for auto-title prompt construction (chat_title._build_title_prompt)."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import unicodedata
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from named_cases_helpers import named_cases

from kiro_crew.acp.transport_errors import AcpTimeoutError
from kiro_crew.acp.types import STOP_REASON_END_TURN, STOP_REASON_STALE_RECOVER
from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.chat_title import (
    _TITLE_LINE_BUDGET,
    _TITLE_LINE_MIN_KEEP,
    _TITLE_SOURCE_SCAN_LIMIT,
    _TITLE_TEXT_LIMIT,
    _TITLE_TRUNCATION_MARKER,
    _TITLE_TRUNCATION_NOTE,
    _build_refresh_prompt,
    _build_title_prompt,
    _looks_like_prose,
    _message_attachment_paths,
    _title_text,
    _validate_title_reply,
)
from kiro_crew.dashboard.chat_title_attachments import (
    _TITLE_MAX_ATTACHMENT_FILES,
    _TITLE_MAX_ATTACHMENT_PATH_LENGTH,
)
from kiro_crew.dashboard.chat_title_prompt import TITLE_MAX_CHARS
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.label_guard import TITLE_MAX_WORDS
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, EVENT_TEXT_CHUNK
from kiro_crew.testing.wait import await_until

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


def test_prompt_isolates_and_delimits_transcript():
    """The title prompt must instruct the model to name ONLY the delimited
    transcript and ignore residual session history — the shared _bg session
    retains a sibling session's context between recycles, which
    bled into titles."""
    msgs = [
        {"role": "user", "content": "Update the doc refs to bullseye Set a goal"},
        {"role": "assistant", "content": "Done — the icon is the lucide Goal component."},
    ]
    prompt = _build_title_prompt(msgs)
    assert prompt is not None

    # Isolation instruction present.
    assert "ignore any earlier conversation" in prompt

    # Transcript is fenced and lands strictly between the delimiters.
    assert "===== CONVERSATION TO NAME =====" in prompt
    assert "===== END CONVERSATION =====" in prompt
    body = prompt.split("===== CONVERSATION TO NAME =====", 1)[1].split(
        "===== END CONVERSATION =====", 1
    )[0]
    assert "Update the doc refs" in body
    assert "lucide Goal component" in body


def test_prompt_none_when_no_usable_messages():
    """Contract preserved: empty or non-user/assistant messages yield None."""
    assert _build_title_prompt([]) is None
    assert _build_title_prompt([{"role": "system", "content": "x"}]) is None


def test_prompt_strips_image_attachment_before_truncation():
    """A long upload path must not crowd the user's request out of the prompt."""
    attachment = f"![image](/Users/example/.kirocrew/uploads/{'a' * 240}.jpg)"
    prompt = _build_title_prompt(
        [{"role": "user", "content": f"{attachment}\n\ncreating titles is failing"}]
    )

    assert prompt is not None
    assert "creating titles is failing" in prompt
    assert "![image]" not in prompt
    assert "/uploads/" not in prompt


def test_prompt_strips_image_attachment_with_parentheses():
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": "![image](/tmp/screenshot(1).jpg)\n\nfix title generation",
            }
        ]
    )

    assert prompt is not None
    assert "fix title generation" in prompt
    assert "screenshot" not in prompt
    assert ".jpg)" not in prompt


def test_prompt_strips_non_image_attachment_before_truncation():
    attachment = f"[attached_file 1] /Users/example/uploads/{'a' * 240}.txt"
    prompt = _build_title_prompt([{"role": "user", "content": f"{attachment}\nreview this config"}])

    assert prompt is not None
    assert "review this config" in prompt
    assert "attached_file" not in prompt
    assert "/uploads/" not in prompt


def test_prompt_substitutes_attachment_name_from_metadata():
    """The NAME survives; the directory path does not.

    A bare space in place of the marker and path leaves an
    attachment-only or attachment-dominated message with no topic, so
    the titling model answered SKIP. The basename is the topic, so it is kept --
    the full path is still stripped.
    """
    path = "/Users/example/uploads/quarterly report final.txt"
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": f"[attached_file 1] {path}\nsummarize the findings",
                "meta": {"files": [path]},
            }
        ]
    )

    assert prompt is not None
    assert "summarize the findings" in prompt
    assert "quarterly report final.txt" in prompt, "the attachment name is the topic"
    assert "/Users/example/uploads" not in prompt, "the directory path must not leak"
    assert "attached_file" not in prompt


def test_multi_attachment_message_keeps_a_titleable_sentence():
    """`compare A and B` must not collapse to `compare and`."""
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": "compare [attached_file 1] /a/x.txt and [attached_file 2] /b/y.txt",
                "meta": {"files": ["/a/x.txt", "/b/y.txt"]},
            }
        ]
    )

    assert prompt is not None
    assert "x.txt" in prompt and "y.txt" in prompt
    assert "compare" in prompt


def test_colliding_attachment_names_are_disambiguated():
    """Three `report.pdf` would read as `report.pdf and report.pdf`."""
    files = ["/q3/report.pdf", "/q4/report.pdf"]
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": "diff [attached_file 1] /q3/report.pdf vs [attached_file 2] /q4/report.pdf",
                "meta": {"files": files},
            }
        ]
    )

    assert prompt is not None
    assert "q3/report.pdf" in prompt
    assert "q4/report.pdf" in prompt


def test_attachment_label_budget_is_bounded():
    """Many deep attachments must not crowd out the user's own words."""
    files = [f"/very/deep/directory/tree/file-number-{i:02d}.txt" for i in range(20)]
    markers = " ".join(f"[attached_file {i + 1}] {p}" for i, p in enumerate(files))
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": f"{markers} please summarize everything",
                "meta": {"files": files},
            }
        ]
    )

    assert prompt is not None
    assert "please summarize everything" in prompt, "user text must survive the labels"
    # Budget is 80 chars total; 20 labels of ~22 chars each would be ~440.
    assert prompt.count("file-number-") <= 4


def test_prompt_strips_non_image_attachment_path_with_spaces_from_metadata():
    path = "/Users/example/uploads/quarterly report final.txt"
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": f"[attached_file 1] {path}\nsummarize the findings",
                "meta": {"files": [path]},
            }
        ]
    )

    assert prompt is not None
    assert "summarize the findings" in prompt
    assert "/Users/example/uploads" not in prompt


def test_title_text_bounds_source_scanning():
    content = "describe this " + ("x" * _TITLE_SOURCE_SCAN_LIMIT) + " SECRET_TAIL"

    sanitized = _title_text(content)

    assert "describe this" in sanitized
    assert "SECRET_TAIL" not in sanitized
    assert len(sanitized) <= _TITLE_TEXT_LIMIT


def test_prompt_strips_multiple_near_limit_attachments_before_text_cap():
    paths = [
        f"/tmp/{index}-" + ("x" * (_TITLE_MAX_ATTACHMENT_PATH_LENGTH - 12)) + ".txt"
        for index in range(1, 6)
    ]
    content = "\n".join(
        [
            *(f"[attached_file {index}] {path}" for index, path in enumerate(paths, 1)),
            "summarize the quarterly findings",
        ]
    )

    prompt = _build_title_prompt([{"role": "user", "content": content, "meta": {"files": paths}}])

    assert prompt is not None
    assert "summarize the quarterly findings" in prompt
    assert "attached_file" not in prompt
    assert "/tmp/" not in prompt


def test_attachment_metadata_is_bounded_without_shifting_indices():
    files: list[object] = [
        "/tmp/first.txt",
        42,
        "x" * (_TITLE_MAX_ATTACHMENT_PATH_LENGTH + 1),
        *(f"/tmp/{index}.txt" for index in range(_TITLE_MAX_ATTACHMENT_FILES)),
    ]

    paths = _message_attachment_paths({"meta": {"files": files}})

    assert len(paths) == _TITLE_MAX_ATTACHMENT_FILES
    assert paths[:4] == ("/tmp/first.txt", "", "", "/tmp/0.txt")


def test_prompt_strips_mixed_attachments_and_keeps_caption():
    prompt = _build_title_prompt(
        [
            {
                "role": "user",
                "content": (
                    "![image](/tmp/screenshot.png)\n\n"
                    "compare these outputs\n"
                    "[attached_file 1] /tmp/results.csv"
                ),
            }
        ]
    )

    assert prompt is not None
    assert "compare these outputs" in prompt
    assert "screenshot.png" not in prompt
    # No `meta` on this message, so the label comes from the whitespace-scan
    # fallback. The name is kept (it is the topic); images stay dropped because
    # they carry no textual topic.
    assert "results.csv" in prompt
    assert "/tmp/results.csv" not in prompt


def test_prompt_preserves_escaped_and_code_quoted_markdown_images():
    content = r"\![image](/tmp/literal.png) and `![image](/tmp/example.png)`"
    prompt = _build_title_prompt([{"role": "user", "content": content}])

    assert prompt is not None
    assert r"\![image](/tmp/literal.png)" in prompt
    assert "`![image](/tmp/example.png)`" in prompt


def test_prompt_none_for_attachment_only_message():
    assert (
        _build_title_prompt([{"role": "user", "content": "![image](/tmp/screenshot.jpg)"}]) is None
    )


# ── Prose/refusal rejection (pasted URL made the model narrate its denial) ──


def test_prompt_forbids_fetching_and_forbids_explaining():
    """The naming agent must be told the transcript is data, links are not to be
    opened, and a refusal sentence is never an acceptable reply."""
    prompt = _build_title_prompt(
        [{"role": "user", "content": "this is the launch blog https://example.com/Intro-Kiro-Crew"}]
    )
    assert prompt is not None
    lowered = prompt.lower()
    assert "do not use any tool" in lowered
    assert "fetch" in lowered
    assert "never explain" in lowered


def test_refusal_reply_is_rejected_as_prose():
    """The exact observed failure: a pasted Quip URL produced a refusal sentence
    that was persisted as the session name."""
    assert _looks_like_prose(
        "I cannot access external URLs like Quip documents. Based solely on the message content"
    )


@pytest.mark.parametrize(
    "reply",
    [
        *named_cases(
            "test_prose_replies_rejected",
            "reply",
            [
                "I can't fetch that link",
                "I'm unable to open the document",
                "Sorry, I don't have access to that page",
                "Unfortunately the URL is not reachable",
                "As an AI I cannot browse",
                "Unable to retrieve the blog post",
                "Here's a title for your conversation",
                "It looks like you shared a link",
                "Kiro Crew launch blog. Review requested",
                "A very long reply that keeps going and going well past any real session title length",
            ],
        ),
        *named_cases(
            "test_unspaced_script_prose_rejected",
            "reply",
            [
                # A refusal in an unspaced script is ONE word by str.split, so only the
                # character ceiling / wide terminator can catch it.
                "抱歉，我无法访问这个外部链接，因此无法根据它来命名这个会话",
                "我无法打开该文档。请提供更多上下文信息",
                "申し訳ありませんが、外部のURLにはアクセスできません。会話の名前を付けられません",
                "这是一个会话标题。另外还有一句话",
            ],
        ),
    ],
)
def test_prose_replies_are_rejected(reply):
    assert _looks_like_prose(reply)


@pytest.mark.parametrize(
    "reply",
    [
        *named_cases(
            "test_real_titles_accepted",
            "reply",
            [
                "Kiro Crew launch blog",
                "Node.js upgrade plan",
                "Ship v1.2 to prod",
                "Fix title generation bug",
                "Quip doc review",
                "Ideas for the roadmap",
                "SKIP",
            ],
        ),
        *named_cases(
            "test_unspaced_script_titles_accepted",
            "reply",
            [
                "修复会话标题语言",
                "升级 Node 到 24",
                "修复 PrivacyPanel 的动态键",
                "チャットタイトルの言語設定",
                "แก้ไขภาษาของชื่อแชท",
            ],
        ),
    ],
)
def test_real_titles_are_accepted(reply):
    assert not _looks_like_prose(reply)


def test_prompt_windows_the_opening_head():
    """Initial titling reads the OPENING turns — the head slice is the other
    half of the invariant _TITLE_PROMPT_WINDOW asserts (the refresh prompt and
    the manual regenerate endpoint read the tail)."""
    messages = [{"role": "user", "content": f"topic-{i} discussion"} for i in range(30)]
    prompt = _build_title_prompt(messages)
    assert prompt is not None
    assert "topic-0 " in prompt
    assert "topic-9 " in prompt
    assert "topic-29" not in prompt, "recent tail must be windowed out"


def test_empty_reply_is_not_treated_as_prose():
    """Empty/whitespace replies are already handled by the SKIP branch; the
    prose guard must not claim them."""
    assert not _looks_like_prose("")
    assert not _looks_like_prose("   ")


@pytest.mark.asyncio
async def test_generate_title_discards_prose_reply(monkeypatch):
    """End-to-end on the generation path: a refusal reply must surface as "" so
    the caller falls back instead of persisting the sentence as a title."""

    async def _fake_oneliner(*_a, **_kw):
        return "I cannot access external URLs like Quip documents. Based solely on the message"

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    title = await chat_title._generate_title_via_kiro(
        SimpleNamespace(sessions=SimpleNamespace()),
        [{"role": "user", "content": "this is the launch blog https://example.com/Intro"}],
    )
    assert title == ""


@pytest.mark.asyncio
async def test_title_calls_are_stamped_as_chat_titles(monkeypatch):
    """A new title and a refreshed one both write a ``bg:chat_title`` spend row,
    which the Spend tab files under its titles kind."""
    seen: list[str] = []

    async def _fake_oneliner(*_a, **kw):
        seen.append(kw["sel_source"])
        return "Kiro Crew launch blog"

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    state = SimpleNamespace(sessions=SimpleNamespace())
    msgs = [{"role": "user", "content": "this is the launch blog https://example.com/Intro"}]
    await chat_title._generate_title_via_kiro(state, msgs)
    await chat_title._generate_refreshed_title(state, msgs, "Old title")
    assert seen == ["chat_title", "chat_title"]


@pytest.mark.asyncio
async def test_generate_title_keeps_real_reply(monkeypatch):
    """Revert guard: the same path must still return a well-formed title."""

    async def _fake_oneliner(*_a, **_kw):
        return "Kiro Crew launch blog"

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    title = await chat_title._generate_title_via_kiro(
        SimpleNamespace(sessions=SimpleNamespace()),
        [{"role": "user", "content": "this is the launch blog https://example.com/Intro"}],
    )
    assert title == "Kiro Crew launch blog"


@pytest.mark.asyncio
async def test_manual_title_falls_back_to_the_opening_message_when_the_model_fails(monkeypatch):
    async def _model_down(*_a, **_kw):
        raise TimeoutError("titling model timed out")

    async def _no_key(_key):
        return ""

    monkeypatch.setattr(chat_title, "_generate_title_via_kiro", _model_down)
    monkeypatch.setattr(chat_title, "_ticket_key_if_enabled", _no_key)
    slot = _ChatSlot("s")
    slot.messages.append({"role": "user", "content": "plan the launch blog"})

    title = await chat_title.generate_manual_title(SimpleNamespace(), slot)

    assert title == chat_title._fallback_title_from_messages(slot.messages)
    assert title


@pytest.mark.asyncio
async def test_discarded_prose_is_redacted_before_it_is_logged(monkeypatch, caplog):
    """A refusal can quote the user's message back, credentials included.

    The discard path logs what it threw away, so both redactors must run BEFORE
    that log line -- otherwise a pasted secret reaches the gateway log through
    the model's own narration. Stubbing the redactors to a sentinel proves the
    ordering rather than the redactors' own patterns.
    """
    secret = "AKIAIOSFODNN7EXAMPLE"

    async def _fake_oneliner(*_a, **_kw):
        return f"I cannot access that URL. The message contained {secret} so I stopped"

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    monkeypatch.setattr(
        chat_title, "redact_exfiltration_urls", lambda s: (s.replace(secret, "<URLRED>"), False)
    )
    monkeypatch.setattr(
        chat_title, "redact_credentials", lambda s: (s.replace(secret, "<CREDRED>"), False)
    )

    with caplog.at_level(logging.INFO, logger=chat_title.logger.name):
        title = await chat_title._generate_title_via_kiro(
            SimpleNamespace(sessions=SimpleNamespace()),
            [{"role": "user", "content": f"look at https://example.com/?k={secret}"}],
        )

    assert title == ""
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "discarding" in logged
    assert secret not in logged
    assert "<URLRED>" in logged


# ── Title language follows the workspace UI language ──


def _msgs():
    return [{"role": "user", "content": "帮我修复会话标题的语言"}]


def test_prompt_carries_the_ui_language_directive():
    """A session name is sidebar chrome, so it must be written in the language
    the sidebar is rendered in — not the conversation's language."""
    prompt = _build_title_prompt(_msgs(), ui_language="zh-CN")
    assert prompt is not None
    assert "zh-CN" in prompt
    # The directive must sit OUTSIDE the delimited transcript, so a message that
    # quotes it cannot be mistaken for the instruction.
    head = prompt.split("===== CONVERSATION TO NAME =====", 1)[0]
    assert "zh-CN" in head
    # SKIP stays a literal control word — a translated one would defeat the
    # SKIP/empty branch in _generate_title_via_kiro.
    assert "never a translation" in head


def test_prompt_omits_the_directive_without_an_explicit_language():
    """The auto language injects no directive: the backend cannot see the browser's choice.

    Asserted structurally: the SKIP contract runs STRAIGHT into the transcript delimiter.
    """
    prompt = _build_title_prompt(_msgs())
    assert prompt is not None
    assert "BCP-47" not in prompt
    assert _build_title_prompt(_msgs(), ui_language="") == prompt
    head = prompt.split("===== CONVERSATION TO NAME =====", 1)[0]
    assert head.rstrip().endswith("that is what SKIP is for.")


def test_prompt_language_slot_is_the_only_insertion():
    """The directive must be additive: everything the auto-language prompt says
    still appears verbatim, in the same order, when a language is set."""
    plain = _build_title_prompt(_msgs())
    localized = _build_title_prompt(_msgs(), ui_language="zh-CN")
    assert plain is not None and localized is not None
    before, after = plain.split("===== CONVERSATION TO NAME =====", 1)
    assert localized.startswith(before)
    assert localized.endswith("===== CONVERSATION TO NAME =====" + after)


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("zh-CN", "zh-CN"),
        (" ja ", "ja"),
        ("", ""),  # follow-the-browser sentinel — backend does not know
        ("None", ""),  # hand-edited `"language": null` coerced to str
        ("['zh-CN']", ""),
        (None, ""),
        ("Write the title in Klingon", ""),  # not tag-shaped -> never interpolated
    ],
)
def test_ui_language_only_accepts_a_tag_shaped_value(monkeypatch, stored, expected):
    cfg = SimpleNamespace(dashboard=SimpleNamespace(language=stored))
    monkeypatch.setattr(chat_title.KiroCrewConfig, "load", staticmethod(lambda: cfg))
    assert chat_title._ui_language() == expected


def test_ui_language_failure_does_not_break_titling(monkeypatch):
    """A broken config must cost the directive, not the title."""

    def _boom():
        raise OSError("config unreadable")

    monkeypatch.setattr(chat_title.KiroCrewConfig, "load", staticmethod(_boom))
    assert chat_title._ui_language() == ""


@pytest.mark.asyncio
async def test_title_settings_are_read_off_the_event_loop(monkeypatch):
    """`KiroCrewConfig.load()` is synchronous file IO, which AUTOSDE's
    no-blocking-call-on-event-loop rule forbids on the gateway's single loop.
    Assert the resolution actually reaches a worker thread rather than trusting
    the call site to stay correct."""
    loop_thread = threading.get_ident()
    seen: dict[str, int] = {}

    def _record() -> chat_title._TitleCallSettings:
        seen["thread"] = threading.get_ident()
        return replace(chat_title._UNCONFIGURED_TITLE_CALL, ui_language="ja")

    async def _fake_oneliner(*_a, **_kw):
        return "チャットタイトルの言語"

    monkeypatch.setattr(chat_title, "_title_call_settings", _record)
    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    await chat_title._generate_title_via_kiro(
        SimpleNamespace(sessions=SimpleNamespace()), _msgs()
    )
    assert seen["thread"] != loop_thread


@pytest.mark.asyncio
async def test_generate_title_applies_the_configured_language(monkeypatch):
    """End-to-end on the generation path: the tag reaches the prompt."""
    seen: dict[str, str] = {}

    async def _fake_oneliner(_sessions, prompt, **_kw):
        seen["prompt"] = prompt
        return "修复会话标题语言"

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
    monkeypatch.setattr(
        chat_title,
        "_title_call_settings",
        lambda: replace(chat_title._UNCONFIGURED_TITLE_CALL, ui_language="zh-CN"),
    )
    title = await chat_title._generate_title_via_kiro(
        SimpleNamespace(sessions=SimpleNamespace()), _msgs()
    )
    assert title == "修复会话标题语言"
    assert "zh-CN" in seen["prompt"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('"Kiro Crew launch blog"', "Kiro Crew launch blog"),
        ("「修复会话标题语言」", "修复会话标题语言"),
        ("“修复会话标题语言”", "修复会话标题语言"),
        ("修复会话标题语言。", "修复会话标题语言"),
        ("『チャットタイトル』", "チャットタイトル"),
    ],
)
def test_clean_title_strips_full_width_wrappers(raw, expected):
    assert chat_title._clean_title(raw) == expected


def test_reveal_prefixes_unchanged_for_spaced_titles():
    """Revert guard on the animation: latin titles still step one word at a
    time, and the caller still owns the final push."""
    assert chat_title._title_reveal_prefixes("Kiro Crew launch blog") == [
        "Kiro",
        "Kiro Crew",
        "Kiro Crew launch",
    ]
    assert chat_title._title_reveal_prefixes("Standalone") == []


def test_reveal_prefixes_step_characters_for_unspaced_titles():
    """A zh/ja title is a single token, which skipped the reveal entirely."""
    prefixes = chat_title._title_reveal_prefixes("修复会话标题语言")
    assert prefixes == ["修复", "修复会话", "修复会话标题"]
    # Never emits the full title — the caller pushes that one.
    assert all(p != "修复会话标题语言" for p in prefixes)


def test_reveal_prefixes_never_split_a_combining_mark():
    """A Thai cut must not land between a consonant and its tone mark, or the
    mark visibly pops onto an already-drawn glyph one frame later."""
    title = "แก้ไขภาษาของชื่อแชท"
    prefixes = chat_title._title_reveal_prefixes(title)
    assert prefixes, "expected an animated reveal for a Thai title"
    for p in prefixes:
        assert title.startswith(p)
        assert p != title
        # The character that comes next must not be a mark belonging to the
        # last character we just revealed.
        assert not unicodedata.combining(title[len(p)])


def test_reveal_prefixes_never_split_a_grapheme_cluster():
    """Cuts use grapheme boundaries, not code points: a ZWJ family, flag,
    skin-tone, keycap or accented sequence is never left dangling."""
    from kiro_crew.imessage.plaintext import _joins_previous

    title = "季度报告👨\u200d👩\u200d👧完成"
    prefixes = chat_title._title_reveal_prefixes(title)
    assert prefixes, "expected an animated reveal"
    for p in prefixes:
        assert title.startswith(p)
        assert p != title
        # The next character must not join onto the revealed prefix.
        assert not _joins_previous(title, len(p)), f"split cluster in {p!r}"


# --- Per-line excerpt bounding (_bounded_prompt_line) ------------------------
#
# A blind slice at the per-line budget lands mid-word, and the titling model
# reads that ragged edge as corrupted input and reports it instead of naming the
# topic. Every assertion below is paired with a break-arm named in its comment;
# one mutation cannot validate several assertions, because an assertion whose
# expected value happens to coincide with the mutant's output stays inert while
# the arm still fails the test.

# 7 chars, so index _TITLE_LINE_BUDGET of a repeat lands INSIDE a word (200 =
# 28*7 + 4). A blind slice therefore ends "abcd" and the trim is observable.
_MIDWORD_UNIT = "abcdef "


def _head_of(prompt: str) -> str:
    """The instruction section — everything before the transcript delimiter."""
    return prompt.split("===== CONVERSATION TO NAME =====", 1)[0]


def _transcript_of(prompt: str) -> str:
    return prompt.split("===== CONVERSATION TO NAME =====", 1)[1].split(
        "===== END CONVERSATION =====", 1
    )[0]


def _excerpt_of(prompt: str) -> str:
    """The lone user line's text, with the ``user: `` role prefix removed."""
    lines = [ln for ln in _transcript_of(prompt).splitlines() if ln.strip()]
    assert len(lines) == 1, f"expected one transcript line, got {lines!r}"
    return lines[0].split("user: ", 1)[1]


def test_overlong_excerpt_is_marked_as_shortened():
    """The excerpt must announce that it was shortened, so the ragged tail reads
    as a deliberate bound rather than damaged input.

    Break-arm: append "" instead of _TITLE_TRUNCATION_MARKER -> excerpt no
    longer ends with the marker.
    """
    content = _MIDWORD_UNIT * 40
    prompt = _build_title_prompt([{"role": "user", "content": content}])
    assert prompt is not None
    assert _excerpt_of(prompt).endswith(_TITLE_TRUNCATION_MARKER)


def test_overlong_excerpt_is_cut_on_a_word_boundary():
    """The cut must land where the source had whitespace, never mid-word.

    The kept text is a prefix of the content and the next source character is a space.
    """
    content = _MIDWORD_UNIT * 40
    prompt = _build_title_prompt([{"role": "user", "content": content}])
    assert prompt is not None
    kept = _excerpt_of(prompt).removesuffix(_TITLE_TRUNCATION_MARKER)
    assert content.startswith(kept)
    assert content[len(kept)] == " ", f"cut split a word: ...{kept[-12:]!r}"


def test_excerpt_within_budget_is_passed_through_byte_for_byte():
    """Content that fits the budget must not pay for the guard at all — no trim,
    no marker, not one byte different.

    Break-arm: drop the fits-the-budget early return -> the marker is appended
    to a line that was never shortened.
    """
    content = "cron instruction messages in the chat session"
    prompt = _build_title_prompt([{"role": "user", "content": content}])
    assert prompt is not None
    assert _excerpt_of(prompt) == content


def test_truncation_note_is_absent_when_nothing_was_shortened():
    """The note explains a marker. With no marker in the transcript there is
    nothing to explain, and a short conversation must not pay ~30 words of
    prompt for a bound it never hit.

    Break-arm: report truncated=True on the pass-through path -> the note
    appears for a 44-char message.
    """
    prompt = _build_title_prompt(
        [{"role": "user", "content": "cron instruction messages in the chat session"}]
    )
    assert prompt is not None
    assert _TITLE_TRUNCATION_NOTE.strip() not in prompt


def test_truncation_note_accompanies_a_shortened_line():
    """The marker is inert on its own — the imperative not to remark on the
    shortening is what suppresses the narration this guard exists to prevent.

    Break-arm: pass "" for the truncation slot in _build_title_prompt -> the
    transcript carries a marker the instructions never explain.
    """
    prompt = _build_title_prompt([{"role": "user", "content": _MIDWORD_UNIT * 40}])
    assert prompt is not None
    assert _TITLE_TRUNCATION_NOTE.strip() in prompt


def test_truncation_note_sits_outside_the_delimited_transcript():
    """The truncation note sits in the instruction section, outside the transcript.

    A quoted note in a message is then only data. The marker stays inside, next to its
    line; a forged one only claims a line was shortened.
    """
    prompt = _build_title_prompt([{"role": "user", "content": _MIDWORD_UNIT * 40}])
    assert prompt is not None
    note = _TITLE_TRUNCATION_NOTE.strip()
    assert (note in _head_of(prompt), note in _transcript_of(prompt)) == (True, False)


def test_excerpt_without_any_whitespace_stays_bounded():
    """A 200+ char run with no whitespace (a URL, a base64 blob, CJK) has no
    boundary to trim to. It must still be bounded — the guard must not become an
    unbounded line.

    Break-arm: drop the content[:_TITLE_LINE_BUDGET] slice -> the whole 400-char
    run reaches the prompt.
    """
    prompt = _build_title_prompt([{"role": "user", "content": "x" * 400}])
    assert prompt is not None
    assert len(_excerpt_of(prompt)) <= _TITLE_LINE_BUDGET + len(_TITLE_TRUNCATION_MARKER)


def test_excerpt_without_any_whitespace_still_spends_the_budget():
    """Having no boundary to trim to must cost nothing: the full budget is still
    handed to the model. Bounding it harder would starve the titler of topic to
    avoid a ragged edge inside a token that has no words to split.

    Break-arm: slice to _TITLE_LINE_BUDGET // 4 -> 50 chars survive, not 200.
    """
    prompt = _build_title_prompt([{"role": "user", "content": "x" * 400}])
    assert prompt is not None
    kept = _excerpt_of(prompt).removesuffix(_TITLE_TRUNCATION_MARKER)
    assert len(kept) == _TITLE_LINE_BUDGET


def test_a_boundary_below_the_floor_is_refused():
    """One early space followed by one enormous token: honouring that boundary
    would discard 198 of 200 usable characters to avoid a ragged edge inside a
    token with no word boundaries. The floor refuses it and keeps the slice.

    Break-arm: accept any boundary (>= 0 instead of >= _TITLE_LINE_MIN_KEEP) ->
    the excerpt collapses to "a".
    """
    prompt = _build_title_prompt([{"role": "user", "content": "a " + "y" * 400}])
    assert prompt is not None
    kept = _excerpt_of(prompt).removesuffix(_TITLE_TRUNCATION_MARKER)
    assert len(kept) == _TITLE_LINE_BUDGET
    assert _TITLE_LINE_MIN_KEEP == _TITLE_LINE_BUDGET // 2  # floor is the stated half


def test_refresh_prompt_also_explains_a_shortened_line():
    """_prompt_lines is shared, so the refresh path shortens lines too and needs
    the same instruction. Wired per builder, so it needs its own coverage.

    Break-arm: pass "" for the truncation slot in _build_refresh_prompt -> the
    refresh transcript carries a marker its instructions never explain, while
    the initial prompt stays correct.
    """
    prompt = _build_refresh_prompt(
        [{"role": "user", "content": _MIDWORD_UNIT * 40}], "Old title"
    )
    assert prompt is not None
    assert _excerpt_of(prompt).endswith(_TITLE_TRUNCATION_MARKER)
    assert _TITLE_TRUNCATION_NOTE.strip() in _head_of(prompt)


def test_refresh_note_precedes_the_keep_contract():
    """The note is additive: the refresh prompt's KEEP escape hatch must still
    be stated, and stated AFTER the data-framing the note joins, so the reply
    contract remains the last thing before the transcript.

    Break-arm: move the {truncation} slot after the KEEP block -> the ordering
    flips and the note interposes between the contract and the transcript.
    """
    prompt = _build_refresh_prompt(
        [{"role": "user", "content": _MIDWORD_UNIT * 40}], "Old title"
    )
    assert prompt is not None
    head = _head_of(prompt)
    assert head.index(_TITLE_TRUNCATION_NOTE.strip()) < head.index("exactly KEEP")


class TestSlotTitleRouteRefusalCodes:
    """The generate-title and rename routes carry machine-readable `code`
    fields beside their unchanged error prose, on the same contract the
    error-code worklist drives across the dashboard."""

    def _make_app(self, state: MagicMock) -> web.Application:
        app = web.Application()
        app["state"] = state
        app.router.add_post(
            "/api/chat/slots/{slot}/generate-title",
            chat_title.api_chat_slot_generate_title,
        )
        app.router.add_patch("/api/chat/slots/{slot}/title", chat_title.api_chat_slot_rename)
        return app

    @pytest.mark.asyncio
    async def test_generate_title_unknown_slot_returns_404_with_code(self):
        state = MagicMock(spec=DashboardState)
        state._slots = {}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.post("/api/chat/slots/missing/generate-title")
            assert resp.status == 404
            body = await resp.json()
            assert body["error"] == "not found"
            assert body["code"] == "slot_not_found"

    @pytest.mark.asyncio
    async def test_rename_unknown_slot_returns_404_with_code(self):
        state = MagicMock(spec=DashboardState)
        state._slots = {}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.patch("/api/chat/slots/missing/title", json={"title": "New name"})
            assert resp.status == 404
            body = await resp.json()
            assert body["error"] == "not found"
            assert body["code"] == "slot_not_found"

    @pytest.mark.asyncio
    async def test_rename_unparseable_body_returns_400_with_code(self):
        slot = _ChatSlot("s")
        state = MagicMock(spec=DashboardState)
        state._slots = {"s": slot}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.patch(
                "/api/chat/slots/s/title",
                data="{not json",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            body = await resp.json()
            assert body["error"] == "invalid JSON"
            assert body["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_rename_non_object_body_returns_400_with_code(self):
        slot = _ChatSlot("s")
        state = MagicMock(spec=DashboardState)
        state._slots = {"s": slot}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.patch("/api/chat/slots/s/title", json=["title"])
            assert resp.status == 400
            body = await resp.json()
            assert body["error"] == "invalid JSON"
            assert body["code"] == "body_not_object"

    @pytest.mark.asyncio
    async def test_rename_blank_title_returns_400_with_code(self):
        slot = _ChatSlot("s")
        state = MagicMock(spec=DashboardState)
        state._slots = {"s": slot}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.patch("/api/chat/slots/s/title", json={"title": "   "})
            assert resp.status == 400
            body = await resp.json()
            assert body["error"] == "title required"
            assert body["code"] == "title_required"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("title", [5, ["t"], {"t": 1}, True, None], ids=repr)
    async def test_rename_non_string_title_returns_400_with_code(self, title):
        slot = _ChatSlot("s")
        state = MagicMock(spec=DashboardState)
        state._slots = {"s": slot}
        async with TestClient(TestServer(self._make_app(state))) as client:
            resp = await client.patch("/api/chat/slots/s/title", json={"title": title})
            assert resp.status == 400
            assert await resp.json() == {
                "error": "title must be a string",
                "code": "invalid_field_type",
            }


# Non-title replies must yield no title
# Three reply shapes the validator must reject: SKIP followed by a reason
# (multi-line and one-line), KEEP on the initial titling path, and a short
# Korean refusal. Korean strings are written as \u escapes to keep the source
# ASCII; the runtime values are the Hangul sentences.

# "haedang lingkeue jeopgeunhal su eopseumnida" -- "I cannot access that link"
_KO_REFUSAL_SHORT = "\ud574\ub2f9 \ub9c1\ud06c\uc5d0 \uc811\uadfc\ud560 \uc218 \uc5c6\uc2b5\ub2c8\ub2e4"
# "joesonghajiman ... eopseumnida" -- "Sorry, I cannot open the external link,
# so I cannot tell what the conversation is about"
_KO_REFUSAL_LONG = (
    "\uc8c4\uc1a1\ud558\uc9c0\ub9cc \uc678\ubd80 \ub9c1\ud06c\ub97c \uc5f4 \uc218 "
    "\uc5c6\uc5b4\uc11c \ub300\ud654\uc758 \uc8fc\uc81c\ub97c \ud30c\uc545\ud560 "
    "\uc218 \uc5c6\uc2b5\ub2c8\ub2e4"
)
# "joesonghajiman lingkeuleul yeol su eopseoyo" -- the same apology refusal in
# the informal-polite register ("-yo" ending).
_KO_REFUSAL_INFORMAL = (
    "\uc8c4\uc1a1\ud558\uc9c0\ub9cc \ub9c1\ud06c\ub97c \uc5f4 \uc218 \uc5c6\uc5b4\uc694"
)
# "joesonghajiman lingkeuleul yeol su eopseum" -- apology opener with a
# plain-form ending, pinning the opener branch independently of the endings.
_KO_REFUSAL_OPENER_ONLY = (
    "\uc8c4\uc1a1\ud558\uc9c0\ub9cc \ub9c1\ud06c\ub97c \uc5f4 \uc218 \uc5c6\uc74c"
)
# "lingkeuleul yeol su eopseoyo" -- informal-polite refusal with no apology,
# pinning the "-yo" ending branch independently of the opener.
_KO_REFUSAL_YO_ONLY = "\ub9c1\ud06c\ub97c \uc5f4 \uc218 \uc5c6\uc5b4\uc694"
# "peuraibeosi paeneol beogeu sujeong" -- "PrivacyPanel bug fix", a legitimate
# short Korean title (noun phrase: no sentence-final conjugation, no apology).
_KO_REAL_TITLE = "\ud504\ub77c\uc774\ubc84\uc2dc \ud328\ub110 \ubc84\uadf8 \uc218\uc815"


@pytest.mark.parametrize(
    "reply",
    [
        *named_cases(
            "test_skip_with_reason_yields_no_title",
            "reply",
            [
                # Multi-line: a reply reduces to its first line, so the
                # verdict-plus-reason shape collapses to the bare control word.
                "SKIP\n\nThe conversation is incomplete and does not establish a clear topic.",
                "SKIP\nToo vague to name.",
                # One-line: verdict plus reason on a single line, in any casing --
                # a lowercased echo carrying a reason is still a verdict.
                "SKIP - the topic is not clear yet",
                "SKIP (too vague)",
                "SKIP: greetings only",
                "skip - too vague to name",
                "Skip: greetings only",
                "keep - the title still fits",
                # Exact-match forms that must keep working.
                "SKIP",
                "skip",
                "SKIP.",
            ],
        ),
        *named_cases(
            "test_keep_is_a_control_word_on_the_initial_path",
            "reply",
            [
                # The module's own refresh prompt teaches KEEP, so an initial reply
                # of KEEP is a confused model, not a session named "KEEP".
                "KEEP",
                "keep",
                "KEEP\n\nThe current title still fits the conversation.",
                "KEEP - the title still fits",
            ],
        ),
    ],
)
def test_a_control_reply_yields_no_title(reply):
    assert _validate_title_reply(reply) == ""


@pytest.mark.parametrize(
    "reply",
    [
        _KO_REFUSAL_SHORT,
        _KO_REFUSAL_LONG,
        _KO_REFUSAL_INFORMAL,
        _KO_REFUSAL_OPENER_ONLY,
        _KO_REFUSAL_YO_ONLY,
    ],
)
def test_korean_refusal_yields_no_title(reply):
    # Hangul is spaced, so the word ceiling never fires on a SHORT refusal,
    # and the English-only openers never match one. The sentence shape
    # (final "-nida"/"-yo" conjugation, "joesong" apology opener) must; the
    # opener-only and ending-only fixtures pin each branch independently.
    assert _looks_like_prose(reply)
    assert _validate_title_reply(reply) == ""


@pytest.mark.parametrize(
    "reply,expected",
    [
        *named_cases(
            "test_legitimate_titles_survive_the_new_checks",
            "reply,expected",
            [
                # Real titles that OPEN with a control word must survive: a plain
                # following word or an identifier joiner separates a title from a
                # verdict-plus-reason, and the prompt tells the model to keep
                # identifiers verbatim.
                ("Keep alive timer bug", "Keep alive timer bug"),
                ("Skip list benchmark", "Skip list benchmark"),
                ("SKIPPED frames in reveal", "SKIPPED frames in reveal"),
                ("SKIP and KEEP handling", "SKIP and KEEP handling"),
                ("SKIP_TESTS env var flag", "SKIP_TESTS env var flag"),
                ("KEEP-ALIVE header bug", "KEEP-ALIVE header bug"),
                ("SKIP.md parser fix", "SKIP.md parser fix"),
                # A title followed by an unasked-for explanation keeps its first line,
                # mirroring messaging/auto_title.clean_title.
                ("Fix login bug\n\nThis names the session's main topic.", "Fix login bug"),
                # A reply opening with a blank line keeps its title.
                ("\nFix login bug", "Fix login bug"),
                # A legitimate short Korean title is not a refusal.
                (_KO_REAL_TITLE, _KO_REAL_TITLE),
            ],
        ),
        *named_cases(
            "test_short_titles_in_any_script_survive_the_sentence_shape",
            "reply,expected",
            [
                # Real short titles, as the prompt asks: no punctuation.
                ("Plan de mise à niveau Node", "Plan de mise à niveau Node"),
                ("Piano di aggiornamento Node", "Piano di aggiornamento Node"),
                ("Обновление версии Node", "Обновление версии Node"),
                ("إصلاح خطأ تسجيل الدخول", "إصلاح خطأ تسجيل الدخول"),
                ("लॉगिन बग सुधार", "लॉगिन बग सुधार"),
                ("লগইন বাগ সংশোধন", "লগইন বাগ সংশোধন"),
                ("修复会话标题语言", "修复会话标题语言"),
                ("チャットタイトルの言語設定", "チャットタイトルの言語設定"),
                (_KO_REAL_TITLE, _KO_REAL_TITLE),
                # A stray final terminator on a short name is still a name.
                ("修复会话标题语言。", "修复会话标题语言"),
                ("チャットタイトルの言語設定。", "チャットタイトルの言語設定"),
                ("Fix login bug.", "Fix login bug"),
                ("लॉगिन बग सुधार।", "लॉगिन बग सुधार।"),
                ("إصلاح تسجيل الدخول.", "إصلاح تسجيل الدخول"),
            ],
        ),
    ],
)
def test_a_legitimate_title_survives(reply, expected):
    assert _validate_title_reply(reply) == expected


@pytest.mark.parametrize(
    "reply",
    [
        # One-sentence refusals in shipped spaced languages, each closed by its
        # script's terminator. None opens with an English opener and none
        # passes the word ceiling.
        "Не могу открыть эту ссылку.",
        "No puedo acceder a ese enlace.",
        "Lo siento, no puedo abrir el enlace externo.",
        "Je ne peux pas accéder à ce lien.",
        "Ich kann diesen Link nicht öffnen.",
        "Não consigo acessar esse link.",
        "Non riesco ad accedere a quel link.",
        "मैं इस लिंक को नहीं खोल सकता।",
        "আমি এই লিঙ্কটি খুলতে পারছি না।",
        "لا يمكنني فتح هذا الرابط.",
        # Unspaced scripts: a comma joins two clauses.
        "申し訳ありませんが、リンクを開けません。",
        "抱歉，我无法打开链接。",
        # Two sentences split by a danda: the danda is followed by a space,
        # like an ASCII period.
        "मैं इस लिंक को नहीं खोल सकता। कृपया संदर्भ दें",
        "আমি লিঙ্কটি খুলতে পারছি না। প্রসঙ্গ দিন",
        # Quoted, the terminator still closes the sentence.
        '"No puedo acceder a ese enlace."',
    ],
)
def test_a_terminated_refusal_in_any_script_yields_no_title(reply):
    """``_clean_title`` strips the final period, so the shape is read from the
    reply line before that strip. Mutation: drop the ``ends_like_sentence``
    call in ``_validate_title_reply`` -- red on every period-closed row."""
    assert _validate_title_reply(reply) == ""


class _StubBgSessions:
    """Background sessions answering ``_PARTIAL_TITLE``, then ending the turn as asked."""

    def __init__(self, end: str) -> None:
        self.end = end
        self.acquired = 0
        self.destroyed = 0

    async def get_bg_session(self, start_priority=None):
        self.acquired += 1
        owner = self

        class _Session:
            served_model = "fake-model"

            async def set_model(self, model):
                return None

            async def prompt(self, text, allow_image=False):
                yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=_PARTIAL_TITLE)
                if owner.end == "silent":
                    await asyncio.Event().wait()
                yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason=owner.end)

            async def destroy(self):
                owner.destroyed += 1

        return _Session()


_PARTIAL_TITLE = "Fix the cron history leak in remove"


@pytest.fixture
def _title_inputs(monkeypatch):
    monkeypatch.setattr(
        chat_title,
        "_title_call_settings",
        lambda: replace(chat_title._UNCONFIGURED_TITLE_CALL, ui_language="en"),
    )
    monkeypatch.setattr(chat_title, "_build_title_prompt", lambda m, **_prompt_kw: "Title it.")


class TestTitleCallBounds:
    @pytest.mark.asyncio
    async def test_a_silent_backend_ends_the_title_call_at_its_timeout(
        self, monkeypatch, _title_inputs
    ):
        monkeypatch.setattr(chat_title, "_TITLE_TIMEOUT_SECS", 0.2, raising=False)
        sessions = _StubBgSessions("silent")
        task = asyncio.ensure_future(
            chat_title._generate_title_via_kiro(SimpleNamespace(sessions=sessions), [{}])
        )
        await asyncio.wait({task}, timeout=3.0)
        try:
            assert task.done(), "the title call was still waiting on a silent backend after 3 s"
            assert isinstance(task.exception(), TimeoutError)
            assert sessions.acquired == sessions.destroyed == 1
        finally:
            task.cancel()
            await await_until(asyncio.gather(task, return_exceptions=True), timeout=3.0)

    @pytest.mark.asyncio
    async def test_a_turn_the_stale_watchdog_ended_gives_no_title(self, _title_inputs):
        sessions = _StubBgSessions(STOP_REASON_STALE_RECOVER)
        with pytest.raises(AcpTimeoutError):
            await chat_title._generate_title_via_kiro(SimpleNamespace(sessions=sessions), [{}])
        assert sessions.acquired == sessions.destroyed == 1

    @pytest.mark.asyncio
    async def test_a_finished_turn_is_still_the_title(self, _title_inputs):
        sessions = _StubBgSessions(STOP_REASON_END_TURN)
        title = await chat_title._generate_title_via_kiro(SimpleNamespace(sessions=sessions), [{}])
        assert title == _PARTIAL_TITLE


class TestTitleCallSettings:
    """``dashboard.title_instructions`` reaches every title call, which runs on ``"auto"``."""

    @staticmethod
    def _use_config(monkeypatch, *, title_instructions=""):
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.sections import DashboardConfig

        cfg = KiroCrewConfig(dashboard=DashboardConfig(title_instructions=title_instructions))
        monkeypatch.setattr(chat_title.KiroCrewConfig, "load", staticmethod(lambda: cfg))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("call", ["first", "refresh"])
    async def test_the_instructions_reach_the_one_liner(self, monkeypatch, call):
        instructions = "Lead with the repo name"
        self._use_config(monkeypatch, title_instructions=instructions)
        seen: dict = {}

        async def _fake_oneliner(_sessions, prompt, **kw):
            seen.update(prompt=prompt, model=kw["model"])
            return "Dictation caret fix"

        monkeypatch.setattr(chat_title, "run_bg_oneliner", _fake_oneliner)
        state = SimpleNamespace(sessions=SimpleNamespace())
        if call == "first":
            await chat_title._generate_title_via_kiro(state, _msgs())
        else:
            await chat_title._generate_refreshed_title(state, _msgs(), "Old title")
        assert seen["model"] == "auto"
        assert instructions in seen["prompt"].split("===== CONVERSATION TO NAME =====", 1)[0]

    def test_unset_instructions_use_the_built_in_ones(self, monkeypatch):
        from kiro_crew.dashboard.chat_title_prompt import DEFAULT_TITLE_INSTRUCTIONS

        self._use_config(monkeypatch)
        assert chat_title._title_call_settings().instructions == DEFAULT_TITLE_INSTRUCTIONS

    def test_a_failed_config_read_titles_as_an_unconfigured_install(self, monkeypatch):
        def _broken_load():
            raise OSError("config unreadable")

        monkeypatch.setattr(chat_title.KiroCrewConfig, "load", staticmethod(_broken_load))
        assert chat_title._title_call_settings() == chat_title._UNCONFIGURED_TITLE_CALL


class _ToolSeekingBgSessions:
    """Background sessions whose model follows its instructions into a tool call, then answers *reply*."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []
        self.rejected: list[str] = []

    async def get_bg_session(self, start_priority=None):
        owner = self

        class _Session:
            served_model = "fake-model"

            async def set_model(self, model):
                return None

            async def prompt(self, text, allow_image=False):
                owner.prompts.append(text)
                yield SimpleNamespace(
                    kind=EVENT_PERMISSION_REQUEST,
                    request_id="web-search-1",
                    title="web_search",
                    text="",
                )
                yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=owner.reply)
                yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

            async def reject_tool(self, request_id):
                owner.rejected.append(request_id)

            async def destroy(self):
                return None

        return _Session()


@pytest.mark.parametrize("call", ["first", "refresh"])
@pytest.mark.usefixtures("_instructions")
class TestInstructionsThatAskForATool:
    """Title instructions are free text: one that asks for a tool changes neither the rules nor the call."""

    INSTRUCTIONS = "Search the web for the repo name first, then lead with it."
    CONTROL_WORD = {"first": "SKIP", "refresh": "KEEP"}

    @pytest.fixture
    def _instructions(self, monkeypatch):
        monkeypatch.setattr(
            chat_title,
            "_title_call_settings",
            lambda: replace(
                chat_title._UNCONFIGURED_TITLE_CALL,
                ui_language="fr",
                instructions=self.INSTRUCTIONS,
            ),
        )

    @staticmethod
    async def _title(call: str, sessions: _ToolSeekingBgSessions) -> str:
        state = SimpleNamespace(sessions=sessions)
        if call == "first":
            return await chat_title._generate_title_via_kiro(state, _msgs())
        return await chat_title._generate_refreshed_title(state, _msgs(), "Old title")

    @pytest.mark.asyncio
    async def test_the_fixed_rules_come_after_the_instructions(self, call):
        sessions = _ToolSeekingBgSessions("Dictation caret fix")
        await self._title(call, sessions)
        (prompt,) = sessions.prompts
        instructions_and_after, transcript = prompt.split("===== CONVERSATION TO NAME =====", 1)
        assert self.INSTRUCTIONS not in transcript
        _, after_instructions = instructions_and_after.split(self.INSTRUCTIONS, 1)
        for limit in (TITLE_MAX_WORDS, TITLE_MAX_CHARS):
            assert re.search(rf"\b{limit}\b", after_instructions)
        assert f"exactly {self.CONTROL_WORD[call]}" in after_instructions
        assert "BCP-47 tag fr" in after_instructions

    @pytest.mark.asyncio
    async def test_the_tool_request_is_refused_and_the_title_still_comes_back(self, call):
        sessions = _ToolSeekingBgSessions("Dictation caret fix")
        assert await self._title(call, sessions) == "Dictation caret fix"
        assert sessions.rejected == ["web-search-1"]

    @pytest.mark.asyncio
    async def test_a_reply_that_is_not_a_title_is_still_discarded(self, call):
        sessions = _ToolSeekingBgSessions(
            "I can't search the web from this chat, so I can't name it after the repo."
        )
        assert await self._title(call, sessions) == ""
        assert sessions.rejected == ["web-search-1"]


@pytest.mark.parametrize(
    "cluster", ["\U0001f1fa\U0001f1f8", "e\u0301", "\U0001f468\u200d\U0001f469\u200d\U0001f467"]
)
def test_validate_title_reply_never_cuts_through_a_grapheme_cluster(cluster):
    stem = "a" * (chat_title.TITLE_MAX_CHARS - 1)
    title = _validate_title_reply(stem + cluster + "b")
    assert title in (stem, stem + cluster)


def test_validate_title_reply_returns_no_title_when_the_first_cluster_is_too_long():
    assert _validate_title_reply("e" + "\u0301" * 100) == ""
