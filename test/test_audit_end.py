"""The gateway notices that the newest entries of the security log are gone (``audit_end``).

``gateway`` is the log with the gateway's memory of its end attached, and ``_other`` a second
instance, which stands for another process that appends to the same files. Every benign way
the log changes must stay quiet: a crash, a rotation, retention, an upgrade, a rewrite.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sel_helpers import _make_event, reset_singleton  # noqa: F401 -- the autouse fixture

import kiro_crew.sel as sel_mod
from kiro_crew import (
    audit_end,
    cli_commands,
    cli_parser_admin,
    sandbox_leaves,
    sandbox_precreate,
)
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.notifications import audit_end_note
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.sel import SecurityEventLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


def _instance(base: Path) -> SecurityEventLog:
    SecurityEventLog._instance = None
    return SecurityEventLog(base_dir=base, sync=True)


def _start_gateway(base: Path) -> SecurityEventLog:
    """What a gateway start does: a new process, the record read, one look."""
    log = _instance(base)
    log._end = audit_end.EndWatch(log)
    log._end.look()
    return log


def _write(log: SecurityEventLog, count: int = 1, *, age_days: float = 0) -> None:
    when = datetime.now(tz=timezone.utc) - timedelta(days=age_days)
    for i in range(count):
        log.log(_make_event(event_id=f"e{i}", timestamp=when.isoformat()))


def _cut(base: Path, count: int) -> None:
    path = base / "security_events.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:-count]))


def _record(base: Path) -> Path:
    return base / "crew-log" / "audit-end" / "end.json"


@pytest.fixture
def gateway(tmp_path) -> SecurityEventLog:
    log = _start_gateway(tmp_path)
    _write(log, 6)
    log._end.look()
    return log


def _other(log: SecurityEventLog) -> SecurityEventLog:
    other = _instance(log._dir)
    SecurityEventLog._instance = log
    return other


class TestACutEnd:
    def test_the_check_reports_it_and_claims_no_cause(self, gateway):
        _cut(gateway._dir, 3)
        result = gateway.verify_integrity(detailed=True)
        assert (result.status, result.end_missing) == ("unverifiable", True)
        assert (result.total, result.valid) == (3, 3)
        assert "tamper" not in result.reason and "compromised" not in result.reason

    def test_another_process_reports_it_from_the_record(self, gateway):
        _cut(gateway._dir, 3)
        assert _other(gateway).verify_integrity(detailed=True).end_missing

    def test_an_append_after_the_cut_does_not_hide_it(self, gateway):
        _write(gateway, 2)  # known only from memory: no look since
        _cut(gateway._dir, 1)
        _write(gateway, 4)
        assert gateway.verify_integrity(detailed=True).end_missing

    def test_an_entry_another_process_wrote_counts_once_it_was_seen(self, gateway):
        _write(_other(gateway))
        gateway._end.look()
        _cut(gateway._dir, 1)
        assert gateway.verify_integrity(detailed=True).end_missing

    def test_it_is_found_at_the_next_start(self, gateway):
        _cut(gateway._dir, 3)
        again = _start_gateway(gateway._dir)
        assert again._end.missing is not None

    def test_it_stays_reported_after_later_entries_and_a_restart(self, gateway):
        _cut(gateway._dir, 3)
        gateway._end.look()
        _write(gateway, 3)
        gateway._end.look()
        assert _start_gateway(gateway._dir).verify_integrity(detailed=True).end_missing

    def test_a_log_that_is_gone_whole_is_reported(self, gateway):
        (gateway._dir / "security_events.jsonl").unlink()
        assert gateway.verify_integrity(detailed=True).end_missing

    def test_a_back_dated_entry_does_not_hide_the_loss_of_the_others(self, gateway):
        """The entry before it stays the end that the gateway knows."""
        _write(_other(gateway), age_days=400)
        gateway._end.look()
        _cut(gateway._dir, 3)
        assert gateway.verify_integrity(detailed=True).end_missing

    @pytest.mark.parametrize("running", [True, False])
    def test_made_up_segments_do_not_pass_for_retention(self, gateway, monkeypatch, running):
        """The number of closed segments says nothing of an entry that is gone."""
        segments = gateway._dir / "security_events.d"
        segments.mkdir(exist_ok=True)
        _cut(gateway._dir, 3)
        if running:
            with monkeypatch.context() as patch:
                patch.setattr(audit_end, "_SEGMENT_SCAN_CAP", -1)
                gateway._end.look()
            assert gateway._end.missing is None
        for i in range(8):
            (segments / f"security_events-{i + 50:06d}-20270102T000000Z.jsonl").write_text("")
        log = gateway if running else _other(gateway)
        assert log.verify_integrity(detailed=True).end_missing

    @pytest.mark.parametrize(("seen_days", "told"), [(0, True), (364.5, False)])
    def test_the_age_that_excuses_a_loss_is_the_gateways_own(self, gateway, seen_days, told):
        """The sweep takes a log a year old; the same dates with a fresh record are a loss."""
        gateway._path.unlink()
        log = _other(gateway)
        _write(log, 3, age_days=365.5)
        line = gateway._path.read_bytes().splitlines()[-1]
        entry = {
            "hash": json.loads(line)["entry_hash"],
            "time": json.loads(line)["timestamp"],
            "digest": audit_end._digest(line),
            "seen": time.time() - seen_days * 86400,
        }
        _record(gateway._dir).write_text(
            json.dumps({"entry": entry, "missing": None, "doubts": []})
        )
        again = _start_gateway(gateway._dir)
        assert again._end.missing is None
        assert again.prune() == 3
        again._end.look()
        assert (again._end.missing is not None) is told

    def test_an_old_entry_is_not_taken_as_the_end(self, gateway):
        saved = _record(gateway._dir).read_bytes()
        _write(gateway, 2, age_days=400)
        _write(_other(gateway), 2, age_days=400)
        gateway._end.look()
        assert json.loads(_record(gateway._dir).read_text())["entry"] == json.loads(saved)["entry"]

    def test_a_restart_keeps_looking_for_what_was_not_found_yet(self, gateway, monkeypatch):
        """Entries written while a search cannot finish, and gone before the next start."""
        segments = gateway._dir / "security_events.d"
        segments.mkdir(exist_ok=True)
        replace_with_retry(
            gateway._path, segments / "security_events-000001-20270102T000000Z.jsonl"
        )
        with monkeypatch.context() as patch:
            patch.setattr(audit_end, "_SEGMENT_SCAN_CAP", -1)
            _write(gateway, 2)
            gateway._end.look()
            _cut(gateway._dir, 1)
            gateway._end.look()
            assert gateway._end.missing is None and not gateway._end.sure
        assert _other(gateway).verify_integrity(detailed=True).end_missing
        assert _start_gateway(gateway._dir)._end.missing is not None

    def test_a_check_that_cannot_finish_says_so(self, gateway, monkeypatch):
        _cut(gateway._dir, 1)
        monkeypatch.setattr(audit_end, "_SEARCH_BYTES", 1)
        gateway._end.look()
        assert audit_end.notice() == audit_end.UNSURE
        assert gateway.verify_integrity(detailed=True).end_unsure

    def test_more_open_searches_than_it_keeps_are_told_as_a_loss(self, gateway, monkeypatch):
        """None is let go in silence: the next start could not know of it."""
        monkeypatch.setattr(audit_end, "_MAX_DOUBTS", 1)
        segments = gateway._dir / "security_events.d"
        segments.mkdir(exist_ok=True)
        replace_with_retry(
            gateway._path, segments / "security_events-000001-20270102T000000Z.jsonl"
        )
        with monkeypatch.context() as patch:
            patch.setattr(audit_end, "_SEARCH_BYTES", 1)
            _write(gateway, 2)
            gateway._end.look()  # the entry in the closed segment is still looked for
            _cut(gateway._dir, 1)
            gateway._end.look()
        assert _start_gateway(gateway._dir)._end.missing is not None

    def test_it_is_remembered_while_there_is_no_live_log(self, gateway):
        """A start that finds the live log closed and no new one keeps what it knew."""
        segments = gateway._dir / "security_events.d"
        segments.mkdir(exist_ok=True)
        closed = segments / "security_events-000001-20270102T000000Z.jsonl"
        replace_with_retry(gateway._path, closed)
        again = _start_gateway(gateway._dir)
        assert again._end.missing is None
        assert json.loads(_record(gateway._dir).read_text())["doubts"]
        closed.unlink()
        again._end.look()
        assert again._end.missing is not None

    def test_a_log_made_write_only_still_takes_events_and_hides_nothing(self, gateway, monkeypatch):
        _cut(gateway._dir, 1)
        real = os.open

        def no_reading(path, flags, *args, **kwargs):
            if path == gateway._path and flags & os.O_RDWR:
                raise PermissionError(13, "Permission denied")
            return real(path, flags, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "open", no_reading)
            gateway.log(_make_event(), critical=True)
        assert len(gateway._path.read_bytes().splitlines()) == 6
        gateway._end.look()
        assert gateway._end.missing is not None


class TestNoFalseAlarm:
    def _quiet(self, log: SecurityEventLog) -> None:
        result = log.verify_integrity(detailed=True)
        assert (result.status, result.reason) == ("intact", "")
        again = _start_gateway(log._dir)
        assert again._end.missing is None

    def test_a_crash_before_the_record_was_written(self, gateway):
        _write(gateway, 3)
        self._quiet(gateway)

    def test_the_log_reaches_the_disk_before_the_record(self, gateway, monkeypatch):
        order = []
        real_fsync, real_write = os.fsync, audit_end.atomic_write
        monkeypatch.setattr(
            audit_end.os, "fsync", lambda fd: (order.append("log"), real_fsync(fd))[1]
        )
        monkeypatch.setattr(
            audit_end, "atomic_write", lambda *a, **k: (order.append("record"), real_write(*a, **k))
        )
        _write(gateway)
        gateway._end.look()
        assert order[0] == "log" and "record" in order

    def test_a_new_install_has_an_empty_log(self, tmp_path):
        assert _start_gateway(tmp_path).verify_integrity(detailed=True).status == "empty"

    def test_an_upgrade_from_a_log_with_no_record(self, tmp_path):
        _write(_instance(tmp_path), 4)
        log = _start_gateway(tmp_path)
        self._quiet(log)
        assert _record(tmp_path).exists()

    def test_rotations_by_this_and_by_another_process(self, gateway, monkeypatch):
        monkeypatch.setattr(sel_mod, "_SEGMENT_MAX_BYTES", 4096)
        for log in (gateway, _other(gateway), gateway):
            _write(log, 8)
        assert list((gateway._dir / "security_events.d").glob("*.jsonl"))
        self._quiet(gateway)

    def test_rotations_while_the_gateway_was_off(self, gateway, monkeypatch):
        monkeypatch.setattr(sel_mod, "_SEGMENT_MAX_BYTES", 4096)
        _write(_other(gateway), 20)
        assert list((gateway._dir / "security_events.d").glob("*.jsonl"))
        assert _start_gateway(gateway._dir)._end.missing is None

    def test_the_age_sweep_takes_the_last_entry(self, tmp_path):
        log = _start_gateway(tmp_path)
        _write(log, 3, age_days=400)
        log._end.look()
        assert log.prune() > 0
        self._quiet(log)

    def test_the_sweep_rewrites_a_log_with_a_torn_line(self, gateway):
        whole = gateway._path.read_bytes()
        gateway._path.write_bytes(b'{"torn\n' + whole)
        gateway._end.look()
        gateway.prune()
        assert gateway._path.read_bytes() == whole
        self._quiet(gateway)

    def test_a_second_gateway_that_saved_an_older_end(self, gateway):
        older = _record(gateway._dir).read_bytes()
        _write(gateway, 3)
        gateway._end.look()
        _record(gateway._dir).write_bytes(older)
        self._quiet(gateway)

    @pytest.mark.parametrize(
        "text", ["", "[]", "{", "{}", '{"entry": {}, "missing": null, "doubts": []}']
    )
    def test_a_damaged_record_is_kept_aside_and_is_no_loss(self, gateway, text):
        _record(gateway._dir).write_text(text)
        assert _other(gateway).verify_integrity(detailed=True).status == "unverifiable"
        self._quiet(_start_gateway(gateway._dir))
        (kept,) = _record(gateway._dir).parent.glob("end.json.damaged-*")
        assert kept.read_text() == text

    def test_a_new_signing_key_is_no_loss(self, gateway):
        (gateway._dir / "trust" / "sel_hmac.key").write_bytes(b"k" * 32)
        again = _start_gateway(gateway._dir)
        assert again._end.missing is None and again._end.sure

    def test_a_log_that_cannot_be_read_now_is_no_loss(self, gateway, monkeypatch):
        _cut(gateway._dir, 1)
        real = gateway._reader_handle
        monkeypatch.setattr(gateway, "_reader_handle", lambda *a, **k: None, raising=False)
        gateway._end.look()
        assert gateway._end.missing is None
        with pytest.raises(OSError):
            audit_end.missing_entry(gateway)  # no clean answer without a full read
        gateway._end.sure = True
        with monkeypatch.context() as patch:
            patch.setattr(gateway._end, "_identity", lambda: 1 / 0)
            with pytest.raises(OSError):
                audit_end.missing_entry(gateway)
        monkeypatch.setattr(gateway, "_reader_handle", real, raising=False)
        gateway._end.look()
        assert gateway._end.missing is not None  # kept in mind until it could be read

    @pytest.mark.parametrize("limit", ["_SEGMENT_SCAN_CAP", "_SEARCH_BYTES"])
    def test_a_search_that_hits_its_limit_answers_nothing(self, gateway, monkeypatch, limit):
        segments = gateway._dir / "security_events.d"
        segments.mkdir(exist_ok=True)
        for i in range(3):
            (segments / f"other-{i}").write_text("")
        _cut(gateway._dir, 1)
        with monkeypatch.context() as patch:
            patch.setattr(audit_end, limit, 2)
            assert gateway.verify_integrity(detailed=True).status == "unverifiable"
            assert gateway._end.missing is None
        gateway._end.look()
        assert gateway._end.missing is not None

    def test_a_line_made_to_break_the_search_does_not_hide_a_loss(self, gateway):
        _cut(gateway._dir, 1)
        last = gateway._last_hash
        with open(gateway._path, "ab") as out:
            out.write(json.dumps({"entry_hash": "é", "note": last}, ensure_ascii=False).encode())
            out.write(b"\n" + b"[" * 100_000 + last.encode() + b"\n")
        gateway._end.look()
        assert gateway._end.missing is not None


class TestTheAnswer:
    def _verify(self, accept: bool = False) -> None:
        root = argparse.ArgumentParser()
        cli_parser_admin.register_security_parser(root.add_subparsers())
        argv = ["security", "verify", *(["--accept-end"] if accept else [])]
        cli_commands._security(root.parse_args(argv))

    def test_putting_back_an_old_log_is_told_once_and_can_be_confirmed(
        self, tmp_path, monkeypatch, capsys
    ):
        log = _start_gateway(tmp_path)
        _write(log, 3)
        old = tmp_path / "old-copy"
        shutil.copy(log._path, old)
        _write(log, 3)
        log._end.look()
        shutil.copy(old, log._path)
        log._end.look()
        assert log._end.missing is not None

        monkeypatch.setattr(cli_commands, "sel", lambda: _other(log))
        with pytest.raises(SystemExit) as refused:
            self._verify()
        assert refused.value.code == 1
        assert "--accept-end" in capsys.readouterr().out
        self._verify(accept=True)
        self._verify()  # quiet at once, before the gateway has looked
        assert "intact" in capsys.readouterr().out

        log._end.look()
        assert log._end.missing is None
        assert log._path.read_text().count("sel.end.confirm") == 1
        assert _start_gateway(tmp_path)._end.missing is None

    def test_a_log_filled_while_no_gateway_ran_is_told_once(self, gateway, monkeypatch):
        """The known cost: clean-up by count gives one notice, which a person clears for good."""
        with monkeypatch.context() as patch:
            patch.setattr(sel_mod, "_SEGMENT_MAX_BYTES", 1024)
            _write(_other(gateway), 60)
        again = _start_gateway(gateway._dir)
        assert again._end.missing is not None
        assert "cleaned up" in audit_end.describe(again._end.missing)
        assert audit_end.confirm(_other(again))
        again._end.look()
        _write(again, 2)
        again._end.look()
        assert again._end.missing is None
        assert _start_gateway(gateway._dir)._end.missing is None

    def test_it_can_be_confirmed_while_no_gateway_runs(self, gateway):
        _cut(gateway._dir, 2)
        assert audit_end.confirm(_other(gateway))
        again = _start_gateway(gateway._dir)
        assert again._end.missing is None
        again._end.look()
        assert _start_gateway(gateway._dir)._end.missing is None

    def test_an_answer_does_not_cover_a_later_loss(self, gateway):
        _cut(gateway._dir, 1)
        gateway._end.look()
        assert audit_end.confirm(_other(gateway))
        _write(gateway, 2)
        _cut(gateway._dir, 1)
        gateway._end.look()
        assert gateway._end.missing is not None

    def test_a_failed_write_keeps_the_answer_for_the_next_look(self, gateway, monkeypatch):
        _cut(gateway._dir, 1)
        gateway._end.look()
        assert audit_end.confirm(_other(gateway))
        real = audit_end.atomic_write
        monkeypatch.setattr(audit_end, "atomic_write", lambda *_a, **_k: 1 / 0)
        gateway._end.look()
        assert gateway._end.missing is not None
        monkeypatch.setattr(audit_end, "atomic_write", real)
        gateway._end.look()
        assert gateway._end.missing is None
        assert gateway._path.read_text().count("sel.end.confirm") == 1

    def test_an_answer_waits_when_the_gateway_has_let_go_of_its_lock(self, gateway):
        _cut(gateway._dir, 1)
        gateway._end.look()
        assert audit_end.confirm(_other(gateway))
        gateway._end.closed = True
        gateway._end.look()
        assert "sel.end.confirm" not in gateway._path.read_text()
        assert _start_gateway(gateway._dir)._end.missing is None

    @pytest.mark.parametrize("empty", [False, True])
    def test_inside_the_sandbox_the_check_does_not_pass(
        self, gateway, tmp_path, monkeypatch, capsys, empty
    ):
        """The record is out of reach there, so a log that verifies may still be short."""
        log = _instance(tmp_path / "new") if empty else _other(gateway)
        monkeypatch.setattr(cli_commands, "sel", lambda: log)
        self._verify()
        capsys.readouterr()
        monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
        with pytest.raises(SystemExit) as refused:
            self._verify()
        assert refused.value.code == 1
        shown = capsys.readouterr().out
        assert "was not checked" in shown and "intact" not in shown

    def test_a_hidden_record_is_known_without_the_sandboxs_mark(
        self, gateway, tmp_path, monkeypatch
    ):
        """On Linux the sandbox mounts an empty folder there, which looks like no record yet."""
        shutil.rmtree(_record(gateway._dir).parent)
        home = os.path.realpath(gateway._dir).replace(" ", "\\040")
        mounts = tmp_path / "mountinfo"
        monkeypatch.setattr(audit_end, "_MOUNTINFO", str(mounts), raising=False)
        mounts.write_text(f"1 0 0:1 / {home}/other rw - tmpfs tmpfs rw\n")
        assert _other(gateway).verify_integrity(detailed=True).status == "intact"
        mounts.write_text(f"1 0 0:1 /x {home}/crew-log rw - tmpfs tmpfs rw\n")
        assert _other(gateway).verify_integrity(detailed=True).end_unsure

    def test_a_log_that_cannot_open_says_why(self, monkeypatch, capsys):
        stand_in = sel_mod._UnavailableSecurityEventLog(PermissionError(13, "Permission denied"))
        monkeypatch.setattr(cli_commands, "sel", lambda: stand_in)
        with pytest.raises(SystemExit):
            self._verify(accept=True)
        assert "Permission denied" in capsys.readouterr().err

    def test_nothing_to_confirm(self, gateway, monkeypatch, capsys):
        monkeypatch.setattr(cli_commands, "sel", lambda: gateway)
        with pytest.raises(SystemExit):
            self._verify(accept=True)
        assert "Nothing to confirm" in capsys.readouterr().out


class TestNothingStops:
    def test_a_gateway_starts_when_no_thread_can(self, monkeypatch):
        def refused(_thread):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(audit_end.threading.Thread, "start", refused)
        audit_end.start()
        assert audit_end.notice()  # Settings must not read as if the end were watched
        assert audit_end.stop()

    def test_a_record_that_cannot_be_read_now_is_never_replaced(self, gateway, monkeypatch):
        fault: OSError = OSError(5, "Input/output error")
        _cut(gateway._dir, 1)
        gateway._end.look()
        saved = _record(gateway._dir).read_bytes()
        real = Path.read_bytes

        def read(path):
            if path.name == "end.json":
                raise fault
            return real(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", read)
            with pytest.raises(OSError):
                audit_end.EndWatch(gateway)
            assert _other(gateway).verify_integrity(detailed=True).status == "unverifiable"
        assert _record(gateway._dir).read_bytes() == saved
        assert _start_gateway(gateway._dir)._end.missing is not None

    def test_settings_says_when_the_first_read_of_the_record_fails(self, gateway, monkeypatch):
        gateway._end = None
        monkeypatch.setattr(sel_mod, "sel", lambda: gateway)
        monkeypatch.setattr(audit_end, "_EVERY_SECS", FALLBACK_TIMEOUT_SECS)
        good = _record(gateway._dir).read_bytes()
        looks = audit_end._looks
        with monkeypatch.context() as patch:
            patch.setattr(audit_end, "_load", lambda _log: 1 / 0)
            audit_end.start()
            wait_until(lambda: audit_end._looks > looks)
            shown = audit_end.notice()
        try:
            sel_mod.flush_audit_queue(timeout=FALLBACK_TIMEOUT_SECS)
            audit_end._wake.set()
            wait_until(lambda: audit_end.known()[0])
            wait_until(lambda: not audit_end.notice())
        finally:
            assert audit_end.stop()
        assert shown == audit_end.UNSURE
        assert _record(gateway._dir).read_bytes() == good

    def test_a_directory_that_does_not_sync_keeps_the_older_record(self, gateway, monkeypatch):
        saved = _record(gateway._dir).read_bytes()

        def failed(_path):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(audit_end, "fsync_dir", failed)
        _write(gateway)
        gateway._end.look()
        assert _record(gateway._dir).read_bytes() == saved

    def test_a_gateway_that_let_go_of_its_lock_writes_no_record(self, gateway):
        saved = _record(gateway._dir).read_bytes()
        gateway._end.closed = True
        _write(gateway)
        gateway._end.look()
        assert _record(gateway._dir).read_bytes() == saved

    def test_a_record_that_cannot_be_written_costs_one_line(self, gateway, monkeypatch, caplog):
        def full(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(audit_end, "atomic_write", full)
        for _ in range(3):
            _write(gateway)
            gateway._end.look()
        ours = [r for r in caplog.records if r.name == audit_end.logger.name]
        assert sum("end of the log" in r.message for r in ours) == 1
        assert len(gateway._path.read_bytes().splitlines()) == 9

    def test_a_fault_in_the_watch_does_not_fail_a_critical_append(self, gateway, monkeypatch):
        monkeypatch.setattr(audit_end, "_read_at", lambda *_a: 1 / 0)
        gateway.log(_make_event(), critical=True)
        assert len(gateway._path.read_bytes().splitlines()) == 7


class _State:
    def __init__(self, log=None):
        self._notification_log = log if log is not None else []
        self.notification_bus = NotificationBus(sink=self._notification_log.append)

    async def _rewrite_notifications_async(self):
        pass

    async def ack_notification(self, ts, *, fields=None):
        for note in self._notification_log:
            if note.get("ts") == ts:
                note.update({**(fields or {}), "acked": True})
        return True


@pytest.mark.asyncio
async def test_the_bell_rings_once_and_is_read_once_confirmed(gateway):
    state = _State()
    await audit_end_note.publish(state)
    assert state._notification_log == []
    _cut(gateway._dir, 2)
    gateway._end.look()
    await audit_end_note.publish(state)
    await audit_end_note.publish(state)
    (note,) = state._notification_log
    assert (note["title"], note["body"]) == (
        audit_end.TITLE,
        audit_end.detail(gateway._end.missing),
    )
    after_restart = _State(json.loads(json.dumps(state._notification_log)))
    await audit_end_note.publish(after_restart)
    assert len(after_restart._notification_log) == 1

    assert audit_end.confirm(_other(gateway))
    gateway._end.look()
    await audit_end_note.publish(state)
    assert len(state._notification_log) == 1 and note["acked"]


@pytest.mark.asyncio
async def test_the_bell_waits_for_a_look_and_follows_the_newest_loss(gateway):
    state = _State()
    _cut(gateway._dir, 1)
    gateway._end.look()
    await audit_end_note.publish(state)
    gateway._end.looked = False  # a start whose log cannot open yet
    await audit_end_note.publish(state)
    assert not state._notification_log[0].get("acked")
    gateway._end.looked = True

    assert audit_end.confirm(_other(gateway))
    gateway._end.look()
    _write(gateway, 2)
    gateway._end.look()
    _cut(gateway._dir, 1)
    gateway._end.look()
    await audit_end_note.publish(state)
    first, second = state._notification_log
    assert first["acked"] and not second.get("acked")
    assert second["_audit_end"]["entry"] == gateway._end.missing.hash

    first["_audit_end"]["entry"] = second["_audit_end"]["entry"]
    second["_audit_end"]["resolved"] = True
    state._audit_end_told = ""  # the same entry came back, and went again
    await audit_end_note.publish(state)
    assert len(state._notification_log) == 3


@pytest.mark.asyncio
async def test_settings_says_what_was_seen(gateway, monkeypatch):
    from kiro_crew.dashboard.handlers import core

    async def owner(*_args):
        return None

    async def snapshot():
        return {"controls": [{"key": "audit_surfaces", "unavailable": False}]}

    monkeypatch.setattr(core, "require_owner_for_dashboard_caller", owner)
    monkeypatch.setattr(core, "build_posture_snapshot_async", snapshot)
    monkeypatch.setattr(core, "_sel", lambda: gateway)
    quiet = json.loads((await core.api_security_posture(SimpleNamespace())).body)
    assert quiet["controls"][0].keys() == {"key", "unavailable"}
    _cut(gateway._dir, 2)
    gateway._end.look()
    told = json.loads((await core.api_security_posture(SimpleNamespace())).body)
    assert told["controls"][0]["history_notice"] == audit_end.describe(gateway._end.missing)


def test_the_running_gateway_records_on_its_way_out(tmp_path, monkeypatch):
    log = _instance(tmp_path)
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(audit_end, "_EVERY_SECS", FALLBACK_TIMEOUT_SECS)
    log._end = audit_end.EndWatch(log)
    audit_end.start()
    thread = audit_end._thread
    try:
        _write(log, 2)
        sel_mod.flush_audit_queue(timeout=FALLBACK_TIMEOUT_SECS)
        saved = json.loads(_record(tmp_path).read_text())
        assert saved["entry"]["hash"] == log._last_hash
    finally:
        assert audit_end.stop()
    assert not thread.is_alive() and log._end is None


def test_the_folder_is_hidden_from_every_sandbox():
    assert audit_end._FOLDER[0] in sandbox_leaves._CREW_HIDDEN_LEAVES
    assert audit_end._FOLDER[0] in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES
