"""The duplex voice provider the owner picked, by name.

Kept in the keystone ``duplex_voice_choice.json``, not in ``config.json``: whoever writes
it decides who hears the microphone. READONLY in every sandbox mode, written only by the
owner's ``PUT .../voice-provider``. It stands until the owner changes it, also while the
edition lacks that provider.

``converse`` beside the name says that the owner also lets that provider's model talk by itself
and start work (``dashboard.live_voice``). ``acts`` beside that says that it may also use the
owner's apps and web pages itself, and gets the text of what is in front of them for it
(``dashboard.live_voice_hands``). Only the literal ``true`` does, and picking the provider again
without it takes it back. A record from before ``acts`` is no yes to it.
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
    """The record: the picked provider, its label then, and whether its model may converse."""

    name: str = ""
    label: str = ""
    converse: bool = False
    acts: bool = False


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
    converse = raw.get("converse") is True
    return Choice(name, label, converse, converse and raw.get("acts") is True)


def choose(name: str, label: str = "", *, converse: bool = False, acts: bool = False) -> None:
    """BLOCKING. Record that the owner picked *name*, or no provider for ``""``, and with
    *converse* that its model may talk by itself, and with *acts* use their apps too. Raises
    ``OSError``."""
    more = {
        key: True for key, chosen in (("converse", converse), ("acts", converse and acts)) if chosen
    }
    record = {"provider": name, "label": label, **more}
    with _write_lock:
        _write(record if name else {})


def _write(document: dict[str, object]) -> None:
    """Rewritten in place: a running sandbox bind-mounts this inode read-only, and a rename
    over it would detach that seal."""
    path = loader_locations.duplex_voice_choice_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {**document, "written_at": time.time()} if document else {}
    rewrite_in_place(path, json.dumps(document) + "\n", restrict_to_owner=True)
