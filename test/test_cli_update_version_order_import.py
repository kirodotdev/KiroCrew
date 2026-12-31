"""``kirocrew update`` orders two versions without the dashboard handlers package.

The update command compares versions with ``release_channel._is_newer``, so it does not
import ``kiro_crew.dashboard.handlers``, whose ``__init__`` loads well over a thousand
modules. The first check runs the command's "nothing to install" report in a fresh
interpreter (the warm test process already holds the package) for a gateway that is behind,
on the same version and silent. The second holds the update module to no import from that
package. The third holds the handlers and their facade to the objects ``release_channel``
defines. The fourth is a control: ``match`` and ``fullmatch`` agree on the version pattern.
"""

from __future__ import annotations

import ast
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

from kiro_crew import cli_server_update, release_channel
from kiro_crew.dashboard.handlers import updates, updates_verdict
from kiro_crew.testing.wait import default_timeout

_HANDLERS = "kiro_crew.dashboard.handlers"

#: What comparing two versions must not load.
_NOT_LOADED = (_HANDLERS, "kiro_crew.dashboard.handlers.updates_verdict")

#: The names ``release_channel`` defines and the update handlers serve.
_SHARED = ("_is_newer", "_version_key", "_PEP440_RE", "_PRE_RANKS", "_FIRST_INT_RE")

#: Imports the command line and the update module, stands in the two reads that would
#: reach a gateway, and runs the "nothing to install" report three times: the gateway
#: serves an older version, the same version, or does not answer. Prints which of
#: ``_NOT_LOADED`` loaded and what each run said.
_CHILD = """
import contextlib, io, json, sys

import kiro_crew.cli
from kiro_crew import cli_server_update
from kiro_crew.doctor_checks import services


def report(running):
    services._running_gateway_version = lambda port: running
    cli_server_update.resolve_client_port = lambda port: 0
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        cli_server_update._report_already_latest("9.9.9")
    return said.getvalue()


runs = [report("0.0.1"), report("9.9.9"), report(None)]
print(json.dumps([[name for name in NOT_LOADED if name in sys.modules], runs]))
"""


def test_the_update_report_compares_versions_without_the_dashboard_handlers(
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
        [sys.executable, "-X", "utf8", "-c", f"NOT_LOADED = {_NOT_LOADED!r}\n{_CHILD}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=tmp_path,
        env=env,
    )

    assert res.returncode == 0, res.stderr
    loaded, (behind, same, silent) = json.loads(res.stdout.strip().splitlines()[-1])
    assert loaded == []
    assert "but the running gateway is still 0.0.1" in behind
    assert "Already on the latest version" in same
    assert "Already on the latest version" in silent


def test_the_update_module_imports_nothing_from_the_dashboard_handlers() -> None:
    tree = ast.parse(Path(cli_server_update.__file__).read_text(encoding="utf-8"))
    named = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)] + [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]

    assert [name for name in named if name.startswith(_HANDLERS)] == []


def test_the_update_handlers_serve_the_objects_release_channel_defines() -> None:
    for name in _SHARED:
        shared = getattr(release_channel, name, None)
        assert shared is not None, name
        assert getattr(updates_verdict, name) is shared, name
        assert getattr(updates, name) is shared, name


def test_control_the_version_pattern_takes_the_same_strings_with_match_and_fullmatch() -> None:
    """The pattern ends in ``\\s*$``, so it takes a trailing newline itself: the two
    spellings accept the same strings and capture the same groups."""
    pattern = updates_verdict._PEP440_RE
    cores = ["1", "1.2", "0.6.0", "0.6.0.12", "v1.2.3", "1.2.3rc1", "1.2.3a", "1.2.3.dev4"]
    cores += ["1.2.3rc1.dev3", "1.2.3.post2", "1.2.3-rc.1", "1.2.3_beta2", "x", "", "1..2"]
    pads = ["", " ", "\n", "\r\n", "\t", " \n ", "\n\n", "\x0b", "\x0c"]
    differ = []
    for core, lead, trail in itertools.product(cores, pads, pads):
        for extra in ("", "\nx", "x\n"):
            value = lead + core + trail + extra
            partial, whole = pattern.match(value), pattern.fullmatch(value)
            if (partial is None) != (whole is None):
                differ.append(value)
            elif partial is not None and whole is not None:
                if partial.groupdict() != whole.groupdict():
                    differ.append(value)

    assert differ == []
