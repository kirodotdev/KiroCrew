"""The duplex voice provider the owner picked, by name.

Kept in the keystone ``duplex_voice_choice.json``, not in ``config.json``: whoever writes
it decides who hears the microphone. READONLY in every sandbox mode, written only by the
owner's ``PUT .../voice-provider``. It stands until the owner changes it, also while the
edition lacks that provider.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

from kiro_crew.atomic_write import rewrite_in_place
from kiro_crew.config import loader_locations

#: Held across each rewrite, which empties the file first, and across each read.
_write_lock = threading.Lock()


@dataclass(frozen=True)
class Choice:
    """The record: the picked provider and its label then."""

    name: str = ""
    label: str = ""


def read() -> Choice:
    """BLOCKING. The record, never a half of one being written; an empty choice when there is
    none or the text is damaged, so the owner picks again. Raises ``OSError`` when it can not
    be read: what it holds may still stand."""
    path = loader_locations.duplex_voice_choice_path()
    try:
        with _write_lock:
            raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return Choice()
    name, label = (raw.get("provider"), raw.get("label")) if isinstance(raw, dict) else (None, None)
    if not isinstance(name, str) or not name or not isinstance(label, str):
        return Choice()
    return Choice(name, label)


def choose(name: str, label: str = "") -> None:
    """BLOCKING. Record that the owner picked *name*, or no provider for ``""``. Raises
    ``OSError``."""
    with _write_lock:
        _write({"provider": name, "label": label} if name else {})


def _write(document: dict[str, object]) -> None:
    """Rewritten in place: a running sandbox bind-mounts this inode read-only, and a rename
    over it would detach that seal."""
    path = loader_locations.duplex_voice_choice_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {**document, "written_at": time.time()} if document else {}
    rewrite_in_place(path, json.dumps(document) + "\n", restrict_to_owner=True)
