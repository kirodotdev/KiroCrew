"""A cron entry registration refuses is shown where the person acts, not only logged.

Registration vets each app cron entry (the script file, the command) and writes it
to the scheduler. An entry it refuses, or fails to write, was skipped with a
warning in the gateway log alone, so enable, Sync and ``kirocrew app enable``
answered success while the Schedule page stayed empty. Each such entry now comes
back to the caller as one line naming it and the reason, and the enable and update
routes answer those lines as ``warnings`` (which the dashboard and the CLI print).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.manager import AppResult, app_dir, enable_app, update_app
from kiro_crew.cron import CronService

CRON = f"{APP}/tick"
MISSING = {"name": "tick", "every": 600, "script": "scripts/tick.py:run"}
MISSING_FILE = str(Path("scripts", "tick.py"))


def _install_with(tmp_path: Path, entry: dict[str, Any]) -> None:
    _install(tmp_path, crons=[entry], permissions={"cron": True})


def _app_jobs(svc: CronService) -> list[str]:
    return [j.name for j in svc.list_jobs(include_disabled=True) if j.created_by == f"app:{APP}"]


@pytest.mark.asyncio
async def test_enable_answers_a_refused_script_cron_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with(tmp_path, MISSING)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    app = _make_app(dashboard_user="owner")
    svc = CronService(base_dir=home / "crons")
    app["state"].crons = svc

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/apps/{APP}/enable")
        assert resp.status == 200
        body = await resp.json()

    assert _app_jobs(svc) == []
    [line] = body["warnings"]
    assert line.startswith(f"cron {CRON!r} was not scheduled: ")
    assert MISSING_FILE in line
    assert "crons_refused" not in body.get("hooks", {})


@pytest.mark.asyncio
async def test_sync_answers_a_refused_script_cron_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with(tmp_path, MISSING)
    enable_app(APP)
    monkeypatch.setattr(
        routes_mod,
        "update_app",
        lambda source, expected_name=None: AppResult(ok=True, name=APP, message="updated"),
    )
    monkeypatch.setattr(routes_mod, "deregister_app", lambda n, **_: None)
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    app = _make_app(dashboard_user="owner")
    svc = CronService(base_dir=home / "crons")
    app["state"].crons = svc

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/apps/{APP}/update", json={})
        assert resp.status == 200
        body = await resp.json()

    assert _app_jobs(svc) == []
    [line] = body["warnings"]
    assert line.startswith(f"cron {CRON!r} was not scheduled: ")
    assert MISSING_FILE in line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        (f"/api/apps/{APP}/enable", {}),
        (f"/api/apps/{APP}/update", {}),
        (f"/api/apps/{APP}/update", {"source": f"registry:{APP}"}),
        ("/api/apps/registry/install", {"name": APP}),
        ("/api/apps/registry/install-stream", {"name": APP}),
    ],
    ids=["enable", "update-local", "update-registry", "install", "install-stream"],
)
async def test_a_refused_cron_joins_the_unknown_permission_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, body: dict[str, Any]
) -> None:
    """The dashboard shows ``warnings`` alone, so neither line may replace the other."""
    home = _setup_env(tmp_path, monkeypatch)
    _install(tmp_path, crons=[MISSING], permissions={"cron": True, "chat": True})
    if not path.endswith("/enable"):
        enable_app(APP)

    async def _from_registry(name: str, **_: Any) -> dict[str, Any]:
        result = update_app(tmp_path / "source" / APP, expected_name=name)
        assert result.ok, result.error
        return {**result.to_dict(), "warnings": list(result.warnings)}

    monkeypatch.setattr(routes_mod, "install_from_registry", _from_registry)
    monkeypatch.setattr(routes_mod, "git_unavailable_refusal", lambda name: None)
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    app = _make_app(dashboard_user="owner")
    app["state"].crons = CronService(base_dir=home / "crons")

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json=body)
        assert resp.status in (200, 201), await resp.text()
        text = await resp.text()

    if path.endswith("-stream"):
        text = text.split("event: done\ndata: ")[1].split("\n")[0]
    unknown, cron = json.loads(text)["warnings"]
    assert unknown.startswith("ignored unknown manifest keys") and "permissions.chat" in unknown
    assert cron.startswith(f"cron {CRON!r} was not scheduled: ")


def test_cli_enable_prints_a_refused_script_cron(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from kiro_crew.apps.bridges import register_app
    from kiro_crew.cli_commands_app import _register_app_crons_to_scheduler

    _setup_env(tmp_path, monkeypatch)
    _install_with(tmp_path, MISSING)
    enable_app(APP)
    register_app(APP)

    assert _register_app_crons_to_scheduler(APP) == []

    err = capsys.readouterr().err
    assert f"cron {CRON!r} was not scheduled: " in err
    assert MISSING_FILE in err


@pytest.mark.parametrize(
    ("entry", "vetting", "reason"),
    [
        pytest.param(
            {"name": "tick", "every": 600, "command": "echo hi"},
            {"_vet_shell_command": lambda command: "Error: command refused"},
            "Error: command refused",
            id="command-refused",
        ),
        pytest.param(
            {"name": "tick", "every": 600, "script": "job.py:run"},
            {"_vet_script_file": lambda path: "Error: script refused"},
            "Error: script refused",
            id="script-body-refused",
        ),
        # The scheduler itself refuses an app's model turn that names no agent.
        pytest.param({"name": "tick", "every": 600, "message": "hi"}, {}, "", id="write-refused"),
    ],
)
def test_each_refusal_reaches_the_caller(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: dict[str, Any],
    vetting: dict[str, Any],
    reason: str,
) -> None:
    import kiro_crew.mcp_cron as mcp_cron
    from kiro_crew.apps.bridges import register_app, register_app_crons_with_service

    home = _setup_env(tmp_path, monkeypatch)
    _install_with(tmp_path, entry)
    (app_dir(APP) / "job.py").write_text("def run(ctx):\n    return 'ok'\n")
    enable_app(APP)
    register_app(APP)
    for name, stand_in in vetting.items():
        monkeypatch.setattr(mcp_cron, name, stand_in)
    monkeypatch.setattr(mcp_cron, "_command_cron_platform_refusal", lambda: None)
    svc = CronService(base_dir=home / "crons")

    refused: list[str] = []
    registered = asyncio.run(register_app_crons_with_service(APP, svc, refused))

    assert registered == []
    assert _app_jobs(svc) == []
    [line] = refused
    assert line.startswith(f"cron {CRON!r} was not scheduled: ")
    assert line.endswith(reason)
    assert line != f"cron {CRON!r} was not scheduled: "
