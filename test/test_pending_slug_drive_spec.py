"""On Windows a drive spec such as ``Q:work`` is not a plain name.

It has no separator, so the single-segment guards let it through, yet joining
it onto the pending-skill folder discards that folder and names a directory on
another drive, which ``dismiss_pending_skill`` then deletes. Both guards run
on the gateway's own OS; ``os.name`` is patched so the Windows branch runs on
every CI host. The predicates only read the string, so no path is touched.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew.dashboard.handlers.prompts_paths import _plain_stem_ok
from kiro_crew.skill_runtime.auto_skills import _is_pending_slug_safe

_GUARDS = [_plain_stem_ok, _is_pending_slug_safe]


@pytest.mark.parametrize("guard", _GUARDS)
@pytest.mark.parametrize("name", ["Q:work", "c:", "Z:sub"])
def test_a_drive_spec_is_refused_on_windows(monkeypatch, guard, name):
    monkeypatch.setattr(os, "name", "nt")
    assert guard(name) is False


@pytest.mark.parametrize("guard", _GUARDS)
@pytest.mark.parametrize("name", ["work", "my-skill", "notes_v2"])
def test_a_plain_name_still_passes_on_windows(monkeypatch, guard, name):
    monkeypatch.setattr(os, "name", "nt")
    assert guard(name) is True


@pytest.mark.parametrize("guard", _GUARDS)
def test_a_colon_name_is_unchanged_on_posix(monkeypatch, guard):
    monkeypatch.setattr(os, "name", "posix")
    assert guard("Q:work") is True
