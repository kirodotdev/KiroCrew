"""kiro-cli's internal-sandbox switch is owner-only, read strictly, and checked after spawn.

On macOS ``~/.kiro/settings/amazon-internal.json`` decides whether a kiro-cli spawn runs
under Kiro Crew's Seatbelt profile or under kiro-cli's own sandbox
(``sandbox_delegation.kiro_internal_sandbox_enabled``). Three things keep that decision
the owner's:

1. The file is write-protected: the file-edit tools are refused on it, both
   launchers seal it read-only in both spellings (``$HOME/.kiro`` and ``KIRO_HOME``), and
   its parents are guarded against rename. Reads stay open: the gateway reads the switch.
2. Only a literal ``true`` turns delegation on.
3. A delegated spawn the kernel does not report as sandboxed after ``initialize`` is
   stopped, so every delegated spawn runs under a sandbox the kernel confirms.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import (
    platform_compat,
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


# ── 3. fail closed after a delegated spawn ──


@pytest.fixture
def macos(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check under test is macOS's; Windows skips it (its own test below)."""
    monkeypatch.setattr("kiro_crew.sandbox.sys.platform", "darwin")


def _own_tier(monkeypatch: pytest.MonkeyPatch, tier: str) -> None:
    """Pin the tier Kiro Crew would apply, which the refusal's remedy is worded for."""
    monkeypatch.setattr("kiro_crew.sandbox.configured_sandbox_mode", lambda: tier)
    monkeypatch.setattr("kiro_crew.sandbox.effective_sandbox_mode", lambda mode: mode)


@pytest.mark.usefixtures("macos")
@pytest.mark.parametrize("kernel", [False, None])
def test_a_delegated_spawn_the_kernel_does_not_confirm_is_refused(
    monkeypatch: pytest.MonkeyPatch, kernel: bool | None
) -> None:
    _own_tier(monkeypatch, "standard")
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: kernel)
    with pytest.raises(
        sandbox_delegation.DelegatedSandboxUnconfirmed, match="does not report the kiro-cli process"
    ):
        sandbox_delegation.require_delegated_spawn_confined(4242, delegated=True)


def test_a_delegated_spawn_the_kernel_confirms_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: True)
    sandbox_delegation.require_delegated_spawn_confined(4242, delegated=True)


def test_a_spawn_that_was_not_delegated_is_not_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(_pid: int) -> bool:
        raise AssertionError("checked a spawn Crew's own sandbox owns")

    monkeypatch.setattr(platform_compat, "process_is_sandboxed", _unexpected)
    sandbox_delegation.require_delegated_spawn_confined(4242, delegated=False)


@pytest.mark.usefixtures("macos")
def test_the_refusal_never_advises_removing_the_only_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # agent.sandbox="off": Crew builds no profile, so the remedy names
    # agent.sandbox first and keeps a sandbox in place.
    _own_tier(monkeypatch, "off")
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: False)
    with pytest.raises(sandbox_delegation.DelegatedSandboxUnconfirmed) as excinfo:
        sandbox_delegation.require_delegated_spawn_confined(4242, delegated=True)
    assert 'Set agent.sandbox to "auto" first' in str(excinfo.value)
    assert "hand isolation back" not in str(excinfo.value)


@pytest.mark.usefixtures("macos")
def test_a_delegated_spawn_with_no_pid_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _own_tier(monkeypatch, "standard")
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: True)
    with pytest.raises(sandbox_delegation.DelegatedSandboxUnconfirmed):
        sandbox_delegation.require_delegated_spawn_confined(None, delegated=True)


def test_windows_delegation_has_no_kernel_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows exposes no sandbox query; its delegation keeps today's policy.
    monkeypatch.setattr("kiro_crew.sandbox.sys.platform", "win32")
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: None)
    sandbox_delegation.require_delegated_spawn_confined(4242, delegated=True)


def test_the_wrap_records_a_delegation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = tmp_path / "amazon-internal.json"
    settings.write_text('{"sandbox": true}')
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(settings))
    monkeypatch.setattr("kiro_crew.sandbox.sys.platform", "darwin")
    delegated: list[bool] = []
    argv, _cleanup = sandbox.wrap_argv(
        ["/usr/local/bin/kiro-cli", "acp"], mode="auto", delegated_out=delegated
    )
    assert argv[-2:] == ["/usr/local/bin/kiro-cli", "acp"]
    assert delegated == [True]


def test_the_wrap_records_nothing_when_crew_keeps_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = tmp_path / "amazon-internal.json"
    settings.write_text('{"sandbox": false}')
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(settings))
    delegated: list[bool] = []
    sandbox.wrap_argv(["/usr/local/bin/kiro-cli", "acp"], mode="off", delegated_out=delegated)
    assert delegated == []


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_the_runtime_stops_a_delegated_child_the_kernel_does_not_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end on the shared runtime: real child, real ``initialize``, real reap."""
    from kiro_crew.acp import runtime as runtime_mod
    from kiro_crew.acp import skill_projection
    from kiro_crew.acp.harness.base import SpawnPlan
    from kiro_crew.acp.runtime import AcpRuntime, AcpRuntimeError
    from kiro_crew.testing import fake_acp_backend

    rt = AcpRuntime(work_dir=tmp_path / "wd", agent="kirocrew", sandbox_mode="off")
    rt._KILL_TERM_TIMEOUT = 1.0
    rt._KILL_REAP_TIMEOUT = 1.0

    async def _plan() -> SpawnPlan:
        return SpawnPlan(
            argv=[sys.executable, fake_acp_backend.__file__, "acp", "--agent", "kirocrew"]
        )

    def _delegating_wrap(argv: list[str], *_args: Any, **kwargs: Any) -> tuple[list[str], None]:
        out = kwargs.get("delegated_out")
        if out is not None:
            out.append(True)
        return list(argv), None

    monkeypatch.setattr(rt, "_resolve_spawn_plan", _plan)
    monkeypatch.setattr(
        skill_projection, "prepare_native_skill_projection", lambda _wd, **_kw: None
    )
    monkeypatch.setattr(runtime_mod, "wrap_argv", _delegating_wrap)
    monkeypatch.setattr(platform_compat, "process_is_sandboxed", lambda _pid: False)
    try:
        with pytest.raises(AcpRuntimeError, match="does not report the kiro-cli process"):
            await rt.spawn()
        assert rt._process is None, "the unconfirmed child outlived its refused start"
    finally:
        if rt._process is not None:
            await rt.kill(expected=True, reason="test teardown")
