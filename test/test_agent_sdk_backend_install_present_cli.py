"""The codex install row names the host's own ``codex`` when only the adapter is absent.

The verdict is the adapter's alone, because codex-acp bundles its own Codex. A host
that has ``codex`` and no adapter was still told to install Codex, so the row also
says, MISSING-only, that the CLI resolves, and the card asks for the adapter by name.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_agent_sdk_backend_install import _stub_resolvers

from kiro_crew.acp.harness import codex as codex_harness
from kiro_crew.acp_backends import ACP_BACKEND_CODEX
from kiro_crew.agent_sdk import backend_install as probe


@pytest.fixture(autouse=True)
def _clean_cache():
    """Verdicts are cached in a module global, so one test must not seed another."""
    probe.clear_probe_cache()
    yield
    probe.clear_probe_cache()


@pytest.mark.parametrize("host, found", [("/usr/local/bin/codex", True), (None, False)])
def test_host_codex_resolves_reads_the_spawn_resolver(monkeypatch, host, found):
    """The row's "CLI found" comes from the resolver the spawn hands ``CODEX_PATH`` from."""
    from kiro_crew.agent_sdk.drivers import acp as driver

    monkeypatch.setattr(codex_harness, "_resolve_host_codex", lambda: host)
    assert driver.host_codex_resolves() is found


@pytest.mark.parametrize("host, present", [("/usr/local/bin/codex", ("codex",)), (None, ())])
def test_a_missing_adapter_says_whether_the_host_codex_was_found(monkeypatch, host, present):
    _stub_resolvers(monkeypatch, codex_acp=(None, "/usr/bin"), codex=host)
    state = probe.probe_backend(ACP_BACKEND_CODEX)
    assert state.installed == probe.MISSING
    assert state.missing_components == (probe.COMPONENT_CODEX_ACP_ADAPTER,)
    assert state.present_components == present


def test_an_installed_adapter_does_not_look_for_the_host_codex(monkeypatch):
    _stub_resolvers(monkeypatch)
    monkeypatch.setattr(codex_harness, "_resolve_host_codex", MagicMock(side_effect=AssertionError))
    state = probe.probe_backend(ACP_BACKEND_CODEX)
    assert state.installed == probe.INSTALLED
    assert state.present_components == ()


def test_the_status_row_names_a_present_cli_on_a_missing_verdict_only():
    from kiro_crew.dashboard.handlers.acp_backend_status import _row

    half = probe.BackendInstallState(
        ACP_BACKEND_CODEX,
        "codex",
        probe.MISSING,
        ("codex-acp",),
        "npm i",
        present_components=("codex",),
    )
    clamped = probe.BackendInstallState(
        ACP_BACKEND_CODEX, "codex", probe.UNKNOWN, present_components=("codex",)
    )
    assert _row(half, frozenset())["present_components"] == ["codex"]
    assert _row(clamped, frozenset())["present_components"] == []
