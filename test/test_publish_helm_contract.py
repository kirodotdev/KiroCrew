"""Contract tests for the Helm chart publish lane.

* release.yml publishes the chart on every release, after publish-docker, from
  that lane's own outputs: the chart can only pin the image its release pushed.
* The stamp step writes the release version and image into the chart, and
  refuses a malformed version, digest or repository instead of publishing it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "publish-helm.yml"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
CHART_DIR = ROOT / "deploy" / "helm" / "kiro-crew"
DIGEST = "sha256:" + "ab" * 32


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


def _host_has_gnu_sed() -> bool:
    """The stamp step runs GNU `sed -i` under bash, as on the Linux runner."""
    if shutil.which("bash") is None or shutil.which("sed") is None:
        return False
    probe = subprocess.run(
        ["sed", "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    return probe.returncode == 0 and "GNU" in probe.stdout


@pytest.mark.skipif(not _host_has_gnu_sed(), reason="the stamp step needs GNU sed and bash")
class TestStampStep:
    def _run(self, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
        chart = tmp_path / "deploy" / "helm" / "kiro-crew"
        shutil.copytree(CHART_DIR, chart)
        script = tmp_path / "stamp.sh"
        script.write_text(_stamp_script(), encoding="utf-8", newline="\n")
        return subprocess.run(
            ["bash", "-e", str(script)],
            cwd=tmp_path,
            env={**os.environ, "CHART_DIR": "deploy/helm/kiro-crew", **env},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=False,
        )

    def test_stamps_version_app_version_and_image(self, tmp_path: Path) -> None:
        result = self._run(
            tmp_path,
            RELEASE_VERSION="0.18.0-rc.2",
            IMAGE_DIGEST=DIGEST,
            IMAGE_REPOSITORY="ghcr.io/example/kirocrew",
        )
        assert result.returncode == 0, result.stderr
        chart = tmp_path / "deploy" / "helm" / "kiro-crew"
        meta = yaml.safe_load((chart / "Chart.yaml").read_text(encoding="utf-8"))
        assert meta["version"] == "0.18.0-rc.2"
        assert meta["appVersion"] == "0.18.0-rc.2"
        assert "--version 0.18.0-rc.2`" in meta["description"]
        # The packaged README's commands name the same chart version.
        readme = (chart / "README.md").read_text(encoding="utf-8")
        commands = [line for line in readme.splitlines() if "charts/kiro-crew --version " in line]
        assert commands
        assert all("charts/kiro-crew --version 0.18.0-rc.2" in line for line in commands)
        values = yaml.safe_load((chart / "values.yaml").read_text(encoding="utf-8"))
        assert values["image"]["repository"] == "ghcr.io/example/kirocrew"
        assert values["image"]["digest"] == DIGEST
        # The sidecar's own pinned image is left alone.
        source = yaml.safe_load((CHART_DIR / "values.yaml").read_text(encoding="utf-8"))
        assert (
            values["workloadIdentity"]["sidecar"]["image"]
            == source["workloadIdentity"]["sidecar"]["image"]
        )

    @pytest.mark.parametrize(
        ("version", "digest", "repository"),
        [
            ("0.18", DIGEST, "ghcr.io/example/kirocrew"),
            ("0.18.0", "sha256:short", "ghcr.io/example/kirocrew"),
            ("0.18.0", DIGEST, "docker.io/example/kirocrew"),
        ],
    )
    def test_refuses_a_malformed_input(
        self, tmp_path: Path, version: str, digest: str, repository: str
    ) -> None:
        result = self._run(
            tmp_path, RELEASE_VERSION=version, IMAGE_DIGEST=digest, IMAGE_REPOSITORY=repository
        )
        assert result.returncode != 0
        assert "::error::" in result.stdout
        chart = tmp_path / "deploy" / "helm" / "kiro-crew"
        for name in ("Chart.yaml", "README.md"):
            stamped = (chart / name).read_text(encoding="utf-8")
            assert stamped == (CHART_DIR / name).read_text(encoding="utf-8")
