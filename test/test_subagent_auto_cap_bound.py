"""The auto sub-agent cap is a fixed runaway bound, not a memory figure.

Memory is the agent budget's job, so with the runtime fabric on
``agent.subagent_auto_max`` is 64 where chats share an engine and main's 32 where
each chat has its own process, unless the owner stored a number of their own
(``limits_off.unless_unshared``). A stored 32 is main's default, so it is no choice.
"""

from __future__ import annotations

import json

import pytest

import kiro_crew.subagent as subagent
from kiro_crew import limits_off
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.subagent import (
    compute_max_subagents,
    compute_memory_sized_parallel_cap,
    subagent_count_ceiling,
)

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: ``agent`` sections whose chats share an engine (KAS, the default) or do not.
SHARED: dict = {}
UNSHARED: dict = {"acp_backend": "claude"}


@pytest.fixture(autouse=True)
def _no_learned_cost(_floor_monkeypatch):
    _floor_monkeypatch.setattr(subagent, "read_cap_costs", lambda *a, **k: (None, None))


def _load(monkeypatch, tmp_path, agent: dict, shares: bool) -> KiroCrewConfig:
    """Write a home holding *agent*, load it once (the real sharing decision), and
    check the gateway shares or not as the case says."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    for env in (limits_off.ENV, limits_off.MEMORY_GUARDS_ENV, limits_off.START_LIMITS_ENV):
        monkeypatch.delenv(env, raising=False)
    (home / "config.json").write_text(json.dumps({"agent": agent}), encoding="utf-8")
    _invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    assert limits_off.shares_processes() is shares
    return cfg


def _stored(tmp_path) -> dict:
    return json.loads((tmp_path / "home" / "config.json").read_text(encoding="utf-8"))["agent"]


@pytest.fixture(autouse=True)
def _fresh_config_cache():
    yield
    _invalidate_config_cache()


#: (stored ``subagent_auto_max`` or None, the cap) where chats share, and where not.
SHARED_ROWS = [(None, 64), (32, 64), (64, 64), (40, 40), (63, 63), (65, 64), (100, 64)]
# A stored 65 or 100 reads back clamped to 64, the ceiling, as on main.
UNSHARED_ROWS = [(None, 32), (32, 32), (64, 64), (40, 40), (63, 63), (65, 64), (100, 64)]


@pytest.mark.parametrize(
    ("agent", "shares", "rows"),
    [(SHARED, True, SHARED_ROWS), (UNSHARED, False, UNSHARED_ROWS)],
    ids=["chats share", "chats do not share"],
)
def test_the_auto_cap_is_the_bound_for_how_chats_run(monkeypatch, tmp_path, agent, shares, rows):
    """Shared: a stored value other than main's 32 wins, else 64, clamped to 64.
    Unshared: main's reading. The boot reader agrees and reads no host."""
    for stored, cap in rows:
        body = dict(agent) if stored is None else {**agent, "subagent_auto_max": stored}
        monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
        cfg = _load(monkeypatch, tmp_path, body, shares)
        assert compute_max_subagents(cfg) == cap, stored
        monkeypatch.setattr(subagent, "_available_memory_gb", _no_host_read)
        assert subagent_count_ceiling(cfg) == cap, stored


def _no_host_read() -> float:
    raise AssertionError("the boot reader read host memory")


@pytest.mark.parametrize(("agent", "shares", "cap"), [(SHARED, True, 64), (UNSHARED, False, 32)])
def test_a_home_written_with_32_runs_the_fabric_number_unrewritten(
    monkeypatch, tmp_path, agent, shares, cap
):
    """The 32 every home main wrote is main's default: it stays stored and shown, and
    the fabric's 64 runs where chats share."""
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
    cfg = _load(monkeypatch, tmp_path, {**agent, "subagent_auto_max": 32}, shares)
    assert _stored(tmp_path)["subagent_auto_max"] == 32
    assert cfg.agent.subagent_auto_max == 32
    assert compute_max_subagents(cfg) == cap


#: Rows a revert of the bound changes: shared and unshared, nothing stored.
BOUND_ROWS = [(SHARED, True, 64), (UNSHARED, False, 32)]


@pytest.mark.parametrize(("agent", "shares", "cap"), BOUND_ROWS)
def test_unreadable_memory_still_gives_three(monkeypatch, tmp_path, agent, shares, cap):
    cfg = _load(monkeypatch, tmp_path, agent, shares)
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
    assert compute_max_subagents(cfg) == cap
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: -1.0)
    assert compute_max_subagents(cfg) == 3


@pytest.mark.parametrize(("agent", "shares", "cap"), BOUND_ROWS)
def test_a_disabled_floor_sizes_from_memory_under_the_bound(
    monkeypatch, tmp_path, agent, shares, cap
):
    """With ``spawn_min_memory_gb`` 0 the count is sized from host memory, clamped to
    the same bound; a small host still sizes below it."""
    cfg = _load(monkeypatch, tmp_path, {**agent, "spawn_min_memory_gb": 0}, shares)
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
    assert compute_max_subagents(cfg) == compute_memory_sized_parallel_cap(cfg) == cap
    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 8.0)
    assert 3 <= compute_max_subagents(cfg) < 32


def test_a_kas_engine_that_cannot_share_keeps_64(monkeypatch, tmp_path):
    """A KAS engine below the sharing floor refuses sharing by structure
    (``limits_off.STRUCTURAL_REFUSALS``), so every chat has its own engine, yet the
    auto cap keeps 64: ``unless_unshared`` keeps count limits lifted there and the
    agent budget prices each own-engine start. A ruling, written in
    docs/system-specs/modules/subagent.md ("Memory, not a count cap, bounds
    concurrency": "A KAS gateway whose chats cannot share by structure ... keeps 64")."""
    from kiro_crew.acp import chat_runtime_sharing as crs

    monkeypatch.setattr(subagent, "_available_memory_gb", lambda: 174.7)
    monkeypatch.setattr(crs, "_LAST_KAS_READY", {})
    cfg = _load(monkeypatch, tmp_path, SHARED, True)
    crs.note_kas_ready("", False)
    assert limits_off.shares_processes() is False
    assert compute_max_subagents(cfg) == 64
    assert subagent_count_ceiling(cfg) == 64
