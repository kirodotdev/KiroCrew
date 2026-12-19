"""``kirocrew.feature.used``: one count per feature per local day of use.

How often each feature is used, and how soon after a home first started, is
what no other counter here can say: the feature counters in
``metrics/feature_usage.py`` count events, so a thousand uses on one install read
like one use on a thousand installs, and ``kirocrew.milestone.reached`` fires once
per install for the Explore rows only. This module counts **at most one point per
home, per feature, per local day of use**, with four closed attributes:

=============  =================================================================
attribute      values
=============  =================================================================
``feature``    :data:`FEATURE_VALUES`: the feature that was used, or ``install``
               (once, when a new home is first counted), else ``other``
``use``        ``first``: the first day THIS HOME counted the feature (see the
               limits below); ``again``: any later day
``age``        the home's age at that use, :data:`AGE_VALUES`, or ``unknown``
``days_28``    on how many local days of the 28 ending today this home used the
               feature, :data:`DAYS28_VALUES`, or ``unknown``
=============  =================================================================

No time, name, path, id or free text is an attribute. The raw start time stays
in ``milestones.json``.

**Exported.** The name is in ``product_metrics.PRODUCT_METRICS``, so the build's
Kiro destination sends it, and a destination with its own ``allow`` sends it only
when that list admits it. A destination with no ``allow`` sends it too: an
operator's entry, an edition destination with no ``allow``, or the collector an
LTS build's policy names (``otlp_governance.policy_destination``). It is not in ``BEHAVIORAL_METRICS``:
it keeps its own attribute names and the ``kiro_crew`` scope. Like every
metric, it is recorded and sent only while usage data is on.

**State.** Three keys in the owner-only ``milestones.json``, written in the
milestones transaction (one cross-process lock, one read-modify-write):

* ``first_start``: ``{"known": true, "at": <epoch>}`` once a process that read
  the home as new counts, ``{}`` until then and, on a home that existed before,
  for good. A stored ``{"known": false}`` (an unreadable ``at``) stays decided.
* ``tracking_since``: the local date this home began counting.
* ``feature_days``: per feature, the local date it was first counted and the
  local dates of use in the last 28 days.

**Consent.** The three keys and every point are written only while usage data
is on (``get_recorder().enabled``), read when the queued operation is APPLIED,
the rule ``milestones._recommendation_consent`` already follows. An operation
queued before an opt-out writes and sends nothing. A day with usage data off is
never written, so it reads as a day without use.

**Hot paths.** :func:`record_feature` keeps a process-local set of the features
already counted today. Only the first call per feature per local day per process
queues an operation, so a feature costs at most one milestones write a day per
process, however often it runs. A claim is kept only once its operation is on
disk: when the operation is not saved (the write fails, the milestones policy
drops it, the operation raises, or submitting it raises), the claim is released
and this process queues no feature-day operation for
:data:`_RETRY_PAUSE_SECONDS`. The one exception is an event loop that refuses to
schedule the write, at shutdown or when the operating system refuses to start a
thread: the operation then stays queued, its claim is kept, and operations
queued after it in that process are not written until that write runs, which
after a shutdown is never. So a disk that stays full or a ``milestones.json``
that stays unreadable costs about one locked write a minute, not one per use (a
few more when several threads use features at the moment the pause starts, at
most one per feature). Uses of any feature during the pause are not counted, so
a feature used only then is not counted that day; the next use after the pause
tries again.

**Which home is new.** Each process reads the home once, at its first milestones
read, its first milestones lock or its first install id mint, whichever comes
first. It reads the home as new only when none of these existed then: the
install id file (a corrupt one included), ``milestones.json`` or its lock,
``crons.json``, and any ``*.jsonl`` in ``sessions/`` or its archive; and usage
data was on at that moment. Only a process that read the home as new sets
``first_start``, at its first counted operation, inside the milestones
transaction: the first such process to count sets it and sends ``install``, and
every later operation of any process finds it set. So a home sends ``install``
at most once, and exactly once when a process that read it as new counts
something, whichever process counts first. The one exception is
``milestones.json`` deleted while a process that read the home as new is still
running: that process sets the start again and sends a second ``install``. A
process that read the home as not new leaves the start undecided; until a
process that read it as new sets the start, every point carries
``age=unknown``. A home that existed before reads as not new in every process,
so its start stays undecided and it sends no ``install``. ``age`` counts from
the first counted operation of the deciding process, and points sent before it
carry ``age=unknown``. The install id file's modification time never dates an
older home: it would tell a collector an install date it does not otherwise see.

**What sums give.**

* Σ ``{feature=X}`` over one UTC day counts install-local-days, not distinct
  installs: an install off UTC can add two points to one UTC day. Over a week
  the sum is install-days.
* The ``days_28`` mix read on one day describes that day's users, weighted
  toward frequent ones. Read it per day, never summed over days.
* Σ ``{feature=install}`` counts only homes with a known start; use it as a
  denominator only against points with ``age`` other than ``unknown``.
* **A first-use timing read must leave out** ``age=unknown``: every home that
  existed before this counter reads ``use=first`` on its first counted day.
* A ``use=first`` point lost before an export is never resent, and a write
  that landed but reported a failure sends no point for that day, so first-use
  sums are a lower bound.

**Limits.**

* A home restored from a backup keeps its state; a home copied to a second
  machine shares the first one's install id, so that machine hash can send two
  points a day per feature. Deleting ``milestones.json`` makes every feature
  ``first`` again, with ``age=unknown`` in a process started after the
  deletion; a process still running that had read the home as new sets the
  start again and sends a second ``install``.
* A clock moved back reads ``age=unknown`` while it is before the start. Dates
  more than one day ahead of today are dropped, so a clock moved forward and
  back can count a later date twice.
* The local day follows the configured ``timezone`` (``milestones.local_today``).
  A date one day ahead is kept, so a change to the west never counts a date
  twice; a change can still skip a day.
* With recording on and no product destination (a CI runner, or an LTS build
  whose policy names no collector), or on a build that held this counter from
  every destination, the state is written and nothing is sent, so a later
  export sees only ``again`` for features already counted, and no ``install``.
  An LTS build whose policy names a collector sends it there.
* A process with no installed platform context counts nothing (the milestones
  policy gate), which leaves out a CLI process.
* A fresh home whose every process that read it as new ends before counting
  anything (a first boot stopped before the first use, then a restart) sends no
  ``install``: the next process finds the install id and reads it as not new, so
  the start stays undecided and every point carries ``age=unknown``.
* A home used only by processes that count nothing, with usage data off, reads
  as new when it leaves none of the traces above: what such use leaves (the
  config files, ``memory.db``, ``workspace/``) a first boot writes too, so no
  file tells the two apart.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

FEATURE_USED = "kirocrew.feature.used"

#: The fold value of every list below.
OTHER = "other"

#: The home itself, sent once when a new home is first counted (the denominator).
INSTALL = "install"

#: The features a hook counts. A value joins this list only in the change that
#: sends it, or, for ``EDITION_FEATURES``, with the edition's own hook that does.
PUBLIC_FEATURES: tuple[str, ...] = (
    "chat",
    "bot_chat",
    "crew_mode",
    "own_harness",
    "skill_custom",
    "memory_recall",
    "lesson",
    "schedule_create",
    "schedule_run",
    "monitor_loop",
    "parallel_chats",
    "subagent",
    "artifact_create",
    "app_install",
    "app_open",
    "workflow_run",
    "channel_message",
    "followup_card",
    "voice_dictation",
    "webhook",
)

#: Features only an edition build records: the public build has no hook for them, so
#: they read as unused there. The edition's own call to :func:`record_feature` sends
#: them; each name is the closed value that call may use.
EDITION_FEATURES: tuple[str, ...] = (
    "midway_signin",
    "crux_review_link",
    "markbin_publish",
    "browse_auth",
    "mcp_server_add",
    "builder_mcp_use",
    "tunnel_phone_link",
    "doctor_run",
    "kiro_files_save",
)

COUNTED_FEATURES: tuple[str, ...] = (*PUBLIC_FEATURES, *EDITION_FEATURES)

FEATURE_VALUES: tuple[str, ...] = (INSTALL, *COUNTED_FEATURES, OTHER)

USE_VALUES: tuple[str, ...] = ("first", "again", OTHER)

UNKNOWN = "unknown"

#: The home's age at a use: (upper bound in seconds, label), each edge in the higher bucket.
_AGE_EDGES: tuple[tuple[float, str], ...] = (
    (15 * 60, "lt_15m"),
    (3600, "15m_1h"),
    (86400, "1h_1d"),
    (2 * 86400, "1d_2d"),
    (7 * 86400, "2d_7d"),
    (30 * 86400, "7d_30d"),
    (90 * 86400, "30d_90d"),
)
AGE_VALUES: tuple[str, ...] = (*(label for _, label in _AGE_EDGES), "gt_90d", UNKNOWN, OTHER)

#: Days of use in the 28 ending today: (highest count in the bucket, label).
_DAYS_EDGES: tuple[tuple[int, str], ...] = ((1, "1"), (3, "2_3"), (7, "4_7"), (14, "8_14"))
DAYS28_VALUES: tuple[str, ...] = (*(label for _, label in _DAYS_EDGES), "15_28", UNKNOWN, OTHER)

#: The window ``days_28`` counts, in local days, today included.
WINDOW_DAYS = 28

#: A stored date this many days after today is kept (a time-zone change to the
#: west steps the local date back one day); a later one is dropped.
_FUTURE_TOLERANCE_DAYS = 1


def _now() -> float:
    """Wall-clock seconds; the one clock this module reads, so a test can stub it."""
    return time.time()


def _today() -> date:
    """The local day, as the streak reads it."""
    from kiro_crew import milestones

    return milestones.local_today()


# ── The home at process start ──

_snapshot_lock = threading.Lock()
#: Whether the home looked new at the start of this process: ``None`` until read.
_home_new_at_start: bool | None = None


#: Files in the data home that only use writes. A first gateway boot writes
#: ``memory.db``, ``sessions/.index/``, ``workspace/``, ``tasks/`` and the config
#: files before this reading, so none of those is a sign of an older home. The cron
#: store file counts at both of its locations; the directory around it does not, since
#: the first boot makes that.
_USE_TRACES: tuple[str, ...] = ("crons.json", "cron-store/crons.json")


def _home_existed(home: Path) -> bool:
    """Whether *home* holds a trace of earlier use: a file below, or any transcript.

    ``lexists``, so a link or a leftover counts. A transcript is any ``*.jsonl``
    in ``sessions/`` or its archive: a channel chat, an incognito chat, a cron run.
    """
    from kiro_crew import beacon, milestones
    from kiro_crew.history_files import ARCHIVE_DIR_NAME

    names = (beacon.INSTALL_ID_FILE, milestones._FILE, milestones._FILE + ".lock", *_USE_TRACES)
    if any(os.path.lexists(home / name) for name in names):
        return True
    sessions = home / "sessions"
    for directory in (sessions, sessions / ARCHIVE_DIR_NAME):
        try:
            with os.scandir(directory) as entries:
                if any(entry.name.endswith(".jsonl") for entry in entries):
                    return True
        except FileNotFoundError:
            continue
    return False


def _usage_data_on() -> bool:
    """Usage data as the recorder build reads it, without building one."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.metrics.consent_pins import _consent_enabled, _held_consent

    cfg = KiroCrewConfig.load()
    return bool(_held_consent(cfg, _consent_enabled(cfg.telemetry)))


def take_home_snapshot() -> None:
    """Read once per process whether this home is new. Never raises.

    Called by the first milestones read, before the first milestones lock, and
    before the install id is minted, so the reading comes before this process
    writes any file :func:`_home_existed` looks for. A home is new only when none
    of them exists and usage data is on at that moment: a process that starts
    with usage data off reads its home as not new, even if usage data is
    switched on later in the same process.
    """
    global _home_new_at_start
    if _home_new_at_start is not None:
        return
    with _snapshot_lock:
        if _home_new_at_start is not None:
            return
        try:
            _home_new_at_start = not _home_existed(config_dir()) and _usage_data_on()
        except Exception:
            logger.debug("feature days: home state unreadable; not new", exc_info=True)
            _home_new_at_start = False


def _home_was_new() -> bool:
    take_home_snapshot()
    return bool(_home_new_at_start)


# ── State in milestones.json ──


def empty_state() -> dict[str, Any]:
    return {"first_start": {}, "tracking_since": "", "feature_days": {}}


def _iso_date(value: object) -> str:
    """*value* when it is a ``YYYY-MM-DD`` date, else ``""``."""
    if not isinstance(value, str) or len(value) != 10:
        return ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return ""


def load_state(st: dict[str, Any], raw: dict[str, Any]) -> None:
    """Copy the three keys from *raw* into *st*, dropping anything malformed."""
    start = raw.get("first_start")
    if isinstance(start, dict) and start.get("known") is False:
        st["first_start"] = {"known": False}
    elif isinstance(start, dict) and start.get("known") is True:
        at = start.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at):
            st["first_start"] = {"known": True, "at": float(at)}
        else:
            st["first_start"] = {"known": False}
    st["tracking_since"] = _iso_date(raw.get("tracking_since"))
    days = raw.get("feature_days")
    if isinstance(days, dict):
        for feature, row in days.items():
            if feature not in COUNTED_FEATURES or not isinstance(row, dict):
                continue
            first = _iso_date(row.get("first"))
            dates = row.get("dates")
            kept = (
                sorted({d for d in map(_iso_date, dates) if d}) if isinstance(dates, list) else []
            )
            if first:
                st["feature_days"][feature] = {"first": first, "dates": kept[-(WINDOW_DAYS + 1) :]}


def age_bucket(st: dict[str, Any], now: float) -> str:
    start = st.get("first_start") or {}
    if start.get("known") is not True:
        return UNKNOWN
    elapsed = now - float(start.get("at", now))
    if elapsed < 0:
        return UNKNOWN
    for edge, label in _AGE_EDGES:
        if elapsed < edge:
            return label
    return "gt_90d"


def _days_bucket(st: dict[str, Any], dates: list[str], today: date) -> str:
    start = st.get("first_start") or {}
    if start.get("known") is not True:
        since = _iso_date(st.get("tracking_since"))
        if not since or (today - date.fromisoformat(since)).days + 1 < WINDOW_DAYS:
            return UNKNOWN
    oldest = (today - timedelta(days=WINDOW_DAYS - 1)).isoformat()
    used = sum(1 for d in dates if oldest <= d <= today.isoformat())
    for edge, label in _DAYS_EDGES:
        if used <= edge:
            return label
    return "15_28"


def _pruned(dates: list[str], today: date) -> list[str]:
    """*dates* inside the window, plus a date at most one day ahead."""
    oldest = (today - timedelta(days=WINDOW_DAYS - 1)).isoformat()
    newest = (today + timedelta(days=_FUTURE_TOLERANCE_DAYS)).isoformat()
    return [d for d in dates if oldest <= d <= newest]


def _point(feature: str, use: str, age: str, days_28: str) -> tuple[str, dict[str, Any]]:
    # Closed here too (``emit_point`` closes again), so the schema scan reads
    # this event's values as closed rather than open.
    attrs = {"feature": feature, "use": use, "age": age, "days_28": days_28}
    return FEATURE_USED, closed_point_attrs(attrs)


def _settle_start(st: dict[str, Any], now: float, today: date, events: list) -> None:
    """Set the start once, in a process that read the home as new; it sends ``install``."""
    if not st["tracking_since"]:
        st["tracking_since"] = today.isoformat()
    if "known" in st["first_start"]:
        return
    # Only a process that read the home as new decides, inside the milestones
    # transaction: the first of them to count wins, and any later one finds the
    # start set. A process that read it as not new leaves it undecided, so a
    # process on the same fresh home that read it as new can still decide later.
    if _home_was_new():
        st["first_start"] = {"known": True, "at": now}
        events.append(_point(INSTALL, "first", age_bucket(st, now), "1"))


def _consent() -> bool:
    from kiro_crew import milestones

    return milestones._recommendation_consent()


def _op_feature_day(feature: str, today: date) -> Any:
    """The milestones op that counts *feature* on *today*, once."""

    def apply(st: dict[str, Any], _flush_now: float, events: list) -> None:
        if not _consent():
            _forget(feature, today)
            return
        now = _now()
        _settle_start(st, now, today, events)
        row = st["feature_days"].get(feature)
        dates = _pruned(row["dates"], today) if row else []
        iso = today.isoformat()
        if iso in dates:
            row["dates"] = dates
            return
        dates.append(iso)
        dates.sort()
        st["feature_days"][feature] = {"first": row["first"] if row else iso, "dates": dates}
        use = "again" if row else "first"
        events.append(_point(feature, use, age_bucket(st, now), _days_bucket(st, dates, today)))

    # The milestones flush calls this for an op it did not save: the write
    # failed, the policy dropped the queue, or this op raised.
    apply.on_lost = lambda: _release(feature, today)  # type: ignore[attr-defined]
    return apply


# ── Process-local "already counted today" ──

_counted_lock = threading.Lock()
_counted_day = ""
_counted: set[str] = set()

#: After an op that was not saved, this process queues no feature-day op for this
#: long. shortcut: one fixed pause, no backoff; a disk full for hours costs one
#: locked write a minute, which is cheap enough not to grow the pause.
_RETRY_PAUSE_SECONDS = 60.0
#: Wall time (``_now``) before which no claim is made; 0 when not paused.
_paused_until = 0.0


def _claim(feature: str, today: date) -> bool:
    """Whether this call is the first for *feature* on *today* in this process."""
    global _counted_day
    iso = today.isoformat()
    with _counted_lock:
        # A clock moved back by more than the pause ends it instead of stretching it.
        if 0.0 < _paused_until - _now() <= _RETRY_PAUSE_SECONDS:
            return False
        if _counted_day != iso:
            _counted_day = iso
            _counted.clear()
        if feature in _counted:
            return False
        _counted.add(feature)
        return True


def _forget(feature: str, today: date) -> None:
    """Let *feature* be counted again today, after an op that wrote nothing."""
    with _counted_lock:
        if _counted_day == today.isoformat():
            _counted.discard(feature)


def _release(feature: str, today: date) -> None:
    """Drop the claim of an op that was not saved, and pause new claims."""
    global _paused_until
    with _counted_lock:
        if _counted_day == today.isoformat():
            _counted.discard(feature)
        _paused_until = _now() + _RETRY_PAUSE_SECONDS


def record_feature(feature: str) -> None:
    """Count *feature* for today. Cheap after the first call of the day; never raises."""
    claimed: date | None = None
    try:
        if type(feature) is not str or feature not in COUNTED_FEATURES or not _consent():
            return
        today = _today()
        if not _claim(feature, today):
            return
        claimed = today
        from kiro_crew import milestones

        milestones._submit(_op_feature_day(feature, today))
    except Exception:
        logger.debug("feature day record failed for %s", feature, exc_info=True)
        if claimed is not None:
            _release(feature, claimed)


def _closed(value: Any, allowed: tuple[str, ...]) -> str:
    """*value* when it is an exact ``str`` on *allowed*, else ``other``.

    Only an exact ``str`` passes: a subclass can answer ``==`` for any value.
    """
    return value if type(value) is str and value in allowed else OTHER


def closed_point_attrs(attrs: dict[str, Any]) -> dict[str, str | int | bool | float]:
    """*attrs* with exactly the four keys, each value on its closed list, else ``other``.

    A literal dict, so the exported-schema scan (``test/metrics_schema_helpers.py``)
    reads every key and its closed values from here.
    """
    return {
        "feature": _closed(attrs.get("feature"), FEATURE_VALUES),
        "use": _closed(attrs.get("use"), USE_VALUES),
        "age": _closed(attrs.get("age"), AGE_VALUES),
        "days_28": _closed(attrs.get("days_28"), DAYS28_VALUES),
    }


def emit_point(attrs: dict[str, Any]) -> None:
    """Add one point, after the state that justifies it is on disk. Never raises."""
    try:
        from kiro_crew.metrics import events

        events.emit_counter(FEATURE_USED, closed_point_attrs(attrs))
    except Exception:
        logger.debug("feature day emit failed", exc_info=True)


def known_unused(st: dict[str, Any]) -> frozenset[str]:
    """The counted features this home has never used, as far as it can tell.

    Empty, never "everything unused", while usage data is off or nothing has
    been counted yet: a day with usage data off is not written, so it would read
    as a day without use. shortcut: use before counting began is invisible, so a
    feature an older home used earlier reads as unused until it is used again.
    """
    if not st.get("tracking_since") or not _consent():
        return frozenset()
    return frozenset(f for f in COUNTED_FEATURES if f not in st["feature_days"])


def reset_for_testing() -> None:
    """Forget the process-local reading, set and pause (a new process)."""
    global _home_new_at_start, _counted_day, _paused_until
    with _snapshot_lock:
        _home_new_at_start = None
    with _counted_lock:
        _counted_day = ""
        _counted.clear()
        _paused_until = 0.0
