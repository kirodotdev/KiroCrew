"""The waits a person took off the Smart notification inbox without answering them.

A stored note is deleted when it is dismissed. An approval, a question, an ``[OPTIONS:]``
choice and a chat that waits are not stored notes: they are read from what the gateway
holds live, so taking one off the list needs a record of its own. That record is this
list of wait ids, the ids ``GET /api/notifications/inbox`` gives its items. An id names
one wait (a request, a card, a reply), so the next wait of the same chat is listed again.
A wait that names nothing but its chat adds the chat's last activity (:func:`chat_wait_id`).

It is kept for the whole gateway, as a deleted note is, so the bell, the Notifications page
and every other device list the same items. Dismissing answers nothing: the agent still
waits, and its chat still shows the request.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

_FILENAME = "notification_inbox_dismissed.json"

#: The most waits remembered, and the most one request names. Over it, waits that ended
#: leave first, oldest first; one that still waits is never forgotten to make room.
MAX_IDS = 500
#: The longest wait id: a kind, a slot key and a request id.
MAX_ID_LEN = 512


def chat_wait_id(slot: str, row: Mapping[str, Any]) -> str:
    """The id of a wait that names only its chat: the dashboard's ``dismissIdsFor``."""
    stamp = row.get("last_activity_ts") or row.get("last_turn_ts") or ""
    return f"chat:{slot}@{stamp}"


def valid_ids(raw: Any) -> list[str] | None:
    """*raw* as wait ids, or ``None`` when it is not a list of at most :data:`MAX_IDS`."""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_IDS:
        return None
    if not all(isinstance(i, str) and 0 < len(i) <= MAX_ID_LEN for i in raw):
        return None
    return list(dict.fromkeys(raw))


def _read() -> list[str]:
    """The saved ids. An ``OSError`` other than a missing file is the caller's: what the
    file holds is then unknown, and must not be written over."""
    path = config_dir() / _FILENAME
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return []
    try:
        data = loads_user_json(raw.decode("utf-8"))
    except ValueError:
        logger.warning("%s is damaged; no wait is dismissed", path, exc_info=True)
        return []
    ids = data.get("ids") if isinstance(data, dict) else None
    return [i for i in ids if isinstance(i, str)][-MAX_IDS:] if isinstance(ids, list) else []


class InboxDismissed:
    """The dismissed wait ids, oldest first; owned by ``DashboardState``. The file is read at
    the first use, not at construction, so every method may block: call it off the loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids: list[str] | None = None

    def _load(self) -> list[str]:
        if self._ids is None:
            self._ids = _read()
        return self._ids

    def ids(self) -> list[str]:
        with self._lock:
            try:
                return list(self._load())
            except OSError:
                logger.warning("Failed to read the dismissed waits; trying again", exc_info=True)
                return []

    def needs_room(self, ids: Iterable[str]) -> bool:
        """Whether *ids* fit only once ended waits are forgotten."""
        with self._lock:
            return len({*self._load(), *ids}) > MAX_IDS

    def add(self, ids: Iterable[str], live: Collection[str] = ()) -> list[str]:
        """Remember *ids*, forgetting the oldest waits not in *live* where there is no room,
        and return the ones remembered: with too few ended, the first that fit.

        The file is written before memory changes, so a failed write leaves every wait
        listed."""
        with self._lock:
            new = list(dict.fromkeys(ids))
            merged = list(dict.fromkeys([*self._load(), *new]))
            over = len(merged) - MAX_IDS
            if over > 0:
                kept = {*live, *new}
                gone = set([i for i in merged if i not in kept][:over])
                merged = [i for i in merged if i not in gone][:MAX_IDS]
            atomic_write(config_dir() / _FILENAME, json.dumps({"ids": merged}))
            self._ids = merged
            held = set(merged)
            return [i for i in new if i in held]
