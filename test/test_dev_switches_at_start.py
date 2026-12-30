"""``dashboard.dev_switches_at_start``: the start values ``/api/status`` reports."""

from __future__ import annotations

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import dev_switches_at_start

# ``test/conftest_resets_dev_switches.py`` puts ``_at_start`` back to None per test.


def test_nothing_is_reported_before_boot_records() -> None:
    assert dev_switches_at_start.at_start() is None
    assert dev_switches_at_start.wake_inbox_set() is None


def test_defaults_record_every_switch_off() -> None:
    dev_switches_at_start.record(KiroCrewConfig())
    assert dev_switches_at_start.at_start() == {
        key: False for key in dev_switches_at_start.DEV_SWITCH_KEYS
    }


def test_each_switch_records_the_value_the_config_holds() -> None:
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.event_subscriptions.enabled = True
    cfg.mcp_gateway.resource_subscriptions.event_service = True
    cfg.channel_servers.webhook_inbox = True
    dev_switches_at_start.record(cfg)
    assert dev_switches_at_start.at_start() == {
        "mcp_gateway.event_subscriptions.enabled": True,
        "mcp_gateway.resource_subscriptions.enabled": False,
        "mcp_gateway.resource_subscriptions.event_service": True,
        "channel_servers.webhook_inbox": True,
    }


def test_a_broker_start_replaces_only_the_mcp_gateway_values() -> None:
    dev_switches_at_start.record(KiroCrewConfig())
    cfg = KiroCrewConfig()
    cfg.mcp_gateway.resource_subscriptions.enabled = True
    cfg.channel_servers.webhook_inbox = True
    dev_switches_at_start.record_broker(cfg)
    snapshot = dev_switches_at_start.at_start()
    assert snapshot is not None
    assert snapshot["mcp_gateway.resource_subscriptions.enabled"] is True
    # The webhook inbox starts with the gateway only.
    assert snapshot["channel_servers.webhook_inbox"] is False


def test_a_broker_start_before_boot_records_nothing() -> None:
    dev_switches_at_start.record_broker(KiroCrewConfig())
    assert dev_switches_at_start.at_start() is None


def test_remote_only_start_updates_only_the_resource_switches() -> None:
    from unittest.mock import Mock

    from kiro_crew.slack.gateway_runtime.mcp_broker import _start_remote_only_subscriptions

    cfg = KiroCrewConfig()
    dev_switches_at_start.record(cfg)
    cfg.mcp_gateway.event_subscriptions.enabled = True
    cfg.mcp_gateway.resource_subscriptions.enabled = True
    cfg.mcp_gateway.resource_subscriptions.remote_enabled = True
    cfg.mcp_gateway.resource_subscriptions.event_service = True
    gateway = Mock(_cfg=cfg, _mcp_resource_subscription_task=None)
    _start_remote_only_subscriptions(gateway)
    snapshot = dev_switches_at_start.at_start()
    assert snapshot is not None
    assert snapshot["mcp_gateway.resource_subscriptions.enabled"] is True
    assert snapshot["mcp_gateway.resource_subscriptions.event_service"] is True
    assert snapshot["mcp_gateway.event_subscriptions.enabled"] is False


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


def test_every_key_is_a_restart_only_config_field() -> None:
    from kiro_crew.config.schema import requires_restart

    assert all(requires_restart(key) for key in dev_switches_at_start.DEV_SWITCH_KEYS)
