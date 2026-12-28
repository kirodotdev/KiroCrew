"""``config set`` checks a number or a model pin without the dashboard handlers package.

The command holds a number to the Settings rule (``_editable_config_spec``) and a checked
model pin to its listed pattern (``_EDITABLE_CONFIG``). Both live in
:mod:`kiro_crew.config_editable_rules`, with the schema-derived rule a key with no listed
one gets (:mod:`kiro_crew.config_all_settings`), outside ``kiro_crew.dashboard.handlers``,
whose package ``__init__`` loads about 2,000 modules. The first check holds that in a fresh
interpreter, since the warm test process already holds the package: it sets a listed
number, refuses one out of range, sets a number with no listed rule, and sets a model pin.
The second holds the old dashboard paths to the same module objects, so a patch there
still reaches the one table.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from kiro_crew.testing.wait import default_timeout

#: What checking a number or a model pin must not load.
_NOT_LOADED = ("kiro_crew.dashboard.handlers",)

#: ``(key, value)`` per run: a listed number, the same key out of range, a number with
#: no listed rule, and a checked model pin.
_RUNS = (
    ("session.autocompact_pct", "80"),
    ("session.autocompact_pct", "500"),
    ("agent.max_stop_hook_nudges", "3"),
    ("knowledge.extraction_model", '"some-model"'),
)

#: Imports the command line, then runs ``config set`` once per ``RUNS`` row on a
#: config.json of its own, the way the command's other tests drive it. Prints which of
#: ``NOT_LOADED`` loaded, each run's exit code and output, and the file afterwards.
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


runs = [run(key, value) for key, value in RUNS]
stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
print(json.dumps([[name for name in NOT_LOADED if name in sys.modules], runs, stored]))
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
            f"NOT_LOADED = {_NOT_LOADED!r}\nRUNS = {_RUNS!r}\n{_CHILD}",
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
    loaded, (listed, refused, generic, pin), stored = json.loads(
        res.stdout.strip().splitlines()[-1]
    )
    assert loaded == []
    assert listed[0] == 0, listed[1]
    assert refused[0] == 1 and "must be between" in refused[1]
    assert generic[0] == 0, generic[1]
    assert pin[0] == 0, pin[1]
    assert stored["session"]["autocompact_pct"] == 80
    assert stored["agent"]["max_stop_hook_nudges"] == 3
    assert stored["knowledge"]["extraction_model"] == "some-model"


def test_the_dashboard_paths_name_the_same_modules() -> None:
    from kiro_crew import config_all_settings, config_editable_rules, config_model_pins
    from kiro_crew.dashboard.handlers import config_all_settings as dashboard_all_settings
    from kiro_crew.dashboard.handlers import core, core_config_models, core_config_schema

    assert core_config_schema is config_editable_rules
    assert core_config_models is config_model_pins
    assert dashboard_all_settings is config_all_settings
    assert core._EDITABLE_CONFIG is config_editable_rules._EDITABLE_CONFIG
    assert core._MOVED_CONFIG_FIELDS is config_editable_rules._MOVED_CONFIG_FIELDS
