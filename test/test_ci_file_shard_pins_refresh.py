"""scripts/ci_file_shard_pins_refresh.py against a recorded GitHub API.

The fake ``gh api`` maps each request path to its response bytes, so a test says
which runs exist, which of them qualify and what each one measured, and can
count the requests the refresh made.
"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml
from ci_shards_helpers import full_run_shards

from scripts import ci_file_shard_pins_refresh as refresh
from scripts.ci_file_shard_pins import DEFAULT_OUT, pin_lines
from scripts.ci_file_shards import DEFAULT_WEIGHTS, read_pins, read_weights

ROOT = Path(__file__).resolve().parents[1]
REPO = "example/repo"
RUN_LIST = (
    f"repos/{REPO}/actions/workflows/ci.yml/runs?event=pull_request&status=success&per_page=100"
)
# Equal weights: a plan puts eight files on each shard and evens them exactly.
FILES = [f"test/test_f{i:02d}.py" for i in range(64)]


def _zip(records: list[dict]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("gw0.jsonl", "".join(json.dumps(record) + "\n" for record in records))
    return buffer.getvalue()


class FakeApi:
    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.responses: dict[str, bytes] = {}
        self.calls: list[str] = []

    def add_run(
        self,
        run_id,
        seconds,
        *,
        platform="linux",
        repo=REPO,
        attempt=1,
        fleet=True,
        full=True,
        shards=8,
    ):
        self.runs.append(
            {"id": run_id, "run_attempt": attempt, "head_repository": {"full_name": repo}}
        )
        label = f"codebuild-kirocrew-gha-{platform}-1-1 instance-size:large"
        full_suite = "success" if full else "skipped"
        run_step, full_suite_step = refresh.STEPS[platform]
        jobs = [
            {
                "labels": [label if fleet else "ubuntu-latest"],
                "steps": [
                    {"name": full_suite_step, "conclusion": full_suite},
                    {"name": f"{run_step}{shard}/{shards})", "conclusion": "success"},
                ],
            }
            for shard in range(1, shards + 1)
        ]
        # A shard job of the other platform is not one of this platform's shards.
        (other,) = set(refresh.STEPS) - {platform}
        jobs.append(
            {
                "labels": [f"codebuild-kirocrew-gha-{other}-1-1"],
                "steps": [{"name": f"{refresh.STEPS[other][0]}1/8)", "conclusion": "success"}],
            }
        )
        base = f"repos/{REPO}/actions"
        self.responses[f"{base}/runs/{run_id}/jobs?filter=latest&per_page=100"] = json.dumps(
            {"jobs": jobs}
        ).encode()
        artifacts = []
        for shard in range(1, shards + 1):
            artifacts.append(
                {
                    "name": f"{platform}-pytest-progress-{shard}",
                    "id": run_id * 10 + shard,
                    "expired": False,
                }
            )
            # Shard 1 carries every file's records; a run's seconds are summed over all shards.
            records = [
                {"event": "phase_end", "module": name, "phase": "call", "elapsed": value}
                for name, value in seconds.items()
            ]
            self.responses[f"{base}/artifacts/{run_id * 10 + shard}/zip"] = _zip(
                records if shard == 1 else []
            )
        self.responses[f"{base}/runs/{run_id}/artifacts?per_page=100"] = json.dumps(
            {"artifacts": artifacts}
        ).encode()

    def __call__(self, path: str) -> bytes:
        self.calls.append(path)
        if path == RUN_LIST:
            return json.dumps({"workflow_runs": self.runs}).encode()
        return self.responses[path]


def _checkout(tmp_path: Path, owners: dict[str, int], shards: int = 8) -> tuple[Path, Path]:
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("def test_ok(): pass\n", encoding="utf-8")
    pins = tmp_path / "pins.txt"
    pins.write_text("\n".join(pin_lines(owners, 1, shards)) + "\n", encoding="utf-8")
    (tmp_path / "weights.txt").write_text("1.000 test/test_f00.py\n", encoding="utf-8")
    return tmp_path, pins


def _refresh(api: FakeApi, root: Path, pins: Path, *argv: str) -> tuple[int, str]:
    """Run the refresh; the weights file is always the checkout's ``weights.txt``."""
    report = root / "report.md"
    paths = ["--pins", str(pins), "--weights", str(root / "weights.txt"), "--root", str(root)]
    status = refresh.main(["--repo", REPO, "--report", str(report), *paths, *argv], fetch=api)
    return status, report.read_text(encoding="utf-8")


def test_only_full_suite_fleet_runs_of_this_repository_are_read(tmp_path, monkeypatch):
    monkeypatch.delenv("CI_COVERAGE_SYSMON", raising=False)
    root, pins = _checkout(tmp_path, dict.fromkeys(FILES, 1))
    api = FakeApi()
    # Newest first, as the API lists them. A frontend-only run measured a few files
    # (5,450 worker-seconds against about 41,000 for the full suite), so its weights
    # would move the plan.
    api.add_run(900, {FILES[0]: 5450.0}, full=False)
    api.add_run(899, dict.fromkeys(FILES, 10.0), fleet=False)
    api.add_run(898, dict.fromkeys(FILES, 10.0), repo="someone/fork")
    api.add_run(897, dict.fromkeys(FILES, 10.0), attempt=2)
    for run_id in range(800, 780, -1):
        api.add_run(run_id, dict.fromkeys(FILES, 10.0))

    status, report = _refresh(api, root, pins)

    assert status == 0
    assert not any(str(run_id) in report for run_id in (900, 899, 898, 897))
    rows = [line.split(" | ")[0] for line in report.splitlines() if line[2:3].isdigit()]
    assert rows == ["| 800", "| 799", "| 798", "| 797", "| 796"]
    # The run list, a job list for the two candidates the run list does not rule
    # out and the 20 runs read, and an artifact list plus eight downloads per run.
    assert len(api.calls) == 1 + 2 + 20 + 20 * 9
    assert f"GitHub API calls: {len(api.calls)}." in report
    assert "coverage core: sysmon" in report


def test_pins_past_the_bar_are_rewritten_with_their_weights_and_the_hold_out_reported(tmp_path):
    # Every file on shard 1: the heaviest shard carries 8 times the mean.
    root, pins = _checkout(tmp_path, dict.fromkeys(FILES, 1))
    api = FakeApi()
    for run_id in range(800, 780, -1):
        api.add_run(run_id, dict.fromkeys(FILES, 10.0))

    status, report = _refresh(api, root, pins)

    assert status == 0
    assert "| **Median** | **8.000** | **1.000** |" in report
    assert "the pin and weights files are rewritten, 64 files pinned" in report
    owners = read_pins(pins, 8)
    assert set(owners) == set(FILES)
    assert sorted(list(owners.values()).count(shard) for shard in range(1, 9)) == [8] * 8
    assert "# From 15 run(s)." in pins.read_text(encoding="utf-8")
    assert read_weights(root / "weights.txt") == dict.fromkeys(FILES, 10_000)
    assert "# From 15 run(s)." in (root / "weights.txt").read_text(encoding="utf-8")


def test_windows_reads_its_own_shards_and_pins_only_its_heaviest_files(tmp_path, monkeypatch):
    # 32 of the 64 equal files pinned even the shards out, after the hashed 32.
    monkeypatch.setattr(refresh, "WINDOWS_PINS", 32)
    root, pins = _checkout(tmp_path, dict.fromkeys(FILES, 1))
    api = FakeApi()
    # A run whose eight Linux shards ran the full suite and whose Windows shards did not.
    api.add_run(900, dict.fromkeys(FILES, 10.0))
    for run_id in range(800, 780, -1):
        api.add_run(run_id, dict.fromkeys(FILES, 10.0), platform="windows")

    status, report = _refresh(api, root, pins, "--platform", "windows")

    assert status == 0
    assert report.startswith("### Windows backend shard pins\n")
    assert "(measured without coverage)" in report and "900" not in report
    assert "| **Median** | **8.000** | **1.000** |" in report
    assert len(read_pins(pins, 8)) == 32
    assert read_weights(root / "weights.txt") == dict.fromkeys(FILES, 10_000)
    downloads = [path for path in api.calls if path.endswith("/zip")]
    assert len(downloads) == 20 * 8 and len(api.calls) == 1 + 21 + 20 * 9


def test_a_quiet_week_leaves_the_pin_file_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("CI_COVERAGE_SYSMON", "off")
    root, pins = _checkout(tmp_path, {name: i % 8 + 1 for i, name in enumerate(FILES)})
    before = pins.read_bytes(), (root / "weights.txt").read_bytes()
    api = FakeApi()
    for run_id in range(800, 780, -1):
        api.add_run(run_id, dict.fromkeys(FILES, 10.0))

    status, report = _refresh(api, root, pins)

    assert status == 0
    assert (pins.read_bytes(), (root / "weights.txt").read_bytes()) == before
    assert "| **Median** | **1.000** | **1.000** |" in report
    assert "within the bar (1.04): no refresh" in report
    assert "coverage core: C tracer" in report


def test_a_drift_the_old_bar_of_1_10_let_stand_is_refreshed(tmp_path):
    # Eight files per shard, and the eight heavier ones all on shard 1: the heaviest
    # shard carries 86.4 s against a mean of 80.8, 1.069, as run 49237465009's
    # 1.078 did. A plan puts one heavier file on each shard and evens them exactly.
    root, pins = _checkout(tmp_path, {name: i % 8 + 1 for i, name in enumerate(FILES)})
    api = FakeApi()
    seconds = {name: 10.8 if i % 8 == 0 else 10.0 for i, name in enumerate(FILES)}
    for run_id in range(800, 780, -1):
        api.add_run(run_id, seconds)

    status, report = _refresh(api, root, pins)

    assert status == 0
    assert "| **Median** | **1.069** | **1.000** |" in report
    assert "over the bar (1.04)" in report and "rewritten, 64 files pinned" in report
    owners = read_pins(pins, 8)
    assert sorted(owners[name] for name in FILES[::8]) == list(range(1, 9))


def test_each_platform_runs_the_shard_count_its_pin_file_names(tmp_path):
    # Linux moves to nine shards while Windows stays at eight. 63 equal files even
    # out on nine shards, seven on each.
    files = FILES[:63]
    root, pins = _checkout(tmp_path, dict.fromkeys(files, 1), shards=9)
    api = FakeApi()
    # A run from before the move ran eight shards; it does not measure a nine-shard plan.
    api.add_run(900, dict.fromkeys(files, 10.0))
    for run_id in range(800, 780, -1):
        api.add_run(run_id, dict.fromkeys(files, 10.0), shards=9)

    status, report = _refresh(api, root, pins)

    assert status == 0 and "900" not in report
    assert "over the mean of the 9." in report
    assert "| **Median** | **9.000** | **1.000** |" in report
    owners = read_pins(pins, 9)
    assert sorted(list(owners.values()).count(shard) for shard in range(1, 10)) == [7] * 9
    downloads = [path for path in api.calls if path.endswith("/zip")]
    assert len(downloads) == 20 * 9


def test_new_pins_that_miss_the_bar_are_not_written(tmp_path):
    root, pins = _checkout(tmp_path, dict.fromkeys(FILES, 1))
    before = pins.read_bytes(), (root / "weights.txt").read_bytes()
    api = FakeApi()
    # One file outweighs the seven other shards together: no plan evens that.
    seconds = {**dict.fromkeys(FILES, 1.0), FILES[0]: 1000.0}
    for run_id in range(800, 780, -1):
        api.add_run(run_id, seconds)

    status, report = _refresh(api, root, pins)

    assert status == 1
    assert (pins.read_bytes(), (root / "weights.txt").read_bytes()) == before
    assert "Neither pin file is within the bar" in report


def test_too_few_qualifying_runs_change_nothing(tmp_path):
    root, pins = _checkout(tmp_path, dict.fromkeys(FILES, 1))
    before = pins.read_bytes()
    api = FakeApi()
    for run_id in range(800, 781, -1):
        api.add_run(run_id, dict.fromkeys(FILES, 10.0))

    status, report = _refresh(api, root, pins)

    assert status == 1
    assert pins.read_bytes() == before
    assert "Input: 19 " in report and "20 are needed" in report


@pytest.mark.parametrize(
    ("platform", "job_id"), [("linux", "backend-test"), ("windows", "backend-test-windows")]
)
def test_the_steps_the_selection_reads_are_the_ones_ci_runs(platform, job_id):
    """The full-suite test is a step name in ci.yml; a rename there must fail here."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"][job_id]
    assert len(full_run_shards(job)) == refresh.pinned_shards(DEFAULT_OUT[platform])
    run_step, full_suite_step = refresh.STEPS[platform]
    steps = {step.get("name", ""): step for step in job["steps"]}
    (full_suite,) = [step for name, step in steps.items() if name.startswith(full_suite_step)]
    assert full_suite["if"].strip("${} ") in (
        "steps.scope.outputs.reduced == 'false'",
        "steps.scope.outputs.reduced != 'true'",
    )
    run = [step for name, step in steps.items() if name.startswith(run_step)]
    assert len(run) == 1
    pins = DEFAULT_OUT[platform].relative_to(ROOT).as_posix()
    assert f"--file-shard-pins {pins}" in run[0]["run"]
    uploads = [
        step["with"]["name"] for step in job["steps"] if "upload-artifact" in step.get("uses", "")
    ]
    assert f"{platform}-pytest-progress-${{{{ matrix.group }}}}" in uploads


def test_the_refresh_runs_weekly_outside_the_busy_hours():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/shard-pin-refresh.yml").read_text(encoding="utf-8")
    )
    # PyYAML reads the `on:` key as True.
    (schedule,) = workflow[True]["schedule"]
    minute, hour, day, month, weekday = schedule["cron"].split()
    assert (day, month) == ("*", "*") and weekday.isdigit()
    assert not 16 <= int(hour) < 22
    steps = {step.get("name"): step for step in workflow["jobs"]["refresh"]["steps"]}
    plan = steps["Plan and replay the pins"]["run"]
    assert 'scripts/ci_file_shard_pins_refresh.py --platform "$platform"' in plan
    assert f"for platform in {' '.join(sorted(refresh.STEPS))}; do" in plan
    # Either platform's failed plan fails this step and so skips the push: a push of
    # the other platform alone would replace an unmerged refresh on the rolling branch.
    assert plan.rstrip().endswith('exit "$status"')
    push = steps["Push the branch and open the pull request"]
    assert "if" not in push
    # The local gate's record rides along: only after a rewrite, and never fails the push.
    record = steps["Refresh the local gate's failure record"]["run"]
    assert record.startswith("if git diff --quiet -- scripts/; then")
    assert "python scripts/local_gate_failures.py \\\n  || echo" in record
    # The push commits every file a platform's refresh writes, and that record.
    (files,) = (
        line.strip() for line in push["run"].splitlines() if line.strip().startswith("files=(")
    )
    written = [
        path.relative_to(ROOT).as_posix()
        for platform in refresh.STEPS
        for path in (DEFAULT_OUT[platform], DEFAULT_WEIGHTS[platform])
    ]
    written.append("scripts/local_gate_failures.txt")
    assert sorted(files.removeprefix("files=(").removesuffix(")").split()) == sorted(written)


def test_the_pull_request_body_carries_every_section_pr_hygiene_requires():
    check = (ROOT / ".github/scripts/pr-description-check.sh").read_text(encoding="utf-8")
    required = check.split("REQUIRED_SECTIONS='", 1)[1].split("'", 1)[0].splitlines()
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/shard-pin-refresh.yml").read_text(encoding="utf-8")
    )
    (run,) = (
        step["run"]
        for step in workflow["jobs"]["refresh"]["steps"]
        if step.get("name") == "Push the branch and open the pull request"
    )
    lines = run.splitlines()
    headings = [line.lower() for line in lines if line.startswith("#")]
    assert required and all(any(h.startswith(s.lower()) for h in headings) for s in required)
    assert any(line.startswith("**Goal:** ") and line[10:].strip() for line in lines)


def test_a_failed_call_is_tried_twice_more_and_then_stops_the_run():
    path = "repos/x/y/actions/artifacts/1/zip"
    calls: list[list[str]] = []
    waits: list[float] = []

    def run(answers):
        def answer(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, answers.pop(0), b"zip")

        return answer

    assert refresh.gh_api(path, run=run([1, 0]), sleep=waits.append) == b"zip"
    assert waits == [20]

    calls.clear()
    waits.clear()
    with pytest.raises(SystemExit, match="failed three times"):
        refresh.gh_api(path, run=run([1, 1, 1]), sleep=waits.append)
    assert calls == [["gh", "api", path]] * 3
    assert waits == [20, 20]
