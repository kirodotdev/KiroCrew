"""PR Readiness on a head that no review lane has commented on yet.

The supersession gate answers such a head with ``ok: false`` and ``cause:
"no-lanes"``: an empty population, not a failed read. The verdict keeps it
pending but does not stamp it ``[read-failed]``, because the readiness sweep
re-fires a stamped pending on age alone and a recompute can only re-derive the
same answer. A lane's first comment comes with its check-run completing, which is
the evidence the sweep re-fires on. An ``ok: false`` for any other reason stays
stamped.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from skill_script_helpers import load_skill_script
from test_pr_readiness_evaluate import pytestmark  # noqa: F401 - same POSIX bash + jq skip
from test_pr_readiness_evaluate import WORKFLOW, Runner

STATUS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "pr_status.py"
)


@pytest.fixture()
def runner(tmp_path: Path) -> Runner:
    return Runner(tmp_path)


@pytest.mark.parametrize(
    ("cause", "stamped"), [("no-lanes", False), ("unreadable", True), ("", True)]
)
def test_only_a_failed_read_is_stamped(runner: Runner, cause: str, stamped: bool) -> None:
    runner.env["SUPERSESSION_OK"] = "false"
    runner.env["SUPERSESSION_CAUSE"] = cause
    proc, outputs = runner.evaluate(disposition_ok="true")
    assert proc.returncode == 0, proc.stderr
    assert outputs["status_state"] == "pending"
    description = outputs["description"]
    assert "superseded verdicts could not be evaluated" in description, description
    assert description.startswith("[read-failed]") is stamped, description


def test_the_gates_cause_reaches_the_verdict_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = load_skill_script("supersession_cause_status", STATUS)
    status.fetch_bot_comments = lambda *args, **kwargs: []
    argv = ["pr_status.py", "--supersession-gate", "--repo", "o/r", "--pr", "1"]
    assert status.main(argv + ["--head", "a" * 40]) == 0
    answer = capsys.readouterr().out.strip()
    payload = json.loads(answer)
    assert (payload["ok"], payload.get("cause")) == (False, "no-lanes"), answer

    # The supersessions step's real shell, given that answer, passes the cause on.
    spec = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = {s.get("id"): s for s in spec["jobs"]["readiness"]["steps"]}
    gate = tmp_path / "gate.py"
    gate.write_text("print({!r})\n".format(answer), encoding="utf-8")
    output = tmp_path / "github_output"
    output.touch()
    env = {**os.environ, "GITHUB_OUTPUT": str(output), "GATE": str(gate)}
    env.update({"REPO": "o/r", "PR": "1", "SHA": "a" * 40})
    proc = subprocess.run(
        ["bash", "-c", steps["supersessions"]["run"]],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert "cause=no-lanes" in output.read_text(encoding="utf-8").splitlines()
    wired = steps["verdict"]["env"].get("SUPERSESSION_CAUSE")
    assert wired == "${{ steps.supersessions.outputs.cause }}", wired
