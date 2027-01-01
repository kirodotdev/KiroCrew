"""Tests for kiro_crew.security: redaction on output sinks and across stream chunks.

``redact_and_truncate``, the SEL emitters that redact before truncating, ``scan_history``,
``StreamRedactor`` (cross-chunk streaming redaction) and the ``scan_memory`` import guard. The
JOSE samples ``TestStreamRedactor`` reads live in ``security_helpers``.
"""

from __future__ import annotations

import base64
import json
import os
import string
from datetime import datetime, timezone

import pytest
import security_helpers

from kiro_crew import security
from kiro_crew.security import (
    REDACTED_CREDENTIAL_TAG,
    deny_gate,
    redact_and_truncate,
    scan_history,
)
from kiro_crew.security.redaction_structured.stream import TAIL
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic, synth

# A synthetic 40-character GitHub token with a valid checksum. AWS key IDs
# (``AKIA...``) are identifiers the redactor keeps visible, and so is a bare
# 40-character run, so the tests below redact a published-format token instead.
_TOKEN = github_classic(seed=83)


def _jose_header(min_len: int, **extra: str) -> str:
    """A base64url JOSE header segment at least *min_len* characters long."""
    raw = json.dumps({"alg": "HS256", **extra, "pad": "A" * min_len}).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class TestRedactAndTruncate:
    """Tests for redact_and_truncate()."""

    def test_truncates_long_text(self) -> None:
        text = "x" * 10000
        result = redact_and_truncate(text, max_chars=100)
        assert len(result) <= 100

    def test_redacts_credentials_in_truncated(self) -> None:
        text = f"Key: {_TOKEN} in output"
        result = redact_and_truncate(text)
        assert _TOKEN not in result

    def test_handles_none(self) -> None:
        assert redact_and_truncate(None) == ""

    def test_credential_straddling_boundary_not_leaked(self) -> None:
        """A secret spanning the max_chars cut must not leak a partial.

        Redaction runs over the full text before truncation. Truncating first
        would slice the secret in half, leaving an unredactable prefix that
        does not match the credential regex and would leak on the wire.
        """
        prefix = "prefix "  # 7 chars
        secret = _TOKEN  # 40-char GitHub token
        text = prefix + secret + " trailing"
        # Boundary lands 8 chars into the 40-char token.
        max_chars = len(prefix) + 8
        result = redact_and_truncate(text, max_chars=max_chars)
        assert len(result) <= max_chars
        # No fragment of the secret survives.
        assert secret[:4] not in result


class TestSELEmittersRedactBeforeTruncate:
    """SEL metadata emitters must redact BEFORE truncating.

    Slicing to 200 chars before redacting writes a credential straddling the
    200-char boundary to the durable audit event with its tail cut off, in the
    shape the credential regex cannot match. Each test plants a 40-char
    GitHub token straddling index 200 and asserts no fragment of it
    (its first four characters) survives in the emitted event's metadata.

    These call the emitters DIRECTLY, so they pin the emitter's own ordering and
    nothing about what a caller feeds it. Redaction here is case-sensitive by
    design, so a caller that hands over a case-folded view defeats it while these
    still pass; that half is pinned in test_push_branch_gate.py
    (``test_allow_audit_records_the_raw_command_not_the_matching_view``).
    """

    SECRET = _TOKEN  # 40-char GitHub token

    def test_push_allow_event_redacts_straddling_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import security

        logged: list = []

        class _RecorderLog:
            def log(self, event: object) -> None:
                logged.append(event)

        monkeypatch.setattr(deny_gate, "sel", lambda: _RecorderLog())

        # Build a push command whose token starts a few chars before index 200
        # so the 20-char key straddles the 200-char cut, and the total length
        # exceeds 200 chars.
        prefix = "git push https://x:"
        pad = "a" * (200 - len(prefix) - 4)
        command = prefix + pad + self.SECRET + "@github.com/o/r " + "y" * 300
        assert len(command) > 200
        assert 200 - len(prefix + pad) < len(self.SECRET)  # key straddles the cut

        security._emit_push_allow_event(command)

        assert len(logged) == 1
        event = logged[0]
        assert event.event_type == "push_allowed"
        assert not any(
            self.SECRET[:4] in str(value) for value in event.metadata.values()
        ), event.metadata

    def test_injection_dropped_event_redacts_straddling_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import security

        logged: list = []

        class _RecorderLog:
            def log(self, event: object) -> None:
                logged.append(event)

        monkeypatch.setattr(deny_gate, "sel", lambda: _RecorderLog())

        # The space keeps the secret a run of its own; glued to the pad it
        # would be one long run and no 40-character secret.
        pad = "p" * (200 - 5) + " "
        sample = pad + self.SECRET + " " + "z" * 300
        assert len(sample) > 200
        assert 200 - len(pad) < len(self.SECRET)  # key straddles the cut

        security.audit_injection_dropped(
            surface="slack",
            session_key="k",
            channel_id="C",
            thread_ts="1",
            sample=sample,
        )

        assert len(logged) == 1
        event = logged[0]
        assert event.event_type == "prompt_injection_dropped"
        assert not any(
            self.SECRET[:4] in str(value) for value in event.metadata.values()
        ), event.metadata


def _write_rows(path, rows) -> None:
    """Write *rows* as one transcript file, one JSON object per line."""
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _shell_row(command: str) -> dict:
    """A tool row in the transcript shape: the command rides ``meta.input`` as JSON."""
    return {
        "role": "tool",
        "content": "Run",
        "meta": {"kind": "execute", "input": json.dumps({"command": command})},
    }


class TestScanHistory:
    """Tests for scan_history() over session transcripts."""

    def test_detects_suspicious_command_in_history(self, tmp_path) -> None:
        _write_rows(
            tmp_path / "session1.jsonl",
            [
                {"role": "assistant", "content": "rm -rf /"},
                {"role": "assistant", "content": "echo hello"},
            ],
        )
        findings, scanned = scan_history(tmp_path)
        assert len(findings) == 1 and scanned == 2
        assert "rm -rf /" in findings[0]["snippet"]

    def test_detects_command_in_a_tool_row(self, tmp_path) -> None:
        """A shell tool row carries its command in ``meta.input``, not ``content``."""
        _write_rows(
            tmp_path / "dashboard_chat-1-1.jsonl",
            [{"_type": "metadata", "title": "t"}, _shell_row("chmod 777 /srv/app")],
        )
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert [f["snippet"] for f in findings] == ["chmod 777 /srv/app"]
        assert findings[0]["file"] == "dashboard_chat-1-1.jsonl"

    def test_detects_a_command_saved_on_a_later_row(self, tmp_path) -> None:
        """A call's arguments can come after its row, and are then saved on the next one."""
        command = _shell_row("chmod 777 /srv/app")["meta"]
        late = {"late": [{"mid": "m-t", "meta": command}]}
        rows = [
            {"role": "tool", "content": "Run", "meta": {"mid": "m-t"}},
            {"role": "user", "content": "next", "meta": {"mid": "m-u", "crew_tool": late}},
        ]
        _write_rows(tmp_path / "s.jsonl", rows)
        findings, scanned = scan_history(tmp_path)
        assert scanned == 2
        assert [f["snippet"] for f in findings] == ["chmod 777 /srv/app"]

    def test_detects_a_command_inside_a_use_aws_tool_row(self, tmp_path) -> None:
        """A structured ``use_aws`` payload is audited the way the gate reads it."""
        params = {
            "service_name": "ssm",
            "operation_name": "send-command",
            "parameters": {"parameters": {"commands": ["chmod 777 /srv/app"]}},
        }
        row = {"role": "tool", "content": "Run", "meta": {"input": json.dumps(params)}}
        _write_rows(tmp_path / "aws.jsonl", [row])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert [f["file"] for f in findings] == ["aws.jsonl"]

    def test_reads_the_newest_rows_of_a_long_transcript(self, tmp_path) -> None:
        """The flagged row is the LAST of 150, so a head read of 100 misses it."""
        rows = [_shell_row("echo ok") for _ in range(149)] + [_shell_row("rm -rf ~")]
        _write_rows(tmp_path / "s.jsonl", rows)
        findings, scanned = scan_history(tmp_path, last_n=100)
        assert scanned == 100
        assert [f["snippet"] for f in findings] == ["rm -rf ~"]

    def test_budget_spans_files_newest_first(self, tmp_path) -> None:
        old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
        _write_rows(old, [_shell_row("rm -rf /"), _shell_row("echo old")])
        _write_rows(new, [_shell_row("echo new")])
        os.utime(old, (1_000_000, 1_000_000))
        os.utime(new, (2_000_000, 2_000_000))
        assert scan_history(tmp_path, last_n=2) == ([], 2)
        findings, scanned = scan_history(tmp_path, last_n=3)
        assert scanned == 3 and [f["file"] for f in findings] == ["old.jsonl"]

    def test_newest_rows_are_chosen_by_timestamp_across_files(self, tmp_path) -> None:
        """A busy transcript cannot spend the whole budget when another holds newer rows."""
        base = 1_800_000_000
        busy, other = tmp_path / "busy.jsonl", tmp_path / "other.jsonl"

        def _at(command: str, epoch: float) -> dict:
            stamp = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
            return {**_shell_row(command), "ts": stamp}

        # Rows at base+0..9 in the busy file, one flagged row at base+7.5 in the other.
        _write_rows(busy, [_at("echo busy", base + i) for i in range(10)])
        _write_rows(other, [_at("rm -rf /", base + 7.5)])
        # The busy file was written last, so a newest-file-first walk reads it first.
        os.utime(other, (base + 7.5, base + 7.5))
        os.utime(busy, (base + 9, base + 9))
        findings, scanned = scan_history(tmp_path, last_n=5)
        assert scanned == 5
        assert [f["file"] for f in findings] == ["other.jsonl"]

    def test_naive_legacy_timestamps_are_read_as_local_time(self, tmp_path) -> None:
        """Rows with an offset-free ``ts`` keep their own time, not their file's mtime."""
        base = 1_800_000_000
        busy, other = tmp_path / "busy.jsonl", tmp_path / "other.jsonl"

        def _naive(command: str, epoch: float) -> dict:
            return {**_shell_row(command), "ts": datetime.fromtimestamp(epoch).isoformat()}

        _write_rows(busy, [_naive("echo busy", base + i) for i in range(10)])
        _write_rows(other, [_naive("rm -rf /", base + 7.5)])
        os.utime(other, (base + 7.5, base + 7.5))
        os.utime(busy, (base + 9, base + 9))
        findings, scanned = scan_history(tmp_path, last_n=5)
        assert scanned == 5
        assert [f["file"] for f in findings] == ["other.jsonl"]

    def test_a_row_stamped_after_its_file_mtime_is_still_read(self, tmp_path) -> None:
        """A file's mtime is not an upper bound on its rows' ``ts``, so it is never skipped."""
        base = 1_800_000_000
        busy, ahead = tmp_path / "busy.jsonl", tmp_path / "ahead.jsonl"

        def _at(command: str, epoch: float) -> dict:
            stamp = datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()
            return {**_shell_row(command), "ts": stamp}

        _write_rows(busy, [_at("echo busy", base + i) for i in range(10)])
        # Stamped ahead of the clock (base+50), but its file mtime is older (base+1).
        _write_rows(ahead, [_at("rm -rf /", base + 50)])
        os.utime(ahead, (base + 1, base + 1))
        os.utime(busy, (base + 9, base + 9))
        findings, scanned = scan_history(tmp_path, last_n=5)
        assert scanned == 5
        assert [f["file"] for f in findings] == ["ahead.jsonl"]

    @pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00", "9999-12-31T23:59:59"])
    def test_a_boundary_year_stamp_does_not_stop_the_scan(self, tmp_path, stamp) -> None:
        """A ``ts`` that parses but cannot convert falls back to the file mtime."""
        _write_rows(tmp_path / "s.jsonl", [{**_shell_row("rm -rf /"), "ts": stamp}])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert [f["snippet"] for f in findings] == ["rm -rf /"]

    def test_a_cut_off_shell_input_is_audited_as_text(self, tmp_path) -> None:
        """A shell input stored truncated is not JSON, but its text is still audited."""
        cut = json.dumps({"command": "chmod 777 /srv/app # " + "x" * 50})[:60] + "… [truncated]"
        shell = {"role": "tool", "content": "Run", "meta": {"kind": "execute", "input": cut}}
        edit = {"role": "tool", "content": "Edit", "meta": {"kind": "edit", "input": "-rm -rf /"}}
        _write_rows(tmp_path / "s.jsonl", [shell, edit])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 2
        assert len(findings) == 1 and "chmod 777 /srv/app" in findings[0]["snippet"]

    def test_a_row_past_the_json_parser_limits_is_reported_not_raised(self, tmp_path) -> None:
        """A 5,000-digit integer trips the parser's limit; that file is reported, not fatal."""
        _write_rows(tmp_path / "ok.jsonl", [_shell_row("rm -rf /")])
        row = {"role": "tool", "content": "Run", "meta": {"input": '{"n": ' + "9" * 5000 + "}"}}
        _write_rows(tmp_path / "huge.jsonl", [row])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert sorted(f["file"] for f in findings) == ["huge.jsonl", "ok.jsonl"]
        assert "not audited" in next(f for f in findings if f["file"] == "huge.jsonl")["warning"]

    def test_unreadable_transcript_is_a_finding(self, tmp_path) -> None:
        """A transcript the scan cannot open is reported, not skipped as clean."""
        _write_rows(tmp_path / "ok.jsonl", [_shell_row("echo ok")])
        (tmp_path / "broken.jsonl").mkdir()
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert [f["file"] for f in findings] == ["broken.jsonl"]
        assert "not audited" in findings[0]["warning"]

    def test_ignores_user_messages(self, tmp_path) -> None:
        _write_rows(tmp_path / "session1.jsonl", [{"role": "user", "content": "rm -rf /"}])
        assert scan_history(tmp_path) == ([], 1)

    def test_empty_dir(self, tmp_path) -> None:
        assert scan_history(tmp_path) == ([], 0)

    def test_nonexistent_dir(self, tmp_path) -> None:
        assert scan_history(tmp_path / "nope") == ([], 0)

    def test_respects_last_n(self, tmp_path) -> None:
        _write_rows(
            tmp_path / "session1.jsonl", [{"role": "assistant", "content": "rm -rf /"}] * 200
        )
        findings, scanned = scan_history(tmp_path, last_n=5)
        assert len(findings) == 5 and scanned == 5

    def test_one_tool_call_over_several_rows_is_one_finding(self, tmp_path) -> None:
        """The dispatch and approval rows of one call share a ``tool_call_id``."""

        def call_row(call_id: str, command: str | None) -> dict:
            row = _shell_row(command) if command else {"role": "tool", "content": "Run"}
            row.setdefault("meta", {})["tool_call_id"] = call_id
            return row

        rows = [call_row("c1", None), call_row("c1", "rm -rf /"), call_row("c1", "rm -rf /")]
        rows += [call_row("c2", "echo ok")]
        _write_rows(tmp_path / "s.jsonl", rows)
        findings, scanned = scan_history(tmp_path, last_n=2)
        assert scanned == 2, "the folded call took more than one slot"
        assert [f["snippet"] for f in findings] == ["rm -rf /"]

    def test_a_call_approved_after_newer_rows_is_still_recent(self, tmp_path) -> None:
        """A call's later row moves it to the tail with that row's time."""

        def row(call_id: str, command: str, ts: str) -> dict:
            out = _shell_row(command)
            out["meta"]["tool_call_id"] = call_id
            out["ts"] = ts
            return out

        # The call waits for approval while ANOTHER transcript gains newer rows.
        dispatch = row("c1", "git clean -fdx", "2026-01-01T00:00:00+00:00")
        approved = row("c1", "git clean -fdx", "2026-01-01T00:09:00+00:00")
        newer = [row(f"n{i}", "echo ok", f"2026-01-01T00:0{i + 1}:00+00:00") for i in range(3)]
        _write_rows(tmp_path / "waiting.jsonl", [dispatch, approved])
        _write_rows(tmp_path / "busy.jsonl", newer)
        findings, scanned = scan_history(tmp_path, last_n=2)
        assert scanned == 2
        assert [f["snippet"] for f in findings] == [
            "git clean -fdx"
        ], "the approved call kept its first-seen time and fell out of the newest rows"

    def test_a_non_shell_tool_kind_is_not_audited_as_a_command(self, tmp_path) -> None:
        """A ``read`` row's input is not a command; an ``other`` row still is."""
        read = _shell_row("chmod 777 /srv/app")
        read["meta"]["kind"] = "read"
        other = _shell_row("chmod 777 /srv/app")
        other["meta"]["kind"] = "other"
        _write_rows(tmp_path / "read.jsonl", [read])
        _write_rows(tmp_path / "other.jsonl", [other])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 2
        assert [f["file"] for f in findings] == ["other.jsonl"]

    def test_a_transcript_removed_mid_scan_is_skipped_not_reported(
        self, tmp_path, monkeypatch
    ) -> None:
        """A file deleted between the listing and the read is gone, not unreadable."""
        from kiro_crew.security import memory_audit

        _write_rows(tmp_path / "gone.jsonl", [_shell_row("rm -rf /")])
        _write_rows(tmp_path / "kept.jsonl", [_shell_row("echo ok")])
        real = memory_audit._transcript_tail_rows

        def vanish(path, max_rows, mtime):
            if path.name == "gone.jsonl":
                raise FileNotFoundError(path)
            return real(path, max_rows, mtime)

        monkeypatch.setattr(memory_audit, "_transcript_tail_rows", vanish)
        assert scan_history(tmp_path) == ([], 1)

    def test_a_tool_kind_of_the_wrong_type_does_not_stop_the_scan(self, tmp_path) -> None:
        """A ``kind`` that is not text is read as unknown, never raised."""
        odd = {"role": "tool", "content": "Run", "meta": {"kind": [], "input": "{}"}}
        _write_rows(tmp_path / "odd.jsonl", [odd])
        _write_rows(tmp_path / "next.jsonl", [_shell_row("chmod 777 /srv/app")])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 2
        assert [f["file"] for f in findings] == ["next.jsonl"]

    def test_a_cut_off_use_aws_input_is_audited_as_text(self, tmp_path) -> None:
        """A stored ``other``-kind input cut off mid-JSON still carries its command."""
        cut = json.dumps({"parameters": {"commands": ["chmod 777 /srv/app"]}, "pad": "x" * 50})
        row = {"role": "tool", "content": "Run", "meta": {"kind": "other", "input": cut[:-10]}}
        _write_rows(tmp_path / "aws.jsonl", [row])
        findings, scanned = scan_history(tmp_path)
        assert scanned == 1
        assert [f["file"] for f in findings] == ["aws.jsonl"]

    def test_the_kept_tail_holds_bounded_text_only(self, tmp_path) -> None:
        """A huge flagged row is kept as its 200-character snippet, not in full."""
        from kiro_crew.security import memory_audit

        huge = "chmod 777 /srv/app " + "x" * 100_000
        _write_rows(tmp_path / "s.jsonl", [_shell_row(huge)])
        rows = memory_audit._transcript_tail_rows(tmp_path / "s.jsonl", 100, 0.0)
        assert len(rows) == 1 and rows[0][1]
        assert all(len(str(part)) <= 200 for part in rows[0][1:])


class TestStreamRedactor:
    """Tests for StreamRedactor (cross-chunk streaming redaction, issue 3)."""

    @staticmethod
    def _run(chunks):
        from kiro_crew.security import StreamRedactor

        r = StreamRedactor()
        emits = [r.feed(c) for c in chunks]
        emits.append(r.flush())
        return emits

    def test_credential_split_across_chunks(self) -> None:
        emits = self._run(["The secret key is " + _TOKEN[:4], _TOKEN[4:20], _TOKEN[20:]])
        # No single emit leaks a raw fragment
        for e in emits:
            assert _TOKEN not in e
            assert _TOKEN[:4] not in e
            assert _TOKEN[20:] not in e
        joined = "".join(emits)
        assert joined == "The secret key is [REDACTED: credential]"

    def test_char_by_char_stream(self) -> None:
        from kiro_crew.security import StreamRedactor

        r = StreamRedactor()
        out = "".join(r.feed(c) for c in f"x {_TOKEN} y") + r.flush()
        assert _TOKEN not in out
        assert "[REDACTED: credential]" in out

    def test_no_data_loss_benign(self) -> None:
        joined = "".join(self._run(["Hello ", "world, ", "this is ", "fine."]))
        assert joined == "Hello world, this is fine."

    def test_single_chunk_credential(self) -> None:
        joined = "".join(self._run([f"key={_TOKEN} done"]))
        assert _TOKEN not in joined
        assert "REDACTED" in joined

    def test_github_token_split(self) -> None:
        token = github_classic(seed=84)
        joined = "".join(self._run(["use " + token[:14], token[14:30], token[30:]]))
        assert token not in joined
        assert token[4:30] not in joined
        assert "REDACTED" in joined

    def test_reset_discards_buffer(self) -> None:
        from kiro_crew.security import StreamRedactor

        r = StreamRedactor()
        assert r.feed("AKIA") == ""  # held
        r.reset()
        assert r.flush() == ""  # nothing left after reset

    def test_flush_empty(self) -> None:
        from kiro_crew.security import StreamRedactor

        assert StreamRedactor().flush() == ""

    def test_long_unbroken_run_is_capped_no_data_loss(self) -> None:
        """A pathologically long unbroken credential-class run does not grow the
        held buffer without bound: the excess beyond the cap is committed, and
        no content is lost across feed+flush."""
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        r = StreamRedactor()
        # No terminator, all cred-class, and longer than the largest ceiling a run
        # of this class is held to.
        blob = "a" * (_STREAM_HOLDBACK_JWT_MAX + 300)
        emitted = r.feed(blob)
        # Some of the run was committed (not held forever) — held tail is capped.
        assert emitted, "cap did not release any of the oversized run"
        emitted += r.flush()
        assert emitted == blob, "content lost/altered across cap+flush"

    # ── Split `Authorization: Bearer <token>` holdback ──
    # The Bearer credential pattern spans the whitespace after `:` and after
    # `Bearer`; whitespace is not in _CRED_CLASS, so without the partial-anchor
    # the header + spaces commit and the token leaks on the next chunk.

    def test_bearer_split_at_spaces_not_leaked(self) -> None:
        emits = self._run(["Authorization: Bearer ", "opaque-token-value", " trailing text"])
        for e in emits:
            assert "opaque-token-value" not in e
        joined = "".join(emits)
        assert "opaque-token-value" not in joined
        assert "[REDACTED: credential]" in joined
        assert joined.endswith(" trailing text")

    def test_bearer_split_mid_word_not_leaked(self) -> None:
        emits = self._run(["Authorization: Bea", "rer sup3r-secret", " done"])
        for e in emits:
            assert "sup3r-secret" not in e
        joined = "".join(emits)
        assert "sup3r-secret" not in joined
        assert "[REDACTED: credential]" in joined
        assert joined.endswith(" done")

    @pytest.mark.parametrize(
        "chunks",
        (
            ("open &amp", ";token=SECRET", " done"),
            ("open &amp;", "token=SECRET", " done"),
            ("open ?token&#", "61;SECRET", " done"),
        ),
    )
    def test_stays_visible_known_gap_an_entity_spelled_token_parameter(self, chunks) -> None:
        """The table reads a ``token`` parameter in a URL, by its plain spelling: an HTML
        entity separator or ``=`` outside one stays, and the stream commits it as the
        batch does."""
        text = "".join(chunks)
        assert "".join(self._run(chunks)) == text == security.redact(text)

    def test_canonical_tag_split_inside_token_value_is_fixed_point(self) -> None:
        tag = REDACTED_CREDENTIAL_TAG
        split = tag.index("credential") + 2
        joined = "".join(self._run((f"?token={tag[:split]}", f"{tag[split:]} and more text")))
        assert joined == f"?token={tag} and more text"

    def test_canonical_tag_split_in_prose_is_byte_identical(self) -> None:
        tag = REDACTED_CREDENTIAL_TAG
        split = tag.index("credential") + 2
        joined = "".join(self._run((f"prefix {tag[:split]}", f"{tag[split:]} suffix")))
        assert joined == f"prefix {tag} suffix"

    @pytest.mark.parametrize(
        "tag,split",
        tuple(
            (tag, split)
            for tag in security.CREDENTIAL_REDACTION_TAGS
            for split in (1, tag.index(":") + 1, len(tag) - 1)
        ),
    )
    def test_canonical_tag_is_fixed_point_at_internal_chunk_boundaries(self, tag, split) -> None:
        joined = "".join(self._run((f"?token={tag[:split]}", tag[split:])))
        assert joined == f"?token={tag}"

    @pytest.mark.parametrize("tag", security.CREDENTIAL_REDACTION_TAGS)
    def test_complete_canonical_tag_commits_byte_identically(self, tag) -> None:
        assert "".join(self._run((f"?token={tag}",))) == f"?token={tag}"

    def test_non_tag_bracket_value_is_still_redacted_normally(self) -> None:
        joined = "".join(self._run(("https://h.example?token=[NOTATAG: cr", "edential]")))
        assert joined == (
            # The URL ends at the blank and drops the ``:`` that ends a sentence.
            f"https://h.example?token={REDACTED_CREDENTIAL_TAG}: credential]"
        )

    def test_canonical_tag_holdback_never_authorizes_a_drop(self, monkeypatch) -> None:
        monkeypatch.setattr(security, "_STREAM_HOLDBACK_MAX", 4)
        monkeypatch.setattr(security, "_STREAM_HOLDBACK_JWT_MAX", 8)
        tag = REDACTED_CREDENTIAL_TAG
        text = f"?token={tag[: tag.index('credential') + 2]}"
        redactor = security.StreamRedactor(redactor=lambda value: value)
        assert redactor.feed(text) + redactor.flush() == text

    def test_entity_equals_empty_value_not_corrupted_across_chunks(self) -> None:
        joined = "".join(self._run(("open ?token&#", "61;", "&x=1 done")))
        assert joined == "open ?token&#61;&x=1 done"

    def test_html_entity_equals_makes_token_anchor_strong(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            _STREAM_HOLDBACK_MAX,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        assert redactor.feed("?token&#61;" + "x" * 600) == ""
        assert _STREAM_HOLDBACK_MAX < len(redactor._buf) <= _STREAM_HOLDBACK_JWT_MAX

    def test_authorization_in_prose_not_over_held(self) -> None:
        text = "Authorization: granted to all users."
        joined = "".join(self._run(["Authorization: ", "granted to all", " users."]))
        assert joined == text

    def test_bearer_anchor_respects_holdback_cap_no_unbounded_buffer(self) -> None:
        """A long unbroken `Authorization: Bearer <token>` must not pin the buffer.

        The partial-Bearer anchor pulls the commit point back to the
        `Authorization` start; without re-clamping to the holdback ceiling a token
        of all-Bearer-class chars would keep the anchor matching to end-of-buffer
        on every feed, growing the buffer without bound (WS/SSE/Slack DoS) and
        re-scanning O(n^2). The cap (escalated to the JWT ceiling for a credential
        anchor) must stay authoritative: once the withheld tail exceeds it the
        redactor stops accumulating, so the retained buffer stays bounded.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        r = StreamRedactor()
        r.feed("Authorization: Bearer ")
        # Feed a long unbroken Bearer-class token in chunks. The security property
        # under test is the memory bound: the retained buffer must never exceed the
        # ceiling, no matter how long the anchored token runs (that is what prevents
        # the unbounded-growth / O(n^2) DoS).
        for _ in range(60):
            r.feed("a" * 200)  # 12000 chars total, far exceeding the 4096 ceiling
            assert len(r._buf) <= _STREAM_HOLDBACK_JWT_MAX
        r.flush()
        assert len(r._buf) == 0

    # ── Terminal long-token un-bisect + fail-closed ceiling ──

    def test_terminal_long_jwt_not_bisected(self) -> None:
        """A terminal JWT longer than the 512-char DoS floor stays fully redacted.

        Without the JWT-aware cap the
        default 512-char holdback would bisect a long terminal token, emitting the
        first (len-512) chars raw before flush() redacted only the held tail.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_MAX, StreamRedactor

        payload = _jose_header(_STREAM_HOLDBACK_MAX + 800)
        jwt = f"{payload}.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6"
        assert len(jwt) > _STREAM_HOLDBACK_MAX
        r = StreamRedactor()
        emitted = r.feed("Authorization header token ") + r.feed(jwt) + r.flush()
        assert jwt not in emitted
        assert "eyJ" not in emitted  # no raw prefix leaked ahead of the flush
        assert "[REDACTED: credential]" in emitted

    def test_terminal_long_jwe_not_bisected(self) -> None:
        """A 5-segment compact JWE longer than the 512 floor stays fully redacted.

        `_PARTIAL_JWT_TAIL_RE`'s
        trailing-segment quantifier must admit 5 segments (a compact JWE
        header.key.iv.ciphertext.tag) so it escalates the cap instead of bisecting
        the >512-char JWE at the 512 floor and leaking its raw head.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_MAX, StreamRedactor

        # A JWE header names its content encryption (``enc``).
        seg = _jose_header(_STREAM_HOLDBACK_MAX + 400, enc="A256GCM")
        jwe = f"{seg}.QW5rZXk.aXY.Y2lwaGVydGV4dA.dGFn"  # 5 compact JWE segments
        assert len(jwe) > _STREAM_HOLDBACK_MAX
        r = StreamRedactor()
        emitted = r.feed("token ") + r.feed(jwe) + r.flush()
        assert jwe not in emitted
        assert "eyJ" not in emitted  # no raw head leaked ahead of the flush
        assert "[REDACTED: credential]" in emitted

    def test_jose_validated_jwt_split_across_chunks(self) -> None:
        from kiro_crew.security import StreamRedactor

        jws = security_helpers._JWT
        jwe = security_helpers._JWE_DIR
        text = f"host honeyJar.example.com then {jws} and {jwe} done"
        for size in (1, 5, 13):
            r = StreamRedactor()
            chunks = [text[i : i + size] for i in range(0, len(text), size)]
            emitted = "".join(r.feed(c) for c in chunks) + r.flush()
            assert emitted == (
                "host honeyJar.example.com then [REDACTED: credential]"
                " and [REDACTED: credential] done"
            ), size

    def test_holdback_anchor_needs_a_json_header(self) -> None:
        from kiro_crew.security import _partial_jwt_tail

        assert _partial_jwt_tail("see honeyJar.example.com") is None
        assert _partial_jwt_tail("eyJ0.honeyJar.example") is None
        jws = security_helpers._JWT
        assert _partial_jwt_tail(f"x {jws[:40]}") is not None
        assert _partial_jwt_tail("x eyJhbGciOi") is not None  # header still arriving
        assert _partial_jwt_tail(f"eyJfoo.{jws[:40]}").start() == 7

    def test_terminal_long_opaque_bearer_not_bisected(self) -> None:
        """A >512-char opaque (non-JWT) Bearer token stays fully redacted.

        Opaque OAuth/refresh/SSO bearer
        tokens carry no `eyJ` header, so only the JWT anchor escalated the cap —
        an opaque bearer tail longer than 512 chars was bisected, streaming its
        head raw. `_BEARER_ANCHOR_PARTIAL_RE` now holds the whole anchor together
        and also escalates the cap.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_MAX, StreamRedactor

        token = "A1b2C3d4" * ((_STREAM_HOLDBACK_MAX + 400) // 8)  # opaque, no eyJ
        assert len(token) > _STREAM_HOLDBACK_MAX
        r = StreamRedactor()
        emitted = r.feed("Authorization: Bearer ") + r.feed(token) + r.flush()
        assert token not in emitted
        assert token[:_STREAM_HOLDBACK_MAX] not in emitted

    def test_terminal_long_opaque_token_param_not_bisected(self) -> None:
        """A >512-char opaque `?token=` value stays fully redacted.

        `?` `&` `=` are in `_CRED_CLASS`, so a token URL is one withheld run —
        but with no recognised credential anchor a run past the 512 floor is
        BISECTED, and for a >=512-char opaque value the cut lands inside the
        value: the committed prefix carries the `token=` anchor (pass 4 redacts
        it there), while the tail reaches `flush()` anchor-less and would
        stream raw. `_TOKEN_PARAM_PARTIAL_RE` recognises the trailing partial
        and escalates the cap, the same remedy the opaque Bearer case got.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_MAX, StreamRedactor

        value = "Xk9fQ2mP" * ((_STREAM_HOLDBACK_MAX + 400) // 8)  # opaque, no eyJ
        assert len(value) > _STREAM_HOLDBACK_MAX
        r = StreamRedactor()
        emitted = (
            r.feed("open http://localhost:7777?token=") + r.feed(value) + r.feed(" now\n")
        ) + r.flush()
        assert value not in emitted
        assert value[-_STREAM_HOLDBACK_MAX:] not in emitted  # the tail must not leak
        assert "token=[REDACTED: credential]" in emitted
        assert "[REDACTED: credential]" in emitted

    def test_terminal_token_param_punctuation_not_split(self) -> None:
        """A legal non-credential-class byte cannot split a token value."""
        from kiro_crew.security import StreamRedactor

        value = "abc!Zk8qWm3v"
        r = StreamRedactor()
        emitted = r.feed(f"open http://h.example/?token={value}") + r.flush()
        assert "Zk8qWm3v" not in emitted
        assert value not in emitted
        assert emitted == "open http://h.example/?token=[REDACTED: credential]"

    def test_token_param_punctuation_at_chunk_boundary_not_split(self) -> None:
        """A chunk boundary after punctuation cannot detach a token tail."""
        from kiro_crew.security import StreamRedactor

        value = "abc!Zk8qWm3v"
        r = StreamRedactor()
        emitted = r.feed("open http://h.example/?token=abc!")
        emitted += r.feed("Zk8qWm3v")
        emitted += r.flush()
        assert "Zk8qWm3v" not in emitted
        assert value not in emitted
        assert emitted == "open http://h.example/?token=[REDACTED: credential]"

    def test_token_param_punctuation_before_terminator_not_split(self) -> None:
        """A completed parameter spanning the commit point stays intact."""
        from kiro_crew.security import StreamRedactor

        r = StreamRedactor()
        emitted = r.feed("open http://h.example/?token=abc!Zk8qWm3v&next=1 done\n")
        emitted += r.flush()
        assert "Zk8qWm3v" not in emitted
        assert "token=[REDACTED: credential]" in emitted
        assert "&next=1 done" in emitted

    def test_token_param_terminator_at_chunk_boundary_not_split(self) -> None:
        """A trailing terminator cannot detach a token tail across feeds."""
        from kiro_crew.security import StreamRedactor

        r = StreamRedactor()
        emitted = r.feed("open http://h.example/?token=abc!Zk8qWm3v&")
        emitted += r.feed("next=1 done\n")
        emitted += r.flush()
        assert "Zk8qWm3v" not in emitted
        assert "token=[REDACTED: credential]" in emitted
        assert "&next=1 done" in emitted

    def test_weak_token_name_prefix_past_ceiling_preserves_data(self) -> None:
        """A bare token-name prefix is bounded lookahead, not a credential."""
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        text = "a" * (_STREAM_HOLDBACK_JWT_MAX + 200) + "?t"
        assert len(text) > 4200
        r = StreamRedactor()
        joined = r.feed(text) + r.flush()
        assert joined == text
        assert REDACTED_CREDENTIAL_TAG not in joined

    def test_complete_token_anchor_past_ceiling_still_fails_closed(self) -> None:
        """A token parameter with ``=`` keeps the existing strong-anchor drop."""
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        text = "a" * (_STREAM_HOLDBACK_JWT_MAX + 200) + "?token=" + "b" * 600
        r = StreamRedactor()
        assert r.feed(text) == REDACTED_CREDENTIAL_TAG
        assert r.flush() == ""

    def test_forced_floor_cut_cannot_bisect_complete_token_param(self) -> None:
        """The 512-byte floor is repaired when it bisects a token value."""
        from kiro_crew.security import _STREAM_HOLDBACK_MAX, StreamRedactor

        marker = "rawtokensuffix"
        value = "A" * 488 + marker + "B" * 6
        tail = " BEGIN PRIVATE KEY"
        text = "https://h.example?token=" + value + tail
        # The natural trailing run is only ``KEY`` (3 bytes); the partial-PEM
        # rule lowers the Phase-A cut to zero. The 550-byte buffer then forces a
        # 512-byte floor cut at byte 38, which is 14 bytes into the token value.
        assert len(text) == 550
        assert len(text) - _STREAM_HOLDBACK_MAX == len("https://h.example?token=") + 14
        r = StreamRedactor()
        pieces = [r.feed(text), r.flush()]
        assert all(marker not in piece for piece in pieces)
        assert "?token=[REDACTED: credential]" in "".join(pieces)

    @pytest.mark.parametrize("size", [1, 7, 23])
    @pytest.mark.parametrize("shape", ["token", "labelled", "quoted", "escaped", "xml"])
    def test_the_floor_keeps_a_whole_credential_in_a_long_run(self, shape, size) -> None:
        """A run with no blank past the 512-byte floor is cut at the floor; a credential
        inside it is kept whole there, with the quote or tag that closes it, so the stream
        writes the batch text. Each chunk size is shorter than the credential, so the floor
        lands inside it on some feed. A labelled value's label leaves in an earlier window;
        its unquoted value holds a dash, so it reads as a literal, not as a variable name."""
        token, value = github_classic(seed=85), synth(24, seed=5)
        dashed = f"{value[:12]}-{value[12:]}"
        secret, middle = {
            "token": (token, token + "."),
            "labelled": (dashed, f"x&password={dashed}&"),
            "quoted": (value, f'x&password="{value}"'),
            "escaped": (value, f'\\"password\\":\\"{value}\\"'),
            "xml": (value, f"<password>{value}</password>"),
        }[shape]
        text = "seg." * 104 + middle + "seg." * 175 + " end"
        batch = security.redact(text)
        assert secret not in batch
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
        assert "".join(self._run(chunks)) == batch

    @pytest.mark.parametrize("size", [None, 1, 7, 23], ids=["whole", "1", "7", "23"])
    @pytest.mark.parametrize("split", [False, True], ids=["plain", "zero-width"])
    def test_a_committed_window_reads_the_key_id_held_after_it(self, split, size) -> None:
        """In a run with no blank past the 512-byte floor, a standalone AWS secret is
        masked only because its key ID follows about 100 characters later. A window
        committed with the secret but not the key ID is read with the text still held
        after it, so the stream masks the secret as the batch text does, also when a
        zero-width space splits the key ID."""
        secret = aws_secret()
        key_id = "AKIA" + synth(16, string.ascii_uppercase + string.digits, seed=2)
        if split:
            key_id = key_id[:10] + "\u200b" + key_id[10:]
        text = "seg." * 104 + secret + "." + "seg." * 25 + key_id + "." + "seg." * 91
        batch = security.redact(text)
        assert secret not in batch
        chunks = [text] if size is None else [text[i : i + size] for i in range(0, len(text), size)]
        streamed = "".join(self._run(chunks))
        assert streamed == batch
        assert secret[:12] not in streamed and secret[-12:] not in streamed

    @pytest.mark.parametrize("shape", ["escaped", "xml"])
    def test_a_hold_that_ends_inside_a_closer_keeps_the_value(self, shape) -> None:
        """In a run with no blank the detectors hold a fixed tail; when that hold ends one
        character into the closer after a value, the stream holds the value, so it writes
        the batch text."""
        value = synth(24, seed=5)
        middle = {
            "escaped": f'\\"password\\":\\"{value}\\"',
            "xml": f"<password>{value}</password>",
        }[shape]
        text = "seg." * 200 + middle + "seg." * 30 + " end"
        cut = text.index(value) + len(value) + 1 + TAIL
        assert "".join(self._run([text[:cut], text[cut:]])) == security.redact(text)

    def test_forced_cut_inside_weak_anchor_clamps_before_question_mark(self, monkeypatch) -> None:
        """A forced cut retains a bounded incomplete token-name anchor."""
        monkeypatch.setattr(security, "_STREAM_HOLDBACK_MAX", 4)
        r = security.StreamRedactor()
        # ``?to%6`` is a five-byte weak anchor. A four-byte cap proposes a cut
        # one byte into it; the repair must clamp back before ``?``.
        emitted = r.feed("safe ?to%6")
        assert emitted == "safe "
        assert r._buf == "?to%6"

        # Stays visible, known gap: the table reads a ``token`` parameter in a URL only.
        joined = emitted + r.feed("ben=weak-secret-value") + r.flush()
        assert joined == "safe ?to%6ben=weak-secret-value"

    def test_credential_anchored_tail_past_ceiling_fails_closed(self) -> None:
        """A credential-anchored tail past the 4096 ceiling fails closed.

        A JWT/JWE/Bearer tail exceeding
        `_STREAM_HOLDBACK_JWT_MAX` must NOT be bisected (which would emit the
        token's head raw). feed() redacts+emits the safe prefix, appends the tag,
        and DROPS the oversized tail.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        jwt = _jose_header(_STREAM_HOLDBACK_JWT_MAX + 500) + ".eyJz.SflK"
        r = StreamRedactor()
        emitted = r.feed("prefix ") + r.feed(jwt)
        emitted += r.flush()
        assert jwt not in emitted
        assert "eyJ" not in emitted  # oversized head dropped, not streamed raw
        assert "[REDACTED: credential]" in emitted
        assert emitted.startswith("prefix ")

    @staticmethod
    def _assert_oversized_continuation_is_hidden(head: str) -> None:
        from kiro_crew.security import REDACTED_CREDENTIAL_TAG, StreamRedactor

        continuation = "tail_u7-Qp9_" * 24
        redactor = StreamRedactor()
        pieces = [
            redactor.feed(head),
            redactor.feed(continuation + " done"),
            redactor.flush(),
        ]
        joined = "".join(pieces)
        assert all(
            continuation[start : start + 32] not in joined
            for start in range(len(continuation) - 31)
        )
        assert joined.count(REDACTED_CREDENTIAL_TAG) == 1
        assert joined.endswith(" done")

    def test_oversized_jwt_continuation_is_discarded(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX

        self._assert_oversized_continuation_is_hidden(
            "eyJ" + "A" * (_STREAM_HOLDBACK_JWT_MAX + 500)
        )

    def test_oversized_token_param_continuation_is_discarded(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX

        self._assert_oversized_continuation_is_hidden(
            "?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500)
        )

    def test_oversized_bearer_continuation_is_discarded(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX

        self._assert_oversized_continuation_is_hidden(
            "Authorization: Bearer " + "B" * (_STREAM_HOLDBACK_JWT_MAX + 500)
        )

    def test_jwt_discard_preserves_non_jwt_continuation(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        jwt = _jose_header(_STREAM_HOLDBACK_JWT_MAX + 500) + ".eyJz.SflK"
        assert redactor.feed(jwt) == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        assert redactor.feed("!Important") + redactor.flush() == "!Important"

    def test_bearer_discard_preserves_non_bearer_continuation(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        bearer = "Authorization: Bearer " + "B" * (_STREAM_HOLDBACK_JWT_MAX + 500)
        assert redactor.feed(bearer) == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        assert redactor.feed("!Important") + redactor.flush() == "!Important"

    def test_token_param_discard_keeps_own_class_until_terminator(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        token_param = "?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500)
        assert redactor.feed(token_param) == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        assert redactor.feed("!SecretTail done") + redactor.flush() == " done"

    def test_jwt_discard_keeps_base64url_continuation_until_terminator(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        jwt = _jose_header(_STREAM_HOLDBACK_JWT_MAX + 500) + ".eyJz.SflK"
        assert redactor.feed(jwt) == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        assert redactor.feed("More.JWT_- done") + redactor.flush() == " done"

    def test_flush_while_discarding_emits_no_continuation(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        redactor = StreamRedactor()
        redactor.feed("?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500))
        assert redactor._discarding
        assert redactor.flush() == ""
        assert not redactor._discarding

    def test_reset_clears_discard_state(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        redactor = StreamRedactor()
        redactor.feed("?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500))
        assert redactor._discarding
        redactor.reset()
        assert not redactor._discarding
        assert redactor.feed("visible ") + redactor.flush() == "visible "

    def test_complete_over_ceiling_value_with_in_buffer_terminator_commits(self) -> None:
        from kiro_crew.security import StreamRedactor

        redactor = StreamRedactor()
        first = redactor.feed("https://h.example?token=" + "T" * 5000 + " done")
        assert first == "https://h.example?token=[REDACTED: credential] "
        assert not redactor._discarding
        assert redactor.flush() == "done"

    def test_discard_stops_at_the_next_query_parameter(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        first = redactor.feed("?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500))
        assert first == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        remainder = redactor.feed("TTTT&next=visible done") + redactor.flush()
        assert remainder == "&next=visible done"
        assert "TTTT" not in remainder

    def test_discard_stops_at_a_fragment(self) -> None:
        from kiro_crew.security import (
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        first = redactor.feed("?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500))
        assert first == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        remainder = redactor.feed("TTTT#anchor visible") + redactor.flush()
        assert remainder == "#anchor visible"
        assert "TTTT" not in remainder

    def test_drop_preserves_suffix_when_the_value_ended_inside_the_buffer(self) -> None:
        """Only the token value goes, never its benign suffix, and no drop is armed.

        The whole feed is judged at once, so the output is the batch redactor's.
        """
        from kiro_crew.security import StreamRedactor

        value = "A" * 5000 + "!" + "B" * 100
        redactor = StreamRedactor()
        first = redactor.feed(f"https://h.example?token={value}&next=visible")
        assert "A" * 32 not in first
        assert not redactor._discarding
        out = first + redactor.flush()
        assert out == "https://h.example?token=[REDACTED: credential]&next=visible"
        assert out == security.redact(f"https://h.example?token={value}&next=visible")

    def test_drop_arms_when_the_same_value_reaches_the_buffer_end(self) -> None:
        """The same oversized value remains sticky when its continuation is unknown."""
        from kiro_crew.security import REDACTED_CREDENTIAL_TAG, StreamRedactor

        value = "A" * 5000 + "!" + "B" * 100
        redactor = StreamRedactor()
        first = redactor.feed(f"?token={value}")
        assert first == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding
        assert redactor.feed("&next=visible") + redactor.flush() == "&next=visible"
        assert not redactor._discarding

    @staticmethod
    def _over_ceiling_crossing_with_weak_tail() -> str:
        """A complete over-ceiling ``?token=`` value followed by a WEAK ``&tok`` tail.

        The ``;`` is outside ``_CRED_CLASS`` but inside the token value class,
        so Phase A's natural cut lands INSIDE the value: the complete match
        crosses the cut (STRONG), the buffer exceeds the 4096 ceiling with the
        cut at zero, and the only thing at the buffer end is a bare name prefix
        with no ``=`` (WEAK). Nothing STRONG reaches the buffer end.
        """
        from kiro_crew import security

        value = "A" * 2000 + ";" + "A" * (security._STREAM_HOLDBACK_JWT_MAX - 1500)
        text = f"https://h.example?token={value}&tok"
        assert ";" not in security._CRED_CLASS
        assert all(char in security._CRED_CLASS for char in "A&tok")
        assert len(text) > security._STREAM_HOLDBACK_JWT_MAX
        return text

    def test_weak_tail_on_over_ceiling_crossing_does_not_crash(self) -> None:
        """A WEAK ``&tok`` tail past an over-ceiling crossing must not raise.

        The drop covers the completed value only; the WEAK prefix is HELD (the
        existing holdback), and its completion follows the weak-completion rules.
        """
        from kiro_crew.security import StreamRedactor

        redactor = StreamRedactor()
        first = redactor.feed(self._over_ceiling_crossing_with_weak_tail())
        assert "A" * 32 not in first
        assert redactor._buf.endswith("&tok")
        joined = first + redactor.feed("en=secret&x=1") + redactor.flush()
        assert "secret" not in joined
        assert (
            joined
            == "https://h.example?token=[REDACTED: credential]&token=[REDACTED: credential]&x=1"
        )

    def test_weak_tail_never_arms_the_sticky_discard(self) -> None:
        """WEAK evidence holds bytes but never arms a drop or names a discard kind."""
        from kiro_crew.security import StreamRedactor

        redactor = StreamRedactor()
        first = redactor.feed(self._over_ceiling_crossing_with_weak_tail())
        assert "A" * 32 not in first
        assert not redactor._discarding
        assert redactor._discard_kind is None
        # Breaking the prefix releases it verbatim: nothing was dropped off it.
        rest = redactor.feed(" visible") + redactor.flush()
        assert first + rest == "https://h.example?token=[REDACTED: credential]&tok visible"

    def test_drop_ending_at_terminator_does_not_suppress_next_chunk(self) -> None:
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        redactor = StreamRedactor()
        first = redactor.feed(
            "https://h.example?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500) + " "
        )
        assert first == "https://h.example?token=[REDACTED: credential] "
        assert redactor._buf == ""
        assert not redactor._discarding
        assert first + redactor.feed("next ") + redactor.flush() == (
            "https://h.example?token=[REDACTED: credential] next "
        )

    def test_post_bound_continuation_never_resumes_raw(self) -> None:
        """Crossing the 1 MiB discard bound must not turn fail-closed into fail-open.

        With no terminator in sight, the credential's continuation past the
        bound is STILL the credential. It must never re-enter Phase A as an
        anchorless run (where the 512 floor would bisect it and stream it raw):
        every byte after the bound stays dropped, in ``feed()`` and ``flush()``.
        """
        from kiro_crew.security import (
            _STREAM_DISCARD_MAX,
            _STREAM_HOLDBACK_JWT_MAX,
            REDACTED_CREDENTIAL_TAG,
            StreamRedactor,
        )

        redactor = StreamRedactor()
        armed = redactor.feed("?token=" + "T" * (_STREAM_HOLDBACK_JWT_MAX + 500))
        assert armed == REDACTED_CREDENTIAL_TAG
        assert redactor._discarding

        chunk = "Q" * (64 * 1024)
        pieces: list[str] = []
        fed = 0
        while fed <= _STREAM_DISCARD_MAX:  # cross the real production bound
            pieces.append(redactor.feed(chunk))
            fed += len(chunk)

        post_bound = "post_bound_leak_" + "Z" * 40
        pieces.append(redactor.feed(post_bound))
        pieces.append(redactor.flush())
        joined = "".join(pieces)
        assert "post_bound_leak" not in joined
        assert "Q" * 32 not in joined
        # Nothing but the tag itself ever leaves the discard.
        assert joined.replace(REDACTED_CREDENTIAL_TAG, "") == ""

    def test_hard_bound_retags_and_keeps_discarding_until_a_terminator(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The bound caps the bytes dropped BETWEEN tags; only a terminator exits.

        Reaching the bound re-emits the tag once per bound-worth of silent
        continuation (so a reader sees the drop is ongoing and the counter stays
        O(1)) and keeps discarding; there is no permanent wedge because the next
        terminator byte still exits the discard and releases the trailing text.
        """
        from kiro_crew import security

        monkeypatch.setattr(security, "_STREAM_DISCARD_MAX", 64)
        tag = security.REDACTED_CREDENTIAL_TAG
        redactor = security.StreamRedactor()
        assert redactor.feed("?token=" + "T" * (security._STREAM_HOLDBACK_JWT_MAX + 500)) == tag
        assert redactor._discarding

        # Under the bound: silent.
        assert redactor.feed("C" * 63) == ""
        assert redactor._discarding
        # The byte that reaches the bound: one tag, counter reset, still discarding.
        assert redactor.feed("C") == tag
        assert redactor._discarding
        assert redactor._discarded == 0
        # A second bound-worth of continuation re-tags exactly once more.
        assert redactor.feed("C" * 64) == tag
        assert redactor._discarding
        assert redactor.feed("C" * 63) == ""
        # A terminator exits the discard -- even when the same chunk crosses the
        # bound -- and the trailing text is emitted with no extra tag.
        assert redactor.feed("CC&next=1 trailing") + redactor.flush() == "&next=1 trailing"
        assert not redactor._discarding

    def test_plain_cred_run_past_ceiling_still_committed(self) -> None:
        """A plain cred-class run with NO credential anchor is not dropped.

        No-data-loss guard: the fail-closed drop
        fires ONLY for a credential-anchored tail. A benign long alphanumeric run
        past the ceiling is still committed verbatim (bisected, no data loss),
        keeping the DoS bound intact without corrupting non-secret output.
        """
        from kiro_crew.security import _STREAM_HOLDBACK_JWT_MAX, StreamRedactor

        blob = "a" * (_STREAM_HOLDBACK_JWT_MAX + 600)  # no eyJ / Bearer anchor
        r = StreamRedactor()
        emitted = r.feed(blob) + r.flush()
        assert emitted == blob  # committed in full, nothing dropped

    @pytest.mark.parametrize(
        "text",
        [
            'see password="Zq8vLm2 Kd9pRt4" ok',
            "密码 password = 'Zq8vLm2 Kd9pRt4'",
            'see password="Zq8v密Lm2 Kd9p" ok',
        ],
    )
    def test_a_quoted_value_whose_label_already_streamed_is_still_redacted(self, text: str) -> None:
        """A space inside a quoted value lets the label stream on its own, so
        the value's open unit starts in text already sent. It still holds the
        rest, and every split equals the whole-text redaction."""
        from kiro_crew.security import StreamRedactor, redact

        whole = redact(text)
        assert "Kd9p" not in whole
        n = len(text)
        for a in range(1, n):
            for b in range(a, n):
                bounds = sorted({0, a, b, n})
                r = StreamRedactor()
                pieces = zip(bounds, bounds[1:], strict=False)
                out = "".join(r.feed(text[x:y]) for x, y in pieces) + r.flush()
                assert out == whole, (a, b, out)

    def test_unspaced_cjk_prose_streams_as_it_arrives(self) -> None:
        """Chinese prose has no blanks, so a hold that only ends at a blank kept a
        whole reply off the live chat until the turn's next space or its end. A
        word also ends at a non-ASCII character, so each chunk goes out at once."""
        from kiro_crew.security import StreamRedactor

        text = "是的，要配。我刚看了仓库，现在的情况是这样的，需要改两处地方才能用。"
        r = StreamRedactor()
        for i in range(0, len(text), 3):
            chunk = text[i : i + 3]
            assert r.feed(chunk) == chunk
        assert r.flush() == ""

    @pytest.mark.parametrize("size", [1, 2, 3, 5, 7])
    def test_a_credential_glued_to_cjk_is_still_redacted(self, size: int) -> None:
        """The word that ends at a CJK character is still held whole, so a token
        written right after one is redacted as the whole text redacts it."""
        from kiro_crew.security import StreamRedactor, redact

        text = f"令牌是{_TOKEN}，请收好。密钥：{_TOKEN}也在这里"
        r = StreamRedactor()
        out = "".join(r.feed(text[i : i + size]) for i in range(0, len(text), size)) + r.flush()
        assert _TOKEN not in out
        assert out == redact(text)

    def test_a_label_letter_folded_onto_ascii_stays_inside_the_word(self) -> None:
        """``ſ`` reads as ``s`` in a label match, so a chunk cut right after it
        must not commit the half label: the value after it is still redacted."""
        from kiro_crew.security import StreamRedactor, redact

        text = 'paſsword="Zq8vLm2 Kd9pRt4wXy" ok'
        cuts = [text.index("ſ") + 1, text.index(" Kd") + 1, text.rindex('"') + 1]
        bounds = [0, *cuts, len(text)]
        r = StreamRedactor()
        out = (
            "".join(r.feed(text[a:b]) for a, b in zip(bounds, bounds[1:], strict=False)) + r.flush()
        )
        assert "Zq8vLm2" not in out and "Kd9pRt4wXy" not in out
        assert out == redact(text)

    def test_word_start_agrees_with_a_walk_back_one_character_at_a_time(self) -> None:
        """The windowed search finds the same word start as checking each character
        with ``ends_word``, across blanks of every kind, CJK, a folded letter, and
        runs longer than the first window."""
        from kiro_crew.security.redaction_structured.compat import ends_word, word_start

        def walk(buf: str, pos: int) -> int:
            while pos > 0 and not ends_word(buf[pos - 1]):
                pos -= 1
            return pos

        buf = "a" * 200 + "\x1c" + "ſ" * 70 + "b\tc\x0bd密e\u3000f" + "\u212a" * 130 + "g\x85h"
        for pos in range(len(buf) + 1):
            assert word_start(buf, pos) == walk(buf, pos), pos

    def test_a_value_ending_in_cjk_keeps_its_closing_quote_in_the_window(self) -> None:
        """A word ends after the value's last CJK character, right before its
        closing quote. The match is held until that quote goes out with it, so
        every split still equals the whole-text redaction."""
        from kiro_crew.security import StreamRedactor, redact

        text = ' password="Zq8vLm2Kd9pRt4密" ok'
        whole = redact(text)
        assert "Zq8v" not in whole
        n = len(text)
        for at_boundary in (False, True):
            for a in range(1, n):
                for b in range(a, n):
                    bounds = sorted({0, a, b, n})
                    r = StreamRedactor()
                    out = ""
                    for x, y in zip(bounds, bounds[1:], strict=False):
                        out += r.feed(text[x:y])
                        if at_boundary:
                            out += r.release_at_boundary()
                    out += r.flush()
                    assert out == whole, (at_boundary, a, b, out)

    def test_a_value_ending_in_cjk_is_held_at_a_display_boundary(self) -> None:
        """A tool call or prompt right after such a value releases the held tail
        without the closing quote unless the span hold covers it too."""
        from kiro_crew.security import StreamRedactor, redact

        text = 'Here is the config: password="Zq8vLm2Kd9pRt4密"'
        r = StreamRedactor()
        out = r.feed(text) + r.release_at_boundary() + r.flush()
        assert "Zq8v" not in out
        assert out == redact(text)

    def test_a_value_whose_label_already_went_out_is_held_at_a_display_boundary(
        self,
    ) -> None:
        """The label streams in one chunk and the quoted value in the next, then
        a boundary comes. The span check reads the value after the label that
        already went out, so the value is still held and redacted."""
        from kiro_crew.security import StreamRedactor, redact

        text = " 密码 password = 'Zq8vLm2Kd9pRt4密'"
        r = StreamRedactor()
        out = ""
        for piece in (text[:10], text[10:]):
            out += r.feed(piece) + r.release_at_boundary()
        out += r.flush()
        assert "Zq8v" not in out
        assert out == redact(text)

    def test_a_ligature_inside_a_word_is_not_a_word_end(self) -> None:
        """``ﬁ`` folds onto ``fi``, so a cut right after it would commit the
        start of a GitHub-token-shaped word; it stays inside the word."""
        from kiro_crew.security.redaction_structured import compat

        assert not compat.ends_word("\ufb01")
        assert compat.ends_word("密")
        assert compat.word_start("ab \ufb01cd", 6) == 3
        assert compat.word_start("ab密cd", 5) == 3

    def test_an_invisible_character_inside_a_word_is_not_a_word_end(self) -> None:
        """A zero-width space renders as nothing and the credential plan reads a
        token through it, so a cut right after it would commit the token's start."""
        from kiro_crew.security.redaction_structured import compat

        for c in ("\u200b", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u180e"):
            assert not compat.ends_word(c)
        assert compat.word_start("ab ghp_\u200bxy", 10) == 3


class TestScanMemoryImportGuard:
    """scan_memory()'s optional vector_memory import must degrade gracefully on
    ANY import-time failure — not only ImportError. A C-extension can raise
    OSError (or another Exception) at import; the old ``except ImportError``
    let that crash the caller instead of skipping the scan."""

    def test_non_importerror_degrades_to_empty(self, monkeypatch) -> None:
        import builtins

        from kiro_crew.security import scan_memory

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == "kiro_crew.vector_memory" or name.endswith(".vector_memory"):
                raise OSError("simulated C-extension load failure")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        # Must return cleanly (empty findings), not raise.
        assert scan_memory() == []
