"""The name of the App that opened a chat, for the owner's sidebar (``app_label``).

A chat a local grant opened (``crew_api_app_chats``, any slot whose ``_app`` is
``local-grant:<grant_id>``) shows which App opened it. The name is the grant's
``client_name``: what the App gave when it asked, or the installed App's display name.
It is text the App chose, so the row carries it as a plain string and the sidebar
renders it as text.

The grant record is a file, and a slot list pass may run on the event loop, so a pass
never reads it. A pass reads :data:`_NAMES` only; a grant it has no fresh name for is
read off the loop, and the list is pushed again when the name shown changes. A kept name
is fresh for :data:`_FRESH_FOR` seconds of :data:`_clock`, so a rename or a revocation
shows on the first pass after that. A grant that has ended or was revoked has no name
here, and its row carries none. A read that fails keeps nothing, so a later pass reads it again.

At most :data:`_MAX_NAMES` grants are kept. A name kept by dropping the oldest asks for
no push: only a first name, a rename or a revocation does, so a sidebar showing more
grants than that cannot keep pushing itself.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from typing import Any, Final

from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX

logger = logging.getLogger(__name__)

#: The row field the sidebar reads.
FIELD: Final = "app_label"
#: The most grants whose names are kept; past it the oldest is dropped and read again.
_MAX_NAMES: Final = 512
#: Seconds a kept name is used before a pass reads the grant again.
_FRESH_FOR: Final = 60.0

#: The clock :data:`_FRESH_FOR` is measured on. Tests replace it.
_clock = time.monotonic

_LOCK = threading.Lock()
#: grant id -> (the App's name, ``""`` for a grant that does not work now; when it was read).
_NAMES: dict[str, tuple[str, float]] = {}
#: The grant ids being read now, so a burst of passes reads each one once.
_READING: set[str] = set()


class _Unread(Exception):
    """The grant record could not be read; nothing is known about the grant."""


def _grant_id(app: object) -> str:
    text = app if isinstance(app, str) else ""
    return text[len(LOCAL_GRANT_APP_PREFIX) :] if text.startswith(LOCAL_GRANT_APP_PREFIX) else ""


def _read_name(grant_id: str) -> str:
    """The grant's ``client_name``, ``""`` when the grant does not work now.

    Blocks: it reads the grant record. Raises :class:`_Unread` when it cannot be read.
    """
    from kiro_crew.dashboard import local_authorization as la

    try:
        grant = la.gateway_local_authorization().grant(grant_id)
    except Exception as exc:  # noqa: BLE001 -- a damaged or unreadable record names no App yet
        logger.debug("app chat label: grant record not read", exc_info=True)
        raise _Unread from exc
    name = grant.get("client_name") if isinstance(grant, dict) else ""
    return name.strip()[: la.CLIENT_NAME_MAX] if isinstance(name, str) else ""


def _keep(grant_id: str, name: str) -> bool:
    """Keep *name* for *grant_id*; whether the sidebar should be pushed for it."""
    before = _NAMES.pop(grant_id, None)
    _NAMES[grant_id] = (name, _clock())
    dropped = False
    while len(_NAMES) > _MAX_NAMES:
        _NAMES.pop(next(iter(_NAMES)))
        dropped = True
    shown = before[0] if before is not None else ""
    return name != shown and not dropped


def _fill(state: Any, grant_id: str) -> None:
    try:
        name = _read_name(grant_id)
    except _Unread:
        with _LOCK:
            _READING.discard(grant_id)
        return
    with _LOCK:
        push = _keep(grant_id, name)
        _READING.discard(grant_id)
    if push:
        state.push_slots_update()


def _ask(state: Any, grant_id: str) -> None:
    """Read *grant_id*'s name off the loop, once, on the loop that serves the list."""
    loop = getattr(state, "serving_loop", None)
    if loop is None or loop.is_closed():
        return
    with _LOCK:
        if grant_id in _READING:
            return
        _READING.add(grant_id)
    try:
        loop.call_soon_threadsafe(loop.run_in_executor, None, _fill, state, grant_id)
    except RuntimeError:
        with _LOCK:
            _READING.discard(grant_id)


def stamp(state: Any, rows: Iterable[dict]) -> None:
    """Put :data:`FIELD` on each row of a chat a local grant opened, where the name is known."""
    for row in rows:
        grant_id = _grant_id(row.get("app"))
        if not grant_id:
            continue
        with _LOCK:
            kept = _NAMES.get(grant_id)
        if kept is None or _clock() - kept[1] >= _FRESH_FOR:
            _ask(state, grant_id)
        if kept is not None and kept[0]:
            row[FIELD] = kept[0]


def stamped(state: Any, rows: list[dict]) -> list[dict]:
    """*rows*, after :func:`stamp`: for a list built as a person's view of the bare one."""
    stamp(state, rows)
    return rows


def forget_all() -> None:
    """Drop every kept name and every read in flight. For tests."""
    with _LOCK:
        _NAMES.clear()
        _READING.clear()
