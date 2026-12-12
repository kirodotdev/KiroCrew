"""A declared skill registration leaves out is shown where the person acted.

Registration links each skill folder an app's manifest declares. A folder the
installed copy does not hold, a path the screen refuses or finds outside the app,
and a link that fails are each skipped with a warning in the gateway log, and the
agent never gets the skill. Each such entry reaches the caller as one line naming
it and the reason, and the enable and update routes answer those lines as
``warnings``, which the dashboard and the CLI print. A path the screen could not
check stays in ``registration.errors``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import (
    APP,
    _deregister_into,
    _install,
    _make_app,
    _make_app_source,
    _setup_env,
)

import kiro_crew.apps.bridges as bridges_mod
import kiro_crew.apps.routes as routes_mod
from kiro_crew import platform_compat
from kiro_crew.apps.bridges import RegistrationResult, reconcile_app_skills, register_app
from kiro_crew.apps.manager import AppResult, app_dir, enable_app, install_app
from kiro_crew.apps.manifest import Containment
from kiro_crew.cron import CronService

PRESENT = "skills/present"
MISSING = "skills/missing"
NOT_FOUND = f"skill {MISSING!r} was not registered: directory not found"
CRON_ENTRY = {"name": "tick", "every": 600, "script": "scripts/tick.py:run"}
CRON_LINE_START = f"cron '{APP}/tick' was not scheduled: "
REGISTRY_LINE = "skill 'skills/left-out' was not registered: directory not found"
REGISTRATION_KEYS = ["agents", "crons", "errors", "mcp_servers", "skills"]


def _skill_folder(root: Path, rel: str) -> None:
    folder = root / rel
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: made-up skill\n---\nbody\n", encoding="utf-8"
    )


def _install_with_skills(
    tmp_path: Path, folders: list[str], declared: list[str], **extra: Any
) -> None:
    src = _make_app_source(tmp_path, skills=declared, **extra)
    for rel in folders:
        _skill_folder(src, rel)
    assert install_app(src).ok


def _stub_update(monkeypatch: pytest.MonkeyPatch, drop: str | None) -> None:
    """Stand in for the file copy of an update; ``drop`` is a folder the new copy lacks."""

    def _update(source: Any, expected_name: str | None = None) -> AppResult:
        if drop is not None:
            shutil.rmtree(app_dir(APP) / drop)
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


@pytest.mark.asyncio
async def test_enable_answers_a_missing_skill_folder_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_skills(tmp_path, [PRESENT], [PRESENT, MISSING])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert body["ok"] is True
    assert body.get("warnings") == [NOT_FOUND]
    assert body["registration"]["skills"] == [f"{APP}/present"]


@pytest.mark.asyncio
async def test_update_answers_a_skill_folder_the_new_copy_lacks_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_skills(tmp_path, [PRESENT], [PRESENT])
    enable_app(APP)
    _stub_update(monkeypatch, drop=PRESENT)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/update")

    assert status == 200
    assert body.get("warnings") == [f"skill {PRESENT!r} was not registered: directory not found"]
    assert body["registration"]["skills"] == []


@pytest.mark.asyncio
async def test_update_answers_both_a_refused_cron_and_a_left_out_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_skills(
        tmp_path, [PRESENT], [PRESENT], crons=[CRON_ENTRY], permissions={"cron": True}
    )
    enable_app(APP)
    _stub_update(monkeypatch, drop=PRESENT)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/update")

    assert status == 200
    warnings = body.get("warnings", [])
    assert len(warnings) == 2
    assert warnings[0].startswith(CRON_LINE_START)
    assert warnings[1] == f"skill {PRESENT!r} was not registered: directory not found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/apps/registry/install",
        "/api/apps/registry/install-stream",
        f"/api/apps/{APP}/update",
    ],
)
async def test_a_registry_install_or_update_answers_a_left_out_skill_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    enable_app(APP)
    calls: list[str] = []

    async def _reinstall(name: str, **kwargs: Any) -> dict[str, Any]:
        await kwargs["before_replace"]()
        return {"ok": True, "name": name}

    def _register(name: str) -> RegistrationResult:
        registered = RegistrationResult()
        registered.left_out = [REGISTRY_LINE]
        return registered

    monkeypatch.setattr(routes_mod, "is_registry_source", lambda s: True)
    monkeypatch.setattr(routes_mod, "registry_name_from_source", lambda s: APP)
    monkeypatch.setattr(routes_mod, "install_from_registry", _reinstall)
    monkeypatch.setattr(routes_mod, "register_app", _register)
    monkeypatch.setattr(routes_mod, "deregister_app", _deregister_into(calls))
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: None)
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        resp = await client.post(path, json={"name": APP})
        text = await resp.text()
    if path.endswith("-stream"):
        data = [ln[len("data: ") :] for ln in text.splitlines() if ln.startswith("data: ")]
        body = json.loads(data[-1])
    else:
        assert resp.status in (200, 201), text
        body = json.loads(text)

    assert body["ok"] is True
    assert body.get("warnings") == [REGISTRY_LINE]
    assert body["registration"] == RegistrationResult().to_dict()


def _screen_answers(monkeypatch: pytest.MonkeyPatch, answer: Containment) -> None:
    monkeypatch.setattr(bridges_mod, "contained_in_screened_root", lambda p, root: answer)


def _link_refused(src: str, dst: str) -> None:
    raise OSError(13, "Permission denied")


@pytest.mark.parametrize(
    ("reason", "arrange"),
    [
        pytest.param(
            "the path is outside the app",
            lambda mp: _screen_answers(mp, Containment.OUTSIDE),
            id="outside",
        ),
        pytest.param(
            "the path is refused by the path screen",
            lambda mp: _screen_answers(mp, Containment.REFUSED),
            id="refused",
        ),
        pytest.param(
            "the link failed (Permission denied)",
            lambda mp: mp.setattr(platform_compat, "symlink_or_junction", _link_refused),
            id="link-failed",
        ),
        pytest.param("directory not found", lambda mp: None, id="not-found"),
    ],
)
def test_register_app_hands_back_one_line_per_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str, arrange: Any
) -> None:
    _setup_env(tmp_path, monkeypatch)
    folders = [] if reason == "directory not found" else ["skills/one"]
    _install_with_skills(tmp_path, folders, ["skills/one"])
    enable_app(APP)
    arrange(monkeypatch)

    result = register_app(APP)

    assert result.left_out == [f"skill 'skills/one' was not registered: {reason}"]
    assert result.skills == []


# Controls: each of these passes on a tree without the change as well.


@pytest.mark.asyncio
async def test_control_every_declared_skill_present_answers_no_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_skills(tmp_path, [PRESENT], [PRESENT])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert "warnings" not in body
    assert body["registration"] == {
        "agents": [],
        "skills": [f"{APP}/present"],
        "crons": [],
        "mcp_servers": [],
        "errors": [],
    }


def test_control_the_registration_dict_keeps_its_five_keys() -> None:
    assert sorted(RegistrationResult().to_dict()) == REGISTRATION_KEYS


@pytest.mark.asyncio
async def test_control_an_unchecked_path_is_an_error_and_not_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _setup_env(tmp_path, monkeypatch)
    _install_with_skills(tmp_path, [PRESENT], [PRESENT])
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: None)
    _screen_answers(monkeypatch, Containment.UNCHECKED)

    status, body = await _post(_owner_app(home), f"/api/apps/{APP}/enable")

    assert status == 200
    assert "warnings" not in body
    [error] = body["registration"]["errors"]
    assert error.startswith("skill path(s) could not be checked yet, retry registration: ")


def test_control_reconcile_links_the_present_skill_and_skips_the_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install_with_skills(tmp_path, [PRESENT], [PRESENT, MISSING])
    enable_app(APP)

    assert reconcile_app_skills(APP) == [f"{APP}/present"]
