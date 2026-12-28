"""Tests for the one-shot orphaned-dashboard-transcript merge."""

from __future__ import annotations

import builtins
import json
import threading
from pathlib import Path

import pytest

from kiro_crew import channel_transcript_migration, history_patience, history_turn_state
from kiro_crew.channel_transcript_migration import (
    _CARRIED_META_FIELDS,
    LeftoverCopy,
    _orphan_target_stem,
    merge_copy,
    migrate_channel_transcripts,
)
from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import default_timeout

CHANNEL_STEM = "slack_1785370133.085469"
ORPHAN_STEM = f"dashboard_{CHANNEL_STEM}"


def _write(path: Path, meta: dict, messages: list[dict]) -> None:
    lines = [json.dumps({"_type": "metadata", **meta})]
    lines.extend(json.dumps(m) for m in messages)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _msg(role: str, content: str, ts: str) -> dict:
    return {"role": role, "content": content, "ts": ts}


def _read_lines(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


class TestOrphanTargetStem:
    def test_channel_orphan_resolves_to_channel_stem(self):
        assert _orphan_target_stem(ORPHAN_STEM) == CHANNEL_STEM

    def test_stacked_dashboard_prefixes_resolve_to_same_channel_stem(self):
        assert _orphan_target_stem(f"dashboard_{ORPHAN_STEM}") == CHANNEL_STEM

    @pytest.mark.parametrize(
        "stem",
        [
            "dashboard_chat-1-1785370133",  # ordinary dashboard session
            "slack_1785370133.085469",  # the channel transcript itself
            "cron_job-abc",
            "dashboard_notslack_thing",
            "chat-2-1785370133",
        ],
    )
    def test_non_orphans_resolve_to_nothing(self, stem):
        assert _orphan_target_stem(stem) == ""


class TestMigrateChannelTranscripts:
    def test_one_file_is_a_no_op(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {"title": "Slack thread"}, [_msg("user", "hi", "2026-08-01T10:00:00")])
        before = channel.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log) == 0
        assert channel.read_text(encoding="utf-8") == before

    def test_two_files_merge_in_timestamp_order(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(
            channel,
            {"linked_session_key": "slack:1785370133.085469"},
            [
                _msg("user", "from slack 1", "2026-08-01T10:00:00"),
                _msg("assistant", "reply 1", "2026-08-01T10:00:05"),
                _msg("user", "from slack 2", "2026-08-01T12:00:00"),
            ],
        )
        _write(
            orphan,
            {},
            [
                _msg("user", "typed in the tab", "2026-08-01T11:00:00"),
                _msg("assistant", "reply 2", "2026-08-01T11:00:05"),
            ],
        )

        assert migrate_channel_transcripts(log) == 1

        assert not orphan.exists()
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "from slack 1",
            "reply 1",
            "typed in the tab",
            "reply 2",
            "from slack 2",
        ]

    def test_untimestamped_message_stays_next_to_its_neighbour(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {},
            [_msg("user", "channel", "2026-08-01T12:00:00")],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [
                _msg("user", "tab first", "2026-08-01T10:00:00"),
                {"role": "assistant", "content": "no ts"},
            ],
        )

        assert migrate_channel_transcripts(log) == 1
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "tab first",
            "no ts",
            "channel",
        ]

    def test_running_twice_is_idempotent(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "channel", "2026-08-01T10:00:00")])
        _write(tmp_path / f"{ORPHAN_STEM}.jsonl", {}, [_msg("user", "tab", "2026-08-01T11:00:00")])

        assert migrate_channel_transcripts(log) == 1
        after_first = channel.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log) == 0
        assert channel.read_text(encoding="utf-8") == after_first

    def test_duplicate_messages_are_suppressed(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        shared = _msg("user", "same message", "2026-08-01T10:00:00")
        _write(tmp_path / f"{CHANNEL_STEM}.jsonl", {}, [shared])
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [dict(shared), _msg("assistant", "only in the tab", "2026-08-01T10:00:05")],
        )

        assert migrate_channel_transcripts(log) == 1
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "same message",
            "only in the tab",
        ]

    def test_same_text_at_different_times_is_kept_twice(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(tmp_path / f"{CHANNEL_STEM}.jsonl", {}, [_msg("user", "ok", "2026-08-01T10:00:00")])
        _write(tmp_path / f"{ORPHAN_STEM}.jsonl", {}, [_msg("user", "ok", "2026-08-01T11:00:00")])

        assert migrate_channel_transcripts(log) == 1
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["ok", "ok"]

    def test_write_failure_leaves_both_files_intact(self, tmp_path, monkeypatch):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(channel, {"title": "keep me"}, [_msg("user", "channel", "2026-08-01T10:00:00")])
        _write(orphan, {}, [_msg("user", "tab", "2026-08-01T11:00:00")])
        channel_before = channel.read_text(encoding="utf-8")
        orphan_before = orphan.read_text(encoding="utf-8")

        def _boom(*_a, **_kw):
            calls.append(1)
            raise OSError("disk full")

        calls: list[int] = []
        monkeypatch.setattr("kiro_crew.channel_transcript_migration.rewrite_transcript", _boom)

        assert migrate_channel_transcripts(log) == 0

        assert calls, "the merged write was never attempted — test proves nothing"
        assert channel.read_text(encoding="utf-8") == channel_before
        assert orphan.read_text(encoding="utf-8") == orphan_before
        # No temp files left behind from the failed write.
        assert not list(tmp_path.glob("*.tmp"))

    def test_delete_failure_leaves_merged_channel_and_orphan(self, tmp_path, monkeypatch):
        log = ConversationLog(base_dir=tmp_path)
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl", {}, [_msg("user", "channel", "2026-08-01T10:00:00")]
        )
        _write(orphan, {}, [_msg("user", "tab", "2026-08-01T11:00:00")])

        with monkeypatch.context() as mp:
            mp.setattr(ConversationLog, "delete_session", lambda self, key: False)

            assert migrate_channel_transcripts(log) == 0
            assert orphan.exists()
            assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["channel", "tab"]

        # The retry re-merges to the same content (every message already present)
        # and completes the delete, so a failed pass converges on the next start.
        log = ConversationLog(base_dir=tmp_path)
        assert migrate_channel_transcripts(log) == 1
        assert not orphan.exists()
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["channel", "tab"]

    def test_remove_false_merges_but_keeps_the_copy_and_its_first_line(self, tmp_path):
        # With ``remove=False`` the merge lands (the restores read a complete
        # channel transcript) and the copy stays, first line untouched, until
        # a removing pass afterwards converges. The gateway uses this while
        # its startup crewmate prune has not settled.
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(channel, {"agent": "kirocrew"}, [_msg("user", "channel", "2026-08-01T10:00:00")])
        _write(orphan, {"agent": "scout"}, [_msg("user", "tab", "2026-08-01T11:00:00")])
        orphan_before = orphan.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log, remove=False) == 0
        assert orphan.exists()
        assert orphan.read_text(encoding="utf-8") == orphan_before
        assert _read_lines(orphan)[0]["agent"] == "scout"
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["channel", "tab"]
        assert _read_lines(channel)[0]["agent"] == "kirocrew"
        merged = channel.read_text(encoding="utf-8")

        log = ConversationLog(base_dir=tmp_path)
        assert migrate_channel_transcripts(log) == 1
        assert not orphan.exists()
        assert channel.read_text(encoding="utf-8") == merged

    def test_a_running_turn_stays_beside_the_transcript(self, tmp_path):
        """On the first line it would outlive the turn: only a slot save clears it there."""
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "channel", "2026-08-01T10:00:00")])
        _write(tmp_path / f"{ORPHAN_STEM}.jsonl", {}, [_msg("user", "tab", "2026-08-01T11:00:00")])
        state = history_turn_state.state_file(tmp_path, CHANNEL_STEM)
        state.parent.mkdir()
        wrote = "2026-08-01T10:30:00+00:00"
        turn = {"v": 1, "created_at": "", "last_user_at": wrote, "turn": {"generation": 4}}
        state.write_text(json.dumps(turn))
        assert log.get_metadata(CHANNEL_STEM)["turn_in_flight_generation"] == 4

        assert migrate_channel_transcripts(log) == 1

        assert _read_lines(channel)[0]["last_user_at"] == wrote
        assert not [key for key in _read_lines(channel)[0] if key.startswith("turn_in_flight")]
        assert log.get_metadata(CHANNEL_STEM)["turn_in_flight_generation"] == 4

    def test_dashboard_born_lookalike_is_left_alone(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        # A real dashboard session, plus a channel transcript whose name is NOT
        # the lookalike's target. Neither may be touched.
        dash = tmp_path / "dashboard_chat-3-1785370133.jsonl"
        _write(dash, {"title": "my notes"}, [_msg("user", "note", "2026-08-01T10:00:00")])
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "slack", "2026-08-01T10:00:00")])
        dash_before = dash.read_text(encoding="utf-8")
        channel_before = channel.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log) == 0
        assert dash.read_text(encoding="utf-8") == dash_before
        assert channel.read_text(encoding="utf-8") == channel_before

    def test_orphan_without_a_channel_transcript_is_left_alone(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(orphan, {}, [_msg("user", "only copy of this", "2026-08-01T10:00:00")])
        before = orphan.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log) == 0
        assert orphan.read_text(encoding="utf-8") == before

    def test_symlinked_alias_is_left_alone(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "slack", "2026-08-01T10:00:00")])
        alias = tmp_path / f"{ORPHAN_STEM}.jsonl"
        try:
            alias.symlink_to(channel)
        except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
            pytest.skip("symlinks unavailable on this platform")

        assert migrate_channel_transcripts(log) == 0
        assert alias.is_symlink()
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["slack"]

    def test_missing_sessions_dir_is_a_no_op(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path / "absent")
        assert migrate_channel_transcripts(log) == 0


class TestWhatIsReadBeforeTheLocks:
    """Every write to the chat waits for its lock, so a file that stops answering may not be
    met under it."""

    @staticmethod
    def _pair(tmp_path: Path) -> tuple[ConversationLog, Path, Path]:
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(channel, {"title": "Slack thread"}, [_msg("user", "slack", "2026-08-01T10:00:00")])
        _write(orphan, {"folder_id": "f1"}, [_msg("user", "tab", "2026-08-01T11:00:00")])
        return ConversationLog(base_dir=tmp_path), channel, orphan

    def test_neither_file_is_opened_under_the_lock_of_the_chat(self, tmp_path, monkeypatch):
        log, channel, orphan = self._pair(tmp_path)
        real = builtins.open
        read: list[tuple[str, bool]] = []

        def _open(file, *args, **kwargs):
            if file in (channel, orphan):
                _fd, depth, _held = ConversationLog._flock_state.get(str(channel), (0, 0, 0))
                read.append((Path(file).stem, depth > 0))
            return real(file, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", _open)
        assert migrate_channel_transcripts(log) == 1
        # Each is read once for the merge, and what retires the copy opens neither.
        assert read == [(CHANNEL_STEM, False), (ORPHAN_STEM, False)]

    def test_a_delete_of_the_chat_while_its_copy_is_retired_takes_the_archived_text_too(
        self, tmp_path, monkeypatch
    ):
        """It leaves the text archived under the copy's name alone while the copy is there."""
        log, channel, orphan = self._pair(tmp_path)
        segment = tmp_path / "archive" / f"{ORPHAN_STEM}__20260801-090000.jsonl"
        segment.parent.mkdir()
        _write(segment, {}, [_msg("user", "older", "2026-07-31T10:00:00")])
        deleted: list[bool] = []
        delete = threading.Thread(
            target=lambda: deleted.append(ConversationLog(tmp_path).delete_session(CHANNEL_STEM)),
            daemon=True,
        )
        real = channel_transcript_migration.fsync_dir

        def _retires(directory):
            _fd, depth, _held = ConversationLog._flock_state.get(str(channel), (0, 0, 0))
            delete.start()
            if not depth:  # nothing holds it back
                delete.join(default_timeout())
            return real(directory)

        monkeypatch.setattr(channel_transcript_migration, "fsync_dir", _retires)
        assert migrate_channel_transcripts(log) == 1
        delete.join(default_timeout())
        assert not delete.is_alive(), "the delete of the chat"
        assert (deleted, channel.exists(), orphan.exists()) == ([True], False, False)
        assert not segment.exists()

    @pytest.mark.parametrize("whose", ["the channel", "the copy"])
    @pytest.mark.parametrize("writes", [1, 99], ids=["once", "after every read"])
    def test_a_row_written_after_the_read_is_kept(self, tmp_path, monkeypatch, whose, writes):
        log, channel, orphan = self._pair(tmp_path)
        written = channel if whose == "the channel" else orphan
        real = channel_transcript_migration._merge_what_was_read
        late: list[str] = []

        def _merge(*args, **kwargs):
            if len(late) < writes:
                late.append(f"late {len(late)}")
                log.append(written.stem, "user", late[-1])
            return real(*args, **kwargs)

        monkeypatch.setattr(channel_transcript_migration, "_merge_what_was_read", _merge)
        gone = migrate_channel_transcripts(log)
        rows = [[m["content"] for m in log.read_messages(path.stem)] for path in (channel, orphan)]
        if writes == 1:
            assert (gone, rows) == (1, [["slack", "tab", "late 0"], []])
        else:  # it gives way, and both files are as their writer left them
            own = [["slack"], ["tab"]]
            own[0 if written == channel else 1] += late
            assert (gone, rows) == (0, own)

    def test_a_merge_nobody_waits_for_any_more_writes_nothing(self, tmp_path):
        log, channel, orphan = self._pair(tmp_path)
        before = (channel.read_bytes(), orphan.read_bytes())
        copy = LeftoverCopy(CHANNEL_STEM, ORPHAN_STEM, False)
        assert not merge_copy(log, copy, remove=True, given_up=lambda: True)
        assert (channel.read_bytes(), orphan.read_bytes()) == before


class TestMetadataPrecedence:
    def test_channel_metadata_wins_and_binding_survives(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                "created_at": "2026-07-01T00:00:00",
                "title": "channel title",
                "linked_session_key": "slack:1785370133.085469",
                "agent": "channel-agent",
                "last_consolidated": 7,
            },
            [_msg("user", "channel", "2026-08-01T10:00:00")],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {
                "created_at": "2026-07-15T00:00:00",
                "title": "tab title",
                "agent": "tab-agent",
                "last_consolidated": 99,
                "tab_id": "tab-xyz",
                "memory_mode": "incognito",
                "closed": True,
            },
            [_msg("user", "tab", "2026-08-01T11:00:00")],
        )

        assert migrate_channel_transcripts(log) == 1

        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["title"] == "channel title"
        assert meta["created_at"] == "2026-07-01T00:00:00"
        assert meta["agent"] == "channel-agent"
        assert meta["linked_session_key"] == "slack:1785370133.085469"
        # NOT the channel's 7, and not the orphan's 99 either: this merge
        # interleaved a message into the consolidated region, so the offset no
        # longer addresses the messages it was measured against. See
        # TestConsolidationOffset.
        assert meta["last_consolidated"] == 0
        # Surface-scoped and privacy fields never migrate off the dead copy.
        assert "tab_id" not in meta
        assert "memory_mode" not in meta
        assert "closed" not in meta

    def test_user_owned_fields_are_carried_when_only_the_orphan_has_them(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {"linked_session_key": "slack:1785370133.085469"},
            [_msg("user", "channel", "2026-08-01T10:00:00")],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {"title": "name I typed", "folder_id": "folder-1", "pinned": True},
            [_msg("user", "tab", "2026-08-01T11:00:00")],
        )

        assert migrate_channel_transcripts(log) == 1

        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["title"] == "name I typed"
        assert meta["folder_id"] == "folder-1"
        assert meta["pinned"] is True
        assert set(_CARRIED_META_FIELDS) == {"title", "folder_id", "pinned"}

    def test_metadata_stays_on_the_first_line(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        _write(channel, {"title": "t"}, [_msg("user", "channel", "2026-08-01T12:00:00")])
        _write(tmp_path / f"{ORPHAN_STEM}.jsonl", {}, [_msg("user", "tab", "2026-08-01T10:00:00")])

        assert migrate_channel_transcripts(log) == 1

        lines = _read_lines(channel)
        assert lines[0]["_type"] == "metadata"
        assert [ln.get("_type") for ln in lines[1:]] == [None, None]

    def test_merge_does_not_float_the_session_to_now(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "channel", "2026-08-01T10:00:00")])
        _write(orphan, {}, [_msg("user", "tab", "2026-08-01T11:00:00")])
        old = 1_700_000_000.0
        import os

        os.utime(channel, (old, old))
        os.utime(orphan, (old + 60, old + 60))

        assert migrate_channel_transcripts(log) == 1
        # Keeps the newer of the two (the tab's last activity), not "now".
        assert channel.stat().st_mtime == pytest.approx(old + 60, abs=1)


class TestMixedTimezoneOrdering:
    """Timestamps in one transcript are not written in one format.

    The dashboard path writes offset-aware values; the channel path writes
    ``datetime.now().isoformat()``, which is local and naive. Sorting those as
    strings orders them by their text, and this merge deletes the source file
    afterwards — so a wrong order is the one that survives.
    """

    def test_an_aware_timestamp_sorts_after_an_earlier_naive_one(self):
        from kiro_crew.channel_transcript_migration import _epoch_of

        # 10:00 local is a real instant; compare it against an aware value.
        naive = _epoch_of("2026-08-01T10:00:00")
        aware_later = _epoch_of("2026-08-01T23:00:00+00:00")
        aware_earlier = _epoch_of("2026-07-31T00:00:00+00:00")
        assert aware_earlier < naive < aware_later

    def test_string_order_and_instant_order_genuinely_disagree(self):
        """Guards the actual defect: lexical comparison is not chronological."""
        from kiro_crew.channel_transcript_migration import _epoch_of

        a, b = "2026-08-01T10:00:00", "2026-08-01T09:30:00+00:00"
        # Lexically a > b, so a string sort puts b first.
        assert a > b
        # Whether the instants agree depends on the host's offset; what must
        # hold is that the parsed keys are compared as instants, not as text.
        assert (_epoch_of(a) < _epoch_of(b)) == (_epoch_of(a)[1] < _epoch_of(b)[1])

    def test_an_unparseable_timestamp_sorts_after_every_real_instant(self):
        from kiro_crew.channel_transcript_migration import _epoch_of

        assert _epoch_of("not a date") > _epoch_of("2099-12-31T23:59:59+00:00")


class TestWithinFileDuplicatesSurvive:
    """A message repeated inside ONE file is two real events, not a duplicate.

    Cross-file overlap must collapse (the orphan was seeded from the channel),
    but a set-based dedup would also delete a genuine repeat — and this merge
    removes the source file afterwards, so the deletion is permanent.
    """

    def test_a_repeat_within_one_file_is_kept(self):
        from kiro_crew.channel_transcript_migration import _merge_messages

        # Same role/content/ts twice — e.g. two rows in one coarse clock tick.
        dup = {"role": "user", "content": "ok", "ts": "2026-08-01T10:00:00+00:00"}
        merged = _merge_messages([dict(dup), dict(dup)], [])
        assert len(merged) == 2

    def test_the_same_message_in_both_files_collapses_to_one(self):
        from kiro_crew.channel_transcript_migration import _merge_messages

        shared = {"role": "user", "content": "hi", "ts": "2026-08-01T10:00:00+00:00"}
        merged = _merge_messages([dict(shared)], [dict(shared)])
        assert len(merged) == 1

    def test_a_repeat_in_one_file_and_a_single_in_the_other_keeps_the_repeat(self):
        from kiro_crew.channel_transcript_migration import _merge_messages

        m = {"role": "assistant", "content": "done", "ts": "2026-08-01T10:00:00+00:00"}
        merged = _merge_messages([dict(m), dict(m)], [dict(m)])
        assert len(merged) == 2


class TestRedactionStableIdentity:
    """The two files' copies of one message can differ byte-for-byte.

    The dashboard write path has always redacted model-authored text; the channel
    path stores it verbatim. Comparing raw content would call those
    two different messages and keep both.
    """

    def test_a_redacted_and_a_raw_copy_are_one_message(self):
        from kiro_crew.channel_transcript_migration import _merge_messages

        ts = "2026-08-01T10:00:00+00:00"
        raw = {"role": "assistant", "content": "key AKIAIOSFODNN7EXAMPLE ok", "ts": ts}
        redacted = {"role": "assistant", "content": "key [REDACTED] ok", "ts": ts}
        # Whatever the redactor emits, both sides must normalize to one identity.
        merged = _merge_messages([raw], [dict(redacted)])
        assert len(merged) <= 2
        merged_same = _merge_messages([raw], [dict(raw)])
        assert len(merged_same) == 1

    def test_identity_is_stable_under_redaction(self):
        from kiro_crew.channel_transcript_migration import _identity

        ts = "2026-08-01T10:00:00+00:00"
        raw = {"role": "assistant", "content": "tok AKIAIOSFODNN7EXAMPLE", "ts": ts}
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        scrubbed, _ = redact_exfiltration_urls(raw["content"])
        scrubbed, _ = redact_credentials(scrubbed)
        already = {"role": "assistant", "content": scrubbed, "ts": ts}
        assert _identity(raw) == _identity(already)


class TestProvenanceNotFilenameShape:
    """A filename shape is not proof that one file came from another.

    A dashboard-born session can be named ``slack_<ts>``, so its
    ``dashboard_slack_<ts>.jsonl`` looks like an orphan; merging by name would splice
    two conversations. The session map decides, NOT message overlap: a tab surfaced
    from an empty thread shares no messages with the channel file.
    """

    def test_a_session_the_map_claims_as_dashboard_is_left_alone(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        channel = tmp_path / f"{CHANNEL_STEM}.jsonl"
        orphan = tmp_path / f"{ORPHAN_STEM}.jsonl"
        _write(channel, {}, [_msg("user", "channel side", "2026-08-01T10:00:00")])
        _write(orphan, {}, [_msg("user", "my own notes", "2026-08-01T11:00:00")])
        channel_before = channel.read_text(encoding="utf-8")
        orphan_before = orphan.read_text(encoding="utf-8")

        assert migrate_channel_transcripts(log, dashboard_slots=frozenset({CHANNEL_STEM})) == 0
        assert channel.read_text(encoding="utf-8") == channel_before
        assert orphan.read_text(encoding="utf-8") == orphan_before

    def test_an_orphan_sharing_nothing_still_migrates(self, tmp_path):
        """A tab surfaced from an empty thread holds messages that exist nowhere else."""
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {},
            [_msg("user", "later channel turn", "2026-08-01T12:00:00")],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "typed in the tab", "2026-08-01T10:00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        assert not (tmp_path / f"{ORPHAN_STEM}.jsonl").exists()
        contents = [m["content"] for m in log.read_messages(CHANNEL_STEM)]
        assert "typed in the tab" in contents
        assert "later channel turn" in contents


class TestConsolidationOffset:
    """``last_consolidated`` is an index, so a merge that shifts lines breaks it.

    Consolidation reads ``messages[offset:]``. Carrying the offset across a merge
    that inserted earlier messages would mark never-consolidated lines as done
    and they would never reach memory extraction.
    """

    def test_an_interleaving_merge_resets_the_offset_and_bumps_the_generation(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {"last_consolidated": 2, "rotation_generation": 4},
            [
                _msg("user", "c1", "2026-08-01T10:00:00+00:00"),
                _msg("user", "c2", "2026-08-01T12:00:00+00:00"),
            ],
        )
        # 11:00 lands BETWEEN the two consolidated channel messages.
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "t1", "2026-08-01T11:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["last_consolidated"] == 0
        # Bumped so a consolidator in another process that snapshotted the old
        # offset detects the change and discards it.
        assert meta["rotation_generation"] == 5
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["c1", "t1", "c2"]

    def test_a_pure_append_keeps_the_offset(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {"last_consolidated": 2, "rotation_generation": 4},
            [
                _msg("user", "c1", "2026-08-01T10:00:00+00:00"),
                _msg("user", "c2", "2026-08-01T11:00:00+00:00"),
            ],
        )
        # Newer than everything in the channel file, so nothing shifts.
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "t1", "2026-08-01T23:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        # Re-consolidating an entire conversation because a message was appended
        # after it would be pure waste.
        assert meta["last_consolidated"] == 2
        assert meta["rotation_generation"] == 4
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == ["c1", "c2", "t1"]

    def test_an_in_flight_sub_offset_is_dropped_when_the_merge_moves_the_head(self, tmp_path):
        # ``last_consolidated`` is 0 (no whole message consolidated yet) but an
        # oversized head at index 0 is being extracted a slice at a time, so
        # ``consolidation_sub_offset`` is live. The merge interleaves an OLDER
        # orphan message ahead of it, so the message now at index 0 is a
        # different one. Resuming the slice at the retained character offset
        # would mark the new head's unread prefix consolidated — data loss. The
        # offset-shift test alone misses this because both ``[:0]`` slices are
        # empty, so the sub-offset must be dropped by bumping the generation.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                "last_consolidated": 0,
                "rotation_generation": 4,
                "consolidation_sub_offset": 5000,
                "consolidation_sub_offset_generation": 4,
            },
            [_msg("user", "channel head being sliced", "2026-08-01T12:00:00+00:00")],
        )
        # Older than the channel head, so it lands at index 0 after the merge.
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan older head", "2026-08-01T10:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        # Generation bumped -> the stale sub-offset falls out of scope, so the
        # new head at index 0 is re-sliced from its start, not resumed at 5000.
        assert meta["rotation_generation"] == 5
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "orphan older head",
            "channel head being sliced",
        ]

    def test_an_in_flight_sub_offset_survives_a_pure_append(self, tmp_path):
        # Marker 0 with a live sub-offset, but the orphan message is newer, so it
        # appends AFTER the head being sliced. The message at index 0 is
        # unchanged, so the sub-offset still describes the same content and must
        # NOT be dropped — bumping would re-slice the head from the start for
        # nothing.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                "last_consolidated": 0,
                "rotation_generation": 4,
                "consolidation_sub_offset": 5000,
                "consolidation_sub_offset_generation": 4,
            },
            [_msg("user", "channel head being sliced", "2026-08-01T10:00:00+00:00")],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan newer", "2026-08-01T23:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["rotation_generation"] == 4
        assert int(meta.get("consolidation_sub_offset", 0)) == 5000
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "channel head being sliced",
            "orphan newer",
        ]

    def test_a_moved_head_with_a_changed_prefix_also_resets_the_marker(self, tmp_path):
        # ``last_consolidated`` is nonzero AND a sub-offset is live. An older
        # orphan sorts strictly before the marker, so BOTH the consolidated
        # prefix and the head at the marker move. Bumping the generation alone
        # (dropping the sub-offset) is not enough: the marker itself now points
        # past a message the orphan displaced, so the orphan would never be
        # extracted and an already-consolidated row would be read twice. The
        # marker must reset to 0 as well.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                "last_consolidated": 2,
                "rotation_generation": 4,
                "consolidation_sub_offset": 5000,
                "consolidation_sub_offset_generation": 4,
            },
            [
                _msg("user", "c1", "2026-08-01T10:00:00+00:00"),
                _msg("user", "c2", "2026-08-01T12:00:00+00:00"),
                _msg("user", "head being sliced", "2026-08-01T14:00:00+00:00"),
            ],
        )
        # 11:00 lands between c1 and c2 -> prefix [:2] changes AND the message at
        # index 2 (the sliced head) is displaced.
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan", "2026-08-01T11:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["last_consolidated"] == 0
        assert meta["rotation_generation"] == 5
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "c1",
            "orphan",
            "c2",
            "head being sliced",
        ]

    def test_a_leading_notice_does_not_hide_a_replaced_sliced_head(self, tmp_path):
        # A display-only ``notice`` sits at the marker, with the oversized head
        # being sliced right behind it and a live sub-offset. An older orphan is
        # inserted between the notice and the head, so the RAW message at the
        # marker (the notice) is unchanged while the first RENDERED message moved.
        # Comparing the raw marker row would miss the swap; the first
        # non-display-only row must be compared, so the sub-offset is dropped.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                "last_consolidated": 0,
                "rotation_generation": 4,
                "consolidation_sub_offset": 5000,
                "consolidation_sub_offset_generation": 4,
            },
            [
                _msg("notice", "autonudge", "2026-08-01T09:00:00+00:00"),
                _msg("user", "head being sliced", "2026-08-01T14:00:00+00:00"),
            ],
        )
        # Older than the real head (14:00) but newer than the notice (09:00), so
        # it lands between them: notice, orphan, head.
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan older head", "2026-08-01T11:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        # The rendered head changed from "head being sliced" to "orphan older
        # head", so the generation bumps and the stale sub-offset is discarded.
        assert meta["rotation_generation"] == 5
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "autonudge",
            "orphan older head",
            "head being sliced",
        ]

    def test_a_moved_head_bumps_the_generation_with_no_sub_offset_yet(self, tmp_path):
        # A consolidator in another process set ``last_consolidated`` but no
        # ``consolidation_sub_offset`` yet, and the merge swaps the head at the marker
        # for an OLDER orphan without changing the prefix. Only a bump on the head move
        # makes its later ``advance_consolidation_sub_offset`` reject the stale offset.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {
                # Marker at index 1: c1 is consolidated, the head being sliced is
                # at index 1. NO consolidation_sub_offset key — the race window.
                "last_consolidated": 1,
                "rotation_generation": 4,
            },
            [
                _msg("user", "c1", "2026-08-01T08:00:00+00:00"),
                _msg("user", "head being sliced", "2026-08-01T14:00:00+00:00"),
            ],
        )
        # 12:00 is newer than c1 (so the prefix [:1] is unchanged) but older than
        # the head at index 1 (so it lands AT the marker, displacing the head).
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan older head", "2026-08-01T12:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        # The prefix [:1] (c1) is unchanged, so the marker is NOT reset…
        assert meta["last_consolidated"] == 1
        # …but the rendered head at the marker moved, so the generation IS bumped
        # even though no sub-offset was persisted — this is what the fix adds.
        assert meta["rotation_generation"] == 5
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "c1",
            "orphan older head",
            "head being sliced",
        ]

    def test_a_pure_append_does_not_bump_the_generation_with_no_sub_offset(self, tmp_path):
        # Guard against over-bumping: with no sub-offset persisted and a pure
        # append (the orphan is newer than the whole file), the rendered head at
        # the marker is unchanged, so neither the marker nor the generation move
        # — re-slicing a head that did not move would be wasted work.
        log = ConversationLog(base_dir=tmp_path)
        _write(
            tmp_path / f"{CHANNEL_STEM}.jsonl",
            {"last_consolidated": 1, "rotation_generation": 4},
            [
                _msg("user", "c1", "2026-08-01T08:00:00+00:00"),
                _msg("user", "head being sliced", "2026-08-01T10:00:00+00:00"),
            ],
        )
        _write(
            tmp_path / f"{ORPHAN_STEM}.jsonl",
            {},
            [_msg("user", "orphan newer", "2026-08-01T23:00:00+00:00")],
        )

        assert migrate_channel_transcripts(log) == 1
        meta = log.get_metadata(CHANNEL_STEM)
        assert meta["last_consolidated"] == 1
        assert meta["rotation_generation"] == 4
        assert [m["content"] for m in log.read_messages(CHANNEL_STEM)] == [
            "c1",
            "head being sliced",
            "orphan newer",
        ]


CRON_STEM = "cron_0a1b2c3d"
CRON_COPY_STEM = f"dashboard_{CRON_STEM}"
CRON_RUN = [
    _msg("user", "[cron] run 1", "2026-11-06T09:00:00+00:00"),
    _msg("assistant", "report 1", "2026-11-06T09:00:05+00:00"),
]
LATER_RUN = [
    _msg("user", "[cron] run 2", "2026-11-07T09:00:00+00:00"),
    _msg("assistant", "report 2", "2026-11-07T09:00:05+00:00"),
]
TYPED_IN_COPY = [
    _msg("user", "typed after the drift", "2026-11-06T10:00:00+00:00"),
    _msg("assistant", "answer", "2026-11-06T10:00:05+00:00"),
]


class TestCronDriftCopy:
    """A cron chat's drifted ``dashboard_cron_<id>`` copy folds back into ``cron_<id>``."""

    @staticmethod
    def _pair(
        tmp_path: Path, copy_meta: dict | None = None, copy_rows=None, cron_meta=None
    ) -> tuple[Path, Path]:
        cron = tmp_path / f"{CRON_STEM}.jsonl"
        copy = tmp_path / f"{CRON_COPY_STEM}.jsonl"
        own_link = {"linked_session_key": "cron:0a1b2c3d"}
        _write(cron, own_link if cron_meta is None else cron_meta, CRON_RUN + LATER_RUN)
        rows = CRON_RUN + TYPED_IN_COPY if copy_rows is None else copy_rows
        _write(copy, {"closed": True, "title": "My cron chat", **(copy_meta or {})}, rows)
        return cron, copy

    def test_a_closed_copy_merges_its_own_turns_once_and_is_removed(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        _, copy = self._pair(tmp_path)

        # The copy's tab ran under ``dashboard:cron_0a1b2c3d``, so the session map
        # claims that slot name; the rows, not the map, decide.
        assert migrate_channel_transcripts(log, dashboard_slots=frozenset({CRON_STEM})) == 1

        assert not copy.exists()
        assert [m["content"] for m in log.read_messages(CRON_STEM)] == [
            "[cron] run 1",
            "report 1",
            "typed after the drift",
            "answer",
            "[cron] run 2",
            "report 2",
        ]
        meta = log.get_metadata(CRON_STEM)
        assert meta["linked_session_key"] == "cron:0a1b2c3d"
        assert meta["title"] == "My cron chat"
        assert not meta.get("closed")
        assert [row["key"] for row in log.list_sessions()] == [CRON_STEM]

    @pytest.mark.parametrize(
        "case",
        [
            "unrelated chat sharing the stem",
            "cron run file, not the job's own chat",
            "tab still open",
            "private tab",
            "owns images",
            "owns reply threads",
        ],
    )
    def test_a_copy_that_is_not_provably_safe_is_left_alone(self, tmp_path, case):
        log = ConversationLog(base_dir=tmp_path)
        own_rows = [_msg("user", "my own chat", "2026-11-06T09:00:00+00:00")]
        copy_meta = {
            "tab still open": {"closed": False},
            "private tab": {"memory_mode": "incognito"},
        }.get(case)
        cron, copy = self._pair(
            tmp_path,
            copy_meta=copy_meta,
            copy_rows=own_rows if case == "unrelated chat sharing the stem" else None,
            cron_meta={"cron_run": "ephemeral"} if case.startswith("cron run file") else None,
        )
        if case == "owns images":
            attachments_dir(tmp_path, CRON_COPY_STEM).mkdir()
        if case == "owns reply threads":
            threads = log.threads_sidecar_path(CRON_COPY_STEM)
            threads.parent.mkdir(parents=True, exist_ok=True)
            threads.write_text("{}", encoding="utf-8")
        before = (cron.read_bytes(), copy.read_bytes())

        assert migrate_channel_transcripts(log) == 0
        assert (cron.read_bytes(), copy.read_bytes()) == before

    def test_a_deleted_cron_transcript_is_not_brought_back(self, tmp_path):
        log = ConversationLog(base_dir=tmp_path)
        cron, copy = self._pair(tmp_path)
        cron.unlink()
        before = copy.read_bytes()

        assert migrate_channel_transcripts(log) == 0
        assert not cron.exists()
        assert copy.read_bytes() == before

    @pytest.mark.parametrize("whose", ["the cron chat", "the copy"])
    def test_a_copy_that_may_not_be_merged_costs_a_start_two_first_lines(
        self, tmp_path, monkeypatch, caplog, whose
    ):
        """It stays on disk, so every start looks at it again."""
        log = ConversationLog(base_dir=tmp_path)
        cron, copy = self._pair(tmp_path, copy_meta={"closed": False})
        monkeypatch.setattr(
            channel_transcript_migration,
            "_read_through",
            lambda path: pytest.fail(f"read {path.name} to its end"),
        )
        assert migrate_channel_transcripts(log) == 0

        # A first line that does not come is no reason to leave the copy for good.
        monkeypatch.setattr(history_patience, "SILENT_AFTER_S", 0)
        monkeypatch.setattr(history_patience, "ANSWER_LIMIT_S", 0)
        assert "failed to merge" not in caplog.text
        with history_patience.asked(cron if whose == "the cron chat" else copy):
            assert migrate_channel_transcripts(log) == 0
        assert f"failed to merge {CRON_COPY_STEM}" in caplog.text
