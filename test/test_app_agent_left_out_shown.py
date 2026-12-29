"""A declared agent registration leaves out is shown where the person acted.

Registration materializes each agent file an app's manifest declares. A path the
screen refuses or finds outside the app, a file the installed copy does not hold, a
file that is not a usable agent spec and a name that cannot be a file name are each
skipped with a warning in the gateway log, and the agent never appears. Each such
entry reaches the caller as one line naming it and the reason, and the enable and
update routes answer those lines as ``warnings``. A path the screen could not check
and a file that cannot be read stay out of that list, because a retry can clear them.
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
from kiro_crew.apps.manager import AppResult, app_dir, enable_app, install_app
from kiro_crew.apps.manifest import Containment
from kiro_crew.cron import CronService

PRESENT = "agents/present.json"
OTHER = "agents/other.json"
GOOD = json.dumps({"name": "helper", "description": "made-up agent", "prompt": "You help."})
SECOND = json.dumps({"name": "second", "description": "made-up agent", "prompt": "You help."})
OTHER_NOT_FOUND = f"agent {OTHER!r} was not registered: file not found"
MISSING_SKILL = "skills/missing"
SKILL_NOT_FOUND = f"skill {MISSING_SKILL!r} was not registered: directory not found"
ZERO_OF_ONE = (
    f"registered 0 of 1 declared agent(s) for {APP!r} -- agent source missing or unreadable"
)


def _write(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _install_with_agents(
    tmp_path: Path, files: dict[str, bytes], declared: list[str], **extra: Any
) -> None:
    src = _make_app_source(tmp_path, agents=declared, **extra)
    for rel, data in files.items():
        _write(src, rel, data)
    assert install_app(src).ok


def _stub_update(monkeypatch: pytest.MonkeyPatch, drop: str | None) -> None:
    """Stand in for the file copy of an update; ``drop`` is a file the new copy lacks."""

    def _update(source: Any, expected_name: str | None = None) -> AppResult:
        if drop is not None:
            (app_dir(APP) / drop).unlink()
        return AppResult(ok=True, name=APP, message="updated")

    monkeypatch.setattr(routes_mod, "update_app", _update)
    monkeypatch.setattr(routes_mod, "deregister_app", lambda n, **_: None)
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)


async def _post(app: Any, path: str) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json={})
        return resp.status, await resp.json()


def _owner_app(home: Path) -> web.Application:
    app = _make_app(dashboard_user="owner")
    app["state"].crons = CronService(base_dir=home / "crons")
    return app


def _screen_answers(monkeypatch: pytest.MonkeyPatch, answer: Containment) -> None:
    monkeypatch.setattr(bridges_mod, "contained_in_screened_root", lambda p, root: answer)


@pytest.mark.asyncio
async def test_enable_answers_a_missing_agent_file_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_agents(tmp_path, {PRESENT: GOOD.encode()}, [PRESENT, OTHER])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body["ok"] is True
    assert body.get("warnings") == [OTHER_NOT_FOUND]
    assert body["registration"]["agents"] == [f"{APP}/helper"]
    assert body["registration"]["errors"] == []


@pytest.mark.asyncio
async def test_update_answers_an_agent_file_the_new_copy_lacks_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    files = {PRESENT: GOOD.encode(), OTHER: SECOND.encode()}
    _install_with_agents(tmp_path, files, [PRESENT, OTHER])
    enable_app(APP)
    _stub_update(monkeypatch, drop=OTHER)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/update")

    assert status == 200
    assert body.get("warnings") == [OTHER_NOT_FOUND]
    assert body["registration"]["agents"] == [f"{APP}/helper"]


@pytest.mark.asyncio
async def test_enable_answers_a_left_out_agent_before_a_left_out_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_agents(
        tmp_path, {PRESENT: GOOD.encode()}, [PRESENT, OTHER], skills=[MISSING_SKILL]
    )
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body.get("warnings") == [OTHER_NOT_FOUND, SKILL_NOT_FOUND]


@pytest.mark.parametrize(
    ("reason", "data", "screen"),
    [
        pytest.param(
            "the path is refused by the path screen",
            GOOD.encode(),
            Containment.REFUSED,
            id="refused",
        ),
        pytest.param(
            "the path is outside the app", GOOD.encode(), Containment.OUTSIDE, id="outside"
        ),
        pytest.param("file not found", None, None, id="not-found"),
        pytest.param("the file is not valid JSON", b"{not json", None, id="not-json"),
        pytest.param("the file is not valid JSON", b'{"name": "caf\xe9"}', None, id="not-utf-8"),
        pytest.param("the file does not hold a JSON object", b"[]", None, id="not-object"),
        pytest.param(
            "its name cannot be used as a file name",
            json.dumps({"name": "a/b", "prompt": "x"}).encode(),
            None,
            id="unsafe-name",
        ),
        pytest.param(
            "the template in the file could not be rendered",
            json.dumps({"name": "tpl", "prompt": "run {MADE_UP_VALUE}"}).encode(),
            None,
            id="placeholder",
        ),
    ],
)
def test_register_app_hands_back_one_line_per_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    data: bytes | None,
    screen: Containment | None,
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install_with_agents(
        tmp_path, {} if data is None else {"agents/one.json": data}, ["agents/one.json"]
    )
    enable_app(APP)
    if screen is not None:
        _screen_answers(monkeypatch, screen)

    result = register_app(APP)

    assert result.left_out == [f"agent 'agents/one.json' was not registered: {reason}"]
    assert result.agents == []


@pytest.mark.asyncio
async def test_enable_answers_the_only_declared_agent_missing_with_both_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_agents(tmp_path, {}, [OTHER])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body.get("warnings") == [OTHER_NOT_FOUND]
    assert body["registration"]["errors"] == [ZERO_OF_ONE]
    assert body["registration"]["agents"] == []


# Controls: each of these passes on a tree without the change as well.


@pytest.mark.asyncio
async def test_control_every_declared_agent_present_answers_no_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    files = {PRESENT: GOOD.encode(), OTHER: SECOND.encode()}
    _install_with_agents(tmp_path, files, [PRESENT, OTHER])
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
async def test_control_an_unchecked_path_answers_no_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_agents(tmp_path, {PRESENT: GOOD.encode()}, [PRESENT])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    _screen_answers(monkeypatch, Containment.UNCHECKED)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert "warnings" not in body


@pytest.mark.parametrize("failing_read", [1, 2], ids=["template-read", "spec-read"])
def test_control_a_read_failure_adds_no_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_read: int
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install_with_agents(tmp_path, {"agents/one.json": GOOD.encode()}, ["agents/one.json"])
    enable_app(APP)
    real = Path.read_text
    reads: list[str] = []

    def _read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "one.json" and "apps" in self.parts:
            reads.append(self.name)
            if len(reads) == failing_read:
                raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read)

    result = register_app(APP)

    assert len(reads) == failing_read
    assert result.left_out == []
    assert result.agents == []


def test_control_refresh_registers_the_present_agent_and_skips_the_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install_with_agents(tmp_path, {PRESENT: GOOD.encode()}, [PRESENT, OTHER])
    enable_app(APP)

    assert refresh_app_agents(APP) == [f"{APP}/helper"]
