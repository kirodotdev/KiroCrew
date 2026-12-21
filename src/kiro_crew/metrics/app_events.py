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

**Recording off means nothing is counted.** While the recorder is off the drain
deletes what it claims, unread, and each pass writes ``telemetry/consent.json``
(``{"v": 1, "recording": false}``) into the app's data folder, so an app can stop
writing at all. An app should write only while that file says ``true``; it is
advisory, and the drain is what decides.

**Once only.** A pass renames the outbox to a claim file first, so lines a writer
appends after the rename go to a new outbox. A claim is read only once it has not
changed for :data:`SETTLE_SECS`, so a writer that opened the old outbox just before
the rename has finished. Each line's ``id`` is written to a ledger of recent ids
before anything is counted, and the claim is deleted after: a pass that dies half
way counts no line twice when the next pass reads the same claim. At most once,
never more.

Every function here swallows its own failures after a debug log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Mapping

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
#: A claim's time in its name: ASCII digits only, at most 19 (nanoseconds since 1970).
_STAMP_RE = re.compile(r"[0-9]{1,19}")

#: Strong reference to the running task (the loop holds tasks weakly).
_TASK: "asyncio.Task[None] | None" = None  # process-cache-ok: only keeps the task alive, never read
#: Parsed specs by the block's JSON text, so an unchanged manifest is parsed once.
_SPECS: dict[str, Any] = {}  # process-cache-ok: keyed by the block text, a hit is the same parse


def _spec_of(block: Any) -> Any:
    """The parsed ``telemetry`` block, or ``None`` when it is absent or refused."""
    from kiro_crew.apps import telemetry_block

    try:
        key = json.dumps(block, sort_keys=True)
    except (TypeError, ValueError):
        return None
    if key not in _SPECS:
        if len(_SPECS) > 256:
            _SPECS.clear()
        _SPECS[key] = telemetry_block.parse(block)[0]
    return _SPECS[key]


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


def record_app_event(app: object, spec: Any, event: object, attrs: object = None) -> bool:
    """Count one *event* of *app* under its declared *spec*; whether a point was recorded."""
    try:
        declared = spec.events.get(event) if spec is not None and isinstance(event, str) else None
        if declared is None or declared.unit:
            return False
        label = feature_usage.app_public_id(app)
        if label in (feature_usage.APP_PRIVATE, OTHER):
            return False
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
    app: object, spec: Any, event: object, amount: object, attrs: object = None
) -> bool:
    """Add *amount* for one *event* of *app* under its declared *spec*; whether it was added.

    Zero, negative, non-finite and implausibly large amounts add nothing.
    """
    try:
        declared = spec.events.get(event) if spec is not None and isinstance(event, str) else None
        if declared is None or not declared.unit:
            return False
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            return False
        if not 0 < amount <= MAX_AMOUNT or not math.isfinite(amount):
            return False
        label = feature_usage.app_public_id(app)
        if label in (feature_usage.APP_PRIVATE, OTHER):
            return False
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
    """The claim was not counted for a reason that may pass (a ledger read or write failed):
    keep it for the next pass, whose ledger check counts each line once."""


def _read_no_follow(path: Path, limit: int) -> bytes:
    """Up to *limit* bytes of the regular file *path*, refusing a link at its name.

    Opened non-blocking and checked to be a regular file first, so a FIFO or a device
    the app put there cannot hold the drain thread.
    """
    from kiro_crew.platform_compat import open_file_no_reparse

    fd = open_file_no_reparse(path, nonblocking=True)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file: {path.name}")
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


def _parse_lines(raw: bytes, limit: int | None = None) -> list[dict[str, Any]]:
    """The valid rows among the first *limit* lines (all when ``None``): a line that is not
    a row still uses up the limit, so garbage cannot make a pass parse without bound."""
    out: list[dict[str, Any]] = []
    for line in raw.splitlines()[:limit]:
        if not line.strip() or len(line) > MAX_LINE_BYTES:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("v") != 1:
            continue
        rid = row.get("id")
        if not isinstance(rid, str) or not _ID_RE.fullmatch(rid):
            continue
        out.append(row)
    return out


def _load_ledger(tdir: Path) -> list[str]:
    """The recent ids; no ledger yet is none. One that cannot be read now keeps the claim
    for the next pass, rather than being rewritten from empty and forgetting its ids."""
    try:
        raw = _read_no_follow(tdir / LEDGER, 2 * MAX_LEDGER_IDS * 40)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise _KeepClaim() from exc
    try:
        data = json.loads(raw)
    except ValueError:
        return []  # torn: replaced on the next write (lines it held are at most re-counted once)
    ids = data.get("ids") if isinstance(data, dict) else None
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def _write_json(path: Path, obj: object) -> None:
    from kiro_crew.atomic_write import atomic_write

    atomic_write(path, json.dumps(obj, separators=(",", ":")))


def _write_consent(tdir: Path, recording: bool) -> None:
    """Write the consent file on every pass, changed or not: its age tells an app whether a
    drain still runs, so an app can stop writing once it is older than a few passes."""
    _write_json(tdir / CONSENT, {"v": 1, "recording": bool(recording)})


def _regular(path: Path) -> bool:
    """Whether *path* itself (not a link's target) is a regular file."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _claim(tdir: Path) -> None:
    """Move a non-empty outbox aside so new lines start a new one; not while many claims
    already wait (the outbox then stays, and the app's own size cap bounds it)."""
    outbox = tdir / OUTBOX
    try:
        if not _regular(outbox) or outbox.lstat().st_size == 0:
            return
        if (
            sum(1 for p in tdir.glob(CLAIM_PREFIX + "*.jsonl") if _regular(p))
            >= 2 * MAX_CLAIMS_PER_PASS
        ):
            return
        from kiro_crew.atomic_write import rename_with_retry

        rename_with_retry(outbox, tdir / f"{CLAIM_PREFIX}{time.time_ns()}-{os.getpid()}.jsonl")
    except OSError:
        logger.debug("app telemetry outbox claim failed; retrying next pass", exc_info=True)


def _settled_claims(tdir: Path, now: float) -> list[Path]:
    out: list[Path] = []
    for path in sorted(tdir.glob(CLAIM_PREFIX + "*.jsonl")):
        if len(out) >= MAX_CLAIMS_PER_PASS:
            break
        try:
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                continue  # not a claim; never counted against the budget
            if not stat.S_ISREG(mode):
                path.unlink()  # a link, a FIFO or a device in a claim's name: removed, not read
                continue
            age = now - _claimed_at(path)
            if age > MAX_CLAIM_AGE_S:
                path.unlink()  # unread for an hour: its ledger stayed unreadable
                continue
            if age >= SETTLE_SECS:
                out.append(path)
        except OSError:
            continue
    return out


def _claimed_at(path: Path) -> float:
    """When *path* was claimed or last written, whichever is later: a rename keeps the old
    mtime, so the claim's own time (in its name) starts the settle wait."""
    stamp = path.name[len(CLAIM_PREFIX) :].split("-", 1)[0]
    # ASCII digits, at most 19: a name the app chose cannot break the conversion, and a
    # time in the future (a forged name) is ignored, so the claim still ages out.
    claimed = int(stamp) / 1e9 if _STAMP_RE.fullmatch(stamp) else 0.0
    mtime = path.lstat().st_mtime
    return max(claimed if claimed <= time.time() else 0.0, min(mtime, time.time()))


def _dir_id(path: Path) -> tuple[int, int]:
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"not a folder: {path.name}")
    return st.st_dev, st.st_ino


def _still(tdir: Path, ident: tuple[int, int]) -> None:
    """Raise unless *tdir* is still the folder first checked (not swapped for a link)."""
    if _dir_id(tdir) != ident:
        raise OSError("the telemetry folder changed during the pass")


def _telemetry_dir(data_dir: Path, app_root: Path | None, create: bool) -> Path | None:
    """The app's telemetry folder, or ``None`` when a link (at it or at the data folder)
    would point the gateway's writes and deletes outside the app's own folder."""
    data = Path(data_dir)
    tdir = data / TELEMETRY_DIR
    if data.is_symlink() or not data.is_dir() or tdir.is_symlink():
        return None
    if app_root is not None and not data.resolve().is_relative_to(Path(app_root).resolve()):
        return None
    if not tdir.is_dir():
        if not create:
            return None
        tdir.mkdir(mode=0o700, exist_ok=True)
    return tdir


def _drain_claim(
    app: str,
    spec: Any,
    tdir: Path,
    claim: Path,
    budget: int,
    shapes: set[str] | None = None,
    added: list[float] | None = None,
) -> tuple[int, int]:
    """Count the new lines of one settled claim: at most *budget* lines are read (the rest of
    the claim is dropped), and at most :data:`MAX_SERIES_PER_PASS` distinct exported series
    in *shapes*. Returns (points recorded, lines read)."""
    rows = _parse_lines(_read_no_follow(claim, MAX_CLAIM_BYTES), budget)
    if not rows:
        return 0, 0
    seen = _load_ledger(tdir)
    known = set(seen)
    fresh = []
    for row in rows:
        if row["id"] not in known:
            known.add(row["id"])
            fresh.append(row)
    if not fresh:
        return 0, len(rows)
    # The ledger first: a pass that dies after this counts nothing twice.
    try:
        _write_json(tdir / LEDGER, {"ids": (seen + [r["id"] for r in fresh])[-MAX_LEDGER_IDS:]})
    except OSError as exc:
        raise _KeepClaim() from exc
    recorded = 0
    shapes = set() if shapes is None else shapes
    added = [0.0] if added is None else added
    for row in fresh:
        event = row.get("event")
        declared = spec.events.get(event) if isinstance(event, str) else None
        if declared is None:
            continue
        # The series the point lands in: the event and its folded attributes.
        shape = json.dumps([event, _folded(declared.attributes, row.get("attrs"))], sort_keys=True)
        if shape not in shapes and len(shapes) >= MAX_SERIES_PER_PASS:
            continue
        if "amount" in row:
            amount = row["amount"]
            if isinstance(amount, (int, float)) and not isinstance(amount, bool):
                if added[0] + max(0.0, float(amount)) > MAX_AMOUNT_PER_PASS:
                    continue
            ok = record_app_amount(app, spec, event, amount, row.get("attrs"))
            if ok:
                added[0] += float(amount)
        else:
            ok = record_app_event(app, spec, event, row.get("attrs"))
        if ok:
            shapes.add(shape)
        recorded += int(ok)
    return recorded, len(rows)


def drain_app(
    app: str,
    data_dir: Path,
    spec: Any,
    *,
    now: float | None = None,
    app_root: Path | None = None,
) -> int:
    """Count the settled outbox lines of *app* once; the points recorded. Never raises.

    *app_root* is the app's install folder: its data folder must resolve inside it.
    The telemetry folder is made when missing, so the consent file reaches the app.
    """
    try:
        tdir = _telemetry_dir(Path(data_dir), app_root, create=True)
        if tdir is None:
            return 0
        from kiro_crew.metrics.provider import get_recorder

        recording = bool(get_recorder().enabled)
        ident = _dir_id(tdir)
        try:
            _write_consent(tdir, recording)
        except OSError:
            # The claims below are still deleted unread while recording is off.
            logger.debug("app telemetry consent not written", exc_info=True)
        _still(tdir, ident)
        _claim(tdir)
        claims = _settled_claims(tdir, time.time() if now is None else now)
    except Exception:
        logger.debug("app telemetry drain failed for one app", exc_info=True)
        return 0
    recorded = read = 0
    shapes: set[str] = set()
    added = [0.0]  # the amount this pass added for the app, all units together
    for claim in claims:
        # Each claim on its own: one that cannot be read is deleted, not retried forever;
        # one this pass had no room or no ledger for waits for the next pass.
        if recording and read >= MAX_LINES_PER_PASS:
            break
        try:
            _still(tdir, ident)  # every write and delete below is in the folder first checked
        except OSError:
            logger.debug("app telemetry folder changed; pass stopped", exc_info=True)
            break
        try:
            if recording:
                got, lines = _drain_claim(
                    app, spec, tdir, claim, MAX_LINES_PER_PASS - read, shapes, added
                )
                recorded += got
                read += lines
        except _KeepClaim:
            logger.debug("app telemetry claim kept for the next pass", exc_info=True)
            continue
        except Exception:
            logger.debug("app telemetry claim dropped", exc_info=True)
        try:
            claim.unlink()
        except OSError:
            logger.debug("app telemetry claim not removed", exc_info=True)
    return recorded


def stop_app(data_dir: Path, app_root: Path | None = None) -> None:
    """Say ``recording: false`` to an app that is not drained (disabled, or its block
    refused), so its writers stop; never raises, and makes no folder."""
    try:
        tdir = _telemetry_dir(Path(data_dir), app_root, create=False)
        if tdir is not None:
            _write_consent(tdir, False)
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
