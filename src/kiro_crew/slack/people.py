"""The people record: a name and a role for each person the owner shares access with.

``slack.shared_access`` decides who is admitted. This record says who an admitted
person is: a label the owner gave them and one role word. It lives beside the
session marks in the gateway's ``routing`` directory, which every sandbox masks and
the agent's file tools refuse, so only gateway code reads or writes it.

A person is named by a key, ``<channel>:<sender id>`` (:func:`person_key`,
:func:`split_key`), so one record can later hold senders of more than one message
channel. Only ``slack`` is wired. An entry may say it is the same person as another
key (``same_as``); :func:`resolve` follows that one hop, and it is the one look-up of
a name and a role. Nothing here writes ``same_as``.

The record fails to the strict side. A listed person with no entry, an entry with
an unknown role, a link whose target is missing, not live or itself a link, a
missing file and a file that cannot be read all give ``guest``. An entry for someone
who is not on the live list is not in use. A file that exists but cannot be read is
never written over: every write is refused until it reads again, so a passing read
error cannot wipe the stored roles.

The module also owns the read and write of both ``routing`` records of this
feature (:func:`load_record`, :func:`update_record`); ``slack.permission_store``
keeps its lines through them, under the same lock.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.sections_slack import is_slack_user_id
from kiro_crew.slack import shared_access

logger = logging.getLogger(__name__)

#: The people record, under the data home.
PEOPLE_RELPATH = "routing/slack-people.json"

CHANNEL_SLACK = "slack"
#: The channels a key may name: how a sender id of the channel is checked, and how
#: the channel's live list is asked. A key of any other channel names nobody.
_CHANNELS: dict[str, tuple[Callable[[object], bool], Callable[[Any, str], bool]]] = {
    CHANNEL_SLACK: (is_slack_user_id, shared_access.listed),
}

ROLE_MEMBER = "member"
ROLE_GUEST = "guest"
#: The roles a record may hold. The owner is the saved owner id and has no stored role.
ROLES = (ROLE_MEMBER, ROLE_GUEST)

#: The word that stands for every listed person in the permission store. Never a name.
EVERYONE = "everyone"

NAME_MAX = 80

# What a write answers.
OK = "ok"
#: The record exists but cannot be read; nothing was written.
UNREADABLE = "unreadable"
#: What the caller expected to be stored is not what is stored; nothing was written.
STALE = "stale"
#: A key, role, name or line that may not be stored; nothing was written.
INVALID = "invalid"
#: The entry says it is the same person as another key, whose entry holds the name
#: and role; nothing was written. Write to the key :func:`resolve` gave.
LINKED = "linked"
WRITE_FAILED = "write_failed"

#: One lock for both records: a check of what is stored and the write that follows
#: it happen together.
_lock = threading.Lock()
#: Records whose unreadable warning was logged since their last good read.
_warned: set[str] = set()


class Person(NamedTuple):
    """Who a sender is. ``key`` is the entry the name, role and lines come from.

    That is the sender's own key, or the key their entry says they are the same
    person as. ``name`` is ``""`` when the owner gave none.
    """

    key: str
    name: str
    role: str


def person_key(channel: str, sender_id: str) -> str:
    """The key of *sender_id* on *channel*, ``<channel>:<sender id>``.

    ``""`` when the channel is not wired or the id is not one of its sender ids,
    so a key that was built is always one :func:`split_key` reads back.
    """
    checks = _CHANNELS.get(channel) if isinstance(channel, str) else None
    return f"{channel}:{sender_id}" if checks and checks[0](sender_id) else ""


def split_key(key: object) -> tuple[str, str] | None:
    """The ``(channel, sender id)`` of *key*, or ``None`` when it is not a key."""
    if not isinstance(key, str):
        return None
    channel, _, sender_id = key.partition(":")
    return (channel, sender_id) if person_key(channel, sender_id) else None


def text_problem(text: object, limit: int) -> str:
    """Why *text* may not be stored as a name or a line, or ``""`` when it may.

    ``"empty"``, ``"too_long"`` (more than *limit* characters) or ``"unsafe"``: not
    one printable line, an edge space, one of ``<``, ``>``, ``&``, or text the prompt
    scrub would change. The last keeps a stored value the same on a card and in a
    prompt.
    """
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if len(text) > limit:
        return "too_long"
    if text != text.strip() or not text.isprintable() or any(c in "<>&" for c in text):
        return "unsafe"
    # Here, not at the top: context is large, and this record is read on paths
    # that never store a name or a line.
    from kiro_crew.context import _neutralize_fence_markers, _neutralize_structural_markers

    if _neutralize_structural_markers(_neutralize_fence_markers(text)) != text:
        return "unsafe"
    return ""


def name_problem(name: object) -> str:
    """Why *name* may not be stored, or ``""`` when it may.

    The answers of :func:`text_problem` with :data:`NAME_MAX`; a name with no letter
    or digit is ``"empty"``, and the word ``everyone`` is ``"reserved"``.
    """
    problem = text_problem(name, NAME_MAX)
    if problem or not isinstance(name, str):
        return problem or "empty"
    if not any(c.isalnum() for c in name):
        return "empty"
    if " ".join(unicodedata.normalize("NFKC", name).casefold().split()) == EVERYONE:
        return "reserved"
    return ""


def _record_path(relpath: str) -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / relpath


def load_record(relpath: str) -> dict[str, Any] | None:
    """The record at *relpath* as stored: ``{}`` when missing, ``None`` when unreadable.

    Readable means a JSON object of version 1 whose ``people``, if present, is an
    object. Read on every call, so a change or a repair shows at once. The warning
    for an unreadable record is logged once until it reads again.
    """
    try:
        data = json.loads(_record_path(relpath).read_text(encoding="utf-8"))
        if (
            not isinstance(data, dict)
            or data.get("version") != 1
            or not isinstance(data.get("people", {}), dict)
        ):
            raise ValueError("unknown shape")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError, RecursionError) as exc:
        if relpath not in _warned:
            _warned.add(relpath)
            logger.warning(
                "%s under the data home cannot be read (%s): it counts as holding "
                "nothing until it can, and is not written over",
                relpath,
                type(exc).__name__,
            )
        return None
    _warned.discard(relpath)
    return data


def update_record(relpath: str, change: Callable[[dict[str, Any]], str]) -> str:
    """Let *change* edit a copy of the record at *relpath*, and write it if it differs.

    *change* answers :data:`OK` to keep its edit or another answer to drop it; that
    answer is returned. The read, the check inside *change* and the write happen
    under one lock. An unreadable record is not written over.
    """
    with _lock:
        stored = load_record(relpath)
        if stored is None:
            return UNREADABLE
        data = copy.deepcopy(stored)
        answer = change(data)
        if answer != OK or data == stored:
            return answer
        data["version"] = 1
        try:
            path = _record_path(relpath)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(data, indent=1))
        except Exception:
            logger.warning("could not write %s; nothing was changed", relpath, exc_info=True)
            return WRITE_FAILED
        return OK


def _linked(entry: object) -> bool:
    """Whether a stored entry says it is the same person as another key."""
    return isinstance(entry, dict) and "same_as" in entry


def _name_and_role(entry: object) -> tuple[str, str] | None:
    """The name and role a stored entry holds itself, or ``None`` when it holds no role."""
    if not isinstance(entry, dict) or _linked(entry) or entry.get("role") not in ROLES:
        return None
    name = entry.get("name")
    return (name if isinstance(name, str) and not name_problem(name) else "", entry["role"])


def _live(cfg: Any, key: object) -> bool:
    """Whether *key* names a sender on its channel's live list."""
    parts = split_key(key)
    return parts is not None and _CHANNELS[parts[0]][1](cfg, parts[1])


def resolve(cfg: Any, key: str) -> Person | None:
    """Who the sender *key* is now, or ``None`` for anyone who is not on the live list.

    The one look-up of a name and a role, and of the key a person's lines are kept
    under. An entry that holds ``same_as`` is followed one hop: name, role and lines
    come from that key's entry. A target that is no key, is not on its channel's
    live list, has no entry or is itself a link reads as no entry. A listed person
    with no usable entry, and every listed person while the record cannot be read,
    is a nameless guest under their own key. The owner is never listed: callers
    check the owner before they ask.
    """
    if not _live(cfg, key):
        return None
    entries = (load_record(PEOPLE_RELPATH) or {}).get("people", {})
    source, entry = key, entries.get(key)
    if _linked(entry):
        source = entry["same_as"]
        entry = entries.get(source) if _live(cfg, source) else None
    stored = _name_and_role(entry)
    return Person(source, *stored) if stored else Person(key, "", ROLE_GUEST)


def _change_person(key: str, edit: Callable[[object], dict[str, str] | None | str]) -> str:
    """Store what *edit* makes of *key*'s stored entry: an entry, ``None`` to drop it, or an answer."""
    if split_key(key) is None:
        return INVALID

    def change(data: dict[str, Any]) -> str:
        result = edit(data.get("people", {}).get(key))
        if isinstance(result, str):
            return result
        if result is None:
            data.get("people", {}).pop(key, None)
        else:
            data.setdefault("people", {})[key] = result
        return OK

    return update_record(PEOPLE_RELPATH, change)


def set_role(
    key: str, role: str, *, expect: str | None = None, first_name: str | None = None
) -> str:
    """Store *role* in *key*'s own entry; answers :data:`OK` or why nothing was written.

    *expect* is the role the caller showed as stored (``guest`` for no entry): a
    different stored role answers :data:`STALE`. *first_name* is stored only while
    the entry has no name, so it never replaces one the owner set.
    """
    if role not in ROLES or (first_name is not None and name_problem(first_name)):
        return INVALID

    def edit(entry: object) -> dict[str, str] | str:
        if _linked(entry):
            return LINKED
        name, stored_role = _name_and_role(entry) or ("", ROLE_GUEST)
        if expect is not None and stored_role != expect:
            return STALE
        return {"name": name or first_name or "", "role": role}

    return _change_person(key, edit)


def set_name(key: str, name: str) -> str:
    """Store *name* in *key*'s own entry (``""`` clears it), keeping the role."""
    if name != "" and name_problem(name):
        return INVALID

    def edit(entry: object) -> dict[str, str] | str:
        if _linked(entry):
            return LINKED
        return {"name": name, "role": (_name_and_role(entry) or ("", ROLE_GUEST))[1]}

    return _change_person(key, edit)


def add_person(key: str) -> str:
    """Store a fresh nameless guest entry for *key*, replacing any leftover one."""
    return _change_person(key, lambda entry: {"name": "", "role": ROLE_GUEST})


def remove_person(key: str) -> str:
    """Drop *key*'s entry."""
    return _change_person(key, lambda entry: None)
