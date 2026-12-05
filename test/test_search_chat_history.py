"""Tests for the Phase 1 chat-history search tools (search_chat_history /
get_chat_session) and their helpers in mcp_core.

These exercise the acceptance criteria EB-1, EB-3, EB-4, EB-5, EB-7b from
~/.kirocrew/workspace/design-docs/search-chat-history-design.md.
"""

from __future__ import annotations

import builtins
import io
import json
import os
import re
from datetime import UTC, datetime

import pytest
from redaction_structured_cases import github_classic

from kiro_crew import history_listing_memo, mcp_core
from kiro_crew.history import ConversationLog, transcript_stem
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.validation import (
    GET_CHAT_SESSION_SCHEMA,
    MAX_RESPONSE_LEN,
    build_tool_response,
    sanitize_string,
)

#: A credential the rule table masks (an AWS key ID is an identifier and stays visible).
_TOKEN = github_classic(seed=11)

#: ``open`` as the interpreter ships it, for the counting wrapper in ``TestRepeatSearchReads``.
_REAL_OPEN = io.open


@pytest.fixture(autouse=True)
def established_session(monkeypatch):
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


# ── Pure helpers ──


class TestHelpers:
    def test_snippet_delimits_match(self):
        msgs = [{"role": "user", "content": "we deployed redis to the staging cluster today"}]
        snip = mcp_core._extract_history_snippet(msgs, "redis")
        assert "<<<redis>>>" in snip

    def test_snippet_empty_when_only_title_matched(self):
        msgs = [{"role": "user", "content": "totally unrelated body text"}]
        assert mcp_core._extract_history_snippet(msgs, "barcelona") == ""

    def test_snippet_is_bounded(self):
        long = "x" * 5000 + " needle " + "y" * 5000
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": long}], "needle")
        assert len(snip) <= mcp_core._SNIPPET_MAX_LEN

    def test_a_phrase_anchor_cut_by_the_cap_still_ends_in_an_ellipsis(self):
        # The window is three times the anchor wide, so a 26-character phrase builds a
        # snippet past the cap. The cap cuts text; it must not cut the mark that the
        # message goes on.
        phrase = "deploy the staging cluster"
        content = "release notes. " * 12 + phrase + " before Friday. " * 20
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], phrase)
        assert f"<<<{phrase}>>>" in snip
        assert len(snip) <= mcp_core._SNIPPET_MAX_LEN
        assert snip.endswith("…"), f"len={len(snip)} tail={snip[-30:]!r}"

    def test_the_cap_never_cuts_the_ellipsis_or_the_closing_marker(self):
        # Whatever the anchor's length, the snippet stays in the cap and ends in "…" (a
        # cut in the text after the match) or in ">>>" (a cut inside the match).
        for length in range(1, 260):
            anchor = "q" * length
            content = "before " * 30 + anchor + " after" * 200
            snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], anchor)
            where = (length, len(snip), snip[-20:])
            assert len(snip) <= mcp_core._SNIPPET_MAX_LEN, where
            assert snip.count("<<<") == snip.count(">>>") == 1, where
            assert snip.endswith(("…", ">>>")), where

    def test_the_cap_marks_a_cut_even_when_the_window_reaches_the_message_end(self):
        # No "…" is built when the window reaches the message's last character, but the
        # cap can still drop text, and the reader must see that.
        anchor = "q" * 150
        content = "before " * 30 + anchor + " after" * 10
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], anchor)
        assert f"<<<{anchor}>>>" in snip
        assert snip.endswith("…"), f"len={len(snip)} tail={snip[-30:]!r}"

    def test_snippet_truncation_never_leaves_open_delimiter(self):
        # A long query whose match + delimiters exceed the cap must not produce
        # a dangling "<<<" without its ">>>" (review-bot f-8cbcdff3).
        needle = "q" * 400
        content = "pre " + needle + " post"
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], needle)
        if "<<<" in snip:
            assert ">>>" in snip

    def test_a_prompt_in_the_content_does_not_count_as_the_closing_delimiter(self):
        # A ">>>" before the match (a Python REPL prompt) is content, not the
        # marker's close: a capped snippet must still end the match with ">>>".
        needle = "z" * 330
        content = ">>> run\n" + needle + " tail" * 50
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], needle)
        assert "<<<" in snip
        assert snip.rfind(">>>") > snip.rfind("<<<")

    def test_a_marker_inside_the_match_does_not_count_as_the_close(self):
        needle = "z" * 100 + ">>>" + "z" * 227
        content = "pre " + needle + " post"
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], needle)
        assert snip.startswith("pre <<<") and snip.endswith(">>>")

    def test_a_here_string_after_the_match_is_left_as_text(self):
        # A "<<<" after the closed match is the transcript's own (a shell
        # here-string): the snippet must not gain a ">>>" that marks nothing.
        content = "match here then cat <<< word"
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], "match")
        assert snip == "<<<match>>> here then cat <<< word"

    def test_snippet_empty_needle_guarded(self):
        # Empty/whitespace needle must not match-at-0 and wrap garbage.
        assert mcp_core._extract_history_snippet([{"role": "user", "content": "abc"}], "") == ""
        assert mcp_core._extract_history_snippet([{"role": "user", "content": "abc"}], "   ") == ""

    def test_snippet_multi_word_query_falls_back_to_a_token(self):
        # search_sessions matches a session when every TOKEN appears somewhere, so
        # this extractor must locate a token too. Searching only the whole phrase
        # returned "" and the handler suppresses snippet-less rows -- so exactly
        # the multi-word queries token-wise matching enables came back bare.
        msgs = [{"role": "user", "content": "the ack path shows contention under load"}]
        snip = mcp_core._extract_history_snippet(msgs, "ack contention hypotheses")
        assert snip, "a scattered multi-word match must still yield a snippet"
        assert "<<<" in snip and ">>>" in snip, "the located token must be delimited"

    def test_snippet_prefers_the_exact_phrase_over_a_token(self):
        # Phrase first: when the words DO sit together, the snippet centres on the
        # phrase rather than on whichever token happens to appear earliest.
        msgs = [{"role": "user", "content": "ping alone, then the ping pong bench"}]
        snip = mcp_core._extract_history_snippet(msgs, "ping pong")
        assert "<<<ping pong>>>" in snip

    def test_snippet_full_casefold_match_is_delimited(self):
        # The selection (str.casefold().find) and the wrap must use the SAME full
        # casefolding: 'straße'.casefold() == 'strasse' matches 'STRASSE', but a
        # re.IGNORECASE wrap would miss it and return an undelimited snippet.
        msgs = [{"role": "user", "content": "DIE STRASSE IST LANG"}]
        snip = mcp_core._extract_history_snippet(msgs, "straße")
        assert "<<<STRASSE>>>" in snip

    def test_casefold_match_span_maps_source_indices(self):
        # Multi-char fold: the returned span indexes the SOURCE string so the
        # wrap never splits a character.
        span = mcp_core._casefold_match_span("DIE STRASSE IST LANG", "straße".casefold())
        assert span == (4, 11)
        assert mcp_core._casefold_match_span("abc", "zzz") is None

    def test_incognito_detection(self):
        assert mcp_core._history_is_incognito({"memory_mode": "incognito"})
        assert mcp_core._history_is_incognito({"memory_mode": "temporary"})
        assert not mcp_core._history_is_incognito({"memory_mode": "persistent"})
        assert not mcp_core._history_is_incognito({})

    def test_parse_iso_date_epoch(self):
        assert mcp_core._parse_iso_date_epoch("2026-01-01") is not None
        assert mcp_core._parse_iso_date_epoch("not-a-date") is None


# ── Handler integration (env-driven config home) ──


def _seed_sessions(home):
    """Create a sessions dir with a few transcripts under KIROCREW_HOME=home."""
    sessions = home / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    cl = ConversationLog(base_dir=sessions)
    cl.append("dashboard_chat-1", "user", "how do I configure the redis timeout setting?")
    cl.append("dashboard_chat-1", "assistant", "set redis.timeout in config.json")
    cl.append("dashboard_chat-2", "user", "remind me about the barcelona trip plan")
    # An incognito session that also matches "redis" — must never surface.
    cl.append("dashboard_chat-secret", "user", "secret redis password is hunter2")
    cl.update_metadata("dashboard_chat-secret", {"memory_mode": "incognito"})
    return cl


class TestSearchChatHistoryHandler:
    def test_basic_match_and_snippet(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "redis"})
        assert "dashboard_chat-1" in out  # EB-1
        assert "<<<redis>>>" in out or "redis" in out  # EB-3

    def test_a_long_phrase_hit_shows_that_the_message_goes_on(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        sessions = tmp_path / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        phrase = "deploy the staging cluster"
        content = "release notes. " * 12 + phrase + " before Friday. " * 20
        ConversationLog(base_dir=sessions).append("dashboard_chat-deploy", "user", content)
        out = mcp_core._call_tool_inner("search_chat_history", {"query": phrase})
        snippet_line = out.rstrip("\n").splitlines()[-1]
        assert f"<<<{phrase}>>>" in snippet_line
        assert snippet_line.endswith("…"), f"tail={snippet_line[-30:]!r}"

    def test_no_match_returns_message_not_error(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "zzzznomatch"})
        assert "No matching conversations" in out  # EB-4

    def test_incognito_excluded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "redis"})
        assert "dashboard_chat-secret" not in out  # EB-5
        assert "hunter2" not in out

    def test_snippet_redacts_credential(self, tmp_path, monkeypatch):
        # EB-6: the standard dual-redaction floor runs on tool output, so a
        # credential pattern (e.g. an AWS access key) in a matched message is
        # redacted in the returned snippet. (This is the same redaction every
        # external surface applies — not a stronger, URL-stripping guarantee.)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        sessions = tmp_path / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        cl = ConversationLog(base_dir=sessions)
        cl.append(
            "dashboard_chat-leak",
            "user",
            f"the widget deploy used key {SAMPLE_SLACK_BOT_TOKEN} today",
        )
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "widget"})
        assert SAMPLE_SLACK_BOT_TOKEN not in out  # redacted
        assert "REDACTED" in out

    def test_get_chat_session_returns_transcript(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        assert "redis.timeout" in out

    def test_get_chat_session_shows_a_blank_message_as_blank(self, tmp_path, monkeypatch):
        # A null or missing content is an empty message, never the text "None".
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = _seed_sessions(tmp_path)
        path = cl._path("dashboard_chat-1")
        with path.open("a", encoding="utf-8") as handle:
            handle.write('{"role": "assistant", "content": null}\n{"role": "user"}\n')
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        assert "redis.timeout" in out
        assert "None" not in out

    def test_get_chat_session_reads_recall_roles(self, tmp_path, monkeypatch):
        """An inject-role breadcrumb is readable here, and a system-role one is not.

        A ``/note`` breadcrumb is appended with ``role="inject"``, and reading a
        past session is the clearest case of crossing the boundary those notes
        exist to survive -- so a handler that filtered on a hardcoded
        ``{"user", "assistant"}`` dropped exactly the messages it was asked for.
        ``RECALL_ROLES`` already governs replay and compression; this asserts the
        same constant governs the fetch.

        The system-role half is the negative direction, and it is what makes the
        test measure the CONSTANT rather than merely the absence of a filter:
        ``ConversationLog.recent`` guards with ``if roles:``, so deleting the
        argument is permissive and would satisfy the inject assertion on its own
        while quietly admitting internal system rows into the transcript.
        """
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = _seed_sessions(tmp_path)
        cl.append("dashboard_chat-1", "inject", "note breadcrumb: rotate the staging key")
        cl.append("dashboard_chat-1", "system", "internal marker, not for recall")

        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})

        assert "rotate the staging key" in out, "an inject breadcrumb must be readable here"
        assert "internal marker, not for recall" not in out, "system is absent from RECALL_ROLES"

    def test_legacy_metadataless_session_still_surfaces(self, tmp_path, monkeypatch):
        # A legacy session file whose first line is a message (predates the
        # metadata line) yields {} from get_metadata. Search must NOT drop it:
        # get_chat_session serves such files fine, so excluding them would hide
        # readable conversations from search.
        import json

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        sessions = tmp_path / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        legacy = sessions / "dashboard_chat-legacy.jsonl"
        legacy.write_text(
            json.dumps({"role": "user", "content": "the legacy widget still works"}) + "\n",
            encoding="utf-8",
        )
        cl = ConversationLog(base_dir=sessions)
        assert cl.get_metadata("dashboard_chat-legacy") == {}  # no metadata line
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "legacy widget"})
        assert "dashboard_chat-legacy" in out

    def _seed_tool_row(self, tmp_path):
        import json

        cl = _seed_sessions(tmp_path)
        cl.append(
            "dashboard_chat-1",
            "tool",
            "\U0001f527 Run the tests",
            extra_meta={
                "tool_call_id": "toolu_round1",
                "input": json.dumps({"command": "pytest -q"}),
                "output": f"41 passed, 1 failed: test_widget {_TOKEN}",
            },
        )
        return cl

    def test_a_trim_pointer_round_trips_to_its_tool_output(self, tmp_path, monkeypatch):
        """The id a trimmed seed lists returns that call's stored output, redacted."""
        from kiro_crew.context import build_tool_pointers
        from kiro_crew.security import redaction_switch

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        monkeypatch.setattr(
            redaction_switch, "_path", lambda: tmp_path / "credential_redaction.json"
        )
        monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)
        cl = self._seed_tool_row(tmp_path)
        pointers = build_tool_pointers(cl, "dashboard_chat-1")
        call_id = pointers.splitlines()[-1].split(" | ")[0]

        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-1", "tool_call_id": call_id}
        )

        assert call_id == "toolu_round1"
        assert "41 passed, 1 failed: test_widget" in out
        assert _TOKEN not in out
        assert "redis.timeout" not in out, "only the one call, not the transcript"

    def test_a_rotated_tool_result_is_still_listed_and_fetched(self, tmp_path, monkeypatch):
        """A tool row a size rotation moved to the archive keeps its pointer and its output."""
        from kiro_crew.context import build_tool_pointers

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = _seed_sessions(tmp_path)
        cl.append(
            "dashboard_chat-1",
            "tool",
            "\U0001f527 Old call",
            extra_meta={"tool_call_id": "toolu_old", "output": "archived output"},
        )
        monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
        monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
        for i in range(20):
            cl.append("dashboard_chat-1", "user", f"later row {i:02d} padded to rotate the file")
        assert "toolu_old" not in str(cl.read_messages_chained("dashboard_chat-1"))

        assert "toolu_old | Old call" in build_tool_pointers(cl, "dashboard_chat-1")
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-1", "tool_call_id": "toolu_old"}
        )
        assert "archived output" in out

    def test_a_private_transcript_lists_no_pointers(self, tmp_path, monkeypatch):
        from kiro_crew.context import build_tool_pointers

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = _seed_sessions(tmp_path)
        cl.append(
            "dashboard_chat-secret",
            "tool",
            "\U0001f527 Secret call",
            extra_meta={"tool_call_id": "toolu_secret", "output": "x"},
        )
        assert build_tool_pointers(cl, "dashboard_chat-secret") == ""

    def test_an_approved_call_is_listed_once(self):
        """The call row and its approval row share one id; the list names it once."""
        from kiro_crew.context_assembly.replay import TOOL_POINTER_MAX_ROWS, tool_pointer_text

        rows = []
        for i in range(TOOL_POINTER_MAX_ROWS + 1):
            meta = {"tool_call_id": f"toolu_{i}", "output": "x"}
            rows.append({"role": "tool", "content": "\U0001f527 Run", "meta": meta})
            rows.append({"role": "tool", "content": "\u2705 Run", "meta": dict(meta)})
        text = tool_pointer_text(rows, "s")
        listed = [line.split(" | ")[0] for line in text.splitlines()[2:]]
        assert listed == [f"toolu_{i}" for i in range(1, TOOL_POINTER_MAX_ROWS + 1)]
        assert "(1 older results not listed.)" in text

    @pytest.mark.parametrize(
        "content",
        ["\U0001f527 Run: ls", "Tool: Run: ls", "\u2705 Run: ls", "Approved: Run: ls"],
    )
    def test_the_listed_tool_drops_either_lead(self, content):
        """Saved rows keep the old glyph lead and new rows write the word; both list the bare title."""
        from kiro_crew.context_assembly.replay import tool_pointer_text

        rows = [{"role": "tool", "content": content, "meta": {"tool_call_id": "toolu_1"}}]
        (line,) = [
            ln for ln in tool_pointer_text(rows, "s").splitlines() if ln.startswith("toolu_1")
        ]
        assert line.split(" | ")[1] == "Run: ls"

    def test_a_large_tool_output_is_cut_to_the_promised_length(self, tmp_path, monkeypatch):
        """Storage keeps up to 1M chars; one read returns at most the 8,000 it promises."""
        from kiro_crew.mcp_tools.sessions import TOOL_CALL_OUTPUT_MAX_CHARS

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = _seed_sessions(tmp_path)
        cl.append(
            "dashboard_chat-1",
            "tool",
            "\U0001f527 Print a big log",
            extra_meta={"tool_call_id": "toolu_big", "output": "a" * 20_000 + "TAIL"},
        )
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-1", "tool_call_id": "toolu_big"}
        )
        assert TOOL_CALL_OUTPUT_MAX_CHARS == 8_000
        assert "a" * 8_000 in out and "a" * 8_001 not in out
        assert "TAIL" not in out and "12,004 more chars not shown" in out

    def test_a_tool_call_id_outside_the_id_characters_is_refused(self):
        from kiro_crew.validation import (
            GET_CHAT_SESSION_SCHEMA,
            ValidationError,
            validate_tool_args,
        )

        ok = validate_tool_args(
            {"session_key": "s", "tool_call_id": "toolu_A1.b:c-d"}, GET_CHAT_SESSION_SCHEMA
        )
        assert ok["tool_call_id"] == "toolu_A1.b:c-d"
        for bad in ("", "toolu x", "toolu/../x", "toolu\nx", "tóolu"):
            with pytest.raises(ValidationError):
                validate_tool_args(
                    {"session_key": "s", "tool_call_id": bad}, GET_CHAT_SESSION_SCHEMA
                )

    def test_an_unknown_tool_call_id_says_so(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed_tool_row(tmp_path)
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-1", "tool_call_id": "toolu_nope"}
        )
        assert out == "No tool call with that tool_call_id in that conversation."

    def test_a_call_without_tool_call_id_is_unchanged(self, tmp_path, monkeypatch):
        """The old call still returns the conversation and still leaves tool rows out."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed_tool_row(tmp_path)
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        assert "redis.timeout" in out and "configure the redis timeout" in out
        assert "41 passed" not in out and "Run the tests" not in out

    def test_tool_call_id_refuses_an_incognito_session(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-secret", "tool_call_id": "toolu_x"}
        )
        assert "private" in out.lower() and "hunter2" not in out

    def test_get_chat_session_refuses_incognito(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-secret"}
        )
        assert "private" in out.lower()  # EB-7b
        assert "hunter2" not in out


class TestRepeatToolCallReads:
    """A repeat ``tool_call_id`` read reads only the transcripts of the session it reads."""

    SESSIONS = 60
    TARGET = "dashboard_chat-007"

    @pytest.fixture
    def sessions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        base = tmp_path / "sessions"
        base.mkdir(parents=True)
        cl = ConversationLog(base_dir=base)
        for i in range(self.SESSIONS):
            key = f"dashboard_chat-{i:03d}"
            cl.append(key, "user", f"question {i}")
            if key == self.TARGET:
                cl.append(
                    key,
                    "tool",
                    "ran the build",
                    extra_meta={"tool_call_id": "call-first", "output": "BUILD OK"},
                )
            cl.update_metadata(key, {"tab_id": f"tab-{i:03d}"})
        return base

    @pytest.fixture
    def metadata_reads(self, monkeypatch) -> list[str]:
        """The transcript stems whose metadata line is read, in call order."""
        reads: list[str] = []
        read_metadata = ConversationLog._read_metadata_status

        def _spy(log: ConversationLog, key: str) -> tuple[dict, bool]:
            reads.append(transcript_stem(key))
            return read_metadata(log, key)

        monkeypatch.setattr(ConversationLog, "_read_metadata_status", _spy)
        return reads

    def _read(self, call_id: str) -> str:
        return mcp_core._call_tool_inner(
            "get_chat_session",
            {"session_key": self.TARGET, "tool_call_id": call_id, "all_workspaces": True},
        )

    def test_a_repeat_read_reads_no_other_transcript(self, sessions, metadata_reads):
        first = self._read("call-first")
        assert len(set(metadata_reads) - {self.TARGET}) == self.SESSIONS - 1
        metadata_reads.clear()
        second = self._read("call-first")
        third = self._read("call-first")
        assert "BUILD OK" in first
        assert first == second == third
        assert set(metadata_reads) <= {self.TARGET}, sorted(set(metadata_reads))

    def test_a_chain_member_another_writer_adds_is_read_on_the_next_call(self, sessions):
        assert "BUILD OK" in self._read("call-first")
        # Another process continues the tab in a new transcript, as a rotation does.
        meta = {"_type": "metadata", "tab_id": "tab-007", "created_at": "2030-01-01T00:00:00Z"}
        row = {
            "role": "tool",
            "content": "ran the tests",
            "meta": {"tool_call_id": "call-later", "output": "TESTS OK"},
        }
        (sessions / f"{self.TARGET}-2.jsonl").write_text(
            json.dumps(meta) + "\n" + json.dumps(row) + "\n", encoding="utf-8"
        )
        assert "TESTS OK" in self._read("call-later")
        assert "BUILD OK" in self._read("call-first")


class TestDateFilter:
    def test_after_filter_excludes_old_sessions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        # A future 'after' date should drop today's freshly-written sessions.
        out = mcp_core._call_tool_inner(
            "search_chat_history", {"query": "redis", "after": "2099-01-01"}
        )
        assert "No matching conversations" in out  # EB-7

    def test_before_filter_excludes_recent_sessions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        # A past 'before' date should drop today's sessions (modified now).
        out = mcp_core._call_tool_inner(
            "search_chat_history", {"query": "redis", "before": "2000-01-01"}
        )
        assert "No matching conversations" in out  # EB-7

    def test_wide_window_includes_match(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner(
            "search_chat_history",
            {"query": "redis", "after": "2000-01-01", "before": "2099-01-01"},
        )
        assert "dashboard_chat-1" in out


class TestWorkspaceScope:
    def _seed_two_workspaces(self, home):
        sessions = home / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        cl = ConversationLog(base_dir=sessions)
        # Caller's own session, workspace = "alpha"
        cl.append("dashboard_chat-self", "user", "kickoff in workspace alpha")
        cl.update_metadata("dashboard_chat-self", {"workspace": "alpha"})
        # A matching session in the SAME workspace
        cl.append("dashboard_chat-alpha", "user", "the widget bug in alpha")
        cl.update_metadata("dashboard_chat-alpha", {"workspace": "alpha"})
        # A matching session in a DIFFERENT workspace
        cl.append("dashboard_chat-beta", "user", "the widget bug in beta")
        cl.update_metadata("dashboard_chat-beta", {"workspace": "beta"})
        return cl

    def test_scoped_to_current_workspace_by_default(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed_two_workspaces(tmp_path)
        # Resolve caller identity to the alpha-workspace session.
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard_chat-self")
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "widget bug"})
        assert "dashboard_chat-alpha" in out  # EB-cc3: same workspace surfaces
        assert "dashboard_chat-beta" not in out  # other workspace hidden

    def test_all_workspaces_opt_in(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed_two_workspaces(tmp_path)
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard_chat-self")
        out = mcp_core._call_tool_inner(
            "search_chat_history", {"query": "widget bug", "all_workspaces": True}
        )
        assert "dashboard_chat-alpha" in out
        assert "dashboard_chat-beta" in out  # opt-in surfaces both

    def test_caller_without_workspace_scopes_to_default_not_all(self, tmp_path, monkeypatch):
        # An established caller without workspace metadata must NOT fail open to
        # every workspace. It scopes to the "default" bucket (unset workspace).
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed_two_workspaces(tmp_path)
        # Add an unset-workspace ("default" bucket) match.
        cl = ConversationLog(base_dir=tmp_path / "sessions")
        cl.append("dashboard_chat-default", "user", "the widget bug in default ws")
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:no-workspace")
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "widget bug"})
        assert "dashboard_chat-default" in out  # default bucket included
        assert "dashboard_chat-alpha" not in out  # named workspaces excluded
        assert "dashboard_chat-beta" not in out


class TestSessionKeySafety:
    def test_get_chat_session_rejects_traversal_key(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        for bad in ("../../etc/passwd", "x/..\\y", "a/../b"):
            out = mcp_core._call_tool_inner("get_chat_session", {"session_key": bad})
            assert "Invalid session_key" in out

    def test_get_chat_session_redacts_key_on_not_found(self, tmp_path, monkeypatch):
        # The not_found early return must never reflect the LLM-supplied key —
        # a crafted credential-bearing key must not appear in the output.
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": SAMPLE_SLACK_BOT_TOKEN})
        assert SAMPLE_SLACK_BOT_TOKEN not in out
        assert "fp:" in out  # not-found now returns a fingerprint, not the raw/echoed key


class TestGetChatSessionWorkspaceGate:
    def _seed(self, home):
        sessions = home / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        cl = ConversationLog(base_dir=sessions)
        cl.append("dashboard_chat-self", "user", "alpha caller")
        cl.update_metadata("dashboard_chat-self", {"workspace": "alpha"})
        cl.append("dashboard_chat-alpha", "user", "secret alpha content")
        cl.update_metadata("dashboard_chat-alpha", {"workspace": "alpha"})
        cl.append("dashboard_chat-beta", "user", "secret beta content")
        cl.update_metadata("dashboard_chat-beta", {"workspace": "beta"})
        return cl

    def test_same_workspace_allowed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed(tmp_path)
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard_chat-self")
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-alpha"})
        assert "secret alpha content" in out

    def test_cross_workspace_denied(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed(tmp_path)
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard_chat-self")
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-beta"})
        assert "Access denied" in out
        assert "secret beta content" not in out

    def test_cross_workspace_all_workspaces_opt_in(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        self._seed(tmp_path)
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard_chat-self")
        out = mcp_core._call_tool_inner(
            "get_chat_session", {"session_key": "dashboard_chat-beta", "all_workspaces": True}
        )
        assert "secret beta content" in out


# ── A long read and the tool-reply cut ──
#
# The tool layer keeps the first ``MAX_RESPONSE_LEN`` characters of a sanitized reply,
# so a long read must arrive whole and name the ``max_messages`` that reads the rest,
# and a reply that fits must not change.

_LONG_KEY = "dashboard_chat-long"
_LONG_ROW = re.compile(r"\*\*(?:User|Assistant):\*\* \[m(\d+)\] ")
_READ_REST = re.compile(
    r"Call get_chat_session again with the same arguments and max_messages=(\d+) to read "
    r"the last \1;"
)
#: How many messages a read with no ``max_messages`` asks for.
_DEFAULT_READ = next(f.default for f in GET_CHAT_SESSION_SCHEMA.fields if f.name == "max_messages")


def _seed_long(tmp_path, monkeypatch, sizes, fill="x", key=_LONG_KEY, lead=""):
    """One transcript, user and assistant in turn; each message's line as the reply shows it."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    log = ConversationLog(base_dir=sessions)
    rows = []
    for n, size in enumerate(sizes):
        role = "user" if n % 2 == 0 else "assistant"
        text = f"[m{n}] " + (lead if n == 0 else "") + fill * size
        log.append(key, role, text)
        rows.append(f"**{role.title()}:** {text}")
    return rows


def _read_long(key=_LONG_KEY, **args):
    """The reply the handler returns, and the text a caller receives after the cut."""
    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": key, **args})
    return out, build_tool_response(out)["content"][0]["text"]


def _whole_rows(sent, rows):
    """The messages *sent* carries, in reply order; each one must be whole, as sanitized."""
    found = []
    for line in sent.splitlines():
        if match := _LONG_ROW.match(line):
            found.append(int(match.group(1)))
            whole = sanitize_string(f".{rows[found[-1]]}.")[1:-1]
            assert line == whole, f"message {found[-1]} arrived cut"
    return found


def _as_rendered_today(rows, key=_LONG_KEY):
    lines = [f"\U0001f4dc Conversation: **{key}**  ·  `{key}`", ""]
    for row in rows:
        lines += [row, ""]
    return mcp_core._redact_history_output("\n".join(lines))


# U+0344 is one character in the transcript and two once the reply is NFC-normalized.
@pytest.mark.parametrize(
    "sizes,fill,max_messages",
    [
        ([1500, 3500] * 25, "x", None),
        ([2000] * 50, "x", None),
        ([1000] * 200, "x", 200),
        ([1200] * 50, "\u0344", None),
    ],
    ids=["worker-chat-50x2500", "50x2000", "200x1000", "nfc-lengthened-50x1200"],
)
def test_a_long_read_arrives_whole_and_names_the_rest(
    tmp_path, monkeypatch, sizes, fill, max_messages
):
    rows = _seed_long(tmp_path, monkeypatch, sizes, fill)
    wanted = list(range(len(rows) - (max_messages or _DEFAULT_READ), len(rows)))
    args = {"max_messages": max_messages} if max_messages else {}

    seen = []
    calls = 0
    while calls < len(wanted):
        out, sent = _read_long(**args)
        calls += 1
        assert len(sanitize_string(out)) <= MAX_RESPONSE_LEN, (
            f"get_chat_session answered {len(sanitize_string(out)):,} chars for "
            f"{len(wanted)} messages of about {sum(sizes) // len(sizes):,} chars; the "
            f"{MAX_RESPONSE_LEN:,}-char cut tears a message and drops every newer one"
        )
        seen += _whole_rows(sent, rows)
        rest = _READ_REST.search(sent)
        if not rest:
            break
        args = {"max_messages": int(rest.group(1))}

    assert calls > 1, "the read did not fit one reply, so its first reply names the rest"
    assert seen == wanted, "the replies hold every message of the read once, in order"


def test_a_fitted_read_still_redacts_the_messages_it_keeps(tmp_path, monkeypatch):
    rows = _seed_long(tmp_path, monkeypatch, [2000] * 50, lead=f"token {_TOKEN} ")

    out, sent = _read_long()

    assert _READ_REST.search(sent), "the read was fitted"
    assert _whole_rows(sent, [mcp_core._redact_history_output(row) for row in rows])[0] == 0
    assert _TOKEN not in out


def test_the_oldest_message_past_the_budget_still_names_the_rest(tmp_path, monkeypatch):
    rows = _seed_long(tmp_path, monkeypatch, [120_000] + [1000] * 9)

    _, sent = _read_long()
    rest = _READ_REST.search(sent)

    assert rest and int(rest.group(1)) == 9, "the note under the title survives the cut"
    _, sent = _read_long(max_messages=9)
    assert _whole_rows(sent, rows) == list(range(1, 10))


def test_a_newest_message_past_the_budget_leaves_the_older_ones_whole(tmp_path, monkeypatch):
    rows = _seed_long(tmp_path, monkeypatch, [1000] * 9 + [120_000])

    out, sent = _read_long()

    assert len(sanitize_string(out)) <= MAX_RESPONSE_LEN
    assert _whole_rows(sent, rows) == list(range(9))
    assert int(_READ_REST.search(sent).group(1)) == 1


@pytest.mark.parametrize(
    "sizes",
    [[500] * 10, [1000] * 50, [120_000]],
    ids=["short-chat", "50x1000", "one-message-past-the-cut"],
)
def test_a_read_the_fit_cannot_improve_is_unchanged(tmp_path, monkeypatch, sizes):
    rows = _seed_long(tmp_path, monkeypatch, sizes)

    out, _ = _read_long()

    assert out == _as_rendered_today(rows)


def test_a_reply_exactly_at_the_cut_is_unchanged(tmp_path, monkeypatch):
    """Measured as sanitized: a reply of exactly the cut is unchanged, one more character is fitted."""
    _seed_long(tmp_path, monkeypatch, [2000] * 49 + [1], key="dashboard_chat-0")
    probe, _ = _read_long("dashboard_chat-0")
    pad = MAX_RESPONSE_LEN - len(sanitize_string(probe))

    edge = _seed_long(tmp_path, monkeypatch, [2000] * 49 + [1 + pad], key="dashboard_chat-1")
    out, _ = _read_long("dashboard_chat-1")
    assert len(sanitize_string(out)) == MAX_RESPONSE_LEN
    assert out == _as_rendered_today(edge, "dashboard_chat-1")

    past = _seed_long(tmp_path, monkeypatch, [2000] * 49 + [2 + pad], key="dashboard_chat-2")
    out, sent = _read_long("dashboard_chat-2")
    shown = _whole_rows(sent, past)
    assert len(sanitize_string(out)) <= MAX_RESPONSE_LEN
    assert shown == list(range(len(shown)))
    assert int(_READ_REST.search(sent).group(1)) == len(past) - len(shown)


class TestLineTightenedBetweenCheckAndRead:
    """The privacy gate is re-asked AFTER the rows are read.

    Both tools check the metadata line, then read rows. A writer -- a same-key
    hand-over landing a restricted tab's rows, a second gateway on the same data
    home -- can tighten the line between the two, and a reader that trusted its
    first look would hand back rows the file now says are private. The re-check
    reads the line as it is once the rows are in hand.
    """

    @staticmethod
    def _tighten_on_read(monkeypatch, _method_name):
        """Tighten the line as the seam takes the transcript lock for the rows.

        The tightening writer takes the same lock, so it lands before the seam's
        hold (modelled here) or after it -- never inside; landing first, it is
        what the seam's own check sees, whichever plain read the seam wraps.
        """
        real_locked_stems = ConversationLog.locked_stems
        fired: set[str] = set()

        def _tighten_then_lock(self, stems):
            # The seam takes the whole lock set through ``locked_stems``.
            stems = list(stems)
            if any("dashboard_chat-1" in stem for stem in stems) and "done" not in fired:
                fired.add("done")
                self.update_metadata("dashboard_chat-1", {"memory_mode": "incognito"})
            return real_locked_stems(self, stems)

        monkeypatch.setattr(ConversationLog, "locked_stems", _tighten_then_lock)

    def test_search_drops_a_session_tightened_during_its_row_read(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        self._tighten_on_read(monkeypatch, "read_messages")
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "redis"})
        assert "dashboard_chat-1" not in out
        assert "redis.timeout" not in out

    def test_get_chat_session_refuses_a_session_tightened_during_its_row_read(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        self._tighten_on_read(monkeypatch, "recent")
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        assert "private" in out
        assert "redis.timeout" not in out

    def test_get_chat_session_refuses_an_unreadable_line_after_the_read(
        self, tmp_path, monkeypatch
    ):
        """Fail closed: a line that cannot be read once the rows are in hand."""
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        # The first look goes through ``get_metadata`` (a bare dict, unreadable
        # reads as {}); the re-check is the one caller of the status form here.
        real_status = ConversationLog.get_metadata_status

        def _unreadable(self, key):
            if key == "dashboard_chat-1":
                return {}, False
            return real_status(self, key)

        monkeypatch.setattr(ConversationLog, "get_metadata_status", _unreadable)
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        # An unreadable line is a transient failure, not a measured privacy mode:
        # the rows are withheld, and the user is told to retry, not that the chat
        # is private.
        assert "redis.timeout" not in out
        assert "private" not in out
        assert "retry" in out.lower() or "being written" in out.lower()


class TestABusyTranscriptSaysRetry:
    def test_get_chat_session_says_busy_not_private(self, tmp_path, monkeypatch):
        from kiro_crew.history import TranscriptBusy

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)

        def _busy(self, key, *args, **kwargs):
            raise TranscriptBusy("held by another writer")

        monkeypatch.setattr(ConversationLog, "derive_recent", _busy)
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
        assert "try again" in out
        assert "private" not in out
        assert "redis.timeout" not in out

    def test_search_skips_a_busy_session_and_keeps_the_rest(self, tmp_path, monkeypatch):
        from kiro_crew.history import TranscriptBusy

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        real = ConversationLog.derive_messages

        def _busy_for_one(self, key):
            if key == "dashboard_chat-1":
                raise TranscriptBusy("held by another writer")
            return real(self, key)

        monkeypatch.setattr(ConversationLog, "derive_messages", _busy_for_one)
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "redis"})
        assert "dashboard_chat-1" not in out
        assert not out.startswith("Error")


class TestPostMergeHardening:
    """Post-merge security-review hardening regressions."""

    # Redact BEFORE inserting <<<>>> markers so a query that is a substring
    # of a secret in stored content can't split the token and defeat redaction.
    def test_snippet_redacts_credential_even_when_query_is_prefix(self):
        content = f"the cred {SAMPLE_SLACK_BOT_TOKEN} was rotated"
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], "xoxb")
        assert SAMPLE_SLACK_BOT_TOKEN not in snip
        assert "REDACTED" in snip

    # Casefold length expansion (ß→ss) must not misalign the wrap.
    def test_snippet_casefold_length_expansion_aligned(self):
        content = "die Straße is the street"
        snip = mcp_core._extract_history_snippet([{"role": "user", "content": content}], "straße")
        # The exact matched original text is wrapped, nothing swallowed/shifted.
        assert "<<<Straße>>>" in snip

    # Snippet must come from user/assistant content, not a tool trace.
    def test_snippet_skips_tool_role(self):
        msgs = [
            {"role": "tool", "content": "[trace] redis health probe ok status=200"},
            {"role": "user", "content": "how do I tune the redis timeout?"},
        ]
        snip = mcp_core._extract_history_snippet(msgs, "redis")
        assert "trace" not in snip
        assert "tune the" in snip

    # A non-string workspace value must bucket to "default", not compare
    # unequal and silently hide the session.
    def test_ws_bucket_normalizes_non_string(self):
        assert mcp_core._ws_bucket(["alpha"]) == "default"
        assert mcp_core._ws_bucket(None) == "default"
        assert mcp_core._ws_bucket("") == "default"
        assert mcp_core._ws_bucket("alpha") == "alpha"

    # An impossible calendar date must error, not silently return unfiltered.
    def test_impossible_date_errors(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        out = mcp_core._call_tool_inner(
            "search_chat_history", {"query": "redis", "before": "2026-02-30"}
        )
        assert "Invalid 'before' date" in out

    # The not-found path must NOT echo the raw key (markdown injection);
    # it returns a fingerprint instead.
    def test_not_found_does_not_reflect_raw_key(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        _seed_sessions(tmp_path)
        payload = "click[here](mailto:attacker-example)"
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": payload})
        assert payload not in out
        assert "fp:" in out

    # ".." as a substring (not a path component) must NOT be rejected, so
    # search and read agree on which keys are valid.
    def test_dotdot_substring_key_allowed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        cl = ConversationLog(base_dir=tmp_path / "sessions")
        (tmp_path / "sessions").mkdir(parents=True, exist_ok=True)
        cl.append("dashboard_chat-2..3", "user", "redis notes here")
        out = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-2..3"})
        assert "Invalid session_key" not in out
        assert "redis notes here" in out

    # Many high-score cross-workspace decoys must not starve a real
    # default-bucket caller match ranked below the old limit*3 window.
    def test_no_starvation_from_cross_workspace_decoys(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        sessions = tmp_path / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        cl = ConversationLog(base_dir=sessions)
        # 35 alpha-workspace decoys that score very high on "widget"
        for i in range(35):
            cl.append(f"decoy-{i}", "user", ("widget " * 30))
            cl.update_metadata(f"decoy-{i}", {"workspace": "alpha"})
        # one real default-bucket match
        cl.append("real", "user", "the widget bug we discussed")
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:no-workspace")
        out = mcp_core._call_tool_inner("search_chat_history", {"query": "widget", "limit": 5})
        assert "real" in out
        assert "decoy-" not in out


class TestRepeatSearchReads:
    SESSIONS = 60
    LIMIT = 5

    @pytest.fixture
    def sessions(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        # Each call below stands for a call made after the whole-listing memo expired.
        monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)
        base = tmp_path / "sessions"
        base.mkdir(parents=True)
        cl = ConversationLog(base_dir=base)
        oldest = datetime(2020, 1, 1, tzinfo=UTC).timestamp()
        for i in range(self.SESSIONS):
            key = f"dashboard_chat-{i:03d}"
            cl.append(key, "user", f"question {i} about the deploy pipeline")
            cl.append(key, "assistant", "x" * 200)
            os.utime(base / f"{key}.jsonl", (oldest + i, oldest + i))
        # The gateway's index worker has indexed these quiet transcripts, as it does in
        # an install, so the search reads their text from the index.
        report = ConversationLog(base_dir=base)._catalog_projection.backfill_index(
            budget_secs=FALLBACK_TIMEOUT_SECS
        )
        assert report["indexed"] == self.SESSIONS
        return base

    @classmethod
    def _counted_search(cls, base, query: str, **extra) -> tuple[str, int]:
        """The tool's answer and how many times it opened a transcript under *base*.

        Counted at ``open`` itself rather than by an audit hook, so the count is the
        same on every platform. A read through ``os.open`` is not counted; no
        transcript reader uses it.
        """
        prefix = os.path.normcase(os.fspath(base))
        opened = 0

        def counting_open(file, *args, **kwargs):
            nonlocal opened
            if isinstance(file, (str, bytes, os.PathLike)):
                path = os.path.normcase(os.fsdecode(file))
                if path.startswith(prefix) and path.endswith(".jsonl"):
                    opened += 1
            return _REAL_OPEN(file, *args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(builtins, "open", counting_open)
            patch.setattr(io, "open", counting_open)
            out = mcp_core._call_tool_inner(
                "search_chat_history",
                {"query": query, "limit": cls.LIMIT, "all_workspaces": True, **extra},
            )
        return out, opened

    @staticmethod
    def _keys(out: str) -> list[str]:
        return [line.split("`")[1] for line in out.splitlines() if line.startswith("**")]

    def test_a_repeat_search_opens_only_the_transcripts_it_returns(self, sessions):
        first, opened_first = self._counted_search(sessions, "deploy")
        second, opened_second = self._counted_search(sessions, "deploy")
        third, opened_third = self._counted_search(sessions, "deploy pipeline")
        assert opened_first >= self.SESSIONS
        assert first == second
        rows = len(self._keys(second))
        assert rows == self.LIMIT
        # Each returned row reads its own metadata line and its rows for the excerpt.
        budget = 2 * rows
        assert opened_second <= budget and opened_third <= budget, (
            f"search_chat_history opened {opened_second} and {opened_third} transcripts on"
            f" calls 2 and 3 with none changed ({opened_first} on call 1, {rows} rows"
            f" returned); a repeat search reads only what changed and what it returns"
        )

    def test_another_writers_append_shows_on_the_next_search(self, sessions):
        self._counted_search(sessions, "deploy")
        oldest = "dashboard_chat-000"
        with open(sessions / f"{oldest}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"role": "assistant", "content": "the quokka rollout"}) + "\n")
        found, _ = self._counted_search(sessions, "quokka")
        assert self._keys(found) == [oldest]
        # Every seeded session was last active in 2020; the append moved this one past it.
        dated, _ = self._counted_search(sessions, "deploy", after="2021-01-01")
        assert self._keys(dated) == [oldest]
