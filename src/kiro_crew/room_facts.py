"""Which sessions' links ever pointed at a room: one sticky fact per session, append-only.

A room is any conversation that is not the configured owner's verified DM. The
owner-DM exemption (``dashboard.session_control_parts.target_authorization``) never
admits a session that carries the fact, so words from a room can never be what an
admitted chat acts on, whatever its link names now.

The fact lives here, in its own file, ``owner_dm_rooms.log`` in the data home, and
not on the session-map row: pruning a row, unlinking it, deleting a session or
handing its thread to another session never touches this file. Records are only
ever appended (one hex digest of the canonical session key per line), and the
in-memory set is loaded once and never shrinks, so a record removed from the file
while the gateway runs changes nothing until a restart. The file sits beside
``session_map.json`` with the same disposition: code that can write the data home
can edit it, the residual the session map already carries.

Only keys that could ever be exempt are recorded: dashboard-born keys and
channel-born Discord or Telegram 1:1 DM keys. Every other key is refused by the
owner-DM predicate's own parse, so recording it would only grow the file. At
:data:`MAX_RECORDS` the file stops growing and every key reads as having pointed at
a room: the exemption turns off, and no link write is ever refused.

The store does not decide what a room is. The gateway installs a classifier
(:func:`set_classifier`) that answers, for a link and a session key, whether the
link is the owner's verified DM; with none installed, every link is a room.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from collections.abc import Callable
from typing import Any

from kiro_crew.messaging.link import CHAT_TYPE_DIRECT, canonical_key, parse_session_key

logger = logging.getLogger(__name__)

FILENAME = "owner_dm_rooms.log"
#: Records the file may hold. At the cap the exemption turns off (see the module doc).
MAX_RECORDS = 100_000
_EXEMPTABLE_CHANNEL_SURFACES = frozenset({"discord", "telegram"})

_lock = threading.Lock()
_loaded_from: str | None = None
_digests: set[str] = set()
_full = False
_unreadable = False
_classifier: Callable[[str, Any, str], bool] | None = None


def _path() -> str:
    # Beside ``session_map.json``, through the same binding the map reads, so a map
    # pointed at another directory keeps its facts beside it.
    from kiro_crew import session_map

    return os.path.join(str(session_map.config_dir()), FILENAME)


def _digest(session_key: str) -> str:
    return hashlib.sha256(canonical_key(str(session_key or "")).encode("utf-8")).hexdigest()[:32]


def could_be_exempt(session_key: str) -> bool:
    """Whether the owner-DM predicate could ever admit *session_key* (so it is worth recording)."""
    key = canonical_key(str(session_key or ""))
    if not key:
        return False
    parsed = parse_session_key(key)
    if parsed is None:
        return ":" not in key or key.startswith("dashboard:")
    return (
        parsed.surface in _EXEMPTABLE_CHANNEL_SURFACES
        and parsed.chat_type == CHAT_TYPE_DIRECT
        and len(parsed.scope) == 1
    )


def _ensure_loaded() -> None:
    global _loaded_from, _full, _unreadable
    path = _path()
    if _loaded_from == path:
        return
    _digests.clear()
    _full = False
    _unreadable = False
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                value = line.strip()
                if value:
                    _digests.add(value)
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("owner-DM room facts unreadable; the exemption is off", exc_info=True)
        _unreadable = True
    _full = len(_digests) >= MAX_RECORDS
    _loaded_from = path


def record_room(session_key: str) -> None:
    """Record that *session_key*'s link pointed at a room. Durable before it returns.

    Never raises: a failed append turns the exemption off for this process instead, so
    a link write is never refused because the fact could not be stored.
    """
    global _full, _unreadable
    if not could_be_exempt(session_key):
        return
    digest = _digest(session_key)
    with _lock:
        _ensure_loaded()
        if digest in _digests or _full:
            return
        try:
            fd = os.open(_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, (digest + "\n").encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            logger.warning("owner-DM room fact not stored; the exemption is off", exc_info=True)
            _unreadable = True
            return
        _digests.add(digest)
        if len(_digests) >= MAX_RECORDS:
            _full = True


def pointed_at_room(session_key: str) -> bool:
    """Whether *session_key*'s link ever pointed at a room (True when that cannot be told)."""
    with _lock:
        _ensure_loaded()
        if _full or _unreadable:
            return True
        return _digest(session_key) in _digests


def set_classifier(classifier: Callable[[str, Any, str], bool] | None) -> None:
    """Install the gateway's answer to "is this link the owner's verified DM for this key"."""
    global _classifier
    _classifier = classifier


def note_link(session_key: str, link: Any, mark: str = "") -> None:
    """Record a room fact for *session_key* when *link* is not the owner's verified DM.

    The one entry point every link writer calls, for the link it writes and the link
    it replaces or clears. *mark* is the Slack owner-DM mark the row carries (or is
    about to carry) for *link*. ``None`` (no link) records nothing. A classifier that
    is missing or raises answers "room".
    """
    if link is None or not could_be_exempt(session_key):
        return
    classifier = _classifier
    try:
        owner_dm = bool(classifier and classifier(session_key, link, mark))
    except Exception:
        logger.debug("owner-DM room classifier failed; recording a room", exc_info=True)
        owner_dm = False
    if not owner_dm:
        record_room(session_key)


def reset_for_tests() -> None:
    global _loaded_from, _full, _unreadable, _classifier
    with _lock:
        _loaded_from = None
        _digests.clear()
        _full = False
        _unreadable = False
    _classifier = None
