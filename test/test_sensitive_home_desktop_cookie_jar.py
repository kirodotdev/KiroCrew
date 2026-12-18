"""The desktop app's cookie jar is fenced on every platform layout.

Electron keeps the dashboard session cookie (``mc_token_<port>``) in Chromium's
``Network`` folder under the app's ``userData``, named after the npm package name of
each channel. The read gate and the credential mask of an enforced harness's child
cover that folder; the sibling ``logs`` folder stays readable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import cli_desktop
from kiro_crew.acp_backends import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk.tool_gate import adapter_hidden_credential_dirs
from kiro_crew.security import is_sensitive_path, paths_lists

_PARENTS = (
    (".config",),
    ("Library", "Application Support"),
    ("AppData", "Roaming"),
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway home (``USERPROFILE`` too, for Windows)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def test_the_fenced_names_are_the_desktop_package_names() -> None:
    assert paths_lists._DESKTOP_PACKAGE_NAMES == cli_desktop.PACKAGE_NAMES


@pytest.mark.parametrize("parent", _PARENTS, ids=lambda p: "/".join(p))
@pytest.mark.parametrize("name", cli_desktop.PACKAGE_NAMES)
def test_the_desktop_cookie_jar_is_fenced(home: Path, parent: tuple[str, ...], name: str) -> None:
    user_data = home.joinpath(*parent, name)
    network = user_data / "Network"
    for target in (network, network / "Cookies", network / "Cookies-journal"):
        assert is_sensitive_path(str(target)) is True, target
    assert is_sensitive_path(str(user_data / "logs" / "main.log")) is False
    assert str(network) in set(adapter_hidden_credential_dirs(ACP_BACKEND_CODEX))
