"""Install, update and enable name the ``permissions`` keys a manifest declares that grant nothing."""

from __future__ import annotations

import re
from pathlib import Path

from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew import platform as crew_platform
from kiro_crew.apps.app_redaction import unknown_permissions_warnings
from kiro_crew.apps.manager import enable_app, install_app, update_app
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.apps.scaffold import MANIFEST_REFERENCE_URL
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.testing.synthetic_credentials import github_classic

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "app-kit" / "manifest-reference.md"


def test_unknown_keys_are_collected_and_known_ones_are_not():
    perms = Permissions.from_dict({"sessionControl": True, "bad_host_data": 1, "storage": True})
    assert perms.unknown_keys == ["bad_host_data", "sessionControl"]
    assert perms.to_dict() == {"storage": True}


def test_every_documented_permission_key_is_known():
    text = _REFERENCE.read_text(encoding="utf-8")
    documented = re.findall(r"^\| `permissions\.([A-Za-z]+)`", text, flags=re.M)
    assert "sessionApproval" in documented
    assert Permissions.from_dict(dict.fromkeys(documented)).unknown_keys == []


def test_a_key_is_masked_by_the_active_policy_and_escaped(monkeypatch):
    secret = github_classic()
    [line] = unknown_permissions_warnings([secret, "x\ud800\n", "clé"])
    assert secret not in line
    assert "'permissions.x\\ud800\\n', 'permissions.clé'" in line

    monkeypatch.setattr(
        crew_platform, "redact_via_context", lambda text: text.replace("host-secret", "[masked]")
    )
    assert unknown_permissions_warnings(["host-secret"])[0].endswith("'permissions.[masked]'")

    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    [line] = unknown_permissions_warnings(["host-secret"])
    assert "names withheld" in line and "host-secret" not in line


def test_install_enable_and_update_name_unknown_keys(tmp_path, app_home):
    permissions = {"sessionControl": True, "chat": True}
    installed = install_app(_make_app_source(tmp_path, permissions=permissions))
    assert installed.ok, installed.error
    start, _, line = installed.message.partition("; ")
    assert start == "installed test-app v1.0.0"
    assert line.startswith("ignored unknown manifest keys, which grant nothing")
    assert f"{MANIFEST_REFERENCE_URL}#permissions" in line
    assert line.endswith("'permissions.chat', 'permissions.sessionControl'")

    v2 = _make_app_source(tmp_path / "v2", version="1.1.0", permissions=permissions)
    for result in (enable_app("test-app"), enable_app("test-app"), update_app(v2)):
        assert result.ok, result.error
        assert result.warnings == (line,)
        assert "ignored" not in result.message


def test_known_keys_say_nothing_more(tmp_path, app_home):
    src = _make_app_source(tmp_path, permissions={"storage": True})
    assert install_app(src).message == "installed test-app v1.0.0"
    assert enable_app("test-app").warnings == ()
