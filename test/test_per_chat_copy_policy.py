"""A per-chat copy's wrap in gatewayd reads the policy boot would install (``per_chat_copy``).

gatewayd runs no boot, and ``sandbox.wrap_argv`` reads the edition's sandbox floor, tier
masks and executable resolver from the platform context. So the copy's wrap composes the
policy-only context before every wrap and runs under it, as the shared backend's wrap
does (``backend._sandboxed_backend_argv``); a refused compose refuses the copy, and a
process whose own context answers wraps unscoped. The wrap itself is faked: a test
worker is already inside the sandbox, so a nested one cannot be built.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import sandbox as sandbox_mod
from kiro_crew.mcp_gateway import backend, per_chat_copy
from kiro_crew.mcp_gateway.pool import PoolKey

#: Opts this module out of the conftest guard that spawns backends unwrapped.
BACKEND_SANDBOX = True


@pytest.fixture(autouse=True)
def _a_host_with_a_sandbox(_floor_monkeypatch):
    from kiro_crew import platform_compat

    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.fixture
def unbooted_enterprise(monkeypatch):
    """gatewayd's state on an edition host: the enterprise profile, one companion, no boot."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import PROFILE_ENTERPRISE

    default = bootstrap.build_default_context(KiroCrewConfig(), profile=PROFILE_ENTERPRISE)
    composed = dataclasses.replace(default)
    monkeypatch.setenv("KIROCREW_PROFILE", "enterprise")
    monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [object()])
    monkeypatch.setattr(
        bootstrap, "discover_companion_context", lambda profile, cfg, **_kwargs: composed
    )
    return composed


@pytest.fixture
def governed_wrap(monkeypatch, tmp_path):
    """Both wraps read the governance floor as the real one does, then record the context."""
    from kiro_crew import sandbox_tiers
    from kiro_crew.platform.context import active_scope, current_context

    launcher = tmp_path / "launcher.py"
    launcher.write_text("")
    seen: list[dict[str, Any]] = []

    def _wrap(argv, **kwargs):
        seen.append({"called": True})
        sandbox_tiers._governance_sandbox_floor()
        seen[-1].update(ctx=current_context(), scope=active_scope())
        return ["/launcher", *argv], str(launcher)

    monkeypatch.setattr(sandbox_mod, "wrap_argv", _wrap)
    monkeypatch.setattr(sandbox_mod, "wrapped_by_crew_sandbox", lambda argv: argv[0] == "/launcher")
    monkeypatch.setattr(sandbox_mod, "cgroup_scope_argv", lambda argv: list(argv))
    return seen


def _launch() -> per_chat_copy.PerChatLaunch:
    launch = per_chat_copy.parse_launch(
        {
            "wrap": {"mode": "standard", "strip_python_env": True},
            "background": False,
            "scoped": False,
            "wrapped": True,
            "rlimit": "session-host",
            "env": {"PATH": "/usr/bin"},
            "work_dir": "/work/chat",
            "scope_owner": "dashboard:chat-1",
            "slice": "",
            "session_scope": "s" * 32,
        }
    )
    assert launch is not None
    return launch


def _copy_wrap() -> list[str]:
    argv, _cleanup = per_chat_copy.wrap_argv_for_copy(
        _launch(), "node", ["server.js"], cgroup_scope_argv=sandbox_mod.cgroup_scope_argv
    )
    return argv


def test_an_unbooted_edition_daemon_wraps_a_copy_under_the_shared_backends_policy(
    unbooted_enterprise, governed_wrap
):
    """The copy's wrap succeeds and reads the same edition slots the shared backend's does."""
    from kiro_crew.platform import bootstrap

    assert _copy_wrap()[0] == "/launcher"
    asyncio.run(
        backend._sandboxed_backend_argv(
            ["npx", "srv"], {}, None, (), server="weather", managed_control_plane=False
        )
    )

    copy_ctx, shared_ctx = governed_wrap[0]["ctx"], governed_wrap[1]["ctx"]
    assert copy_ctx.governance is unbooted_enterprise.governance
    assert copy_ctx.sandbox is unbooted_enterprise.sandbox
    assert copy_ctx.governance is shared_ctx.governance and copy_ctx.sandbox is shared_ctx.sandbox
    assert bootstrap._BOOTED is False


@pytest.mark.asyncio
async def test_a_refused_compose_refuses_the_copys_start_and_wraps_nothing(
    unbooted_enterprise, governed_wrap, monkeypatch, tmp_path
):
    """Fail-closed: no unscoped wrap stands in, and no process starts."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import PlatformCompositionError

    def _refuse(profile, cfg, **_kwargs):
        raise PlatformCompositionError("companion refused")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _refuse)
    started: list[Any] = []

    async def _limited(*argv, **kwargs):
        started.append(argv)
        raise AssertionError("a copy started after a refused compose")

    monkeypatch.setattr(sandbox_mod, "create_subprocess_limited", _limited)
    key = PoolKey(
        server_name="browser",
        command_args_hash="a" * 8,
        effective_env_hash="e" * 8,
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )

    with pytest.raises(PlatformCompositionError, match="companion refused"):
        await per_chat_copy.spawn_copy(
            key, _launch(), "srv", [], {"A": "1"}, str(tmp_path), 10.0, "g", "a"
        )
    assert governed_wrap == [] and started == []


def test_each_copy_wrap_reads_the_ceiling_composed_now(
    unbooted_enterprise, governed_wrap, monkeypatch
):
    """A ceiling tightened after the first wrap binds the next one."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform import governance as gov

    _copy_wrap()
    ceiling = gov.GovernanceCeiling(
        version=gov.POLICY_VERSION, boot=gov.BootControls(), controls={}
    )
    tightened = dataclasses.replace(unbooted_enterprise, governance=ceiling)
    monkeypatch.setattr(
        bootstrap, "discover_companion_context", lambda profile, cfg, **_kwargs: tightened
    )
    _copy_wrap()

    assert governed_wrap[0]["ctx"].governance is unbooted_enterprise.governance
    assert governed_wrap[1]["ctx"].governance is tightened.governance


def test_a_booted_process_wraps_its_copies_on_its_own_context_unscoped(
    unbooted_enterprise, governed_wrap, monkeypatch
):
    """An installed context answers every wrap; nothing is composed or scoped over it."""
    from kiro_crew.platform import bootstrap
    from kiro_crew.platform.context import set_context

    def _no_discovery(profile, cfg, **_kwargs):
        raise AssertionError("discovery ran for an installed context")

    monkeypatch.setattr(bootstrap, "discover_companion_context", _no_discovery)
    set_context(unbooted_enterprise)
    _copy_wrap()
    _copy_wrap()

    assert [w["ctx"] for w in governed_wrap] == [unbooted_enterprise, unbooted_enterprise]
    assert [w["scope"] for w in governed_wrap] == [None, None]


def test_a_standalone_daemon_wraps_its_copies_unscoped(governed_wrap, monkeypatch, tmp_path: Path):
    """The plain public profile: the process's own default context answers, as on main."""
    monkeypatch.delenv("KIROCREW_PROFILE", raising=False)
    _copy_wrap()
    assert governed_wrap[0]["scope"] is None
