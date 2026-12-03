"""``import kiro_crew.cli_commands`` must not load the gateway-start module.

Every ``kirocrew cron|learn|app|...`` subcommand imports ``cli_commands`` first.
It took ``_marker_port`` and ``resolve_client_port`` from ``cli_server``, which
re-exports them from ``port_resolution`` and pulls the gateway, Slack and
dashboard handler modules with it. The check runs in a fresh interpreter: the
warm test process already holds them.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

_DEFERRED = ("kiro_crew.cli_server", "kiro_crew.slack.gateway")


def test_cli_commands_import_leaves_the_gateway_start_modules_unloaded(tmp_path: Path) -> None:
    code = (
        "import sys; import kiro_crew.cli_commands; "
        f"print(repr([m for m in {list(_DEFERRED)!r} if m in sys.modules]))"
    )
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    assert ast.literal_eval(res.stdout.strip()) == []
