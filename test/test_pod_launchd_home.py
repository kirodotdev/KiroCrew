"""A launchd pod boots with the ``HOME`` its CLI had, not the account's own.

launchd starts an agent with the account's home, and the plist carries only the pod plane
(``environment_vars``), so a CLI given another ``HOME`` (an attached host's job keeps every
place in its own folder) would otherwise boot its pod with the real one.
"""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew.pod import launchd
from kiro_crew.pod.config import PodConfig

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="launchd and pwd are POSIX")


def _plist_env(tmp_path, monkeypatch, home: str) -> dict:
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "pods-env"))
    monkeypatch.setenv("KIROCREW_POD_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    body = launchd.render_plist(PodConfig.load(), "smoke")
    return dict(body.get("EnvironmentVariables") or {})


def test_a_cli_with_a_moved_home_boots_its_pod_with_that_home(tmp_path, monkeypatch) -> None:
    moved = tmp_path / "job" / "home"
    moved.mkdir(parents=True)
    assert _plist_env(tmp_path, monkeypatch, str(moved))["HOME"] == str(moved)


def test_a_cli_with_the_accounts_own_home_pins_no_home(tmp_path, monkeypatch) -> None:
    import pwd

    own = pwd.getpwuid(os.getuid()).pw_dir
    assert "HOME" not in _plist_env(tmp_path, monkeypatch, own)
