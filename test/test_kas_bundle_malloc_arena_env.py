"""Crew's own KAS bundle starts with glibc malloc limits, unless the operator set them.

The engine is a separate Node process, so the gateway's in-process ``mallopt`` cap
does not reach it; the arena cap and the mmap threshold travel as
``MALLOC_ARENA_MAX`` and ``MALLOC_MMAP_THRESHOLD_`` in the spawn env, each on its
own. A kiro-cli relay is left alone.
"""

from __future__ import annotations

import pytest

from kiro_crew import kiro_cli, platform_compat
from kiro_crew.acp import kas_bundle
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.platform_compat_metrics import ENGINE_MALLOC_MMAP_THRESHOLD

_ARENA = "MALLOC_ARENA_MAX"
_MMAP = "MALLOC_MMAP_THRESHOLD_"


@pytest.fixture(autouse=True)
def quiet_host(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep credentials, engine probes and operator defaults independent of the host."""
    mp = _floor_monkeypatch
    mp.setattr("kiro_crew.config.loader.inject_kiro_cli_api_key", lambda _env: None)
    mp.setattr("kiro_crew.config.loader.strip_kiro_cli_api_key", lambda _env: None)
    mp.setattr("kiro_crew.acp.harness.kas.apply_child_env_defaults", lambda _env: None)
    mp.setattr(kiro_cli, "mandatory_mcps_drop_allowed", lambda _binary: False)
    mp.setattr(kas_bundle, "kas_engines_root", lambda home=None: tmp_path / "kas")
    mp.setattr(kas_bundle, "bundled_kas_root", lambda: None)
    mp.setattr(platform_compat, "IS_LINUX", True)


def _bundle_node(tmp_path) -> str:
    return str(tmp_path / "kas" / "0.66.33" / "node" / "bin" / "node")


def test_bundle_spawn_caps_arenas(tmp_path) -> None:
    env: dict[str, str] = {}
    KasHarness().apply_spawn_env(env, spawned_binary=_bundle_node(tmp_path))
    assert env[_ARENA] == "2"
    assert env[_MMAP] == str(ENGINE_MALLOC_MMAP_THRESHOLD) == "32768"


@pytest.mark.parametrize(
    "operator",
    [{_ARENA: "8"}, {_ARENA: ""}, {"GLIBC_TUNABLES": "glibc.malloc.arena_max=4"}],
)
def test_operator_setting_wins(operator, tmp_path) -> None:
    env = dict(operator)
    KasHarness().apply_spawn_env(env, spawned_binary=_bundle_node(tmp_path))
    assert env.get(_ARENA) == operator.get(_ARENA)
    assert env[_MMAP] == "32768"


@pytest.mark.parametrize(
    "operator",
    [{_MMAP: "131072"}, {_MMAP: ""}, {"GLIBC_TUNABLES": "glibc.malloc.mmap_threshold=65536"}],
)
def test_operator_mmap_threshold_wins(operator, tmp_path) -> None:
    env = dict(operator)
    KasHarness().apply_spawn_env(env, spawned_binary=_bundle_node(tmp_path))
    assert env.get(_MMAP) == operator.get(_MMAP)
    assert env[_ARENA] == "2"


def test_operator_child_env_default_wins(tmp_path, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(
        "kiro_crew.acp.harness.kas.apply_child_env_defaults",
        lambda env: env.setdefault(_ARENA, "4"),
    )
    env: dict[str, str] = {}
    KasHarness().apply_spawn_env(env, spawned_binary=_bundle_node(tmp_path))
    assert env[_ARENA] == "4"
    assert env[_MMAP] == "32768"


def test_not_linux_sets_nothing(tmp_path, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    env: dict[str, str] = {}
    KasHarness().apply_spawn_env(env, spawned_binary=_bundle_node(tmp_path))
    assert _ARENA not in env
    assert _MMAP not in env


@pytest.mark.parametrize("spawned_binary", [None, "relay"])
def test_relay_spawn_is_left_to_kiro_cli(spawned_binary, tmp_path) -> None:
    binary = None if spawned_binary is None else str(tmp_path / "bin" / "kiro-cli")
    env: dict[str, str] = {}
    KasHarness().apply_spawn_env(env, spawned_binary=binary)
    assert _ARENA not in env
    assert _MMAP not in env
