"""kiro-cli's internal-sandbox switch is owner-only and read strictly.

On macOS ``~/.kiro/settings/amazon-internal.json`` decides whether a kiro-cli spawn runs
under Kiro Crew's Seatbelt profile or under kiro-cli's own sandbox
(``sandbox_delegation.kiro_internal_sandbox_enabled``). Two things keep that decision
the owner's:

1. The file is write-protected: the file-edit tools are refused on it, both
   launchers seal it read-only in both spellings (``$HOME/.kiro`` and ``KIRO_HOME``), and
   its parents are guarded against rename. Reads stay open: the gateway reads the switch.
2. Only a literal ``true`` turns delegation on.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kiro_crew import (
    sandbox,
    sandbox_delegation,
    sandbox_seals,
    sandbox_seatbelt,
    security,
)
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.security import is_sensitive_path, is_sensitive_write_path

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_LEAF = ("settings", "amazon-internal.json")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway home, so no test names a real user's file."""
    root = tmp_path / "home"
    (root / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    security._home_targets_cache.clear()
    yield root
    security._home_targets_cache.clear()


# ── 1. write protection ──


def test_the_file_tools_refuse_the_switch(home: Path) -> None:
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json") is True
    assert is_sensitive_write_path(str(home / ".kiro" / Path(*_LEAF))) is True


def test_the_file_tools_refuse_the_switch_under_a_moved_kiro_home(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = tmp_path / "kiro-moved"
    (moved / "settings").mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(moved))
    security._home_targets_cache.clear()
    assert is_sensitive_write_path(str(moved.joinpath(*_LEAF))) is True


def test_the_switch_stays_readable(home: Path) -> None:
    # The gateway reads it through ``hooks.safe_read_file``, which refuses a
    # read-sensitive path; fencing reads would turn delegation off everywhere.
    assert is_sensitive_path("~/.kiro/settings/amazon-internal.json") is False


def test_settings_neighbours_stay_writable(home: Path) -> None:
    assert is_sensitive_write_path("~/.kiro/settings") is False
    assert is_sensitive_write_path("~/.kiro/settings/amazon-internal.json.bak") is False
    assert is_sensitive_write_path("~/.kiro/settings/cli.json") is False


@_POSIX_ONLY
def test_both_spellings_are_seal_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    targets = sandbox_seals._resolved_kiro_internal_settings_targets()
    assert str(tmp_path / "home" / ".kiro" / Path(*_LEAF)) in targets
    assert str(tmp_path / "kiro" / Path(*_LEAF)) in targets


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_the_live_plan_seals_the_switch_and_pins_its_parents(
    home: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    switch = str(home / ".kiro" / Path(*_LEAF))
    host = sandbox._live_plan_host(SandboxRequest(tier="standard", backend=backend))
    assert switch in host.kiro_agents_targets
    # The parent rename pin keeps the sealed file at the path its seal names.
    assert any(
        guard == os.path.dirname(switch) or guard.endswith(os.path.dirname(switch))
        for guard in host.readonly_ancestor_guards
    ), host.readonly_ancestor_guards
    plan = plan_confinement(SandboxRequest(tier="standard", backend=backend), host)
    assert switch in plan.readonly


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_the_switch_even_when_absent(home: Path) -> None:
    switch = str(home / ".kiro" / Path(*_LEAF))
    assert not os.path.lexists(switch)
    request = SandboxRequest(tier="standard", backend=BACKEND_SEATBELT)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    profile = sandbox_seatbelt.render_seatbelt_profile(plan)
    assert f'(deny file-write* (literal "{switch}"))' in profile


@_POSIX_ONLY
def test_an_absent_switch_is_not_created(home: Path) -> None:
    # Creating the file would change what kiro-cli reads; only the MCP registry
    # beside it is materialised for the Linux bind.
    sandbox._materialize_kiro_mcp_registry()
    assert not os.path.lexists(home / ".kiro" / Path(*_LEAF))


# ── 2. strict parse ──


@pytest.mark.parametrize(
    "content",
    ['{"sandbox": 1}', '{"sandbox": "true"}', '{"sandbox": "false"}', '{"sandbox": [1]}'],
)
def test_only_a_literal_true_turns_delegation_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    settings = tmp_path / "amazon-internal.json"
    settings.write_text(content)
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(settings))
    assert sandbox_delegation.kiro_internal_sandbox_enabled() is False


def test_a_literal_true_still_turns_delegation_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tmp_path / "amazon-internal.json"
    settings.write_text('{"sandbox": true}')
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(settings))
    assert sandbox_delegation.kiro_internal_sandbox_enabled() is True
