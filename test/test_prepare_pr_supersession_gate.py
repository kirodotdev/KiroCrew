"""Regression tests for the readiness gate that acts on a supersession reading.

The reader in ``_review_contract.py`` decides whether a same-head verdict was
superseded; its own cases live in ``test_prepare_pr_supersession.py``. These tests
pin the two layers that consume that answer: ``pr_status.py`` turns a reading into a
readiness exit code and the ``--json`` report a babysit loop reads, and
``pr-readiness.yml``'s supersession step wires the gate into the required status
without ever letting a failed read fail the job. Shared paths and head shas are in
``prepare_pr_supersession_helpers.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from prepare_pr_supersession_helpers import HEAD, ROOT, STATUS
from skill_script_helpers import load_skill_script

# Four tests below execute the readiness step's REAL shell, which needs a POSIX
# bash and jq. The Windows prerequisite probe requires neither -- it checks only
# git, uv, jq and node -- and conftest.py warns that System32 `bash.exe` is the
# WSL launcher rather than a POSIX shell, so an unguarded spawn there is a
# coin-toss failure in a suite run with --max-worker-restart=0. Guarded per test
# rather than module-wide on purpose: every other test in this file is pure
# Python and does run on Windows, where it is collected in a file shard and
# passes.
needs_posix_shell = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("jq") is None,
    reason="executes the readiness step's shell; needs a POSIX bash and jq",
)


def test_a_dropped_block_reaches_the_json_and_the_exit_code_not_only_a_human() -> None:
    """A signal only a human can see is the defect this whole change is about.

    The report section prints BLOCKING DROPPED, but a babysit loop reads `--json`
    and the exit code. Leaving those clean while the prose says otherwise ships the
    same shape one layer out: a finding nothing consumes.
    """
    status = load_skill_script("supersession_report_status", STATUS)
    dropped = {"ok": True, "blocking_dropped": ["FIRST-PRINCIPLES"], "lanes_seen": 4}

    code, line = status.decide(
        state="OPEN",
        mergeable="MERGEABLE",
        merge_state="CLEAN",
        decision="APPROVED",
        draft=False,
        readiness_kind="success",
        n_running=0,
        n_fail=0,
        n_checks=90,
        readiness_context="PR Readiness",
        supersession_eval=dropped,
    )
    assert code == 20, (code, line)
    assert "superseded verdict" in line.lower(), line

    report = status.build_report(
        number=1,
        url="",
        head_sha=HEAD,
        readiness_kind="success",
        failing_checks=[],
        n_fail=0,
        n_unresolved=0,
        marker_eval={"ok": True},
        code=code,
        status=line,
        supersession_eval=dropped,
    )
    field = report["advisory"]["superseded_verdicts"]
    assert field["blocking_dropped"] == ["FIRST-PRINCIPLES"], field
    assert field["lanes_seen"] == 4 and field["readable"] is True, field


def test_the_remedy_named_is_one_the_reported_lane_can_actually_produce() -> None:
    """A remedy the code does not honour sends the reader to the wrong exit.

    Two exits exist and each had been named wrongly. ``/ai-review override <lane>
    <head>`` works for EVERY lane: its arm replaces the slot with a note carrying
    no ``[<LANE>-REVIEWED] <head>`` stamp, so ``current_stamped`` goes False and
    the gate stops naming the lane -- yet the non-GPT text sent the reader to a
    new head, which discards every other lane's verdict for that head. And what
    clears the GPT family by decision is the workflow-authored ``(all downgraded
    on adjudication)`` heading, not the ``[BLOCK-MERGE-DOWNGRADED]`` marker the
    text named, which _sanctioned_downgrade deliberately does not read because it
    sits in embedded model output.
    """
    status = load_skill_script("remedy_report_status", STATUS)

    def _reason(lane: str) -> str:
        _, line = status.decide(
            state="OPEN",
            mergeable="MERGEABLE",
            merge_state="CLEAN",
            decision="APPROVED",
            draft=False,
            readiness_kind="success",
            n_running=0,
            n_fail=0,
            n_checks=90,
            readiness_context="PR Readiness",
            supersession_eval={"ok": True, "blocking_dropped": [lane], "lanes_seen": 4},
        )
        return line

    gpt = _reason("GPT")
    # The heading is the signal the reader honours; the marker must not be offered.
    assert "all downgraded on adjudication" in gpt, gpt
    assert "BLOCK-MERGE-DOWNGRADED" not in gpt, gpt

    for lane in ("DESIGN", "UX", "FIRST-PRINCIPLES", "OPUS"):
        other = _reason(lane)
        # Every lane's same-head exit is the override, named before a new head.
        assert "/ai-review override" in other, (lane, other)
        assert "BLOCK-MERGE-DOWNGRADED" not in other, (lane, other)
        assert "all downgraded on adjudication" not in other, (lane, other)

    # Every lane, GPT included, is told the override clears it at this head.
    assert "/ai-review override" in gpt, gpt

    # The readiness workflow prints its own copy of this text, so the same split
    # has to exist there or the two surfaces disagree about the remedy. Scoped to
    # the `remedy=` assignments, not the whole script: the comment above them
    # explains that the marker is NOT what the reader honours, and a whole-file
    # scan would match that explanation and report the defect it warns against.
    script = _readiness_step("verdict")["run"]
    remedies = [ln.strip() for ln in script.split("\n") if "remedy=" in ln and "$remedy" not in ln]
    assert len(remedies) == 2, remedies
    assert any(ln.startswith("GPT)") for ln in remedies), remedies
    for ln in remedies:
        assert "/ai-review override" in ln, ln
        assert "BLOCK-MERGE-DOWNGRADED" not in ln, ln
    assert sum("all downgraded on adjudication" in ln for ln in remedies) == 1, remedies

    # The override arms really do write an unstamped note, which is what makes the
    # advice above true rather than merely plausible: if either lane started
    # stamping its override note, the override would stop being an exit and this
    # text would be wrong again.
    for workflow, marker in (
        ("claude-review.yml", "[OPUS-OVERRIDE]"),
        ("design-review.yml", "human override accepted"),
    ):
        text = (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert marker in text, workflow


def test_an_unknown_supersession_reading_fails_closed_without_claiming_a_verdict() -> None:
    """A FAILED read must not arm auto-merge, and must not claim a dropped block.

    Two different surfaces, two different questions. On the required status
    ``ok=false`` is `pending`, never a red, because a transient must not block every
    writer. Here the exit code is what arms ``gh pr merge --auto``, so a read that
    failed on a lane that exists has to fail CLOSED -- the printed report already
    calls it "fail-closed - this is not a clean result", and an exit code
    disagreeing with its own report is the defect. What it must NOT do is claim a
    lane's block was dropped: that is a verdict, and an unanswered question is not
    one.
    """
    status = load_skill_script("supersession_report_unknown", STATUS)
    unknown = {
        "ok": False,
        "cause": "unreadable",
        "blocking_dropped": [],
        "lanes_seen": 0,
        "error": "history unread",
    }
    code, line = status.decide(
        state="OPEN",
        mergeable="MERGEABLE",
        merge_state="CLEAN",
        decision="APPROVED",
        draft=False,
        readiness_kind="success",
        n_running=0,
        n_fail=0,
        n_checks=90,
        readiness_context="PR Readiness",
        supersession_eval=unknown,
    )
    assert code == 20, (code, line)
    assert "fail-closed" in line and "history unread" in line, line
    assert "superseded verdict:" not in line.lower(), line
    report = status.build_report(
        number=1,
        url="",
        head_sha=HEAD,
        readiness_kind="success",
        failing_checks=[],
        n_fail=0,
        n_unresolved=0,
        marker_eval={"ok": True},
        code=code,
        status=line,
        supersession_eval=unknown,
    )
    # readable false is UNKNOWN, and a reader must not confuse it with "none found".
    assert report["advisory"]["superseded_verdicts"]["readable"] is False


def test_an_empty_population_does_not_get_a_second_voice_in_decide() -> None:
    """Zero lanes examined is still UNKNOWN in the gate, and already reported once.

    The supersession read only runs when the markers were READABLE, so zero lanes
    examined means no bound lane comment exists -- which the marker evaluation
    already states as "no [<NAME>-REVIEWED] for current head". Failing closed on it
    here as well would report BLOCKED on every pull request whose reviewers have
    not commented yet, over a population where nothing could have been superseded.
    """
    status = load_skill_script("supersession_report_nolanes", STATUS)
    code, line = status.decide(
        state="OPEN",
        mergeable="MERGEABLE",
        merge_state="CLEAN",
        decision="APPROVED",
        draft=False,
        readiness_kind="success",
        n_running=0,
        n_fail=0,
        n_checks=90,
        readiness_context="PR Readiness",
        supersession_eval={
            "ok": False,
            "cause": "no-lanes",
            "blocking_dropped": [],
            "lanes_seen": 0,
            "error": "no bound lane marker comment was examined",
        },
    )
    assert code == 0, (code, line)
    assert "superseded" not in line.lower(), line


def test_a_readable_reading_with_nothing_dropped_is_still_clean() -> None:
    """The control for the fail-closed branch: it must not block every reading.

    Without this, making the gate fail closed on UNKNOWN is indistinguishable from
    making it fail closed always, which would never reach CLEAN on any pull request.
    """
    status = load_skill_script("supersession_report_clean", STATUS)
    code, line = status.decide(
        state="OPEN",
        mergeable="MERGEABLE",
        merge_state="CLEAN",
        decision="APPROVED",
        draft=False,
        readiness_kind="success",
        n_running=0,
        n_fail=0,
        n_checks=90,
        readiness_context="PR Readiness",
        supersession_eval={"ok": True, "blocking_dropped": [], "lanes_seen": 4},
    )
    assert code == 0, (code, line)
    assert "CLEAN" in line, line


def test_the_gate_step_is_skipped_for_the_actor_whose_lanes_never_post() -> None:
    """An UNKNOWN that no event can ever resolve must not become a pending status.

    Every review lane skips `dependabot[bot]`, so on such a pull request no bound
    lane publishes a marker comment and this gate examines nothing. Mapping that to
    `pending` strands the required status for the life of the head: the sweep's
    rescue needs a check that completed after the verdict was published, every
    recompute re-derives the same empty reading, and there is no lane to re-run that
    would post a comment.

    The exemption is keyed on the pull request's OWN author, not on the empty
    reading, because a head whose lanes have merely not posted yet is empty too and
    must stay UNKNOWN -- its lanes will publish, and can then be superseded.

    And not on `github.actor` either, which is the reason this is pinned rather than
    left to read naturally. The terminal verdict is delivered by the sweep's
    `workflow_dispatch`, whose actor is `github-actions[bot]` however the pull
    request was opened, so an actor test exempts nothing on exactly the run that
    decides -- and the read-failure rescue then re-dispatches into the same path and
    re-derives the same pending, which is the stranding the exemption exists to
    avoid.
    """
    condition = _readiness_step("supersessions")["if"]
    assert "dependabot[bot]" in condition, condition
    assert "steps.context.outputs.author" in condition, condition
    assert "github.actor" not in condition, condition
    assert "state == 'OPEN'" in condition
    assert "stale != 'true'" in condition

    # The lanes themselves are triggered per event and so can key on the actor; this
    # gate cannot, because its verdict-delivering run is a dispatch. Pinned together
    # anyway so that a change to the spelling of the bot itself is caught in one
    # place.
    workflows = ROOT / ".github" / "workflows"
    for filename in ("codex-review.yml", "claude-review.yml", "design-review.yml"):
        text = (workflows / filename).read_text(encoding="utf-8")
        assert "github.actor != 'dependabot[bot]'" in text, filename

    # An unrun step leaves its outputs empty, and the evaluation must treat that as
    # contributing nothing rather than as a false reading.
    script = _readiness_step("verdict")["run"]
    assert 'case "${SUPERSESSION_OK:-}" in' in script
    for arm in ("true)", "false)"):
        assert arm in script, arm
    assert '""' not in script.split('case "${SUPERSESSION_OK:-}" in')[1].split("esac")[0]


def test_the_gate_runner_bounds_one_call_and_reports_the_timeout(tmp_path: Path) -> None:
    """`run` has no timeout, so the gate path must supply its own."""
    status = load_skill_script("supersession_bounded_status", STATUS)
    # The interpreter rather than `sleep`/`echo`: this test asserts the BOUND, not
    # the presence of POSIX utilities, and `echo` is a shell builtin rather than an
    # executable on Windows. sys.executable exists wherever pytest is running.
    rc, out, err_text = status.bounded_run(
        [sys.executable, "-c", "import time; time.sleep(5)"], timeout=1
    )
    assert rc == 124, (rc, out, err_text)
    assert "no answer within 1s" in err_text
    # A normal call still works and is not slowed by the bound.
    rc_ok, out_ok, _ = status.bounded_run([sys.executable, "-c", "print('alive')"], timeout=10)
    assert rc_ok == 0 and out_ok == "alive"


def _readiness_steps() -> list[dict]:
    import yaml

    spec = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "pr-readiness.yml").read_text(encoding="utf-8")
    )
    return spec["jobs"]["readiness"]["steps"]


def _readiness_step(step_id: str) -> dict:
    for step in _readiness_steps():
        if step.get("id") == step_id:
            return step
    raise AssertionError("step not found: {}".format(step_id))


def test_the_required_status_actually_calls_the_gate() -> None:
    """A reader no gate calls is the same defect this change fixes, one layer up.

    The record of a replaced verdict exists in the comment's stored history and
    nothing reads it. A reader reachable only from the local loop reproduces that
    shape: the reading exists and nothing consumes it, and unconsumed CLI surface
    drifts silently.
    """
    step = _readiness_step("supersessions")
    assert step["env"]["GATE"].endswith("kirocrew-prepare-pr/scripts/pr_status.py")
    assert "--supersession-gate" in step["run"]
    # The grammar must not gain a workflow-side copy: the step reads the gate's
    # JSON and parses no marker itself.
    assert "BLOCK-MERGE" not in step["run"]
    assert "userContentEdits" not in step["run"]


def test_only_a_dropped_block_gates_and_unknown_waits() -> None:
    """Scope is the whole safety argument, so it is pinned rather than trusted.

    Measured across 60 pull requests, 26 `(lane, head)` pairs hold two or more
    samples for one head and exactly one is a dropped block, so gating on
    `blocking_dropped` reddens the pair that matches its definition and no other.
    An ordinary same-head re-sample is not a defect and must never gate, and a
    question the gate could not answer must read as pending, not red.
    """
    script = _readiness_step("verdict")["run"]
    assert 'failed+=("superseded verdict: $lane' in script
    assert 'pending+=("superseded verdicts could not be evaluated")' in script
    # The count alone is not a gate anywhere in the verdict script.
    assert "SUPERSESSION_COUNT" not in script
    assert "superseded > 0" not in script

    step = _readiness_step("supersessions")
    assert ".blocking_dropped[]" in step["run"]
    assert ".superseded" not in step["run"]

    # The in-tree justification must state the measurement that stands. An earlier
    # scan reported ZERO occurrences of this condition; it read only the
    # `[BLOCK-MERGE]` marker, so it was blind to the three whole-design lanes,
    # which write `<Lane>-Verdict: BLOCK` instead. A maintainer reasoning from that
    # zero repeats the measurement error this change exists to correct, so the
    # retracted figures must not be the workflow's stated ground.
    comment = _readiness_step_comment("supersessions")
    assert "559" in comment, comment
    assert "ZERO occurrences" not in comment, comment
    assert "219 bot comments" not in comment, comment


def _readiness_step_comment(step_id: str) -> str:
    """The comment block immediately above a step, which yaml.safe_load discards.

    The safety argument lives in comments, so a test that only reads parsed steps
    cannot see it at all -- and an unreadable claim is exactly how a retracted
    measurement survives in tree.
    """
    text = (ROOT / ".github" / "workflows" / "pr-readiness.yml").read_text(encoding="utf-8")
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.strip() == "id: {}".format(step_id):
            block, j = [], i
            while j >= 0:
                stripped = lines[j].strip()
                if stripped.startswith("#"):
                    block.append(stripped)
                elif stripped.startswith("- name:") or stripped.startswith("id:"):
                    pass
                elif stripped == "":
                    pass
                elif block:
                    break
                j -= 1
            return "\n".join(reversed(block))
    raise AssertionError("no step with id {}".format(step_id))


def test_the_verdict_step_consumes_this_gates_outputs_by_name() -> None:
    """A rename of the step's outputs must not silently empty the env.

    The verdict script branches on `$SUPERSESSION_OK` and reads
    `$SUPERSESSION_DROPPED`. Both are interpolated from this step's outputs in the
    verdict step's `env`, and nothing else re-derives them -- so renaming `ok` or
    `dropped` would leave both variables empty, both `case` arms falling through,
    and every other test in this file still green. Mirrors
    test_pr_readiness_dispositions.py's assertion for the sibling gate.
    """
    env = _readiness_step("verdict")["env"]
    assert env["SUPERSESSION_OK"] == "${{ steps.supersessions.outputs.ok }}"
    assert env["SUPERSESSION_DROPPED"] == "${{ steps.supersessions.outputs.dropped }}"
    ids = [step.get("id") for step in _readiness_steps()]
    assert ids.index("supersessions") < ids.index("verdict")


def test_the_gate_step_cannot_fail_the_readiness_job() -> None:
    """A failed step skips the publish and strands the status pending forever."""
    script = _readiness_step("supersessions")["run"]
    assert "set -uo pipefail" in script
    assert "set -e" not in script
    assert "exit 1" not in script


def _run_gate_step(tmp_path: Path, gate_source: str | None):
    """Execute the readiness step's real shell against a stubbed gate script.

    The textual pins above prove the step NAMES the gate. They cannot prove its
    jq paths, its heredoc output or its never-fail property, and a step that
    silently always reports ok=false would strand the required status pending
    forever -- a failure indistinguishable from the gate simply never answering.
    """
    import os
    import subprocess

    tmp_path.mkdir(parents=True, exist_ok=True)
    gate = tmp_path / "stub_gate.py"
    if gate_source is not None:
        gate.write_text(gate_source)
    output = tmp_path / "github_output"
    output.touch()
    env = {
        **os.environ,
        "GITHUB_OUTPUT": str(output),
        "GH_TOKEN": "stub",
        "REPO": "kirodotdev/KiroCrew",
        "PR": "13951",
        "SHA": HEAD,
        "GATE": str(gate),
    }
    proc = subprocess.run(
        ["bash", "-c", _readiness_step("supersessions")["run"]],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
    )
    outputs: dict[str, str] = {}
    lines = output.read_text().splitlines()
    i = 0
    while i < len(lines):
        key, _, value = lines[i].partition("=")
        if value.startswith("<<"):
            delim, body = value[2:], []
            i += 1
            while i < len(lines) and lines[i] != delim:
                body.append(lines[i])
                i += 1
            outputs[key] = "\n".join(body).strip("\n")
        else:
            key2, _, value2 = lines[i].partition("<<")
            if value2:
                delim, body = value2, []
                i += 1
                while i < len(lines) and lines[i] != delim:
                    body.append(lines[i])
                    i += 1
                outputs[key2] = "\n".join(body).strip("\n")
            else:
                outputs[key] = value
        i += 1
    return proc, outputs


def _stub(payload: dict) -> str:
    """A gate script that prints ``payload`` as JSON.

    The JSON is embedded as a Python STRING literal, not spliced as source: a
    dict rendered by json.dumps carries bare ``true``/``null``, which is not
    valid Python, so the stub would crash and every assertion would read as a
    broken step rather than a broken stub.
    """
    import json as _json

    return "print({!r})\n".format(_json.dumps(payload))


@needs_posix_shell
def test_the_step_surfaces_a_dropped_block_as_an_output(tmp_path: Path) -> None:
    proc, out = _run_gate_step(
        tmp_path,
        _stub({"ok": True, "blocking_dropped": ["GPT"], "superseded": 1, "lanes_seen": 3}),
    )
    assert proc.returncode == 0, proc.stderr
    assert out["ok"] == "true"
    assert out["dropped"] == "GPT"


@needs_posix_shell
def test_the_step_passes_a_clean_reading_through_with_no_blockers(tmp_path: Path) -> None:
    proc, out = _run_gate_step(
        tmp_path,
        _stub({"ok": True, "blocking_dropped": [], "superseded": 4, "lanes_seen": 5}),
    )
    assert proc.returncode == 0, proc.stderr
    assert out["ok"] == "true"
    # Four ordinary same-head re-samples and NO blocker: `superseded` is not a gate.
    assert out["dropped"] == ""


@needs_posix_shell
def test_an_unknown_reading_yields_ok_false_and_never_fails_the_step(tmp_path: Path) -> None:
    proc, out = _run_gate_step(
        tmp_path,
        _stub(
            {"ok": False, "blocking_dropped": [], "superseded": 0, "lanes_seen": 0, "error": "x"}
        ),
    )
    assert proc.returncode == 0, proc.stderr
    assert out["ok"] == "false"
    assert out["dropped"] == ""


@needs_posix_shell
def test_a_crashing_or_missing_gate_yields_ok_false_and_never_fails_the_step(
    tmp_path: Path,
) -> None:
    crashed, out = _run_gate_step(tmp_path / "crash", "import sys\nsys.exit(3)\n")
    assert crashed.returncode == 0, crashed.stderr
    assert out["ok"] == "false"

    # A DIFFERENT directory: reusing the one above leaves the stub in place, so
    # the "missing" arm would silently exercise the crash arm again.
    missing, out2 = _run_gate_step(tmp_path / "absent", None)
    assert missing.returncode == 0, missing.stderr
    assert out2["ok"] == "false"
    assert "not found" in missing.stderr


def test_the_gate_prints_parseable_json_and_exits_zero_on_unknown(capsys) -> None:
    """A required control reads the JSON; ok False must be pending, not red.

    ``bounded_run`` is the seam, not ``run``: the gate passes the bounded runner
    into every fetch, so stubbing ``run`` leaves the gate issuing a real
    ``gh api`` call against api.github.com and the whole test passes on any
    outcome -- including one where nothing was evaluated. So stub the runner that
    is called, and assert the JSON rather than only the exit status.
    """
    status = load_skill_script("supersession_gate_status", STATUS)
    calls = []

    def _refuse(args, timeout=None):
        calls.append(list(args))
        return 1, "", "no network"

    status.bounded_run = _refuse
    status._GATE_READ_BACKOFF_SECS = (0, 0)
    rc = status.main(
        [
            "pr_status.py",
            "--supersession-gate",
            "--repo",
            "o/r",
            "--pr",
            "1",
            "--head",
            HEAD,
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is False, payload
    assert payload["error"], payload
    assert payload["lanes_seen"] == 0 and payload["blocking_dropped"] == [], payload
    # The stub was reached, so the refusal above is what produced the UNKNOWN --
    # not an argument-validation path that never attempted a read.
    assert calls and calls[0][0] == "gh", calls
