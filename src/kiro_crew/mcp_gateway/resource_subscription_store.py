"""The durable record of resource subscriptions, one entry per (session, server).

``rfc-mcp-resource-subscriptions.md`` §4.1 and §4.3: a holder must be able to
register again after a Kiro Crew restart with no kiro-cli present, so each
entry keeps what ``describe-session`` returned -- the session stub's Register,
token-free, and its ``initialize`` -- beside the session's key and channel and
the subscribed URIs. No token is stored: the holder is attributed by its caller
block, which these fields rebuild.

On-disk discipline is the one ``webhooks.py`` uses for its stores: a
read-modify-write under an advisory lock on a sidecar ``.lock`` file, then an
atomic owner-only replace. An unreadable file is refused rather than read as
empty, so one bad byte cannot make the next write erase every subscription.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier

logger = logging.getLogger(__name__)

STORE_DIR_LEAF = "mcp-resource-subscriptions"
STORE_LEAF = "subscriptions.json"
#: Remote (url) records, beside :data:`STORE_LEAF`: a build that predates them
#: rewrites that file from the rows it can read, and never touches this one.
REMOTE_STORE_LEAF = "remote-subscriptions.json"
#: Largest serialized Register or initialize container retained in one record.
RETAINED_CONTAINER_MAX_BYTES = 256 * 1024
_VERSION = 1
#: :attr:`HolderRecord.transport` of a remote Streamable HTTP server (§4.11).
TRANSPORT_HTTP = "http"


def serialized_container_size(value: dict[str, Any]) -> int:
    """Number of JSON bytes *value* occupies in the durable record.

    ASCII-escaped, as :meth:`ResourceSubscriptionStore._write` writes it, so a
    lone surrogate (an undecodable byte in a work directory) is measured, not
    raised.
    """
    return len(json.dumps(value, separators=(",", ":")))


class StoreUnreadable(Exception):
    """The store exists but could not be read; nothing was changed."""


class StoreDeadlinePassed(OSError):
    """The caller's deadline passed before the store lock was held; nothing was changed.

    An ``OSError``, as a lock that cannot be taken is, so every caller that
    handles a store it could not reach handles this the same way.
    """


@dataclass
class SubscriptionMeta:
    """What one subscribed URI carries beyond the URI itself (Phases 3 and 4).

    ``rfc-mcp-resource-subscriptions.md`` §4.9.2 and §4.9.3: the id the session
    names it by, the instruction its wake carries, and the day's wake count,
    kept here so a restart does not reset the budget.
    """

    id: str
    instruction: str = ""
    #: The UTC day (``YYYY-MM-DD``) :attr:`wakes` counts.
    wake_day: str = ""
    wakes: int = 0
    #: The UTC day the budget pause was last reported, so it is reported once.
    budget_reported_day: str = ""
    #: Opt-in, set by the subscribing session: a wake for a session that is running
    #: a turn is steered into that turn instead of queued behind it.
    steer: bool = False
    #: The setter's signed right (``channel_host.wake_rights.sign_grant``), written by the
    #: same commit as the subscription it belongs to; ``""`` gives no right. Stored only
    #: when set, so a record with none is written as before; a build that does not know
    #: the field keeps the subscription and drops the right.
    grant: str = ""
    #: The inbox address of the conversation it wakes (``chat_wakes.Conversation.inbox``),
    #: in the same write as the instruction and the right; ``""`` until known. Stored only
    #: when set, as :attr:`grant` is.
    to: str = ""
    #: The owed window the last charge counted, with its day: ``"<day>:<created>:<seq>"``
    #: (the Event row's next send), so a retry or a restart of that window that day is
    #: not charged again. Stored only when set.
    charged_window: str = ""

    def charged(self, day: str, window: str) -> bool:
        """Whether *window* was charged on UTC *day* already: the one key matches whole, so
        yesterday's charge never matches today."""
        return bool(window) and self.charged_window == f"{day}:{window}"

    def charge(self, day: str, limit: int, window: str = "") -> bool:
        """Count one wake on UTC *day* under *limit*. False when the limit is reached, or
        when *window* was charged on *day* already (:meth:`charged`): granted, not
        counted. A charge with no window (the direct path) leaves the key alone."""
        if self.charged(day, window):
            return False
        used = self.wakes if self.wake_day == day else 0
        if used >= limit:
            return False
        if self.wake_day != day:
            self.wake_day, self.wakes = day, 0
        self.wakes += 1
        if window:
            self.charged_window = f"{day}:{window}"
        return True

    def to_json(self) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "id": self.id,
            "instruction": self.instruction,
            "wake_day": self.wake_day,
            "wakes": self.wakes,
            "budget_reported_day": self.budget_reported_day,
            "steer": self.steer,
        }
        for name in ("grant", "to", "charged_window"):
            if getattr(self, name):
                raw[name] = getattr(self, name)
        return raw

    @classmethod
    def from_json(cls, raw: Any) -> "SubscriptionMeta | None":
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
            return None
        strings = ("instruction", "wake_day", "budget_reported_day")
        if not all(isinstance(raw.get(k, ""), str) for k in strings):
            return None
        wakes = raw.get("wakes", 0)
        if not isinstance(wakes, int) or isinstance(wakes, bool) or wakes < 0:
            return None
        if not isinstance(raw.get("steer", False), bool):
            return None
        grant, to = raw.get("grant", ""), raw.get("to", "")
        window = raw.get("charged_window", "")
        return cls(
            id=raw["id"],
            instruction=raw.get("instruction", ""),
            wake_day=raw.get("wake_day", ""),
            wakes=wakes,
            budget_reported_day=raw.get("budget_reported_day", ""),
            steer=raw.get("steer", False),
            grant=grant if isinstance(grant, str) else "",
            to=to if isinstance(to, str) else "",
            charged_window=window if isinstance(window, str) else "",
        )


@dataclass
class HolderRecord:
    session_key: str
    channel_id: str
    server: str
    register: dict[str, Any]
    initialize: dict[str, Any]
    uris: list[str] = field(default_factory=list)
    #: The daemon served the session's stub a backend of its own, so this
    #: holder pins one more backend rather than sharing one (§4.1).
    private_backend: bool = False
    #: Non-empty when the whole holder is paused (§4.3), with the reason.
    paused_reason: str = ""
    #: URIs whose re-subscribe the server refused, with the reason.
    paused_uris: dict[str, str] = field(default_factory=dict)
    #: Per subscribed URI: its id, instruction and wake budget.
    subscriptions: dict[str, SubscriptionMeta] = field(default_factory=dict)
    #: ``"http"`` for a remote Streamable HTTP server (§4.11), empty for a stdio
    #: one. A remote record has no ``register`` or ``initialize`` on disk, so an
    #: older build skips it as malformed rather than register it as a stub.
    transport: str = ""
    #: The remote server's url; empty for a stdio record.
    url: str = ""
    #: For a remote record, the agent and work directory its entry was resolved
    #: for: a restore checks the session still has that entry before dialing.
    agent: str = ""
    work_dir: str = ""
    #: For a remote record, the session engine its entry was read for (it picks
    #: the spec a restore reads the entry from while the session is idle).
    backend: str = ""
    #: For a remote record, the sign-in its link presents (``sign_in_key``: an edition
    #: provider's name, or a digest of the entry's ``headersHelper`` and owner). A
    #: name, never a credential.
    sign_in: str = ""
    #: For a remote record, per SEP-3415 event key in ``uris``: its latest cursor
    #: and the event ids already delivered, so a restart replays none of them.
    event_state: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: In memory only, never stored: the session's url entry its subscribe was
    #: admitted with, so the holder it starts vouches with it from the first read.
    admitted_entry: Any = field(default=None, compare=False, repr=False)
    #: In memory only, never stored: why a running service left this remote record
    #: unstarted at its restore (§4.11). Listed as paused; a later restore asks again.
    dormant_reason: str = field(default="", compare=False)

    @property
    def remote(self) -> bool:
        return self.transport == TRANSPORT_HTTP

    @property
    def key(self) -> tuple[str, str]:
        return (self.session_key, self.server)

    def to_json(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "session_key": self.session_key,
            "channel_id": self.channel_id,
            "server": self.server,
        }
        if self.remote:
            doc.update(
                transport=self.transport,
                url=self.url,
                agent=self.agent,
                work_dir=self.work_dir,
                backend=self.backend,
                sign_in=self.sign_in,
            )
            events = {u: s for u, s in self.event_state.items() if u in self.uris}
            if events:
                doc["event_state"] = events
        else:
            doc.update(register=self.register, initialize=self.initialize)
        return doc | {
            "uris": list(self.uris),
            "private_backend": self.private_backend,
            "paused_reason": self.paused_reason,
            "paused_uris": dict(self.paused_uris),
            "subscriptions": {uri: meta.to_json() for uri, meta in self.subscriptions.items()},
        }

    @classmethod
    def from_json(cls, raw: Any) -> "HolderRecord | None":
        if not isinstance(raw, dict):
            return None
        strings = ("session_key", "channel_id", "server", "paused_reason")
        if not all(isinstance(raw.get(k, ""), str) for k in strings):
            return None
        if not raw.get("session_key") or not raw.get("server"):
            return None
        transport, url = raw.get("transport", ""), raw.get("url", "")
        agent, work_dir = raw.get("agent", ""), raw.get("work_dir", "")
        sign_in, backend = raw.get("sign_in", ""), raw.get("backend", "")
        register: Any = {}
        initialize: Any = {}
        if transport == TRANSPORT_HTTP:
            if not isinstance(url, str) or not url:
                return None
            if not all(isinstance(v, str) for v in (agent, work_dir, sign_in, backend)):
                return None
        elif transport:
            return None
        else:
            register, initialize, url = raw.get("register"), raw.get("initialize"), ""
            agent, work_dir, sign_in, backend = "", "", "", ""
        uris, paused_uris = raw.get("uris", []), raw.get("paused_uris", {})
        if not isinstance(register, dict) or not isinstance(initialize, dict):
            return None
        if not isinstance(uris, list) or not isinstance(paused_uris, dict):
            return None
        subscriptions = raw.get("subscriptions", {})
        if not isinstance(subscriptions, dict):
            return None
        metas = {
            uri: meta
            for uri, entry in subscriptions.items()
            if isinstance(uri, str) and (meta := SubscriptionMeta.from_json(entry)) is not None
        }
        return cls(
            session_key=raw["session_key"],
            channel_id=raw.get("channel_id", ""),
            server=raw["server"],
            register=register,
            initialize=initialize,
            uris=[u for u in uris if isinstance(u, str) and u],
            private_backend=raw.get("private_backend") is True,
            paused_reason=raw.get("paused_reason", ""),
            paused_uris={
                u: r for u, r in paused_uris.items() if isinstance(u, str) and isinstance(r, str)
            },
            subscriptions=metas,
            transport=transport,
            url=url,
            agent=agent,
            work_dir=work_dir,
            backend=backend,
            sign_in=sign_in,
            event_state=_event_state(raw.get("event_state")) if transport else {},
        )


def merge_records(
    main: list[HolderRecord], remote: list[HolderRecord], *, where: str = ""
) -> list[HolderRecord]:
    """The stdio file's rows (*main*) and the remote file's rows as one list.

    A remote row the stdio file still holds (written before the split) gives way
    to the remote file's. A stdio row and a remote row under one session and
    server (a rollback, then a stdio subscribe on that name) raise
    :class:`StoreUnreadable`: both stay on disk until one is removed.
    """
    keys = {r.key for r in remote}
    clash = sorted(
        {
            _log_safe_identifier(f"{r.session_key} {r.server}")
            for r in main
            if not r.remote and r.key in keys
        }
    )
    if clash:
        raise StoreUnreadable(
            f"{where}: {', '.join(clash)} has both a stdio subscription and a remote one "
            f"in {REMOTE_STORE_LEAF}; remove one of them"
        )
    return [r for r in main if r.key not in keys] + remote


#: The two files' rows as a call read them (stdio, remote), for :meth:`_write_split`.
_Rows = tuple[list[dict[str, Any]], list[dict[str, Any]]]


def _rows(main: list[HolderRecord], remote: list[HolderRecord]) -> _Rows:
    return [r.to_json() for r in main], [r.to_json() for r in remote]


def _event_state(raw: Any) -> dict[str, dict[str, Any]]:
    """The stored event state, dropping any entry that is not a string key and an object."""
    if not isinstance(raw, dict):
        return {}
    return {u: s for u, s in raw.items() if isinstance(u, str) and isinstance(s, dict)}


class ResourceSubscriptionStore:
    """The JSON file of :class:`HolderRecord` entries under the data home."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.remote_path = path.with_name(REMOTE_STORE_LEAF)

    @contextmanager
    def _locked(self, deadline: float | None = None) -> Iterator[None]:
        """Hold the store lock; with a *deadline*, only while it has not passed.

        *deadline* is a ``time.monotonic()`` instant. The wait for the lock ends
        there, and a lock granted at or after it is let go unused, so a caller
        that has already answered never sees its change commit afterwards.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.parent / (self.path.name + ".lock")
        timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
        with platform_compat.open_lock_file(lock_path) as lock_fd:
            with platform_compat.file_lock(lock_fd, exclusive=True, timeout=timeout):
                if deadline is not None and time.monotonic() >= deadline:
                    raise StoreDeadlinePassed(f"{self.path}: the caller's deadline passed")
                yield

    def _read(self) -> list[HolderRecord]:
        return merge_records(*self._files(), where=str(self.path))

    def _files(self) -> tuple[list[HolderRecord], list[HolderRecord]]:
        """The rows of the stdio file and of the remote file, as each holds them."""
        return self._read_file(self.path), self._read_file(self.remote_path)

    def _read_file(self, path: Path) -> list[HolderRecord]:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise StoreUnreadable(f"{path}: {exc}") from exc
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StoreUnreadable(f"{path}: {exc}") from exc
        if not isinstance(doc, dict) or not isinstance(doc.get("holders"), list):
            raise StoreUnreadable(f"{path}: not a subscription store")
        records = []
        for entry in doc["holders"]:
            record = HolderRecord.from_json(entry)
            if record is None:
                logger.warning(
                    "resource subscriptions: dropping a malformed entry in %s",
                    _log_safe_identifier(str(path)),
                )
                continue
            records.append(record)
        return records

    def _write(self, records: list[HolderRecord], before: _Rows) -> None:
        """Write *records*, rewriting only a file whose rows differ from *before*
        (the two files as this call read them): a change to one transport's records
        is one atomic write and never touches the other file.

        A missing stdio file is created first (it is where the store is found, and
        it holds nothing yet), so a first remote record is the last write. The
        remote file goes before a stdio rewrite, so a remote row the stdio file
        still holds is in the remote file before the stdio file drops it.
        """
        self._write_split(
            [r for r in records if not r.remote], [r for r in records if r.remote], before
        )

    def _write_split(
        self, main: list[HolderRecord], remote: list[HolderRecord], before: _Rows
    ) -> None:
        now = _rows(main, remote)
        main_changed = now[0] != before[0]
        if not self._exists(self.path):
            self._write_file(self.path, main)
            main_changed = False
        if now[1] != before[1]:
            self._write_file(self.remote_path, remote)
        if main_changed:
            self._write_file(self.path, main)

    def _write_file(self, path: Path, records: list[HolderRecord]) -> None:
        doc = {"version": _VERSION, "holders": [r.to_json() for r in records]}
        atomic_write(
            path, json.dumps(doc, indent=2).encode("utf-8"), fsync=True, restrict_to_owner=True
        )

    @staticmethod
    def _exists(path: Path) -> bool:
        """Whether *path* exists; any other stat error counts as there (the read says)."""
        try:
            path.stat()
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    def _absent(self) -> bool:
        """Whether no store file exists; any other stat error is left to the read."""
        return not self._exists(self.path) and not self._exists(self.remote_path)

    def load(self) -> list[HolderRecord]:
        # No file means nothing to read; taking the lock would create its
        # ``.lock`` sidecar in the data home for a feature nobody turned on.
        if self._absent():
            return []
        with self._locked():
            return self._read()

    def put(self, record: HolderRecord, *, deadline: float | None = None) -> None:
        """Insert or replace the entry for ``record.key``; see :meth:`_locked` for *deadline*."""
        with self._locked(deadline):
            files = self._files()
            before = _rows(*files)
            merged = merge_records(*files, where=str(self.path))
            if any(r.key == record.key and r.remote != record.remote for r in merged):
                # Its row would move between the two files, which is not one atomic
                # write: the saved one is removed first (the service refuses it).
                raise StoreUnreadable(
                    f"{self.path}: {record.server!r} is saved for this session on another "
                    "transport; remove that subscription first"
                )
            records = [r for r in merged if r.key != record.key]
            records.append(record)
            self._write(records, before)

    def remove(self, session_key: str, server: str = "", *, deadline: float | None = None) -> int:
        """Drop one session's entry for *server*, or all of its entries.

        See :meth:`_locked` for *deadline*.
        """
        if self._absent():
            # As in :meth:`load`: nothing stored, so no lock and no sidecar file.
            return 0
        with self._locked(deadline):
            # Each file on its own, so a session can be retired even while a stdio
            # and a remote row clash under one name (that clash fails a load).
            main, remote = self._files()
            before = _rows(main, remote)

            def gone(r: HolderRecord) -> bool:
                return r.session_key == session_key and (not server or r.server == server)

            removed = {r.key for r in (*main, *remote) if gone(r)}
            if removed:
                self._write_split(
                    [r for r in main if not gone(r)], [r for r in remote if not gone(r)], before
                )
            return len(removed)

    def remove_subscription(self, subscription_id: str) -> bool:
        """Drop the one subscription *subscription_id* names, from whichever entry holds it.

        For the operator CLI while no service runs; a running service is reached
        through the gateway instead, so its holder lets go of the URI too. An entry
        left holding nothing is removed.
        """
        if not subscription_id or self._absent():
            return False
        with self._locked():
            # Found in the file that holds it and changed there alone, so an id is
            # removed even while a stdio and a remote row clash under one name.
            main, remote = self._files()
            before = _rows(main, remote)
            for records in (remote, main):
                for record in records:
                    uri = next(
                        (
                            u
                            for u, meta in record.subscriptions.items()
                            if meta.id == subscription_id
                        ),
                        None,
                    )
                    if uri is None:
                        continue
                    record.subscriptions.pop(uri)
                    record.uris = [u for u in record.uris if u != uri]
                    record.paused_uris.pop(uri, None)
                    kept = [r for r in records if r is not record]
                    if record.uris or record.paused_uris:
                        kept.append(record)
                    if records is remote:
                        # A copy of it the stdio file still holds (a move cut short)
                        # goes first, or a restart would read it back; a stdio row
                        # under the same name is its own subscription and stays.
                        unshadowed = [r for r in main if not (r.remote and r.key == record.key)]
                        if len(unshadowed) != len(main):
                            self._write_file(self.path, unshadowed)
                            main, before = unshadowed, (_rows(unshadowed, [])[0], before[1])
                        self._write_split(main, kept, before)
                    else:
                        self._write_split(kept, remote, before)
                    return True
            return False
