"""While a section cannot be read, the last section a read parsed stays in force.

Not the copy the gateway started with and not the loader's defaults: the watcher's
snapshot keeps the section the last read that parsed it gave, with that read's flags,
so every point-of-use reader and live applier answers from it. Each case goes through
the real loader and watcher, in one of the two orders: start, live change, bad edit;
and bad edit, torn file. A section the read dropped only a part of (a Bot row, a
channel server entry) is not kept: what loaded there stays live.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from _hot_reload_helpers import write_config as _write
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name

from kiro_crew import approval_mode_live as aml
from kiro_crew.config import live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.live_last_good import keep_last_good_sections
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import (
    DEGRADED_TAILSCALE,
    degraded_now,
    held_as_defaults,
    whole_discards,
)
from kiro_crew.dashboard.mcp_subscription_switches import config_in_force
from kiro_crew.dashboard.slot_retention import _live_idle_days
from kiro_crew.safety_override import reset_singleton, safety_override

_BROKEN = frozenset({"agent", "dashboard", "mcp_gateway"})


@pytest.fixture(autouse=True)
def _fresh_override():
    reset_singleton()
    yield
    reset_singleton()


def _settings(mode: str, sweep_days: int, wakes: int) -> dict:
    return {
        "agent": {"approval_mode": mode},
        "dashboard": {"idle_slot_sweep_days": sweep_days},
        "mcp_gateway": {"resource_subscriptions": {"wakes_per_day": wakes}},
    }


def _tear(path: Path) -> None:
    """Write a document that does not parse, with a later mtime, as a save cut short."""
    before = path.stat().st_mtime_ns
    path.write_text('{"agent": {"approval_mode": ', encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, max(st.st_mtime_ns, before) + 2_000_000_000))


@pytest.mark.asyncio
async def test_a_bad_edit_after_a_live_change_keeps_the_live_values(cfg_file: Path) -> None:
    _write(cfg_file, _settings("auto", 7, 5))
    boot = KiroCrewConfig.load()
    w = live.watch()
    w.prime(boot)
    _write(cfg_file, _settings("interactive", 3, 2))
    await w.refresh_now()

    _write(cfg_file, {"agent": "not an object", "dashboard": [], "mcp_gateway": 1})
    await w.refresh_now()

    snap = live.snapshot()
    assert snap is not None
    assert _BROKEN <= snap.degraded_sections, "the gates still see the discards"
    assert not _BROKEN & degraded_now(snap), "the snapshot holds the sections, not defaults"
    assert aml.live_agent(boot).approval_mode == "interactive"
    assert aml.configured_approval_mode(boot) == "interactive"
    assert live.section_in_force("agent", boot.agent).approval_mode == "interactive"
    assert live.section_in_force("dashboard", boot.dashboard).idle_slot_sweep_days == 3
    assert _live_idle_days(7) == 3
    orch = SimpleNamespace(_cfg=boot)
    assert config_in_force(orch).mcp_gateway.resource_subscriptions.wakes_per_day == 2

    _write(cfg_file, _settings("auto", 4, 1))
    await w.refresh_now()
    assert aml.live_agent(boot).approval_mode == "auto", "the repair applies"
    assert _live_idle_days(7) == 4
    assert config_in_force(orch).mcp_gateway.resource_subscriptions.wakes_per_day == 1


@pytest.mark.asyncio
async def test_a_torn_file_after_a_bad_edit_keeps_the_grant_the_last_good_read_armed(
    cfg_file: Path,
) -> None:
    _write(
        cfg_file, {"agent": {"approval_mode": "interactive", "dangerously_skip_permissions": True}}
    )
    boot = KiroCrewConfig.load()
    w = live.watch()
    w.prime(boot)
    sub = aml.follow_declared_grant()
    callback = sub.callback()
    assert callback is not None
    with patch("kiro_crew.safety_override.sel"):
        await callback(
            ConfigChange(old=None, new=boot, changed=frozenset({aml.DECLARED_GRANT_PATH}))
        )
        assert safety_override().is_declared

        _write(cfg_file, {"agent": "not an object"})
        await w.refresh_now()
        assert safety_override().is_declared

        _tear(cfg_file)
        await w.refresh_now()
        snap = live.snapshot()
        assert snap is not None and snap.agent.dangerously_skip_permissions is True
        assert safety_override().is_declared, "a torn read does not clear the grant"
        assert aml.live_agent(boot).approval_mode == "interactive"

        _write(cfg_file, {"agent": {"approval_mode": "auto"}})
        await w.refresh_now()
        assert not safety_override().is_declared, "the repaired section withdraws the grant"
        assert aml.live_agent(boot).approval_mode == "auto"
    assert not w._stale


def test_a_section_no_read_has_parsed_keeps_its_flag_and_a_nested_one_follows_its_section() -> None:
    whole = KiroCrewConfig(_read_degraded_sections=frozenset())
    whole.dashboard.idle_slot_sweep_days = 3
    booted_broken = KiroCrewConfig(_read_degraded_sections=frozenset({"agent"}))
    later = KiroCrewConfig(_read_degraded_sections=frozenset({"agent"}))
    assert keep_last_good_sections(booted_broken, later) is later, "nothing good to keep"

    tailnet_broken = KiroCrewConfig(_read_degraded_sections=frozenset({DEGRADED_TAILSCALE}))
    tailnet_broken.dashboard.idle_slot_sweep_days = 5
    dashboard_broken = KiroCrewConfig(_read_degraded_sections=frozenset({"dashboard"}))
    kept = keep_last_good_sections(tailnet_broken, dashboard_broken)
    assert kept.dashboard is tailnet_broken.dashboard
    assert degraded_now(kept) == frozenset({DEGRADED_TAILSCALE}), "its tailscale is defaults"

    nested = KiroCrewConfig(_read_degraded_sections=frozenset({DEGRADED_TAILSCALE}))
    kept = keep_last_good_sections(whole, nested)
    assert kept.dashboard.tailscale is whole.dashboard.tailscale
    assert kept.dashboard is not nested.dashboard and nested.dashboard.tailscale is not None
    assert kept.dashboard.idle_slot_sweep_days == nested.dashboard.idle_slot_sweep_days
    assert degraded_now(kept) == frozenset()


@pytest.mark.asyncio
async def test_a_bot_row_that_does_not_load_leaves_the_rows_that_load_live(
    cfg_file: Path,
) -> None:
    def bots(alpha: dict, beta: str) -> dict:
        return {"agents": {"alpha": alpha, "beta": {"kiro_agent": beta}}}

    _write(cfg_file, bots({"kiro_agent": "a1"}, "b1"))
    w = live.watch()
    w.prime(KiroCrewConfig.load())

    _write(cfg_file, bots({"kiro_agent": "a1", "member_id": "../a"}, "b2"))
    await w.refresh_now()
    snap = live.snapshot()
    assert snap is not None
    assert "agents" in degraded_now(snap) and "agents" not in held_as_defaults(snap)
    assert snap.agents["beta"].kiro_agent == "b2", "another Bot's change is live"
    assert "alpha" not in snap.agents, "the row that did not load is not read"

    _write(cfg_file, bots({"kiro_agent": "a2"}, "b3"))
    await w.refresh_now()
    snap = live.snapshot()
    assert snap is not None and "agents" not in degraded_now(snap)
    assert (snap.agents["alpha"].kiro_agent, snap.agents["beta"].kiro_agent) == ("a2", "b3")


@pytest.mark.asyncio
async def test_a_channel_server_entry_that_does_not_load_leaves_the_entries_that_load_live(
    cfg_file: Path,
) -> None:
    def servers(one: object, two: str) -> dict:
        return {"channel_servers": {"servers": {"one": one, "two": {"note": two}}}}

    _write(cfg_file, servers({"note": "x"}, "y"))
    w = live.watch()
    w.prime(KiroCrewConfig.load())

    _write(cfg_file, servers("not an object", "z"))
    await w.refresh_now()
    snap = live.snapshot()
    assert snap is not None
    assert "channel_servers" in degraded_now(snap)
    assert "channel_servers" not in held_as_defaults(snap)
    assert snap.channel_servers.servers == {"two": {"note": "z"}}


def test_only_a_section_read_as_defaults_is_kept_and_a_kept_part_keeps_its_name() -> None:
    assert whole_discards(
        {"agent": "x", "agents": {}, "dashboard": {"tailscale": None}},
        {"agent", "agents", "dashboard.tailscale", "workspaces"},
    ) == frozenset({"agent", "dashboard.tailscale", "workspaces"})

    partial = KiroCrewConfig(
        _read_degraded_sections=frozenset({DEGRADED_TAILSCALE}), _read_whole_discards=frozenset()
    )
    partial.dashboard.tailscale.allowed_logins = ["you@example.com"]
    good = KiroCrewConfig(_read_degraded_sections=frozenset(), _read_whole_discards=frozenset())
    assert keep_last_good_sections(good, partial) is partial, "what loaded is taken as read"

    unread = KiroCrewConfig(
        _read_degraded_sections=frozenset({DEGRADED_TAILSCALE}),
        _read_whole_discards=frozenset({DEGRADED_TAILSCALE}),
    )
    kept = keep_last_good_sections(partial, unread)
    assert kept.dashboard.tailscale.allowed_logins == ["you@example.com"]
    assert degraded_now(kept) == frozenset({DEGRADED_TAILSCALE}), "still enforced as written"
    assert held_as_defaults(kept) == frozenset()
