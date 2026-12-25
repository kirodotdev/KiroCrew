"""An app's backend keeps main's soft memory ceiling with the Runtime Fabric on.

The fabric lifts the automatic ``MemoryHigh`` for the chat engines many chats share. An
app's backend is no chat engine: without the ceiling its page cache grows to its hard
limit, where the kernel ends it instead of slowing it down.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from app_backend_helpers import app_env_fixture  # noqa: F401
from app_backend_helpers import _make_app_with_backend

from kiro_crew import limits_off, platform_compat, sandbox
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.apps.manager import install_app
from kiro_crew.testing.ids import UNALLOCATABLE_PID


class _Process(SimpleNamespace):
    """A spawned process: hashable and weakly held, as the backend registry keeps it."""

    __hash__ = object.__hash__


@pytest.fixture
def scoped_host(monkeypatch):
    """A KAS gateway whose chats share, on a host where every scope can be made."""
    monkeypatch.setattr(limits_off, "HOST_MEMORY_LIFTS", True)  # as on Linux, on any host
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: backend == ACP_BACKEND_KAS)
    monkeypatch.setattr(sandbox, "_probe_cgroup_scope", lambda: (True, "ok"))
    # The real one reads this uid's slice, and Windows has no uid.
    monkeypatch.setattr(sandbox, "_cpu_controller_delegated", lambda: False)
    monkeypatch.setattr(sandbox, "_reconcile_slice_memory_high_off_thread", lambda: None)
    monkeypatch.setattr(sandbox, "_read_resource_limits", lambda: None)
    monkeypatch.setattr(
        sandbox, "_cgroup_limits_from_config", lambda _rl=None: (512, 10_000, 100, 0)
    )
    monkeypatch.setattr(sandbox, "probe_scope_oom_policy", lambda *_a: False)
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: f"/usr/bin/{name}")


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_rf_row_36_an_app_backend_scope_keeps_mains_memory_high(
    app_env, scoped_host, tmp_path, monkeypatch, fabric
):
    from kiro_crew.apps import backend as bmod

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    name = "soft-app"
    install_app(_make_app_with_backend(tmp_path, name))
    spawned: list[list[str]] = []

    def popen(argv, *_a, **_k):
        spawned.append(list(argv))
        return _Process(
            pid=UNALLOCATABLE_PID, returncode=None, stdout=None, stderr=None, poll=lambda: None
        )

    monkeypatch.setattr(bmod, "wrap_argv", lambda argv, **_k: (list(argv), None))
    monkeypatch.setattr(bmod, "popen_limited", popen)
    monkeypatch.setattr(bmod, "_proc_start_time", lambda _pid: "ST")
    monkeypatch.setattr(bmod, "_own_spawned_tree", lambda *_a: True)
    monkeypatch.setattr(bmod, "_survived_spawn", lambda _proc, _port: True)
    monkeypatch.setattr(bmod, "_record_app_pid", lambda *_a, **_k: None)
    monkeypatch.setattr(bmod, "_start_health_supervisor", lambda _ap, _hc: None)
    try:
        assert bmod.start_app_backend(name) is not None
    finally:
        with bmod._lock:
            bmod._processes.pop(name, None)
            bmod._allocated_ports.pop(name, None)
            bmod._lifecycle_generation.pop(name, None)
    assert "MemoryMax=10000M" in spawned[0] and "MemoryHigh=9000M" in spawned[0]
    # A chat engine's scope on the same gateway has none with the fabric on.
    engine = sandbox.cgroup_scope_argv(["engine"])
    assert any(a.startswith("MemoryHigh=") for a in engine) is not fabric
