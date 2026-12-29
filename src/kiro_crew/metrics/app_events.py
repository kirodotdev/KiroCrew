"""App usage events: what an app's own ``telemetry`` block declares, counted by Kiro Crew.

=============================  ==============================================================
counter                        one increment per
=============================  ==============================================================
``kirocrew.app.event``         event an app reported that its manifest declares as a count
``kirocrew.app.amount``        event an app reported that its manifest declares as an amount;
                               adds the reported number (``unit`` from the manifest)
=============================  ==============================================================

**Where events come from.** An app writes its events, one JSON line each, to a file it
then publishes whole: it writes the file outside the inbox and renames it into
``<app data>/telemetry/inbox/<sequence>-<hex>.jsonl``. Any process the app runs can
publish there: its in-gateway backend, the stdio MCP server each chat starts, a worker
it spawned. The gateway drains every enabled app's inbox once a minute
(:func:`drain_once`), lowest sequence first::

    {"v": 2, "epoch": "<from consent.json>", "event": "run_started", "attrs": {"kind": "search"}}
    {"v": 2, "epoch": "<from consent.json>", "event": "run_credits", "amount": 12.5}

**Every value is closed by the app's manifest.** The event must be declared
(:mod:`kiro_crew.apps.telemetry_block`), or the line is dropped. Each declared
attribute is recorded as the app sent it when that is one of its declared values,
else as ``other``; an attribute the app did not send is ``other`` too, and one it
did not declare is dropped. So the exported keys and values of an app are the ones
its manifest lists, and nothing the app writes at run time can add one. The
manifest's lists are the app's own schema: they follow the same only-grows rule as
``schema_manifest.json``, which pins the keys Kiro Crew sets (``app`` as ``Entity``,
``event`` as ``Activity``, ``entity_version``, ``unit``) and not the app's.

**A private app counts nothing.** The ``app`` label is
:func:`feature_usage.app_public_id`, with the store-event catalog gate from
:mod:`kiro_crew.apps.store_origin`; unknown targets wait. An app with no public id (dev
mode, a personal local install) is private: it has no name a reader could group its events
under, so it is told ``recording: false`` and its inbox is deleted unread. A self-managed
app (``lifecycle: app``) is told ``false`` too in v1. Each app is told its own token
(:func:`_app_epoch`): the consent epoch bound to the app's exported name and to how often
that name moved under this epoch (``app_consent.publishing``). A move (dev mode and back,
an uninstall, another registry) voids that app's queued lines alone, so nothing queued
under one name is counted under another and every other app keeps its own. The token is
bound to the app's version and install time too (:func:`_install_of`): lines queued before
an update or a reinstall are dropped as ``old_epoch``, never counted under the new version.
An app whose install record did not read this scan keeps its last name and is left alone
until a scan reads it.

**Counted only under the consent it was written under.** Each pass writes
``telemetry/consent.json`` into the app's data folder: ``{"v": 2, "recording": true,
"epoch": "<token>"}`` while recording is on, ``{"v": 2, "recording": false}`` while it is
off. Every line carries the epoch its writer read (:mod:`kiro_crew.metrics.app_consent`):
a token for one consent snapshot (recording, export) that any change
of them, however brief, replaces. A pass counts only lines of the current epoch and
reads and discards the others without counting, so a line written while recording was off, while it could
not be exported, or while its app was sent as ``private``, is never counted under a
later consent. The check and the counter writes run under the epoch's lock, which the
provider takes to install or detach a recorder, so no withdrawal lands between them; a
hold covers at most :data:`ROWS_PER_HOLD` rows, and rows a moved epoch stopped go back.
While recording is off a pass deletes the whole inbox unread. While the recorder is
being rebuilt, or before a new epoch is issued, a pass changes nothing. The epoch is kept
in memory only: each gateway start issues a new one, so lines queued before a restart are
dropped as ``old_epoch`` (counted in the cap log).

**Only through the folder it checked.** The drain opens the app folder, its data
folder and the telemetry folder one inside the other, refusing a link or a
junction at each name, and holds them open for the pass. Every read, write, rename
and delete is relative to the telemetry folder's descriptor, so a folder swapped for a
link after the check cannot point any of them elsewhere. The drain runs on POSIX only:
on Windows no app event is counted in v1 (:func:`start`).

**Caps are counted.** What a cap drops (lines past a pass's allowance, bytes past a
file's size cap, over-long lines, series past the pass's bound, amounts past the pass's
total, lines of an old epoch, files that could not be read in
:data:`MAX_FILE_ATTEMPTS` passes) is counted and logged once per app per pass, as one
warning naming each cap and how much it dropped.

**Once only.** A file is renamed to a taken name (:data:`TAKEN_PREFIX`) before its lines
are recorded, and deleted after: one that cannot be taken is kept and counted by a later
pass, so no line is counted twice, and a taken file a pass left behind is never counted. Any read or take error keeps the file for the next
pass, up to :data:`MAX_FILE_ATTEMPTS` passes, then at most once per
:data:`SLOW_RETRY_PASSES` passes after failed attempts. A readable retry deferred for line
capacity goes first next pass; otherwise newer files get their budget first; a link, a FIFO or a device at a published
name is removed at once, and any other name once a second pass sees it. A file that would cross the pass's line cap waits for the next
pass whole, unless it is the pass's first. Nothing here reads a file's time: order is
the published sequence, and the retry bound is a count of passes. What the drain keeps
in memory per app (retry counts) is dropped at the first pass that does not drain the
app (uninstalled, disabled).

Every function here swallows its own failures after a debug log.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import errno
import functools
import hashlib
import itertools
import json
import logging
import math
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable, Generator, Iterable, Iterator, Mapping

from kiro_crew.apps.telemetry_block import UNITS
from kiro_crew.metrics import feature_usage, known_read, schema

logger = logging.getLogger(__name__)

APP_EVENT = "kirocrew.app.event"
APP_AMOUNT = "kirocrew.app.amount"

OTHER = "other"

#: The folder under an app's data directory, its consent file and its inbox.
TELEMETRY_DIR = "telemetry"
CONSENT = "consent.json"
INBOX = "inbox"
#: A published file's name: its sequence number (ASCII digits, compared as a number), a
#: dash, up to 32 lowercase hex the writer picks so two writers never collide, ``.jsonl``.
_INBOX_RE = re.compile(r"([0-9]{1,20})-([0-9a-f]{1,32})\.jsonl")
#: A file being counted is renamed to this prefix first; no published name starts with it.
TAKEN_PREFIX = ".taken-"
#: A read failing with one of these finds no regular file at the name: it never passes.
_NOT_A_FILE = frozenset({errno.ELOOP, errno.EISDIR, errno.ENOTDIR, errno.ENXIO, errno.EINVAL})

#: Most bytes read from one file; the rest of it is dropped.
MAX_FILE_BYTES = 4 * 1024 * 1024
#: Most files one pass reads for one app; the rest wait for the next pass. An app that
#: publishes one file per event keeps up at about four events a second.
MAX_FILES_PER_PASS = 256
#: Most published files an app's inbox keeps: past it a pass deletes the newest, unread,
#: and counts them (``inbox_full``), so an app publishing faster than the drain reads
#: does not grow the inbox past it (:func:`_published`). An app should stop publishing
#: while this many wait.
MAX_QUEUED_FILES = 2048
#: Most names in one scan window (two when the queue is full); a wipe uses one.
#: An inbox an app filled with names costs a bounded pass; later passes see the rest.
MAX_NAMES_SCANNED = 4096
#: Passes a file may fail before retries slow down; only the queue cap evicts it.
MAX_FILE_ATTEMPTS = 30
#: Cooldown per unread file; at most one due retry follows the normal file budget.
SLOW_RETRY_PASSES = 10
#: Most lines one pass reads for one app; files past it wait for the next pass, and the
#: lines of a file past it are dropped.
MAX_LINES_PER_PASS = 5000
#: Rows recorded per hold of the epoch lock, so a config write on the event loop waits for
#: at most this many counter writes.
ROWS_PER_HOLD = 64
#: Longest line counted; a longer one is dropped.
MAX_LINE_BYTES = 4096
#: Largest amount one line may add; a larger one is dropped as not a real reading.
MAX_AMOUNT = 1e6
#: Most distinct (event, attributes) shapes this process records for one app, over all
#: its passes, so one app cannot crowd the shared instruments' series out for the others;
#: later lines that would add another shape are dropped. Kept while the app is installed
#: (a disable keeps it, :func:`_prune`) and until the gateway restarts.
MAX_SERIES_PER_APP = 500
#: Most one pass adds for one app over all its amount lines, whatever their units.
MAX_AMOUNT_PER_PASS = 1e6

#: The drain's cadence, and the wait before the first pass after gateway start.
DRAIN_INTERVAL_SECS = 60.0
FIRST_DRAIN_DELAY_SECS = 30.0

#: Strong reference to the running task (the loop holds tasks weakly).
_TASK: "asyncio.Task[None] | None" = None  # process-cache-ok: only keeps the task alive, never read
#: Failed reads per file, or negative slow-retry cooldowns; only files still there, and only
#: inboxes still drained (:func:`_prune`).
_ATTEMPTS: dict[str, dict[str, int]] = {}  # process-cache-ok: pruned each pass and per app
#: Repeatedly unread files, by inbox; retried slowly. Pruned the same way.
_GAVE_UP: dict[str, set[str]] = {}  # process-cache-ok: pruned each pass and per app
#: One due retry deferred by line capacity; it goes first next pass.
_DEFERRED: dict[str, str] = {}  # process-cache-ok: pruned per inbox and per app
#: Names no app publishes, by inbox, seen by the last pass; deleted when the next sees them.
_STRAYS: dict[str, set[str]] = {}  # process-cache-ok: pruned each pass and per app
#: The shapes recorded per app, by inbox: at most :data:`MAX_SERIES_PER_APP` each.
_SHAPES: dict[str, set[str]] = {}  # process-cache-ok: bounded per app, pruned per app
#: Parsed specs by the SHA-256 of the block's JSON text, so an unchanged manifest is
#: parsed once. The key is a fixed 64 characters and a value is a bounded spec or
#: ``None``, so a refused block of any size is not kept.
_SPECS: dict[str, Any] = {}  # process-cache-ok: keyed by the block's hash, a hit is the same parse


def _spec_of(block: Any) -> Any:
    """The parsed ``telemetry`` block, or ``None`` when it is absent or refused."""
    from kiro_crew.apps import telemetry_block

    try:
        key = hashlib.sha256(json.dumps(block, sort_keys=True).encode()).hexdigest()
    except (TypeError, ValueError, RecursionError):
        return None
    if key not in _SPECS:
        if len(_SPECS) > 256:
            _SPECS.clear()
        _SPECS[key] = telemetry_block.parse(block)[0]
    return _SPECS[key]


def _app_epoch(epoch: str, label: str, moves: int, install: tuple[str, ...], spec: Any) -> str:
    """The epoch an app is told and its lines must carry: the consent epoch bound to the
    name its points go out under, to how often that name moved (``app_consent``), to the
    install that is told it (*install*, :func:`_install_of`) and to the declaration its rows
    are read against (*spec*). A move (dev mode and back, an uninstall, another registry, a
    an update, a reinstall or a changed ``telemetry`` block (a same-version
    update, an edit of ``app.json``) changes this app's token alone, so only its queued
    lines stop counting (``old_epoch``) and every other app's still do."""
    text = "\0".join((epoch, label, str(moves), *install))
    return hashlib.sha256(f"{text}\0{_spec_key(spec)}".encode()).hexdigest()[:16]


def _spec_key(spec: Any) -> str:
    """The parsed declaration in one canonical form (sorted, so the same in every process)."""
    events = getattr(spec, "events", None) or {}
    body = [
        [
            name,
            event.unit,
            sorted([key, sorted(values)] for key, values in event.attributes.items()),
        ]
        for name, event in sorted(events.items())
    ]
    return json.dumps(body, separators=(",", ":"))


#: What :func:`_install_of` returns for an app updated on disk whose new version no scan has
#: published yet (compared by identity): it is told ``recording: false`` meanwhile, so the
#: new install queues nothing under a token the next scan voids.
_UPDATING: tuple[str, ...] = ("",) * 4


def _install_of(app: str) -> tuple[str, ...] | None:
    """Which install a token is told to: *app*'s exported version (the label its rows are
    counted under), its installed version as recorded (a pre-release app's update moves it
    too), its ``installedAt`` and recorded ``sourceCommit`` (not ``updatedAt``, which enable,
    disable and a grant approval also write). Reads the record from disk, without the consent check.
    ``None`` while a record is there and does not read, is disabled, or is in dev mode under
    a published public version (private once a scan reads it): which install it is cannot be
    told, so the caller leaves the files and the last token alone. With no record at all the
    recorded parts are empty."""
    from kiro_crew.apps.manager import _read_installed

    # Read at the start of each pass and again once each file is taken (:func:`_drain_file`):
    # an update, a reinstall or a disable since the token was told stops that file's rows.
    try:  # any failure is "not known now": the caller keeps the files, never strands one
        meta = _read_installed(app, check_consent=False)
        if getattr(meta, "enabled", True) is False:
            return None
        if meta is None and _record_present(app):
            return None
        version, installed_at = getattr(meta, "version", ""), getattr(meta, "installedAt", "")
        version = version if isinstance(version, str) else ""
        exported = feature_usage.app_public_version(app)
        if getattr(meta, "dev", False) and exported != feature_usage.APP_PRIVATE:
            return None  # dev mode written, the scan that makes it private not yet published
        if (
            _version_from_record(app, meta)
            and exported not in (feature_usage.APP_PRIVATE, OTHER)
            and exported != version
        ):
            # Updated on disk since the last scan published its version: the new install
            # would be told a token its rows count under the old label. It waits a scan.
            return _UPDATING
        # shortcut: only the recorded commit marks an update (enable, disable and grant
        # approvals rewrite ``updatedAt``), so a same-version update with no recorded
        # commit (a non-git source) keeps queued rows; use a persisted install
        # generation if that must void them too.
        commit = getattr(meta, "sourceCommit", "")
        return (exported, version) + tuple(
            value if isinstance(value, str) else "" for value in (installed_at, commit)
        )
    except Exception:
        logger.debug("app telemetry: install of %s not read", app, exc_info=True)
        return None


def _version_from_record(app: str, meta: object) -> bool:
    """Whether the scan publishes *app*'s version from this record (``public_app_ids``): a
    store record that is not dev mode, for a name no built-in ships. Only then is a
    mismatch an update the next scan will publish."""
    from kiro_crew.apps.store_origin import _shipped_builtin_ids

    return (
        getattr(meta, "origin", None) == "registry"
        and not getattr(meta, "dev", False)
        and app not in dict(_shipped_builtin_ids())
    )


def _record_present(app: str) -> bool:
    """Whether *app*'s install record is on disk (read or not); true when that cannot be
    told, so a stat error leaves the files alone too."""
    from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir

    try:
        return known_read.maybe_there(app_dir(app) / INSTALLED_META_FILENAME)
    except ValueError:
        return True


def _label(app: object) -> str | None:
    """*app*'s exported ``Entity``, or ``None`` for a private app (no point may carry it).

    A label the recorder would rewrite is private, so two apps never share a redacted id.
    """
    if not isinstance(app, str):
        return None
    ids = feature_usage._public_app_ids  # one map for every read: a refresh swaps it whole
    if app not in ids or app in getattr(ids, "event_private", ()):  # no public id, or gated
        return None  # a personal (local-install) app included: not counted in v1
    # A public id by lookup, even one spelled ``private`` or ``other``. On the drain's two
    # metrics that is no clash: a private app or a non-string one records no point, so an
    # ``Entity`` of ``private`` or ``other`` there is always the store app so named.
    return _safe_label(feature_usage.app_public_id(app, ids))


@functools.lru_cache(maxsize=1024)
def _safe_label(label: str) -> str | None:
    """Bounded pure verdict cache: repeated labels need no guard work under the epoch lock."""
    return label if schema.validate_attrs({"app": label})["app"] == label else None


def _folded(declared: Mapping[str, frozenset[str]], attrs: object) -> dict[str, str]:
    """Each declared key as the app sent it when that value is declared, else ``other``."""
    sent = attrs if isinstance(attrs, dict) else {}
    out: dict[str, str] = {}
    for key, values in declared.items():
        value = sent.get(key)
        if isinstance(value, bool):
            value = "true" if value else "false"
        out[key] = value if isinstance(value, str) and value in values else OTHER
    return out


def record_app_event(
    app: object, spec: Any, event: object, attrs: object = None, *, recorder: Any = None
) -> bool:
    """Count one *event* of *app* under its declared *spec*; whether a point was recorded.

    *recorder* is the one to record into (the drain passes the recorder its consent was
    read with); ``None`` is the live one.
    """
    try:
        declared = spec.events.get(event) if spec is not None and isinstance(event, str) else None
        if declared is None or declared.unit:
            return False
        label = _label(app)
        if label is None:
            return False
        if recorder is None:
            from kiro_crew.metrics.provider import get_recorder

            recorder = get_recorder()
        if not recorder.enabled:
            return False
        point: dict[str, str | int | bool | float] = {
            "app": label,
            "entity_version": feature_usage.app_public_version(app),
            "event": str(event),
        }
        # The declared keys are the app's schema (its manifest), not this module's.
        point.update(_folded(declared.attributes, attrs))
        recorder.counter(APP_EVENT, attrs=point)
        return True
    except Exception:  # telemetry must never break the measured path
        logger.debug("app event emit failed", exc_info=True)
        return False


def record_app_amount(
    app: object,
    spec: Any,
    event: object,
    amount: object,
    attrs: object = None,
    *,
    recorder: Any = None,
) -> bool:
    """Add *amount* for one *event* of *app* under its declared *spec*; whether it was added.

    Zero, negative, non-finite and implausibly large amounts add nothing. *recorder* is
    as for :func:`record_app_event`.
    """
    try:
        declared = spec.events.get(event) if spec is not None and isinstance(event, str) else None
        if declared is None or not declared.unit:
            return False
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            return False
        if not 0 < amount <= MAX_AMOUNT or not math.isfinite(amount):
            return False
        label = _label(app)
        if label is None:
            return False
        if recorder is None:
            from kiro_crew.metrics.provider import get_recorder

            recorder = get_recorder()
        if not recorder.enabled:
            return False
        point: dict[str, str | int | bool | float] = {
            "app": label,
            "entity_version": feature_usage.app_public_version(app),
            "event": str(event),
            "unit": declared.unit if declared.unit in UNITS else OTHER,
        }
        # The declared keys are the app's schema (its manifest), not this module's.
        point.update(_folded(declared.attributes, attrs))
        recorder.counter(APP_AMOUNT, amount, attrs=point)
        return True
    except Exception:  # telemetry must never break the measured path
        logger.debug("app amount emit failed", exc_info=True)
        return False


# -- the inbox drain ------------------------------------------------------------


class _Folder:
    """A folder of the app, reached only through the pin :func:`_opened` holds. Every call
    is relative to the pinned descriptor, so a name re-resolved after the check cannot lead
    elsewhere. POSIX only: the drain does not run on Windows in v1 (:func:`start`).
    """

    def __init__(self, pin: Any) -> None:
        self.pin = pin
        #: The folder's path, for messages; never opened by.
        self.key = str(pin.path)

    def lstat(self, name: str) -> os.stat_result:
        return os.stat(name, dir_fd=self.pin.fileno(), follow_symlinks=False)

    def iter_names(self) -> Generator[tuple[str, bool], None, None]:
        """Each name in the folder, as listed, unsorted, and whether it is a folder (the
        listing's own type, no extra call per name)."""
        with os.scandir(self.pin.fileno()) as entries:
            for e in entries:
                yield e.name, e.is_dir(follow_symlinks=False)

    def unlink(self, name: str) -> None:
        self.pin.unlink(name)

    def rename(self, src: str, dst: str) -> None:
        fd = self.pin.fileno()
        os.rename(src, dst, src_dir_fd=fd, dst_dir_fd=fd)

    def open_read(self, name: str) -> int:
        """A read descriptor for *name*, refusing a link at it; non-blocking, so a FIFO
        the app put there cannot hold the drain thread."""
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        return os.open(name, flags, dir_fd=self.pin.fileno())

    def write_text(self, name: str, text: str | bytes) -> None:
        from kiro_crew.atomic_write import atomic_write_at

        atomic_write_at(self.pin.fileno(), name, text, mode=0o600)


class _Pass:
    """One app's pass: the app's series (kept across passes), the amount it added, what its
    caps dropped."""

    def __init__(self) -> None:
        self.shapes: set[str] = set()  # the app's own set from _SHAPES once the inbox is open
        self.added = 0.0
        self.read = 0
        self.dropped: collections.Counter[str] = collections.Counter()

    def report(self, app: str) -> None:
        """Log what the caps dropped, once for the pass; nothing when they dropped nothing."""
        if self.dropped:
            logger.warning(
                "app %s telemetry: caps dropped %s this pass",
                app,
                ", ".join(f"{k}={v}" for k, v in sorted(self.dropped.items())),
            )


def _read(
    folder: _Folder, name: str, limit: int, dropped: "collections.Counter[str] | None" = None
) -> bytes:
    """Up to *limit* bytes of the regular file *name*; the bytes past it are counted in
    *dropped* as ``bytes_over_cap``."""
    fd = folder.open_read(name)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", name)
        if dropped is not None and info.st_size > limit:
            dropped["bytes_over_cap"] += info.st_size - limit
        chunks: list[bytes] = []
        left = limit
        while left > 0:
            chunk = os.read(fd, min(left, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _parse_lines(
    raw: bytes, limit: int | None = None, dropped: "collections.Counter[str] | None" = None
) -> tuple[list[dict[str, Any]], int, list[bytes]]:
    """The valid rows among the first *limit* lines (all when ``None``), how many lines
    were looked at, and each row's line as written (so a row put back is the bytes already
    checked): a line that is not a row still uses up the limit, so garbage cannot
    make a pass parse without bound. Only the first *limit* lines are split off; the
    lines past them, and lines over :data:`MAX_LINE_BYTES`, are counted in *dropped*."""
    parts = raw.split(b"\n") if limit is None else raw.split(b"\n", max(limit, 0))
    if parts and not parts[-1]:
        parts.pop()  # the end of the last line, not a line
    lines = parts if limit is None else parts[: max(limit, 0)]
    if dropped is not None and len(parts) > len(lines):
        rest = parts[-1]
        dropped["lines_over_cap"] += rest.count(b"\n") + (0 if rest.endswith(b"\n") else 1)
    out: list[dict[str, Any]] = []
    raws: list[bytes] = []
    for line in lines:
        if not line.strip():
            continue
        if len(line) > MAX_LINE_BYTES:
            if dropped is not None:
                dropped["long_lines"] += 1
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):  # RecursionError: nested past the decoder's depth
            continue
        if not isinstance(row, dict) or row.get("v") != 2 or not isinstance(row.get("epoch"), str):
            continue
        out.append(row)
        raws.append(line)
    return out, len(lines), raws


def _write_consent(folder: _Folder, epoch: str | None) -> None:
    """Write the consent file on every pass, changed or not: its age tells an app whether a
    drain still runs, so an app can stop writing once it is older than a few passes. The
    epoch goes with ``true`` only."""
    body: dict[str, Any] = {"v": 2, "recording": epoch is not None}
    if epoch is not None:
        body["epoch"] = epoch
    folder.write_text(CONSENT, json.dumps(body, separators=(",", ":")))


def _write_consent_quietly(folder: _Folder, epoch: str | None) -> bool:
    try:
        _write_consent(folder, epoch)
        return True
    except OSError:
        # Off: the inbox is still deleted unread. On: the next pass tries again.
        logger.debug("app telemetry consent not written", exc_info=True)
        return False


def _published(inbox: _Folder, run: _Pass) -> list[str]:
    """The published files to try this pass, lowest sequence first: at most
    :data:`MAX_FILES_PER_PASS`, plus one due slow retry. One window holds at most
    :data:`MAX_NAMES_SCANNED` names; a full queue also scans a second window, never the
    whole inbox. What is kept for a file is dropped once it is gone. Past
    :data:`MAX_QUEUED_FILES`, evict given-up files oldest first, then ordinary files newest
    first (``inbox_full``). Slow retries cannot occupy every queue slot and discard new work.

    shortcut: an app publishing faster than that (thousands of files a pass) still grows
    its inbox, as it can grow any file in its data folder; cap the data folder's size if
    that matters."""
    key = inbox.key
    gave_up, tries = _GAVE_UP.get(key, set()), _ATTEMPTS.get(key, {})
    strays = _STRAYS.get(key, set())
    still_gave_up: set[str] = set()
    still_tried: set[str] = set()
    still_strays: set[str] = set()

    def candidates(listed: Iterator[tuple[str, bool]]) -> Iterator[tuple[int, str]]:
        for name, is_dir in itertools.islice(listed, MAX_NAMES_SCANNED):
            if is_dir:
                _rmdir_quietly(inbox, name)  # an empty folder; a full one is the app's to clear
                continue
            match = _INBOX_RE.fullmatch(name)
            if match is None:
                # A taken file a pass left goes now: a gateway that stopped while it counted
                # it may have counted part of it, so its rows are lost, never counted twice
                # (``taken_left``, an upper bound: a file counted whole whose delete failed
                # counts there too). Any other name no app publishes is never read either; it
                # goes once a pass saw it before, so a temp file an app is writing in the
                # inbox (whole in milliseconds) is not deleted under it, and junk cannot hold
                # the window for good.
                if name.startswith(TAKEN_PREFIX):
                    if _unlink_quietly(inbox, name):
                        run.dropped["taken_left"] += 1
                elif name in strays:
                    _unlink_quietly(inbox, name)
                else:
                    still_strays.add(name)
                continue
            if name in gave_up:
                still_gave_up.add(name)
                tries[name] = tries.get(name, -SLOW_RETRY_PASSES) + 1
            if name in tries:
                still_tried.add(name)
            yield int(match.group(1)), name

    listed = inbox.iter_names()
    queued = sorted(candidates(listed))  # at most MAX_NAMES_SCANNED
    if len(queued) >= MAX_QUEUED_FILES:
        queued = sorted(queued + list(candidates(listed)))  # at most two scan windows
    # Give readable work room: oldest slow retries leave before any ordinary file.
    # If more must go, discard the newest ordinary files, preserving their sequence order.
    overflow = [item for item in queued if item[1] in gave_up] + [
        item for item in reversed(queued) if item[1] not in gave_up
    ]
    overflow = overflow[: max(0, len(queued) - MAX_QUEUED_FILES)]
    evicted = {name for _, name in overflow}
    for _, name in overflow:
        removed = _unlink_quietly(inbox, name)
        if removed:
            run.dropped["inbox_full"] += 1
        if removed is not False:
            still_tried.discard(name)
            still_gave_up.discard(name)
    queued = [item for item in queued if item[1] not in evicted]
    out = [name for _, name in queued[:MAX_QUEUED_FILES] if name not in gave_up]
    out = out[:MAX_FILES_PER_PASS]
    # Normally newer files get their budget first. A due retry deferred for line
    # capacity goes first next pass, so a recovered batch can use the first-file exception.
    due = [name for _, name in queued[:MAX_QUEUED_FILES] if name in gave_up and tries[name] >= 0]
    deferred = _DEFERRED.get(key)
    if deferred not in due:
        _DEFERRED.pop(key, None)
    if due:
        if deferred is not None and deferred in due:
            out.insert(0, deferred)
        else:
            out.append(max(due, key=lambda candidate: tries[candidate]))
    if strays or still_strays:
        _STRAYS[key] = still_strays
    if gave_up:
        _GAVE_UP[key] = still_gave_up
    if tries:
        _ATTEMPTS[key] = {name: tries[name] for name in still_tried}
    return out


def _wipe(inbox: _Folder) -> None:
    """Delete every file in the inbox, unread. A file that cannot be deleted waits: its
    lines carry an epoch that is not current, so a later pass deletes it unread too."""
    try:
        for name, is_dir in itertools.islice(inbox.iter_names(), MAX_NAMES_SCANNED):
            if is_dir:
                _rmdir_quietly(inbox, name)
                continue
            try:
                inbox.unlink(name)
            except FileNotFoundError:
                continue
            except OSError:
                logger.debug("app telemetry file not deleted", exc_info=True)
    except OSError:
        logger.debug("app telemetry inbox not listed", exc_info=True)


def _unlink_quietly(folder: _Folder, name: str) -> bool | None:
    """True when this call removed *name*, ``None`` when it was already gone (nothing to
    count), False when the delete failed (it is still there)."""
    try:
        folder.unlink(name)
        return True
    except FileNotFoundError:
        return None
    except OSError:
        logger.debug("app telemetry file not deleted", exc_info=True)
        return False


def _rmdir_quietly(folder: _Folder, name: str) -> None:
    try:
        folder.pin.rmdir(name)
    except OSError:
        pass  # not empty, or gone: it is not a file the drain reads


def _line_count(raw: bytes) -> int:
    return raw.count(b"\n") + (1 if raw and not raw.endswith(b"\n") else 0)


def _failed(app_key: str, name: str, run: _Pass) -> None:
    """Count a failed read or take; repeatedly unread files retry at a lower rate.

    Negative attempt counts are cooldowns in passes, never deletion deadlines.
    """
    tries = _ATTEMPTS.setdefault(app_key, {})
    _DEFERRED.pop(app_key, None)
    if name in _GAVE_UP.get(app_key, ()):
        tries[name] = -SLOW_RETRY_PASSES
        return
    tries[name] = tries.get(name, 0) + 1
    if tries[name] < MAX_FILE_ATTEMPTS:
        return
    tries[name] = -SLOW_RETRY_PASSES
    run.dropped["files_unreadable"] += 1
    _GAVE_UP.setdefault(app_key, set()).add(name)


def _recording_off() -> bool:
    """Whether recording is known to be off now (:func:`_recording_state`); false while it
    is on or cannot be told (a failed read included: it never raises, so one stopped app
    cannot cost a pass the apps after it)."""
    try:
        state = _recording_state()
    except Exception:
        logger.debug("app telemetry recording state not read", exc_info=True)
        return False
    return state is not None and not state[0]


def _recording_state() -> tuple[bool, str, int, Any] | None:
    """Whether recording is on, the epoch, the generation of the live recorder and that
    recorder: a pass records into it alone. ``None`` while the epoch is stale, unknown or
    not yet issued, or no recorder is live: a pass then changes nothing. Consent on with
    a build that cannot record (rebuilding, no SDK, a failed start) is ``None`` too: it is
    not a withdrawal, so the files wait (bounded by the queue cap) instead of going."""
    from kiro_crew.metrics import app_consent, provider

    provider.get_recorder()  # builds the first recorder, or schedules a due recheck
    app_consent.refresh()
    with provider._lock:  # one snapshot: installs and detaches move both under this lock
        recorder = provider._recorder
        building = provider._check_in_flight
        state = app_consent.current()
        recording = app_consent.live_recording()
    if recorder is None:
        return None
    if state is None:
        # No epoch to count under; an off still reaches the apps and clears the inbox.
        return (False, "", 0, recorder) if recording is False else None
    epoch, snapshot, generation = state
    recording = snapshot[0] is True
    if recording and not recorder.enabled:
        # Rebuilding, or a build that could not start the SDK under consent: not a
        # withdrawal, so nothing is told or deleted; the files wait under the queue cap.
        logger.debug(
            "app telemetry pass skipped: the recorder cannot record (building=%s)", building
        )
        return None
    return recording, epoch, generation, recorder


def _drain_file(
    app: str,
    spec: Any,
    inbox: _Folder,
    name: str,
    run: _Pass,
    state: tuple[bool, str, int, Any],
    named: tuple[str, int],
    install: tuple[str, ...],
    token: str,
) -> int:
    """Count the rows of one published file under *state*'s epoch, *app*'s name and move
    count (*named*) and the install it was told to (*install*), whose rows must carry
    *token* (:func:`_app_epoch`, made once per pass); the points recorded. A row is labelled with the version its token names: an update that
    lands meanwhile stops the file, so no row is counted under the new version.

    The file is renamed to a taken name first, so it is counted once: a file that cannot be
    taken is kept and not counted. Its rows are then
    recorded under the epoch lock, with no file I/O inside, so no consent change lands
    between the check and the counter writes and a waiting withdrawal waits only for them.
    When the epoch moved, the file goes back for the next pass."""
    from kiro_crew.metrics import app_consent

    _, epoch, generation, recorder = state
    cut: collections.Counter[str] = collections.Counter()
    try:
        raw = _read(inbox, name, MAX_FILE_BYTES, cut)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        if exc.errno in _NOT_A_FILE:  # a link, a FIFO, a device: it will never read
            removed = _unlink_quietly(inbox, name)
            if removed:
                run.dropped["not_a_file"] += 1
            elif removed is False:
                _GAVE_UP.setdefault(inbox.key, set()).add(name)  # slow retry; holds its place
                _failed(inbox.key, name, run)
        else:
            _failed(inbox.key, name, run)  # kept: a read error that may pass
        return 0
    budget = MAX_LINES_PER_PASS - run.read
    if run.read and _line_count(raw) > budget:
        raise _Moved()  # it fits a later pass whole: it waits, unread
    rows, lines, raws = _parse_lines(raw, budget, cut)
    taken = TAKEN_PREFIX + name
    try:
        inbox.rename(name, taken)
    except FileNotFoundError:
        return 0
    except OSError:
        _failed(inbox.key, name, run)
        return 0
    _ATTEMPTS.get(inbox.key, {}).pop(name, None)
    _GAVE_UP.get(inbox.key, set()).discard(name)
    if _DEFERRED.get(inbox.key) == name:
        _DEFERRED.pop(inbox.key, None)
    # The install record is read again once each file is taken, outside the epoch lock: an
    # update or reinstall since the token was told voids the rows (old_epoch); a record that
    # does not read now, or an owner's disable, puts the file back and ends the pass (it waits).
    # shortcut: the declaration is not re-read per file; one changed at the same version
    # mid-pass counts this pass's rows under the block they were told and validated against,
    # and the next pass's token (``_spec_key``) voids the rest. Re-read it here if a count
    # must stop inside the pass.
    install_now = _install_of(app)
    unknown = install_now is None
    same_install = install_now == install
    recorded = done = 0
    while done < len(rows):
        with app_consent.held(epoch, generation) as current:
            # Names and versions are published under the same lock, so neither can move
            # inside it: a row is labelled with the version its token was told for.
            # shortcut: an update landing on disk while one file is counted is not re-read
            # (a disk read under the epoch lock); the next pass's token voids its rows.
            if (
                not current
                or not same_install
                or not feature_usage.app_identity_known(app)  # unknown since the pass began
                or (_label(app), app_consent.name_moves_held(app)) != named
                or feature_usage.app_public_version(app) != install[0]
            ):
                break
            for row in rows[done : done + ROWS_PER_HOLD]:
                if row["epoch"] != token:
                    run.dropped["old_epoch"] += 1
                    continue
                try:
                    recorded += _count_row(app, spec, row, run, recorder)
                except Exception:  # one odd row must not cost the file's other rows
                    logger.debug("app telemetry row skipped", exc_info=True)
        done += ROWS_PER_HOLD
    if done < len(rows):
        # A name that cannot be told now has not moved: its rows wait for a read that can.
        moves = app_consent.name_moves(app)
        still = (
            app_consent.may_count(epoch)
            and (same_install or unknown)
            and (
                not feature_usage.app_identity_known(app)
                or (
                    (_label(app), moves) == named
                    and feature_usage.app_public_version(app) == install[0]
                )
            )
        )
        if not _put_back(inbox, name, taken, raws[done:], done == 0, still, run):
            run.dropped.update(cut)  # what the read cut is gone with the file as it was
        raise _Moved(recorded)
    _unlink_quietly(inbox, taken)  # a taken file left here is removed by a later pass
    run.read += lines
    run.dropped.update(cut)
    return recorded


def _put_back(
    inbox: _Folder,
    name: str,
    taken: str,
    rest: list[bytes],
    whole: bool,
    still: bool,
    run: _Pass,
) -> bool:
    """The recorder, the epoch or the app's name moved before the rows of a taken file were
    all recorded. When the epoch or the name moved (*still* is false), the rows not recorded
    can never count: they go now, as an old epoch. Otherwise (a rebuild under the same
    consent) the file goes back under its own
    name, *whole* or only the lines of the rows not recorded yet, as written (re-encoding
    could grow a line past :data:`MAX_LINE_BYTES`), for the next pass to count; a whole file
    whose rename back fails is written back from its rows the same way. Rows that
    cannot be put back are counted as dropped (``rows_not_put_back``): the taken file a later
    pass removes is never counted, since part of it may have been. Whether the file went
    back whole, so a later pass reads (and counts the caps of) all of it again."""
    if not still:
        run.dropped["old_epoch"] += len(rest)
        _unlink_quietly(inbox, taken)
        return False
    try:
        if whole:
            try:
                inbox.rename(taken, name)
                return True
            except FileNotFoundError:
                raise
            except OSError:
                logger.debug("app telemetry file not renamed back; writing it", exc_info=True)
        inbox.write_text(name, b"".join(line + b"\n" for line in rest))
        _unlink_quietly(inbox, taken)
    except OSError:
        run.dropped["rows_not_put_back"] += len(rest)
        logger.debug("app telemetry rows not put back", exc_info=True)
    return False


class _Moved(Exception):
    """The epoch moved during the pass, or the next file fits only a later one: what is left
    waits for the next pass. *recorded* is what the file had counted before it stopped."""

    def __init__(self, recorded: int = 0) -> None:
        super().__init__(recorded)
        self.recorded = recorded


def _count_row(app: str, spec: Any, row: dict[str, Any], run: _Pass, recorder: Any) -> int:
    """Record one row within the pass's series and amount bounds; 1 when recorded."""
    event = row.get("event")
    declared = spec.events.get(event) if isinstance(event, str) else None
    if declared is None:
        return 0
    # The series the point lands in, as it is recorded: the instrument, the app's label and
    # version (an update or a name move is a new series), the event, its unit and attributes.
    shape = json.dumps(
        [
            bool(declared.unit),
            _label(app),
            feature_usage.app_public_version(app),
            event,
            declared.unit,
            _folded(declared.attributes, row.get("attrs")),
        ],
        sort_keys=True,
    )
    amount: float | None = None
    if "amount" in row:
        raw = row["amount"]
        # Range-checked before float(): a huge JSON integer compares exactly, never overflows.
        # Checked before the caps, so a row dropped as not a reading is not counted as capped.
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return 0
        if not 0 < raw <= MAX_AMOUNT:
            return 0
        amount = float(raw)
    if shape not in run.shapes and len(run.shapes) >= MAX_SERIES_PER_APP:
        run.dropped["series_over_cap"] += 1
        return 0
    if amount is not None:
        if run.added + amount > MAX_AMOUNT_PER_PASS:
            run.dropped["amounts_over_cap"] += 1
            return 0
        ok = record_app_amount(app, spec, event, row["amount"], row.get("attrs"), recorder=recorder)
        if ok:
            run.added += amount
    else:
        ok = record_app_event(app, spec, event, row.get("attrs"), recorder=recorder)
    if ok:
        run.shapes.add(shape)
    return int(ok)


@contextlib.contextmanager
def _opened(
    data_dir: Path, app_root: Path | None, create: bool
) -> Iterator[tuple[_Folder, _Folder | None] | None]:
    """The app's telemetry folder and its inbox, opened through every folder from
    *app_root* down, or ``None`` when a link, a junction or a file sits at one of their
    names (or *data_dir* is not inside *app_root*). Each folder is held open until the
    block ends. The inbox is ``None`` when it is missing and *create* is false.

    The telemetry folder and the inbox are made, relative to the held folder above, when
    *create* asks.
    """
    from kiro_crew import platform_compat

    start = Path(app_root) if app_root is not None else Path(data_dir)
    try:
        parts = Path(data_dir).relative_to(start).parts
    except ValueError:
        yield None
        return
    if any(p in ("", ".", "..") for p in parts):
        yield None
        return
    with contextlib.ExitStack() as held:
        try:
            pin = held.enter_context(
                platform_compat.PinnedDirectory(platform_compat.pin_directory(start), str(start))
            )
        except OSError:
            yield None
            return
        telemetry: _Folder | None = None
        for part in (*parts, TELEMETRY_DIR, INBOX):
            made = part in (TELEMETRY_DIR, INBOX)
            child = pin.child_if_real_dir(part)
            if child is None and made and create:
                _mkdir(pin, part)  # a link or a file at the name stays, and is refused below
                child = pin.child_if_real_dir(part)
            if child is None:
                if part == INBOX and telemetry is not None and not create:
                    yield telemetry, None
                    return
                yield None
                return
            pin = held.enter_context(child)
            if part == TELEMETRY_DIR:
                telemetry = _Folder(pin)
        assert telemetry is not None
        yield telemetry, _Folder(pin)


def _mkdir(pin: Any, name: str) -> None:
    try:
        os.mkdir(name, 0o700, dir_fd=pin.fileno())
    except FileExistsError:
        pass


def drain_app(
    app: str,
    data_dir: Path,
    spec: Any,
    *,
    app_root: Path | None = None,
) -> int:
    """Count the published inbox files of *app* once; the points recorded. Never raises.

    *app_root* is the app's install folder: its data folder must sit inside it, and
    every folder from it down is opened through the one above (:func:`_opened`).
    The telemetry folder and its inbox are made when missing, so the consent file
    reaches the app.
    """
    try:
        with _opened(Path(data_dir), app_root, create=True) as folders:
            if folders is None or folders[1] is None:
                return 0
            run = _Pass()
            try:
                return _drain_pinned(app, folders[0], folders[1], spec, run)
            finally:
                run.report(app)
    except Exception:
        logger.debug("app telemetry drain failed for one app", exc_info=True)
        return 0


def _drain_pinned(app: str, telemetry: _Folder, inbox: _Folder, spec: Any, run: _Pass) -> int:
    """:func:`drain_app` once the telemetry folder and its inbox are held open."""
    state = _recording_state()
    if state is None:
        # Rebuilding, unknown, or no epoch issued yet: nothing counted or told. A
        # change meanwhile made the epoch stale, so it is not lost. The queue cap still
        # holds, however long this lasts.
        _published(inbox, run)
        return 0
    if state[0] and not feature_usage.app_identity_known(app):
        # The app's name is unknown, not private: its install record (or its registry's
        # index) did not read this scan, whatever name it had before. Its files wait,
        # bounded by the queue cap.
        _published(inbox, run)
        return 0
    label = _label(app)  # read once: a refresh may swap the map between two reads
    if not state[0] or label is None:
        if state[0] and not feature_usage.app_identity_known(app):
            _published(inbox, run)  # turned unknown since the check above (a refresh): wait
            return 0
        # Off, or a private app (dev mode, a personal app, no public id): it is told
        # ``false``, so it queues nothing that a later public name could carry out.
        _write_consent_quietly(telemetry, None)
        _wipe(inbox)  # after the write, so a writer that missed it is caught next pass
        _ATTEMPTS.pop(inbox.key, None)
        return 0
    from kiro_crew.metrics import app_consent

    moves = app_consent.name_moves(app)
    install = _install_of(app)
    if install is _UPDATING:
        # A new install no scan has named yet: it is told ``false`` until one does, and what
        # it queued before waits (dropped as ``old_epoch`` once the new token is told).
        _write_consent_quietly(telemetry, None)
        _published(inbox, run)
        return 0
    if install is None:
        # Its install record is there and did not read: which install it is cannot be told,
        # so its files and the last token it was told wait for a read that succeeds.
        logger.debug("app telemetry: %s waits, its install is not known this pass", app)
        _published(inbox, run)
        return 0
    told = _app_epoch(state[1], label, moves, install, spec)  # once per pass
    if _write_consent_quietly(telemetry, told):
        app_consent.note_issued(app, told)
    run.shapes = _SHAPES.setdefault(inbox.key, set())
    recorded = 0
    published = _published(inbox, run)
    for name in published:
        if run.read >= MAX_LINES_PER_PASS:
            break  # what is left waits for the next pass
        try:
            recorded += _drain_file(
                app, spec, inbox, name, run, state, (label, moves), install, told
            )
        except _Moved as moved:
            recorded += moved.recorded
            break
    for name in published:
        if name in _GAVE_UP.get(inbox.key, ()) and _ATTEMPTS.get(inbox.key, {}).get(name, -1) >= 0:
            _DEFERRED[inbox.key] = name  # selected, but line capacity deferred its take
    return recorded


def stop_app(data_dir: Path, app_root: Path | None = None, *, off: bool | None = None) -> None:
    """Say ``recording: false`` to an app that is not drained (disabled or refused admission), so its writers stop; never raises, and makes no folder. While recording is
    off its inbox is deleted unread too, as a drained app's is; while it is on or not
    known, the files wait for the app to be drained again, under the queue cap (``inbox_full``).
    *off* is :func:`_recording_off`
    as the caller read it once for its pass: ``False`` skips the read here, anything else
    reads it again just before the wipe."""
    try:
        with _opened(Path(data_dir), app_root, create=False) as folders:
            if folders is not None:
                # Quietly: a write that fails (a full disk) must not keep the inbox below.
                _write_consent_quietly(folders[0], None)
                # A pass's cached ``off`` is read again before the wipe, which cannot be
                # undone: recording may have come back on while other apps were drained.
                if folders[1] is not None and off is not False and _recording_off():
                    _wipe(folders[1])  # after the write, as in :func:`_drain_pinned`
                elif folders[1] is not None:
                    _cap(folders[1], Path(data_dir).parent.name)  # the files wait, capped
    except Exception:
        logger.debug("app telemetry consent not written", exc_info=True)


def _prune(drained: set[str], listed: set[str]) -> None:
    """Forget what this process kept for inbox folders it does not drain now (an app
    uninstalled, disabled or renamed), so the memory stays bounded by the apps there are.
    The series an app recorded (:data:`_SHAPES`) stay while it is *listed* (installed with
    a ``telemetry`` block, enabled or not), or while its folder still holds an install: the
    instruments keep them too, and a record that did not read for one listing must not
    start the app's series limit again."""
    for kept in (_ATTEMPTS, _GAVE_UP, _DEFERRED, _STRAYS):
        for key in [k for k in kept if k not in drained]:
            del kept[key]
    for key in [k for k in _SHAPES if k not in listed and not _installed_at(Path(k))]:
        del _SHAPES[key]


def _installed_at(inbox: Path) -> bool:
    """Whether the app folder that holds *inbox* (an :func:`inbox_key`) still holds an
    install: its manifest or its install record, read from disk. True when that cannot be
    told (a stat error other than a missing name), so a transient error keeps the series."""
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, INSTALLED_META_FILENAME

    root = inbox.parent.parent.parent
    return any(
        known_read.maybe_there(root / name)
        for name in (APP_MANIFEST_FILENAME, INSTALLED_META_FILENAME)
    )


def _refused(data: Path) -> bool:
    """Whether a link, a junction or a file sits at the *data* or telemetry folder's name,
    which :func:`_opened` refuses (and the drain never reads through). False when that
    cannot be told, so a folder :func:`_opened` could not open for another reason (a
    transient error) is not taken for one it refuses."""
    from kiro_crew.platform_compat import is_link_or_junction

    for path in (data, data / TELEMETRY_DIR):
        found = known_read.stat(path, follow=False)
        if not isinstance(found, known_read.Known) or found.value is None:
            return False  # cannot be told, or nothing there: not a name _opened refuses
        if is_link_or_junction(path) or not stat.S_ISDIR(found.value.st_mode):
            return True
    return False


def _holds_rows(root: Path) -> bool:
    """Whether the app folder *root*'s inbox may still hold a published file. It is listed
    through the held folders (:func:`_opened`), at most :data:`MAX_NAMES_SCANNED` names:
    true when it cannot be listed or holds more names than that. A link or a file at the
    data, telemetry or inbox folder's name is no inbox: the drain never reads through one,
    so nothing behind it can count."""
    data = root / "data"
    if known_read.gone(data / TELEMETRY_DIR / INBOX):
        return False
    try:
        with _opened(data, root, create=False) as folders:
            if folders is None:
                return not _refused(data)  # refused: never read through; else cannot tell
            if folders[1] is None:
                return False  # a link or a file at the inbox's name: never read through
            listing = folders[1].iter_names()
            try:
                names = [name for name, _ in itertools.islice(listing, MAX_NAMES_SCANNED + 1)]
            finally:
                listing.close()  # the scan's handle, before the folders are let go
    except OSError:
        return True
    return len(names) > MAX_NAMES_SCANNED or any(_INBOX_RE.fullmatch(name) for name in names)


def _forgettable(root: Path) -> bool:
    """Whether the app folder *root*, which holds no install now, can let its app's kept name
    go: no line its old token names can be counted again. True when the folder is gone, or
    its inbox holds no published file and its consent file now says ``false`` (written here,
    so a later install there is told its token afresh)."""
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME

    if known_read.gone(root):
        return True
    if known_read.maybe_there(root / APP_MANIFEST_FILENAME):
        return False  # installed again (or still): read from disk now, not from a listing
    data = root / "data"
    if _holds_rows(root):
        return False
    if known_read.gone(data / TELEMETRY_DIR):
        return True  # no consent file was ever told here
    try:
        with _opened(data, root, create=False) as folders:
            if folders is None:
                # A link or a file at a folder's name: the drain never reads or tells
                # through it, so no line behind it can count; it is left as it is. A folder
                # that did not open for another reason keeps the name: the next pass retries.
                return _refused(data)
            if known_read.maybe_there(root / APP_MANIFEST_FILENAME):
                return False  # installed again meanwhile: it is told its own token
            told = _gateway_told(data, root)
            if not isinstance(told, known_read.Known):
                return False  # whose file it is cannot be told: the name stays for a later pass
            if told.value is True:  # never the app's own file of that name
                _write_consent(folders[0], None)
    except OSError:
        return False
    return True


def _maybe_removed(named: Iterable[str], app_root: Callable[[str], Path]) -> bool:
    """Whether one of *named* has no public name now, no install in its folder and no row
    left in its inbox: only then can a scan let a kept name go. A private app still
    installed is not, nor a removed one whose kept data still holds rows."""
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME

    for app in named:
        # The same test the forget applies first: a name whose identity is unknown stays.
        if _label(app) is not None or not feature_usage.app_identity_known(app):
            continue
        try:
            root = app_root(app)
        except ValueError:
            return True
        if known_read.gone(root / APP_MANIFEST_FILENAME) and not _holds_rows(root):
            return True
    return False


def _forget_removed(app_root: Callable[[str], Path]) -> None:
    """Let the consent epoch forget the kept name and move count of each app with no public
    name now whose folder (*app_root* of the app) holds no install and nothing its old token
    could count (:func:`_forgettable`), so what it keeps is bounded by the apps and app
    folders there are. Call only after a scan of the install records succeeded: a shipped
    built-in keeps its name because that scan names it, though it has no folder."""
    from kiro_crew.metrics import app_consent

    def gone_now(app: str) -> bool:
        return _label(app) is None and feature_usage.app_identity_known(app)

    gone = []
    for app in app_consent.named_apps():
        if not gone_now(app):
            continue
        try:
            root = app_root(app)
        except ValueError:  # a name no app folder can have: nothing of it can be queued
            gone.append(app)
            continue
        try:
            forgettable = _forgettable(root)
        except Exception:  # one odd folder must not keep every other name
            logger.debug("app telemetry: a removed app's folder not checked", exc_info=True)
            continue
        if forgettable:
            gone.append(app)
    if gone:
        app_consent.forget(gone, gone_now)


def _admitted(name: str, manifest: Any) -> bool | None:
    """Whether the fleet's app policy admits *name* now, as at boot (a ban, an allowlist or a
    required signature the gateway skipped the app's start for), checked on *manifest*, the
    read the drain takes the declaration from; ``None`` when that cannot be told."""
    try:
        from kiro_crew.apps.verdict import app_refusal

        denied = app_refusal(name, manifest=manifest, action="boot", origin=None, strict=True)
    except Exception:
        logger.debug("app telemetry: %s waits, its admission did not read", name, exc_info=True)
        return None
    if denied is not None and denied.unread:  # no explicit refusal yet
        logger.debug("app telemetry: %s waits, its admission did not read", name)
        return None
    return denied is None


def _hold(data: Path, root: Path) -> None:
    """Keep an app's inbox under the queue cap without counting, telling or deleting
    anything else: its files wait for a pass that can tell what to do. Never raises."""
    try:
        with _opened(data, root, create=False) as folders:
            if folders is not None and folders[1] is not None:
                _cap(folders[1], data.parent.name)
    except Exception:
        logger.debug("app telemetry inbox not held", exc_info=True)


def _cap(inbox: _Folder, name: str) -> None:
    """Hold the opened *inbox* under the queue cap (:func:`_published`), reporting for *name*."""
    run = _Pass()
    _published(inbox, run)
    run.report(name)


def _gateway_told(data: Path, root: Path) -> "known_read.Read[bool | None]":
    """What the consent file in *data*'s telemetry folder says, when it is one the gateway
    wrote: ``Known(True)`` only for this app's last token issued by this process.
    ``Known(False)`` for an already-off file of the expected shape (never rewritten),
    ``Known(None)`` when it is absent, the app's own file, or behind a name the drain refuses;
    :data:`known_read.UNKNOWN` when it cannot be read just now."""
    try:
        with _opened(data, root, create=False) as folders:
            if folders is None:
                return known_read.Known(None)
            body = json.loads(_read(folders[0], CONSENT, 4096))
    except FileNotFoundError:
        return known_read.Known(None)
    except (ValueError, RecursionError):
        return known_read.Known(None)  # not JSON: not a file the gateway wrote
    except OSError as exc:
        # A link, a folder or a device there never reads: not a file the gateway wrote.
        return known_read.Known(None) if exc.errno in _NOT_A_FILE else known_read.UNKNOWN
    from kiro_crew.metrics import app_consent

    # Shape alone does not establish ownership: an app may use this same file format.
    ours = (
        isinstance(body, dict)
        and body.get("v") == 2
        and set(body) <= {"v", "recording", "epoch"}
        and (
            (
                body.get("recording") is True
                and isinstance(body.get("epoch"), str)
                and app_consent.was_issued(root.name, body["epoch"])
            )
            or (body.get("recording") is False and "epoch" not in body)
        )
    )
    return known_read.Known(body["recording"] if ours else None)


def drain_once() -> int:
    """Drain every enabled app that declares a ``telemetry`` block, and tell every other app
    that declares one that nothing is recorded. Off the loop; never raises."""
    try:
        from kiro_crew.apps.manager import _read_installed, app_dir, get_app_manifest, list_apps

        apps = list_apps(grant_rows=False)
    except Exception:
        logger.debug("app telemetry drain: listing failed", exc_info=True)
        return 0
    scanned = False
    # Each name once. One is read from its own folder unless every listing of it read and
    # declares nothing (a listing that did not read lists ``{}``): only the folder's own
    # ``app.json`` decides, and an app that never declared costs no read.
    listings: dict[str, bool] = {}
    for row in apps:
        name, listed_manifest = row.get("name"), row.get("manifest")
        if isinstance(name, str) and isinstance(listed_manifest, dict):
            maybe = not listed_manifest or listed_manifest.get("telemetry") is not None
            listings[name] = listings.get(name, False) or maybe
    recorded = 0
    drained: set[str] = set()
    listed: set[str] = set()
    off: bool | None = None
    for name in [n for n, maybe in listings.items() if maybe]:
        # A record elsewhere that names this app adds a listing, never its declaration, its
        # enabled flag or a skip.
        try:
            root = app_dir(name)
        except Exception:
            logger.debug("app telemetry: %s skipped, no folder", name, exc_info=True)
            continue
        key = inbox_key(root / "data")
        try:
            meta = _read_installed(name, check_consent=False)
            if (meta is None and not _record_present(name)) or (meta and meta.name != name):
                logger.debug("app telemetry: %s skipped, its record is gone or names another", name)
                continue
            # A record there that reads as nothing is unread, as one that raises.
            manifest = None if meta is None else get_app_manifest(name)  # admission's read too
        except Exception:
            manifest = meta = None
        if manifest is None:
            # Its record or its own manifest did not read: whether it declared the inbox at
            # all is unknown (a listing's copy may be older), so nothing in its folder is
            # counted or touched, and what is kept for its inbox stays.
            logger.debug("app telemetry: %s skipped, its record or app.json did not read", name)
            listed.add(key)
            drained.add(key)
            continue
        block = manifest.extra.get("telemetry")
        spec = None if block is None else _spec_of(block)
        if spec is None:
            # Absent or invalid: no valid declaration owns this folder.
            # shortcut: a block an update removed leaves
            # its queued files on disk, never counted; the app's own folder holds them.
            continue
        if off is None:
            off = _recording_off()
        if off:
            listed.add(key)
            drained.add(key)
            stop_app(root / "data", root, off=True)  # rechecks consent before the wipe
            continue
        if not scanned:
            # The app labels, read before the first app whose own app.json declares (not a
            # listing's copy): the first pass can run before anything else filled them, and
            # an app counted as private then would lose its lines for good. A failed read
            # skips the pass before any app is drained, so the files wait.
            if feature_usage.refresh_public_app_ids() is None:
                return 0
            scanned = True
        listed.add(key)
        enabled = getattr(meta, "enabled", False) is True
        # shortcut: a self-managed app (``lifecycle: app``) is told ``false`` in v1: it bumps
        # its version with no new install record, so its token cannot follow an update.
        self_managed = getattr(meta, "lifecycle", None) == "app"
        admitted = enabled and not self_managed and _admitted(name, manifest)
        if admitted is None:
            drained.add(key)  # its retry and stray marks stay
            _hold(root / "data", root)  # the fleet policy did not read: the files wait, capped
            continue
        if not admitted:
            drained.add(key)  # its stray marks stay while it is capped
            if off is None:
                # Read once per pass: while it is on, no stopped app reads it again; while it
                # is off, each stopped app reads it once more just before its wipe.
                off = _recording_off()
            stop_app(root / "data", root, off=off)
            continue
        drained.add(key)
        recorded += drain_app(name, root / "data", spec, app_root=root)
    _prune(drained, listed)
    try:
        # Only a pass whose scan read the install records forgets: before one, a shipped
        # built-in has no name yet. A pass with no app declaring telemetry scans only while
        # the epoch keeps a name with no public id now whose folder holds no install.
        from kiro_crew.metrics import app_consent

        if not scanned and _maybe_removed(app_consent.named_apps(), app_dir):
            scanned = feature_usage.refresh_public_app_ids() is not None
        if scanned:
            _forget_removed(app_dir)
    except Exception:
        logger.debug("app telemetry drain: removed apps not forgotten", exc_info=True)
    return recorded


def inbox_key(data_dir: Path) -> str:
    """The key this process keeps an app's inbox state under: the inbox's path."""
    return str(Path(data_dir) / TELEMETRY_DIR / INBOX)


async def run_drain() -> None:
    """Run :func:`drain_once` after the first delay, then every interval, until cancelled."""
    await asyncio.sleep(FIRST_DRAIN_DELAY_SECS)
    while True:
        try:
            await asyncio.to_thread(drain_once)
        except Exception:
            logger.debug("app telemetry drain failed", exc_info=True)
        await asyncio.sleep(DRAIN_INTERVAL_SECS)


def start() -> None:
    """Start the drain task on the running loop; never raises. The gateway calls it past
    KIROCREW_READY (no-new-work-on-gateway-boot-path), so a launch pays neither the import
    nor the task before it serves. The first drain waits 30 s, then once a minute.

    shortcut: POSIX only. On Windows no drain runs, so apps there count no event; port
    :class:`_Folder` to handle-relative calls before turning it on there."""
    global _TASK
    from kiro_crew.platform_compat import IS_POSIX

    if not IS_POSIX:
        return
    try:
        _TASK = asyncio.get_running_loop().create_task(run_drain(), name="app-telemetry-drain")
    except Exception:
        logger.debug("app telemetry drain task did not start", exc_info=True)
