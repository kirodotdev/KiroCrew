"""``kirocrew.feature.used``: one count per feature per local day of use, kept on the machine.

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

**Held from export.** The name is in neither ``PRODUCT_METRICS`` nor
``BEHAVIORAL_METRICS``. The build's Kiro destination sends only
``PRODUCT_METRICS``, so this counter goes to the local sink and to no product
destination. An operator's own ``telemetry.otlp_endpoint*`` collector that takes
every metric receives it, as it does any other metric. It joins an export list
only in a reviewed change after a privacy sign-off (``metrics/product_metrics.py``,
PENDING).

**State.** Three keys in the owner-only ``milestones.json``, written in the
milestones transaction (one cross-process lock, one read-modify-write):

* ``first_start``: ``{"known": true, "at": <epoch>}`` for a home first counted
  as new, ``{"known": false}`` for any other home, ``{}`` until decided.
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
process, however often it runs.

**Which home is new.** ``first_start`` is known only when, at the start of the
process that first counts a feature on the home (the first milestones read or
the first recorder build, whichever comes first), none of these existed: the
install id file, ``milestones.json`` and a dashboard chat transcript; and usage
data is on. Every other home reads ``age=unknown`` for good and sends no
``install`` point. The install id file's modification time never dates an older
home: it would tell a collector an install date it does not otherwise see.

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
* A ``use=first`` point lost before an export is never resent, so first-use
  sums are a lower bound.

**Limits.**

* A home restored from a backup keeps its state; a home copied to a second
  machine shares the first one's install id, so that machine hash can send two
  points a day per feature. Deleting ``milestones.json`` makes every feature
  ``first`` again (with ``age=unknown``).
* A clock moved back reads ``age=unknown`` while it is before the start. Dates
  more than one day ahead of today are dropped, so a clock moved forward and
  back can count a later date twice.
* The local day follows the configured ``timezone`` (``milestones.local_today``).
  A date one day ahead is kept, so a change to the west never counts a date
  twice; a change can still skip a day.
* With recording on and no product destination (an LTS build, a CI runner), the
  state is written and nothing is sent, so a later export sees only ``again``
  for features already counted.
* A process with no installed platform context counts nothing (the milestones
  policy gate), which leaves out a CLI process.
* A home whose install id was minted by another process before the counting
  process started reads as not new.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import date, timedelta
from typing import Any

from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

FEATURE_USED = "kirocrew.feature.used"

#: The fold value of every list below.
OTHER = "other"

#: The home itself, sent once when a new home is first counted (the denominator).
INSTALL = "install"

#: The features a hook counts. A value joins this list only in the change that
#: sends it.
COUNTED_FEATURES: tuple[str, ...] = (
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

_ATTR_LISTS: dict[str, tuple[str, ...]] = {
    "feature": FEATURE_VALUES,
    "use": USE_VALUES,
    "age": AGE_VALUES,
    "days_28": DAYS28_VALUES,
}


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


def take_home_snapshot() -> None:
    """Read once per process whether this home existed before it. Never raises.

    Called by the first milestones read and by the recorder build before it mints
    the install id, so the reading comes before this process writes either file.
    A dashboard transcript is looked for only when neither file exists.
    """
    global _home_new_at_start
    if _home_new_at_start is not None:
        return
    with _snapshot_lock:
        if _home_new_at_start is not None:
            return
        try:
            from kiro_crew import beacon, milestones

            home = config_dir()
            existed = (home / beacon.INSTALL_ID_FILE).exists() or (home / milestones._FILE).exists()
            _home_new_at_start = not existed and milestones._count_chat_transcripts() == 0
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
    return FEATURE_USED, {"feature": feature, "use": use, "age": age, "days_28": days_28}


def _settle_start(st: dict[str, Any], now: float, today: date, events: list) -> None:
    """Decide once per home whether its start is known; a new home sends ``install``."""
    if not st["tracking_since"]:
        st["tracking_since"] = today.isoformat()
    if "known" in st["first_start"]:
        return
    if _home_was_new():
        st["first_start"] = {"known": True, "at": now}
        events.append(_point(INSTALL, "first", age_bucket(st, now), "1"))
    else:
        st["first_start"] = {"known": False}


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

    return apply


# ── Process-local "already counted today" ──

_counted_lock = threading.Lock()
_counted_day = ""
_counted: set[str] = set()


def _claim(feature: str, today: date) -> bool:
    """Whether this call is the first for *feature* on *today* in this process."""
    global _counted_day
    iso = today.isoformat()
    with _counted_lock:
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


def record_feature(feature: str) -> None:
    """Count *feature* for today. Cheap after the first call of the day; never raises."""
    try:
        if feature not in COUNTED_FEATURES or not _consent():
            return
        today = _today()
        if not _claim(feature, today):
            return
        from kiro_crew import milestones

        milestones._submit(_op_feature_day(feature, today))
    except Exception:
        logger.debug("feature day record failed for %s", feature, exc_info=True)


def closed_point_attrs(attrs: dict[str, Any]) -> dict[str, str | int | bool | float]:
    """*attrs* with exactly the four keys, each value on its closed list, else ``other``."""
    out: dict[str, str | int | bool | float] = {}
    for key, allowed in _ATTR_LISTS.items():
        value = attrs.get(key)
        out[key] = value if isinstance(value, str) and value in allowed else OTHER
    return out


def emit_point(attrs: dict[str, Any]) -> None:
    """Add one point, after the state that justifies it is on disk. Never raises."""
    try:
        from kiro_crew.metrics import events

        events.emit_counter(FEATURE_USED, closed_point_attrs(attrs))
    except Exception:
        logger.debug("feature day emit failed", exc_info=True)


def reset_for_testing() -> None:
    """Forget the process-local reading and set (a new process)."""
    global _home_new_at_start, _counted_day
    with _snapshot_lock:
        _home_new_at_start = None
    with _counted_lock:
        _counted_day = ""
        _counted.clear()
