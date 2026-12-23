"""The switch-on ledger and its two tables are well formed; no run with the switch on needed.

``test/runtime_fabric_on_differs.tsv`` holds one line per test that fails with the switch
on because the behaviour it pins differs on by design, and names the row of
``test/runtime_fabric_on_rows.tsv`` that says how. ``test/runtime_fabric_off_exceptions.tsv``
lists what differs with the switch off, each pinned by a test. This file checks their
shape, and that no line names a ``NEVER_LEDGER`` file: a red in a security, harness-parity
or MCP-statelessness pin is fixed, never explained.

Whether each ledgered test still runs, and still fails on, is the Runtime Fabric On lane's
check (``scripts/ci_runtime_fabric_on_lane.py compare``), not this file's: a test main
renames must not turn this file red. The rest of this file pins that comparison, and
which changes start the lane.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


LANE = _load(
    "ci_runtime_fabric_on_lane_test_helper", ROOT / "scripts" / "ci_runtime_fabric_on_lane.py"
)
LEDGER = LANE.load_ledger()
ROWS = LANE.load_rows()
EXCEPTIONS = LANE.load_exceptions()
ROW_IDS = {row[0] for row in ROWS}


def test_the_rows_are_numbered_from_one_with_every_field_filled():
    assert [row[0] for row in ROWS] == [str(n) for n in range(1, len(ROWS) + 1)]
    for row in ROWS:
        assert all(field.strip() for field in row), row[0]


def test_every_why_says_what_kind_of_difference_it_is():
    for row in ROWS:
        assert row[4].startswith(LANE.WHY_KINDS), (row[0], row[4])


def test_the_exceptions_are_numbered_from_one_with_every_field_filled():
    assert [row[0] for row in EXCEPTIONS] == [str(n) for n in range(1, len(EXCEPTIONS) + 1)]
    for row in EXCEPTIONS:
        assert all(field.strip() for field in row), row[0]


def test_every_ledger_line_names_a_row_that_exists():
    missing = [(line.test_id, line.row) for line in LEDGER if line.row not in ROW_IDS]
    assert not missing


def test_every_ledger_line_has_a_reason_and_a_known_class():
    for line in LEDGER:
        assert line.reason.strip(), line.test_id
        assert line.cls in LANE.CLASSES, (line.test_id, line.cls)


def test_no_ledger_line_names_a_never_ledger_file():
    held = [line.test_id for line in LEDGER if LANE.never_ledger(line.path)]
    assert not held


#: A file split out of a ``NEVER_LEDGER`` pin, and two pins of the same ceilings whose
#: names do not start with one: each is held as the pin it belongs to is.
_SPLIT_SIBLING = "test/test_denied_commands_security_cost.py"
_HELD_BY_NAME = (
    "test/test_sandbox_launcher_symlinked_protected_name.py",
    "test/test_security_denied_commands.py",
)


def _split_siblings() -> list[str]:
    """Every test file whose name is a ``NEVER_LEDGER`` pin's stem followed by ``_``."""
    stems = tuple(Path(path).name[: -len(".py")] + "_" for path in LANE.NEVER_LEDGER)
    return sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "test").glob("test_*.py")
        if path.name.startswith(stems)
    )


def test_a_file_split_out_of_a_never_ledger_pin_is_held_as_the_pin():
    siblings = _split_siblings()
    assert _SPLIT_SIBLING in siblings, "re-point _SPLIT_SIBLING at a split-out pin"
    assert [path for path in siblings if not LANE.never_ledger(path)] == []
    assert all(LANE.never_ledger(path) for path in _HELD_BY_NAME)
    assert not LANE.never_ledger("test/test_denied_commands_securityx.py")
    assert not LANE.never_ledger("test/sub/test_denied_commands_security_cost.py")


def test_the_ledger_is_one_sorted_line_per_test():
    ids = [line.test_id for line in LEDGER]
    assert ids == sorted(set(ids))
    for test_id in ids:
        path, sep, name = test_id.partition("::")
        assert sep and name and path.endswith(".py"), test_id
        assert path.startswith(tuple(root + "/" for root in LANE.TEST_ROOTS)), test_id


def test_every_never_ledger_file_exists():
    assert [path for path in LANE.NEVER_LEDGER if not (ROOT / path).is_file()] == []


@pytest.mark.parametrize(
    "text",
    [
        "test_id\trow\tclass\n",
        "test_id\trow\tclass\treason\ntest/test_a.py::t\t1\tintended_row_ok\n",
    ],
)
def test_a_malformed_ledger_is_refused(tmp_path, text):
    path = tmp_path / "ledger.tsv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        LANE.load_ledger(path)


def _report(
    tmp_path: Path,
    outcomes: dict[str, str],
    probes: dict[str, dict[str, int]],
    files: list[str] | None = None,
) -> Path:
    """A report dir as the workflow leaves it; ``files.txt`` names *files*, by default the
    file of each outcome."""
    rows = "".join(f"{nodeid}\t{outcome}\n" for nodeid, outcome in outcomes.items())
    (tmp_path / "outcomes.tsv").write_text(rows, encoding="utf-8")
    for worker, counts in probes.items():
        (tmp_path / f"probe-{worker}.json").write_text(json.dumps(counts), encoding="utf-8")
    listed = sorted({n.split("::", 1)[0] for n in outcomes}) if files is None else files
    (tmp_path / "files.txt").write_text("".join(f"{f}\n" for f in listed), encoding="utf-8")
    return tmp_path


HELD = "test/test_alpha.py::test_differs_on"
OTHER = "test/test_alpha.py::test_same_on"
GUARDED = f"{LANE.NEVER_LEDGER[0]}::test_a_pin"
ON = {"gw0": {"on": 3, "off": 0}, "controller": {"on": 0, "off": 0}}


def _ledger(*ids: str) -> list[Any]:
    return [LANE.LedgerLine(test_id, "1", "intended_row_ok", "Design: x") for test_id in ids]


def test_compare_passes_when_the_reds_are_the_ledger(tmp_path):
    report = _report(tmp_path, {HELD: "failed", OTHER: "passed", GUARDED: "passed"}, ON)
    verdict = LANE.compare(report, _ledger(HELD), pytest_exit=1)
    assert not verdict.failed, LANE.render(verdict)
    assert "PASS" in LANE.render(verdict)


@pytest.mark.parametrize(
    ("outcomes", "ledger", "field"),
    [
        ({HELD: "failed", OTHER: "error"}, (HELD,), "unexplained"),
        ({HELD: "failed", GUARDED: "failed"}, (HELD,), "never_ledger"),
        ({HELD: "passed"}, (HELD,), "stale"),
        ({HELD: "error", OTHER: "passed"}, (HELD,), "unexplained"),
        ({HELD: "teardown", OTHER: "passed"}, (HELD,), "unexplained"),
        ({OTHER: "passed"}, (HELD,), "absent"),
        ({HELD: "skipped", OTHER: "passed"}, (HELD,), "absent"),
    ],
    ids=[
        "unexplained-red",
        "never-ledger-red",
        "ledgered-but-passed",
        "ledgered-but-error",
        "ledgered-but-teardown",
        "ledgered-but-absent",
        "ledgered-but-skipped",
    ],
)
def test_compare_fails_each_kind_of_mismatch(tmp_path, outcomes, ledger, field):
    verdict = LANE.compare(
        _report(tmp_path, outcomes, ON),
        _ledger(*ledger),
        int(bool({"failed", "error", "teardown"} & set(outcomes.values()))),
    )
    assert verdict.failed
    assert getattr(verdict, field)
    assert "FAIL" in LANE.render(verdict)


def test_the_summary_counts_only_tests_that_reached_an_outcome_as_run(tmp_path):
    outcomes = {
        HELD: "failed",
        OTHER: "passed",
        "test/test_alpha.py::test_skipped": "skipped",
        "test/test_gone.py": "error",
    }
    verdict = LANE.compare(_report(tmp_path, outcomes, ON), _ledger(HELD), pytest_exit=1)
    assert (verdict.ran, verdict.errored, verdict.skipped, verdict.reds) == (2, 1, 1, 2)
    assert "2 tests passed or failed with the switch on; 1 more errored" in LANE.render(verdict)


def test_a_setup_error_is_explained_only_in_a_file_whose_fixture_differs(tmp_path):
    (path,) = LANE.SETUP_REDS
    assert any(line.path == path for line in LANE.load_ledger())
    held = f"{path}::test_x"
    verdict = LANE.compare(_report(tmp_path, {held: "error"}, ON), _ledger(held), pytest_exit=1)
    assert not verdict.failed, LANE.render(verdict)
    torn = LANE.compare(_report(tmp_path, {held: "teardown"}, ON), _ledger(held), pytest_exit=1)
    assert torn.unexplained == [held]


def test_a_ledgered_red_in_a_never_ledger_file_still_fails(tmp_path):
    verdict = LANE.compare(_report(tmp_path, {GUARDED: "failed"}, ON), _ledger(GUARDED))
    assert verdict.never_ledger == [GUARDED]


def test_a_red_in_a_split_out_pin_is_never_ledger(tmp_path):
    red = f"{_SPLIT_SIBLING}::test_a_pin"
    verdict = LANE.compare(_report(tmp_path, {red: "failed"}, ON), _ledger(red))
    assert verdict.never_ledger == [red]
    assert verdict.failed


@pytest.mark.parametrize(
    ("probes", "pytest_exit"),
    [
        ({"gw0": {"on": 3, "off": 1}}, 0),
        ({"gw0": {"on": 0, "off": 0}}, 0),
        ({}, 0),
        (ON, 2),
    ],
    ids=["a-test-read-off", "no-test-read-on", "no-probe", "pytest-interrupted"],
)
def test_compare_fails_a_run_that_was_not_on(tmp_path, probes, pytest_exit):
    report = _report(tmp_path, {HELD: "failed"}, probes)
    verdict = LANE.compare(report, _ledger(HELD), pytest_exit=pytest_exit)
    assert verdict.probe_errors


def test_compare_fails_a_run_with_no_outcomes(tmp_path):
    (tmp_path / "probe-gw0.json").write_text(json.dumps({"on": 1, "off": 0}), encoding="utf-8")
    assert LANE.compare(tmp_path, _ledger(HELD)).failed


BETA = "test/test_beta.py"


@pytest.mark.parametrize(
    ("beta", "why"),
    [
        ({BETA: "error"}, "it failed to collect"),
        ({BETA: "skipped"}, "it skipped as a whole"),
        ({f"{BETA}::test_one": "skipped"}, "1 skipped, none ran"),
        ({}, "0 skipped, none ran"),
    ],
    ids=["collection-error", "module-skipped", "every-test-skipped", "no-outcome"],
)
def test_compare_fails_a_lane_file_that_ran_no_test(tmp_path, beta, why):
    """Under xdist a module that fails to import exits 1, the exit of an ordinary red, and
    no test of its file reports: only the file list can say it never ran."""
    outcomes = {OTHER: "passed", **beta}
    report = _report(tmp_path, outcomes, ON, files=["test/test_alpha.py", BETA])
    verdict = LANE.compare(report, _ledger(), pytest_exit=1 if beta.get(BETA) else 0)
    assert verdict.not_run == [f"{BETA} ({why})"]
    assert verdict.failed and "A lane file that ran no test" in LANE.render(verdict)
    assert not LANE.compare(report, _ledger(), 0, all_skip={BETA: "Windows only"}).not_run


def test_a_module_that_fails_to_collect_is_a_red_of_its_file(tmp_path):
    guarded = LANE.NEVER_LEDGER[0]
    verdict = LANE.compare(_report(tmp_path, {OTHER: "passed", guarded: "error"}, ON), [], 1)
    assert verdict.never_ledger == [guarded]
    assert verdict.not_run == [f"{guarded} (it failed to collect)"]


def test_an_all_skip_row_whose_file_runs_a_test_fails(tmp_path):
    report = _report(tmp_path, {OTHER: "passed"}, ON)
    verdict = LANE.compare(report, _ledger(), 0, all_skip={"test/test_alpha.py": "Mac only"})
    assert verdict.skip_runs == ["test/test_alpha.py (1 ran; row: Mac only)"]
    assert verdict.failed


def test_compare_fails_an_exit_1_with_no_red(tmp_path):
    verdict = LANE.compare(_report(tmp_path, {OTHER: "passed"}, ON), _ledger(), pytest_exit=1)
    assert verdict.probe_errors == ["pytest exited 1 but no outcome is a red"]


def test_compare_fails_a_report_with_no_file_list(tmp_path):
    report = _report(tmp_path, {OTHER: "passed"}, ON)
    (report / "files.txt").unlink()
    verdict = LANE.compare(report, _ledger(), pytest_exit=0)
    assert any("no files.txt" in error for error in verdict.probe_errors)


def test_no_lane_file_may_skip_every_test_without_a_listed_reason():
    """``ALL_SKIP`` is the only way a lane file may run no test, and each row says why."""
    assert all(path.startswith(LANE.TEST_ROOTS) and why for path, why in LANE.ALL_SKIP.items())


def test_the_lane_runs_the_never_ledger_files_and_every_ledgered_file():
    files = set(LANE.lane_files())
    assert set(LANE.NEVER_LEDGER) <= files
    assert set(_split_siblings()) | set(_HELD_BY_NAME) <= files
    assert {line.path for line in LEDGER if (ROOT / line.path).is_file()} <= files
    assert "test/test_runtime_fabric_switch.py" in files


@pytest.mark.parametrize(
    ("changed", "run"),
    [
        (["src/kiro_crew/acp/chat_runtime_sharing_fabric.py"], True),
        (["src/kiro_crew/acp/kas_agents.py"], True),
        (["test/runtime_fabric_on_differs.tsv"], True),
        (["test/runtime_fabric_guard_data.py"], True),
        (["test/test_sandbox_governance_mask.py"], True),
        (["conftest.py"], True),
        ([LANE.WORKFLOW], True),
        (["docs/README.md", "website/src/main.tsx"], False),
        ([], False),
    ],
)
def test_scope_runs_the_lane_for_what_it_covers(changed, run):
    assert LANE.scope(changed) is run


def test_scope_runs_the_lane_when_a_ledgered_file_is_deleted(monkeypatch):
    """Its rows then name tests that never run, which only the lane reports."""
    gone = "test/test_deleted_since.py"
    ledger = _ledger(f"{gone}::test_x")
    assert not (ROOT / gone).exists()
    monkeypatch.setattr(LANE, "load_ledger", lambda _path=None: ledger)
    assert LANE.scope([gone]) is True
