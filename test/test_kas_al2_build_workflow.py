"""The KAS AL2 Build workflow stays a build-only, manual run.

`.github/workflows/kas-al2-build.yml` builds the Amazon Linux 2 KAS pieces and
uploads them as run artifacts only. Publishing needs a reviewed environment and
an upload role that do not exist yet, so this pins what keeps it build only:
manual dispatch, read-only token, no secrets or cloud credentials, and every
piece and architecture built on a host of that architecture.
"""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "kas-al2-build.yml"


def _load() -> tuple[str, dict]:
    text = WORKFLOW.read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def test_runs_only_on_manual_dispatch_with_a_read_only_token() -> None:
    _, wf = _load()
    # PyYAML reads the bare `on:` key as boolean True.
    assert set(wf[True]) == {"workflow_dispatch"}
    assert wf["permissions"] == {"contents": "read"}
    for name, job in wf["jobs"].items():
        assert "permissions" not in job, name
        assert "environment" not in job, name
        assert "container" not in job, name


def test_reads_no_secret_and_assumes_no_cloud_role() -> None:
    text, _ = _load()
    for needle in ("secrets.", "id-token", "configure-aws-credentials", "aws s3", "gh release"):
        assert needle not in text, needle


def test_builds_every_piece_on_a_host_of_its_architecture() -> None:
    _, wf = _load()
    matrix = wf["jobs"]["build"]["strategy"]["matrix"]
    assert {"node", "onnxruntime"} <= set(matrix["piece"])
    assert {"x64", "arm64"} <= set(matrix["arch"])
    runners = {row["arch"]: row["runner"] for row in matrix["include"]}
    assert set(matrix["arch"]) <= runners.keys()
    for row in matrix["include"]:
        assert row["runner"].endswith("-arm") == (row["arch"] == "arm64")
    verify = wf["jobs"]["verify-onnxruntime"]["strategy"]["matrix"]["include"]
    assert {row["arch"]: row["runner"] for row in verify} == runners
