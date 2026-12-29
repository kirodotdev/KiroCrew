"""A host without git gets one plain refusal from a registry install or update.

Every registry row is fetched with git. Without the preflight, a git-less host
fails deep in the checkout (``git init failed`` on a fresh clone, an
``unreadable_clone_origin`` refusal over a healthy checkout on an update). These
tests take git off ``PATH`` for real rather than patching the lookup, so they
exercise the same ``shutil.which`` answer the gateway gets.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps import registry
from kiro_crew.apps import registry_git_preflight as preflight_mod
from kiro_crew.apps.manager import enable_app, get_app
from kiro_crew.apps.registry_pipeline import checkout, gh_credential

# The wire contract, spelled out rather than imported: a client keys off the code,
# and the install banner shows the sentence.
GIT_UNAVAILABLE_CODE = "git_unavailable"
GIT_UNAVAILABLE_ERROR = (
    "Installing or updating an App Store app needs git, which is not installed "
    "on this machine. Install git and retry."
)


def _preflight(name: str) -> Any:
    """The preflight's *name*, read when a test runs.

    A tree without the function then fails that test's assertion instead of
    every test failing to import (``prove.py`` runs these tests on a tree
    with the production change reverted).
    """
    found = getattr(preflight_mod, name, None)
    assert found is not None, f"registry_git_preflight has no {name}"
    return found


def _drop_git_from_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point ``PATH`` at an empty directory, so ``git`` resolves nowhere.

    The Git for Windows resolver misses too, and the per-user folder is an empty
    one, so a Windows runner's own git is not found in its install folders either.
    """
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(preflight_mod, "trusted_git_bin", lambda: None, raising=False)


def _record_lookup_threads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The thread of each git lookup: it reads the disk, so never the event loop's."""
    threads: list[int] = []
    real = _preflight("git_on_path")

    def _recorded() -> bool:
        threads.append(threading.get_ident())
        return real()

    monkeypatch.setattr(preflight_mod, "git_on_path", _recorded)
    return threads


def _install_git_for_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for Git for Windows: ``git`` and ``git.exe`` in a ``Git\\cmd``
    folder that ``trusted_git_bin`` answers with.

    Both names, so ``which`` finds it with ``PATHEXT`` on Windows and by the
    executable bit elsewhere.
    """
    cmd = _write_git(tmp_path / "Program Files" / "Git" / "cmd")
    monkeypatch.setattr(
        preflight_mod, "trusted_git_bin", lambda: str(cmd / "git.exe"), raising=False
    )
    return cmd


def _write_git(cmd: Path) -> Path:
    cmd.mkdir(parents=True)
    for name in ("git", "git.exe"):
        (cmd / name).write_text("", encoding="utf-8")
        (cmd / name).chmod(0o755)
    return cmd


def test_retry_finds_git_installed_for_the_current_user_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal, then a per-user install, then the Retry: it finds that git with
    no restart, every registry git spawn runs it by its absolute path, and the
    user-writable folder never joins PATH, so no other program is found in it."""
    _drop_git_from_path(tmp_path, monkeypatch)
    path_before = os.environ["PATH"]
    assert _preflight("git_on_path")("win32") is False

    cmd = _write_git(tmp_path / "Local" / "Programs" / "Git" / "cmd")

    assert _preflight("git_on_path")("linux") is False
    assert _preflight("git_on_path")("win32") is True
    assert os.environ["PATH"] == path_before

    own = _preflight("per_user_git")("win32")
    assert own == str(cmd / "git.exe")
    monkeypatch.setattr(checkout, "per_user_git", lambda: own)
    monkeypatch.setattr(gh_credential, "per_user_git", lambda: own)
    runner = gh_credential._github_runner
    monkeypatch.setattr(runner, "provider_executable_candidates", lambda name: ())
    monkeypatch.setattr(runner, "validate_provider_executable", lambda candidate: candidate)
    assert checkout._trusted_git() == own
    assert gh_credential._resolve_gh_git() == own


def test_an_all_users_git_wins_over_a_per_user_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _drop_git_from_path(tmp_path, monkeypatch)
    _write_git(tmp_path / "Local" / "Programs" / "Git" / "cmd")
    cmd = _install_git_for_windows(tmp_path, monkeypatch)

    assert _preflight("git_on_path")("win32") is True
    assert Path(shutil.which("git") or "").parent == cmd


def test_retry_finds_git_installed_after_the_gateway_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's PATH predates the install; the lookup still finds the new
    git and puts it on PATH, so the git spawns that follow resolve it too."""
    _drop_git_from_path(tmp_path, monkeypatch)
    cmd = _install_git_for_windows(tmp_path, monkeypatch)
    assert shutil.which("git") is None

    assert _preflight("git_on_path")("win32") is True
    assert Path(shutil.which("git") or "").parent == cmd


def test_install_folders_are_not_searched_off_windows(tmp_path, monkeypatch):
    _drop_git_from_path(tmp_path, monkeypatch)
    _install_git_for_windows(tmp_path, monkeypatch)
    path_before = os.environ["PATH"]

    assert _preflight("git_on_path")("linux") is False
    assert os.environ["PATH"] == path_before


def test_no_install_folder_with_git_still_refuses(tmp_path, monkeypatch):
    _drop_git_from_path(tmp_path, monkeypatch)
    path_before = os.environ["PATH"]

    assert _preflight("git_on_path")("win32") is False
    assert os.environ["PATH"] == path_before


def test_refusal_names_the_app_and_says_what_to_do(tmp_path, monkeypatch):
    from kiro_crew.apps.registry_git_preflight import git_unavailable_refusal

    _drop_git_from_path(tmp_path, monkeypatch)

    assert git_unavailable_refusal("demo") == {
        "ok": False,
        "name": "demo",
        "code": GIT_UNAVAILABLE_CODE,
        "error": GIT_UNAVAILABLE_ERROR,
        "downloadUrl": _preflight("git_download_url")(),
    }


@pytest.mark.parametrize(
    ("platform", "page"),
    [("win32", "win"), ("darwin", "mac"), ("linux", "linux"), ("freebsd14", "linux")],
)
def test_download_link_is_the_gateway_hosts_os(platform: str, page: str) -> None:
    """A Windows host links git's Windows download, the page the user needs."""
    assert _preflight("git_download_url")(platform) == f"https://git-scm.com/downloads/{page}"


@pytest.mark.asyncio
async def test_install_refuses_before_trust_manifest_or_clone(tmp_path, monkeypatch):
    """A reinstall after uninstall is a fresh registry install: it must name the
    missing tool, not report ``git init failed`` from inside the clone."""
    monkeypatch.setattr(
        registry,
        "_resolve_install_entry",
        lambda name: ({"name": name, "gitUrl": "https://example.test/owner/demo"}, ""),
    )

    def _never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a git-less host must be refused before this step")

    async def _never_async(*args: Any, **kwargs: Any) -> Any:
        _never()

    monkeypatch.setattr(registry, "repository_bound_grant_denied", _never)
    monkeypatch.setattr(registry, "_fetch_app_manifest", _never_async)
    monkeypatch.setattr(registry, "_clone_build_app", _never_async)
    _drop_git_from_path(tmp_path, monkeypatch)

    lookups = _record_lookup_threads(monkeypatch)

    result = await registry.install_from_registry("demo")

    assert lookups and threading.get_ident() not in lookups
    assert result == {
        "ok": False,
        "name": "demo",
        "code": GIT_UNAVAILABLE_CODE,
        "error": GIT_UNAVAILABLE_ERROR,
        "downloadUrl": _preflight("git_download_url")(),
    }


@pytest.mark.asyncio
async def test_registry_update_refuses_before_stopping_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The update route asks before the install: the app stays enabled, registered
    and running, and the user reads the missing tool."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    enable_app(APP)
    calls: list[str] = []

    async def _must_not_install(name: str, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("a git-less host must be refused before the install")

    monkeypatch.setattr(routes_mod, "is_registry_source", lambda s: True)
    monkeypatch.setattr(routes_mod, "registry_name_from_source", lambda s: APP)
    monkeypatch.setattr(routes_mod, "install_from_registry", _must_not_install)
    monkeypatch.setattr(routes_mod, "deregister_app", lambda n: calls.append("deregister"))
    monkeypatch.setattr(routes_mod, "stop_app_backend", lambda n: calls.append("stop"))
    monkeypatch.setattr(routes_mod, "start_app_backend", lambda n: calls.append("start"))
    _drop_git_from_path(tmp_path, monkeypatch)
    lookups = _record_lookup_threads(monkeypatch)

    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        resp = await client.post(f"/api/apps/{APP}/update", json={})
        assert resp.status == 400
        body = await resp.json()

    assert lookups and threading.get_ident() not in lookups
    assert body["code"] == GIT_UNAVAILABLE_CODE
    assert body["error"] == GIT_UNAVAILABLE_ERROR
    assert body.get("downloadUrl") == _preflight("git_download_url")()
    assert calls == [], calls
    assert (get_app(APP) or {}).get("enabled") is True


@pytest.mark.asyncio
async def test_local_source_update_does_not_need_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preflight belongs to the registry branch only: an app updated from a
    local folder copies files and never spawns git."""
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path)
    source = tmp_path / "source" / APP
    _drop_git_from_path(tmp_path, monkeypatch)

    async with TestClient(TestServer(_make_app(dashboard_user="owner"))) as client:
        resp = await client.post(f"/api/apps/{APP}/update", json={"source": str(source)})
        body = await resp.json()

    assert resp.status == 200, body
    assert body.get("code") != GIT_UNAVAILABLE_CODE
