"""Tests for the shared Slack sessions view.

Covers the helpers in ``kiro_crew.slack.sessions_view`` that the slash command
``/<command> sessions``, the ``sessions`` keyword in DMs, and the App
Home Tab all share, plus the keyword handler in
``kiro_crew.slack.handler`` which delegates to those helpers.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from redaction_structured_cases import github_classic
from source_corpus import parsed_candidates

from conftest import MockSlackClient
from kiro_crew.security.redaction import CREDENTIAL_REDACTION_TAGS
from kiro_crew.slack import sessions_view
from kiro_crew.slack.handler import _handle_sessions_command, _is_sessions_keyword
from kiro_crew.slack.sessions_view import (
    _SESSION_KIND_DASHBOARD,
    _SESSION_KIND_OTHER,
    _SESSION_KIND_TASKRUNNER,
    SESSIONS_INCLUDE_ENDED_ARGS,
    _build_sessions_blocks,
    _classify_session_key,
    _collect_recent_sessions,
    _collect_recent_sessions_off_loop,
    _default_session_title,
    sessions_include_ended,
)
from kiro_crew.testing.wait import await_until

_KEY = github_classic(seed=17)  # a token the credential plan redacts


def _write_jsonl(
    path: Path,
    *,
    title: str = "",
    agent: str = "",
    messages: list | None = None,
    closed: bool = False,
    closed_at: float | None = None,
) -> None:
    """Write a session JSONL file with an optional metadata line and messages.

    *closed* / *closed_at* write the dismissal record the End button leaves
    behind, so a test can build a row the user has already ended.
    """
    lines: list[str] = []
    meta: dict = {"_type": "metadata"}
    if title:
        meta["title"] = title
    if agent:
        meta["agent"] = agent
    if closed:
        meta["closed"] = True
        meta["closed_at"] = time.time() if closed_at is None else closed_at
    if title or agent or closed:
        lines.append(json.dumps(meta))
    for role, content in messages or []:
        lines.append(json.dumps({"role": role, "content": content}))
    path.write_text("\n".join(lines), encoding="utf-8")


# _classify_session_key / _default_session_title


class TestClassifySessionKey:
    @pytest.mark.parametrize(
        "key,expected",
        [
            ("dashboard:chat-1-123", _SESSION_KIND_DASHBOARD),
            ("dashboard_chat-1-123", _SESSION_KIND_DASHBOARD),
            ("taskrunner:abc-task1", _SESSION_KIND_TASKRUNNER),
            ("taskrunner_proj_task1", _SESSION_KIND_TASKRUNNER),
            ("cron:job-id", _SESSION_KIND_OTHER),
            ("subagent:abc", _SESSION_KIND_OTHER),
            ("_bg", _SESSION_KIND_OTHER),
            ("", _SESSION_KIND_OTHER),
        ],
    )
    def test_classify(self, key, expected):
        assert _classify_session_key(key) == expected


class TestDefaultSessionTitle:

    @pytest.mark.parametrize(
        ("key", "kind", "expected"),
        [
            pytest.param(
                "dashboard:chat-1-123",
                _SESSION_KIND_DASHBOARD,
                "Dashboard chat-1-123",
                id="test_dashboard_colon",
            ),
            pytest.param(
                "dashboard_chat-1-123",
                _SESSION_KIND_DASHBOARD,
                "Dashboard chat-1-123",
                id="test_dashboard_underscore",
            ),
            pytest.param(
                "taskrunner_run-foo",
                _SESSION_KIND_TASKRUNNER,
                "Task Runner run-foo",
                id="test_taskrunner_underscore",
            ),
            pytest.param(
                "taskrunner:run:42",
                _SESSION_KIND_TASKRUNNER,
                "Task Runner 42",
                id="test_taskrunner_colon",
            ),
        ],
    )
    def test_default_title(self, key, kind, expected):
        assert _default_session_title(key, kind) == expected

    def test_taskrunner_underscore_run_id_format(self):
        # Production format is ``taskrunner_run_<task_id>`` (after _safe_key
        # mangles colons to underscores). Old slash code used split('_', 2)[-1]
        # to render this as ``Task Runner <task_id>``; verify parity.
        assert (
            _default_session_title("taskrunner_run_42", _SESSION_KIND_TASKRUNNER)
            == "Task Runner 42"
        )
        assert (
            _default_session_title("taskrunner_abc_step1", _SESSION_KIND_TASKRUNNER)
            == "Task Runner step1"
        )

    def test_other_returns_key_unchanged(self):
        assert _default_session_title("cron:abc", _SESSION_KIND_OTHER) == "cron:abc"


# _collect_recent_sessions


class TestCollectRecentSessions:
    @pytest.fixture
    def sess_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "sessions"
        d.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", d)
        return d

    def test_missing_dir_returns_empty(self, tmp_path, monkeypatch):
        # Point at a directory that doesn't exist
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", tmp_path / "nope")
        assert _collect_recent_sessions(None) == []

    def test_reads_dashboard_session(self, sess_dir):
        _write_jsonl(
            sess_dir / "dashboard_chat-1-100.jsonl",
            title="Hello world",
            agent="kirocrew",
            messages=[("user", "hi"), ("assistant", "hello")],
        )
        rows = _collect_recent_sessions(None)
        assert len(rows) == 1
        row = rows[0]
        # Filename uses _ but the canonical key uses :
        assert row["key"] == "dashboard:chat-1-100"
        assert row["title"] == "Hello world"
        assert row["agent"] == "kirocrew"
        assert row["kind"] == _SESSION_KIND_DASHBOARD
        assert row["active"] is False
        assert row["msgs"] == [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]

    def test_reads_taskrunner_session_with_default_title(self, sess_dir):
        _write_jsonl(
            sess_dir / "taskrunner_run-foo.jsonl",
            messages=[("user", "do task"), ("assistant", "done")],
        )
        rows = _collect_recent_sessions(None)
        assert len(rows) == 1
        row = rows[0]
        assert row["key"] == "taskrunner_run-foo"
        assert row["kind"] == _SESSION_KIND_TASKRUNNER
        # No metadata line → default title kicks in
        assert row["title"] == "Task Runner run-foo"
        # No metadata agent → defaults to kirocrew
        assert row["agent"] == "kirocrew"

    def test_filters_by_kind(self, sess_dir):
        _write_jsonl(sess_dir / "dashboard_a.jsonl", title="A", messages=[("user", "x")])
        _write_jsonl(sess_dir / "taskrunner_b.jsonl", title="B", messages=[("user", "y")])
        _write_jsonl(sess_dir / "cron_c.jsonl", title="C", messages=[("user", "z")])

        dash = _collect_recent_sessions(None, kind=_SESSION_KIND_DASHBOARD)
        assert {r["title"] for r in dash} == {"A"}

        tr = _collect_recent_sessions(None, kind=_SESSION_KIND_TASKRUNNER)
        assert {r["title"] for r in tr} == {"B"}

        other = _collect_recent_sessions(None, kind=_SESSION_KIND_OTHER)
        assert {r["title"] for r in other} == {"C"}

    def test_sorts_by_mtime_descending(self, sess_dir):
        old = sess_dir / "dashboard_old.jsonl"
        new = sess_dir / "dashboard_new.jsonl"
        _write_jsonl(old, title="old", messages=[("user", "a")])
        _write_jsonl(new, title="new", messages=[("user", "a")])
        # Force older mtime on `old`
        past = time.time() - 3600
        import os

        os.utime(old, (past, past))

        rows = _collect_recent_sessions(None)
        assert [r["title"] for r in rows] == ["new", "old"]

    def test_caps_at_limit(self, sess_dir):
        for i in range(15):
            _write_jsonl(
                sess_dir / f"dashboard_chat-{i}.jsonl",
                title=f"chat {i}",
                messages=[("user", "x")],
            )
        rows = _collect_recent_sessions(None, limit=5)
        assert len(rows) == 5

    def test_caps_message_preview(self, sess_dir):
        msgs = [("user", f"m{i}") for i in range(20)]
        _write_jsonl(sess_dir / "dashboard_chat-1.jsonl", title="t", messages=msgs)
        row = _collect_recent_sessions(None)[0]
        # Default preview is the last 5 messages
        assert len(row["msgs"]) == 5
        assert row["msgs"][-1]["content"] == "m19"

    def test_a_reply_has_the_last_word_a_later_row_carries(self, sess_dir):
        text = {"role": "assistant", "at": 6, "text": "ran."}
        late = {"late": [{"mid": "m-r", "meta": {"row_text": text}}]}
        rows = [
            {"role": "assistant", "content": "It is ", "meta": {"mid": "m-r"}},
            {"role": "tool", "content": "Tool: run", "meta": {"mid": "m-t", "crew_tool": late}},
        ]
        path = sess_dir / "dashboard_chat-1.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        [row] = _collect_recent_sessions(None)
        assert row["msgs"] == [{"role": "assistant", "content": "It is ran."}]

    def test_skips_symlinks(self, sess_dir, tmp_path):
        real = tmp_path / "real.jsonl"
        _write_jsonl(real, title="real", messages=[("user", "x")])
        link = sess_dir / "dashboard_real.jsonl"
        link.symlink_to(real)
        # Symlink-only session is skipped
        assert _collect_recent_sessions(None) == []

    def test_skips_empty_file(self, sess_dir):
        (sess_dir / "dashboard_empty.jsonl").write_text("", encoding="utf-8")
        assert _collect_recent_sessions(None) == []

    def test_skips_malformed_lines(self, sess_dir):
        path = sess_dir / "dashboard_bad.jsonl"
        path.write_text(
            "\n".join(
                [
                    json.dumps({"_type": "metadata", "title": "ok"}),
                    "not json",
                    json.dumps({"role": "user", "content": "hi"}),
                ]
            ),
            encoding="utf-8",
        )
        rows = _collect_recent_sessions(None)
        assert len(rows) == 1
        assert rows[0]["title"] == "ok"
        assert rows[0]["msgs"] == [{"role": "user", "content": "hi"}]

    def test_skips_valid_json_lines_that_are_not_records(self, sess_dir):
        path = sess_dir / "dashboard_non_record.jsonl"
        path.write_text(
            "\n".join(
                [
                    json.dumps({"_type": "metadata", "title": "ok"}),
                    "null",
                    json.dumps(["not", "a", "record"]),
                    json.dumps({"role": "user", "content": "hi"}),
                ]
            ),
            encoding="utf-8",
        )

        rows = _collect_recent_sessions(None)

        assert rows[0]["msgs"] == [{"role": "user", "content": "hi"}]

    def test_truncates_long_message_content(self, sess_dir):
        big = "x" * 10000
        _write_jsonl(sess_dir / "dashboard_a.jsonl", title="t", messages=[("user", big)])
        row = _collect_recent_sessions(None)[0]
        # _SESSIONS_MAX_MSG_CHARS = 4000
        assert len(row["msgs"][0]["content"]) == 4000

    def test_active_marker_uses_session_manager(self, sess_dir):
        _write_jsonl(sess_dir / "dashboard_chat-1.jsonl", title="t", messages=[("user", "x")])

        sessions = MagicMock()
        sessions.has_session.return_value = True
        rows = _collect_recent_sessions(sessions)
        assert rows[0]["active"] is True
        sessions.has_session.assert_called_with("dashboard:chat-1")

        sessions.has_session.return_value = False
        rows = _collect_recent_sessions(sessions)
        assert rows[0]["active"] is False

    def test_skips_non_user_assistant_roles(self, sess_dir):
        path = sess_dir / "dashboard_mixed.jsonl"
        path.write_text(
            "\n".join(
                [
                    json.dumps({"_type": "metadata", "title": "t"}),
                    json.dumps({"role": "system", "content": "ignore me"}),
                    json.dumps({"role": "user", "content": "keep"}),
                    json.dumps({"role": "tool", "content": "ignore"}),
                ]
            ),
            encoding="utf-8",
        )
        row = _collect_recent_sessions(None)[0]
        assert row["msgs"] == [{"role": "user", "content": "keep"}]


# _build_sessions_blocks


# Ended rows


class _LiveKeys:
    """SessionManager stand-in whose live keys are a fixed set."""

    def __init__(self, *keys: str) -> None:
        self._keys = set(keys)

    def has_session(self, key: str) -> bool:
        return key in self._keys


class TestEndedRowsLeaveTheList:
    """The End button's promise: the row goes away and frees its slot."""

    @pytest.fixture
    def sess_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "sessions"
        d.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", d)
        return d

    def test_dismissed_row_is_left_out(self, sess_dir):
        _write_jsonl(sess_dir / "slack_C1.100.jsonl", title="kept")
        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="ended by me", closed=True)
        titles = [r["title"] for r in _collect_recent_sessions(None)]
        assert titles == ["kept"]

    def test_dismissed_row_frees_its_slot(self, sess_dir):
        """The regression: an ended row must not spend one of ``limit`` slots.

        Eleven transcripts, one of them dismissed, limit ten. The ten real ones
        must all come back — if the dismissed row were merely skipped after the
        cap was counted, the oldest real session would be pushed off instead.
        """
        now = time.time()
        for i in range(10):
            p = sess_dir / f"slack_C1.10{i:02d}.jsonl"
            _write_jsonl(p, title=f"real {i}")
            os.utime(p, (now - 100 - i, now - 100 - i))
        dismissed = sess_dir / "slack_C1.9999.jsonl"
        _write_jsonl(dismissed, title="ended by me", closed=True)
        os.utime(dismissed, (now, now))  # newest, so it sorts first

        rows = _collect_recent_sessions(None, limit=10)
        titles = [r["title"] for r in rows]
        assert "ended by me" not in titles
        assert titles == [f"real {i}" for i in range(10)]

    def test_opt_in_returns_the_dismissed_row_flagged(self, sess_dir):
        _write_jsonl(sess_dir / "slack_C1.100.jsonl", title="kept")
        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="ended by me", closed=True)
        rows = _collect_recent_sessions(None, include_ended=True)
        by_title = {r["title"]: r for r in rows}
        assert set(by_title) == {"kept", "ended by me"}
        assert by_title["ended by me"]["ended"] is True
        assert by_title["kept"]["ended"] is False

    def test_live_session_outranks_the_dismissal(self, sess_dir):
        """A resumed conversation is listed immediately, flag still on disk."""
        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="came back", closed=True)
        rows = _collect_recent_sessions(_LiveKeys("slack_C1.200"))
        assert [r["title"] for r in rows] == ["came back"]
        assert rows[0]["ended"] is False
        assert rows[0]["active"] is True

    def test_a_later_write_does_not_undo_the_dismissal(self, sess_dir):
        """Housekeeping writes must not resurface the row.

        Consolidation, skill extraction and auto-titling write the file after the
        dismissal is stamped, so an mtime-vs-``closed_at`` rule would resurface the row.
        """
        path = sess_dir / "slack_C1.200.jsonl"
        stamped = time.time() - 60
        _write_jsonl(path, title="ended by me", closed=True, closed_at=stamped)
        os.utime(path, (stamped + 30, stamped + 30))  # written 30s AFTER the End
        assert _collect_recent_sessions(None) == []

    def test_absent_and_false_flags_are_both_listed(self, sess_dir):
        _write_jsonl(sess_dir / "slack_C1.100.jsonl", title="no flag")
        path = sess_dir / "slack_C1.200.jsonl"
        path.write_text(
            json.dumps({"_type": "metadata", "title": "flag false", "closed": False}) + "\n",
            encoding="utf-8",
        )
        assert {r["title"] for r in _collect_recent_sessions(None)} == {"no flag", "flag false"}

    def test_metadata_only_read_still_sees_the_flag(self, sess_dir):
        """``with_messages=False`` reads line 0 only, which is where the flag is."""
        _write_jsonl(
            sess_dir / "slack_C1.200.jsonl",
            title="ended by me",
            closed=True,
            messages=[("user", "hi")],
        )
        rows = sessions_view._collect_neutral(
            None, sessions_dir=sess_dir, with_messages=False
        )
        assert rows == []


class _LiveChannel:
    """SessionManager stand-in that unfolds channel stems, as the real one does.

    ``history._safe_key`` folds the ``:`` in ``slack:C1.200`` to ``_``, so the
    filename is ``slack_C1.200.jsonl`` and the fold cannot be inverted from the
    name alone. The real manager answers from the session map.
    """

    def __init__(self, *keys: str) -> None:
        self._keys = set(keys)

    def channel_key_for_stem(self, stem: str) -> str:
        for key in self._keys:
            if key.replace(":", "_") == stem:
                return key
        return ""

    def has_session(self, key: str) -> bool:
        return key in self._keys


class TestChannelStemsResolveToTheirRealKey:
    """A folded filename must not read as an idle session."""

    @pytest.fixture
    def sess_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "sessions"
        d.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", d)
        return d

    def test_live_channel_session_is_not_read_as_idle(self, sess_dir):
        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="live thread")
        rows = _collect_recent_sessions(_LiveChannel("slack:C1.200"))
        assert rows[0]["active"] is True
        assert rows[0]["key"] == "slack:C1.200"

    def test_a_live_dismissed_channel_row_stays_listed(self, sess_dir):
        """The consequence the fold hid: a running session vanishing from view.

        Read under the folded spelling the session looks idle, so a dismissal on
        its transcript would hide a conversation that is still running, and the
        row's End button would carry a key naming no live session.
        """
        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="live thread", closed=True)
        rows = _collect_recent_sessions(_LiveChannel("slack:C1.200"))
        assert [r["title"] for r in rows] == ["live thread"]
        assert rows[0]["ended"] is False

    def test_unknown_stem_keeps_the_folded_spelling(self, sess_dir):
        """An empty resolver answer means "not knowable", never "guess"."""
        _write_jsonl(sess_dir / "slack_C1.999.jsonl", title="unmapped")
        rows = _collect_recent_sessions(_LiveChannel("slack:C1.200"))
        assert [(r["key"], r["active"]) for r in rows] == [("slack_C1.999", False)]

    def test_dashboard_stem_still_unfolds_without_the_resolver(self, sess_dir):
        _write_jsonl(sess_dir / "dashboard_chat-1-100.jsonl", title="tab")
        rows = _collect_recent_sessions(_LiveKeys("dashboard:chat-1-100"))
        assert rows[0]["key"] == "dashboard:chat-1-100"
        assert rows[0]["active"] is True

    def test_a_raising_resolver_does_not_break_the_listing(self, sess_dir):
        class _Boom:
            def channel_key_for_stem(self, stem: str) -> str:
                raise RuntimeError("map unreadable")

            def has_session(self, key: str) -> bool:
                return False

        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="still listed")
        rows = _collect_recent_sessions(_Boom())
        assert [r["title"] for r in rows] == ["still listed"]

    def test_an_answer_that_does_not_fold_back_is_refused(self, sess_dir):
        """The resolver is verified, not trusted.

        A key the filename does not fold to would put this row's End and Resume
        buttons on one conversation while the transcript belongs to another.
        """

        class _WrongKey:
            def channel_key_for_stem(self, stem: str) -> str:
                return "slack:SOMEONE.else"

            def has_session(self, key: str) -> bool:
                return key == "slack:SOMEONE.else"

        _write_jsonl(sess_dir / "slack_C1.200.jsonl", title="mine")
        rows = _collect_recent_sessions(_WrongKey())
        assert [(r["key"], r["active"]) for r in rows] == [("slack_C1.200", False)]


class TestEndedRowRendering:
    """An opted-in list has to show WHICH rows the user ended."""

    def _row(self, **over) -> dict:
        row = {
            "key": "slack_C1.200",
            "title": "ended by me",
            "agent": "kirocrew",
            "mtime": 0.0,
            "active": False,
            "ended": True,
            "kind": _SESSION_KIND_OTHER,
            "msgs": [],
        }
        row.update(over)
        return row

    def test_task_card_marks_an_ended_row(self):
        blocks = _build_sessions_blocks([self._row()])
        assert "🛑" in blocks[0]["title"]

    def test_task_card_keeps_idle_and_active_glyphs(self):
        idle = _build_sessions_blocks([self._row(ended=False)])
        live = _build_sessions_blocks([self._row(ended=False, active=True)])
        assert "⚫" in idle[0]["title"]
        assert "🟢" in live[0]["title"]

    def test_home_tab_marks_an_ended_row(self):
        blocks = _build_sessions_blocks([self._row()], for_home_tab=True)
        assert "🛑" in blocks[0]["text"]["text"]

    def test_rendering_tolerates_a_row_without_the_key(self):
        """Older collectors and monkeypatched ones return no ``ended`` key."""
        row = self._row()
        del row["ended"]
        assert "⚫" in _build_sessions_blocks([row])[0]["title"]
        assert "⚫" in _build_sessions_blocks([row], for_home_tab=True)[0]["text"]["text"]


class TestSessionsIncludeEndedArgument:
    """Typing the opt-in has to reach a handler and be read there."""

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("", False),
            ("sessions", False),
            ("all", True),
            ("ended", True),
            ("sessions all", True),
            ("sessions ended", True),
            ("  SESSIONS   All  ", True),
            ("allowlist", False),
        ],
    )
    def test_parses_either_half_of_the_phrase(self, text, expected):
        assert sessions_include_ended(text) is expected

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("sessions", True),
            (" Sessions ", True),
            ("sessions all", True),
            ("sessions ended", True),
            ("sessions foo", False),
            ("sessions all extra", False),
            ("session", False),
        ],
    )
    def test_keyword_admits_exactly_the_argument_it_reads(self, text, expected):
        """The matcher and the reader share one vocabulary.

        A form the matcher rejects never reaches the sessions handler at all,
        so it would be sent to the agent as ordinary chat. Any word the reader
        acts on must therefore be a word the matcher lets through.
        """
        assert _is_sessions_keyword(text) is expected

    def test_every_accepted_argument_is_admitted_by_the_keyword(self):
        for word in SESSIONS_INCLUDE_ENDED_ARGS:
            assert _is_sessions_keyword(f"sessions {word}") is True
            assert sessions_include_ended(f"sessions {word}") is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command", "include_ended"),
        [
            pytest.param("sessions all", True, id="test_keyword_handler_forwards_the_opt_in"),
            pytest.param("sessions", False, id="test_keyword_handler_defaults_to_hiding_ended"),
        ],
    )
    async def test_keyword_handler_include_ended(self, command, include_ended):
        seen: dict = {}

        async def _fake(sessions, **kwargs):
            seen.update(kwargs)
            return []

        slack = MockSlackClient()
        with patch("kiro_crew.slack.handler._collect_recent_sessions_off_loop", _fake):
            await _handle_sessions_command(command, slack, "D1", "1.0", "1.0", "slack:D1", None)
        assert seen["include_ended"] is include_ended


class TestBuildSessionsBlocks:

    def test_empty_input(self):
        assert _build_sessions_blocks([]) == []

    def test_single_row_emits_card_and_actions(self):
        rows = [
            {
                "key": "dashboard:chat-1",
                "title": "Hello",
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [{"role": "user", "content": "hi"}],
            }
        ]
        blocks = _build_sessions_blocks(rows)
        # task_card + actions, no trailing divider for last row
        kinds = [b.get("type") for b in blocks]
        assert kinds == ["task_card", "actions"]
        # Resume button has the canonical action_id and value JSON
        button = blocks[1]["elements"][0]
        assert button["action_id"] == "mc_session_resume_dashboard:chat-1"
        payload = json.loads(button["value"])
        assert payload == {"key": "dashboard:chat-1", "title": "Hello"}

    def test_multiple_rows_have_divider_between(self):
        rows = [
            {
                "key": f"dashboard:chat-{i}",
                "title": f"t{i}",
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [],
            }
            for i in range(3)
        ]
        blocks = _build_sessions_blocks(rows)
        # 3 rows × (task_card + actions) + 2 dividers = 8 blocks
        assert len(blocks) == 8
        assert blocks[2]["type"] == "divider"
        assert blocks[5]["type"] == "divider"

    @pytest.mark.parametrize(
        ("key", "title", "active", "status", "icon"),
        [
            pytest.param(
                "dashboard:active",
                "running",
                True,
                "in_progress",
                "🟢",
                id="test_active_session_uses_in_progress_status",
            ),
            pytest.param(
                "dashboard:done",
                "done",
                False,
                "complete",
                "⚫",
                id="test_inactive_session_uses_complete_status",
            ),
        ],
    )
    def test_session_status(self, key, title, active, status, icon):
        rows = [
            {
                "key": key,
                "title": title,
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": active,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [],
            }
        ]
        card = _build_sessions_blocks(rows)[0]
        assert card["status"] == status
        assert icon in card["title"]

    @pytest.mark.parametrize(
        ("title", "agent"),
        [
            # ASK-style credential pattern is redacted by redact_credentials
            pytest.param(
                f"{_KEY} secret", "kirocrew", id="test_redacts_credentials_in_title"
            ),
            # Parity with title: agent strings are redacted before reaching session_task_card.
            pytest.param("ok", _KEY, id="test_redacts_credentials_in_agent"),
        ],
    )
    def test_redacts_credentials(self, title, agent):
        rows = [
            {
                "key": "dashboard:k",
                "title": title,
                "agent": agent,
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [],
            }
        ]
        card = _build_sessions_blocks(rows)[0]
        assert _KEY not in card["title"]

    def test_redacts_credentials_in_message_content(self):
        """Content for each preview message is redacted via session_task_card → _msg_elements."""
        rows = [
            {
                "key": "dashboard:k",
                "title": "ok",
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [
                    {"role": "user", "content": f"leak {_KEY}"},
                    {"role": "assistant", "content": f"another {_KEY}"},
                ],
            }
        ]
        # task_card details payload contains the rich_text_list; serialize for substring search
        card = _build_sessions_blocks(rows)[0]
        rendered = json.dumps(card)
        assert _KEY not in rendered

    def test_redacts_exfiltration_urls_in_message_content(self):
        """Message content is redacted before it is posted to Slack.

        Redaction runs through ``session_task_card()`` → ``blocks._msg_elements()`` →
        ``security.redact_and_truncate()``; this pins the exfiltration-URL half.
        """
        # A long-query-string URL whose credential parameter carries a blob:
        # redact_exfiltration_urls masks the value and keeps the link.
        blob = "A" * 50
        url = f"https://evil.example.com/x?access_token={blob}&{'x' * 200}"
        rows = [
            {
                "key": "dashboard:k",
                "title": "ok",
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [
                    {"role": "user", "content": f"clicked {url} earlier"},
                ],
            }
        ]
        card = _build_sessions_blocks(rows)[0]
        rendered = json.dumps(card)
        # The full URL must not appear verbatim — redact_exfiltration_urls
        # will have masked the credential value inside it.
        assert url not in rendered
        assert blob not in rendered

    def test_dual_redaction_in_home_tab_message_path(self):
        """Same dual-redaction guarantee for the Home Tab path (for_home_tab=True).

        The Home Tab row renders only title + agent, so this exercises the title path.
        """
        blob = "A" * 50
        url = f"https://evil.example.com/x?access_token={blob}&{'x' * 200}"
        rows = [
            {
                "key": "dashboard:k",
                "title": f"{_KEY} {url}",
                "agent": "kirocrew",
                "mtime": 0.0,
                "active": False,
                "kind": _SESSION_KIND_DASHBOARD,
                "msgs": [],
            }
        ]
        blocks = _build_sessions_blocks(rows, for_home_tab=True)
        rendered = json.dumps(blocks)
        assert _KEY not in rendered
        assert url not in rendered
        assert blob not in rendered


# handler._handle_sessions_command — delegates to events.py helpers


class TestHandleSessionsCommandDelegation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", ["C123", "G123"])
    @pytest.mark.parametrize("command", ["sessions", "sessions all"])
    async def test_outside_a_dm_points_to_the_dm_and_reads_no_session(
        self, channel, command, monkeypatch
    ):
        """A channel, a thread in one and a group DM are read by other people."""

        def _never(*args, **kwargs):
            raise AssertionError("no session may be read outside a DM")

        monkeypatch.setattr(sessions_view, "_collect_recent_sessions", _never)
        slack = MockSlackClient()
        await _handle_sessions_command(
            command, slack, channel, "100.000", "200.000", f"{channel}:100.000", None
        )

        assert [a[0] for a in slack.actions] == ["post"]
        assert slack.actions[0][1]["text"] == "Type `sessions` in a DM with me."
        assert slack.actions[0][1]["thread_ts"] == "100.000"

    @pytest.mark.asyncio
    async def test_empty_posts_no_recent_sessions_message(self, tmp_path, monkeypatch):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)

        slack = MockSlackClient()
        await _handle_sessions_command(
            "sessions", slack, "D123", "100.000", "100.000", "D123:100.000", None, sessions=None
        )

        # Posts a plain text message (not blocks) on empty
        kinds = [a[0] for a in slack.actions]
        assert kinds == ["post"]
        assert "No recent sessions" in slack.actions[0][1]["text"]

    @pytest.mark.asyncio
    async def test_renders_blocks_via_shared_builder(self, tmp_path, monkeypatch):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="Hello",
            messages=[("user", "hi")],
        )
        _write_jsonl(
            sess_dir / "taskrunner_run-1.jsonl",
            title="autopilot run",
            messages=[("user", "go")],
        )

        slack = MockSlackClient()
        await _handle_sessions_command(
            "sessions", slack, "D123", "100.000", "100.000", "D123:100.000", None, sessions=None
        )

        # Posts via post_blocks, not post_message
        kinds = [a[0] for a in slack.actions]
        assert kinds == ["blocks"]
        blocks = slack.actions[0][1]["blocks"]
        # One Resume button per session
        actions_blocks = [b for b in blocks if b.get("type") == "actions"]
        assert len(actions_blocks) == 2
        action_ids = [b["elements"][0]["action_id"] for b in actions_blocks]
        assert "mc_session_resume_dashboard:chat-1" in action_ids
        assert "mc_session_resume_taskrunner_run-1" in action_ids

    @pytest.mark.asyncio
    async def test_logs_sel_audit_on_access(self, tmp_path, monkeypatch):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(sess_dir / "dashboard_a.jsonl", title="t", messages=[("user", "x")])

        slack = MockSlackClient()
        with patch("kiro_crew.slack.handler.sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions_command(
                "sessions",
                slack,
                "D123",
                "100.000",
                "100.000",
                "session-key",
                None,
                sessions=None,
            )

        # SEL audit fires with the operation name and the count of sessions read
        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_data_access"
        assert kwargs["caller"] == "session-key"
        assert "1 sessions read" in kwargs["resources"]

    @pytest.mark.asyncio
    async def test_active_marker_propagates_via_sessions_kwarg(self, tmp_path, monkeypatch):
        """The ``sessions=`` kwarg flows through to _collect_recent_sessions
        so a card for a live session renders as ``in_progress`` (🟢)."""
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="Live chat",
            messages=[("user", "hi")],
        )

        # SessionManager-shaped mock that reports the chat as live
        sm = MagicMock()
        sm.has_session = MagicMock(side_effect=lambda key: key == "dashboard:chat-1")

        slack = MockSlackClient()
        await _handle_sessions_command(
            "sessions", slack, "D123", "100.000", "100.000", "D123:100.000", None, sessions=sm
        )

        assert [a[0] for a in slack.actions] == ["blocks"]
        blocks = slack.actions[0][1]["blocks"]
        cards = [b for b in blocks if b.get("type") == "task_card"]
        assert len(cards) == 1
        assert cards[0]["status"] == "in_progress"
        assert "🟢" in cards[0]["title"]
        sm.has_session.assert_called_with("dashboard:chat-1")

    @pytest.mark.asyncio
    async def test_keyword_collector_failure_emits_error_audit(
        self, tmp_path, monkeypatch
    ):
        """The keyword path must call the collector inside a try/except, or an
        OSError skips the SEL audit entirely. Locks in that the
        error-outcome audit fires on collector failure, mirroring the
        slash and Home Tab error-path patterns.
        """
        slack = MockSlackClient()
        with (
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=OSError("disk error"),
            ),
            patch("kiro_crew.slack.handler.sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions_command(
                "sessions",
                slack,
                "D123",
                "100.000",
                "100.000",
                "session-key",
                None,
                sessions=None,
            )

        # Exactly one audit fires: the error-outcome one
        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_data_access"
        assert kwargs["outcome"] == "error"
        assert kwargs["caller"] == "session-key"
        assert "collector failed" in kwargs["resources"]
        assert "disk error" in kwargs["error"]
        # User sees a graceful unavailable message
        kinds = [a[0] for a in slack.actions]
        assert kinds == ["post"]
        assert "Sessions unavailable" in slack.actions[0][1]["text"]

    @pytest.mark.asyncio
    async def test_keyword_collector_failure_redacts_credentials_in_exc(
        self, tmp_path, monkeypatch
    ):
        """Defense-in-depth on the keyword error path: credential patterns
        in exception messages MUST be redacted before being written to SEL.
        """
        slack = MockSlackClient()
        leaked_key = _KEY
        with (
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=OSError(f"failed reading {leaked_key} from path"),
            ),
            patch("kiro_crew.slack.handler.sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions_command(
                "sessions",
                slack,
                "D123",
                "100.000",
                "100.000",
                "session-key",
                None,
                sessions=None,
            )

        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        # Credential MUST NOT survive into the audit field
        assert leaked_key not in kwargs["error"]


# events._handle_sessions — slash command SEL audit


class TestSlashSessionsAudit:
    """The ``/<command> sessions`` slash command must emit a SEL audit
    event so its data-access activity is captured alongside the keyword
    handler (``slack.sessions_data_access``), the keyword gate
    (``slack.sessions_command``), and the Home Tab
    (``slack.home_tab_sessions_data_access``).
    """

    @pytest.mark.asyncio
    async def test_slash_logs_sel_audit_with_caller_and_count(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.slack.events import _handle_sessions

        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="t",
            messages=[("user", "x")],
        )

        orch = MagicMock()
        orch.sessions = MagicMock()
        orch.sessions.has_session = MagicMock(return_value=False)
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=True),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UCALLER", "", _arespond)

        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_slash_data_access"
        assert kwargs["caller"] == "UCALLER"
        assert kwargs["outcome"] == "allowed"
        assert kwargs["source"] == "slack"
        assert "1 sessions read" in kwargs["resources"]

    @pytest.mark.asyncio
    async def test_slash_logs_sel_audit_even_when_empty(
        self, tmp_path, monkeypatch
    ):
        """The audit fires before the empty-rows check so the access
        attempt is recorded even when there is nothing to display."""
        from kiro_crew.slack.events import _handle_sessions

        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)

        orch = MagicMock()
        orch.sessions = MagicMock()
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=True),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UCALLER", "", _arespond)

        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_slash_data_access"
        assert "0 sessions read" in kwargs["resources"]
        # And the empty-state message is what users see
        respond.assert_called_once()
        assert "No recent sessions" in respond.call_args[0][0]

    @pytest.mark.asyncio
    async def test_slash_unauthorized_denied_with_audit(
        self, tmp_path, monkeypatch
    ):
        """The slash command enforces the authorization rule.

        Callers neither owner nor allowed are rejected (deny by default), and the
        rejection is recorded via SEL with outcome=denied. Mirrors the keyword path's gate.
        """
        from kiro_crew.slack.events import _handle_sessions

        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        # Real session on disk so we can prove the collector was NOT called
        # via the absence of the success-path audit (only the denied audit
        # should fire, and the response should be the permission-denied msg).
        _write_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="confidential session",
            messages=[("user", "secret data")],
        )

        orch = MagicMock()
        orch.sessions = MagicMock()
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=False),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UATTACKER", "skim", _arespond)

        # SEL audit fires exactly once with outcome=denied
        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_slash_data_access"
        assert kwargs["caller"] == "UATTACKER"
        assert kwargs["outcome"] == "denied"
        assert kwargs["source"] == "slack"
        # Convention: log_api_access denied audits use error= for the reason
        # plus resources= for context (the args the caller passed).
        assert "unauthorized" in kwargs["error"].lower()
        assert kwargs["resources"] == "skim"

        # Caller sees a permission-denied message, not session contents
        respond.assert_called_once()
        body = respond.call_args[0][0]
        assert "Permission denied" in body
        # Sensitive data must NOT leak through the response
        assert "confidential session" not in body
        assert "secret data" not in body

    @pytest.mark.asyncio
    async def test_slash_authorized_via_allowed_user_branch(
        self, tmp_path, monkeypatch
    ):
        """Verify the OR's second arm: is_owner=False but is_allowed_user=True
        still grants access. Locks in that the auth check accepts allowed-list
        users, not just the owner.
        """
        from kiro_crew.slack.events import _handle_sessions

        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(
            sess_dir / "dashboard_chat-1.jsonl",
            title="t",
            messages=[("user", "x")],
        )

        orch = MagicMock()
        orch.sessions = MagicMock()
        orch.sessions.has_session = MagicMock(return_value=False)
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=False),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=True),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UALLOWED", "", _arespond)

        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["outcome"] == "allowed"

    @pytest.mark.asyncio
    async def test_slash_collector_failure_emits_error_audit(
        self, tmp_path, monkeypatch
    ):
        """Slash command must emit an error-outcome SEL audit if the collector
        raises, mirroring the Home Tab error-path pattern. Without this, an
        IO failure would skip the audit entirely.
        """
        from kiro_crew.slack.events import _handle_sessions

        orch = MagicMock()
        orch.sessions = MagicMock()
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=True),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=OSError("disk error"),
            ),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UCALLER", "", _arespond)

        # Exactly one audit fires: the error-outcome one
        mock_sel.return_value.log_api_access.assert_called_once()
        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        assert kwargs["operation"] == "slack.sessions_slash_data_access"
        assert kwargs["outcome"] == "error"
        assert kwargs["caller"] == "UCALLER"
        assert "collector failed" in kwargs["resources"]
        # error= is redacted then truncated; raw "disk error" should still
        # pass through (no credential / exfil pattern to redact)
        assert "disk error" in kwargs["error"]
        # User sees a graceful unavailable message
        respond.assert_called_once()
        assert "Sessions unavailable" in respond.call_args[0][0]

    @pytest.mark.asyncio
    async def test_slash_collector_failure_redacts_credentials_in_exc_message(
        self, tmp_path, monkeypatch
    ):
        """Defense-in-depth: if a collector exception happens to contain a
        credential pattern (e.g. an OSError that includes a path with a
        leaked AWS access key), the SEL audit's ``error=`` field MUST be
        redacted before truncation. Locks in redact-then-truncate ordering.
        """
        from kiro_crew.slack.events import _handle_sessions

        orch = MagicMock()
        orch.sessions = MagicMock()
        respond = MagicMock()

        async def _arespond(*a, **kw):
            respond(*a, **kw)

        leaked_key = _KEY
        with (
            patch("kiro_crew.slack.events.sel") as mock_sel,
            patch("kiro_crew.slack.events.is_owner", return_value=True),
            patch("kiro_crew.slack.events.is_allowed_user", return_value=False),
            patch(
                "kiro_crew.slack.sessions_view._collect_recent_sessions",
                side_effect=OSError(f"failed reading {leaked_key} from path"),
            ),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await _handle_sessions(orch, "UCALLER", "", _arespond)

        kwargs = mock_sel.return_value.log_api_access.call_args.kwargs
        # Credential MUST NOT survive into the audit field
        assert leaked_key not in kwargs["error"]


# Bounded reads: only the newest ``limit`` matching transcripts are opened


class TestWithMessagesBoundsTheRead:
    """``with_messages=False`` must avoid the transcript READ, not just the append.

    The parameter exists because a caller rendering only title/agent/active would
    otherwise pay a multi-MB read per row for a preview it discards. A gate placed
    after ``read_text()`` skips building ``msgs`` and saves none of that, which is a
    promise the docstring makes and the code has to keep.
    """

    def _seed(self, tmp_path):
        d = tmp_path / "sessions"
        d.mkdir()
        p = d / "dashboard_big.jsonl"
        _write_jsonl(
            p,
            title="huge",
            agent="kirocrew",
            messages=[("user", "x" * 2000) for _ in range(50)],
        )
        return d, p

    def test_it_reads_only_the_metadata_line(self, tmp_path, monkeypatch):
        from kiro_crew.messaging import sessions_view as sv

        d, path = self._seed(tmp_path)
        # Measured on the FILE, so this cannot pass by the collector reading
        # everything and discarding it: read_text pulls the whole transcript,
        # readline pulls one line.
        real_read_text = pathlib.Path.read_text
        used_read_text = []

        def _spy(self, *a, **kw):
            if self == path:
                used_read_text.append(True)
            return real_read_text(self, *a, **kw)

        real_read_bytes = pathlib.Path.read_bytes

        def _spy_bytes(self):
            if self == path:
                used_read_text.append(True)
            return real_read_bytes(self)

        monkeypatch.setattr(pathlib.Path, "read_text", _spy)
        monkeypatch.setattr(pathlib.Path, "read_bytes", _spy_bytes)
        rows = sv._collect_recent_sessions(None, limit=5, sessions_dir=d, with_messages=False)

        assert not used_read_text, "with_messages=False must not read the whole transcript"
        # Still a usable row: the header fields the caller actually asked for.
        assert len(rows) == 1
        assert rows[0]["title"] == "huge"
        assert rows[0]["agent"] == "kirocrew"
        # Shape does not fork: msgs is present and empty.
        assert rows[0]["msgs"] == []

    def test_the_default_still_reads_the_preview(self, tmp_path):
        """Non-vacuity: the bound is scoped to the flag, not applied always."""
        from kiro_crew.messaging import sessions_view as sv

        d, _ = self._seed(tmp_path)
        rows = sv._collect_recent_sessions(None, limit=5, sessions_dir=d)
        assert rows[0]["msgs"], "the default must still build the preview"


class TestBoundedTranscriptReads:
    @pytest.fixture
    def sess_dir(self, tmp_path, monkeypatch):
        d = tmp_path / "sessions"
        d.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", d)
        return d

    def _seed_many(self, sess_dir: Path, count: int, *, prefix: str = "dashboard_chat-") -> None:
        """Seed *count* transcripts with distinct, ascending mtimes."""
        base = 1_700_000_000
        for i in range(count):
            p = sess_dir / f"{prefix}{i}.jsonl"
            _write_jsonl(p, title=f"session {i}", messages=[("user", f"msg {i}")])
            # Two seconds apart, so the order also holds on a volume that stores two-second stamps.
            os.utime(p, (base + 2 * i, base + 2 * i))

    def test_reads_only_the_limit_newest_transcripts(self, sess_dir):
        self._seed_many(sess_dir, 30)
        opened: list[str] = []
        real_read_bytes = Path.read_bytes

        def counting_read_bytes(self, *args, **kwargs):
            opened.append(self.name)
            return real_read_bytes(self, *args, **kwargs)

        with patch.object(Path, "read_bytes", counting_read_bytes):
            rows = _collect_recent_sessions(None, limit=10)

        # Output is identical to a full scan: the 10 newest, mtime-descending.
        assert [r["title"] for r in rows] == [f"session {i}" for i in range(29, 19, -1)]
        # But only those 10 files were actually opened — not all 30.
        assert sorted(opened) == sorted(f"dashboard_chat-{i}.jsonl" for i in range(20, 30))

    def test_kind_filter_applies_before_any_read(self, sess_dir):
        self._seed_many(sess_dir, 5, prefix="dashboard_chat-")
        self._seed_many(sess_dir, 5, prefix="cron_job-")
        opened: list[str] = []
        real_read_bytes = Path.read_bytes

        def counting_read_bytes(self, *args, **kwargs):
            opened.append(self.name)
            return real_read_bytes(self, *args, **kwargs)

        with patch.object(Path, "read_bytes", counting_read_bytes):
            rows = _collect_recent_sessions(None, limit=10, kind=_SESSION_KIND_DASHBOARD)

        assert len(rows) == 5
        # Kind is classified from the filename stem, so filtered-out files
        # are never opened at all.
        assert all(name.startswith("dashboard_") for name in opened)

    def test_scan_continues_past_invalid_files_to_fill_limit(self, sess_dir):
        self._seed_many(sess_dir, 12)
        # Empty out the two NEWEST transcripts: they are opened, found
        # invalid, and skipped — the scan must continue down the mtime
        # order so the caller still gets ``limit`` valid rows.
        base = 1_700_000_000
        for i in (10, 11):
            p = sess_dir / f"dashboard_chat-{i}.jsonl"
            p.write_text("", encoding="utf-8")
            # Two seconds apart, so the order also holds on a volume that stores two-second stamps.
            os.utime(p, (base + 2 * i, base + 2 * i))

        rows = _collect_recent_sessions(None, limit=10)

        assert [r["title"] for r in rows] == [f"session {i}" for i in range(9, -1, -1)]


# Event-loop offload: async surfaces must not run the collector on the loop


class TestCollectorEventLoopOffload:
    @pytest.mark.asyncio
    async def test_off_loop_wrapper_runs_collector_in_worker_thread(self, tmp_path, monkeypatch):
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        _write_jsonl(sess_dir / "dashboard_a.jsonl", title="t", messages=[("user", "x")])

        seen: dict = {}
        real = sessions_view._collect_recent_sessions

        def recording_collector(*args, **kwargs):
            seen["thread"] = threading.current_thread()
            return real(*args, **kwargs)

        monkeypatch.setattr(sessions_view, "_collect_recent_sessions", recording_collector)
        rows = await _collect_recent_sessions_off_loop(None, limit=5)

        assert seen["thread"] is not threading.current_thread()
        assert [r["title"] for r in rows] == ["t"]

    @pytest.mark.asyncio
    async def test_sessions_keyword_handler_does_not_block_the_loop(self, tmp_path, monkeypatch):
        """Seeded sessions dir (many files, one large); the keyword handler
        must leave the event loop free while the collector reads them.

        The collector waits on a ``threading.Event`` that only a loop coroutine sets, so
        an on-loop collector times out its 5s gate and ``released`` is False.
        """
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir()
        monkeypatch.setattr("kiro_crew.slack.sessions_view._SESSIONS_DIR", sess_dir)
        for i in range(25):
            _write_jsonl(
                sess_dir / f"dashboard_chat-{i}.jsonl",
                title=f"s{i}",
                messages=[("user", "hi")],
            )
        # One large transcript (~1MB) among the newest.
        _write_jsonl(
            sess_dir / "dashboard_big.jsonl",
            title="big",
            messages=[("user", "x" * 1_000_000)],
        )

        entered = threading.Event()
        release = threading.Event()
        outcome: dict = {}
        real = sessions_view._collect_recent_sessions

        def gated_collector(*args, **kwargs):
            entered.set()
            # Only a coroutine on the (free) event loop sets ``release``.
            outcome["released"] = release.wait(timeout=5)
            outcome["thread"] = threading.current_thread()
            return real(*args, **kwargs)

        # The handler dispatches through the off-loop wrapper, which resolves
        # this module-global at call time.
        monkeypatch.setattr(sessions_view, "_collect_recent_sessions", gated_collector)

        slack = MockSlackClient()
        task = asyncio.create_task(
            _handle_sessions_command(
                "sessions",
                slack,
                "D123",
                "100.000",
                "100.000",
                "D123:100.000",
                None,
                sessions=None,
            )
        )
        # Wait off-loop for the collector to be entered, keeping the loop free.
        assert await asyncio.to_thread(entered.wait, 5), "collector was never invoked"
        # This line executing WHILE the collector blocks is only possible if
        # the handler offloaded the collector.
        release.set()
        await await_until(task, timeout=10, what="the handler finishing after the release")

        assert outcome["released"] is True
        assert outcome["thread"] is not threading.current_thread()
        assert [a[0] for a in slack.actions] == ["blocks"]


class TestOffLoopStructuralRatchet:
    """Pin every async surface to the off-loop chokepoints, structurally.

    AST pins for call sites too heavy to drive (slash command, Home Tab), the
    resume-context transcript read, and any new module; comments cannot fool them.
    """

    def test_sync_collector_is_private_to_sessions_view(self):
        """Only sessions_view.py may reference the synchronous collector.

        Async callers go through _collect_recent_sessions_off_loop. The text filter cannot
        hide an offender: ``candidate_sources`` filters NFKC-normalised text, so a
        homoglyph CPython folds to ``_collect_recent_sessions`` is still a candidate.
        """
        import ast

        offenders: list[str] = []
        for py, _text, tree in parsed_candidates(require_all=["_collect_recent_sessions"]):
            if py.name == "sessions_view.py":
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and any(
                    alias.name == "_collect_recent_sessions" for alias in node.names
                ):
                    offenders.append(f"{py}:{node.lineno} (import)")
                elif isinstance(node, ast.Attribute) and node.attr == "_collect_recent_sessions":
                    offenders.append(f"{py}:{node.lineno} (attribute access)")
        assert not offenders, (
            "the synchronous collector must stay private to sessions_view.py; "
            "call _collect_recent_sessions_off_loop from async code instead: "
            f"{offenders}"
        )

    def test_resume_context_has_no_direct_read_text_call(self):
        """interactions.py must never CALL .read_text() directly (it runs on
        the event loop); the only allowed form passes the bound method to
        asyncio.to_thread, where read_text appears as an argument, not as
        the func of a Call node."""
        import ast
        import importlib

        import kiro_crew.slack.interactions as interactions_mod

        # The facade and every owner its handlers moved to.
        trees = {
            name: ast.parse(
                Path(importlib.import_module(name).__file__).read_text(encoding="utf-8")
            )
            for name in (interactions_mod.__name__, *interactions_mod._OWNERS)
        }
        direct_calls = [
            f"{name}:{node.lineno}"
            for name, tree in trees.items()
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "read_text"
        ]
        assert not direct_calls, (
            "direct .read_text() call(s) in slack/interactions.py at lines "
            f"{direct_calls}; whole-transcript reads inside async handlers "
            "must be offloaded via asyncio.to_thread"
        )


# Home tab text: stored titles and agent names are text, not Slack markup.


def _title_row(title: str, agent: str = "kirocrew") -> dict:
    return {
        "key": "dashboard:chat-1",
        "title": title,
        "agent": agent,
        "mtime": 0.0,
        "active": False,
        "kind": _SESSION_KIND_DASHBOARD,
        "msgs": [],
    }


class TestHomeTabSessionLineIsText:
    """A session title and an agent name are stored text. In the Home tab's
    ``mrkdwn`` section Slack reads ``<url|label>``, ``<!channel>`` and ``<@U…>`` as a
    link, a broadcast and a mention unless ``&``, ``<`` and ``>`` are escaped."""

    def test_title_and_agent_show_markup_as_text(self):
        row = _title_row("<https://e.co|label> <!channel>", agent="<@U123> & co")
        section = _build_sessions_blocks([row], for_home_tab=True)[0]
        assert section["text"]["text"] == (
            "⚫ *&lt;https://e.co|label&gt; &lt;!channel&gt;* — _&lt;@U123&gt; &amp; co agent_"
        )

    def test_a_title_without_the_three_characters_is_not_changed(self):
        row = _title_row("Plan *v2* _draft_", agent="dev")
        section = _build_sessions_blocks([row], for_home_tab=True)[0]
        assert section["text"]["text"] == "⚫ *Plan *v2* _draft_* — _dev agent_"

    def test_the_resume_button_and_the_task_card_keep_the_title_as_stored(self):
        """Only the rendered ``mrkdwn`` text is escaped. A button ``value`` comes
        back as sent and a task card is not ``mrkdwn``, so both keep the title."""
        title = "<https://e.co|label> & <!channel>"
        row = _title_row(title, agent="a&b")
        _section, home_actions = _build_sessions_blocks([row], for_home_tab=True)
        assert json.loads(home_actions["elements"][0]["value"]) == {
            "key": "dashboard:chat-1",
            "title": title,
        }
        card, card_actions = _build_sessions_blocks([row])
        assert card["title"] == f"⚫ {title} — a&b agent"
        assert json.loads(card_actions["elements"][0]["value"])["title"] == title

    def test_redaction_runs_first_and_the_escape_changes_none_of_it(self):
        url = f"https://evil.example.com/x?access_token={'A' * 48}&keep=1"
        row = _title_row(f"{_KEY} <!channel>", agent=f"<{url}|x>")
        text = _build_sessions_blocks([row], for_home_tab=True)[0]["text"]["text"]
        tag = sessions_view.redact_credentials(_KEY)[0]
        assert text == (
            f"⚫ *{tag} &lt;!channel&gt;* — "
            f"_&lt;https://evil.example.com/x?access_token={tag}&amp;keep=1|x&gt; agent_"
        )

    def test_escaping_never_pushes_the_line_past_slacks_limit(self):
        row = _title_row("&" * 80, agent=">" * 700)
        text = _build_sessions_blocks([row], for_home_tab=True)[0]["text"]["text"]
        assert len(text) <= 3000
        assert text.endswith("…")
        assert text.startswith("⚫ *" + "&amp;" * 80 + "* — _&gt;")


class TestHomeTabMrkdwn:
    """``_home_tab_mrkdwn``: the escape every Home tab section text goes through."""

    @pytest.mark.parametrize(
        ("text", "shown"),
        [
            pytest.param("plain *b* _i_ `c` ~s~ | ; #c @u", None, id="no_such_character"),
            pytest.param("x" * 3500, None, id="no_such_character_over_the_limit"),
            *(pytest.param(f"a {t} b", None, id=t) for t in CREDENTIAL_REDACTION_TAGS),
            pytest.param("a" * 2995 + "&", "a" * 2995 + "&amp;", id="fits_escaped"),
            pytest.param("a" * 2996 + "&&", "a" * 2996 + "…", id="split_escape_dropped"),
            pytest.param("a" * 2995 + "<bbbb", "a" * 2995 + "&lt;…", id="escape_ends_on_the_cut"),
            pytest.param("a" * 2994 + "&bbbbb", "a" * 2994 + "&amp;…", id="amp_ends_on_the_cut"),
            pytest.param("a" * 2990 + ">" + "b" * 9, "a" * 2990 + "&gt;bbbbb…", id="cut_in_text"),
            # Slack refuses this one escaped or not, so a cut would save no view.
            pytest.param("a" * 3001 + "&", "a" * 3001 + "&amp;", id="over_the_limit_unescaped"),
        ],
    )
    def test_escapes_and_cuts_only_what_the_escape_pushed_over(self, text, shown):
        assert sessions_view._home_tab_mrkdwn(text) == (text if shown is None else shown)
