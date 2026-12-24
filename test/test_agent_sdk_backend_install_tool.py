"""The goose install row names ``bzip2`` when the Linux host lacks it.

goose's one-line installer downloads a ``.tar.bz2`` and fails to unpack it on a stock
Ubuntu server, which has no ``bzip2``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from kiro_prerequisite_helpers import _make_executable
from test_agent_sdk_backend_install import _ABSENT, _stub_resolvers

from kiro_crew import kiro_prerequisite_candidate, platform_compat
from kiro_crew.acp_backends import ACP_BACKEND_GOOSE, ACP_BACKEND_OPENCODE
from kiro_crew.agent_sdk import backend_install as probe
from kiro_crew.dashboard.handlers.acp_backend_status import _row


@pytest.fixture(autouse=True)
def _host_bin(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    """A Linux host whose only bin directories are empty ones under *tmp_path*."""
    system_bin = tmp_path / "usr-bin"
    system_bin.mkdir()
    _floor_monkeypatch.setattr(kiro_prerequisite_candidate, "_SYSTEM_BIN_DIRS", (str(system_bin),))
    _floor_monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    _floor_monkeypatch.setattr(probe.sys, "platform", "linux")
    probe.clear_probe_cache()
    yield system_bin
    probe.clear_probe_cache()


def _missing(monkeypatch, backend: str) -> probe.BackendInstallState:
    _stub_resolvers(monkeypatch, self_served={backend: _ABSENT})
    state = probe.probe_backend(backend)
    assert state.installed == probe.MISSING
    return state


def test_a_linux_host_without_bzip2_is_told_to_install_it(monkeypatch):
    state = _missing(monkeypatch, ACP_BACKEND_GOOSE)
    assert state.install_tool_missing == "bzip2"
    assert _row(state, frozenset())["install_tool_missing"] == "bzip2"


@pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="Windows cannot represent POSIX execute-bit semantics"
)
def test_installing_bzip2_clears_it_on_the_next_check(monkeypatch, _host_bin):
    assert _missing(monkeypatch, ACP_BACKEND_GOOSE).install_tool_missing == "bzip2"
    _make_executable(_host_bin / "bzip2")
    probe.forget_for_recheck(ACP_BACKEND_GOOSE)
    assert _missing(monkeypatch, ACP_BACKEND_GOOSE).install_tool_missing == ""


def test_macos_is_not_asked_for_bzip2(monkeypatch):
    monkeypatch.setattr(probe.sys, "platform", "darwin")
    assert _missing(monkeypatch, ACP_BACKEND_GOOSE).install_tool_missing == ""


def test_a_wrong_release_names_the_tool_its_reinstall_needs(monkeypatch):
    _stub_resolvers(monkeypatch)
    monkeypatch.setattr(probe.acp_driver, "self_served_wrong_version", lambda _backend: "1.0.0")
    monkeypatch.setattr(probe.acp_driver, "self_served_verified_release", lambda _backend: "1.63.0")
    state = probe.probe_backend(ACP_BACKEND_GOOSE)
    assert (state.found_version, state.install_tool_missing) == ("1.0.0", "bzip2")


def test_a_harness_whose_command_needs_no_tool_names_none(monkeypatch):
    assert _missing(monkeypatch, ACP_BACKEND_OPENCODE).install_tool_missing == ""


def test_the_row_clamps_the_tool_to_a_missing_verdict():
    state = probe.BackendInstallState(
        ACP_BACKEND_GOOSE, "goose", probe.UNKNOWN, install_tool_missing="bzip2"
    )
    assert _row(state, frozenset())["install_tool_missing"] == ""
