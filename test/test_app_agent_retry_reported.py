"""A declared agent that a retryable failure left unregistered is reported to the caller.

Registration skips a declared agent when the path screen cannot check its path, when
reading its file raises ``OSError``, or when writing its spec raises ``OSError``. Each
of the three goes to the list the caller of ``_register_agents`` passes.
``register_app`` passes a list and answers one line in ``errors`` that names each
entry, the same way an unchecked skill path gets a line, so the enable answer names
an agent that is missing. The next registration registers an agent whose read failed
once and answers no such line. A permanent skip keeps its ``warnings`` line and adds
nothing to ``errors``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import (
    APP,
    _make_app,
    _make_app_source,
    _setup_env,
)

import kiro_crew.apps.bridges as bridges_mod
import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.bridges import refresh_app_agents, register_app
from kiro_crew.apps.manager import app_dir, enable_app, install_app
from kiro_crew.apps.manifest import Containment
from kiro_crew.cron import CronService

PRESENT = "agents/present.json"
OTHER = "agents/other.json"
GOOD = json.dumps({"name": "helper", "description": "made-up agent", "prompt": "You help."})
SECOND = json.dumps({"name": "second", "description": "made-up agent", "prompt": "You help."})
LINE_PREFIX = "agent(s) could not be read, written or checked yet, retry registration: "
ZERO_OF_TWO = (
    f"registered 0 of 2 declared agent(s) for {APP!r} -- agent source missing or unreadable"
)
OTHER_NOT_FOUND = f"agent {OTHER!r} was not registered: file not found"


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _install(tmp_path: Path, files: dict[str, bytes], declared: list[str]) -> None:
    src = _make_app_source(tmp_path, agents=declared)
    for rel, data in files.items():
        _write(src, rel, data)
    assert install_app(src).ok


def _two_good_agents(tmp_path: Path) -> None:
    _install(tmp_path, {PRESENT: GOOD.encode(), OTHER: SECOND.encode()}, [PRESENT, OTHER])


def _fail_read_number(
    monkeypatch: pytest.MonkeyPatch, file_name: str, failing_read: int
) -> list[str]:
    """Make the ``failing_read``-th read of the installed ``file_name`` raise; count reads."""
    real = Path.read_text
    reads: list[str] = []

    def _read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == file_name and "apps" in self.parts:
            reads.append(self.name)
            if len(reads) == failing_read:
                raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read)
    return reads


async def _post(app: Any, path: str) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json={})
        return resp.status, await resp.json()


def _owner_app(home: Path) -> web.Application:
    app = _make_app(dashboard_user="owner")
    app["state"].crons = CronService(base_dir=home / "crons")
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_read", [1, 2], ids=["template-read", "spec-read"])
async def test_enable_reports_an_agent_whose_file_read_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_read: int
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    reads = _fail_read_number(monkeypatch, "other.json", failing_read)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body["ok"] is True
    assert len(reads) >= failing_read
    assert body["registration"]["agents"] == [f"{APP}/helper"]
    assert body["registration"]["errors"] == [LINE_PREFIX + str(app_dir(APP) / OTHER)]
    assert "warnings" not in body


def test_register_app_reports_every_unchecked_agent_before_the_zero_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    enable_app(APP)
    monkeypatch.setattr(
        bridges_mod, "contained_in_screened_root", lambda p, root: Containment.UNCHECKED
    )

    result = register_app(APP)

    named = ", ".join(str(app_dir(APP) / rel) for rel in (PRESENT, OTHER))
    assert result.errors == [LINE_PREFIX + named, ZERO_OF_TWO]
    assert result.left_out == []
    assert result.agents == []


def test_register_app_reports_an_agent_whose_spec_write_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    enable_app(APP)
    real_write = bridges_mod.atomic_write
    spec_name = f"{APP}--second.json"

    def _write_spec(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name == spec_name:
            raise OSError(28, "No space left on device")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(bridges_mod, "atomic_write", _write_spec)

    result = register_app(APP)

    assert result.errors == [LINE_PREFIX + spec_name]
    assert result.agents == [f"{APP}/helper"]
    assert result.left_out == []


def test_the_next_registration_registers_the_agent_and_reports_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    enable_app(APP)
    _fail_read_number(monkeypatch, "other.json", 1)

    first = register_app(APP)
    second = register_app(APP)

    assert first.errors == [LINE_PREFIX + str(app_dir(APP) / OTHER)]
    assert first.agents == [f"{APP}/helper"]
    assert second.errors == []
    assert second.agents == [f"{APP}/helper", f"{APP}/second"]


# Controls: each of these passes on a tree without the change as well.


@pytest.mark.asyncio
async def test_control_every_declared_agent_registered_answers_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert "warnings" not in body
    assert body["registration"] == {
        "agents": [f"{APP}/helper", f"{APP}/second"],
        "skills": [],
        "crons": [],
        "mcp_servers": [],
        "errors": [],
    }


@pytest.mark.asyncio
async def test_control_an_absent_agent_file_keeps_its_warning_and_adds_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install(tmp_path, {PRESENT: GOOD.encode()}, [PRESENT, OTHER])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body["ok"] is True
    assert body.get("warnings") == [OTHER_NOT_FOUND]
    assert body["registration"]["agents"] == [f"{APP}/helper"]
    assert body["registration"]["errors"] == []


def test_control_refresh_still_collects_the_path_of_a_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _two_good_agents(tmp_path)
    enable_app(APP)
    _fail_read_number(monkeypatch, "other.json", 2)
    collected: list[str] = []

    registered = refresh_app_agents(APP, io_failures=collected)

    assert registered == [f"{APP}/helper"]
    assert collected == [str(app_dir(APP) / OTHER)]
