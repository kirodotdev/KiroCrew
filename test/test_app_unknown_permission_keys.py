"""Install and enable name the ``permissions`` keys a manifest declares that grant nothing."""

from __future__ import annotations

import re
from pathlib import Path

from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew.apps.manager import enable_app, install_app, update_app
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.manifest_sections import (
    MANIFEST_REFERENCE_URL,
    PERMISSION_KEYS,
    Permissions,
    unknown_permissions_notice,
)
from kiro_crew.apps.scaffold import scaffold_app

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "app-kit" / "manifest-reference.md"


def test_unknown_keys_are_collected_and_known_ones_are_not():
    perms = Permissions.from_dict({"sessionControl": True, "chat": True, "storage": True})
    assert perms.unknown_keys == ["chat", "sessionControl"]
    assert perms.storage is True
    assert "unknown_keys" not in perms.to_dict()
    assert Permissions.from_dict({"sessionApproval": True}).unknown_keys == []


def test_parse_state_fields_are_not_manifest_keys():
    assert "sessionApproval" in PERMISSION_KEYS
    assert "unknown_keys" not in PERMISSION_KEYS
    assert not any(k.startswith("bad_") for k in PERMISSION_KEYS)
    assert Permissions.from_dict({"bad_host_data": True}).unknown_keys == ["bad_host_data"]


def test_every_documented_permission_key_is_known():
    text = _REFERENCE.read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `permissions\.([A-Za-z]+)`", text, flags=re.M))
    assert documented
    assert documented == PERMISSION_KEYS


def test_notice_names_each_key_and_the_reference():
    notice = unknown_permissions_notice(Permissions.from_dict({"chat": ["control"]}))
    assert "permissions.chat" in notice
    assert f"{MANIFEST_REFERENCE_URL}#permissions" in notice
    assert unknown_permissions_notice(Permissions()) == ""


def test_install_and_enable_name_unknown_keys(tmp_path, app_home):
    src = _make_app_source(tmp_path, permissions={"sessionControl": True, "chat": True})
    installed = install_app(src)
    assert installed.ok, installed.error
    assert installed.message.startswith("installed test-app v1.0.0; ignored unknown")
    assert "permissions.chat, permissions.sessionControl" in installed.message
    enabled = enable_app("test-app")
    assert enabled.ok, enabled.error
    assert enabled.message.startswith("enabled test-app; ignored unknown")
    assert "permissions.chat, permissions.sessionControl" in enabled.message
    again = enable_app("test-app")
    assert again.ok, again.error
    assert again.message.startswith("test-app is already enabled; ignored unknown")
    assert "permissions.chat, permissions.sessionControl" in again.message


def test_update_names_unknown_keys(tmp_path, app_home):
    assert install_app(_make_app_source(tmp_path)).ok
    v2 = _make_app_source(tmp_path / "v2", version="1.1.0", permissions={"chat": True})
    updated = update_app(v2)
    assert updated.ok, updated.error
    assert updated.message.startswith("updated test-app v1.0.0 -> v1.1.0; ignored unknown")
    assert "permissions.chat" in updated.message


def test_install_and_enable_of_known_keys_say_nothing_more(tmp_path, app_home):
    src = _make_app_source(tmp_path, permissions={"storage": True})
    assert install_app(src).message == "installed test-app v1.0.0"
    assert enable_app("test-app").message == "enabled test-app"


def test_scaffold_readme_points_at_the_reference(tmp_path):
    app_dir = scaffold_app(tmp_path, "ref-app")
    readme = (app_dir / "README.md").read_text(encoding="utf-8")
    assert MANIFEST_REFERENCE_URL in readme
    assert "permissions.sessionApproval" in readme
    assert AppManifest.from_json_file(app_dir / "app.json").permissions.unknown_keys == []
