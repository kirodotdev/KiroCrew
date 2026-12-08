"""A script cron's run logs how long each part of it took.

Every run starts a new interpreter that imports and boots the platform before the
script body runs, and a run's total time alone cannot say which part a trivial poll
script's seconds go to. The launcher sends its marks with the status, and the parent
logs each part, so the split can be measured.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

from kiro_crew import cron_script
from kiro_crew.cron_script import run_script_sandboxed

pytestmark = pytest.mark.xdist_group(name="cron_script_run_timings")

_PARTS = (
    "process start and exit",
    "imports",
    "config load and platform boot",
    "script setup",
    "script body",
)


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch, tmp_path):
    """Run the launcher directly, with ``src/`` importable in the child."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    # A relative write in the child lands here, not in the checkout.
    _floor_monkeypatch.chdir(tmp_path)
    _floor_monkeypatch.setenv("PYTHONPATH", src_dir)
    _floor_monkeypatch.setattr(
        "kiro_crew.cron_script.wrap_argv", lambda argv, **k: (list(argv), None)
    )


def _timing_lines(caplog) -> list[str]:
    return [m for m in (r.getMessage() for r in caplog.records) if m.startswith("Cron script sj1 ")]


@pytest.mark.parametrize(
    "line,status", [("return None", "ok"), ('raise RuntimeError("feed down")', "error")]
)
def test_a_run_logs_each_part_of_its_time(tmp_path, caplog, line, status):
    crons = tmp_path / ".kirocrew" / "crons"
    crons.mkdir(parents=True)
    script = crons / "poll.py"
    script.write_text(f"def check(ctx):\n    {line}\n", newline="\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger=cron_script.logger.name):
        with patch("pathlib.Path.home", return_value=tmp_path):
            result = run_script_sandboxed(
                f"{script}:check", "sj1", timeout=60
            )  # flake-ok: run bound, not a wait

    assert result["status"] == status
    assert "timings" not in result
    [message] = _timing_lines(caplog)
    assert all(f"{part} " in message for part in _PARTS), message
    total, *parts = (float(s) for s in re.findall(r"(-?\d+\.\d\d)s", message))
    assert len(parts) == len(_PARTS) and min(parts) >= 0, message
    # The parts add up to the total; each figure is rounded to within 0.005 s.
    assert abs(sum(parts) - total) < 0.04, message


def test_each_part_is_the_time_between_two_marks(caplog):
    marks = {"imports": 1.0, "boot": 2.5, "ready": 2.75, "body": 3.0}
    with caplog.at_level(logging.INFO, logger=cron_script.logger.name):
        cron_script._log_run_timings("sj1", 3.5, marks)
        # A status sent before the body (``Function not found``) carries no marks.
        cron_script._log_run_timings("sj1", 3.5, None)

    assert _timing_lines(caplog) == [
        "Cron script sj1 child process ran 3.50s: process start and exit 0.50s, imports 1.00s, "
        "config load and platform boot 1.50s, script setup 0.25s, script body 0.25s"
    ]
