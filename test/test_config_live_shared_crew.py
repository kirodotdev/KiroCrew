"""``dashboard.shared_crew`` fields other than its listeners apply with no restart.

The admission service re-reads its limits on use (``admission_gate.current_service``,
``containment.hard_limits_on``), so only the four listener fields need a restart.
The typing lock's idle window is handed to the running lease registry by the
dashboard's applier, read through the preview gate like every other reader of the
section. Driven the way the watcher drives a subscriber, with a hand-built
``ConfigChange``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart

_NAME = "dashboard.shared_crew.typing_idle_seconds"
_LISTENERS = ("tailnet_direct", "tailnet_direct_https_port", "ssm", "ssm_port")
_LIVE = (
    "admission_enabled",
    "principal_concurrency",
    "crew_concurrency",
    "containment_enabled",
    "hard_limits",
    "typing_idle_seconds",
)


def test_only_the_listener_fields_of_shared_crew_need_a_restart() -> None:
    for name in _LISTENERS:
        assert requires_restart(f"dashboard.shared_crew.{name}"), name
    for name in _LIVE:
        assert not requires_restart(f"dashboard.shared_crew.{name}"), name


def _applier(state):
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    callback = subs[_NAME].callback()
    assert callback is not None
    return callback


def _change() -> ConfigChange:
    cfg = KiroCrewConfig()
    return ConfigChange(
        old=cfg, new=cfg, changed=frozenset({"dashboard.shared_crew.typing_idle_seconds"})
    )


@pytest.mark.asyncio
async def test_dashboard_shared_crew_typing_idle_seconds_applies_without_restart(
    monkeypatch,
) -> None:
    from kiro_crew.shared_crew import typing_lease

    registry = typing_lease.TypingLeaseRegistry(idle_seconds=10)
    state = SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        sessions=None,
        _shared_crew_typing_lease=registry,
    )
    monkeypatch.setattr(  # flake-ok: the idle time the applier copies, not a wait
        typing_lease, "_configured_idle_seconds", lambda: 25
    )

    await _applier(state)(_change())

    assert registry.idle_seconds == 25


@pytest.mark.asyncio
async def test_a_gateway_with_no_lease_registry_yet_builds_it_later(monkeypatch) -> None:
    from kiro_crew.shared_crew import typing_lease

    state = SimpleNamespace(workflow_service=None, channel_manager=None, sessions=None)
    monkeypatch.setattr(  # flake-ok: the idle time the applier copies, not a wait
        typing_lease, "_configured_idle_seconds", lambda: 25
    )

    await _applier(state)(_change())

    # Nothing is built here; the first use reads the window as config holds it.
    assert not hasattr(state, "_shared_crew_typing_lease")
    assert typing_lease.typing_lease_for(state).idle_seconds == 25
