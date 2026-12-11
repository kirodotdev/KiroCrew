"""``import kiro_crew.cli_server`` must not load the gateway process or the dashboard handlers.

``kirocrew status``, ``stop``, ``restart``, ``logs``, ``token``, ``logout`` and
``gateway-pid`` import ``cli_server`` and never start the gateway. ``run_gateway`` (from
``slack.gateway``) and the dashboard fallback-page marker (from ``dashboard.handlers.core``)
were bound at module scope, so each of them loaded the whole handler tree, numpy and the
channel adapters. The check runs in a fresh interpreter: the warm test process already holds
them.
"""

from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

_DEFERRED = (
    "kiro_crew.slack.gateway",
    "kiro_crew.dashboard.handlers",
    "kiro_crew.dashboard.handlers.core",
)


def test_cli_server_import_leaves_the_gateway_process_modules_unloaded(tmp_path: Path) -> None:
    code = (
        "import sys; import kiro_crew.cli_server; "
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


def test_run_gateway_seam_forwards_to_the_gateway_module(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import cli_server
    from kiro_crew.slack import gateway

    seen: dict[str, object] = {}

    async def _fake(cfg, **kwargs):
        seen["cfg"] = cfg
        seen["kwargs"] = kwargs
        return "ran"

    monkeypatch.setattr(gateway, "run_gateway", _fake)

    assert asyncio.run(cli_server.run_gateway("cfg", no_crons=True)) == "ran"
    assert seen == {"cfg": "cfg", "kwargs": {"no_crons": True}}


def test_the_fallback_page_marker_has_one_definition() -> None:
    from kiro_crew import cli_server, cli_server_requests
    from kiro_crew.dashboard import urls
    from kiro_crew.dashboard.handlers import core

    marker = urls.DASHBOARD_HTML_NOT_FOUND_MARKER
    assert marker == "Dashboard HTML not found"
    assert core.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert cli_server.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert cli_server_requests.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert core._DASHBOARD_HTML_NOT_FOUND.startswith(f"<h1>{marker}</h1>")
