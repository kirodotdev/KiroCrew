"""The ``stopped_loop_tombstone`` seam, and the stop path that asks it.

A stop of a legacy autonudge loop removes the row, except on a slot whose app reads
the stopped row back. Core asks through :mod:`kiro_crew.apps.seams` with the slot's
persisted app provenance, and the app that reads the row answers. No wheel copy
provides it: a former built-in's adopted tree registers its provider from its own
``backend.seams`` hook (app-kit-platform.md § 30, "An adopted tree whose wheel copy is
gone"), which ``test_app_seams.py`` covers. These tests plant a provider instead.

The registry is process-global, so every test that changes it does so through
``monkeypatch`` on ``seams._providers`` and the change is undone afterwards.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.apps import seams
from kiro_crew.dashboard import session_directive_apply_monitor as monitor

SEAM = seams.SEAM_STOPPED_LOOP_TOMBSTONE


@pytest.fixture()
def registry(monkeypatch):
    """The real registry with the shipped providers loaded, restored afterwards."""
    seams.stopped_loop_tombstone()
    monkeypatch.setattr(seams, "_providers", dict(seams._providers))
    return seams._providers


class _Keeps:
    def __init__(self, answer):
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def keeps_stopped_loop(self, slot_key, app_id):
        self.asked.append((slot_key, app_id))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def test_no_shipped_copy_provides_the_seam(registry):
    """In a home that adopted nothing, the seam has no provider and stops remove rows."""
    assert SEAM not in registry
    slot = SimpleNamespace(_app="app-a")
    assert monitor._keeps_stopped_loop(slot, "research-a1b2c3d4") is False


class TestTheStopPathAsksTheSeam:
    @pytest.mark.parametrize("answer", [True, False])
    def test_the_verdict_is_the_providers(self, registry, answer):
        registry[SEAM] = ("app-a", _Keeps(answer))
        slot = SimpleNamespace(_app="app-a")
        assert monitor._keeps_stopped_loop(slot, "research-a1b2c3d4") is answer

    def test_the_slots_provenance_is_what_the_provider_reads(self, registry):
        spy = _Keeps(True)
        registry[SEAM] = ("app-a", spy)
        assert monitor._keeps_stopped_loop(SimpleNamespace(_app="app-a"), "w-1") is True
        assert monitor._keeps_stopped_loop(SimpleNamespace(), "w-2") is True
        assert monitor._keeps_stopped_loop(None, "w-3") is True
        assert spy.asked == [("w-1", "app-a"), ("w-2", ""), ("w-3", "")]

    def test_with_no_provider_nothing_is_kept(self, registry):
        registry.pop(SEAM, None)
        slot = SimpleNamespace(_app="app-a")
        assert monitor._keeps_stopped_loop(slot, "research-a1b2c3d4") is False

    def test_a_provider_that_raises_keeps_nothing(self, registry, caplog):
        registry[SEAM] = ("app-a", _Keeps(RuntimeError("boom")))
        assert monitor._keeps_stopped_loop(SimpleNamespace(_app="app-a"), "w-1") is False
        assert "the stopped_loop_tombstone seam could not answer" in caplog.text
