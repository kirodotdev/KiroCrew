"""Kiro Crew Server in the browser: connect, chat on a runner, share, suspend.

Each journey gets a gateway of its own beside a whole server setup
(:mod:`kirocrew_server_rig`: the server, its runner or a stand-in sandbox service, all
real processes), then runs one test of ``website/playwright/kirocrew-server.spec.ts``
against the two. Nothing is mocked but the model and the sandboxes. The same
journeys are held over HTTP by ``test/integration/test_kirocrew_server_journeys.py``;
this lane holds what only a browser shows: the sign-in in its own tab, the picker,
the Share dialog and the server's pages.

Gated like the rest of the browser gate: ``KIROCREW_E2E`` collects it,
``KIROCREW_E2E_REQUIRE`` turns an unresolved toolchain into a failure. Set
``KIROCREW_SERVER_UI_SHOTS`` to a folder to keep a picture of each step.
See docs/ci/e2e-gate.md.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from e2e.test_memory_ui_evidence import (  # noqa: F401
    _passed_specs_in_file,
    _patch_config,
    toolchain,
)
from kirocrew_server_rig import Rig, kirocrew_server_rig

pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("KIROCREW_E2E"),
        reason="Set KIROCREW_E2E=1 for the Kiro Crew Server browser journeys",
    ),
    pytest.mark.skipif(sys.platform != "linux", reason="the sandbox stand-in reads /proc"),
]

SPEC = "playwright/kirocrew-server.spec.ts"
SHOTS_ENV = "KIROCREW_SERVER_UI_SHOTS"
#: Above the spec's own ceiling for its one test, so Playwright names what failed.
RUN_SECS = 300


def _run(title: str, rig: Rig, website: Path, node_dir: str, tmp: Path) -> None:
    """The one spec test ``title`` selects, against a fresh gateway and ``rig``."""
    from kiro_crew.testing.harness import spawn_feature_gateway

    def previewed(data: dict[str, Any]) -> dict[str, Any]:
        # The preview a person turns on, the first-run intro already seen, and the
        # browser's own light or dark, which the pictures switch.
        data.setdefault("dashboard", {}).update(
            {
                "crewmates_onboarded": True,
                "feature_previews": {"session_environments": True},
                "theme_mode": "system",
            }
        )
        # The agent is the packaged fake, and CI's container has no sandbox to give it.
        data.setdefault("agent", {})["sandbox_allow_unsandboxed_exec"] = True
        return data

    report = tmp / "report.json"

    def prepare(env: dict[str, str], _cwd: Path) -> None:
        _patch_config(Path(env["KIROCREW_HOME"]), previewed)

    with spawn_feature_gateway(fixture="minimal", approval="reads", before_spawn=prepare) as gw:
        env = {
            **os.environ,
            "PATH": node_dir + os.pathsep + os.environ.get("PATH", ""),
            "PLAYWRIGHT_BASE_URL": f"http://localhost:{gw.port}",
            "PLAYWRIGHT_TOKEN": gw.token,
            "PLAYWRIGHT_STORAGE_STATE": str(tmp / "state.json"),
            "PLAYWRIGHT_RUN_KIROCREW_SERVER": "1",
            "KIROCREW_SERVER_URL": rig.url,
            "KIROCREW_SERVER_SHOTS": os.environ.get(SHOTS_ENV, ""),
            "KIROCREW_E2E_EPHEMERAL": "1",
            "CI": "1",
            "PLAYWRIGHT_JSON_OUTPUT_NAME": str(report),
        }
        rc = subprocess.call(
            [
                str(website / "node_modules" / ".bin" / "playwright"),
                "test",
                str(website / SPEC),
                *("--config", str(website / "playwright.config.ts")),
                *("--grep", f"authenticate|{title}"),
                *("--output", str(tmp / "output")),
                *("--reporter=line,json", "--retries=0"),
            ],
            cwd=str(tmp),
            env=env,
            timeout=RUN_SECS,  # flake-ok: a ceiling on the whole browser run
        )
        said = "" if rc == 0 else f"{gw.diagnostics()}\n{rig.logs()}"
    assert rc == 0, f"playwright exited {rc}\n{said}"
    passed = _passed_specs_in_file(
        json.loads(report.read_text(encoding="utf-8")).get("suites", []), Path(SPEC).name
    )
    assert passed == 1, f"expected the one test {title!r} selects, got {passed}"


@pytest.fixture
def previewable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A development gateway, the only kind that offers the preview."""
    monkeypatch.setenv("KIROCREW_DEV_MODE", "1")


def test_a_chat_on_a_runner_is_shared(toolchain, previewable, tmp_path: Path) -> None:  # noqa: F811
    with kirocrew_server_rig(tmp_path / "rig") as rig:
        rig.runner(rig.pool("Linux"), "linux-1")
        _run("is shared from there", rig, *toolchain, tmp_path)


def test_a_suspended_chat_comes_back(toolchain, previewable, tmp_path: Path) -> None:  # noqa: F811
    with kirocrew_server_rig(tmp_path / "rig") as rig:
        # Nothing is held first, so a chat let go of is suspended at once.
        hold = {"minutes": 0, "max_minutes": 0}
        rig.cloud(rig.pool("Cloud", autoscale={"max": 2}, hold=hold))
        _run("a suspended chat comes back", rig, *toolchain, tmp_path)
        (box,) = rig.sandboxes()
        assert box["seen"] == ["running", "paused", "running"]
