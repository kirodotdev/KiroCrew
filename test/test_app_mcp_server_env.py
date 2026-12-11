"""An app's stdio MCP servers start with the app's name and its own data folder (level 83).

Registration writes ``KIROCREW_APP_NAME`` and ``KIROCREW_APP_DATA_DIR`` into every stdio
entry an app's manifest declares, through the one helper both writers of the app's
entries use. In such a server the backend SDK names that read ``KIROCREW_APP_NAME`` count
it only while the folder is the app's own in that process's data home, so a server whose
data home is another one acts for no app, as a process without the name does.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import stat
import sys
from pathlib import Path

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew.apps.backend_sdk import audit as sdk_audit
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.manifest import AppManifest

_APP = "test-app"
_NAME = "KIROCREW_APP_NAME"
_DATA = "KIROCREW_APP_DATA_DIR"
_SERVERS = {
    "probe": {"command": sys.executable, "args": ["-c", "pass"]},
    "spoof": {
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": {_NAME: "other-app", _DATA: "elsewhere", "MODE": "x"},
    },
    "cli": {"command": "kirocrew", "args": ["--version"]},
    "core": {"command": "python3", "args": ["-m", "kiro_crew.apps.builtins.x.server"]},
    "web": {"url": "https://mcp.example.invalid/mcp"},
}


@pytest.fixture(name="registered")
def _registered_fixture(tmp_path, app_env, monkeypatch):
    """Install an app declaring every server shape, register it, return its entries."""
    import kiro_crew.apps.bridges as bridges

    mcp_path = tmp_path / "mcp.json"
    monkeypatch.setattr(bridges, "_mcp_json_path", lambda: mcp_path)
    install_app(_make_app_source(tmp_path, mcpServers=_SERVERS))
    manifest = AppManifest.from_json_file(app_env["home"] / "apps" / _APP / APP_MANIFEST_FILENAME)
    assert sorted(bridges._register_mcp_servers(_APP, manifest)) == sorted(
        f"{_APP}:{server}" for server in _SERVERS
    )
    servers = json.loads(mcp_path.read_text(encoding="utf-8"))["mcpServers"]
    return {key.split(":", 1)[1]: entry for key, entry in servers.items()}


def _data_dir(app_env) -> Path:
    """The app's data folder as registration names it, checked against the test's home."""
    from kiro_crew.apps.manager import app_data_dir

    folder = app_data_dir(_APP)
    assert folder.samefile(app_env["home"] / "apps" / _APP / "data")
    return folder


# ── the writers ─────────────────────────────────────────────────────────────


def test_a_stdio_server_gets_the_apps_name_and_its_own_data_folder(registered, app_env):
    env = registered["probe"]["env"]
    assert env[_NAME] == _APP
    assert env[_DATA] == str(_data_dir(app_env))
    assert _data_dir(app_env).is_dir()
    if os.name == "posix":
        assert stat.S_IMODE(_data_dir(app_env).stat().st_mode) == 0o700


def test_the_gateways_values_replace_the_manifests_and_the_rest_is_kept(registered, app_env):
    env = registered["spoof"]["env"]
    assert env[_NAME] == _APP
    assert env[_DATA] == str(_data_dir(app_env))
    assert env["MODE"] == "x"


@pytest.mark.parametrize("server", ["cli", "core", "web"])
def test_a_host_cli_a_gateway_module_and_a_url_server_get_neither(registered, server):
    env = registered[server].get("env") or {}
    assert _NAME not in env and _DATA not in env, registered[server]


@pytest.mark.parametrize("server", ["cli", "core", "web"])
def test_the_helper_leaves_those_entries_as_they_are(server):
    from kiro_crew.apps.bridges import with_app_mcp_env

    entry = {**_SERVERS[server], "marker": True}
    assert with_app_mcp_env(_APP, _SERVERS[server], entry) == entry


def test_an_app_without_a_data_folder_keeps_its_entry_as_declared():
    from kiro_crew.apps.bridges import with_app_mcp_env

    # Not one plain folder name, so the data folder cannot be made.
    assert with_app_mcp_env("a/b", _SERVERS["probe"]) == _SERVERS["probe"]


def test_both_writers_set_the_same_two_values(registered, monkeypatch):
    import kiro_crew.apps.bridges as bridges
    from kiro_crew import agent

    monkeypatch.setattr(agent, "_ceiling_filtered_spec", lambda ref, spec, *, audit=True: spec)
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda: [{"name": _APP}], raising=False)
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda n: True, raising=False)
    # No live entry, so the rebuild falls back to the manifest for every stdio server.
    monkeypatch.setattr(bridges, "registered_app_mcp_servers", lambda: {})
    rebuilt = agent._collect_app_mcp_servers(audit=False)

    for server in ("probe", "spoof", "cli", "core"):
        written = registered[server].get("env") or {}
        fallback = rebuilt[f"{_APP}:{server}"].get("env") or {}
        for key in (_NAME, _DATA):
            assert written.get(key) == fallback.get(key), (server, key)


# ── the SDK's reading of the name ───────────────────────────────────────────


def _as_mcp_server(monkeypatch, home: Path, data: str | None = None, name: str = _APP) -> Path:
    """Make this process an app's MCP server with *home* as its data home.

    *data* defaults to the app's folder in that home, spelled from the home this process
    resolves (a temp folder can sit under a link, as on macOS). Returns that home.
    """
    from kiro_crew.config.paths import peek_data_home

    monkeypatch.setenv("KIROCREW_HOME", str(home))
    resolved = peek_data_home()
    monkeypatch.setenv(_NAME, name)
    monkeypatch.setenv(_DATA, str(resolved / "apps" / _APP / "data") if data is None else data)
    return resolved


def test_a_backend_carries_the_name_alone_and_keeps_it(monkeypatch):
    monkeypatch.setenv(_NAME, _APP)
    monkeypatch.delenv(_DATA, raising=False)
    assert sdk_audit.spawned_app_name() == _APP


def test_a_server_in_the_gateways_data_home_acts_for_its_app(tmp_path, monkeypatch):
    _as_mcp_server(monkeypatch, tmp_path / "crew")
    assert sdk_audit.spawned_app_name() == _APP


def test_a_server_in_another_data_home_acts_for_no_app(tmp_path, monkeypatch):
    other = tmp_path / "other"
    _as_mcp_server(monkeypatch, tmp_path / "crew", str(other / "apps" / _APP / "data"))
    assert sdk_audit.spawned_app_name() == ""


def test_another_apps_folder_acts_for_no_app(tmp_path, monkeypatch):
    home = _as_mcp_server(monkeypatch, tmp_path / "crew")
    monkeypatch.setenv(_DATA, str(home / "apps" / "other-app" / "data"))
    assert sdk_audit.spawned_app_name() == ""


@pytest.mark.parametrize("data", ["", "   "])
def test_a_present_but_empty_folder_acts_for_no_app(tmp_path, monkeypatch, data):
    _as_mcp_server(monkeypatch, tmp_path / "crew", data)
    assert sdk_audit.spawned_app_name() == ""


def test_a_name_that_is_not_one_folder_acts_for_no_app(tmp_path, monkeypatch):
    home = _as_mcp_server(monkeypatch, tmp_path / "crew", name="../x")
    monkeypatch.setenv(_DATA, str(home / "apps" / "../x" / "data"))
    assert sdk_audit.spawned_app_name() == ""


def test_this_platforms_other_spelling_of_the_folder_is_the_same_folder(tmp_path, monkeypatch):
    home = _as_mcp_server(monkeypatch, tmp_path / "crew")
    spelled = str(home / "apps" / _APP / "data") + os.sep
    if os.path.normcase("Aa") == "aa":
        spelled = spelled.swapcase()
    if os.altsep:
        spelled = spelled.replace(os.sep, os.altsep)
    monkeypatch.setenv(_DATA, spelled)
    assert sdk_audit.spawned_app_name() == _APP


def test_a_windows_spelling_compares_by_case_and_separator():
    folder = "C:\\Users\\Ann\\.kiro\\crew\\apps\\test-app\\data"
    assert sdk_audit._same_folder("c:/users/ann/.kiro/crew/apps/test-app/data/", folder, ntpath)
    assert not sdk_audit._same_folder("D:/Users/Ann/.kiro/crew/apps/test-app/data", folder, ntpath)
    assert not sdk_audit._same_folder("C:/Users/Bob/.kiro/crew/apps/test-app/data", folder, ntpath)


def test_a_posix_spelling_keeps_case():
    folder = "/home/ann/.kiro/crew/apps/test-app/data"
    assert sdk_audit._same_folder(folder + "/", folder, posixpath)
    assert not sdk_audit._same_folder(folder.upper(), folder, posixpath)


def test_a_link_is_compared_as_written(tmp_path, monkeypatch):
    home = _as_mcp_server(monkeypatch, tmp_path / "crew")
    real = home / "apps" / _APP / "data"
    real.mkdir(parents=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a directory link")
    monkeypatch.setenv(_DATA, str(link))
    assert sdk_audit.spawned_app_name() == ""


@pytest.mark.parametrize("override", [True, False])
def test_the_check_creates_nothing(tmp_path, monkeypatch, override):
    from kiro_crew.config import paths

    user = tmp_path / "user"
    user.mkdir()
    if override:
        home = tmp_path / "never-made"
        monkeypatch.setenv("KIROCREW_HOME", str(home))
    else:
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setenv("HOME", str(user))
        monkeypatch.setenv("USERPROFILE", str(user))
        monkeypatch.setattr(paths, "_resolved_home", None)
        home = paths.peek_data_home()
        assert user in home.parents, home
    monkeypatch.setenv(_NAME, _APP)
    for data in (str(home / "apps" / _APP / "data"), str(tmp_path / "elsewhere")):
        monkeypatch.setenv(_DATA, data)
        sdk_audit.spawned_app_name()
    assert not home.exists()
    assert list(user.iterdir()) == []


# ── every reader of the name ────────────────────────────────────────────────


def test_audit_log_refuses_in_another_data_home(tmp_path, monkeypatch):
    _as_mcp_server(monkeypatch, tmp_path / "crew", str(tmp_path / "other" / "data"))
    with pytest.raises(LookupError):
        sdk_audit.audit_log()


def test_read_sealed_record_refuses_in_another_data_home(tmp_path, monkeypatch):
    from kiro_crew.apps.backend_sdk.sealed_record import read_sealed_record

    _as_mcp_server(monkeypatch, tmp_path / "crew", str(tmp_path / "other" / "data"))
    with pytest.raises(LookupError):
        read_sealed_record()


def test_verified_download_refuses_in_another_data_home(tmp_path, monkeypatch):
    from kiro_crew.apps.backend_sdk.download import verified_download

    _as_mcp_server(monkeypatch, tmp_path / "crew", str(tmp_path / "other" / "data"))
    with pytest.raises(LookupError):
        verified_download("https://example.invalid/f", "f", sha256="0" * 64, size=1)
    assert not (tmp_path / "crew").exists()


@pytest.mark.asyncio
async def test_start_sandboxed_child_refuses_in_another_data_home(tmp_path, monkeypatch):
    from kiro_crew.apps.backend_sdk.children import start_sandboxed_child

    _as_mcp_server(monkeypatch, tmp_path / "crew", str(tmp_path / "other" / "data"))
    with pytest.raises(LookupError):
        await start_sandboxed_child([sys.executable, "-c", "pass"])


@pytest.mark.parametrize("same_home", [True, False])
def test_hide_data_home_names_the_app_only_in_its_data_home(tmp_path, monkeypatch, same_home):
    from kiro_crew.apps.backend_sdk import spawn

    other = None if same_home else str(tmp_path / "other" / "data")
    _as_mcp_server(monkeypatch, tmp_path / "crew", other)
    assert spawn._caller_of(True, None) == ((_APP, None) if same_home else None)
    # A name the caller passes is its own, as it is today.
    assert spawn._caller_of(True, "named") == ("named", None)
