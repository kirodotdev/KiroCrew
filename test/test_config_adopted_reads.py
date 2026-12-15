"""The session-start path reads the adopted config, not a fresh load per read.

Each start read ``KiroCrewConfig.load()`` about a dozen times (2 ms each, 14% of the
gateway's held GIL in a 100-chat burst). With the runtime fabric on and the watcher
armed those reads take its snapshot, which must be the same config a load would
build; with no watcher, or with the fabric off, they load exactly as main does.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache


@pytest.fixture
def _home(tmp_path, _floor_monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"agent": {"env": {"FOO": "bar"}, "mcp_registry_mode": True}}),
        encoding="utf-8",
    )
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    _invalidate_config_cache()
    yield home
    _invalidate_config_cache()


def _readers() -> dict:
    from kiro_crew import (
        memory_dream,
        memory_lesson_dedup,
        memory_lesson_fold,
        memory_relevance_rule,
        memory_rule_authority,
        memory_tier_policy,
    )
    from kiro_crew.acp import kas_route
    from kiro_crew.acp.agent_env import agent_env_overlay
    from kiro_crew.acp.child_env_defaults import _configured_defaults
    from kiro_crew.acp.session_handle_watchdog import _load_watchdog_settings
    from kiro_crew.agent_materialization.managed_mcp import _read_mcp_registry_mode
    from kiro_crew.config.loader_pipeline import workspace_dir_for
    from kiro_crew.dashboard.remote_dispatch_headroom import remote_dispatch_settings
    from kiro_crew.members_parts.member_space import member_slug

    return {
        "env": agent_env_overlay(),
        "registry": _read_mcp_registry_mode(),
        "watchdog": _load_watchdog_settings(),
        "route": kas_route.resolve_kas_route(environ={}),
        "workspace": workspace_dir_for(None),
        "dream": memory_dream.configured_mode(),
        "child_env": _configured_defaults(),
        "remote_dispatch": remote_dispatch_settings(),
        "slug": member_slug("Atlas"),
        "modes": [
            m.configured_mode()
            for m in (
                memory_lesson_dedup,
                memory_lesson_fold,
                memory_relevance_rule,
                memory_rule_authority,
                memory_tier_policy,
            )
        ],
    }


def test_the_snapshot_reads_answer_what_a_load_answers(_home):
    loaded = _readers()
    with patch("kiro_crew.config.live._WATCH", live.ConfigWatch()):
        live.watch().prime(KiroCrewConfig.load())
        assert live.adopted() == KiroCrewConfig.load()
        assert _readers() == loaded
    assert loaded["env"].get("FOO") == "bar" and loaded["registry"] is True


def test_an_armed_watcher_spares_the_start_path_every_load(_home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    with patch("kiro_crew.config.live._WATCH", live.ConfigWatch()):
        live.watch().prime(KiroCrewConfig.load())
        with patch.object(KiroCrewConfig, "load", side_effect=AssertionError("loaded")):
            _readers()


def test_with_no_watcher_the_reads_load_as_before(_home):
    assert live.snapshot() is None
    assert live.adopted() == KiroCrewConfig.load()


def test_with_the_fabric_off_an_armed_watcher_still_loads_from_disk(_home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    with patch("kiro_crew.config.live._WATCH", live.ConfigWatch()):
        live.watch().prime(KiroCrewConfig.load())
        with patch.object(KiroCrewConfig, "load", side_effect=AssertionError("loaded")):
            with pytest.raises(AssertionError, match="loaded"):
                live.adopted()
