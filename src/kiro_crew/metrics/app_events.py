"""App usage events: what an app's own ``telemetry`` block declares, counted by Kiro Crew.

=============================  ==============================================================
counter                        one increment per
=============================  ==============================================================
``kirocrew.app.event``         event an app reported that its manifest declares as a count
``kirocrew.app.amount``        event an app reported that its manifest declares as an amount;
                               adds the reported number (``unit`` from the manifest)
=============================  ==============================================================

**Where events come from.** An app appends one JSON line per event to its outbox,
``<app data>/telemetry/outbox.jsonl``. Any process the app runs can append there:
its in-gateway backend, the stdio MCP server each chat starts, a worker it spawned.
The gateway drains every enabled app's outbox once a minute (:func:`drain_once`)::

    {"v": 1, "id": "<32 hex>", "event": "run_started", "attrs": {"kind": "search"}}
    {"v": 1, "id": "<32 hex>", "event": "run_credits", "amount": 12.5, "attrs": {}}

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
:func:`feature_usage.app_public_id`; an app that would be sent as ``private`` has no
name a reader could group its events under, so its lines are drained and dropped.
A personal app (``personal.<id>``) is recorded, and a destination that does not see
personal ids drops these two metrics' points for it (``destination_filter``), since
its event names would otherwise describe an app nobody can name.

**Recording off means nothing is counted.** Consent is the one the live recorder
was built with (``provider._built_consent``), not whether a recorder happens to
be live: while the recorder is being rebuilt (a config change detaches it) a pass
changes nothing, neither counting, deleting nor writing the consent file. While
the owner has recording off the drain deletes the outbox and every claim at once,
unread and settled or not, and each pass writes ``telemetry/consent.json``
(``{"v": 1, "recording": false}``) into the app's data folder, so an app can stop
writing at all. The first pass after recording comes back on deletes what is
waiting too, unread, before it says ``true``: those lines were written while the
app was told ``false``. An off that fell wholly between two passes counts too:
the provider counts every recorder it installs with recording off, every config
write that turns it off, and every install that newly exports
(``consent_pins.opt_out_count``), and a pass that finds the count moved deletes
what waits as if it had seen the off itself. So lines queued while they could not
leave the machine are not sent after a later export opt-in. The first pass for a
folder after the gateway starts deletes what waits too: the counts do not survive
a restart, so a withdrawal made before it cannot be ruled out. ``true`` is written
only after every file was deleted; one a writer still holds (Windows) keeps the
app at ``false`` for the next pass to try again. An app should write only while that file says
``true``; it is advisory, and the drain is what decides.

**Only through the folder it checked.** The drain opens the app folder, its data
folder and the telemetry folder one inside the other, refusing a link or a
junction at each name, and holds them open for the pass. On POSIX every read,
write, rename and delete is relative to the telemetry folder's descriptor, so a
folder swapped for a link after the check cannot point any of them elsewhere. On
Windows the held handles stop the folders from being renamed or deleted, so their
paths stay the ones checked.

**Caps are counted.** What a cap drops (lines past a pass's allowance, bytes past
a claim's size cap, over-long lines, series past the pass's bound, amounts past
the pass's total, claims that aged out) is counted and logged once per app per
pass, as one warning naming each cap and how much it dropped.

**Once only.** A pass renames the outbox to a claim file first, so lines a writer
appends after the rename go to a new outbox. A claim is read only once it has not
changed for :data:`SETTLE_SECS`, so a writer that opened the old outbox just before
the rename has finished. Each line's ``id`` is written to a ledger of recent ids
before anything is counted, and the claim is deleted after: a pass that dies half
way counts no line twice when the next pass reads the same claim. The ledger keeps
the last :data:`MAX_LEDGER_IDS` ids, so an id is counted once while it is among them:
a writer must never append a line again once it was drained. At most once,
never more.

Every function here swallows its own failures after a debug log.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import errno
import hashlib
import heapq
import itertools
import json
import logging
import math
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

from kiro_crew.apps.telemetry_block import UNITS
from kiro_crew.metrics import feature_usage

logger = logging.getLogger(__name__)

APP_EVENT = "kirocrew.app.event"
APP_AMOUNT = "kirocrew.app.amount"

OTHER = "other"

#: The folder under an app's data directory, and its files.
TELEMETRY_DIR = "telemetry"
OUTBOX = "outbox.jsonl"
CONSENT = "consent.json"
LEDGER = "drained_ids.json"
CLAIM_PREFIX = "claimed-"

#: A claim is read once it has been still this long (a late writer has finished).
SETTLE_SECS = 2.0
#: Most bytes read from one claim; the rest of it is dropped.
MAX_CLAIM_BYTES = 4 * 1024 * 1024
#: Most claims one pass reads for one app; the rest wait for the next pass.
MAX_CLAIMS_PER_PASS = 8
#: A claim still unread after this long (its ledger stayed unreadable) is dropped.
MAX_CLAIM_AGE_S = 3600.0
#: Most lines one pass counts for one app; the rest of a pass's lines are dropped.
MAX_LINES_PER_PASS = 5000
#: Longest line counted; a longer one is dropped.
MAX_LINE_BYTES = 4096
#: Most recent ids the ledger keeps per app.
MAX_LEDGER_IDS = 20_000
#: Largest amount one line may add; a larger one is dropped as not a real reading.
MAX_AMOUNT = 1e6
#: Most distinct (event, attributes) shapes one pass records for one app, so one app
#: cannot crowd the shared instruments' series out for the others; later lines that
#: would add another shape are dropped.
MAX_SERIES_PER_PASS = 500
#: Most one pass adds for one app over all its amount lines, whatever their units.
MAX_AMOUNT_PER_PASS = 1e6

#: The drain's cadence, and the wait before the first pass after gateway start.
DRAIN_INTERVAL_SECS = 60.0
FIRST_DRAIN_DELAY_SECS = 30.0

_ID_RE = re.compile(r"[0-9a-f]{32}")
#: Why a read failed when what sits at the name is not a regular file (it will not pass).
_NOT_A_FILE = frozenset({errno.ELOOP, errno.EISDIR, errno.ENOTDIR, errno.ENXIO, errno.EINVAL})
#: A claim read failing with one of these may pass (no descriptor or memory free, an I/O
#: hiccup): the claim is kept. Any other read error deletes it, so it cannot hold a slot.
_TRANSIENT = frozenset(
    {errno.EMFILE, errno.ENFILE, errno.EIO, errno.EINTR, errno.EAGAIN, errno.ENOMEM}
)
#: A claim's time in its name: ASCII digits only, at most 19 (nanoseconds since 1970).
_STAMP_RE = re.compile(r"[0-9]{1,19}")

#: Strong reference to the running task (the loop holds tasks weakly).
_TASK: "asyncio.Task[None] | None" = None  # process-cache-ok: only keeps the task alive, never read
#: Telemetry folders whose last pass found recording off, so the next pass that finds it
#: on deletes what waits even if the consent file still says ``true`` (its write failed).
_OFF: set[str] = set()  # process-cache-ok: one entry per app folder, dropped when recording is on
#: The provider's opt-out count each telemetry folder was last cleared at: a pass that finds
#: the count moved since deletes what waits, as after an off it saw itself.
_SEEN_OPT_OUTS: dict[str, int] = {}  # process-cache-ok: one int per app folder path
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


def _label(app: object) -> str | None:
    """*app*'s exported ``Entity``, or ``None`` for a private app (no point may carry it).

    A label the recorder redacts is dropped at each destination that hides names
    (``destination_filter.DROP_HIDDEN_ENTITY_METRICS``), since it has no namespace.
    """
    label = feature_usage.app_public_id(app)
    if label in (feature_usage.APP_PRIVATE, OTHER):
        return None
    return label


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


# -- the outbox drain -----------------------------------------------------------


class _KeepClaim(Exception):
    """The claim was not counted for a reason that may pass (a ledger read or write failed,
    or the consent moved before its ids were entered): keep it for the next pass, whose
    ledger check counts each line once."""


class _ConsentMoved(Exception):
    """The consent moved while a claim's rows were being counted: the rows not counted yet
    stay for the next pass."""


class _Folder:
    """The telemetry folder, reached only through the pin :func:`_opened` holds.

    POSIX: every call is relative to the pinned descriptor, so a name re-resolved after
    the check cannot lead elsewhere. Windows has no descriptor-relative calls; the pin
    (and the pins above it) stop the folders being renamed or deleted, so the path is
    the folder checked. ``platform_compat.PinnedDirectory`` makes the same split.
    """

    def __init__(self, pin: Any) -> None:
        self.pin = pin
        #: The folder's path, for the per-folder state and messages; never opened by.
        self.key = str(pin.path)

    def _posix(self) -> bool:
        from kiro_crew.platform_compat import IS_POSIX

        return bool(IS_POSIX)

    def _at(self, name: str) -> str:
        return os.path.join(self.pin.path, name)

    def lstat(self, name: str) -> os.stat_result:
        if self._posix():
            return os.stat(name, dir_fd=self.pin.fileno(), follow_symlinks=False)
        return os.lstat(self._at(name))

    def iter_claim_names(self, files_only: bool = False) -> Iterator[str]:
        """The names that look like claims, as the folder lists them, unsorted; with
        *files_only*, not a folder (the listing's own type, no extra call per name)."""
        where: Any = self.pin.fileno() if self._posix() else self.pin.path
        with os.scandir(where) as entries:
            for e in entries:
                if not (e.name.startswith(CLAIM_PREFIX) and e.name.endswith(".jsonl")):
                    continue
                if files_only and e.is_dir(follow_symlinks=False):
                    continue
                yield e.name

    def unlink(self, name: str) -> None:
        self.pin.unlink(name)

    def rename(self, src: str, dst: str) -> None:
        if self._posix():
            fd = self.pin.fileno()
            os.rename(src, dst, src_dir_fd=fd, dst_dir_fd=fd)
            return
        from kiro_crew.atomic_write import rename_with_retry

        rename_with_retry(self._at(src), self._at(dst))

    def open_read(self, name: str) -> int:
        """A read descriptor for *name*, refusing a link at it; non-blocking, so a FIFO
        the app put there cannot hold the drain thread."""
        if self._posix():
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            return os.open(name, flags, dir_fd=self.pin.fileno())
        from kiro_crew.platform_compat import open_file_no_reparse

        return open_file_no_reparse(self._at(name), nonblocking=True)

    def write_text(self, name: str, text: str) -> None:
        if self._posix():
            from kiro_crew.atomic_write import atomic_write_at

            atomic_write_at(self.pin.fileno(), name, text, mode=0o600)
            return
        from kiro_crew.atomic_write import atomic_write

        atomic_write(self._at(name), text)


class _Pass:
    """One app's pass: the series it recorded, the amount it added, what its caps dropped."""

    def __init__(self) -> None:
        self.shapes: set[str] = set()
        self.added = 0.0
        self.dropped: collections.Counter[str] = collections.Counter()
        #: The recorder and the consent count the pass read; rows go to that recorder alone.
        self.recorder: Any = None
        self.opt_outs: int | None = None

    def consent_holds(self) -> bool:
        """Whether the consent this pass read still stands: no off or new export since, and
        the recorder it read is still the live one (a rebuild that moves no count, too)."""
        from kiro_crew.metrics import consent_pins, provider

        return (
            not consent_pins.change_in_flight()
            and consent_pins.opt_out_count() == self.opt_outs
            and provider._recorder is self.recorder  # one reference read: no lock needed
        )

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
) -> tuple[list[dict[str, Any]], int]:
    """The valid rows among the first *limit* lines (all when ``None``), and how many lines
    were looked at: a line that is not a row still uses up the limit, so garbage cannot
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
        if not isinstance(row, dict) or row.get("v") != 1:
            continue
        rid = row.get("id")
        if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
            continue
        out.append(row)
    return out, len(lines)


def _load_ledger(folder: _Folder) -> list[str]:
    """The recent ids; no ledger yet is none. One that cannot be read now keeps the claim
    for the next pass, rather than being rewritten from empty and forgetting its ids."""
    try:
        raw = _read(folder, LEDGER, 2 * MAX_LEDGER_IDS * 40)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if exc.errno in _NOT_A_FILE:
            # A link, a folder or a FIFO in the ledger's name would hold every claim
            # forever: it is removed, and the next pass starts the ledger afresh.
            _remove_odd(folder, LEDGER)
        raise _KeepClaim() from exc
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []  # torn: replaced on the next write (lines it held are at most re-counted once)
    ids = data.get("ids") if isinstance(data, dict) else None
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _remove_odd(folder: _Folder, name: str) -> None:
    """Remove what is not a regular file at *name* (an empty folder too); a regular file
    stays, so a ledger that failed to open for another reason keeps its ids."""
    try:
        mode = folder.lstat(name).st_mode
        if stat.S_ISREG(mode):
            return
        if stat.S_ISDIR(mode):
            folder.pin.rmdir(name)
        else:
            folder.unlink(name)
    except OSError:
        logger.debug("odd entry at %s not removed", name, exc_info=True)


def _write_json(folder: _Folder, name: str, obj: object) -> None:
    folder.write_text(name, json.dumps(obj, separators=(",", ":")))


def _write_consent(folder: _Folder, recording: bool) -> None:
    """Write the consent file on every pass, changed or not: its age tells an app whether a
    drain still runs, so an app can stop writing once it is older than a few passes."""
    _write_json(folder, CONSENT, {"v": 1, "recording": bool(recording)})


def _write_consent_quietly(folder: _Folder, recording: bool) -> None:
    try:
        _write_consent(folder, recording)
    except OSError:
        # Off: the outbox and claims are still deleted unread. On: the next pass tries again.
        logger.debug("app telemetry consent not written", exc_info=True)


def _regular(folder: _Folder, name: str) -> bool:
    """Whether *name* itself (not a link's target) is a regular file."""
    try:
        return stat.S_ISREG(folder.lstat(name).st_mode)
    except OSError:
        return False


def _claim(folder: _Folder) -> None:
    """Move a non-empty outbox aside so new lines start a new one; not while many claims
    already wait (the outbox then stays, and the app's own size cap bounds it)."""
    try:
        if not _regular(folder, OUTBOX) or folder.lstat(OUTBOX).st_size == 0:
            return
        waiting = (n for n in folder.iter_claim_names() if _regular(folder, n))
        if sum(1 for _ in itertools.islice(waiting, 2 * MAX_CLAIMS_PER_PASS)) >= (
            2 * MAX_CLAIMS_PER_PASS
        ):
            return  # counted only up to the threshold: an app's many names cost no more
        folder.rename(OUTBOX, f"{CLAIM_PREFIX}{time.time_ns()}-{os.getpid()}.jsonl")
    except OSError:
        logger.debug("app telemetry outbox claim failed; retrying next pass", exc_info=True)


def _settled_claims(folder: _Folder, now: float, run: _Pass | None = None) -> list[str]:
    out: list[str] = []
    # The oldest few only: a folder an app filled with names is scanned, never sorted whole.
    # Folders in a claim's name are left out first, so they cannot fill the window.
    candidates = folder.iter_claim_names(files_only=True)
    for name in heapq.nsmallest(4 * MAX_CLAIMS_PER_PASS, candidates):
        if len(out) >= MAX_CLAIMS_PER_PASS:
            break
        try:
            mode = folder.lstat(name).st_mode
            if stat.S_ISDIR(mode):
                continue  # not a claim; never counted against the budget
            if not stat.S_ISREG(mode):
                folder.unlink(name)  # a link, a FIFO or a device in a claim's name: removed
                continue
            age = now - _claimed_at(folder, name)
            if age > MAX_CLAIM_AGE_S:
                folder.unlink(name)  # unread for an hour: its ledger stayed unreadable
                if run is not None:
                    run.dropped["claims_expired"] += 1
                continue
            if age >= SETTLE_SECS:
                out.append(name)
        except OSError:
            continue
    return out


def _claimed_at(folder: _Folder, name: str) -> float:
    """When claim *name* was claimed or last written, whichever is later: a rename keeps the
    old mtime, so the claim's own time (in its name) starts the settle wait."""
    stamp = name[len(CLAIM_PREFIX) :].split("-", 1)[0]
    # ASCII digits, at most 19: a name the app chose cannot break the conversion, and a
    # time in the future (a forged name) is ignored, so the claim still ages out.
    claimed = int(stamp) / 1e9 if _STAMP_RE.fullmatch(stamp) else 0.0
    mtime = folder.lstat(name).st_mtime
    return max(claimed if claimed <= time.time() else 0.0, min(mtime, time.time()))


@contextlib.contextmanager
def _opened(data_dir: Path, app_root: Path | None, create: bool) -> Iterator[_Folder | None]:
    """The app's telemetry folder, opened through every folder from *app_root* down, or
    ``None`` when a link, a junction or a file sits at one of their names (or *data_dir*
    is not inside *app_root*). Each folder is held open until the block ends.

    The telemetry folder is made, relative to the held data folder, when *create* asks.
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
        for part in (*parts, TELEMETRY_DIR):
            child = pin.child_if_real_dir(part)
            if child is None and part == TELEMETRY_DIR and create:
                _mkdir(pin, part)  # a link or a file at the name stays, and is refused below
                child = pin.child_if_real_dir(part)
            if child is None:
                yield None
                return
            pin = held.enter_context(child)
        yield _Folder(pin)


def _mkdir(pin: Any, name: str) -> None:
    from kiro_crew.platform_compat import IS_POSIX

    try:
        if IS_POSIX:
            os.mkdir(name, 0o700, dir_fd=pin.fileno())
        else:
            os.mkdir(os.path.join(pin.path, name), 0o700)
    except FileExistsError:
        pass


def _recording_consent() -> tuple[bool | None, Any]:
    """Whether the owner has recording on (the consent the live recorder was built with),
    and that recorder: the pass records into it alone, never into a later one.

    ``None`` when that is not known right now: the recorder is being rebuilt (a config
    change detached it, or an opt-in's build is still running, and a no-op stands in),
    or the config could not be read. A pass then changes nothing. Consent on with a
    finished build that cannot record (no SDK, a failed build) is ``False``: nothing
    would be counted.
    """
    from kiro_crew.metrics import consent_pins, provider

    if consent_pins.change_in_flight():
        return None, None  # a config change is applied but not counted yet: next pass
    provider.get_recorder()  # builds the first recorder, or schedules a due recheck
    with provider._lock:  # one snapshot: the worker changes all three under this lock
        recorder = provider._recorder
        consent = provider._built_consent
        building = provider._check_in_flight
    if recorder is None:
        return None, None
    if consent is True and not recorder.enabled:
        if not building:
            # The build finished and cannot record (no SDK, or it failed): nothing will be
            # counted, so the app is told false and what waits goes, not left at true.
            return False, recorder
        logger.debug("app telemetry pass skipped: the recorder is being rebuilt")
        return None, None
    return (consent if isinstance(consent, bool) else None), recorder


def _consent_said_on(folder: _Folder) -> bool | None:
    """Whether the consent file says ``true``: a missing, torn or odd one says no, and
    ``None`` when it could not be read just now (decide on a later pass)."""
    try:
        data = json.loads(_read(folder, CONSENT, 256))
    except FileNotFoundError:
        return False
    except OSError as exc:
        # A link, a folder, a FIFO or a device at the name stays there: it says no, so
        # the pass discards and rewrites rather than waiting for it forever.
        return False if exc.errno in _NOT_A_FILE else None
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("recording") is True


def _discard(folder: _Folder) -> bool:
    """Delete the outbox and every claim, unread and settled or not; whether all are gone."""
    complete = True
    try:
        # Deleted as listed, never gathered first: an app's many names cost no memory.
        for name in itertools.chain([OUTBOX], folder.iter_claim_names()):
            try:
                if not stat.S_ISDIR(folder.lstat(name).st_mode):  # a folder is not a claim
                    folder.unlink(name)
            except FileNotFoundError:
                continue
            except OSError:
                # A writer still holding it open (Windows): the next pass tries again.
                complete = False
                logger.debug("app telemetry file not discarded", exc_info=True)
    except OSError:
        logger.debug("app telemetry folder not listed; discard not finished", exc_info=True)
        return False
    return complete


def _drain_claim(
    app: str, spec: Any, folder: _Folder, claim: str, budget: int, run: _Pass
) -> tuple[int, int]:
    """Count the new lines of one settled claim: at most *budget* lines are read (the rest of
    the claim is dropped and counted), and at most :data:`MAX_SERIES_PER_PASS` distinct
    exported series in *run*. Returns (points recorded, lines read).

    What the read and parse caps cut is added to *run* only once the claim is consumed,
    so a claim kept for the next pass is not reported twice."""
    cut: collections.Counter[str] = collections.Counter()
    rows, examined = _parse_lines(_read(folder, claim, MAX_CLAIM_BYTES, cut), budget, cut)
    if not rows:
        run.dropped.update(cut)
        return 0, examined
    seen = _load_ledger(folder)
    known = set(seen)
    fresh = []
    for row in rows:
        if row["id"] not in known:
            known.add(row["id"])
            fresh.append(row)
    if not fresh:
        run.dropped.update(cut)
        return 0, examined
    if not run.consent_holds():
        # The consent moved since the pass read it: the ids are not entered and the claim
        # stays, so the next pass counts or discards it under the newer consent.
        raise _KeepClaim()
    # The ledger first: a pass that dies after this counts nothing twice.
    try:
        _write_json(folder, LEDGER, {"ids": (seen + [r["id"] for r in fresh])[-MAX_LEDGER_IDS:]})
    except OSError as exc:
        raise _KeepClaim() from exc
    recorded = 0
    for done, row in enumerate(fresh):
        try:
            recorded += _count_row(app, spec, row, run)
        except _ConsentMoved:
            # The rows not counted yet leave the ledger and the claim stays: the next pass
            # counts them under the newer recorder, or discards them after an off.
            counted = [r["id"] for r in fresh[:done]]
            try:
                _write_json(folder, LEDGER, {"ids": (seen + counted)[-MAX_LEDGER_IDS:]})
            except OSError:
                # Their ids stay entered, so those rows go uncounted: never counted twice.
                run.dropped["ledger_not_rewound"] += len(fresh) - done
                logger.debug("app telemetry ledger not rewound", exc_info=True)
            raise _KeepClaim() from None
        except Exception:  # one odd row must not cost the claim's other rows
            logger.debug("app telemetry row skipped", exc_info=True)
    run.dropped.update(cut)
    return recorded, examined


def _count_row(app: str, spec: Any, row: dict[str, Any], run: _Pass) -> int:
    """Record one fresh row within the pass's series and amount bounds; 1 when recorded."""
    event = row.get("event")
    declared = spec.events.get(event) if isinstance(event, str) else None
    if declared is None:
        return 0
    # The series the point lands in: the event and its folded attributes.
    shape = json.dumps([event, _folded(declared.attributes, row.get("attrs"))], sort_keys=True)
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
    if shape not in run.shapes and len(run.shapes) >= MAX_SERIES_PER_PASS:
        run.dropped["series_over_cap"] += 1
        return 0
    if not run.consent_holds():
        # The consent changed during the pass: nothing more is recorded under it. The row
        # waits for the next pass rather than going to a recorder its writer was not told of.
        # shortcut: not atomic with the counter write below, so an off landing between the
        # two still records this one row into the pass's own recorder; a lock shared with
        # the provider's detach and install would close it, if it ever matters.
        raise _ConsentMoved()
    if amount is not None:
        if run.added + amount > MAX_AMOUNT_PER_PASS:
            run.dropped["amounts_over_cap"] += 1
            return 0
        ok = record_app_amount(
            app, spec, event, row["amount"], row.get("attrs"), recorder=run.recorder
        )
        if ok:
            run.added += amount
    else:
        ok = record_app_event(app, spec, event, row.get("attrs"), recorder=run.recorder)
    if ok:
        run.shapes.add(shape)
    return int(ok)


def drain_app(
    app: str,
    data_dir: Path,
    spec: Any,
    *,
    now: float | None = None,
    app_root: Path | None = None,
) -> int:
    """Count the settled outbox lines of *app* once; the points recorded. Never raises.

    *app_root* is the app's install folder: its data folder must sit inside it, and
    every folder from it down is opened through the one above (:func:`_opened`).
    The telemetry folder is made when missing, so the consent file reaches the app.
    """
    try:
        with _opened(Path(data_dir), app_root, create=True) as folder:
            if folder is None:
                return 0
            run = _Pass()
            try:
                return _drain_pinned(app, folder, spec, now, run)
            finally:
                run.report(app)
    except Exception:
        logger.debug("app telemetry drain failed for one app", exc_info=True)
        return 0


def _drain_pinned(app: str, folder: _Folder, spec: Any, now: float | None, run: _Pass) -> int:
    """:func:`drain_app` once the telemetry folder is held open (:func:`_opened`)."""
    from kiro_crew.metrics import consent_pins

    # The count before the consent: an off that lands between the two reads moves the
    # count this pass did not see, so the next pass still discards.
    opt_outs = consent_pins.opt_out_count()
    consent, recorder = _recording_consent()
    # Read again: an install that lands between the two reads (an opt-in, an off and on)
    # must not let this pass count against the newer recorder.
    later = consent_pins.opt_out_count()
    moved, opt_outs = later != opt_outs, later
    if consent is None:
        # Rebuilding or unknown: nothing counted, deleted or told. An off written meanwhile
        # is counted by the config watcher (consent_pins.note_change), so it is not lost.
        return 0
    key = folder.key
    if consent is False:
        _OFF.add(key)
        _write_consent_quietly(folder, False)
        _discard(folder)  # after the write, so a writer that missed it is caught next pass
        return 0
    said_on = _consent_said_on(folder)
    # A folder this process has not cleared yet is stale too: across a restart the
    # counts start again, so nothing proves what waits was written under this consent.
    stale = moved or key in _OFF or _SEEN_OPT_OUTS.get(key) != opt_outs
    if said_on is None and not stale:
        return 0  # unreadable just now: neither counted nor deleted, the next pass decides
    if stale or not said_on:
        # Recording is on again after an off (seen by a pass or only counted), or the app
        # was told false or nothing: what waits was written then, so it is deleted unread.
        # ``true`` only once all of it is gone; until then the app is told false.
        _OFF.add(key)
        if not _discard(folder) or moved:
            # Not all gone, or an install landed during this pass's consent read (that
            # consent may be the old recorder's): the app stays at false, the next pass decides.
            _write_consent_quietly(folder, False)
            return 0
        _write_consent_quietly(folder, True)
        _OFF.discard(key)
        _SEEN_OPT_OUTS[key] = opt_outs
        return 0
    _write_consent_quietly(folder, True)
    run.recorder, run.opt_outs = recorder, opt_outs  # the consent every row is counted under
    _claim(folder)
    claims = _settled_claims(folder, time.time() if now is None else now, run)
    recorded = read = 0
    for claim in claims:
        # Each claim on its own: one that cannot be read is deleted, not retried forever;
        # one this pass had no room, no ledger or no descriptor for waits.
        if read >= MAX_LINES_PER_PASS or not run.consent_holds():
            break  # what is left waits; a pass under a changed consent discards it
        try:
            got, lines = _drain_claim(app, spec, folder, claim, MAX_LINES_PER_PASS - read, run)
            recorded += got
            read += lines
        except _KeepClaim:
            # The ledger every claim needs failed, or the consent moved: the rest wait too,
            # unparsed, so a failing ledger cannot buy one app more than one claim's parse.
            logger.debug("app telemetry claims kept for the next pass", exc_info=True)
            break
        except OSError as exc:
            if exc.errno in _TRANSIENT:
                # A read that may pass: the claim stays, and ages out after
                # MAX_CLAIM_AGE_S if it never reads.
                logger.debug("app telemetry claim kept for the next pass", exc_info=True)
                continue
            logger.debug("app telemetry claim dropped", exc_info=True)
        except Exception:
            logger.debug("app telemetry claim dropped", exc_info=True)
        try:
            folder.unlink(claim)
        except OSError:
            logger.debug("app telemetry claim not removed", exc_info=True)
    return recorded


def stop_app(data_dir: Path, app_root: Path | None = None) -> None:
    """Say ``recording: false`` to an app that is not drained (disabled, or its block
    refused), so its writers stop; never raises, and makes no folder."""
    try:
        with _opened(Path(data_dir), app_root, create=False) as folder:
            if folder is not None:
                _write_consent(folder, False)
    except Exception:
        logger.debug("app telemetry consent not written", exc_info=True)


def drain_once() -> int:
    """Drain every enabled app that declares a ``telemetry`` block, and tell every other app
    that declares one that nothing is recorded. Off the loop; never raises."""
    try:
        from kiro_crew.apps.manager import app_dir, list_apps

        apps = list_apps(grant_rows=False)
    except Exception:
        logger.debug("app telemetry drain: listing failed", exc_info=True)
        return 0
    if any(isinstance(a.get("manifest"), dict) and "telemetry" in a["manifest"] for a in apps):
        # The app labels, read now: the first pass can run before anything else filled them,
        # and an app counted as private then would lose its lines for good. A failed read
        # skips the pass, so the claims wait.
        if feature_usage.refresh_public_app_ids() is None:
            return 0
    recorded = 0
    for app in apps:
        manifest = app.get("manifest")
        name = app.get("name")
        if (
            not isinstance(manifest, dict)
            or not isinstance(name, str)
            or "telemetry" not in manifest
        ):
            continue
        try:
            root = app_dir(name)
        except ValueError:
            continue
        spec = _spec_of(manifest.get("telemetry"))
        if app.get("enabled") is not True or spec is None:
            stop_app(root / "data", root)
            continue
        recorded += drain_app(name, root / "data", spec, app_root=root)
    return recorded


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
    """Start the drain task on the running loop; never raises."""
    global _TASK
    try:
        _TASK = asyncio.get_running_loop().create_task(run_drain(), name="app-telemetry-drain")
    except Exception:
        logger.debug("app telemetry drain task did not start", exc_info=True)
