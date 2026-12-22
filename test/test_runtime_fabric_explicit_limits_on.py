"""A memory soft ceiling the operator stored is kept with the runtime fabric on.

With the fabric on and a backend whose chats share (``limits_off.HOST_MEMORY`` lifted),
the AUTOMATIC value of two memory limits is lifted and a STORED one is kept, as for
every other limit the fabric lifts:

* ``resource_limits.xdist_auto_cap`` (``resource_status.inject_xdist_auto_cap``): a
  stored ``N > 0`` is injected and a stored ``0`` injects nothing, as on main; ``-1``
  or nothing stored (sized from a memory reading) injects nothing.
* ``resource_limits.scope_memory_high_pct`` (``sandbox_cgroup._scope_memory_high_mb``):
  a stored percentage in 0..100 gives main's ``MemoryHigh``, ``0`` gives none; nothing
  stored, or a value the parser refuses, gives none.

With the fabric off, or on a backend whose chats do not share, both read as main.
Config is real files in this test's own data home; nothing reaches systemd.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import limits_off, resource_status
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS

#: The memory reading and CPU count main's automatic xdist cap is sized from here.
_AVAILABLE_GB = 16.0
_CPUS = 8
_MAX_MEM_MB = 20_000


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(params=["off", "on"])
def switch(request, monkeypatch) -> str:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if request.param == "on" else "0")
    return str(request.param)


@pytest.fixture
def sharing(monkeypatch) -> None:
    """The gateway's default backend is KAS, whose chats share."""
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "_backend_shares", lambda backend: backend == ACP_BACKEND_KAS)
    monkeypatch.setattr(limits_off, "HOST_MEMORY_LIFTS", True)  # as on Linux, on any host


@pytest.fixture
def memory(monkeypatch) -> None:
    monkeypatch.setattr(resource_status, "_read_available_gb", lambda: _AVAILABLE_GB)
    monkeypatch.setattr(resource_status, "affinity_cpu_count", lambda: _CPUS)


def _store(home: Path, block: dict | None, *, local: bool = False) -> None:
    if block is None:
        return
    name = "config.local.json" if local else "config.json"
    (home / name).write_text(json.dumps({"resource_limits": block}), encoding="utf-8")


def _auto() -> str:
    return str(resource_status.compute_xdist_auto_workers(_AVAILABLE_GB, _CPUS))


def _xdist(env: dict[str, str] | None = None) -> str | None:
    child = dict(env or {})
    resource_status.inject_xdist_auto_cap(child)
    return child.get(resource_status.XDIST_AUTO_ENV)


def _scope_high() -> int | None:
    from kiro_crew.sandbox_cgroup import _read_resource_limits, _scope_memory_high_mb

    return _scope_memory_high_mb(_MAX_MEM_MB, _read_resource_limits())


# -- xdist_auto_cap --

#: stored block -> (main / off, on with a sharing backend)
_XDIST_CASES = [
    (None, "auto", None),
    ({}, "auto", None),
    ({"xdist_auto_cap": -1}, "auto", None),
    ({"xdist_auto_cap": 0}, None, None),
    ({"xdist_auto_cap": 6}, "6", "6"),
    ({"xdist_auto_cap": -5}, "auto", None),  # refused by the parser: unset
]


@pytest.mark.usefixtures("sharing", "memory")
@pytest.mark.parametrize("block,main,on", _XDIST_CASES)
def test_xdist_keeps_a_stored_cap_and_lifts_the_automatic_one(home, switch, block, main, on):
    _store(home, block)
    want = main if switch == "off" else on
    assert _xdist() == (_auto() if want == "auto" else want)


@pytest.mark.usefixtures("sharing", "memory")
@pytest.mark.parametrize("local", [False, True])
def test_xdist_reads_the_local_overlay_as_main_does(home, switch, local):
    _store(home, {"xdist_auto_cap": 3}, local=local)
    assert _xdist() == "3"


@pytest.mark.usefixtures("sharing", "memory")
@pytest.mark.parametrize("block", [None, {"xdist_auto_cap": 6}, {"xdist_auto_cap": 0}])
def test_xdist_keeps_a_value_already_in_the_environment(home, switch, block):
    _store(home, block)
    assert _xdist({resource_status.XDIST_AUTO_ENV: "2"}) == "2"


@pytest.mark.usefixtures("memory")
@pytest.mark.parametrize("block,main", [(None, "auto"), ({"xdist_auto_cap": 6}, "6")])
def test_xdist_on_a_gateway_that_does_not_share_reads_as_main(home, monkeypatch, block, main):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_CLAUDE)
    _store(home, block)
    assert _xdist() == (_auto() if main == "auto" else main)


@pytest.mark.usefixtures("sharing", "memory")
@pytest.mark.parametrize("block,main", [(None, "auto"), ({"xdist_auto_cap": 6}, "6")])
def test_xdist_for_a_claude_child_on_a_sharing_gateway_reads_as_main(
    home, monkeypatch, block, main
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _store(home, block)
    with limits_off.arriving(ACP_BACKEND_CLAUDE):
        assert _xdist() == (_auto() if main == "auto" else main)


# -- scope_memory_high_pct --

_MAIN_90 = _MAX_MEM_MB * 90 // 100

#: stored block -> (main / off, on with a sharing backend)
_SCOPE_CASES = [
    (None, _MAIN_90, None),
    ({}, _MAIN_90, None),
    ({"scope_memory_high_pct": 90}, _MAIN_90, _MAIN_90),
    ({"scope_memory_high_pct": 50}, _MAX_MEM_MB // 2, _MAX_MEM_MB // 2),
    ({"scope_memory_high_pct": 100}, _MAX_MEM_MB, _MAX_MEM_MB),
    ({"scope_memory_high_pct": 0}, None, None),
    ({"scope_memory_high_pct": 150}, _MAIN_90, None),  # refused by the parser: unset
    ({"scope_memory_high_pct": -1}, _MAIN_90, None),
]


@pytest.mark.usefixtures("sharing")
@pytest.mark.parametrize("block,main,on", _SCOPE_CASES)
def test_scope_keeps_a_stored_percentage_and_lifts_the_automatic_one(home, switch, block, main, on):
    _store(home, block)
    assert _scope_high() == (main if switch == "off" else on)


@pytest.mark.usefixtures("sharing")
def test_scope_reads_config_json_only_as_main_does(home, switch):
    """main's scope read (``sandbox_cgroup._read_resource_limits``) never reads the
    local overlay, so a percentage stored only there counts as unset."""
    _store(home, {"scope_memory_high_pct": 50}, local=True)
    assert _scope_high() == (_MAIN_90 if switch == "off" else None)


@pytest.mark.usefixtures("sharing")
def test_scope_with_an_unreadable_config_counts_as_unset(switch):
    from kiro_crew.sandbox_cgroup import _scope_memory_high_mb

    assert _scope_memory_high_mb(_MAX_MEM_MB, None) == (_MAIN_90 if switch == "off" else None)


@pytest.mark.parametrize("block,main", [(None, _MAIN_90), ({"scope_memory_high_pct": 50}, 10_000)])
def test_scope_on_a_gateway_that_does_not_share_reads_as_main(home, monkeypatch, block, main):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_CLAUDE)
    _store(home, block)
    assert _scope_high() == main


@pytest.mark.usefixtures("sharing")
@pytest.mark.parametrize("block,main", [(None, _MAIN_90), ({"scope_memory_high_pct": 50}, 10_000)])
def test_scope_for_a_claude_engine_on_a_sharing_gateway_reads_as_main(
    home, monkeypatch, block, main
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _store(home, block)
    with limits_off.arriving(ACP_BACKEND_CLAUDE):
        assert _scope_high() == main


@pytest.mark.usefixtures("sharing")
@pytest.mark.parametrize("block,want", [(None, None), ({"scope_memory_high_pct": 50}, "5000M")])
def test_the_scope_argv_carries_a_stored_memory_high(home, monkeypatch, block, want):
    """End to end through ``cgroup_scope_argv``, with no call reaching systemd."""
    import kiro_crew.sandbox as sb

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _store(home, block)
    sb._CGROUP_SCOPE_PROBE = None
    try:
        with (
            patch("kiro_crew.sandbox._probe_cgroup_scope", return_value=(True, "ok")),
            patch(
                "kiro_crew.platform_compat.trusted_system_bin",
                return_value="/usr/bin/systemd-run",
            ),
            patch(
                "kiro_crew.sandbox._cgroup_limits_from_config", return_value=(8192, 10_000, 50, 0)
            ),
            patch("kiro_crew.sandbox._cpu_controller_delegated", return_value=False),
            patch("kiro_crew.sandbox._reconcile_slice_memory_high_off_thread"),
            patch("kiro_crew.sandbox.subprocess.run") as run,
        ):
            out = sb.cgroup_scope_argv(["kiro-cli", "chat"])
    finally:
        sb._CGROUP_SCOPE_PROBE = None
    highs = [a.split("=", 1)[1] for a in out if a.startswith("MemoryHigh=")]
    assert highs == ([] if want is None else [want]), out
    assert "MemoryMax=10000M" in out
    run.assert_not_called()
