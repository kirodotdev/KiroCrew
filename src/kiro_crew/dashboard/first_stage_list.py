"""The session list a staged start answers with before the rest of the gateway is loaded.

``GET /api/chat/short-list`` as :mod:`kiro_crew.dashboard.short_list` answers it at the same
moment of a start, from the files alone: the rows the last gateway saved, in the person's own
order and with what they last read (:func:`read`). It speaks only when those rows stand as
they are. Neither the transcripts' directory nor the one of their turn state has moved since
they were saved, they were redacted under this build's rules, and every name in the open-tab registry is one no reader folds into
another. In every other case the rows come from the transcripts, a moment later
(``first_stage_chat.list_from_transcripts``), and go into the same answer (:func:`answer`).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final, NamedTuple

from kiro_crew.config import data_home
from kiro_crew.dashboard import display_battery  # noqa: F401 -- ``loaded_rules_marker`` reads it
from kiro_crew.dashboard import pinned_session_order as pso
from kiro_crew.dashboard import short_list_boot
from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard import slot_read_state
from kiro_crew.dashboard.folder_repository import FOLDERS_FILE, FolderRepository
from kiro_crew.dashboard.owed_tabs import RESTORE_SLOT_BUDGET
from kiro_crew.history_index import loaded_rules_marker

logger = logging.getLogger(__name__)

#: ``slot_persistence.restore_inputs.OPEN_SLOTS_FILE`` and the generation kept beside it,
#: spelled here so the list does not load the restore. ``test_first_stage_list`` pins both.
_OPEN_SLOTS_FILE: Final = "open_slots.json"
_OPEN_SLOTS_PREV_FILE: Final = "open_slots.json.prev"

_KEY_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.")
_KEY_MAX_CHARS: Final = 200


class FirstList(NamedTuple):
    """The answer's body, whether it has a session to show, and whether it has each one."""

    body: bytes
    has_rows: bool
    whole: bool = True


def read() -> FirstList | None:
    """The list, or ``None`` when it takes a look at the transcripts. BLOCKING, a few small
    files; never raises."""
    try:
        return _read(data_home())
    except Exception:
        logger.warning("Could not read the saved session list ahead of the start", exc_info=True)
        return None


def _read(home: Path) -> FirstList | None:
    owed = _open_tabs(home)
    if owed is None:
        return None
    sessions = home / "sessions"
    left = short_list_boot.LastRows({}, True)
    if owed:
        saved = store.read(store.path_in(sessions), loaded_rules_marker())
        found = short_list_boot.unmoved(
            sessions,
            saved,
            owed,
            shared=short_list_boot.shared_crew_on(),
            budget=RESTORE_SLOT_BUDGET,
        )
        if found is None:
            return None
        left = found
    return answer(home, left)


def answer(home: Path, left: short_list_boot.LastRows) -> FirstList:
    """The answer with the rows *left*. BLOCKING, a few small files."""
    pins = {name: at for at, name in enumerate(_order(pso.store_path(home)))}
    manual = {name: at for at, name in enumerate(_order(pso.manual_store_path(home)))}
    epoch, reads = _reads(home)
    rows = [
        {
            "key": name,
            **row,
            **store.order_and_reads(
                pin_rank=pins.get(name) if row.get("pinned") else None,
                manual_rank=manual.get(name),
                read_epoch=epoch,
                last_read_ts=reads.get(name),
            ),
            "restoring": True,
        }
        for name, row in left.rows.items()
    ]
    said = {
        "v": store.VERSION,
        "folders": FolderRepository(lambda: logger).load(home / FOLDERS_FILE, []),
        "foldersGeneration": 0,
        "partial": not left.whole,
        "more": left.cut,
        "rows": rows,
    }
    body = json.dumps(said, separators=(",", ":")).encode()
    return FirstList(body, bool(rows), left.whole)


def _open_tabs(home: Path) -> frozenset[str] | None:
    """The open tabs the restore will owe, or ``None`` when reading them takes more than the
    file as this build writes it."""
    path = home / _OPEN_SLOTS_FILE
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # A home that never had a tab. Without the file but with the one before it, the
        # restore takes the older one.
        return None if (home / _OPEN_SLOTS_PREV_FILE).exists() else frozenset()
    except (OSError, ValueError):
        return None
    keys = said.get("keys") if isinstance(said, dict) else None
    if not isinstance(keys, list) or not all(_as_written(key) for key in keys):
        return None
    return frozenset(keys)


def _as_written(key: object) -> bool:
    """Whether *key* is a slot key as the gateway writes one, so no reader changes it
    (``state._normalize_slot_key``)."""
    return (
        isinstance(key, str)
        and 0 < len(key) <= _KEY_MAX_CHARS
        and _KEY_CHARS.issuperset(key)
        and not key.startswith("dashboard_")
    )


def _order(path: Path) -> list[str]:
    try:
        return pso.load_stored(path)[0]
    except OSError:
        logger.warning("could not read %s", path.name, exc_info=True)
        return []


def _reads(home: Path) -> tuple[str | None, dict[str, str]]:
    """When the person last read each session; nothing before an epoch was written."""
    try:
        epoch, reads = slot_read_state.load_stored(slot_read_state.store_path(home))
    except OSError:
        logger.warning("could not read %s", slot_read_state.READ_STATE_FILE, exc_info=True)
        return None, {}
    return epoch, reads if epoch is not None else {}
