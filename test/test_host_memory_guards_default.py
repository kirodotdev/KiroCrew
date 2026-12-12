"""Memory readings refuse, defer and size nothing by default (``limits_off.HOST_MEMORY``).

Each case feeds the reading a Mac gives under ordinary use: little "available"
memory (``vm_stat`` counts the compressor and the file cache as used) and a raised
kernel pressure level. ``KIROCREW_MEMORY_GUARDS=1`` turns every guard back on, which
is also what the code before this change did by default.
"""

from __future__ import annotations

import pytest

from kiro_crew import limits_off, platform_compat, resource_status
from kiro_crew.agent_budget import AgentBudget

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: What a busy Mac reports as available, in GB.
MAC_AVAILABLE_GB = 0.3


@pytest.fixture(autouse=True)
def _mac_reading(_floor_monkeypatch):
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: MAC_AVAILABLE_GB)
    _floor_monkeypatch.setattr(
        resource_status, "_read_posture_available_gb", lambda *_a, **_k: MAC_AVAILABLE_GB
    )
    _floor_monkeypatch.delenv(limits_off.ENV, raising=False)


def _guards(monkeypatch, on: bool) -> None:
    if on:
        monkeypatch.setenv(limits_off.MEMORY_GUARDS_ENV, "1")
    else:
        monkeypatch.delenv(limits_off.MEMORY_GUARDS_ENV, raising=False)


@pytest.mark.parametrize("on", [False, True])
def test_the_critical_posture_admission(monkeypatch, on):
    """Cron firings, auto-nudge ticks, task steps, workflow calls, helper turns and
    work-ledger creates all ask this one check."""
    _guards(monkeypatch, on)
    assert resource_status.admission_check().admitted is (not on)


@pytest.mark.parametrize("on", [False, True])
def test_the_pre_warm_allowance(monkeypatch, on):
    _guards(monkeypatch, on)
    allowance = resource_status.prewarm_allowance(MAC_AVAILABLE_GB)
    assert allowance == (0 if on else limits_off.UNLIMITED)


@pytest.mark.parametrize("on", [False, True])
def test_the_agent_budget_width(monkeypatch, on):
    # A Mac's reading never sizes the line, guards on or off: the machine's size does.
    # Linux and Windows readings are honest and still size it.
    _guards(monkeypatch, on)
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    budget = AgentBudget(read_free=lambda: 0, read_machine=lambda: 112)
    assert budget.limit() == 112


@pytest.mark.parametrize("on", [False, True])
def test_the_recall_child_free_memory_refusal(monkeypatch, on):
    from kiro_crew import recall_pool

    _guards(monkeypatch, on)
    pool = recall_pool.RecallPool(
        1, 512, argv=["/nonexistent-recall-child"], free_memory_mb=lambda: 300.0
    )
    with pytest.raises(Exception) as err:
        pool._spawn()
    refused = isinstance(err.value, recall_pool.ChildUnavailable) and "MB free" in str(err.value)
    assert refused is on


@pytest.mark.parametrize("on", [False, True])
def test_the_adaptive_controller_memory_signal(monkeypatch, on):
    from kiro_crew.adaptive.controller import probe_host

    _guards(monkeypatch, on)
    assert (probe_host().free_mem_mb >= 0) is on


@pytest.mark.parametrize("on", [False, True])
def test_the_agent_child_xdist_cap(monkeypatch, on):
    _guards(monkeypatch, on)
    monkeypatch.setattr(resource_status, "_xdist_cap_config", lambda: -1)
    env: dict[str, str] = {}
    resource_status.inject_xdist_auto_cap(env)
    assert (resource_status.XDIST_AUTO_ENV in env) is on


@pytest.mark.parametrize("on", [False, True])
def test_the_loop_boot_pacer(monkeypatch, on):
    import asyncio

    from kiro_crew.autonudge_service import boot_pacer

    _guards(monkeypatch, on)
    posture = asyncio.run(boot_pacer.probe_host_posture())
    assert (posture == resource_status.POSTURE_CRITICAL) is on


@pytest.mark.parametrize("on", [False, True])
def test_the_mcp_daemon_process_ceiling(monkeypatch, on):
    from kiro_crew.mcp_gateway.host_budget import resolve_limits

    _guards(monkeypatch, on)
    limits = resolve_limits(
        max_procs=0, max_rss_mb=0, max_fds=0, memory_mb=MAC_AVAILABLE_GB * 1024, max_backends=8
    )
    assert (limits.max_procs > 0) is on


# -- Linux: the agents slice and each agent scope --


@pytest.mark.parametrize("on", [False, True])
def test_the_agents_slice_soft_ceiling(monkeypatch, on):
    """50 chats on a 32 GB host passed the slice MemoryHigh (75% of RAM, 23.1 GB):
    the kernel throttled every KAS engine and their initialize timed out."""
    from kiro_crew import sandbox_slice

    _guards(monkeypatch, on)
    desired = sandbox_slice._desired_slice_memory_high()
    assert (desired == "infinity") is (not on)


@pytest.mark.parametrize("on", [False, True])
def test_each_agent_scope_soft_ceiling(monkeypatch, on):
    from kiro_crew.sandbox_cgroup import _scope_memory_high_mb

    _guards(monkeypatch, on)
    assert (_scope_memory_high_mb(20_000, None) is None) is (not on)
