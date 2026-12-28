"""``config set timezone`` runs without the dashboard handlers package.

The command holds ``timezone`` to the scheduler's rule
(``cron_service.schedule.timezone_setting_error``), so setting a zone does not import
``kiro_crew.dashboard.handlers``, whose package ``__init__`` loads well over a thousand
modules. The first check holds that in a fresh interpreter, since the warm test process
already holds the package: it runs the command for ``null``, for a zone it takes and
for one it refuses. The second holds the Settings page to the same function. The zones
need no zone data: ``local``, and a name that is not an IANA zone.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.cron_service import schedule
from kiro_crew.dashboard.handlers.config_all_settings import _TEXT_CHECKS
from kiro_crew.testing.wait import default_timeout

#: What setting a zone must not load.
_NOT_LOADED = ("kiro_crew.dashboard.handlers", "kiro_crew.dashboard.handlers.config_all_settings")

REFUSAL = "must be an IANA timezone name such as America/Los_Angeles, or local"

#: Imports the command line, then runs ``config set timezone`` three times on a
#: config.json of its own, the way the command's other tests drive it: with ``null``,
#: with ``local`` and with a name that is not a zone. Prints which of ``_NOT_LOADED``
#: loaded, each run's exit code and output, and the zone the file holds afterwards.
_CHILD = """
import argparse, contextlib, io, json, sys
from pathlib import Path
from unittest.mock import patch

import kiro_crew.cli
from kiro_crew.cli_config import _config_cmd

home = Path(sys.argv[1])
home.mkdir(parents=True)
(home / "config.json").write_text(json.dumps({"agent": {"sandbox": "auto"}}), encoding="utf-8")


def run(value):
    args = argparse.Namespace(
        config_action="set", key="timezone", value=value, file=None, local=False
    )
    said = io.StringIO()
    code = 0
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
        contextlib.redirect_stdout(said),
        contextlib.redirect_stderr(said),
    ):
        try:
            _config_cmd(args)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 1
    return [code, said.getvalue()]


runs = [run(json.dumps(zone)) for zone in (None, "local", "Mars/Phobos")]
stored = json.loads((home / "config.json").read_text(encoding="utf-8")).get("timezone")
print(json.dumps([[name for name in NOT_LOADED if name in sys.modules], runs, stored]))
"""


def test_config_set_takes_and_refuses_a_time_zone_without_the_dashboard_handlers(
    tmp_path: Path,
) -> None:
    import kiro_crew

    env = {
        **os.environ,
        # The tree under test, not an installed copy, and a data home of its own.
        "PYTHONPATH": str(Path(kiro_crew.__file__).resolve().parents[1]),
        "KIROCREW_HOME": str(tmp_path / "home"),
    }
    res = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-c",
            f"NOT_LOADED = {_NOT_LOADED!r}\n{_CHILD}",
            str(tmp_path / "config"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=tmp_path,
        env=env,
    )

    assert res.returncode == 0, res.stderr
    loaded, (cleared, taken, refused), stored = json.loads(res.stdout.strip().splitlines()[-1])
    assert loaded == []
    assert cleared[0] == 0
    assert taken[0] == 0
    assert refused[0] == 1 and REFUSAL in refused[1]
    assert stored == "local"


def test_the_settings_page_refuses_a_zone_through_the_same_function(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rule and one message: the page's check asks the scheduler's function."""
    assert _TEXT_CHECKS["timezone"]("Mars/Phobos") == REFUSAL
    assert _TEXT_CHECKS["timezone"]("") is None
    assert schedule.timezone_setting_error("Mars/Phobos") == REFUSAL

    monkeypatch.setattr(schedule, "timezone_setting_error", lambda value: f"asked {value!r}")

    assert _TEXT_CHECKS["timezone"]("Mars/Phobos") == "asked 'Mars/Phobos'"
