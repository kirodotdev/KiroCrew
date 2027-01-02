"""The kirocrew CLI, run by an app backend that never loaded the audit client, keeps the real writer.

A backend hands its children the spawn marker, its name, the gateway origin, its secret and
the route signal. The first process to ask for the route client claims it. A CLI child of
a backend that never imported ``apps/sel_client`` (any non-Python backend) would claim it
and get a client with no ``verify_integrity``, so the CLI entrypoint never owns the client.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX spawn environment")


def test_a_cli_child_of_a_backend_does_not_claim_the_client(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_")}
    env.update(
        {
            "KIROCREW_HOME": str(tmp_path / "crew"),
            "HOME": str(tmp_path / "home"),
            "KIROCREW_SPAWNED": "1",
            "KIROCREW_APP_NAME": "child-app",
            "KIROCREW_GATEWAY_ORIGIN": "http://127.0.0.1:9",
            "KIROCREW_PROXY_SECRET": "per-app-secret",
            "KIROCREW_SEL_ROUTE": "1",
        }
    )
    (tmp_path / "home").mkdir()
    done = subprocess.run(
        [sys.executable, "-m", "kiro_crew", "security", "verify"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    out = done.stdout + done.stderr
    assert "AttributeError" not in out, out
    assert "UNVERIFIABLE" in out, out
