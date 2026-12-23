"""``-p scripts.ci_runtime_fabric_on`` turns the switch on for every test and moves no floor.

The plugin sets ``KIROCREW_RUNTIME_FABRIC=1`` on the floor's own ``_floor_monkeypatch``,
after ``_runtime_fabric_off`` (``test/conftest_limits_on.py``) has cleared it. Two nested
runs of the same four tests, each with ``=1`` in the environment it starts with, pin what
that gives:

- without ``-p`` the floor still clears the switch, so the floor's own pins pass and a
  test that asks for nothing reads off;
- with ``-p`` that test reads on, the floor's pins are skipped, and every function
  fixture except the plugin's and ``_runtime_fabric_off`` sets up and tears down in the
  order it has without ``-p``. The case that order protects: the test's ``monkeypatch``
  is undone before the floor segment that holds ``_clear_adoption_pin_caches``, which
  fills the adoption-pin caches again at its teardown. A plugin fixture that requested
  ``monkeypatch`` would build it before the floors and undo it after them, so those
  caches would be filled from the test's patched pin table, and the later tests on that
  worker would lose the deleted-copy built-ins' masks.

A recorder plugin written to ``tmp_path`` reads the fixture order through
``pytest_fixture_setup`` and ``pytest_fixture_post_finalizer``, so nothing here parses
terminal output.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from host_isolation_floor_helpers import _root

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.xdist_group("ci_runtime_fabric_on"),
    pytest.mark.timeout(300),
    pytest.mark.skipif(
        sys.platform == "win32", reason="the lane that loads this plugin runs on Linux"
    ),
]

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_PATH = ROOT / "scripts" / "ci_runtime_fabric_on.py"
PLUGIN_NAME = "scripts.ci_runtime_fabric_on"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLUGIN = _load("ci_runtime_fabric_on_test_helper", PLUGIN_PATH)

SWITCH = "test/test_runtime_fabric_switch.py"
ASKS_ON = f"{SWITCH}::test_the_fixture_turns_it_on_for_its_own_test"
ASKS_NOTHING = f"{SWITCH}::test_the_two_sets_cover_every_name"
TARGETS = [ASKS_NOTHING, *sorted(PLUGIN.FLOOR_PINS), ASKS_ON]

#: The fixtures the plugin adds or moves; every other one keeps its place.
MOVED = {"_runtime_fabric_forced_on", "_runtime_fabric_off"}

RECORDER = """
import json
import os

import pytest

_TARGET = os.environ["RF_ORDER_TARGET"]
_EVENTS = []
_OUTCOMES = {}
_READS = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    yield
    if fixturedef.scope == "function" and request.node.nodeid == _TARGET:
        _EVENTS.append(["setup", fixturedef.argname])


def pytest_fixture_post_finalizer(fixturedef, request):
    if fixturedef.scope == "function" and request.node.nodeid == _TARGET:
        _EVENTS.append(["teardown", fixturedef.argname])


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    from kiro_crew import edition_locks

    _READS[item.nodeid] = edition_locks.runtime_fabric_on()
    yield


def pytest_runtest_logreport(report):
    if report.failed:
        _OUTCOMES[report.nodeid] = report.when + " failed"
    elif report.skipped:
        _OUTCOMES.setdefault(report.nodeid, "skipped")
    elif report.when == "call":
        _OUTCOMES.setdefault(report.nodeid, "passed")


def pytest_sessionfinish(session):
    loaded = session.config.pluginmanager.has_plugin("scripts.ci_runtime_fabric_on")
    record = {"events": _EVENTS, "outcomes": _OUTCOMES, "reads": _READS, "loaded": loaded}
    with open(os.environ["RF_ORDER_OUT"], "w", encoding="utf-8") as handle:
        json.dump(record, handle)
"""


def _child_env(scratch: Path, recorder_dir: Path, out: Path) -> dict[str, str]:
    drop = ("PYTEST_", "COV_CORE_", "COVERAGE_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env.pop("KC_COV_BRANCH", None)
    env["KIROCREW_RUNTIME_FABRIC"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(recorder_dir)])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["RF_ORDER_TARGET"] = ASKS_ON
    env["RF_ORDER_OUT"] = str(out)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(scratch)
    return env


def _nested(base: Path, recorder_dir: Path, *plugin_args: str) -> dict[str, Any]:
    scratch = base / "tmp"
    scratch.mkdir()
    out = base / "record.json"
    argv = [sys.executable, "-B", "-m", "pytest", "-n0", "-p", "no:cacheprovider"]
    argv += ["--color=no", "-q", "-p", "_rf_on_order_recorder", *plugin_args, *TARGETS]
    proc = subprocess.run(
        argv,
        cwd=ROOT,
        env=_child_env(scratch, recorder_dir, out),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    tail = (proc.stdout + proc.stderr)[-4000:]
    assert out.is_file(), f"the nested run wrote no record (exit {proc.returncode}):\n{tail}"
    record = json.loads(out.read_text(encoding="utf-8"))
    record["returncode"] = proc.returncode
    record["tail"] = tail
    return record


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    recorder_dir = tmp_path_factory.mktemp("rf-on-recorder")
    (recorder_dir / "_rf_on_order_recorder.py").write_text(RECORDER, encoding="utf-8")
    plain = _nested(tmp_path_factory.mktemp("rf-on-plain"), recorder_dir)
    report_dir = tmp_path_factory.mktemp("rf-on-report")
    forced = _nested(
        tmp_path_factory.mktemp("rf-on-forced"),
        recorder_dir,
        "-p",
        PLUGIN_NAME,
        "--rf-on-report-dir",
        str(report_dir),
    )
    forced["report_dir"] = report_dir
    return {"plain": plain, "forced": forced}


def _order(record: dict[str, Any]) -> list[tuple[str, str]]:
    return [(event, name) for event, name in record["events"] if name not in MOVED]


def _teardowns(record: dict[str, Any]) -> list[str]:
    return [name for event, name in record["events"] if event == "teardown"]


def _segment_holding(guard: str) -> str:
    floors = _root.FLOORS
    registered = floors.registry.get(guard)
    assert registered is not None, f"{guard} is no longer a registered floor"
    segment = next(i for i, guards in enumerate(floors.sealed_segments()) if registered in guards)
    return _root.FLOOR_SEGMENT_FIXTURES[segment]


def test_without_the_plugin_an_inherited_on_still_reads_off(runs):
    plain = runs["plain"]
    assert plain["returncode"] == 0, plain["tail"]
    assert plain["loaded"] is False
    assert plain["outcomes"] == dict.fromkeys(TARGETS, "passed"), plain["tail"]
    assert plain["reads"][ASKS_NOTHING] is False


def test_with_the_plugin_every_test_reads_on_and_the_floor_pins_skip(runs):
    forced = runs["forced"]
    assert forced["returncode"] == 0, forced["tail"]
    assert forced["loaded"] is True
    expected = {**dict.fromkeys(PLUGIN.FLOOR_PINS, "skipped"), ASKS_NOTHING: "passed"}
    expected[ASKS_ON] = "passed"
    assert forced["outcomes"] == expected, forced["tail"]
    assert forced["reads"] == {ASKS_NOTHING: True, ASKS_ON: True}


def test_with_the_plugin_every_floor_keeps_its_order(runs):
    plain, forced = runs["plain"], runs["forced"]
    assert _order(plain), "the recorder saw no fixture of the target test"
    assert _order(forced) == _order(plain)


def test_the_tests_monkeypatch_is_undone_before_the_adoption_pin_floor(runs):
    segment = _segment_holding("_clear_adoption_pin_caches")
    for label in ("plain", "forced"):
        torn = _teardowns(runs[label])
        assert torn.index("monkeypatch") < torn.index(segment), (label, torn)


def test_the_plugin_sets_the_switch_after_the_floor_that_clears_it(runs):
    setups = [name for event, name in runs["forced"]["events"] if event == "setup"]
    assert setups.index("_runtime_fabric_off") < setups.index("_runtime_fabric_forced_on")
    assert setups.index("_floor_monkeypatch") < setups.index("_runtime_fabric_forced_on")


def test_the_report_dir_holds_the_probe_and_every_outcome(runs):
    report_dir = runs["forced"]["report_dir"]
    probe = json.loads((report_dir / "probe-controller.json").read_text(encoding="utf-8"))
    assert probe == {"on": 2, "off": 0}
    rows = (report_dir / "outcomes.tsv").read_text(encoding="utf-8").splitlines()
    assert dict(row.split("\t") for row in rows) == runs["forced"]["outcomes"]


def test_the_plugin_never_asks_for_the_tests_monkeypatch():
    tree = ast.parse(PLUGIN_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            names = [a.arg for a in [*node.args.args, *node.args.kwonlyargs]]
            assert "monkeypatch" not in names, node.name
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "getfixturevalue":
            requested = [a.value for a in node.args if isinstance(a, ast.Constant)]
            assert "monkeypatch" not in requested, ast.unparse(node)


def test_nothing_loads_the_plugin_without_p():
    configs = [ROOT / "conftest.py", ROOT / "setup.cfg", ROOT / "pyproject.toml"]
    configs += sorted((ROOT / "test").glob("conftest*.py"))
    for path in configs:
        assert "ci_runtime_fabric_on" not in path.read_text(encoding="utf-8"), path


def test_every_floor_pin_names_a_test_in_the_switch_module():
    tree = ast.parse((ROOT / SWITCH).read_text(encoding="utf-8"))
    found = {f"{SWITCH}::{node.name}" for node in tree.body if isinstance(node, ast.FunctionDef)}
    for cls in (node for node in tree.body if isinstance(node, ast.ClassDef)):
        found |= {
            f"{SWITCH}::{cls.name}::{node.name}"
            for node in cls.body
            if isinstance(node, ast.FunctionDef)
        }
    assert PLUGIN.FLOOR_PINS <= found


@pytest.mark.parametrize(
    ("nodeid", "expected"),
    [
        ("test/a.py::test_x@grp", "test/a.py::test_x"),
        ("test/a.py::test_x[u@v]", "test/a.py::test_x[u@v]"),
        ("test/a.py::test_x[u@v]@grp", "test/a.py::test_x[u@v]"),
        ("test/a.py::C::test_x", "test/a.py::C::test_x"),
    ],
)
def test_node_id_drops_only_the_xdist_group(nodeid, expected):
    assert PLUGIN.node_id(nodeid) == expected


#: A lane of its own rootdir, run under xdist as the workflow runs the real one: one test
#: that passes, a module that fails to import, one that skips as a whole, one whose
#: setup and teardown fail and one whose every test skips. Its conftest stands in for the rootdir floor the plugin builds on.
MINI_LANE = {
    "pytest.ini": "[pytest]\n",
    "conftest.py": (
        "import pytest\n\n\n@pytest.fixture\ndef _floor_monkeypatch(monkeypatch):\n"
        "    return monkeypatch\n"
    ),
    "test_ok.py": "def test_ok():\n    pass\n",
    "test_broken.py": 'raise ImportError("planted: this module fails to import")\n',
    "test_whole_skip.py": 'import pytest\n\npytest.skip("planted", allow_module_level=True)\n',
    "test_phases.py": (
        "import pytest\n\n\n@pytest.fixture\ndef bad_setup():\n    assert 0\n\n\n"
        "@pytest.fixture\ndef bad_teardown():\n    yield\n    assert 0\n\n\n"
        "def test_setup(bad_setup):\n    pass\n\n\n"
        "def test_teardown(bad_teardown):\n    pass\n"
    ),
    "test_every_skip.py": (
        'import pytest\n\n\n@pytest.mark.skip(reason="planted")\ndef test_skipped():\n' "    pass\n"
    ),
}


def test_a_lane_file_that_runs_no_test_fails_the_comparison(tmp_path):
    """Under xdist a module that fails to import exits 1, the exit of an ordinary red, and
    reports no test: the plugin records it under the file's own id, and ``compare`` fails
    each listed file that ran no test."""
    spec = importlib.util.spec_from_file_location(
        "ci_runtime_fabric_on_lane_e2e_helper", ROOT / "scripts" / "ci_runtime_fabric_on_lane.py"
    )
    assert spec is not None and spec.loader is not None
    lane = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = lane
    spec.loader.exec_module(lane)
    root, report, scratch = tmp_path / "lane", tmp_path / "report", tmp_path / "tmp"
    for path in (root, report, scratch):
        path.mkdir()
    for name, text in MINI_LANE.items():
        (root / name).write_text(text, encoding="utf-8")
    files = sorted(name for name in MINI_LANE if name.startswith("test_"))
    (report / "files.txt").write_text("".join(f"{f}\n" for f in files), encoding="utf-8")
    argv = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-p"]
    argv += ["no:platformdirs", "-q", "-n", "2", "-p", PLUGIN_NAME]
    argv += [f"--rf-on-report-dir={report}", *files]
    proc = subprocess.run(
        argv,
        cwd=root,
        env=_child_env(scratch, scratch, tmp_path / "unused.json"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    tail = (proc.stdout + proc.stderr)[-4000:]
    assert proc.returncode == 1, tail
    rows = (report / "outcomes.tsv").read_text(encoding="utf-8").splitlines()
    assert dict(row.split("\t") for row in rows) == {
        "test_broken.py": "error",
        "test_whole_skip.py": "skipped",
        "test_every_skip.py::test_skipped": "skipped",
        "test_ok.py::test_ok": "passed",
        "test_phases.py::test_setup": "error",
        "test_phases.py::test_teardown": "teardown",
    }, tail
    verdict = lane.compare(report, [], proc.returncode)
    assert verdict.not_run == [
        "test_broken.py (it failed to collect)",
        "test_every_skip.py (1 skipped, none ran)",
        "test_whole_skip.py (it skipped as a whole)",
    ]
    assert verdict.unexplained == [
        "test_broken.py",
        "test_phases.py::test_setup",
        "test_phases.py::test_teardown",
    ]
    assert verdict.probe_errors == [] and verdict.failed
