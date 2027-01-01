"""``tunnel.relay_handle_email_domains`` applies with no restart.

The list only decides how a relayed person with no name is labelled, never who
they are or what they may do, so the dashboard's applier hands a saved change to
the published relay ingress, which every request reads. Driven the way the
watcher drives a subscriber, with a hand-built ``ConfigChange``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart

_NAME = "tunnel.relay_labels"


def _applier(ingress):
    from aiohttp import web

    from kiro_crew.dashboard.kiro_relay.ingress import RELAY_INGRESS_APP_KEY
    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    if ingress is not None:
        app[RELAY_INGRESS_APP_KEY] = ingress
    state = SimpleNamespace(workflow_service=None, channel_manager=None, sessions=None)
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    callback = subs[_NAME].callback()
    assert callback is not None
    return callback


def _change(domains: list[str]) -> ConfigChange:
    old = KiroCrewConfig()
    new = KiroCrewConfig()
    new.tunnel.relay_handle_email_domains = domains
    return ConfigChange(old=old, new=new, changed=frozenset({"tunnel.relay_handle_email_domains"}))


@pytest.mark.asyncio
async def test_tunnel_relay_handle_email_domains_applies_without_restart() -> None:
    from kiro_crew.dashboard.kiro_relay.ingress import RelayIngress

    assert not requires_restart("tunnel.relay_handle_email_domains")
    ingress = RelayIngress(enabled=True, handle_email_domains=["old.example"])
    callback = _applier(ingress)

    await callback(_change(["example.com"]))

    assert ingress.handle_email_domains == frozenset({"example.com"})


@pytest.mark.asyncio
async def test_a_gateway_with_no_relay_ingress_ignores_the_change() -> None:
    callback = _applier(None)
    await callback(_change(["example.com"]))
