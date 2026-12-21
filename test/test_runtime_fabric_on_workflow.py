"""Contract tests for ``.github/workflows/runtime-fabric-on.yml``.

The lane runs main's tests with the runtime fabric switch truly on and compares the
red set with ``test/runtime_fabric_on_differs.tsv``. Pinned here:

* ADVISORY -- it is in neither of ``pr-readiness.yml``'s lists, and a red scheduled
  run reaches a human through ``scheduled-failure-watch.yml``;
* READ-ONLY -- ``contents: read`` and nothing else, no ``pull_request_target``;
* ONE SOURCE -- the job runs the files and the verdict
  ``scripts/ci_runtime_fabric_on_lane.py`` gives, with the plugin loaded by ``-p``, and
  no other workflow loads that plugin;
* NO HIDDEN CHANGE -- the ``paths:`` filter lets through every path the ``scope`` job
  would run the lane for, so the static filter never drops a change the lane covers.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "runtime-fabric-on.yml"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


LANE = _load_module(
    "ci_runtime_fabric_on_lane_workflow_test_helper",
    ROOT / "scripts" / "ci_runtime_fabric_on_lane.py",
)


def _load(path: Path = WORKFLOW) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(document: dict) -> dict:
    # PyYAML reads a bare ``on:`` key as the boolean True.
    return document.get("on") or document.get(True) or {}


def _steps(job: str) -> list[dict]:
    return _load()["jobs"][job]["steps"]


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in _steps(job))


def _matches(path: str, pattern: str) -> bool:
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch.fnmatchcase(path, pattern)


def test_the_workflow_path_is_the_one_the_lane_script_names():
    assert LANE.WORKFLOW == WORKFLOW.relative_to(ROOT).as_posix()


def test_the_lane_stays_out_of_readiness():
    readiness = (WORKFLOWS / "pr-readiness.yml").read_text(encoding="utf-8")
    assert WORKFLOW.name not in readiness
    assert _load()["name"] not in readiness


def test_a_red_scheduled_run_is_watched():
    watcher = _load(WORKFLOWS / "scheduled-failure-watch.yml")
    assert _load()["name"] in _triggers(watcher)["workflow_run"]["workflows"]
    assert _triggers(_load())["schedule"]


def test_the_lane_holds_a_read_only_token_and_no_target_trigger():
    document = _load()
    assert document["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in _triggers(document)
    for job_id, job in document["jobs"].items():
        assert "permissions" not in job, job_id


def test_the_job_runs_the_lanes_files_with_the_plugin_and_its_verdict():
    tests = _runs("on-lane")
    assert "-p scripts.ci_runtime_fabric_on" in tests
    assert "--rf-on-report-dir" in tests
    assert "ci_runtime_fabric_on_lane.py files" in tests
    # compare reads the file list from the report: each file must run a test.
    assert 'ci_runtime_fabric_on_lane.py files > "$report/files.txt"' in tests
    assert "ci_runtime_fabric_on_lane.py compare" in tests
    assert "ci_runtime_fabric_on_lane.py scope" in _runs("scope")


def test_no_other_workflow_loads_the_plugin():
    loaders = sorted(
        path.name
        for path in WORKFLOWS.glob("*.y*ml")
        if "scripts.ci_runtime_fabric_on" in path.read_text(encoding="utf-8")
    )
    assert loaders == [WORKFLOW.name]


def test_every_path_filter_names_a_file_on_disk():
    """A filter whose file moved stops matching without a word."""
    for pattern in _triggers(_load())["pull_request"]["paths"]:
        assert next(ROOT.glob(pattern), None) is not None, f"{pattern} matches no file"


def test_the_path_filter_lets_through_every_change_the_scope_runs_for():
    patterns = _triggers(_load())["pull_request"]["paths"]
    files = set(LANE.lane_files())
    seams = {path for path in LANE.guard_paths() if (ROOT / path).is_file()}
    infra = set(LANE.LANE_INFRA)
    infra |= {
        p.relative_to(ROOT).as_posix()
        for prefix in LANE.LANE_INFRA_PREFIXES
        for p in ROOT.glob(prefix + "*")
        if p.is_file()
    }
    for path in sorted(files | seams | infra):
        assert LANE.in_scope(path, files, seams), path
        assert any(_matches(path, pattern) for pattern in patterns), path
