"""Run main's tests with the runtime fabric truly on: ``python -m pytest -p scripts.ci_runtime_fabric_on``.

Every test runs with the switch off unless it asks for it. The rootdir floor clears
``KIROCREW_RUNTIME_FABRIC`` when the process starts, and the autouse
``_runtime_fabric_off`` (``test/conftest_limits_on.py``) clears it again before each test,
so exporting the variable runs the suite off. This plugin is how a run sees every test
with the switch on, as a gateway started on would: its autouse fixture sets
``KIROCREW_RUNTIME_FABRIC=1`` on the floor's own ``_floor_monkeypatch``, after
``_runtime_fabric_off`` has run. The test and the fixtures set up after it read on, and
the floor's undo removes the value before the next test.

It never requests the test's ``monkeypatch``. A ``-p`` plugin's autouse fixture is set up
before the rootdir floors, so a ``monkeypatch`` it requests would be built before them and
undone after them, the reverse of the order the floors rely on. ``_clear_adoption_pin_caches``
fills the adoption-pin caches again at its teardown and expects the test's patch of the
pin table to be gone by then; in the reversed order it fills them from that test's
fixture table, and later tests on the worker lose the deleted-copy built-ins' masks.

Nothing loads this module without ``-p``: no conftest imports it and no entry point
names it, so a run without ``-p`` is unchanged. ``test/test_ci_runtime_fabric_on.py``
pins both.

``FLOOR_PINS`` are the tests that assert the floor holds the switch off. This plugin
overrides that floor on purpose, so it skips them.

With ``--rf-on-files FILE`` only the test files FILE names, one path under the rootdir a
line, are collected from the directories on the command line. Named one by one there
instead, each makes pytest list its whole directory again: 312 files of ``test/`` are not
collected in eight minutes.

With ``--rf-on-report-dir DIR`` every process writes ``probe-<worker>.json``: how many
tests read the switch on, and off, at setup. The controller also writes
``outcomes.tsv``, each node id and its outcome: ``error`` is a failed setup and
``teardown`` a failed teardown, whatever the test did before it. A module that fails to import, or skips
as a whole, runs no test, so its file's own id holds that outcome (``error``,
``skipped``). Under xdist a collection error exits 1, the exit of an ordinary red, so this
line is what names it. ``scripts/ci_runtime_fabric_on_lane.py compare`` reads both.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ENV = "KIROCREW_RUNTIME_FABRIC"

#: The floor's own pins: they assert the switch is off when a test starts.
FLOOR_PINS = frozenset(
    {
        "test/test_runtime_fabric_switch.py::test_the_floor_starts_every_test_with_the_fabric_off",
        "test/test_runtime_fabric_switch.py::TestAfterARawFreeze::test_a_class_fixture_and_the_body_read_off",
    }
)

#: pytest-xdist's ``loadgroup`` appends ``@<group>`` to a grouped test's node id.
_XDIST_GROUP = re.compile(r"@[^\[\]@/:]+$")

_PROBE = {"on": 0, "off": 0}
_OUTCOMES: dict[str, str] = {}
_STATE: dict[str, object] = {}
_LISTED: set[Path] = set()


def node_id(nodeid: str) -> str:
    """*nodeid* without the ``@<group>`` suffix ``loadgroup`` adds."""
    return _XDIST_GROUP.sub("", nodeid)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--rf-on-report-dir",
        default=None,
        help="write probe-<worker>.json and, from the controller, outcomes.tsv here",
    )
    parser.addoption(
        "--rf-on-files",
        default=None,
        help="collect only the test files this file names, one path under the rootdir a line",
    )


def pytest_configure(config: pytest.Config) -> None:
    _STATE["report_dir"] = config.getoption("--rf-on-report-dir")
    _STATE["worker"] = hasattr(config, "workerinput")
    named = config.getoption("--rf-on-files")
    if named:
        lines = Path(named).read_text(encoding="utf-8").splitlines()
        _LISTED.update(config.rootpath / line for line in lines if line)


def pytest_ignore_collect(collection_path: Path) -> bool | None:
    """Leave out a test file ``--rf-on-files`` does not name; say nothing of any other path."""
    if not _LISTED or collection_path in _LISTED or not collection_path.name.startswith("test_"):
        return None
    return True if collection_path.suffix == ".py" else None


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    skip = pytest.mark.skip(
        reason="pins the switch-off floor that -p scripts.ci_runtime_fabric_on overrides"
    )
    for item in items:
        if node_id(item.nodeid) in FLOOR_PINS:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _runtime_fabric_forced_on(request: pytest.FixtureRequest):
    """Set the switch on the floor's stack, after the floor that clears it."""
    if "_runtime_fabric_off" in request.fixturenames:
        request.getfixturevalue("_runtime_fabric_off")
    floor = request.getfixturevalue("_floor_monkeypatch")
    floor.setenv(ENV, "1")
    from kiro_crew import edition_locks

    _PROBE["on" if edition_locks.runtime_fabric_on() else "off"] += 1
    yield


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if _STATE.get("worker") or not _STATE.get("report_dir"):
        return
    nid = node_id(report.nodeid)
    if report.failed:
        _OUTCOMES[nid] = {"call": "failed", "setup": "error"}.get(report.when, "teardown")
    elif nid not in _OUTCOMES and (report.when == "call" or report.skipped):
        _OUTCOMES[nid] = "skipped" if report.skipped else "passed"


def pytest_collectreport(report: pytest.CollectReport) -> None:
    """Record a collector that failed or skipped under its own id. xdist hands the
    controller only those (a worker sends no passed collect report)."""
    if _STATE.get("worker") or not _STATE.get("report_dir") or report.passed:
        return
    nid = node_id(report.nodeid) or "<session>"
    if report.failed:
        _OUTCOMES[nid] = "error"
    else:
        _OUTCOMES.setdefault(nid, "skipped")


def pytest_sessionfinish(session: pytest.Session) -> None:
    out = _STATE.get("report_dir")
    if not out:
        return
    directory = Path(str(out))
    directory.mkdir(parents=True, exist_ok=True)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "controller")
    (directory / f"probe-{worker}.json").write_text(json.dumps(_PROBE), encoding="utf-8")
    if not _STATE.get("worker"):
        rows = "".join(f"{nid}\t{outcome}\n" for nid, outcome in sorted(_OUTCOMES.items()))
        (directory / "outcomes.tsv").write_text(rows, encoding="utf-8")
