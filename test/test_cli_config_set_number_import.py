"""``config set`` of a number or a checked model pin runs without the dashboard handlers package.

The command holds a number, and the two checked model pins, to the Settings page's own
rule (``dashboard.core_config_schema``). That module sits outside
``kiro_crew.dashboard.handlers``, whose package ``__init__`` loads about two thousand
modules, so these writes do not import the package. The check runs in a fresh
interpreter, since the warm test process already holds the package: it sets a number
with a curated rule, one with only the schema-derived rule, a checked model pin, and a
number and a pin the rules refuse.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from kiro_crew.testing.wait import default_timeout

#: Each write the child runs: the key and the word typed after it.
_WRITES = (
    ("session.autocompact_pct", "80"),
    ("session.autocompact_pct", "500"),
    ("agent.mcp_quarantine_after_failures", "3"),
    ("knowledge.extraction_model", "some-model"),
    ("knowledge.extraction_model", "bad model!"),
)

#: Imports the command line, then runs ``config set`` once per write on a config.json of
#: its own, the way the command's other tests drive it. Prints whether the handlers
#: package loaded, each run's exit code and output, and the file afterwards.
_CHILD = """
import argparse, contextlib, io, json, sys
from pathlib import Path
from unittest.mock import patch

import kiro_crew.cli
from kiro_crew.cli_config import _config_cmd

home = Path(sys.argv[1])
home.mkdir(parents=True)
(home / "config.json").write_text(json.dumps({"agent": {"sandbox": "auto"}}), encoding="utf-8")


def run(key, value):
    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=False)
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


runs = [run(key, value) for key, value in WRITES]
stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
print(json.dumps(["kiro_crew.dashboard.handlers" in sys.modules, runs, stored]))
"""


def test_config_set_checks_numbers_and_model_pins_without_the_dashboard_handlers(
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
            f"WRITES = {_WRITES!r}\n{_CHILD}",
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
    loaded, runs, stored = json.loads(res.stdout.strip().splitlines()[-1])
    pct, too_big, generic, pin, bad_pin = runs
    assert loaded is False
    assert pct[0] == 0 and generic[0] == 0 and pin[0] == 0, runs
    assert too_big[0] == 1 and "must be between" in too_big[1]
    assert bad_pin[0] == 1 and "is not a model id Settings accepts" in bad_pin[1]
    assert stored["session"]["autocompact_pct"] == 80
    assert stored["agent"]["mcp_quarantine_after_failures"] == 3
    assert stored["knowledge"]["extraction_model"] == "some-model"
