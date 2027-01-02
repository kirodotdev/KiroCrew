"""Contract tests for scripts/ci_test_selection_enforce.py and its steps in ci.yml.

Pinned:

* OFF BY DEFAULT -- the step that decides runs only while the repository
  variable TEST_SELECTION is `enforce`, or on a pull request with the label
  `ci-affected-tests`; without both every shard input is the one the run has
  without it.
* EVERY OTHER CASE KEEPS TODAY'S SCOPE -- a push, merge group or schedule, a
  pull request into another branch than main, the
  `ci-full-run` and `main-red-fix` labels, a docs-only, frontend-only or leaf
  run, a verdict not uploaded, missing, unreadable or `full`, a diff adding a
  module under `src/`, a verdict that leaves nothing out, parts that are not the
  verdict's, and a selected file whose name the targets file cannot carry.
* ONE LIST -- a selected run's shards run the verdict's tiers minus its skipped
  files, of those the checkout has, without the tests its parts leave out, with
  the digest scripts/ci_file_shards.py checks, coverage off.
* AS MANY SHARDS AS THE TESTS ARE WORTH -- by the measured seconds of each system.
"""

from __future__ import annotations

import json
import os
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
    "partly": ["test/test_linked.py"],
    "covered": {"added_test": 1, "added_source": 0},
    "windows": {
        "verdict": "select",
        "reason": None,
        "run": ["test/test_changed.py", "test/test_linked.py"],
        "partly": [],
    },
}
PARTS: dict[str, Any] = {
    "linux": {"test/test_linked.py": {"share": 0.25, "skip": ["test_b", "test_a[1]"]}},
    "windows": {},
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
WINDOWS_RUN = ("test/test_changed.py", "test/test_linked.py")
SUMMARY = (
    "verdict select, 3 of 5 test files run, 1 of them in part, on 1 Linux shard(s); "
    "Windows: 2 files on 1"
)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A checkout holding every file the verdict names, each of 100 measured seconds."""
    root = tmp_path / "checkout"
    for name in [*RUN, *VERDICT["would_skip"], *enforce.WEIGHTS.values()]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    weigh(root, 100)
    return root


def weigh(root: Path, seconds: float) -> None:
    for name in enforce.WEIGHTS.values():
        lines = "".join(f"{seconds} {test}\n" for test in RUN)
        (root / name).write_text(f"# seconds path\n{lines}", encoding="utf-8")


def _write(tmp_path: Path, verdict: object, parts: object = PARTS) -> Path:
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps(verdict), encoding="utf-8")
    (tmp_path / "parts.json").write_text(json.dumps(parts), encoding="utf-8")
    return path


def decide(path: Path, checkout: Path, change: dict[str, str] | None = None) -> enforce.Decision:
    return enforce.decide({**ENV, **(change or {})}, path, path.with_name("parts.json"), checkout)


def test_a_select_verdict_runs_every_tier_but_the_skipped_files(
    tmp_path: Path, checkout: Path
) -> None:
    decision = decide(_write(tmp_path, VERDICT), checkout)
    assert decision.selected and decision.summary == SUMMARY
    assert decision.linux == enforce.Scope(RUN, PARTS["linux"], 1)
    assert decision.windows == enforce.Scope(WINDOWS_RUN, {}, 1)


def test_the_digest_is_the_one_the_shards_check() -> None:
    parts = ci_file_shards.parse_skips(json.dumps(PARTS["linux"]))
    assert enforce.targets_digest(RUN, PARTS["linux"]) == ci_file_shards.targets_digest(RUN, parts)
    assert enforce.targets_digest(RUN, {}) == ci_file_shards.targets_digest(RUN)
    assert enforce.targets_digest(RUN, {}) != enforce.targets_digest(RUN, PARTS["linux"])


def test_the_label_selects_without_the_variable(tmp_path: Path, checkout: Path) -> None:
    labels = {"LABELS": json.dumps(["area: ci", enforce.OPT_IN_LABEL]), "TEST_SELECTION": ""}
    assert decide(_write(tmp_path, VERDICT), checkout, labels).selected
    # A label that asks for the full suite goes before it.
    both = {**labels, "LABELS": json.dumps([enforce.OPT_IN_LABEL, "ci-full-run"])}
    assert not decide(_write(tmp_path, VERDICT), checkout, both).selected


@pytest.mark.parametrize(
    "seconds,linux,windows",
    # Linux runs two files whole and a quarter of the third, Windows two whole files. No shard
    # is started without a file.
    [(0, 1, 1), (265, 1, 1), (266, 2, 1), (300, 2, 2), (5000, 3, 2)],
)
def test_the_shards_follow_the_seconds_the_tests_take(
    tmp_path: Path, checkout: Path, seconds: float, linux: int, windows: int
) -> None:
    weigh(checkout, seconds)
    decision = decide(_write(tmp_path, VERDICT), checkout)
    assert (decision.linux.shards, decision.windows.shards) == (linux, windows)
    outputs = decision.outputs
    assert json.loads(outputs["shard_groups"]) == list(range(1, linux + 1))
    assert outputs["windows_shard_count"] == str(windows)
    # Never more than a full run has.
    many, weights = [f"test/test_{n}.py" for n in range(99)], checkout / enforce.WEIGHTS["linux"]
    assert enforce.shard_count(many, {}, weights) == (enforce.SHARDS if seconds >= 265 else 1)


def test_windows_runs_in_full_when_its_block_says_so(tmp_path: Path, checkout: Path) -> None:
    full = {"verdict": "full", "reason": "the diff touches it", "run": [], "partly": []}
    decision = decide(_write(tmp_path, {**VERDICT, "windows": full}), checkout)
    assert decision.selected and decision.windows == enforce.Scope()
    assert decision.summary.endswith("Windows: the full suite")
    assert {decision.outputs[f"windows_{name}"] for name in enforce.OUTPUTS} == {""}


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"TEST_SELECTION": ""}, "the TEST_SELECTION variable is not enforce and there is no"),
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
    decision = decide(_write(tmp_path, VERDICT), checkout, change)
    assert not decision.selected
    assert reason in decision.summary
    assert decision.linux == decision.windows == enforce.Scope()


@pytest.mark.parametrize(
    "verdict,parts,reason",
    [
        ({**VERDICT, "verdict": "full", "reason": "bundle_stale: 4 days"}, PARTS, "verdict full"),
        ({**VERDICT, "covered": {"added_source": 1}}, PARTS, "adds a module under src/"),
        (
            {**VERDICT, "would_skip": [], "partly": []},
            {**PARTS, "linux": {}},
            "leaves no test out",
        ),
        ({**VERDICT, "tiers": "A"}, PARTS, "cannot be used (AttributeError"),
        ({**VERDICT, "tiers": {"A": [1]}}, PARTS, "cannot be used (ValueError"),
        ({**VERDICT, "windows": None}, PARTS, "cannot be used (TypeError"),
        (["select"], PARTS, "cannot be used (ValueError"),
        # Parts of another verdict, of no system, or none at all.
        (VERDICT, {"linux": {}, "windows": {}}, "the parts do not belong to this verdict"),
        (VERDICT, {}, "cannot be used (KeyError"),
        (VERDICT, [], "cannot be used (ValueError"),
    ],
)
def test_a_verdict_that_cannot_narrow_the_run_keeps_todays_scope(
    tmp_path: Path, checkout: Path, verdict: object, parts: object, reason: str
) -> None:
    decision = decide(_write(tmp_path, verdict, parts), checkout)
    assert not decision.selected
    assert reason in decision.summary


def test_no_verdict_or_a_broken_one_keeps_todays_scope(tmp_path: Path, checkout: Path) -> None:
    absent = decide(tmp_path / "absent.json", checkout)
    assert "cannot be used (FileNotFoundError" in absent.summary
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert "cannot be used (JSONDecodeError" in decide(broken, checkout).summary


def test_a_file_the_verdict_names_but_the_checkout_lacks_is_left_out(
    tmp_path: Path, checkout: Path
) -> None:
    # `--file-shard-targets` refuses a name that is not there.
    stale = {
        **VERDICT,
        "tiers": {**VERDICT["tiers"], "A": [*VERDICT["tiers"]["A"], "test/test_gone.py"]},
    }
    path = _write(tmp_path, stale)
    assert decide(path, checkout).linux.files == RUN
    # With none of the files to run left in the checkout, nothing is selected.
    for name in RUN:
        (checkout / name).unlink()
    assert not decide(path, checkout).selected


def test_the_step_writes_its_outputs_once_and_never_fails(tmp_path: Path, checkout: Path) -> None:
    output = tmp_path / "output"
    path = _write(tmp_path, VERDICT)
    env = {**ENV, "GITHUB_OUTPUT": str(output)}
    assert enforce.main(["decide", str(path)], env, checkout) == 0
    assert output.read_text(encoding="utf-8").splitlines() == [
        "test_selection=select",
        f"selected_sha256={enforce.targets_digest(RUN, PARTS['linux'])}",
        "shard_groups=[1]",
        "shard_count=1",
        "windows_test_selection=select",
        f"windows_selected_sha256={enforce.targets_digest(WINDOWS_RUN, {})}",
        "windows_shard_groups=[1]",
        "windows_shard_count=1",
        f"selection_summary={SUMMARY}",
    ]
    output.unlink()
    assert enforce.main(["decide", str(tmp_path / "absent.json")], env, checkout) == 0
    lines = output.read_text(encoding="utf-8").splitlines()
    assert [line.partition("=")[2] for line in lines[:-1]] == [""] * 8


@pytest.mark.parametrize("system", ["linux", "windows"])
def test_each_shard_lists_what_the_step_published_the_digest_of(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str], system: str
) -> None:
    path, skips = _write(tmp_path, VERDICT), tmp_path / "skips.json"
    arguments = ["--system", system, "--skips", str(skips)]
    assert enforce.main(["list", str(path), *arguments], {}, checkout) == 0
    (tmp_path / "targets.txt").write_text(capsys.readouterr().out, encoding="utf-8")
    # Read back by the plugin the shard hands both files to.
    targets = ci_file_shards.read_targets(tmp_path / "targets.txt", checkout)
    names = [target.relative_to(checkout).as_posix() for target in targets]
    parts = ci_file_shards.read_skips(skips, names)
    prefix = "" if system == "linux" else "windows_"
    published = decide(path, checkout).outputs[f"{prefix}selected_sha256"]
    assert ci_file_shards.targets_digest(names, parts) == published
    assert enforce.main(["list", str(tmp_path / "absent.json"), *arguments], {}, checkout) == 1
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


# Windows refuses a control character or a double quote in a file name.
TO = ("--skips", os.devnull)
windows_names = pytest.mark.skipif(sys.platform == "win32", reason="names Windows refuses")


@windows_names
@pytest.mark.parametrize("name", UNLISTABLE, ids=ascii)
def test_a_selected_name_one_line_cannot_carry_keeps_todays_scope(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    path = _with_tier_file(tmp_path, checkout, name)
    decision = decide(path, checkout)
    assert not decision.selected
    assert "a selected test file's name cannot be listed" in decision.summary
    assert decision.linux.files == ()
    assert enforce.main(["list", str(path), *TO], {}, checkout) == 1
    assert capsys.readouterr().out == ""


@windows_names
@pytest.mark.parametrize("name", LISTABLE, ids=ascii)
def test_every_listed_name_reaches_the_shard_as_it_is(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    path = _with_tier_file(tmp_path, checkout, name)
    decision = decide(path, checkout)
    assert decision.selected and name in decision.linux.files
    assert enforce.main(["list", str(path), *TO], {}, checkout) == 0
    targets = tmp_path / "targets.txt"
    targets.write_text(capsys.readouterr().out, encoding="utf-8")
    read = ci_file_shards.read_targets(targets, checkout)
    assert read == tuple(checkout / file for file in decision.linux.files)


# -- the workflow wiring ----------------------------------------------------

SELECTED_OUTPUTS = enforce.Decision(
    True,
    "two shards each",
    enforce.Scope(("test/test_a.py",), {}, 2),
    enforce.Scope(("test/test_a.py",), {}, 2),
).outputs


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]


def _step(job: dict[str, Any], name: str) -> dict[str, Any]:
    (step,) = [s for s in job["steps"] if s.get("name") == name]
    return step


def test_the_decision_runs_only_with_the_variable_or_the_label() -> None:
    changes = _jobs()["changes"]
    step = _step(changes, "Decide test selection")
    assert step["if"] == (
        f"vars.TEST_SELECTION == '{enforce.ENFORCE}' || "
        f"contains(github.event.pull_request.labels.*.name, '{enforce.OPT_IN_LABEL}')"
    )
    assert step["continue-on-error"] is True
    assert step["run"].startswith("python3 scripts/ci_test_selection_enforce.py decide ")
    # Every output reaches the shards under its own name.
    written = enforce.Decision(False, "").outputs
    for output in written:
        assert changes["outputs"][output] == "${{ steps.selection.outputs." + output + " }}"


@pytest.mark.parametrize(
    "job,prefix,reduced",
    [
        ("backend-test", "", "reduced_sha256"),
        ("backend-test-windows", "windows_", "reduced_windows_sha256"),
    ],
)
def test_a_shard_follows_the_decision_and_else_runs_as_without_it(
    job: str, prefix: str, reduced: str
) -> None:
    shard = _jobs()[job]
    outputs = "needs.changes.outputs."
    off = {outputs + name: "" for name in enforce.Decision(False, "").outputs}
    on = {**off, **{outputs + name: value for name, value in SELECTED_OUTPUTS.items()}}
    group, count = shard["strategy"]["matrix"]["group"], shard["env"]["SHARD_COUNT"]
    assert _evaluate(group, off) == list(range(1, enforce.SHARDS + 1))
    assert _evaluate(count, off) == enforce.SHARDS
    assert _evaluate(group, on) == [1, 2] and _evaluate(count, on) == "2"
    download = _step(shard, "Download the test selection")
    assert _evaluate(download["if"], off) is False and _evaluate(download["if"], on) is True
    assert download["with"]["pattern"] == "test-selection-*"
    assert download["with"]["merge-multiple"] is True

    scope, run = (
        next(s for s in shard["steps"] if str(s.get("name", "")).startswith(name))
        for name in ("Select test scope", "Run tests (")
    )
    assert scope["env"]["TEST_SELECTION"] == "${{ " + outputs + prefix + "test_selection }}"
    chosen = scope["run"].split('if [ "$TEST_SELECTION" = "select" ]; then')[1].split("\nfi")[0]
    system = "windows" if prefix else "linux"
    assert "ci_test_selection_enforce.py list " in chosen and f"--system {system} " in chosen
    # It lists the run's tests or fails: the others leave this shard its share of them.
    assert "exit 1" in chosen and "reduced=false" not in chosen
    assert 'echo "selected=true" >> "$GITHUB_OUTPUT"' in chosen
    # `reduced` keeps coverage off and every step of a full shard out.
    assert 'echo "reduced=true" >> "$GITHUB_OUTPUT"' in chosen

    assert run["env"]["REDUCED_SHA256"] == "${{ " + outputs + reduced + " }}"
    assert run["env"]["SELECTED_SHA256"] == "${{ " + outputs + prefix + "selected_sha256 }}"
    arm = run["run"].split('if [ "$SELECTED" = "true" ]; then')[1].split('\nif [ "$REDUCED"')[0]
    for option in (
        "--no-cov",
        '--file-shard-targets="$TARGETS_FILE"',
        '--file-shard-skips="$RUNNER_TEMP/backend-skips.json"',
        '--file-shard-targets-sha256="$SELECTED_SHA256"',
    ):
        assert option in arm, option


def test_coverage_is_judged_only_on_a_run_that_measured_it() -> None:
    jobs = _jobs()
    assert "needs.changes.outputs.test_selection != 'select'" in jobs["coverage-combine"]["if"]
    gate = _step(jobs["coverage-gate"], "Require upstream coverage jobs to have succeeded")
    assert gate["env"]["TEST_SELECTION"] == "${{ needs.changes.outputs.test_selection }}"
    assert 'elif [ "$TEST_SELECTION" = "select" ]; then' in gate["run"]
    # Nothing combines what these two would measure, and their uploads would be an error.
    for name in ("backend-test-ipv6", "backend-test-kernel-lock-owner"):
        steps = jobs[name]["steps"]
        measure = next(s for s in steps if "--cov=kiro_crew" in str(s.get("run")))
        assert measure["env"]["TEST_SELECTION"] == gate["env"]["TEST_SELECTION"], name
        assert '[ "$TEST_SELECTION" != "select" ]' in measure["run"], name
        kept = [s for s in steps if str(s.get("name")).startswith(("Stage ", "Upload "))]
        assert len(kept) >= 2, name
        for step in kept:
            if "overage" in step["name"]:
                assert "needs.changes.outputs.test_selection != 'select'" in step["if"], step
