"""Unit tests for .github/scripts/rerun_stranded_fork_lanes.py.

The script re-runs the failed jobs of a fork review lane run that ended without
posting its check-run for the pull request's current Fast Gate run. These tests
replace ``gh`` with scripted answers, so the binding and the stop conditions are
checked without a live forge.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / ".github" / "scripts" / "rerun_stranded_fork_lanes.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _fast_gate_fork_lanes() -> list[str]:
    """Every fork workflow Fast Gate's completion starts, read from the workflows
    (not the script), so these checks also run on a tree without the script."""
    lanes = []
    for path in sorted(WORKFLOWS.glob("fork-*.yml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        on = spec.get(True, spec.get("on"))  # YAML reads a bare `on` key as True
        if "Fast Gate" in (on.get("workflow_run") or {}).get("workflows", []):
            lanes.append(path.name)
    return lanes


FORK_LANE_WORKFLOWS = _fast_gate_fork_lanes()


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("rerun_stranded_fork_lanes", SCRIPT)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


REPO = "kirodotdev/KiroCrew"
PR = "7"
HEAD = "4328fd0f941f09ff10f245fbdb4accf7c246febe"
FORK = (True, "someone/fork", "b")
FAST_GATE = {
    "id": 900,
    "run_attempt": 2,
    "status": "completed",
    "conclusion": "success",
    "updated_at": "2026-12-11T23:08:36Z",
    "path": ".github/workflows/fast-gate.yml",
    "head_repository": {"full_name": "someone/fork"},
    "head_branch": "b",
}
SCOPE_ROW = "scope-pr-7-900-2"


def _every_other_row(mod):
    return [
        prefix + "7-900-2"
        for name, (_, prefix) in mod.LANES.items()
        if name != "Security Scope Review"
    ]


def _lane_run(run_id=48895281667, *, tag="[fast-gate 900-2]", conclusion="cancelled", attempt=1):
    # The shape the Actions runs API returns for a workflow with a `run-name`:
    # the run name is in BOTH `name` and `display_title` (as read for run
    # 49989410053 on 2026-12-17), not the workflow name in `name`.
    run_name = f"Fork Security Scope Review {tag}"
    return {
        "id": run_id,
        "name": run_name,
        "status": "completed",
        "conclusion": conclusion,
        "run_attempt": attempt,
        "display_title": run_name,
    }


class _Forge:
    """Scripted ``gh`` answers; records every lane-run listing and re-run."""

    def __init__(self, mod, monkeypatch, *, rows, scope_runs, meta=FORK, trigger=FAST_GATE):
        self.rows = rows
        self.scope_runs = scope_runs
        self.listed: list[str] = []
        self.reruns: list[int] = []
        monkeypatch.setattr(mod._rw, "_resolve_pr_meta", lambda repo, pr: meta)
        monkeypatch.setattr(mod._rw, "_fork_trigger_run", lambda *a: trigger)
        monkeypatch.setattr(mod._rw, "_gh_json", self._gh_json)
        monkeypatch.setattr(mod, "_rerun_failed", self._rerun)

    def _gh_json(self, args):
        joined = " ".join(args)
        if "/check-runs?" in joined:
            return [{"check_runs": self.rows}]
        match = re.search(r"/actions/workflows/([^/]+)/runs\?", joined)
        if match:
            self.listed.append(match.group(1))
            if match.group(1) != "fork-security-scope-review.yml":
                return [{"workflow_runs": []}]
            return None if self.scope_runs is None else [{"workflow_runs": self.scope_runs}]
        return None

    def _rerun(self, repo, run_id):
        self.reruns.append(run_id)
        return True


def _rows(ids, status="completed"):
    return [{"external_id": x, "status": status} for x in ids]


def test_a_lane_run_that_ended_without_its_row_is_rerun(mod, monkeypatch, capsys):
    forge = _Forge(mod, monkeypatch, rows=_rows(_every_other_row(mod)), scope_runs=[_lane_run()])
    assert mod.rerun_stranded(REPO, PR, HEAD) == 1
    assert forge.reruns == [48895281667]
    # Only the lane with no row was looked up.
    assert forge.listed == ["fork-security-scope-review.yml"]
    assert "ended cancelled without its result" in capsys.readouterr().out


def test_a_lane_that_posted_its_row_is_not_rerun_whatever_its_verdict(mod, monkeypatch):
    forge = _Forge(
        mod,
        monkeypatch,
        rows=_rows([*_every_other_row(mod), SCOPE_ROW]),
        scope_runs=[_lane_run(conclusion="failure")],
    )
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert forge.reruns == []
    assert forge.listed == []


def test_a_row_left_in_progress_by_a_finished_run_is_rerun(mod, monkeypatch):
    rows = _rows(_every_other_row(mod)) + _rows([SCOPE_ROW], status="in_progress")
    forge = _Forge(mod, monkeypatch, rows=rows, scope_runs=[_lane_run(conclusion="failure")])
    assert mod.rerun_stranded(REPO, PR, HEAD) == 1
    assert forge.reruns == [48895281667]


def test_an_older_completed_row_does_not_hide_a_newer_row_left_in_progress(mod, monkeypatch):
    rows = _rows(_every_other_row(mod)) + [
        {"id": 2, "external_id": SCOPE_ROW, "status": "in_progress"},
        {"id": 1, "external_id": SCOPE_ROW, "status": "completed"},
    ]
    forge = _Forge(mod, monkeypatch, rows=rows, scope_runs=[_lane_run(conclusion="failure")])
    assert mod.rerun_stranded(REPO, PR, HEAD) == 1
    assert forge.reruns == [48895281667]


@pytest.mark.parametrize(
    "run",
    [
        {**_lane_run(), "status": "in_progress", "conclusion": None},
        _lane_run(conclusion="success"),
        _lane_run(conclusion="startup_failure"),
        _lane_run(tag="[fast-gate 900-1]"),
        _lane_run(tag="[fast-gate 1900-2]"),
        {
            **_lane_run(),
            "name": "Fork Security Scope Review",
            "display_title": "Fork Security Scope Review",
        },
    ],
    ids=[
        "still-running",
        "succeeded",
        "startup-failure",
        "older-attempt",
        "other-fast-gate-run",
        "no-run-name",
    ],
)
def test_a_run_that_is_not_this_heads_finished_failure_is_left_alone(mod, monkeypatch, run):
    forge = _Forge(mod, monkeypatch, rows=_rows(_every_other_row(mod)), scope_runs=[run])
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert forge.reruns == []


def test_a_lane_with_no_run_for_this_fast_gate_run_says_so(mod, monkeypatch, capsys):
    _Forge(mod, monkeypatch, rows=_rows(_every_other_row(mod)), scope_runs=[])
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert "no fork-security-scope-review.yml run named [fast-gate 900-2] was found" in (
        capsys.readouterr().out
    )


def test_a_lane_whose_runs_cannot_be_listed_is_retried_next_sweep(mod, monkeypatch, capsys):
    forge = _Forge(mod, monkeypatch, rows=_rows(_every_other_row(mod)), scope_runs=None)
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert forge.reruns == []
    out = capsys.readouterr().out
    assert "could not list the fork-security-scope-review.yml runs" in out
    assert "was found" not in out


def test_a_run_at_the_attempt_cap_is_not_rerun(mod, monkeypatch, capsys):
    forge = _Forge(
        mod,
        monkeypatch,
        rows=_rows(_every_other_row(mod)),
        scope_runs=[_lane_run(attempt=mod._rw.MAX_RERUN_ATTEMPTS)],
    )
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert forge.reruns == []
    assert "Re-run it from the Actions tab" in capsys.readouterr().out


@pytest.mark.parametrize(
    "meta, trigger",
    [
        ((False, REPO, "feature"), FAST_GATE),
        (FORK, {**FAST_GATE, "conclusion": "action_required"}),
        (FORK, None),
    ],
    ids=["same-repo", "fast-gate-not-green", "no-fast-gate-run"],
)
def test_no_lane_is_looked_up_without_a_green_fork_trigger(mod, monkeypatch, meta, trigger):
    forge = _Forge(mod, monkeypatch, rows=[], scope_runs=[_lane_run()], meta=meta, trigger=trigger)
    assert mod.rerun_stranded(REPO, PR, HEAD) == 0
    assert forge.listed == []
    assert forge.reruns == []


def test_the_lane_table_matches_pr_readiness_fork_specs(mod) -> None:
    """Each fork lane PR Readiness binds by external_id is in LANES with the
    same check name and prefix, and nothing else is."""
    text = (WORKFLOWS / "pr-readiness.yml").read_text(encoding="utf-8")
    specs = re.findall(r'"checkrun:([^|"]+)\|[^|"]+\|([^|"]+)\|fast-gate\.yml"', text)
    assert specs, "no fork lane specs found in pr-readiness.yml"
    assert {name: prefix for name, prefix in specs} == {
        name: prefix for name, (_, prefix) in mod.LANES.items()
    }
    assert FORK_LANE_WORKFLOWS
    assert sorted({w for w, _ in mod.LANES.values()}) == FORK_LANE_WORKFLOWS


@pytest.mark.parametrize("workflow", FORK_LANE_WORKFLOWS)
def test_every_fork_lane_names_its_fast_gate_run_in_its_run_name(workflow) -> None:
    """The run name is how the script finds a lane run that ran no step, so
    every fork lane must end it with the tag the script matches."""
    spec = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    assert spec.get("run-name") == (
        f"{spec['name']} [fast-gate ${{{{ github.event.workflow_run.id }}}}"
        f"-${{{{ github.event.workflow_run.run_attempt }}}}]"
    )


def test_the_publisher_and_the_sweep_agree_on_the_unbound_token() -> None:
    """The sweep matches the literal PR Readiness stamps (where it stamps it is
    tested in test_pr_readiness_fork_lane_unbound.py)."""
    publisher = (WORKFLOWS / "pr-readiness.yml").read_text(encoding="utf-8")
    sweep = (WORKFLOWS / "pr-readiness-sweep.yml").read_text(encoding="utf-8")
    declaration = 'FORK_LANE_UNBOUND_TOKEN="[fork-lane-unbound]"'
    assert declaration in publisher
    assert declaration in sweep
    assert '*"$FORK_LANE_UNBOUND_TOKEN"*) return 0 ;;' in sweep
