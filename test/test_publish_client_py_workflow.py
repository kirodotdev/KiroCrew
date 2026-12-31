"""The kirocrew-client publish workflow holds the PyPI credential in one job.

`.github/workflows/publish-client-py.yml` uploads `kirocrew-client` to PyPI with
Trusted Publishing. This pins what keeps that safe: it starts only on a
`kirocrew-client-v*` tag or by hand; only the `publish` job, in the `pypi`
environment, may mint the OIDC token, and it checks out no code; every action
is pinned to a commit; and a rerun skips files already on PyPI.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish-client-py.yml"


def _load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_starts_only_on_a_client_tag_or_by_hand() -> None:
    wf = _load()
    # PyYAML reads the bare `on:` key as boolean True.
    assert set(wf[True]) == {"push", "workflow_dispatch"}
    assert wf[True]["push"] == {"tags": ["kirocrew-client-v*"]}
    assert wf["permissions"] == {"contents": "read"}


def test_only_the_publish_job_holds_the_oidc_token() -> None:
    jobs = _load()["jobs"]
    holders = [name for name, job in jobs.items() if "id-token" in (job.get("permissions") or {})]
    assert holders == ["publish"]
    publish = jobs["publish"]
    assert publish["permissions"] == {"id-token": "write"}
    assert publish["environment"]["name"] == "pypi"
    assert publish["needs"] == "build"
    assert not any("actions/checkout" in s.get("uses", "") for s in publish["steps"])


def test_every_action_is_pinned_to_a_commit() -> None:
    for job in _load()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_a_rerun_skips_files_already_on_pypi() -> None:
    steps = _load()["jobs"]["publish"]["steps"]
    upload = [s for s in steps if s.get("uses", "").startswith("pypa/gh-action-pypi-publish@")]
    assert len(upload) == 1
    assert upload[0]["with"]["skip-existing"] is True
