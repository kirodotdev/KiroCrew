"""An autouse fixture for tests that drive a Dev Fleet pod start past its checkout gate.

Those tests stub the CLI, the pin and the unit; the checkout record the gate reads is a
separate concern, pinned in ``test_dev_fleet_pod_trust.py``. An autouse fixture applies
only in a module that imports it by name. It patches through ``_floor_monkeypatch`` so
a test's own ``monkeypatch.undo()`` does not reopen it.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.builtins.dev_fleet import pod_trust


@pytest.fixture(autouse=True)
def _pod_trust_open(_floor_monkeypatch):
    async def _no_refusal(name: str) -> None:
        return None

    async def _no_pin(cfg, name: str, checkout: str) -> None:
        return None

    _floor_monkeypatch.setattr(pod_trust, "start_refusal", _no_refusal)
    _floor_monkeypatch.setattr(pod_trust, "pin_checked_checkout", _no_pin)
