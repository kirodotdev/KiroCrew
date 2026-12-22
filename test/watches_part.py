"""Pin a test to the ``watches`` routing part being off (today's one loop per slot).

A test that pins today's one-loop-per-slot behaviour (a different watch on the slot
refused or displaced) asks for :func:`watches_part_off`; with per-watch identity on
(``routing.core`` part ``watches``) the owner-approved behaviour is to arm that watch
beside the others, which ``test_watches_on_siblings.py`` pins. The fixture keeps the
run's own ``routing.core`` setting (``KIROCREW_TEST_ROUTING_CORE``) and only sends the
``watches`` part back through ``routing.fallback``.
"""

from __future__ import annotations

import pytest

from kiro_crew import routing_core
from kiro_crew.config.service_sections import RoutingConfig


@pytest.fixture
def watches_part_off(monkeypatch: pytest.MonkeyPatch) -> RoutingConfig:
    current = routing_core.routing_of(None)
    core = current.core if current is not None else "off"
    fallback = list(current.fallback) if current is not None else []
    routing = RoutingConfig(core=core, fallback=[*fallback, "watches"])
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)
    return routing
