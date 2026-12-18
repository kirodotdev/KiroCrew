"""A stand-in for the ``stopped_loop_tombstone`` provider an adopted app registers.

No wheel copy registers one: Research Lab's adopted tree registers its own from its
``backend.seams`` hook. A core test that drives a stop down the branch that keeps the
stopped row plants this stand-in, which keeps the row for a slot whose persisted
provenance is the app. The app's own rule, which also reads the slot key, is tested in
the app's repository.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps import seams

RESEARCH_LAB = "auto-research"


class KeepsForApp:
    """Keeps a stopped loop when the slot's provenance is *app_id*; records each ask."""

    def __init__(self, app_id: str) -> None:
        self.app_id = app_id
        self.asked: list[tuple[str, str]] = []

    def keeps_stopped_loop(self, slot_key: str, app_id: str) -> bool:
        self.asked.append((slot_key, app_id))
        return app_id == self.app_id


def plant_tombstone_provider(
    monkeypatch: pytest.MonkeyPatch, app_id: str = RESEARCH_LAB
) -> KeepsForApp:
    """Register a :class:`KeepsForApp` for *app_id*; *monkeypatch* undoes it."""
    seams.stopped_loop_tombstone()  # the one-time builtin load runs before the copy
    providers = dict(seams._providers)
    planted = KeepsForApp(app_id)
    providers[seams.SEAM_STOPPED_LOOP_TOMBSTONE] = (app_id, planted)
    monkeypatch.setattr(seams, "_providers", providers)
    return planted
