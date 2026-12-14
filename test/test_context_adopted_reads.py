"""The context builder's config reads go through ``live.adopted()``.

With the runtime fabric off that is main's ``KiroCrewConfig.load()``; on, the
watcher's snapshot when one is armed.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context_assembly import budget


def _stored(secs: float) -> SimpleNamespace:
    """A config whose stored recall timeout is *secs*: a value read back, never waited on."""
    return SimpleNamespace(memory=SimpleNamespace(startup_recall_timeout_secs=secs))


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_startup_recall_timeout_reads_the_adopted_config(monkeypatch, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    disk = _stored(3.0)
    snap = _stored(7.0)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: disk))
    monkeypatch.setattr(live, "snapshot", lambda: snap)
    assert budget._startup_recall_timeout_secs() == (7.0 if fabric == "1" else 3.0)
