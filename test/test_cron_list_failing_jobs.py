"""``kirocrew cron list`` shows a job's health the way ``kirocrew doctor`` reads it.

An icon derived from ``enabled`` and the never-runs check alone prints ✅ for a
job whose runs keep failing while ``doctor`` reports it as having last run with
an error. Both ask one classifier, ``CronJob.health``, which
``cron.unhealthy_jobs_from_disk`` asks of the job it builds from each stored
record, so the two commands cannot disagree.

``last_error`` is free text from a run and goes through the same cell cleaning
and escape-aware clip as every other field the list prints.
"""

from __future__ import annotations

import argparse
import json
from unittest.mock import patch

import kiro_crew.cron as cron_mod
from kiro_crew.cli_commands import _cron
from kiro_crew.cron import CronJob, CronSchedule, CronService

#: The paused mark as the list prints it: the glyph carries a variation selector.
_PAUSED = "\u23f8\ufe0f"


def _job(*, job_id: str = "abc12345", name: str = "nightly", **kwargs) -> CronJob:
    defaults = {
        "id": job_id,
        "name": name,
        "message": "check the build",
        "schedule": CronSchedule(kind="every", every_secs=3600),
    }
    defaults.update(kwargs)
    return CronJob(**defaults)


def _failing(**kwargs) -> CronJob:
    """An enabled job whose last three runs failed: the issue's store state."""
    defaults = {
        "last_status": "error",
        "consecutive_failures": 3,
        "last_error": "Not signed in to Kiro. Sign in from Settings.",
    }
    defaults.update(kwargs)
    return _job(**defaults)


def _list_output(capsys, *jobs: CronJob) -> str:
    """``out`` as ``kirocrew cron list`` prints it for *jobs*."""
    with (
        patch("kiro_crew.cli_commands.CronService") as mock_svc_cls,
        patch("kiro_crew.cli_commands.sel"),
    ):
        mock_svc_cls.return_value.list_jobs.return_value = list(jobs)
        _cron(argparse.Namespace(cron_action="list"))
    return capsys.readouterr().out


class TestFailingJobRow:
    def test_a_job_whose_last_run_failed_shows_a_cross_and_the_error(self, capsys) -> None:
        lines = _list_output(capsys, _failing()).splitlines()
        assert lines[0].startswith("  ❌ abc12345  nightly"), lines
        assert lines[1] == (
            "      last run failed (3 in a row): Not signed in to Kiro. Sign in from Settings."
        )
        assert lines[2].startswith("      owner:")

    def test_a_single_failure_names_no_streak(self, capsys) -> None:
        lines = _list_output(capsys, _failing(consecutive_failures=1)).splitlines()
        assert lines[1] == "      last run failed: Not signed in to Kiro. Sign in from Settings."

    def test_a_run_the_user_cancelled_is_no_failure(self, capsys) -> None:
        said = "Cancelled by user after 4s"
        assert "failed" not in _list_output(capsys, _failing(last_error=said))
        assert "❌" in _list_output(capsys, _failing(last_error=f"{said}; kill failed: EPERM"))

    def test_a_healthy_job_keeps_its_check_mark(self, capsys) -> None:
        lines = _list_output(capsys, _job(last_status="ok", last_result="done")).splitlines()
        assert lines[0].startswith("  ✅ abc12345"), lines
        assert lines[1].startswith("      owner:")

    def test_a_user_paused_job_keeps_its_pause_mark_even_after_a_failure(self, capsys) -> None:
        # A deliberate pause is not a health signal: the doctor skips it too.
        lines = _list_output(
            capsys,
            _failing(enabled=False, user_paused=True, user_pause_requested=True),
        ).splitlines()
        assert lines[0].startswith(f"  {_PAUSED} abc12345"), lines
        assert lines[1].startswith("      owner:")


class TestAutoPausedJobRow:
    def test_an_auto_paused_job_reads_differently_from_a_user_pause(self, capsys) -> None:
        lines = _list_output(
            capsys,
            _failing(enabled=False, auto_paused=True, consecutive_failures=5),
        ).splitlines()
        assert lines[0].startswith("  ❌ abc12345"), lines
        assert lines[1] == (
            "      auto-paused after 5 failures in a row: Not signed in to Kiro. Sign in from "
            "Settings.  Fix: `kirocrew cron resume abc12345` once the cause is fixed"
        )
        assert lines[2].startswith("      owner:")

    def test_a_single_failure_or_none_names_no_streak(self, capsys) -> None:
        # A `delete_after_run` one-shot auto-pauses after its one failed run; a
        # gateway hard exit pauses a job without counting a failure at all.
        one = _list_output(
            capsys, _failing(enabled=False, auto_paused=True, consecutive_failures=1)
        )
        assert one.splitlines()[1].startswith("      auto-paused after a failed run: Not signed")
        none = _list_output(
            capsys,
            _failing(
                enabled=False, auto_paused=True, consecutive_failures=0, last_error="hard exit"
            ),
        )
        assert none.splitlines()[1].startswith("      auto-paused: hard exit  Fix:")

    def test_a_failed_one_shot_its_run_parked_is_not_a_user_pause(self, capsys) -> None:
        lines = _list_output(
            capsys,
            _failing(
                schedule=CronSchedule(kind="at", at_ts=1.0),
                enabled=False,
                user_paused=True,
                last_run_ts=2.0,
                consecutive_failures=1,
            ),
        ).splitlines()
        assert lines[0].startswith("  ❌ abc12345"), lines
        assert lines[1] == "      last run failed: Not signed in to Kiro. Sign in from Settings."


class TestLastErrorIsOneCleanLine:
    def test_a_newline_and_an_escape_in_last_error_stay_inside_the_note(self, capsys) -> None:
        out = _list_output(
            capsys,
            _failing(last_error="relay down\n  ✅ ghost123  other-job  (every 60s)\x1b[2J"),
        )
        lines = out.splitlines()
        assert len(lines) == 3, out
        assert "\x1b" not in out
        assert "\\x0a" in lines[1]
        assert lines[1].startswith("      last run failed (3 in a row): relay down")

    def test_a_long_last_error_is_clipped(self, capsys) -> None:
        lines = _list_output(capsys, _failing(last_error="e" * 500)).splitlines()
        note = lines[1]
        assert note.startswith("      last run failed (3 in a row): ")
        assert len(note) < 200, len(note)


def _write_store(path, jobs) -> None:
    """A store as the scheduler saves it, written before the service that reads it opens."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "jobs": jobs}), encoding="utf-8")


def test_the_list_marks_exactly_the_jobs_the_doctor_reports(tmp_path, monkeypatch) -> None:
    """One classifier behind both commands: the ❌ set equals the doctor's two buckets."""
    base = {"message": "m", "schedule": {"kind": "every", "every_secs": 3600}}
    records = [
        {"id": "ok", "name": "ok", **base, "last_status": "ok"},
        {"id": "err", "name": "err", **base, "last_status": "error", "consecutive_failures": 2},
        {"id": "auto", "name": "auto", **base, "auto_paused": True, "last_status": "error"},
        {
            "id": "user",
            "name": "user",
            **base,
            "user_paused": True,
            "user_pause_requested": True,
            "last_status": "error",
        },
        {"id": "fresh", "name": "fresh", **base},
        {
            "id": "parked",
            "name": "parked",
            "message": "m",
            "schedule": {"kind": "at", "at_ts": 1.0},
            "user_paused": True,
            "last_run_ts": 2.0,
            "last_status": "error",
        },
        {
            "id": "both",
            "name": "both",
            **base,
            "user_paused": True,
            "user_pause_requested": True,
            "auto_paused": True,
            "last_status": "error",
        },
    ]
    _write_store(tmp_path / "crons.json", records)
    svc = CronService(base_dir=tmp_path)
    monkeypatch.setattr(cron_mod, "config_dir", lambda: tmp_path)
    auto_paused, errored, loadable = cron_mod.unhealthy_jobs_from_disk()
    assert loadable
    doctor_ids = {job_id for job_id, _name in auto_paused + errored}
    assert doctor_ids == {"err", "auto", "parked"}

    listed = {j.id: j.health() for j in svc.list_jobs(include_disabled=True)}
    assert {job_id for job_id, health in listed.items() if health is not None} == doctor_ids
    assert listed["auto"] == "auto_paused" and listed["err"] == listed["parked"] == "error"
