"""Per-app daily and weekly use: at most one point per app per period per install.

Every other ``kirocrew.app.*`` counter counts events, so ten opens on one install
read like one open on ten installs. These three count an install ONCE, so a sum
over a period is the number of installs that used the app in it:

* ``kirocrew.app.active`` -- once per app per UTC day the app was used at all
  (opened, shown, or a session or turn of its own). ``use`` is ``first`` on the
  first day this home counted the app, else ``again``.
* ``kirocrew.app.viewer_active`` -- once per app per UTC day the owner looked at it.
* ``kirocrew.app.active_week`` -- once per app per ISO week (Monday, UTC) it was used.

The dates live in the owner-only :data:`STORE_FILENAME` under the data home, keyed
by the app's local name. The name never leaves the machine: a point carries
``app_public_id``. Nothing is written or sent while usage data is off. A point is
sent only after its date is on disk, so a failed write loses the point rather than
sending it twice.

shortcut: one writer, the gateway process that runs every call site; a second
process on the same home would need a cross-process lock.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

STORE_FILENAME = "metrics_app_days.json"
_STORE_MAX_BYTES = 512 * 1024

#: ``first`` / ``again``, the ``use`` label of ``kirocrew.app.active``.
APP_USE_VALUES: tuple[str, ...] = ("first", "again")

_lock = threading.Lock()
_claimed: set[tuple[str, str, bool]] = set()
_pool: ThreadPoolExecutor | None = None


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _consent() -> bool:
    try:
        from kiro_crew.metrics.provider import get_recorder

        return bool(get_recorder().enabled)
    except Exception:
        return False


def _store_path() -> Path:
    return config_dir() / STORE_FILENAME


def _read(path: Path) -> dict[str, dict[str, str]]:
    """The stored rows; ``{}`` only when there is no file.

    An unreadable, oversized or malformed file raises, so it is never written over.
    """
    try:
        data = json.loads(read_bytes_with_retry(path, max_bytes=_STORE_MAX_BYTES))
    except FileNotFoundError:
        return {}
    apps = data.get("apps") if isinstance(data, dict) else None
    if not isinstance(apps, dict):
        raise ValueError("app days record has no apps table")
    return {k: v for k, v in apps.items() if isinstance(v, dict)}


def _count(path: Path, app: str, today: date, viewed: bool) -> bool:
    """Write today's dates for *app*, then send the points they justify.

    True when today's dates are on disk; False when usage data is off.
    """
    from kiro_crew.metrics import feature_usage

    if not _consent():
        return False
    day = today.isoformat()
    week = "{}-W{:02d}".format(*today.isocalendar()[:2])
    apps = _read(path)
    row = dict(apps.get(app, {}))
    new_day = row.get("day") != day
    new_week = row.get("week") != week
    new_view = viewed and row.get("viewed") != day
    if not (new_day or new_week or new_view):
        return True
    use = "again" if row else "first"
    row.update(day=day, week=week)
    if viewed:
        row["viewed"] = day
    apps[app] = row
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"v": 1, "apps": apps}, sort_keys=True) + "\n"
    if len(text.encode()) > _STORE_MAX_BYTES:
        raise ValueError("app days record is full")
    atomic_write(path, text, restrict_to_owner=True, restrict_on_error="warn")
    if new_day:
        feature_usage.emit_app_active(app, use)
    if new_view:
        feature_usage.emit_app_viewer_active(app)
    if new_week:
        feature_usage.emit_app_active_week(app)
    return True


def _release(app: str, day: str, viewed: bool) -> None:
    with _lock:
        _claimed.discard((app, day, viewed))


def _run(path: Path, app: str, today: date, viewed: bool) -> None:
    saved = False
    try:
        saved = _count(path, app, today, viewed)
    except Exception:
        logger.debug("app days record failed", exc_info=True)
    if not saved:
        _release(app, today.isoformat(), viewed)


def record_use(app: object, *, viewed: bool = False) -> None:
    """*app* was used now; *viewed* when the owner looked at it. Never raises.

    Cheap after the first call per app per day: only that call queues a file write,
    on one background thread, so a caller on the event loop never waits on disk.
    """
    global _pool
    try:
        if not isinstance(app, str) or not app or not _consent():
            return
        today = _today()
        day = today.isoformat()
        key = (app, day, viewed)
        with _lock:
            if key in _claimed:
                return
            _claimed.difference_update({k for k in _claimed if k[1] != day})
            _claimed.add(key)
            if _pool is None:
                _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="app-days")
            # The path is resolved here, on the caller, so a later change of data home
            # cannot move a queued write.
            try:
                _pool.submit(_run, _store_path(), app, today, viewed)
            except Exception:
                _claimed.discard(key)
                raise
    except Exception:  # telemetry must never break the measured path
        logger.debug("app days submit failed", exc_info=True)


def flush() -> None:
    """Wait for queued writes (tests)."""
    with _lock:
        pool = _pool
    if pool is not None:
        pool.submit(lambda: None).result()


def reset_for_testing() -> None:
    """Finish queued writes, stop the writer thread and forget today's claims."""
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=True)
    with _lock:
        _claimed.clear()
