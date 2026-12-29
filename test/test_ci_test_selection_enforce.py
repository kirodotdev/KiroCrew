"""Contract tests for scripts/ci_test_selection_enforce.py and its steps in ci.yml.

Pinned:

* OFF BY DEFAULT -- the step that decides runs only while the repository
  variable TEST_SELECTION is `enforce`; with it off every shard input is the
  one the run has without it.
* EVERY OTHER CASE KEEPS TODAY'S SCOPE -- a push, merge group or schedule, a
  pull request into another branch than main, the
  `ci-full-run` and `main-red-fix` labels, a docs-only, frontend-only or leaf
  run, a verdict not uploaded, missing, unreadable or `full`, a diff adding a
  module under `src/`, a verdict that skips nothing, and a selected file whose
  name the targets file cannot carry.
* ONE LIST -- a selected run's shards run the verdict's tiers minus its skipped
  files, of those the checkout has, with the digest scripts/ci_file_shards.py
  checks, coverage off.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_ci_additional_fleet_routes import _evaluate

from scripts import ci_file_shards
from scripts import ci_test_selection_enforce as enforce

ROOT = Path(__file__).resolve().parents[1]

VERDICT: dict[str, Any] = {
    "schema": 1,
    "verdict": "select",
    "reason": None,
    "tiers": {
        "A": ["test/test_guard.py", "test/test_changed.py"],
        "B": ["test/test_linked.py"],
        "G": ["test/test_far_a.py", "test/test_far_b.py"],
    },
    "would_skip": ["test/test_far_a.py", "test/test_far_b.py"],
    "covered": {},
}
ENV = {
    "TEST_SELECTION": "enforce",
    "EVENT_NAME": "pull_request",
    "BASE_BRANCH": "main",
    "LABELS": json.dumps(["area: ci"]),
    "DOCS_ONLY": "false",
    "ONLY_FRONTEND": "false",
    "LEAF_TESTS": "false",
    "VERDICT_UPLOAD": "success",
}
RUN = ("test/test_changed.py", "test/test_guard.py", "test/test_linked.py")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A checkout holding every file the verdict names."""
    root = tmp_path / "checkout"
    for name in [*RUN, *VERDICT["would_skip"]]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    return root


def _write(tmp_path: Path, verdict: object) -> Path:
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps(verdict), encoding="utf-8")
    return path


def test_a_select_verdict_runs_every_tier_but_the_skipped_files(
    tmp_path: Path, checkout: Path
) -> None:
    decision = enforce.decide(ENV, _write(tmp_path, VERDICT), checkout)
    assert decision.selected
    assert decision.files == RUN
    assert decision.summary == "verdict select, 2 of 5 test files skipped"
    assert decision.digest == ci_file_shards.targets_digest(RUN)


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"TEST_SELECTION": ""}, "the TEST_SELECTION variable is not enforce"),
        ({"TEST_SELECTION": "shadow"}, "the TEST_SELECTION variable is not enforce"),
        ({"EVENT_NAME": "push"}, "a push run never selects"),
        ({"EVENT_NAME": "merge_group"}, "a merge_group run never selects"),
        ({"EVENT_NAME": "schedule"}, "a schedule run never selects"),
        ({"BASE_BRANCH": "release/1.0"}, "this pull request is not into main"),
        ({"LABELS": json.dumps(["ci-full-run"])}, "the ci-full-run label runs the full suite"),
        ({"LABELS": json.dumps(["main-red-fix"])}, "the main-red-fix label runs the full suite"),
        ({"DOCS_ONLY": "true"}, "this run takes the docs-only scope"),
        ({"ONLY_FRONTEND": "true"}, "this run takes the frontend-only scope"),
        ({"LEAF_TESTS": "true"}, "this run takes the leaf-test scope"),
        ({"VERDICT_UPLOAD": "failure"}, "the verdict was not uploaded"),
        ({"VERDICT_UPLOAD": ""}, "the verdict was not uploaded"),
    ],
)
def test_each_case_the_body_names_keeps_todays_scope(
    tmp_path: Path, checkout: Path, change: dict[str, str], reason: str
) -> None:
    decision = enforce.decide({**ENV, **change}, _write(tmp_path, VERDICT), checkout)
    assert not decision.selected
    assert reason in decision.summary
    assert decision.files == () and decision.digest == ""


@pytest.mark.parametrize(
    "verdict,reason",
    [
        (
            {**VERDICT, "verdict": "full", "reason": "bundle_stale: built 4 days before"},
            "verdict full",
        ),
        ({**VERDICT, "verdict": "full", "reason": "fallback: conftest.py"}, "verdict full"),
        (
            {**VERDICT, "covered": {"added_source": ["kiro_crew.new_module"]}},
            "adds a module under src/",
        ),
        ({**VERDICT, "would_skip": []}, "skips no test file"),
        ({**VERDICT, "tiers": "A"}, "cannot be read (ValueError)"),
        ({**VERDICT, "tiers": {"A": [1]}}, "cannot be read (ValueError)"),
        (["select"], "cannot be read (ValueError)"),
    ],
)
def test_a_verdict_that_cannot_narrow_the_run_keeps_todays_scope(
    tmp_path: Path, checkout: Path, verdict: object, reason: str
) -> None:
    decision = enforce.decide(ENV, _write(tmp_path, verdict), checkout)
    assert not decision.selected
    assert reason in decision.summary


def test_no_verdict_or_a_broken_one_keeps_todays_scope(tmp_path: Path, checkout: Path) -> None:
    absent = enforce.decide(ENV, tmp_path / "absent.json", checkout)
    assert "cannot be read (FileNotFoundError)" in absent.summary
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert "cannot be read (JSONDecodeError)" in enforce.decide(ENV, broken, checkout).summary


def test_a_file_the_bundle_names_but_the_checkout_lacks_is_left_out(
    tmp_path: Path, checkout: Path
) -> None:
    # The guard tier comes from a bundle up to three days old: a guard file
    # deleted since then must not reach --file-shard-targets, which refuses it.
    stale = {
        **VERDICT,
        "tiers": {**VERDICT["tiers"], "A": [*VERDICT["tiers"]["A"], "test/test_gone.py"]},
    }
    stale["would_skip"] = [*VERDICT["would_skip"], "test/test_gone_too.py"]
    decision = enforce.decide(ENV, _write(tmp_path, stale), checkout)
    assert decision.files == RUN
    assert decision.summary == "verdict select, 2 of 5 test files skipped"
    # With none of the files to run left in the checkout, nothing is selected.
    for name in RUN:
        (checkout / name).unlink()
    assert not enforce.decide(ENV, _write(tmp_path, stale), checkout).selected


def test_the_step_writes_its_outputs_once_and_never_fails(tmp_path: Path, checkout: Path) -> None:
    output = tmp_path / "output"
    path = _write(tmp_path, VERDICT)
    env = {**ENV, "GITHUB_OUTPUT": str(output)}
    assert enforce.main(["decide", str(path)], env, checkout) == 0
    assert output.read_text(encoding="utf-8").splitlines() == [
        "test_selection=select",
        f"selected_sha256={ci_file_shards.targets_digest(RUN)}",
        "selection_summary=verdict select, 2 of 5 test files skipped",
    ]
    output.unlink()
    assert enforce.main(["decide", str(tmp_path / "absent.json")], env, checkout) == 0
    lines = output.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["test_selection=", "selected_sha256="]


def test_each_shard_lists_the_files_whose_digest_the_step_published(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, VERDICT)
    assert enforce.main(["list", str(path)], {}, checkout) == 0
    listed = capsys.readouterr().out.splitlines()
    assert tuple(listed) == RUN
    assert ci_file_shards.targets_digest(listed) == enforce.decide(ENV, path, checkout).digest
    assert enforce.main(["list", str(tmp_path / "absent.json")], {}, checkout) == 1
    assert capsys.readouterr().out == ""


# A selected file whose name `read_targets` would cut (`str.splitlines`) or change
# (its strip, or reading it as a path) cannot travel one per line.
UNLISTABLE = (
    "test/test_new\nline.py",
    "test/test_carriage\rreturn.py",
    "test/test_crlf\r\nname.py",
    "test/test_vt\x0bname.py",
    "test/test_ff\x0cname.py",
    "test/test_fs\x1cname.py",
    "test/test_nel\x85name.py",
    "test/test_ls\u2028name.py",
    "test/test_ps\u2029name.py",
    "test/test_changed.py\n",
    " test/test_lead.py",
    "test//test_double.py",
    "./test/test_dot.py",
    "test/./test_dot.py",
)
# Names that stay one line reach pytest as they are.
LISTABLE = (
    "test/ lead/test_space.py",
    "test/test_sp ace.py",
    'test/test_say"hi".py',
    "test/test_café.py",
    "test/test_tab\tname.py",
)


def _with_tier_file(tmp_path: Path, checkout: Path, name: str) -> Path:
    (checkout / name).parent.mkdir(parents=True, exist_ok=True)
    (checkout / name).write_text("", encoding="utf-8")
    tiers = {**VERDICT["tiers"], "A": [*VERDICT["tiers"]["A"], name]}
    return _write(tmp_path, {**VERDICT, "tiers": tiers})


# Windows refuses a control character or a double quote in a file name, and selection
# runs only on Linux.
windows_names = pytest.mark.skipif(sys.platform == "win32", reason="names Windows refuses")


@windows_names
@pytest.mark.parametrize("name", UNLISTABLE, ids=ascii)
def test_a_selected_name_one_line_cannot_carry_keeps_todays_scope(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    path = _with_tier_file(tmp_path, checkout, name)
    decision = enforce.decide(ENV, path, checkout)
    assert not decision.selected
    assert "a selected test file's name cannot be listed" in decision.summary
    assert decision.files == () and decision.digest == ""
    assert enforce.main(["list", str(path)], {}, checkout) == 1
    assert capsys.readouterr().out == ""


@windows_names
@pytest.mark.parametrize("name", LISTABLE, ids=ascii)
def test_every_listed_name_reaches_the_shard_as_it_is(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    path = _with_tier_file(tmp_path, checkout, name)
    decision = enforce.decide(ENV, path, checkout)
    assert decision.selected and name in decision.files
    assert enforce.main(["list", str(path)], {}, checkout) == 0
    targets = tmp_path / "targets.txt"
    targets.write_text(capsys.readouterr().out, encoding="utf-8")
    read = ci_file_shards.read_targets(targets, checkout)
    assert read == tuple(checkout / file for file in decision.files)


# -- the workflow wiring ----------------------------------------------------


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]


def _step(job: dict[str, Any], name: str) -> dict[str, Any]:
    (step,) = [s for s in job["steps"] if s.get("name") == name]
    return step


def test_the_decision_runs_only_while_the_variable_is_enforce() -> None:
    changes = _jobs()["changes"]
    step = _step(changes, "Decide test selection")
    assert step["if"] == "vars.TEST_SELECTION == 'enforce'"
    assert step["continue-on-error"] is True
    assert step["run"].startswith("python3 scripts/ci_test_selection_enforce.py decide ")
    for output in ("test_selection", "selected_sha256", "selection_summary"):
        assert changes["outputs"][output] == "${{ steps.selection.outputs." + output + " }}"


def test_with_the_variable_off_every_shard_input_is_todays() -> None:
    jobs = _jobs()
    shard = jobs["backend-test"]
    off = {
        "needs.changes.outputs.test_selection": "",
        "needs.changes.outputs.selected_sha256": "",
        "needs.changes.outputs.reduced_sha256": "abc",
    }
    download = _step(shard, "Download the test-selection verdict")
    assert download["if"] == "needs.changes.outputs.test_selection == 'select'"
    assert _evaluate(download["if"], off) is False
    run = next(s for s in shard["steps"] if str(s.get("name", "")).startswith("Run tests (shard"))
    # The reduced digest is read as it is today; the selected one only fills in
    # when the `changes` job published it, which it does only under `enforce`.
    assert run["env"]["REDUCED_SHA256"] == "${{ needs.changes.outputs.reduced_sha256 }}"
    assert run["env"]["SELECTED_SHA256"] == "${{ needs.changes.outputs.selected_sha256 }}"
    assert _evaluate(run["env"]["SELECTED_SHA256"], off) == ""
    assert '--file-shard-targets-sha256="${SELECTED_SHA256:-$REDUCED_SHA256}"' in run["run"]
    scope = _step(shard, "Select test scope")
    selected = scope["run"].split('if [ "$TEST_SELECTION" = "select" ]; then')[1]
    selected = selected.split('if [ "$ONLY_FRONTEND" != "true" ]; then')[0]
    # A selected run takes the reduced arm: coverage off, the list and its digest.
    assert "scripts/ci_test_selection_enforce.py list " in selected
    assert 'echo "reduced=true" >> "$GITHUB_OUTPUT"' in selected
    assert "needs.changes.outputs.test_selection != 'select'" in jobs["coverage-combine"]["if"]
    gate = _step(jobs["coverage-gate"], "Require upstream coverage jobs to have succeeded")
    assert gate["env"]["TEST_SELECTION"] == "${{ needs.changes.outputs.test_selection }}"
    assert 'elif [ "$TEST_SELECTION" = "select" ]; then' in gate["run"]
