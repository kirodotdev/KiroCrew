"""``kirocrew cron list --json`` gives each job's last run, read from the job store.

A script cron runs in an agent's sandbox, where the run history is hidden and
``kirocrew cron history`` exits 1, but the job store stays readable. The stored
``last_run_ts`` and ``last_status`` are what a watchdog job reads to see a job
that stopped running.
"""

from __future__ import annotations

import argparse
import json
from unittest.mock import MagicMock

from kiro_crew import cli_commands
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService

RAN_AT = 1_700_000_000.0


def test_each_job_carries_its_stored_last_run_time_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    config_dir().mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cli_commands, "sel", MagicMock())
    svc = CronService(base_dir=config_dir())
    ran_id = svc.add_job("watched", "check", every_secs=600).id
    fresh_id = svc.add_job("fresh", "check", cron_expr="0 9 * * *").id
    ran = next(j for j in svc._jobs if j.id == ran_id)
    ran.last_run_ts = RAN_AT
    ran.last_status = "error"
    svc._save()

    cli_commands._cron_dispatch(argparse.Namespace(cron_action="list", json=True))

    out = capsys.readouterr().out
    assert out.startswith("{"), out
    rows = {row["id"]: row for row in json.loads(out)["jobs"]}
    assert rows == {
        ran_id: {
            "id": ran_id,
            "name": "watched",
            "enabled": True,
            "schedule": {"kind": "every", "every_secs": 600, "at_ts": None, "cron_expr": None},
            "last_run_ts": RAN_AT,
            "last_status": "error",
        },
        fresh_id: {
            "id": fresh_id,
            "name": "fresh",
            "enabled": True,
            "schedule": {
                "kind": "cron",
                "every_secs": None,
                "at_ts": None,
                "cron_expr": "0 9 * * *",
            },
            "last_run_ts": None,
            "last_status": None,
        },
    }
