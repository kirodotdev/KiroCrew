"""Durable records: routing decisions and channel bindings.

Three tables in one JSON file, ``routing/slack-code-channels.json`` under the
Kiro Crew data home:

* **routes**, keyed by the deterministic ``session_id`` of the origin message
  (:func:`kiro_crew.slack.code_channels.creation.session_id_for`). A route
  records what the classifier decided and, once created, which channel it
  opened. Slack re-delivers an event it thinks we missed; the second delivery
  finds the route and does not classify or create again. Writes are monotonic:
  a decided route never changes its decision, and a destination channel, once
  recorded, never changes.
* **bindings**, keyed by channel id: the dashboard session a code channel runs
  in. See :class:`Binding`.
* **revoked**, channel id to :class:`Revoked` (unbind time and the old
  anchor): channels unbound because Slack does not list us as their agent, so a button answer clicked there later is
  refused (bounded to the newest :data:`MAX_REVOKED`; a rebind clears it).
  A file without it reads as none revoked. An ended Conductor thread moves here
  too, under its :func:`thread_key`, once :data:`THREAD_ENDED_TTL_SECS` passed.
* **thread_bindings**, keyed by :func:`thread_key`: Conductor threads, one
  thread of an ordinary channel or DM bound to a dashboard session (see
  :class:`Binding`). A channel can hold many. A file without it reads as none.

Reads are lock-free snapshots that never touch the disk once loaded (load it off
the event loop at start); every write rewrites the file atomically under a lock
and is published only once the file write succeeded -- a failed write raises
:class:`StoreWriteError` and changes nothing. A missing or unreadable file
reads as empty -- it never crashes the gateway.

The file decides which session a channel's messages run in, so no agent may
read or write it. It lives in the data home's ``routing`` directory, which the
security floors already fence as a whole for the other channels' delivery
state (``teams.service_urls``, the Telegram cursor): agent file tools refuse
it on the read and write floors, every sandbox masks the directory, and it is
pre-created so the mask holds on a fresh install. The directory mask also hides
the temp file ``atomic_write`` publishes through. Only the gateway opens it.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from kiro_crew.atomic_write import atomic_write, fsync_dir

logger = logging.getLogger(__name__)

STORE_FILENAME = "slack-code-channels.json"
STORE_DIRNAME = "routing"

ROUTE_STAY = "stay"
ROUTE_CODE_CHANNEL = "code_channel"

#: How long a route is kept. Its only job is to make a RE-DELIVERED event (Slack
#: retries within minutes) or a restart mid-creation reuse the first decision;
#: past this window it is pruned, and the binding is what records the channel.
ROUTE_TTL_SECS = 24 * 3600
#: Most routes kept at once, whatever their age; the oldest go first.
MAX_ROUTES = 2048
#: Channels unbound because Slack does not list us as their agent, newest kept.
MAX_REVOKED = 2048

#: What a Conductor thread's conversation was when it started: the owner's DM
#: with the app, a private channel, or a public channel (admitted only by opt-in).
ROOM_IM = "im"
ROOM_PRIVATE = "private"
ROOM_PUBLIC = "public"
THREAD_ROOMS = frozenset({ROOM_IM, ROOM_PRIVATE, ROOM_PUBLIC})
#: How long an ended Conductor thread keeps its binding before it moves to
#: ``revoked`` (whose anchor fence keeps the thread closed).
THREAD_ENDED_TTL_SECS = 30 * 24 * 3600


def thread_key(channel_id: str, anchor_ts: str) -> str:
    """The ``thread_bindings`` (and ``revoked``) key of one Conductor thread."""
    return f"{channel_id}:{anchor_ts}"


def _bounded_routes(routes: dict[str, "Route"], now: float) -> dict[str, "Route"]:
    """*routes* without expired rows, capped at :data:`MAX_ROUTES`.

    Past the cap the oldest ``stay`` rows go first: thread replies record one
    each, and they must not push out a ``code_channel`` row a restart still
    needs to finish opening its channel.
    """
    fresh = {k: r for k, r in routes.items() if now - r.created_at <= ROUTE_TTL_SECS}
    if len(fresh) <= MAX_ROUTES:
        return fresh
    ranked = sorted(
        fresh.items(),
        key=lambda kv: (kv[1].decision == ROUTE_CODE_CHANNEL, kv[1].created_at),
        reverse=True,
    )
    return dict(ranked[:MAX_ROUTES])


@dataclass(frozen=True)
class Route:
    """One origin message's routing decision."""

    session_id: str
    origin_channel_id: str
    origin_ts: str
    team_id: str = ""
    decision: str = ""
    title: str = ""
    channel_id: str = ""
    created_at: float = 0.0
    #: When the first turn reached the channel's session (0 = not yet). A
    #: re-delivered event for a route with a channel but no seed delivers it.
    seeded_at: float = 0.0
    #: The origin thread the message was in (its own ts when it opened one).
    origin_thread_ts: str = ""
    #: The shared user (``slack.shared_access``) whose message asked for the
    #: channel; ``""`` when the owner asked. Copied onto the binding it opens.
    opener: str = ""


@dataclass(frozen=True)
class Binding:
    """A code channel and the dashboard session it runs in.

    ``session_key`` is the dashboard slot key (``chat-...``). ``anchor_ts`` is
    the ts of the kickoff message this gateway posted in the channel; the slot's
    Slack link is recorded against it, which is how an inbound message in the
    channel finds its slot (the Slack link index is keyed by a ts). Replies are
    still posted top-level -- the anchor is an identity, not a thread.

    ``created_by_us`` is False for a channel opened from Slack's own UI that
    names this app as its agent; such a channel is adopted on first use.

    ``channel_name`` is the Slack channel name at bind time; ``archived_at`` /
    ``wrapped_up_at`` are wall-clock stamps the wrap-up feature sets.
    ``origin_thread_ts`` is the origin thread the channel was opened from, which
    stops that thread's follow-ups being classified again. ``repo_root`` is the
    git checkout the channel's worktree was first cut from, written by the
    gateway when it cut it: a workspace record rebuilt later (lost, evicted)
    while the session already runs in that worktree uses it instead of the
    worktree's own top level. ``opener`` is the shared user
    (``slack.shared_access``) who asked for the channel, the one person besides
    the owner it admits (:func:`.shared_refusal.opener_admitted`); ``""`` is the
    owner's channel, so a row written before openers were recorded stays the
    owner's alone. ``""`` / ``0`` mean unset, so a record written before these
    fields existed loads unchanged.

    **A Conductor thread** (``thread=True``, kept in the ``thread_bindings``
    table, never in ``bindings``) is the same record for one thread of an
    ordinary channel or DM: ``anchor_ts`` is the thread's parent ts, and the
    session's replies go INTO that thread. ``room`` is what the start saw the
    conversation as (:data:`ROOM_IM`, :data:`ROOM_PRIVATE` or
    :data:`ROOM_PUBLIC`), and ``ended_at`` is stamped when the thread ends; an
    ended thread admits no more dispatch and never becomes a plain thread again.
    Its ``opener`` is the shared user who started it, if one did; the thread admits
    every shared user besides the owner (:func:`.shared_refusal.opener_admitted`).

    **A Channel Conductor** (``channel_wide=True``, also a thread binding) is the
    Conductor of every thread in its channel: its anchor is the thread it is
    answering now, and :meth:`CodeChannelStore.move_thread_binding` moves it, with
    the session's Slack link, to the thread the owner writes in next
    (:mod:`kiro_crew.slack.channel_handler`). One per channel. It is never
    stamped ended: :meth:`CodeChannelStore.drop_channel_conductor` removes its
    row, so the thread it answered last is an ordinary thread of the channel.
    It has no ``opener``: only the owner starts one.
    """

    channel_id: str
    team_id: str
    session_key: str
    anchor_ts: str
    project_dir: str = ""
    origin_channel_id: str = ""
    origin_ts: str = ""
    created_by_us: bool = True
    title: str = ""
    created_at: float = field(default=0.0)
    channel_name: str = ""
    archived_at: float = 0.0
    wrapped_up_at: float = 0.0
    origin_thread_ts: str = ""
    repo_root: str = ""
    thread: bool = False
    room: str = ""
    ended_at: float = 0.0
    opener: str = ""
    channel_wide: bool = False

    @property
    def origin_link(self) -> tuple[str, str] | None:
        if self.origin_channel_id and self.origin_ts:
            return self.origin_channel_id, self.origin_ts
        return None


@dataclass(frozen=True)
class Revoked:
    """A channel unbound because Slack stopped listing us as its agent.

    *anchor_ts* is the old binding's anchor: the thread the dashboard session
    stays linked to, which the inbound gate keeps closed.
    """

    at: float
    anchor_ts: str = ""


def _bounded_revoked(revoked: dict[str, Revoked]) -> dict[str, Revoked]:
    """*revoked* capped at :data:`MAX_REVOKED`, newest unbinds kept."""
    if len(revoked) <= MAX_REVOKED:
        return revoked
    return dict(sorted(revoked.items(), key=lambda kv: kv[1].at, reverse=True)[:MAX_REVOKED])


def _default_path() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / STORE_DIRNAME / STORE_FILENAME


def _from_dict(cls: type, raw: Any) -> Any | None:
    if not isinstance(raw, dict):
        return None
    names = cls.__dataclass_fields__.keys()  # type: ignore[attr-defined]
    try:
        return cls(**{k: v for k, v in raw.items() if k in names})
    except TypeError:
        return None


def _well_typed(record: Any) -> bool:
    """Every field of the dataclass *record* holds its declared type.

    Read from each field's annotation (a JSON number counts for a float, a bool
    for nothing but a bool). A field of any other declared type fails: an
    unknown shape is never vouched for.
    """
    for f in fields(record):
        value = getattr(record, f.name)
        declared = f.type if isinstance(f.type, str) else getattr(f.type, "__name__", "")
        if declared == "float":
            # JSON's NaN and Infinity read back as floats no age bound can compare.
            ok = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            )
        elif declared in ("str", "bool", "int"):
            ok = type(value).__name__ == declared
        else:
            ok = False
        if not ok:
            return False
    return True


class StoreWriteError(Exception):
    """The store file could not be written; the change was NOT applied."""


class StoreUnavailable(Exception):
    """The store cannot answer: not loaded yet, or its file could not be read."""


class CodeChannelStore:
    """The routes and bindings tables (see the module docstring).

    Reads take no lock and never touch the disk once the store is loaded: each
    write builds new tables and swaps them in whole after the file write
    succeeds, so a reader on the event loop sees either the old snapshot or the
    new one and never waits on a writer. Load it off the loop at start with
    :meth:`load` (``code_channels.install`` arranges that).

    A write is persisted before it is published: when the file cannot be
    written the in-memory tables keep their previous state and the write raises
    :class:`StoreWriteError`, so nothing can go on using a binding a restart
    would forget.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._loaded = False
        self._routes: dict[str, Route] = {}
        self._bindings: dict[str, Binding] = {}
        #: Conductor threads, by :func:`thread_key` (see :class:`Binding`).
        self._thread_bindings: dict[str, Binding] = {}
        self._revoked: dict[str, Revoked] = {}
        #: Session keys a binding named before it was replaced or dropped, oldest
        #: first: a worker such a session created stays a code-channel worker.
        self._retired: tuple[str, ...] = ()
        #: Worker slot key -> the code-channel session (slot key) that created it,
        #: written by ``create_session`` at the worker's birth. Server-owned in this
        #: write-protected file, so a worker cannot erase its own lineage the way it
        #: could edit its transcript's ``created_by``. Never evicted.
        self._workers: dict[str, str] = {}
        #: Restart-resume bookkeeping (:mod:`.resume`), keyed by slot key or by
        #: ``notice:<channel>``: the interrupted turn an auto-resume was tried for,
        #: so a turn that takes the gateway down is resumed at most once. In this
        #: write-protected file so a session cannot clear its own loop guard.
        self._resume: dict[str, dict[str, str]] = {}
        #: Binding rows that did not read back whole, by channel id, exactly as
        #: read. Each fences its OWN channel: never routed, never bound again, and
        #: every write carries the row back unchanged until a person repairs it.
        self._quarantined: dict[str, Any] = {}
        #: Revoked rows that did not read back whole, by channel id, exactly as
        #: read. Each fences its channel like a malformed binding row (never
        #: routed, never bound again) and is carried back into the revoked table
        #: unchanged on every write until a person repairs it.
        self._quarantined_revoked: dict[str, Any] = {}
        #: Conductor-thread rows that did not read back whole, by thread key,
        #: exactly as read. Each fences its own thread and is carried back.
        self._quarantined_threads: dict[str, Any] = {}
        #: The file existed and could not be read or parsed, so the tables started
        #: empty. Sticky for the process: every reader that must not mistake
        #: "unreadable" for "empty" (:meth:`session_keys`) refuses on it.
        self._load_failed = False

    @property
    def path(self) -> Path:
        return self._path or _default_path()

    @property
    def loaded(self) -> bool:
        """Whether the file has been read, so a read here touches no disk."""
        return self._loaded

    @property
    def unreadable(self) -> bool:
        """The file was loaded and could not be read whole. No disk access."""
        return self._loaded and self._load_failed

    def load(self) -> None:
        """Read the file now (blocking; call it off the event loop)."""
        with self._lock:
            self._ensure_loaded()

    def _ensure_loaded(self) -> None:
        """Load once. Callers hold the lock (or are the first, cold read)."""
        if self._loaded:
            return
        try:
            data = self._read_document()
            routes, bindings, revoked, retired, workers, resume, quarantined, bad_revoked = (
                self._parse(data)
            )
            threads, bad_threads = self._parse_threads(data)
            # Normalised inside the guard too: a stored value that breaks a later
            # step must mark the store unavailable, never leave it unloaded (a
            # lineage reader would then fall back to a transcript ``created_by``).
            routes = _bounded_routes(routes, time.time())
            revoked = _bounded_revoked(revoked)
        except Exception as exc:
            # Any failure to read the file whole -- unreadable, unparsable, an
            # existing path that is not a readable file (a dangling symlink, a
            # directory), or a document whose structure does not read back -- is
            # "unavailable", never "empty": an empty store would vouch that no
            # session is a code-channel worker. Sticky for the process, and
            # :meth:`_commit` refuses to write over it.
            logger.warning("code channel store unreadable, starting empty: %s", exc)
            routes, bindings, revoked, retired, workers, resume, quarantined, bad_revoked = (
                {},
                {},
                {},
                (),
                {},
                {},
                {},
                {},
            )
            threads, bad_threads = {}, {}
            self._load_failed = True
        self._routes, self._bindings = routes, bindings
        self._thread_bindings = threads
        self._quarantined_threads = bad_threads
        self._revoked = revoked
        self._retired = retired
        self._workers = workers
        self._resume = resume
        self._quarantined = quarantined
        self._quarantined_revoked = bad_revoked
        for channel_id in (*quarantined, *bad_revoked, *bad_threads):
            logger.warning(
                "code channel %s: its binding or revoked row does not read back whole; "
                "that channel is fenced until slack-code-channels.json is repaired",
                channel_id,
            )
        self._loaded = True

    def _read_document(self) -> Any:
        """The parsed file, ``{}`` only when nothing is at the path. Raises otherwise."""
        path = self.path
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return {}
        if stat.S_ISLNK(st.st_mode):
            os.stat(path)  # FileNotFoundError here: a dangling link, not absence
        return json.loads(path.read_text(encoding="utf-8"))

    def _parse(self, data: Any) -> tuple[
        dict[str, Route],
        dict[str, Binding],
        dict[str, Revoked],
        tuple[str, ...],
        dict[str, str],
        dict[str, dict[str, str]],
        dict[str, Any],
        dict[str, Any],
    ]:
        """The tables in *data*, and the binding rows that do not read back whole.

        Raises :class:`ValueError` on any other malformed part: a table that is not
        the right shape leaves nothing to tell which sessions it covered.
        """
        if not isinstance(data, dict):
            raise ValueError("the store is not a JSON object")
        routes: dict[str, Route] = {}
        # Absent or ``null`` reads as empty (for bindings too); any other
        # non-object is malformed.
        raw_routes = data.get("routes")
        if raw_routes is None:
            raw_routes = {}
        if not isinstance(raw_routes, dict):
            raise ValueError("routes is not an object")
        for key, raw in raw_routes.items():
            # A row missing its fields or filed under another key names no
            # routing decision this store made, so it is skipped (and not written
            # back). One whose fields read back with the wrong type is damage: the
            # file reads as unavailable and is never written over.
            route = _from_dict(Route, raw)
            if route is None or route.session_id != key:
                continue
            if not _well_typed(route):
                raise ValueError(f"route {key!r} has a field of the wrong type")
            routes[key] = route
        bindings: dict[str, Binding] = {}
        quarantined: dict[str, Any] = {}
        bad_revoked: dict[str, Any] = {}
        raw_bindings = data.get("bindings")
        if raw_bindings is None:
            raw_bindings = {}
        if not isinstance(raw_bindings, dict):
            raise ValueError("bindings is not an object")
        for key, raw in raw_bindings.items():
            binding = _from_dict(Binding, raw)
            if binding is None or binding.channel_id != key or not _well_typed(binding):
                # Fences its own channel only (see ``_quarantined``). The workers
                # its session created keep their own records in ``workers``, and
                # a session key the row still names stays a code-channel key.
                quarantined[key] = raw
                continue
            bindings[key] = binding
        raw_retired = data.get("retired_session_keys", [])
        if not (
            isinstance(raw_retired, list) and all(isinstance(k, str) and k for k in raw_retired)
        ):
            raise ValueError("retired_session_keys is malformed")
        raw_workers = data.get("workers", {})
        if not (
            isinstance(raw_workers, dict)
            and all(
                isinstance(k, str) and k and isinstance(v, str) and v
                for k, v in raw_workers.items()
            )
        ):
            raise ValueError("workers is malformed")
        revoked: dict[str, Revoked] = {}
        # Absent or ``null`` reads as none revoked. Any other non-object (``[]``,
        # ``false``, ``0``) is malformed: reading it as empty would lift every
        # revocation fence the table held.
        raw_revoked = data.get("revoked")
        if raw_revoked is None:
            raw_revoked = {}
        if not isinstance(raw_revoked, dict):
            raise ValueError("revoked is not an object")
        for key, raw in raw_revoked.items():
            if key in bindings:
                continue  # rebound since: the binding stands, as a rebind clears it
            record = _from_dict(Revoked, raw)
            if record is None or not _well_typed(record):
                # A revocation fences its channel (a control posted before it, and
                # its old anchor thread). A row that does not read back must not
                # quietly lift that fence, so it fences the channel as a malformed
                # binding row does, and is carried back unchanged on every write.
                bad_revoked[key] = raw
                continue
            revoked[key] = record
        raw_resume = data.get("resume", {})
        if not (
            isinstance(raw_resume, dict)
            and all(
                isinstance(k, str)
                and k
                and isinstance(v, dict)
                and all(isinstance(f, str) and isinstance(x, str) for f, x in v.items())
                for k, v in raw_resume.items()
            )
        ):
            raise ValueError("resume is malformed")
        resume = {k: dict(v) for k, v in raw_resume.items()}
        return (
            routes,
            bindings,
            revoked,
            tuple(raw_retired),
            dict(raw_workers),
            resume,
            quarantined,
            bad_revoked,
        )

    @staticmethod
    def _parse_threads(data: Any) -> tuple[dict[str, Binding], dict[str, Any]]:
        """The ``thread_bindings`` table, and its rows that do not read back whole.

        Absent or ``null`` reads as none; any other non-object is malformed. A row
        is whole only when it is a well-typed thread binding filed under its own
        :func:`thread_key`; any other row fences its own thread (quarantined).
        """
        raw = data.get("thread_bindings") if isinstance(data, dict) else None
        if raw is None:
            return {}, {}
        if not isinstance(raw, dict):
            raise ValueError("thread_bindings is not an object")
        threads: dict[str, Binding] = {}
        bad: dict[str, Any] = {}
        for key, row in raw.items():
            binding = _from_dict(Binding, row)
            if (
                binding is None
                or not _well_typed(binding)
                or binding.thread is not True
                or not binding.anchor_ts
                or thread_key(binding.channel_id, binding.anchor_ts) != key
            ):
                bad[key] = row
                continue
            threads[key] = binding
        return threads, bad

    def _read(self) -> None:
        """Make sure a snapshot exists before a lock-free read."""
        if not self._loaded:
            with self._lock:
                self._ensure_loaded()

    def _commit(
        self,
        routes: dict[str, Route] | None = None,
        bindings: dict[str, Binding] | None = None,
        revoked: dict[str, Revoked] | None = None,
        workers: dict[str, str] | None = None,
        resume: dict[str, dict[str, str]] | None = None,
        thread_bindings: dict[str, Binding] | None = None,
    ) -> None:
        """Write the new tables, then publish them. Callers hold the lock.

        A binding the new table does not name under the same session (dropped, or
        replaced by a new session) retires its session key, kept beside the tables.

        Refused (:class:`StoreWriteError`, nothing changes) on a store whose file
        could not be read: the write would replace that file with these empty
        tables and erase every worker lineage and retired key it held. The file
        stays as it is until a person repairs it and restarts the gateway.
        """
        if self._load_failed:
            raise StoreWriteError(
                "the code-channel store could not be read; refusing to overwrite it"
            )
        new_routes = self._routes if routes is None else routes
        new_bindings = self._bindings if bindings is None else bindings
        if bindings is not None:
            for channel_id, written in new_bindings.items():
                if self._bindings.get(channel_id) is not written and not _well_typed(written):
                    # Written now, it would read back as malformed and fence a
                    # working channel after the next restart.
                    raise StoreWriteError(f"code channel {channel_id}: a binding field is mistyped")
        if routes is not None:
            for session_id, route in new_routes.items():
                if self._routes.get(session_id) is not route and not _well_typed(route):
                    # Read back, it would make the whole store unavailable.
                    raise StoreWriteError(f"route {session_id}: a field is mistyped")
        new_threads = self._thread_bindings if thread_bindings is None else thread_bindings
        if thread_bindings is not None:
            for key, written in new_threads.items():
                if self._thread_bindings.get(key) is not written and not _well_typed(written):
                    raise StoreWriteError(f"conductor thread {key}: a binding field is mistyped")
        retired = list(self._retired)
        for table, new_table in (
            (self._bindings, new_bindings),
            (self._thread_bindings, new_threads),
        ):
            for key, old in table.items():
                new = new_table.get(key)
                if old.session_key and (new is None or new.session_key != old.session_key):
                    if old.session_key not in retired:
                        retired.append(old.session_key)
        # Never evicted: a retired key marks every worker its session created as a
        # code-channel worker for good, and dropping one would let such a worker
        # dispatch. It grows by one key per replaced or dropped binding -- a
        # human-scale event -- so it stays small.
        new_retired = tuple(retired)
        new_workers = self._workers if workers is None else workers
        new_revoked = self._revoked if revoked is None else revoked
        new_resume = self._resume if resume is None else resume
        payload = {
            "routes": {k: asdict(v) for k, v in new_routes.items()},
            "bindings": {
                **{k: asdict(v) for k, v in new_bindings.items()},
                **self._quarantined,
            },
            "revoked": {
                **{k: asdict(v) for k, v in new_revoked.items()},
                **self._quarantined_revoked,
            },
            "thread_bindings": {
                **{k: asdict(v) for k, v in new_threads.items()},
                **self._quarantined_threads,
            },
            "retired_session_keys": list(new_retired),
            "workers": dict(new_workers),
            "resume": {k: dict(v) for k, v in new_resume.items()},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(payload, indent=2, ensure_ascii=False), fsync=True)
        except Exception as exc:
            logger.warning("code channel store write failed: %s", exc)
            raise StoreWriteError(str(exc)) from exc
        # Best effort: the rename above has already published this write.
        fsync_dir(self.path.parent, best_effort=True)
        # Revocations, retired keys and worker records first: a lock-free reader
        # that sees a binding gone must already see the channel as revoked and its
        # session's key as retired, or a dropped conductor's key would be in neither.
        self._revoked = new_revoked
        self._retired, self._workers = new_retired, new_workers
        self._resume = new_resume
        self._routes, self._bindings = new_routes, new_bindings
        self._thread_bindings = new_threads

    # ── Routes ───────────────────────────────────────────────────────────

    def get_route(self, session_id: str) -> Route | None:
        self._read()
        return self._routes.get(session_id)

    def route_to(self, channel_id: str) -> Route | None:
        """The newest route whose recorded destination is *channel_id*, or None."""
        self._read()
        found = [r for r in self._routes.values() if channel_id and r.channel_id == channel_id]
        return max(found, key=lambda r: r.created_at) if found else None

    def record_decision(self, route: Route) -> Route:
        """Store *route*'s decision unless one is already recorded.

        Returns the stored route, which is the EARLIER one when a decision
        already exists: a retried event keeps the first answer.
        """
        with self._lock:
            self._ensure_loaded()
            existing = self._routes.get(route.session_id)
            if existing is not None and existing.decision:
                return existing
            stored = Route(**{**asdict(route), "created_at": route.created_at or time.time()})
            routes = _bounded_routes({**self._routes, route.session_id: stored}, time.time())
            self._commit(routes=routes)
            return stored

    def record_destination(self, session_id: str, channel_id: str) -> Route | None:
        """Record the channel a route opened; a recorded one never changes."""
        with self._lock:
            self._ensure_loaded()
            existing = self._routes.get(session_id)
            if existing is None or existing.channel_id:
                return existing
            stored = Route(**{**asdict(existing), "channel_id": channel_id})
            self._commit(routes={**self._routes, session_id: stored})
            return stored

    def record_seeded(self, session_id: str) -> Route | None:
        """Record that the route's first turn reached its session (set once)."""
        with self._lock:
            self._ensure_loaded()
            existing = self._routes.get(session_id)
            if existing is None or existing.seeded_at:
                return existing
            stored = Route(**{**asdict(existing), "seeded_at": time.time()})
            self._commit(routes={**self._routes, session_id: stored})
            return stored

    # ── Bindings ─────────────────────────────────────────────────────────

    def get_binding(self, channel_id: str) -> Binding | None:
        self._read()
        return self._bindings.get(channel_id)

    def get_binding_if_loaded(self, channel_id: str) -> Binding | None:
        """:meth:`get_binding`, but never the cold load (no file I/O, no lock wait).

        For the dashboard's per-turn lookups on the event loop. Before the Slack
        startup has loaded the store (off the loop) nothing has been bound in this
        process, so a cold store answers None: the session is treated as an
        ordinary linked thread until the load lands.
        """
        if not self._loaded:
            return None
        return self._bindings.get(channel_id)

    def is_quarantined(self, channel_id: str) -> bool:
        """Whether *channel_id*'s binding or revoked row could not be read (its channel is fenced)."""
        self._read()
        return channel_id in self._quarantined or channel_id in self._quarantined_revoked

    def _refuse_quarantined(self, channel_id: str) -> None:
        if channel_id in self._quarantined or channel_id in self._quarantined_revoked:
            raise StoreWriteError(
                f"code channel {channel_id}: its binding or revoked row could not be read; "
                "refusing to bind it again over that row"
            )

    def bindings(self) -> list[Binding]:
        self._read()
        return list(self._bindings.values())

    def thread_opened_channel(
        self, origin_channel_id: str, thread_ts: str, *, except_ts: str = ""
    ) -> bool:
        """Whether a code channel was opened (or is being opened) from this thread.

        A bound channel whose origin is the thread, or a route that decided to
        open one there. A thread's root message counts as being in its thread.
        Records whose origin message is *except_ts* are left out, so a
        re-delivered message that opened the channel is still recognised as its
        own opener rather than as a later reply. A route whose create failed
        keeps the thread unclassified until the route expires, which errs
        toward answering in place.
        """
        if not (origin_channel_id and thread_ts):
            return False
        self._read()

        def _in_thread(origin: str, origin_ts: str, origin_thread: str) -> bool:
            return (
                origin == origin_channel_id
                and thread_ts in (origin_thread, origin_ts)
                and not (except_ts and origin_ts == except_ts)
            )

        if any(
            _in_thread(b.origin_channel_id, b.origin_ts, b.origin_thread_ts)
            for b in self._bindings.values()
        ):
            return True
        return any(
            r.decision == ROUTE_CODE_CHANNEL
            and _in_thread(r.origin_channel_id, r.origin_ts, r.origin_thread_ts)
            for r in self._routes.values()
        )

    def loaded_bindings(self) -> list[Binding] | None:
        """The bindings snapshot WITHOUT loading it: ``None`` before :meth:`load`.

        For a synchronous security gate that must never touch the disk (it can
        run inside a no-suspension window): an unloaded store answers "unknown",
        which that gate reads as "not a code channel" and refuses.
        """
        if not self._loaded:
            return None
        return list(self._bindings.values())

    def session_keys(self) -> frozenset[str]:
        """Every session key a code channel runs in or ever ran in.

        The current bindings' sessions plus those a binding named before it was
        replaced or dropped. A session one of these created is a code-channel
        worker for good, whether or not its creator is still open or Slack is
        connected: the dispatch exemption keeps workers one level deep, and that
        must not end when the conductor's tab is closed.

        Answers from the loaded snapshot only and never touches the disk (its
        callers are synchronous gates on the event loop; they load the store off
        the loop first). Raises :class:`StoreUnavailable` when the store is not
        loaded or its file could not be read, so the caller can refuse rather
        than read "unreadable" as "no code channels".
        """
        if not self._loaded:
            raise StoreUnavailable("the code-channel store is not loaded")
        if self._load_failed:
            raise StoreUnavailable("the code-channel store could not be read")
        current = {
            b.session_key
            for b in (*self._bindings.values(), *self._thread_bindings.values())
            if b.session_key
        }
        named = {
            str(raw["session_key"])
            for raw in (*self._quarantined.values(), *self._quarantined_threads.values())
            if isinstance(raw, dict)
            and isinstance(raw.get("session_key"), str)
            and raw["session_key"]
        }
        return frozenset(current | set(self._retired) | named)

    def quarantined_identities(self) -> list[tuple[str | None, str]]:
        """``(session_key, anchor_ts)`` of each binding or revoked row that did not read
        back whole. A revoked row names no session, so its key is ``None``.

        A field that is missing or not a string reads as ``""``, so a caller that
        must keep that channel's session fenced can tell an unrecoverable identity.
        """
        self._read()

        def _field(raw: Any, name: str) -> str:
            value = raw.get(name) if isinstance(raw, dict) else None
            return value if isinstance(value, str) else ""

        bad_bindings = [
            (_field(raw, "session_key"), _field(raw, "anchor_ts"))
            for raw in (*self._quarantined.values(), *self._quarantined_threads.values())
        ]
        bad_revoked = [
            (None, _field(raw, "anchor_ts")) for raw in self._quarantined_revoked.values()
        ]
        return [*bad_bindings, *bad_revoked]

    def worker_conductor(self, worker_key: str) -> str:
        """The code-channel session that created *worker_key*, ``""`` when none.

        From the loaded snapshot only, like :meth:`session_keys`, and raising
        :class:`StoreUnavailable` on the same conditions.
        """
        if not self._loaded:
            raise StoreUnavailable("the code-channel store is not loaded")
        if self._load_failed:
            raise StoreUnavailable("the code-channel store could not be read")
        return self._workers.get(worker_key, "")

    def record_worker(self, worker_key: str, conductor_key: str) -> None:
        """Record that the code-channel session *conductor_key* created *worker_key*.

        Persisted before it is published (:class:`StoreWriteError` changes nothing).
        Refused on a store that failed to load: a write there would replace the
        unreadable file and every lineage it held.
        """
        if not worker_key or not conductor_key:
            raise ValueError("worker and conductor keys are required")
        with self._lock:
            self._ensure_loaded()
            if self._load_failed:
                raise StoreUnavailable("the code-channel store could not be read")
            if self._workers.get(worker_key) == conductor_key:
                return
            self._commit(workers={**self._workers, worker_key: conductor_key})

    def workers_of(self, conductor_key: str) -> list[str]:
        """Every worker key the store records as created by *conductor_key*."""
        self._read()
        return [w for w, c in self._workers.items() if c == conductor_key and conductor_key]

    # ── Restart resume ───────────────────────────────────────────────────

    def resume_record(self, key: str) -> dict[str, str] | None:
        """The restart-resume record for *key* (a slot key or ``notice:<channel>``)."""
        self._read()
        record = self._resume.get(key)
        return dict(record) if record is not None else None

    def record_resume(self, key: str, record: dict[str, str]) -> None:
        """Persist *record* for *key* before it is acted on (:class:`StoreWriteError`).

        Refused on a store that failed to load, like every other write here.
        """
        if not key or not all(isinstance(v, str) for v in record.values()):
            raise ValueError("a resume record is a non-empty key and string fields")
        with self._lock:
            self._ensure_loaded()
            if self._load_failed:
                raise StoreUnavailable("the code-channel store could not be read")
            if self._resume.get(key) == record:
                return
            self._commit(resume={**self._resume, key: dict(record)})

    def take_resume_prefix(self, prefix: str) -> dict[str, dict[str, str]]:
        """Remove and return every resume record whose key starts with *prefix*.

        One read and one write under the store lock, so a record written after
        this call is never among those taken.
        """
        if not prefix:
            raise ValueError("a prefix is required")
        with self._lock:
            self._ensure_loaded()
            if self._load_failed:
                raise StoreUnavailable("the code-channel store could not be read")
            taken = {k: dict(v) for k, v in self._resume.items() if k.startswith(prefix)}
            if taken:
                self._commit(resume={k: v for k, v in self._resume.items() if k not in taken})
            return taken

    def replace_resume_if(
        self, key: str, expected: dict[str, str], record: dict[str, str] | None
    ) -> bool:
        """Write *record* for *key* only if the stored one still equals *expected*.

        A *record* of ``None`` removes *key*'s record. The compare and the write
        happen under the store lock, so exactly one of two concurrent callers
        holding the same *expected* wins (a Resume press delivered twice). Returns
        whether this caller won.
        """
        with self._lock:
            self._ensure_loaded()
            if self._load_failed:
                raise StoreUnavailable("the code-channel store could not be read")
            if self._resume.get(key) != expected:
                return False
            if record is None:
                self._commit(resume={k: v for k, v in self._resume.items() if k != key})
            else:
                self._commit(resume={**self._resume, key: dict(record)})
            return True

    def put_binding(
        self,
        binding: Binding,
        *,
        admit: Callable[[], bool] | None = None,
        keep_revoked: bool = False,
    ) -> Binding | None:
        """Store *binding* unless the channel is already bound; returns the stored one.

        *admit*, asked under the lock right before the write, refuses it: None, and
        nothing written, when it answers False. *keep_revoked* refuses it the same way
        when the channel is revoked, so the write can never clear a revocation.
        """
        with self._lock:
            self._ensure_loaded()
            self._refuse_quarantined(binding.channel_id)
            existing = self._bindings.get(binding.channel_id)
            if existing is not None:
                return existing
            if keep_revoked and binding.channel_id in self._revoked:
                return None
            if admit is not None and not admit():
                return None
            stored = Binding(**{**asdict(binding), "created_at": binding.created_at or time.time()})
            self._commit(
                bindings={**self._bindings, binding.channel_id: stored},
                revoked=self._without_revoked(binding.channel_id),
            )
            return stored

    def drop_binding(self, channel_id: str) -> bool:
        """Unbind *channel_id* because Slack does not list us as its agent.

        The channel is remembered as revoked: a control its session posted
        before the unbind is still clickable, and an answer to it must be
        refused rather than read as coming from a channel that was never ours.
        """
        with self._lock:
            self._ensure_loaded()
            if channel_id not in self._bindings:
                return False
            old = self._bindings[channel_id]
            self._commit(
                bindings={k: v for k, v in self._bindings.items() if k != channel_id},
                revoked=_bounded_revoked(
                    {**self._revoked, channel_id: Revoked(time.time(), old.anchor_ts)}
                ),
            )
            return True

    def was_revoked(self, channel_id: str) -> bool:
        """Whether *channel_id* was a code channel this gateway has since unbound."""
        self._read()
        return channel_id in self._revoked

    def revoked(self, channel_id: str) -> Revoked | None:
        """The revocation record for *channel_id*, or None."""
        self._read()
        return self._revoked.get(channel_id)

    def revoked_anchor(self, thread_ts: str) -> bool:
        """Whether *thread_ts* is the anchor of a channel unbound by revocation."""
        self._read()
        return bool(thread_ts) and any(r.anchor_ts == thread_ts for r in self._revoked.values())

    def _without_revoked(self, channel_id: str) -> dict[str, Revoked] | None:
        if channel_id not in self._revoked:
            return None
        return {k: v for k, v in self._revoked.items() if k != channel_id}

    def replace_binding(
        self,
        binding: Binding,
        *,
        expected_session: str = "",
        admit: Callable[[], bool] | None = None,
    ) -> Binding | None:
        """Overwrite the channel's binding (its session was closed and remade).

        With *expected_session*, only while the stored binding still names that
        session; with *admit*, only while it answers True. Both are asked under the
        lock with the write: None, and nothing written, when the channel was unbound,
        revoked or rebound meanwhile, or *admit* refuses.
        """
        with self._lock:
            self._ensure_loaded()
            self._refuse_quarantined(binding.channel_id)
            if expected_session:
                current = self._bindings.get(binding.channel_id)
                if current is None or current.session_key != expected_session:
                    return None
            if admit is not None and not admit():
                return None
            stored = Binding(**{**asdict(binding), "created_at": binding.created_at or time.time()})
            self._commit(
                bindings={**self._bindings, binding.channel_id: stored},
                revoked=self._without_revoked(binding.channel_id),
            )
            return stored

    def update_binding(self, channel_id: str, **fields: Any) -> Binding | None:
        """Change some fields of a stored binding; None when the channel is unbound.

        Read, change and write happen under the store lock, so two updaters
        never lose each other's fields. ``channel_id`` itself cannot change, and
        an unknown field name is refused (``TypeError``) before anything is
        written.
        """
        unknown = set(fields) - (set(Binding.__dataclass_fields__) - {"channel_id"})
        if unknown:
            raise TypeError(f"unknown Binding field(s): {', '.join(sorted(unknown))}")
        with self._lock:
            self._ensure_loaded()
            existing = self._bindings.get(channel_id)
            if existing is None:
                return None
            stored = Binding(**{**asdict(existing), **fields})
            self._commit(bindings={**self._bindings, channel_id: stored})
            return stored

    # ── Conductor threads ────────────────────────────────────────────────

    def thread_bindings(self) -> list[Binding]:
        """Every Conductor thread's binding, ended ones included."""
        self._read()
        return list(self._thread_bindings.values())

    def loaded_thread_bindings(self) -> list[Binding] | None:
        """:meth:`thread_bindings` WITHOUT loading: ``None`` before :meth:`load`
        (the synchronous gates read that as "not a Conductor thread")."""
        if not self._loaded:
            return None
        return list(self._thread_bindings.values())

    def get_thread_binding(self, channel_id: str, anchor_ts: str) -> Binding | None:
        """The binding of the Conductor thread *anchor_ts* in *channel_id*, or None."""
        self._read()
        return self._thread_bindings.get(thread_key(channel_id, anchor_ts))

    def is_thread_quarantined(self, channel_id: str, anchor_ts: str) -> bool:
        """Whether that thread's row could not be read back (the thread is fenced)."""
        self._read()
        return thread_key(channel_id, anchor_ts) in self._quarantined_threads

    def put_thread_binding(self, binding: Binding) -> Binding:
        """Bind a Conductor thread, once; returns the stored binding.

        One way: a thread already bound keeps its first binding, ended or not,
        and this returns it unchanged. Refused (``ValueError``) for a record that
        is not a whole thread binding -- ``thread`` set, channel, workspace,
        anchor and session named, a known ``room`` -- and (:class:`StoreWriteError`)
        for a thread whose row is quarantined, an anchor that is a code channel's
        or a revoked one, or a store that could not be read.
        """
        if not (
            binding.thread is True
            and binding.channel_id
            and binding.team_id
            and binding.anchor_ts
            and binding.session_key
            and binding.room in THREAD_ROOMS
            and not binding.ended_at
        ):
            raise ValueError(
                "a Conductor thread binding needs its channel, team, anchor, session and room"
            )
        key = thread_key(binding.channel_id, binding.anchor_ts)
        with self._lock:
            self._ensure_loaded()
            if key in self._quarantined_threads:
                raise StoreWriteError(
                    f"conductor thread {key}: its row could not be read; refusing to bind it again"
                )
            existing = self._thread_bindings.get(key)
            if existing is not None:
                return existing
            if binding.channel_id in self._bindings or any(
                b.anchor_ts == binding.anchor_ts for b in self._bindings.values()
            ):
                raise StoreWriteError(f"conductor thread {key}: the channel is a code channel")
            if any(r.anchor_ts == binding.anchor_ts for r in self._revoked.values()):
                raise StoreWriteError(f"conductor thread {key}: the thread has ended")
            stored = Binding(**{**asdict(binding), "created_at": binding.created_at or time.time()})
            self._commit(thread_bindings={**self._thread_bindings, key: stored})
            return stored

    def move_thread_binding(self, channel_id: str, from_ts: str, to_ts: str) -> Binding:
        """Move a live Channel Conductor's binding from thread *from_ts* to *to_ts*.

        One commit: the row leaves its old key and is filed under the new one, so
        the thread it answers is always the one its anchor names. Refused
        (:class:`StoreWriteError`) unless *from_ts* holds a live ``channel_wide``
        binding, and for a target thread that is bound, quarantined, a code
        channel's anchor or a revoked one. A thread a dropped Channel Conductor
        answered last holds none of these, so the next one moves there.
        """
        old_key = thread_key(channel_id, from_ts)
        new_key = thread_key(channel_id, to_ts)
        with self._lock:
            self._ensure_loaded()
            existing = self._thread_bindings.get(old_key)
            if existing is None or not existing.channel_wide or existing.ended_at:
                raise StoreWriteError(f"channel conductor {old_key}: not a live channel conductor")
            if from_ts == to_ts:
                return existing
            if new_key in self._quarantined_threads or new_key in self._thread_bindings:
                raise StoreWriteError(f"channel conductor {new_key}: the thread is bound")
            if any(b.anchor_ts == to_ts for b in self._bindings.values()) or any(
                r.anchor_ts == to_ts for r in self._revoked.values()
            ):
                raise StoreWriteError(f"channel conductor {new_key}: the thread is fenced")
            moved = Binding(**{**asdict(existing), "anchor_ts": to_ts})
            threads = {k: v for k, v in self._thread_bindings.items() if k != old_key}
            self._commit(thread_bindings={**threads, new_key: moved})
            return moved

    def drop_channel_conductor(self, channel_id: str, anchor_ts: str) -> Binding | None:
        """Remove the Channel Conductor's row at *anchor_ts*; the removed row, or None.

        One commit. Its session key is retired, so a worker its session created
        stays a code-channel worker for good, and nothing goes into ``revoked``:
        the anchor is an ordinary thread of the channel again. None when that
        thread has no row; refused (:class:`StoreWriteError`) for a row that is
        not ``channel_wide``.
        """
        key = thread_key(channel_id, anchor_ts)
        with self._lock:
            self._ensure_loaded()
            existing = self._thread_bindings.get(key)
            if existing is None:
                return None
            if not existing.channel_wide:
                raise StoreWriteError(f"conductor thread {key}: not a channel conductor")
            self._commit(
                thread_bindings={k: v for k, v in self._thread_bindings.items() if k != key}
            )
            return existing

    def end_thread_binding(
        self, channel_id: str, anchor_ts: str, *, at: float | None = None
    ) -> Binding | None:
        """Stamp the Conductor thread ended (idempotent); None when it is not bound."""
        key = thread_key(channel_id, anchor_ts)
        with self._lock:
            self._ensure_loaded()
            existing = self._thread_bindings.get(key)
            if existing is None or existing.ended_at:
                return existing
            stored = Binding(**{**asdict(existing), "ended_at": at or time.time()})
            self._commit(thread_bindings={**self._thread_bindings, key: stored})
            return stored

    def prune_ended_threads(self, *, now: float | None = None) -> int:
        """Move threads ended over :data:`THREAD_ENDED_TTL_SECS` ago into ``revoked``.

        Their anchor stays fenced through ``revoked``'s anchor (:meth:`revoked_anchor`)
        and their session key is retired, so a worker the thread's session created
        stays a code-channel worker for good. A live thread is never pruned.
        Returns how many moved. shortcut: ``revoked`` keeps the newest
        :data:`MAX_REVOKED` entries, so a thread pushed out by that many newer
        endings answers as a plain thread again; give ended anchors their own
        unbounded set if an install ever ends that many.
        """
        moment = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            due = {
                key: b
                for key, b in self._thread_bindings.items()
                if b.ended_at and moment - b.ended_at >= THREAD_ENDED_TTL_SECS
            }
            if not due:
                return 0
            revoked = {
                **self._revoked,
                **{key: Revoked(b.ended_at, b.anchor_ts) for key, b in due.items()},
            }
            self._commit(
                thread_bindings={k: v for k, v in self._thread_bindings.items() if k not in due},
                revoked=_bounded_revoked(revoked),
            )
            return len(due)


_STORE: CodeChannelStore | None = None


def store() -> CodeChannelStore:
    """The process-wide store."""
    global _STORE
    if _STORE is None:
        _STORE = CodeChannelStore()
    return _STORE


def set_store(value: CodeChannelStore | None) -> None:
    """Replace the process-wide store (tests)."""
    global _STORE
    _STORE = value
