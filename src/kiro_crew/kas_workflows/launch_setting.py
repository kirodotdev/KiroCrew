"""A dashboard chat's "Use workflows" choice: Kiro Agent's ``workflowLaunch`` option.

Kiro Agent offers every top-level session it starts with workflows on
(``_meta.kiro.settings.workflows.enabled``) a ``workflowLaunch`` select that says how
readily the model hands work to a workflow run: ``when-asked`` (the value a new
session starts on), ``large-tasks`` or ``delegate-all``. The agent applies a change
from the session's next prompt and saves it with the session, so a ``session/load``
brings it back. A session saved before the option existed is offered none.

The dashboard reads the option as the chat's live session reports it, from the
``configOptions`` the session keeps: the ``session/new`` and ``session/load``
answers, the ``session/set_config_option`` answer and the agent's
``config_option_update`` notifications, each for that session only. A chat with no
session yet reads the value its first session will be set to, and one whose saved session
is not loaded reads no value where that cannot be told (:func:`capability`).

Only the person's own pick is remembered, twice, by the dashboard's write route
alone. The chat's own pick is a setting of its chat slot, saved and restored with it as
its model is (``_ChatSlot.workflow_launch``); a session start reads it through
:func:`install_own_picks`. The value every new chat starts on is the last pick made in
any chat (:func:`remember_pick`), in ``pinned-order/workflow_launch_pick.json``, the
gateway-only directory where the dashboard keeps the person's own choices, which the
sandbox masks so an agent cannot rewrite it. A value the agent reports, or restores on a
load, is never written to either.

:func:`apply_pick` runs inside every session start of a dashboard chat with workflows
on, before the session is handed to the turn, so the first prompt waits for it. It sets
the chat's own pick when the session offers that value and runs another one. A new
session of a chat with no pick of its own is set to the remembered one instead; a
restored one keeps the value it was saved with. ``chat_switch`` runs it on a running
session too, since one the switch turned workflows on in offers the option only from then on.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

#: The option's id, and the ``configId`` a write names when the option carries it.
CONFIG_ID = "workflowLaunch"

#: The value a new session starts on when nobody picked one.
DEFAULT_VALUE = "when-asked"

#: The values the agent offers, in its order. A chat with no session yet offers these,
#: since only a live session can list its own.
KNOWN_VALUES = ("when-asked", "large-tasks", "delegate-all")

#: The remembered pick's file, in the person-only ``pinned-order`` directory.
PICK_FILE = "workflow_launch_pick.json"

#: The longest value id a pick may be; the agent's are 12 characters at most.
MAX_VALUE_CHARS = 64

#: The most values one option is read with, and the longest name kept for one.
MAX_OPTIONS = 32
MAX_NAME_CHARS = 200

#: Byte ceiling for the pick file: one short value in a one-key object.
_MAX_PICK_FILE_BYTES = 512

_VALUE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

#: Reads a chat's own pick by its session key, ``""`` for none (:func:`install_own_picks`).
_OWN_PICKS: Callable[[str], str] | None = None

#: Hands each pick its place in the order the picks arrived (:func:`accept_pick`).
_PICK_ORDER = itertools.count(1)

#: The place of the pick the file holds, 0 for one an earlier gateway saved.
_REMEMBERED_ORDER = 0

#: Held by :func:`remember_pick` across the file write and :data:`_REMEMBERED_ORDER`.
_PICK_LOCK = LoopBoundLock()


def valid_value(value: object) -> TypeGuard[str]:
    """Whether *value* has the shape of a value id: short, letters, digits, ``.``, ``_``, ``-``."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_VALUE_CHARS
        and _VALUE_RE.fullmatch(value) is not None
    )


@dataclass(frozen=True)
class LaunchOption:
    """The ``workflowLaunch`` option as one session reports it.

    ``config_id`` is the option's own id, which a write names; ``value`` is its
    ``currentValue`` (``""`` when it gives none); ``choices`` holds each offered value
    with the agent's name for it.
    """

    config_id: str
    value: str
    choices: tuple[tuple[str, str], ...]

    def values(self) -> tuple[str, ...]:
        """The offered value ids, in the agent's order."""
        return tuple(value for value, _name in self.choices)

    def answer(self) -> dict[str, Any]:
        """The dashboard's ``workflow_launch`` field for this option."""
        return {
            "value": self.value,
            "options": [{"value": value, "name": name} for value, name in self.choices],
        }


def offered_option(config_options: object) -> LaunchOption | None:
    """The ``workflowLaunch`` select in *config_options*, or None when the session offers none.

    Matched by id, or by a ``category`` of that name as another Kiro client also
    matches it. A value that is not a value id is skipped, and a name is cut to
    :data:`MAX_NAME_CHARS`.
    """
    if not isinstance(config_options, list):
        return None
    for opt in config_options:
        if not isinstance(opt, dict):
            continue
        if opt.get("id") != CONFIG_ID and opt.get("category") != CONFIG_ID:
            continue
        config_id = opt.get("id")
        if not isinstance(config_id, str) or not config_id:
            continue
        entries = opt.get("options")
        choices: list[tuple[str, str]] = []
        for entry in entries if isinstance(entries, list) else []:
            if len(choices) >= MAX_OPTIONS:
                break
            value = entry.get("value") if isinstance(entry, dict) else None
            if not valid_value(value):
                continue
            name = entry.get("name")
            choices.append((value, name[:MAX_NAME_CHARS] if isinstance(name, str) else ""))
        current = opt.get("currentValue")
        return LaunchOption(config_id, current if valid_value(current) else "", tuple(choices))
    return None


def live_session(provider: object) -> Any | None:
    """The live Kiro Agent session behind a chat's provider, or None before it has one.

    The session client answers ``acp_config_options`` and ``set_config_option``.
    None for a provider on another harness and for one not started yet.
    """
    from kiro_crew.kas_workflows.router_base import session_binding

    if provider is None or session_binding(provider) is None:
        return None
    return getattr(provider, "client", None)


def install_own_picks(reader: Callable[[str], str] | None) -> None:
    """Install how a session start reads its chat's own pick (the dashboard's chat slots)."""
    global _OWN_PICKS
    _OWN_PICKS = reader


def _pick_path() -> Path:
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.pinned_session_order import PINNED_ORDER_DIR

    return data_home() / PINNED_ORDER_DIR / PICK_FILE


def load_remembered() -> str | None:
    """The remembered pick on disk, or None when there is none or the file is unusable.

    Blocking: run it off the event loop. The read follows no link and reads at most
    a few hundred bytes (``pinned_session_order.read_store_file``).
    """
    from kiro_crew.dashboard.pinned_session_order import read_store_file

    path = _pick_path()
    try:
        data = read_store_file(path, _MAX_PICK_FILE_BYTES)
    except FileNotFoundError:
        return None
    except OSError:
        logger.warning("%s could not be read; new chats start on the default", PICK_FILE)
        return None
    if data is None:
        return None
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        logger.warning("%s has malformed content; ignoring it", PICK_FILE)
        return None
    value = raw.get("value") if isinstance(raw, dict) else None
    return value if valid_value(value) else None


def _save_remembered(value: str) -> None:
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.owner_only_files import mkdirs_owner_only

    path = _pick_path()
    mkdirs_owner_only(path.parent)
    atomic_write(path, json.dumps({"value": value}), fsync=True, restrict_to_owner=True)


def accept_pick() -> int:
    """The place of a pick that just arrived, for :func:`remember_pick`."""
    return next(_PICK_ORDER)


async def remember_pick(value: str, order: int) -> None:
    """Keep the person's pick *value* as the value every new chat starts on.

    The write route's alone. *order* is the pick's :func:`accept_pick`: one that arrived
    before the pick the file holds writes nothing, however long its own session took. A
    failed write raises the ``OSError`` and leaves the file as it was.
    """
    global _REMEMBERED_ORDER
    async with _PICK_LOCK:
        if order < _REMEMBERED_ORDER:
            return
        await asyncio.to_thread(_save_remembered, value)
        _REMEMBERED_ORDER = order


def resumes_saved_session(sessions: Any, session_key: str) -> bool:
    """Whether the next session of *session_key*'s chat brings back a saved one.

    In memory, so it can say yes for a saved session whose files are gone.
    """
    saved = sessions._session_map
    key = sessions._fold_key(session_key)
    return bool(saved.may_resume(key)) or saved.get_native_fork(key) is not None


async def capability(
    provider: object, session_key: str, backend: str, *, own_pick: str, sessions: Any
) -> dict[str, Any] | None:
    """The chat's ``workflow_launch`` field, or None when the chat offers no such option.

    *provider* is the chat's registered provider (None when it has none), *backend*
    the harness it runs on or would start on, *own_pick* the chat's own pick (its
    slot's ``workflow_launch``, ``""`` for none) and *sessions* the session manager, which
    tells whether its next session is a saved one (:func:`resumes_saved_session`). A live Kiro Agent session
    answers with its own option, and with None when it offers none. A dashboard chat
    with no session running answers the value its next session will be set to (*own_pick*,
    else the remembered one, else :data:`DEFAULT_VALUE`) over the known values,
    while Kiro Workflows is on for new chats; the agent's names for them are known
    only to a live session, so those entries carry no ``name``. A saved session keeps the
    value it was saved with, not the remembered one, so with no own pick its value is
    ``""``, unknown until it is loaded, once anyone has picked at all.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS
    from kiro_crew.kas_workflows.chat import chat_workflows_enabled, is_chat_session_key

    if backend not in ACP_BACKENDS_NATIVE_WORKFLOWS:
        return None
    session = live_session(provider)
    if session is not None:
        option = offered_option(getattr(session, "acp_config_options", None))
        return None if option is None else option.answer()
    if not is_chat_session_key(session_key):
        return None
    if not await asyncio.to_thread(chat_workflows_enabled):
        return None
    value = own_pick
    if not value:
        remembered = await asyncio.to_thread(load_remembered)
        value = remembered or DEFAULT_VALUE
        if remembered and resumes_saved_session(sessions, session_key):
            value = ""
    values = KNOWN_VALUES if not value or value in KNOWN_VALUES else (*KNOWN_VALUES, value)
    return {"value": value, "options": [{"value": v} for v in values]}


async def write_live(session: Any, value: str) -> LaunchOption | None:
    """Set *session*'s option to *value*; answers the option as the agent's reply reads back.

    The reply's ``configOptions`` replace the session's own, so the read-back is the
    agent's. Raises whatever the write raised; the session then keeps its value.
    """
    option = offered_option(session.acp_config_options)
    if option is None:
        return None
    await session.set_config_option(option.config_id, value)
    return offered_option(session.acp_config_options)


async def apply_pick(session: Any, session_key: str, *, restored: bool = False) -> None:
    """Set a session of *session_key*'s chat to the person's pick, before its first prompt.

    *session* is the session handle the start just built (``config_options``,
    ``set_config_option``), or a running session's client (``acp_config_options``).
    *restored*: a ``session/load`` brought it back with the
    value it was saved with, which only the chat's own pick replaces, since the person
    may have changed it while no session ran. Nothing is sent when the session offers no
    option, when nobody picked, when the pick is the session's value already, or when
    the session does not offer that value. A refused write is logged and the session
    keeps the agent's value, which the dashboard then reads; it never fails the start.
    """
    option = offered_option(getattr(session, "config_options", None)) or offered_option(
        getattr(session, "acp_config_options", None)
    )
    if option is None:
        return
    pick = _OWN_PICKS(session_key) if _OWN_PICKS is not None else ""
    if not pick and not restored:
        remembered = await asyncio.to_thread(load_remembered)
        pick = remembered or ""
    if not pick or pick == option.value or pick not in option.values():
        return
    try:
        await session.set_config_option(option.config_id, pick)
    except Exception as exc:  # noqa: BLE001 -- the chat starts on the agent's value
        logger.warning(
            "Kiro Agent did not take the chat's workflow use pick %s: %s",
            pick,
            type(exc).__name__,
        )


__all__ = [
    "CONFIG_ID",
    "DEFAULT_VALUE",
    "KNOWN_VALUES",
    "LaunchOption",
    "PICK_FILE",
    "accept_pick",
    "apply_pick",
    "capability",
    "install_own_picks",
    "live_session",
    "load_remembered",
    "offered_option",
    "remember_pick",
    "valid_value",
    "write_live",
]
