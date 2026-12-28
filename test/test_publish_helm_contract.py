"""Contract tests for the Helm chart publish lane.

* release.yml publishes the chart on every release, after publish-docker, from
  that lane's own outputs: the chart can only pin the image its release pushed.
* The stamp step validates the release version, digest and repository and
  writes them into the chart files helm packages. It is read as text here,
  not run: it is a Linux-runner bash step (GNU sed), and running it on every
  test host is a portability project of its own.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "publish-helm.yml"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _stamp_script() -> str:
    steps = _load(WORKFLOW)["jobs"]["publish-helm"]["steps"]
    return next(s["run"] for s in steps if s.get("name") == "Stamp the release version and image")


def test_release_calls_the_chart_lane_with_publish_docker_outputs() -> None:
    job = _load(RELEASE)["jobs"]["publish-helm"]
    assert job["uses"] == "./.github/workflows/publish-helm.yml"
    assert {"version", "publish-docker"} <= set(job["needs"])
    assert "needs.publish-docker.result == 'success'" in job["if"]
    assert job["with"]["version"] == "${{ needs.version.outputs.version }}"
    assert job["with"]["image_digest"] == "${{ needs.publish-docker.outputs.digest }}"
    assert job["with"]["image_repository"] == "${{ needs.publish-docker.outputs.image }}"
    assert job["with"]["require_public_access"] is True
    assert "secrets" not in job


def test_the_lane_accepts_a_call_and_keeps_the_existing_version_guard() -> None:
    workflow = _load(WORKFLOW)
    # PyYAML reads the bare `on` key as True.
    call = workflow[True]["workflow_call"]["inputs"]
    assert {"version", "image_digest", "image_repository"} <= set(call)
    assert all(call[name]["required"] for name in ("version", "image_digest", "image_repository"))
    job = workflow["jobs"]["publish-helm"]
    assert "inputs.version != ''" in job["if"]
    names = [s.get("name") for s in job["steps"]]
    # Stamping happens before the version is read, linted or pushed.
    assert names.index("Stamp the release version and image") < names.index(
        "Resolve chart reference"
    )
    push = next(s for s in job["steps"] if s.get("name") == "Package and push")
    assert "steps.existing.outputs.exists == 'false'" in push["if"]
    # A re-run that finds the version published checks it pins this release's image.
    recheck = next(
        s
        for s in job["steps"]
        if s.get("name") == "Check the existing chart pins this release's image (re-run)"
    )
    assert "steps.existing.outputs.exists == 'true'" in recheck["if"]
    assert "inputs.version != ''" in recheck["if"]
    assert "${IMAGE_REPOSITORY}@${IMAGE_DIGEST}" in recheck["run"]


def test_the_stamp_step_validates_its_inputs_and_writes_every_packaged_file() -> None:
    script = _stamp_script()
    # Each input is checked before anything is written.
    for check in (
        r"^ghcr\.io/[a-z0-9._-]+/kirocrew$",
        r"^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$",
        r"^sha256:[0-9a-f]{64}$",
    ):
        assert check in script, check
    assert script.index("exit 1") < script.index("sed -i")
    # Chart.yaml, values.yaml and the packaged README all carry the release.
    for target in ('"$CHART"', '"$VALUES"', '"$README"'):
        assert target in script, target
