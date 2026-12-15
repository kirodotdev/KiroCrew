"""boot.sh's gateway environment keeps the workspace root inside the scratch home."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

BOOT_SH = Path(__file__).resolve().parents[2] / "scripts" / "gui-user-test" / "boot.sh"


def _gateway_env_block() -> str:
    """The ``env \\`` command that starts the gateway, ending in a printenv."""
    lines = BOOT_SH.read_text(encoding="utf-8").splitlines()
    start = lines.index("env \\")
    end = next(i for i in range(start, len(lines)) if lines[i].lstrip().startswith("setsid "))
    return "\n".join(lines[start:end] + ["  printenv KIROCREW_WORKSPACE"])


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("inherited", [None, "/somewhere/else/kirocrew-workspace"])
def test_the_gateway_workspace_root_is_inside_the_boot_home(
    tmp_path: Path, inherited: str | None
) -> None:
    home_dir = tmp_path / "gui-home"
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_WORKSPACE"}
    if inherited is not None:
        env["KIROCREW_WORKSPACE"] = inherited
    env.update(HOME_DIR=str(home_dir), FAKE_BACKEND="fake-backend")
    out = subprocess.run(
        ["bash", "-c", _gateway_env_block()],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert out.stdout.strip() == str(home_dir / "kirocrew-workspace")
