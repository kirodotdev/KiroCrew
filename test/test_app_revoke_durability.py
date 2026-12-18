"""An owner's revoke of an app grant is on disk before it is reported done.

Ending a registry's owner trust, turning dev mode off for an app with a granted ui
root, and disabling an app each sync the record that ends the grant, and the
directory that holds its entry, before they answer. A power loss right after the
answer then cannot bring back what the owner ended.

``os.fsync`` is spied from the moment the revoke starts. Each synced descriptor is
told apart by its device and inode, read before the real sync runs: a record's
inode is the one its temp file had when it was synced and renamed into place, and
a directory keeps its inode.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_app_dev_mode import _make_app_source, _repoint_ui_outside, _setup_env
from test_registry_trust_grant import _REPO, _REPO_PUBLIC, _make_app, _write_config, _write_grant

from kiro_crew.apps.dev_mode import set_dev_mode
from kiro_crew.apps.manager import install_app
from kiro_crew.apps.registry_pipeline import sources
from kiro_crew.config.loader import _invalidate_config_cache, registry_trust_path

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows has no directory descriptor to sync"
)

Revoke = Callable[[], tuple[list[Path], list[Path]]]


@pytest.fixture(autouse=True)
def _clean_caches():
    import kiro_crew.apps.dev_mode as dev_mode

    dev_mode._set_dev_cache(set())
    yield
    dev_mode._set_dev_cache(set())
    _invalidate_config_cache()


def _registry_owner_trust(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Revoke:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(sources, "_pinned_registries", lambda: [])
    _write_config(home, [{"name": "mine", "repo": _REPO, "branch": "main"}])
    _write_grant(_REPO_PUBLIC)

    async def _post() -> None:
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/security/trusted-registries/revoke", json={"repo": _REPO}
            )
            assert resp.status == 200

    def revoke() -> tuple[list[Path], list[Path]]:
        with patch("kiro_crew.dashboard.handlers.security._sel"):
            asyncio.run(_post())
        record = registry_trust_path()
        assert json.loads(record.read_text(encoding="utf-8"))["owner_trusted"] == []
        return [record], [record.parent]

    return revoke


def _dev_mode_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Revoke:
    import kiro_crew.apps.dev_mode as dev_mode

    _setup_env(tmp_path, monkeypatch)
    install_app(str(_make_app_source(tmp_path)))
    _repoint_ui_outside(tmp_path)
    granted = set_dev_mode("dev-mode-app", True, confirm_out_of_install_root=True)
    assert granted == {"name": "dev-mode-app", "dev": True}

    def revoke() -> tuple[list[Path], list[Path]]:
        assert set_dev_mode("dev-mode-app", False) == {"name": "dev-mode-app", "dev": False}
        assert dev_mode._read_dev_grants() == {}
        record = dev_mode._grants_path()
        return [record], [record.parent]

    return revoke


def _app_disable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Revoke:
    from kiro_crew.apps import host_exec_grants, manager_activation, protected_app_state

    home = tmp_path / "crew"
    app = home / "apps" / "dev-fleet"
    app.mkdir(parents=True)
    monkeypatch.setattr(host_exec_grants, "config_dir", lambda: home)
    # Through the apps.manager facade, which mirrors the name to every owner.
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda name: home / "apps" / name)
    (app / "installed.json").write_text(
        '{"name":"dev-fleet","version":"1","origin":"builtin","enabled":true}',
        encoding="utf-8",
    )
    assert host_exec_grants.grant_host_exec("dev-fleet") is True
    # Runs the data home's one-time records move, which syncs member-records/ itself,
    # before the spy starts: only the disable's own syncs count.
    mark = protected_app_state._disabled_path("dev-fleet")

    def revoke() -> tuple[list[Path], list[Path]]:
        result = manager_activation.disable_app("dev-fleet")
        assert result.ok is True, result.error
        assert host_exec_grants.host_exec_granted("dev-fleet") is False
        files = [mark, app / "installed.json"]
        return files, [mark.parent, mark.parent.parent, app, home / "host-exec-grants"]

    return revoke


def _identity(path: Path) -> tuple[int, int]:
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


@pytest.mark.parametrize(
    "arrange",
    [_registry_owner_trust, _dev_mode_off, _app_disable],
    ids=["registry-owner-trust", "dev-mode-off", "app-disable"],
)
def test_a_revoke_is_on_disk_before_it_answers(
    arrange: Callable[[Path, pytest.MonkeyPatch], Revoke],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revoke = arrange(tmp_path, monkeypatch)
    synced: dict[str, set[tuple[int, int]]] = {"file": set(), "dir": set()}
    real_fsync = os.fsync

    def _spy(fd: int) -> None:
        st = os.fstat(fd)
        synced["dir" if stat.S_ISDIR(st.st_mode) else "file"].add((st.st_dev, st.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _spy)

    files, dirs = revoke()

    assert [f for f in files if _identity(f) not in synced["file"]] == []
    assert [d for d in dirs if _identity(d) not in synced["dir"]] == []
