"""The KAS Publish workflow keeps the engine out of the repository and out of PRs.

`.github/workflows/kas-publish.yml` holds an AWS role and a write token, and it
handles a payload that is not this repository's code. This pins what keeps that
safe: it starts only on a schedule or by hand, only from main of this
repository and only while switched on; the credentials live in one job in the
`kas-publish` environment; the payload is staged under ``$RUNNER_TEMP`` and is
never uploaded as a run artifact; and every action is pinned to a commit.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "kas-publish.yml"


def _load() -> tuple[str, dict]:
    text = WORKFLOW.read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def test_starts_only_on_a_schedule_or_by_hand() -> None:
    _, wf = _load()
    # PyYAML reads the bare `on:` key as boolean True.
    assert set(wf[True]) == {"schedule", "workflow_dispatch"}
    assert wf["permissions"] == {"contents": "read"}


def test_one_job_on_main_in_the_publish_environment_holds_the_credentials() -> None:
    _, wf = _load()
    assert set(wf["jobs"]) == {"publish"}
    job = wf["jobs"]["publish"]
    assert "github.repository == 'kirodotdev/KiroCrew'" in job["if"]
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "vars.KAS_PUBLISH" in job["if"]
    assert job["environment"] == "kas-publish"
    assert job["permissions"]["id-token"] == "write"
    assert "container" not in job


def test_the_payload_stays_outside_the_checkout_and_is_never_uploaded() -> None:
    text, wf = _load()
    assert "upload-artifact" not in text
    assert "set -x" not in text
    steps = wf["jobs"]["publish"]["steps"]
    runs = "\n".join(s.get("run", "") for s in steps)
    for flag in ("--work", "--out", "--kas-dir"):
        for m in re.finditer(rf'{flag} "([^"]*)"', runs):
            assert m.group(1).startswith("$STAGE"), (flag, m.group(1))
    assert 'stage="$RUNNER_TEMP/kas"' in runs
    assert steps[-1]["if"] == "always()" and "rm -rf" in steps[-1]["run"]


def test_every_action_is_pinned_to_a_commit() -> None:
    _, wf = _load()
    for step in wf["jobs"]["publish"]["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_a_dry_run_opens_nothing() -> None:
    _, wf = _load()
    propose = next(s for s in wf["jobs"]["publish"]["steps"] if s.get("name") == "Propose the pin")
    assert "env.DRY_RUN != 'true'" in propose["if"]
    assert "inputs.dry_run" in wf["jobs"]["publish"]["env"]["DRY_RUN"]
    assert wf[True]["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True


def test_a_release_already_served_is_never_published_again() -> None:
    _, wf = _load()
    step = next(
        s for s in wf["jobs"]["publish"]["steps"] if s.get("name", "").startswith("Publish both")
    )
    run = step["run"]
    assert '[ "$NORMAL_SERVED" != true ]' in run and '[ "$AL2_SERVED" != true ]' in run
    assert run.count("kas_bundle_publish.py") == 2
