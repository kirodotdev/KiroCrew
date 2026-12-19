"""Fixture for tests that pin the opt-in one-person sharing rule.

``agent.chat_runtime_sharing_isolate_people`` is off by default (every caller shares
one pool). A test module that pins the one-person rule imports
:func:`_people_isolated`, which turns the setting on for each of its tests.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _people_isolated(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.acp.chat_runtime_sharing_fabric.isolates_people", lambda: True
    )
