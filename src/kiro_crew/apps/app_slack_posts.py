"""The Slack messages the gateway posted for an app, so the app edits and threads only those.

The gateway's Slack bot posts for every session, and Slack lets that one bot edit every
message it ever posted, so a message timestamp an app supplies proves only the FORM of a
message, not that the app wrote it. Taking one on its word would let an app rewrite a
person's chat reply in a channel it may post in, or reply into another conversation's
thread. The owner's ruling (D7, option A): an app posts and edits only in a configured
channel, its own messages only.

So the record is the gateway's. When ``ctx.slack.post`` lands a message, the gateway
writes its channel and timestamp here (:func:`record`) before ``post`` returns;
``ctx.slack.update`` and a post into a thread read it back (:func:`is_own`), and nothing
else does.

The records live in ``member-records/app-slack-posts/<app>.json``, the directory the OS
sandbox masks in every mode and the agent file tools refuse
(:mod:`kiro_crew.member_records`), so neither an app's sandboxed code nor its agent can
write one. A file holds at most :data:`MAX_POSTS` messages, the newest kept, and one older
than :data:`MAX_AGE_SECS` is dropped at the next write; an uninstall drops the file
(:func:`forget_app`), and each message names the install it was posted under (the install
record's ``installedAt``), so one an uninstall's cleanup missed is no later app's. Reading
fails closed: a file that cannot be read or parsed raises, and the caller refuses. Nothing
here names an app.

The threads an app linked to a chat slot of its own (``ctx.slack.link_thread``) are recorded
here too, in ``<app>.links.json`` beside the posts (:func:`record_link`), and this record is
the only place that says a Slack binding is an app's. The session map holds the binding's
routing fields (``session_map.json``, which sandboxed code can rewrite), and nothing there
says who made it, so a field stripped from that file or forged into it changes nothing:
the gateway asks :func:`link_owner` by the thread's timestamp alone, whichever session the
map says holds it. A link record is written and synced before the binding is, kept for as
long as a binding into its thread could stand (no age, no uninstall drops it: an uninstall
that did would turn the removed app's links into a person's; a link that failed after its
binding reached the map's writer keeps it too), and at most :data:`MAX_LINKS` threads per
app; an unreadable links file is never replaced, since what it held decides governance.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from kiro_crew import member_records
from kiro_crew.apps import protected_app_state
from kiro_crew.apps.execution import APP_NAME_RE, INSTALLED_AT_MAX_CHARS
from kiro_crew.apps.slack_sdk import CHANNEL_RE, TS_RE
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

#: The ``member-records`` kind; listed in ``member_records.RECORD_KINDS``.
KIND = "app-slack-posts"
#: The most messages one app's file keeps.
MAX_POSTS = 4096
#: How long a message stays the app's to edit or thread after it was posted.
MAX_AGE_SECS = 90 * 24 * 3600.0
#: Largest file read; :data:`MAX_POSTS` entries fit well under it.
_FILE_MAX_BYTES = 2 * 1024 * 1024

#: The most threads one app's links file names. A link is kept for as long as its binding
#: could stand, so past this an app links no new thread (:class:`LinkLimitReached`).
MAX_LINKS = 4096
#: The suffix of an app's links file, ``<app>.links.json``. An app name holds no ``.``, so
#: it never names a posts file (``<app>.json``) or a lock.
LINKS_SUFFIX = ".links.json"

#: The one clock entries are stamped and aged by.
_now = time.time


class LinkLimitReached(RuntimeError):
    """:func:`record_link` refused: the app's links already name :data:`MAX_LINKS` threads."""


def _path(app: str) -> Path:
    return protected_app_state._record_path(KIND, app, ".json")


def _lock(app: str) -> contextlib.AbstractContextManager[None]:
    return protected_app_state._exclusive_lock(protected_app_state._record_path(KIND, app, ".lock"))


def _installed_at(app: str) -> str:
    """The ``installedAt`` of *app*'s install record, ``""`` when it has none. Blocking.

    Raises ``ValueError`` for a value no install record writes (not a string, or longer
    than ``execution.INSTALLED_AT_MAX_CHARS``), since the record is app-writable.
    """
    from kiro_crew.apps.manager import _read_installed

    meta = _read_installed(app)
    value = getattr(meta, "installedAt", "") if meta is not None else ""
    value = value or ""
    if not isinstance(value, str) or len(value) > INSTALLED_AT_MAX_CHARS:
        raise ValueError("the install record's installedAt is not one an install writes")
    return value


def _key(channel: str, ts: str) -> str:
    return f"{channel}:{ts}"


def _read(path: Path) -> dict[str, Any]:
    """The file's ``posts`` map; ``{}`` when absent. Raises ``ValueError`` when corrupt."""
    try:
        raw = read_bytes_with_retry(path, max_bytes=_FILE_MAX_BYTES)
    except FileNotFoundError:
        return {}
    data = json.loads(raw.decode("utf-8"))
    posts = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(posts, dict):
        raise ValueError(f"{path.name} holds no post map")
    return posts


def _live(entry: Any, now: float, installed_at: str) -> bool:
    if not isinstance(entry, dict):
        return False
    at, install = entry.get("at"), entry.get("installedAt")
    return (
        isinstance(at, (int, float))
        and not isinstance(at, bool)
        and now - float(at) < MAX_AGE_SECS
        and install == installed_at
    )


def record(app: str, channel: str, ts: str) -> None:
    """Record *ts* in *channel* as one of *app*'s own messages. Blocking.

    Raises ``ValueError`` for a malformed channel or timestamp or an install record no
    install writes, ``OSError`` when the file cannot be written. A file that cannot be
    parsed is replaced, since what it held is unreadable either way; expired entries,
    another install's, and the oldest past :data:`MAX_POSTS` are dropped.
    """
    if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
        raise ValueError("not a Slack channel id")
    if not isinstance(ts, str) or not TS_RE.fullmatch(ts):
        raise ValueError("not a Slack message timestamp")
    installed_at = _installed_at(app)
    now = _now()
    path = _path(app)
    with _lock(app):
        try:
            posts = _read(path)
        except (ValueError, UnicodeDecodeError):
            logger.warning("app %s: unreadable Slack post records replaced", app)
            posts = {}
        kept = {
            key: entry
            for key, entry in posts.items()
            if isinstance(key, str) and _live(entry, now, installed_at)
        }
        kept[_key(channel, ts)] = {"at": now, "installedAt": installed_at}
        if len(kept) > MAX_POSTS:
            kept = dict(sorted(kept.items(), key=lambda item: item[1]["at"])[-MAX_POSTS:])
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"posts": kept}, sort_keys=True) + "\n")


def is_own(app: str, channel: str, ts: str) -> bool:
    """Whether *app* posted *ts* in *channel* through the seam, under this install. Blocking.

    ``False`` for a malformed channel or timestamp, an unrecorded or expired message, and
    one of an earlier install. Raises ``OSError``, ``ValueError`` or
    ``UnicodeDecodeError`` when the file or the install record cannot be read, so the
    caller refuses rather than guessing.
    """
    if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
        return False
    if not isinstance(ts, str) or not TS_RE.fullmatch(ts):
        return False
    entry = _read(_path(app)).get(_key(channel, ts))
    if entry is None:
        return False
    return _live(entry, _now(), _installed_at(app))


def forget_app(app: str) -> None:
    """Drop every post record of *app*. Holds the write lock, so no write lands after it.

    Its links file stays (see the module docstring): a binding into a thread the app linked
    is still governed as the app's, which a removed app's refused grant then withholds.
    """
    with _lock(app):
        _path(app).unlink(missing_ok=True)


# ── the threads an app linked (``ctx.slack.link_thread``) ──


def _links_path(app: str) -> Path:
    return protected_app_state._record_path(KIND, app, LINKS_SUFFIX)


def _read_links(path: Path) -> dict[str, Any]:
    """The file's ``links`` map; ``{}`` when absent. Raises ``ValueError`` when corrupt."""
    try:
        raw = read_bytes_with_retry(path, max_bytes=_FILE_MAX_BYTES)
    except FileNotFoundError:
        return {}
    data = json.loads(raw.decode("utf-8"))
    links = data.get("links") if isinstance(data, dict) else None
    if not isinstance(links, dict):
        raise ValueError(f"{path.name} holds no link map")
    return links


def record_link(app: str, channel: str, ts: str) -> bool:
    """Record that *app* linked its own thread *ts* in *channel*; whether this call made it. Blocking.

    Written under *app*'s lock before the binding itself, and synced to disk with its
    directory before this returns, so no binding of the app's stands without it, a power
    loss included. ``False``, writing nothing, when the thread is on record for this install
    already. Raises ``ValueError`` for a malformed channel or timestamp or an install record
    no install writes, :class:`LinkLimitReached` when the file names :data:`MAX_LINKS` other
    threads, and what reading or writing the file raised. A file that cannot be parsed is
    never replaced: what it held decides whose governance a binding answers to.
    """
    if not isinstance(channel, str) or not CHANNEL_RE.fullmatch(channel):
        raise ValueError("not a Slack channel id")
    if not isinstance(ts, str) or not TS_RE.fullmatch(ts):
        raise ValueError("not a Slack message timestamp")
    installed_at = _installed_at(app)
    path = _links_path(app)
    key = _key(channel, ts)
    with _lock(app):
        links = _read_links(path)
        entry = links.get(key)
        if isinstance(entry, dict) and entry.get("installedAt") == installed_at:
            return False
        if key not in links and len(links) >= MAX_LINKS:
            raise LinkLimitReached(f"app {app} has linked {MAX_LINKS} Slack threads")
        links[key] = {"at": _now(), "installedAt": installed_at}
        mkdirs_owner_only(path.parent)
        atomic_write(path, json.dumps({"links": links}, sort_keys=True) + "\n", fsync=True)
        fsync_dir(path.parent)
    return True


def forget_link(app: str, channel: str, ts: str) -> None:
    """Drop *app*'s record of thread *ts* in *channel*. Blocking.

    Only for the call whose :func:`record_link` made the record and whose binding no write
    ever carried (the session map refused to stage it). Raises what reading or writing the
    file raised, which leaves the record, the stricter state, in place.
    """
    path = _links_path(app)
    with _lock(app):
        links = _read_links(path)
        if links.pop(_key(channel, ts), None) is None:
            return
        atomic_write(path, json.dumps({"links": links}, sort_keys=True) + "\n")


def link_owner(ts: str) -> tuple[str, bool] | None:
    """The app that linked Slack thread *ts*, and whether under its current install. Blocking.

    ``None`` when no app's links file names the thread, which makes its binding a person's.
    Matched on the timestamp alone, in any channel, and never on anything the session map
    holds, so neither a field stripped from ``session_map.json`` nor one forged into it, nor
    a binding moved to another session or channel there, changes the answer. Reads every
    app's links file, a kind with no older layout, so no move is run first. Raises
    ``OSError``, ``ValueError`` or ``UnicodeDecodeError`` when the directory, a links file
    or the app's install record cannot be read, when a file that names *ts* is not named
    after an app, or when two apps name it: the caller then withholds rather than guess.
    """
    if not isinstance(ts, str) or not TS_RE.fullmatch(ts):
        return None
    directory = member_records.records_root() / KIND
    try:
        names = sorted(entry.name for entry in os.scandir(directory))
    except FileNotFoundError:
        return None
    owners: dict[str, list[Any]] = {}
    for name in names:
        if name.startswith(".") or not name.endswith(LINKS_SUFFIX):
            continue
        links = _read_links(directory / name)
        named = [entry for key, entry in links.items() if str(key).rpartition(":")[2] == ts]
        if named:
            owners.setdefault(name[: -len(LINKS_SUFFIX)], []).extend(named)
    if not owners:
        return None
    if len(owners) > 1:
        raise ValueError(f"more than one app's links name Slack thread {ts}")
    ((app, entries),) = owners.items()
    if not APP_NAME_RE.fullmatch(app):
        raise ValueError(f"a links file not named after an app names Slack thread {ts}")
    installed_at = _installed_at(app)
    current = any(
        isinstance(entry, dict) and entry.get("installedAt") == installed_at for entry in entries
    )
    return app, current


__all__ = [
    "KIND",
    "LINKS_SUFFIX",
    "MAX_AGE_SECS",
    "MAX_LINKS",
    "MAX_POSTS",
    "LinkLimitReached",
    "forget_app",
    "forget_link",
    "is_own",
    "link_owner",
    "record",
    "record_link",
]
