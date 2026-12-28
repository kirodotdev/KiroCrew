"""A gateway the desktop app hosts posts the overnight bell entry the app hands it.

The desktop app runs the overnight update of a gateway it hosts (that gateway
skips its own night), so a restart that came back on the version it left reaches
the next gateway the app starts in ``KIROCREW_OVERNIGHT_NOT_INSTALLED``: the name
``website/electron/runtime/update/overnight.js`` sets, spelled out here so the two
sides cannot drift apart.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import patch

from kiro_crew import update_boot_apply, update_overnight


def test_a_desktop_hosted_gateway_posts_the_version_the_app_hands_on_once(tmp_path, monkeypatch):
    monkeypatch.setattr(update_overnight, "_record_path", lambda: tmp_path / "r.json")
    monkeypatch.setenv(update_boot_apply.DESKTOP_HOSTED_ENV, "1")
    monkeypatch.setenv("KIROCREW_OVERNIGHT_NOT_INSTALLED", "2.0")
    notes: list[tuple] = []
    state = SimpleNamespace(notify=lambda *a, **kw: notes.append((*a, kw)))
    with patch("kiro_crew.__version__", "1.0"):
        assert asyncio.run(update_overnight.settle_last_night(state)) == "2.0"
        assert asyncio.run(update_overnight.settle_last_night(state)) == ""
    assert "KIROCREW_OVERNIGHT_NOT_INSTALLED" not in os.environ
    assert len(notes) == 1
    kind, title, _body, kw = notes[0]
    assert (kind, title) == ("update", "Kiro Crew 2.0 was not installed overnight")
    assert kw["i18n"] == {"id": "overnight_update_not_installed", "params": {"version": "2.0"}}
