"""An isolated conductor mode pause file (``kiro_crew.crew_pause``) for one test.

Every module-level copy the pause module keeps is reset through *mp*, so the
test's records never reach another test and the undo restores them.
"""

from __future__ import annotations

import weakref
from pathlib import Path

import pytest

from kiro_crew import crew_pause


def isolate_pause_store(mp: pytest.MonkeyPatch, path: Path) -> Path:
    """Point the pause file at *path* and start from no record. Returns *path*."""
    mp.setattr(crew_pause, "_path", lambda: path)
    mp.setattr(crew_pause, "_loaded_from", None)
    mp.setattr(crew_pause, "_records", {})
    mp.setattr(crew_pause, "_stored", {})
    mp.setattr(crew_pause, "_memory_only", {})
    mp.setattr(crew_pause, "_continuing", set())
    mp.setattr(crew_pause, "_resuming_roots", set())
    mp.setattr(crew_pause, "_resuming", {})
    mp.setattr(crew_pause, "_cards_wait", frozenset())
    mp.setattr(crew_pause, "_unsaved", False)
    mp.setattr(crew_pause, "_seen", None)
    mp.setattr(crew_pause, "_stops", weakref.WeakValueDictionary(), raising=False)
    return path


def forget_and_reload() -> None:
    """What a gateway restart does: memory dropped, the file read back by the preload."""
    crew_pause._records = {}
    crew_pause._stored = {}
    crew_pause._memory_only = {}
    crew_pause._resuming = {}
    crew_pause._stops = weakref.WeakValueDictionary()
    crew_pause._loaded_from = None
    crew_pause.load()
