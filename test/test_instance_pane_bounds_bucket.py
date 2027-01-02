"""The arithmetic of a capability's bounds: a request bucket and an open-socket count."""

from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def bounds_mod():
    """The bounds module, imported per test so this file collects on a tree without it."""
    return importlib.import_module("kiro_crew.dashboard.instance_pane_bounds")


class TestBucket:
    def test_a_fresh_capability_may_spend_its_whole_burst_then_is_refused(
        self, monkeypatch, bounds_mod
    ):
        monkeypatch.setattr(bounds_mod, "REQUEST_BURST", 3)
        bounds = bounds_mod.CapabilityBounds()
        assert [bounds.take_request(now=10.0) for _ in range(4)] == [True, True, True, False]

    def test_it_earns_requests_back_over_time_up_to_the_burst(self, monkeypatch, bounds_mod):
        monkeypatch.setattr(bounds_mod, "REQUEST_BURST", 3)
        bounds = bounds_mod.CapabilityBounds()
        for _ in range(3):
            assert bounds.take_request(now=0.0)
        assert not bounds.take_request(now=0.0)
        # One refill period earns one request back; ten seconds earns no more than the burst.
        period = 1.0 / bounds_mod.REQUEST_REFILL_PER_SEC
        assert bounds.take_request(now=period)
        assert not bounds.take_request(now=period)
        assert [bounds.take_request(now=10.5) for _ in range(4)] == [True, True, True, False]

    def test_a_refusal_spell_is_reported_once_until_a_request_is_admitted(
        self, monkeypatch, bounds_mod
    ):
        monkeypatch.setattr(bounds_mod, "REQUEST_BURST", 1)
        bounds = bounds_mod.CapabilityBounds()
        assert bounds.take_request(now=0.0)
        assert not bounds.take_request(now=0.0)
        assert bounds.first_refusal()
        assert not bounds.take_request(now=0.0)
        assert not bounds.first_refusal()
        # One refill period on the bucket admits a request, which ends the spell.
        period = 1.0 / bounds_mod.REQUEST_REFILL_PER_SEC
        assert bounds.take_request(now=period)
        assert not bounds.take_request(now=period)
        assert bounds.first_refusal()

    def test_a_clock_that_steps_back_earns_nothing(self, monkeypatch, bounds_mod):
        monkeypatch.setattr(bounds_mod, "REQUEST_BURST", 1)
        bounds = bounds_mod.CapabilityBounds()
        assert bounds.take_request(now=100.0)
        assert not bounds.take_request(now=50.0)

    def test_sockets_are_counted_to_the_limit_and_released(self, monkeypatch, bounds_mod):
        monkeypatch.setattr(bounds_mod, "MAX_OPEN_SOCKETS", 2)
        bounds = bounds_mod.CapabilityBounds()
        assert bounds.open_socket() and bounds.open_socket()
        assert not bounds.open_socket()
        assert bounds.sockets == 2
        bounds.close_socket()
        assert bounds.open_socket()

    def test_releasing_more_than_was_counted_never_goes_negative(self, bounds_mod):
        bounds = bounds_mod.CapabilityBounds()
        bounds.close_socket()
        assert bounds.sockets == 0
