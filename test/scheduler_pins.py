"""Pin routing part ``scheduler`` off for a test that asserts today's timer task.

A test that checks the waiting ``_timer_task`` / ``_task`` itself describes the
off path: with the part on, that wait is a deadline on the shared clock and the
task does not exist. Use ``@pytest.mark.usefixtures("scheduler_off")``; its on-mode
twin, which asserts the clock subscription, lives in
``test/test_scheduler_routing_core.py``. Requested fixtures run after the autouse
ones, so this row replaces whatever the run set (``KIROCREW_TEST_ROUTING_CORE``,
a forcing plugin) and keeps every other part as that run had it.
"""

from __future__ import annotations

import pytest

from kiro_crew import routing_core
from kiro_crew.config.service_sections import RoutingConfig


@pytest.fixture()
def scheduler_off(monkeypatch: pytest.MonkeyPatch) -> RoutingConfig:
    current = routing_core.routing_of(None)
    core = current.core if current is not None else "off"
    fallback = sorted({*(current.fallback if current is not None else ()), "scheduler"})
    routing = RoutingConfig(core=core, fallback=fallback)
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)
    return routing
