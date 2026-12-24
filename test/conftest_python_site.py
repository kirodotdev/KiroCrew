"""Fixtures that model which Python interpreter runs and whether its user site is on.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own. Plain module, never collected.
"""

from __future__ import annotations

import site

import pytest

from kiro_crew import platform_compat


@pytest.fixture
def nonbundled_python_without_user_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model a non-bundled venv whose user site is already unavailable."""
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    monkeypatch.setattr(platform_compat, "is_bundled_interpreter", lambda: False)


@pytest.fixture
def nonbundled_python_with_user_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model a hosted interpreter whose user site is enabled."""
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(platform_compat, "is_bundled_interpreter", lambda: False)


@pytest.fixture
def bundled_python_with_user_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model the bundled interpreter with an otherwise enabled user site."""
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(platform_compat, "is_bundled_interpreter", lambda: True)
