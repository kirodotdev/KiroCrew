"""A data home laid out as a default install lays it out, for tests that pin message text.

Remedy and error text names a data-home file the way an operator would type it, through
``config.paths.data_home_display``. The suite pins ``KIROCREW_HOME`` to a temp folder, so
a test that pins the default spelling (``~/.kiro/crew/config.json``) requests
``default_data_home`` by name: ``Path.home()`` answers ``tmp_path/home`` and the data home
sits at its default place inside it. The rest of ``tmp_path`` stays outside that home, so
paths a test builds there print in full.
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def default_data_home(monkeypatch, tmp_path) -> Path:
    """``Path.home()`` at ``tmp_path/home`` and ``KIROCREW_HOME`` at ``~/.kiro/crew`` in it."""
    home = tmp_path.resolve() / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    return home
