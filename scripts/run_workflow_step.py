#!/usr/bin/env python3
"""Run the shell of one CI step on this checkout, for a check that has no script.

    python3 scripts/run_workflow_step.py code-review.yml autosde-rules \\
        "Check frontend blocking rules" "Check backend security rules"

Some rules are a few greps written inside a workflow. A copy of them would drift, and
moving them out of the workflow would change a check that runs from the pull request's
own copy on purpose. So this reads the step's ``run:`` text and runs that, in the step's
``working-directory``, with ``BASE`` set to the merge base and ``HEAD`` to HEAD.

``--setup "Install woke"`` runs a step that installs what the check needs. It gets a
``RUNNER_TEMP`` of its own, which is removed at the end, and what it adds to
``GITHUB_PATH`` is on the later steps' ``PATH``. When it fails, nothing was checked.

A step whose text or ``env:`` holds a ``${{ }}`` other than those two names needs a value
only a runner has, and is refused (exit 2). The steps are read with GNU grep's ``-P``;
without it a grep fails, its ``if`` reads that as "nothing found", and the step passes, so
that is refused too.

Exit: 0 every step passed | 1 a step found something | 2 a step cannot run here
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
KNOWN_ENV = {"BASE", "HEAD"}
SETUP_TIMEOUT_SECS = 300


def step(workflow: str, job: str, name: str) -> dict:
    """The named step; ValueError when it is gone or needs a value only a runner has."""
    path = ROOT / ".github" / "workflows" / workflow
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    found = [s for s in jobs.get(job, {}).get("steps", []) if s.get("name") == name]
    if len(found) != 1 or "run" not in found[0]:
        raise ValueError(f"{workflow}: job {job} has no one step {name!r} with a run: text")
    given = {key: str(value) for key, value in found[0].get("env", {}).items()}
    fixed = {key: value for key, value in given.items() if key not in KNOWN_ENV}
    if "${{" in found[0]["run"] or any("${{" in value for value in fixed.values()):
        raise ValueError(f"{workflow}: {name!r} needs more than BASE and HEAD")
    return {**found[0], "env": fixed}


def _run(found: dict, env: dict[str, str], **limits: int) -> subprocess.CompletedProcess[str]:
    """One step in the runner's own default shell for a ``run:`` text."""
    extra = Path(env["GITHUB_PATH"]).read_text(encoding="utf-8").splitlines()
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", found["run"]],
        cwd=ROOT / found.get("working-directory", "."),
        env={**env, **found["env"], "PATH": os.pathsep.join([*extra, env["PATH"]])},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        **limits,
    )


def _line(argv: list[str]) -> str:
    done = subprocess.run(
        argv, cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace", timeout=60
    )
    if done.returncode:
        raise ValueError(f"{' '.join(argv)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("workflow")
    parser.add_argument("job")
    parser.add_argument("steps", nargs="+")
    parser.add_argument("--base", default="refs/remotes/origin/main")
    parser.add_argument("--setup", action="append", default=[], metavar="STEP")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="workflow-step-") as temp:
        try:
            setup = [step(args.workflow, args.job, name) for name in args.setup]
            steps = [step(args.workflow, args.job, name) for name in args.steps]
            if subprocess.run(["grep", "-qP", "^x$"], input=b"x\n", timeout=60).returncode:
                raise ValueError("this grep has no -P; the step would pass without a look")
            added = Path(temp, "github-path")
            added.touch()
            env = {
                **os.environ,
                "BASE": _line(["git", "merge-base", args.base, "HEAD"]),
                "HEAD": _line(["git", "rev-parse", "HEAD"]),
                "RUNNER_TEMP": temp,
                "GITHUB_PATH": str(added),
            }
            for found in setup:
                done = _run(found, env, timeout=SETUP_TIMEOUT_SECS)
                if done.returncode:
                    raise ValueError(f"{found['name']} failed:\n{done.stdout}{done.stderr}")
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        failed = 0
        for found in steps:
            done = _run(found, env)
            if done.returncode:
                failed = 1
                print(f"{found['name']}:\n{done.stdout}{done.stderr}")
    if not failed:
        print(f"{len(steps)} step(s) of {args.workflow} found nothing.")
    return failed


if __name__ == "__main__":
    sys.exit(main())
