"""``dashboard.dev_switches_at_start``: the start values ``/api/status`` reports."""

from __future__ import annotations

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import dev_switches_at_start

# ``test/conftest_resets_dev_switches.py`` puts ``_at_start`` back to None per test.


def test_nothing_is_reported_before_boot_records() -> None:
    assert dev_switches_at_start.at_start() is None
    assert dev_switches_at_start.wake_inbox_set() is None


def test_defaults_record_the_restart_switches_off() -> None:
    dev_switches_at_start.record(KiroCrewConfig())
    assert dev_switches_at_start.at_start() == {
        "channel_servers.webhook_inbox": False,
        "channel_servers.loops_on_schedule": False,
        "channel_servers.wake_policy_at_claim": False,
    }


def test_a_live_switch_reports_no_start_value() -> None:
    """The three broker switches apply on the running gateway, so the page has no start
    value to compare them with and tags only the switch that waits for a restart."""
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.event_subscriptions.enabled = True
    cfg.channel_servers.webhook_inbox = True
    dev_switches_at_start.record(cfg)
    assert dev_switches_at_start.at_start() == {
        "channel_servers.webhook_inbox": True,
        "channel_servers.loops_on_schedule": False,
        "channel_servers.wake_policy_at_claim": False,
    }


def test_started_on_reads_the_start_value_and_is_off_before_boot() -> None:
    key = "channel_servers.loops_on_schedule"
    assert dev_switches_at_start.started_on(key) is False
    cfg = KiroCrewConfig()
    cfg.channel_servers.loops_on_schedule = True
    dev_switches_at_start.record(cfg)
    assert dev_switches_at_start.started_on(key) is True
    dev_switches_at_start.record(KiroCrewConfig())
    assert dev_switches_at_start.started_on(key) is False


def test_remote_only_start_starts_the_service_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from kiro_crew.dashboard import mcp_subscription_switches as switches
    from kiro_crew.slack.gateway_runtime.mcp_broker import _start_remote_only_subscriptions

    started: list[bool] = []
    monkeypatch.setattr(
        switches,
        "start_resource_subscriptions",
        lambda orch, socket_path, cfg, **kw: started.append(kw["remote_only"]),
    )

    cfg = KiroCrewConfig()
    dev_switches_at_start.record(cfg)
    cfg.mcp_gateway.resource_subscriptions.enabled = True
    cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
    gateway = Mock(_cfg=cfg, _mcp_resource_subscription_task=None)
    _start_remote_only_subscriptions(gateway)
    assert started == [True]
    assert dev_switches_at_start.at_start() == {
        "channel_servers.webhook_inbox": False,
        "channel_servers.loops_on_schedule": False,
        "channel_servers.wake_policy_at_claim": False,
    }


def test_wake_inbox_availability_is_recorded_only_at_boot(monkeypatch) -> None:
    cfg = KiroCrewConfig()
    monkeypatch.delenv("KIROCREW_SCHEDULES", raising=False)
    dev_switches_at_start.record(cfg)
    assert dev_switches_at_start.wake_inbox_set() is False
    cfg.channel_servers.wakes = {"path": "wakes.db", "account": "crew"}
    assert dev_switches_at_start.wake_inbox_set() is False
    dev_switches_at_start.record(cfg)
    cfg.channel_servers.wakes = {}
    assert dev_switches_at_start.wake_inbox_set() is True
    cfg.channel_servers.wakes = {"path": "wakes.db", "account": "crew"}
    monkeypatch.setenv("KIROCREW_SCHEDULES", "0")
    dev_switches_at_start.record(cfg)
    assert dev_switches_at_start.wake_inbox_set() is False


def test_every_key_is_a_bool_the_config_route_saves() -> None:
    # A key with its own Settings control gets no generic rule, so the page's
    # switch saves only through a curated one.
    from kiro_crew.dashboard.core_config_schema import _editable_config_spec

    for key in dev_switches_at_start.DEV_SWITCH_KEYS:
        # Resettable, so ``unset`` still restores the default as the generic rule did.
        assert _editable_config_spec(key) == {"type": "bool", "resettable": True}, key


def test_only_the_three_channel_switches_wait_for_a_gateway_restart() -> None:
    # The three broker switches apply live (or restart their own part), so the page
    # tags none of them (``at_start`` leaves them out).
    from kiro_crew.config.schema import requires_restart, restarts_component
    from kiro_crew.dashboard import mcp_subscription_switches as switches

    waits = {key for key in dev_switches_at_start.DEV_SWITCH_KEYS if requires_restart(key)}
    assert waits == {
        "channel_servers.webhook_inbox",
        "channel_servers.loops_on_schedule",
        "channel_servers.wake_policy_at_claim",
    }
    for key in set(dev_switches_at_start.DEV_SWITCH_KEYS) - waits:
        assert key in switches.PATHS or restarts_component(key) == "mcp_subscriptions", key
