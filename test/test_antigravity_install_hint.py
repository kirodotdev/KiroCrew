"""Google Antigravity's install guidance is prose for this host, never a copyable command."""

from __future__ import annotations

import pytest

from kiro_crew.acp.harness.antigravity import (
    ANTIGRAVITY_ACP_BIN,
    ANTIGRAVITY_HARNESS_BIN,
    ANTIGRAVITY_INSTALL_HINT,
    AntigravityResolution,
    antigravity_install_hint,
    antigravity_not_found_message,
)
from kiro_crew.agent_sdk import backend_install as probe
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

_RELEASES = "https://dl.google.com/agy-extensions/releases/"


@pytest.fixture(autouse=True)
def _clean_cache():
    probe.clear_probe_cache()
    yield
    probe.clear_probe_cache()


@pytest.mark.parametrize(
    ("system", "machine", "url"),
    [
        ("linux", "x86_64", "linux/agy-acp-server-1.4.4-linux-x86_64.zip"),
        ("linux", "aarch64", "linux/agy-acp-server-1.4.4-linux-arm64.zip"),
        ("darwin", "arm64", "macos/agy-acp-server-1.4.4-darwin-arm64.zip"),
        ("darwin", "x86_64", "macos/agy-acp-server-1.4.4-darwin-x86_64.zip"),
        ("win32", "AMD64", "windows/agy-acp-server-1.4.4-windows-x86_64.zip"),
        ("win32", "ARM64", "windows/agy-acp-server-1.4.4-windows-arm64.zip"),
    ],
)
def test_the_hint_names_this_hosts_archive(system: str, machine: str, url: str) -> None:
    hint = antigravity_install_hint(system, machine)
    assert _RELEASES + url in hint
    assert "PLATFORM" not in hint and "/OS/" not in hint
    assert ANTIGRAVITY_ACP_BIN in hint and ANTIGRAVITY_HARNESS_BIN in hint
    assert "Kiro Crew verifies Google Antigravity ACP 1.4.4 only" in hint
    assert "ANTIGRAVITY_ACP_BIN" in hint


@pytest.mark.parametrize(("system", "machine"), [("freebsd13", "x86_64"), ("linux", "riscv64")])
def test_a_host_with_no_published_archive_gets_the_generic_hint(system: str, machine: str) -> None:
    assert antigravity_install_hint(system, machine) == ANTIGRAVITY_INSTALL_HINT


def test_the_spawn_failure_carries_this_hosts_hint() -> None:
    message = antigravity_not_found_message(AntigravityResolution(None, None, "/usr/bin"))
    assert antigravity_install_hint() in message


@pytest.mark.parametrize(("server", "helper"), [(False, False), (True, False), (False, True)])
def test_a_missing_install_sends_instructions_and_no_command(
    monkeypatch: pytest.MonkeyPatch, server: bool, helper: bool
) -> None:
    monkeypatch.setattr(
        probe.acp_driver, "antigravity_components_resolve", lambda: (server, helper)
    )
    state = probe.probe_backend(ACP_BACKEND_ANTIGRAVITY)
    assert state.installed == probe.MISSING
    assert state.install_command == ""
    assert state.install_instructions == antigravity_install_hint()


def test_an_installed_pair_sends_no_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe.acp_driver, "antigravity_components_resolve", lambda: (True, True))
    monkeypatch.setattr(probe.acp_driver, "antigravity_cached_negative", lambda: False)
    state = probe.probe_backend(ACP_BACKEND_ANTIGRAVITY)
    assert state.installed == probe.INSTALLED
    assert state.install_instructions == ""
