"""``build_channel.baked_build_channel``: the lane a packaged build was stamped for.

The Docker image reads it at build time (``docker/Dockerfile``), so a stamp it does
not know must read as no lane rather than pass through.
"""

from __future__ import annotations

import pytest

from kiro_crew import build_channel


@pytest.mark.parametrize("stamp", sorted(build_channel.KNOWN_BUILD_CHANNELS))
def test_a_known_stamp_is_the_lane(monkeypatch, stamp):
    monkeypatch.setattr(build_channel, "_BAKED_BUILD_CHANNEL", stamp)
    assert build_channel.baked_build_channel() == stamp


@pytest.mark.parametrize("stamp", ["", "beta", "Nightly", None, 7])
def test_anything_else_reads_as_no_lane(monkeypatch, stamp):
    monkeypatch.setattr(build_channel, "_BAKED_BUILD_CHANNEL", stamp)
    assert build_channel.baked_build_channel() == ""


def test_the_known_lanes_match_the_stamp_script():
    """``scripts/stamp-distribution.sh`` refuses any other value, so the two agree."""
    assert build_channel.KNOWN_BUILD_CHANNELS == frozenset({"stable", "insider", "nightly"})
