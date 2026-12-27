"""The per-turn usage store and how its rows are read: where the shards live in the data
home, which daily shards a reporting window covers, the window a request names, how a
row's slot is classified, and the readers for a row's time and numeric fields.

The shard walk, the row field readers and the slot readers are defined in
:mod:`kiro_crew.usage_rows`, outside the handlers package, so ``kirocrew usage`` reads the
store without importing it; this module imports them and the usage facade serves them.

An owner of :mod:`kiro_crew.dashboard.handlers.usage`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import usage_rows as _usage_rows
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKENDS_KNOWN
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.provider_identity import PROVIDER_CLAUDE_CODE
from kiro_crew.config.paths import data_home, kiro_sessions_dir  # noqa: F401 - facade serves it
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.usage_rows import (  # noqa: F401 - the usage facade and its owners read these here
    _NON_SESSION_CHANNELS,
    _THREAD_PREFIX,
    BOT_CHANNEL,
    _parse_row_day,
    _parse_row_dt,
    _parse_row_ts,
    _usage_number,
    is_session_slot,
    usage_channel_of,
    usage_day,
    usage_zone,
)

# The facade's logger, so a log filter or capture keyed on the usage handler's name
# sees this module's records too.
logger = logging.getLogger("kiro_crew.dashboard.handlers.usage")


# Data-home paths are resolved per call, never captured at import.
#
# ``config_dir()`` / ``kiro_sessions_dir()`` read ``KIROCREW_HOME`` on every
# call, so binding their result to a module constant freezes whatever the home
# happened to be when this module was first imported. That breaks three things:
# pod isolation (a pod sets ``KIROCREW_HOME`` for its own process), the one-time
# ``~/.kirocrew`` -> ``~/.kiro/crew`` migration (deliberately lazy), and test
# isolation -- the autouse ``_isolate_kirocrew_home`` fixture runs *after*
# collection has already imported this module, so it silently cannot reach a
# frozen constant.
#
# The module-level name is kept as an explicit ``None`` override hook so callers
# that already patch it (tests, tooling) keep working; ``None`` means "resolve
# from the live home". This mirrors ``instances/registry.py``.
_SESSIONS_DIR: Path | None = None


def _sessions_dir() -> Path:
    """Kiro sessions directory, resolved against the live data home."""
    return _SESSIONS_DIR if _SESSIONS_DIR is not None else kiro_sessions_dir()


# See the _SESSIONS_DIR note above: resolved per call, ``None`` = live home.
_TOKEN_USAGE_DIR: Path | None = None


#: Window (in days) the Session Activity card and its Daily History table cover.
#: The per-day credits column reads the same window so the two line up.
_SESSIONS_HISTORY_DAYS = 30

#: Usage-row providers whose sessions write no transcript the Session Activity
#: parse reads (the kiro-cli ``cli`` directory and the KAS records), so their
#: sessions are counted from the per-turn usage rows instead. A positive set: a
#: provider that writes those transcripts is counted from them and never twice.
_SHARD_COUNTED_PROVIDERS = frozenset({PROVIDER_CLAUDE_CODE})


#: The same rule for a row's ``harness`` (the ``kirocrew.harness`` vocabulary,
#: :func:`kiro_crew.metrics.harness.harness_of`), which tells a Codex turn from a
#: kiro-cli one where ``provider`` cannot: both record ``acp``. Every known backend
#: whose capability record says it writes no transcript the parse reads
#: (``SessionCapabilities.writes_crew_readable_transcript``); kiro-cli is not a
#: member. A row with no ``harness`` (written before the field) or one that
#: names no known backend counts as before.
#:
#: KAS (:data:`_RECORD_KEEPING_HARNESSES`) is a member too: its engine deletes a
#: session's record (an incognito chat, a sub-agent, a cron run), so its sessions
#: are counted from the rows, and a record still on disk adds only the tool calls
#: it holds beyond the rows' ``tool_calls`` (turns written before that field).
def _shard_counted_harnesses() -> frozenset[str]:
    """The known backends whose sessions are counted from the usage rows."""
    return frozenset(
        backend
        for backend in ACP_BACKENDS_KNOWN
        if backend in _RECORD_KEEPING_HARNESSES
        or not capabilities_for(backend).writes_crew_readable_transcript
    )


#: The harnesses whose per-session record the Session Activity parse reads but whose
#: sessions are counted from the rows. A row of one is keyed on its
#: ``acp_session_id``, the name of the record's directory.
_RECORD_KEEPING_HARNESSES = frozenset({ACP_BACKEND_KAS})


_SHARD_COUNTED_HARNESSES = _shard_counted_harnesses()


def _token_usage_dir() -> Path:
    """Per-turn usage shard directory: the override, else the live data home's."""
    if _TOKEN_USAGE_DIR is not None:
        return _TOKEN_USAGE_DIR
    return _usage_rows.token_usage_dir()


def _shard_path_for(ts: datetime) -> Path:
    """Return the daily shard path for the usage day of ``ts`` (:func:`usage_zone`).

    Shards are partitioned by the user's day so the file boundary matches the
    day boundary the dashboard chart renders against. A shard written before
    the ``timezone`` setting was read keeps the process zone's name, and the
    window reader allows for it.
    """
    return _token_usage_dir() / f"{usage_day(ts, usage_zone()).isoformat()}.jsonl"


def _shards_in_window(days: float, until: float | None = None) -> list[Path]:
    """Return shards whose date falls inside the last ``days`` days, oldest day first.

    :func:`kiro_crew.usage_rows.shards_in_window` over this store's directory
    (:func:`_token_usage_dir`, which honours the ``_TOKEN_USAGE_DIR`` override) at this
    module's clock, so a patch of either through the usage facade moves the window.
    ``until`` (an epoch) anchors the window's END instead of now.
    """
    return _usage_rows.shards_in_window(
        days, until, directory=_token_usage_dir(), now=datetime.now()
    )


#: Default window (in days) for a spend request that names no window, and the
#: fixed window ``slot_spend`` sums for the Sessions table. The Telemetry panel's
#: range control can now ask ``cost_breakdown`` for any other window, so the
#: Spend card and the Sessions table agree only while the panel shows this
#: default; with another range picked they may legitimately differ.
SPEND_WINDOW_DAYS = 7


#: The shortest rolling (``days``) window. Fractions above it are honoured.
_MIN_ROLLING_DAYS = 1.0


#: The widest window the Telemetry panel's range control may ask for. Wider
#: requests are clamped to it rather than refused. The per-turn shards are never
#: pruned, so this is a read-cost ceiling, not a retention fact: the spend view
#: reads TWICE the window (for its preceding-period comparison), and 180 daily
#: shards is the most one 5s poll should open.
MAX_WINDOW_DAYS = 90


class TimeWindow(NamedTuple):
    """An effective ``[start, end)`` reporting window, in epoch seconds.

    ``rolling`` means the end tracks "now": the window was asked for as a length
    (``days``), not as a fixed range. Readers keep passing ``until=None`` for a
    rolling window so their caches key on the LENGTH, not on a ``now`` that
    changes every request and would never hit.
    """

    start: float
    end: float
    rolling: bool

    @property
    def days(self) -> float:
        return (self.end - self.start) / 86400

    @property
    def until(self) -> float | None:
        """The ``until`` readers take: ``None`` for a rolling window."""
        return None if self.rolling else self.end


def _parse_bound(raw: str) -> float | None:
    """One ``since``/``until`` query value as epoch seconds, or ``None`` if unusable.

    Epoch seconds only: the panel sends its local-midnight bounds that way so the
    browser's timezone decides what a calendar day is.
    """
    raw = raw.strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def resolve_window(
    *,
    days: str | None = None,
    since: str | None = None,
    until: str | None = None,
    default_days: float,
    now: float | None = None,
) -> TimeWindow:
    """Turn the raw ``days`` / ``since`` / ``until`` query values into a window.

    Never refuses: anything out of range is CLAMPED, because a range control
    that errors on an over-wide pick leaves the panel blank. The end is capped
    at now (rounded up to the minute), the start at ``MAX_WINDOW_DAYS`` before now,
    an inverted range is swapped, and a range that collapses to nothing
    becomes the day before its end, or the oldest legal day when its end
    sits at the start clamp.

    ``since`` or ``until`` makes the window fixed. ``days`` alone, or nothing,
    is rolling. Unparseable values fall back as if they were absent.
    """
    now = time.time() if now is None else now
    floor = now - MAX_WINDOW_DAYS * 86400
    # A fixed range's end is capped at the next minute boundary rather than at
    # the instant: a range that runs to "today" would otherwise carry a new
    # ``until`` on every 5s poll and miss every reader's cache. No row is
    # written in the future, so the extra seconds hold nothing.
    ceiling = math.ceil(now / 60) * 60
    start = _parse_bound(since) if since else None
    end = _parse_bound(until) if until else None
    if start is None and end is None:
        try:
            length = float(days) if days else float(default_days)
        except ValueError:
            length = float(default_days)
        if not math.isfinite(length):
            length = float(default_days)
        # One day is the shortest rolling window, as it was before ``days``
        # took fractions: a sub-day length would report minutes as "0.0 days".
        # A finite length at or below zero clamps up to it too, as main's
        # ``max(1, days)`` did; only a missing or unusable value takes the default.
        length = max(_MIN_ROLLING_DAYS, min(length, float(MAX_WINDOW_DAYS)))
        return TimeWindow(now - length * 86400, now, True)
    if end is None or end > ceiling:
        end = ceiling
    if start is None:
        start = end - float(default_days) * 86400
    if start > end:
        start, end = end, start
    end = min(max(end, floor), ceiling)
    start = max(start, floor)
    if end - start <= 0:
        start = max(end - 86400, floor)
    if end - start <= 0:
        # Both ends sat at the floor; the oldest legal day is all that is left.
        start, end = floor, floor + 86400
    return TimeWindow(start, end, False)


# Channels that ARE sessions but run without a person on the other end.
#
# A cron tick, the heartbeat and the task runner each have their own lifecycle —
# something scheduled them and they live and die on their own — so they are
# sessions, and they belong in a list keyed by session. They collapse to one `bg`
# category so they read as background work rather than as conversations.
#
# `other` and `unknown` are deliberately NOT here. `telemetry_channel_of` returns
# `other` for a key shape it does not recognise and `unknown` for an absent slot,
# so folding them in would bury every new surface under background — which is the
# precise failure this set is a DENYLIST to avoid. Membership is "background by
# nature", not "not recognised": an unclassified session stays visible under its
# own category, where it can be reported and fixed.
_BACKGROUND_CHANNELS = frozenset(
    {
        "cron",
        "heartbeat",
        "taskrunner",
        "workflow_pool",
        # A workflow STAGE's own session, which gained the ``workflow`` label
        # when the turn histogram needed one (it read ``other`` before, pooled
        # with unrecognised key shapes). Listed deliberately rather than left to
        # this set's fail-open behaviour: ``workflow_pool`` — the pool those
        # stages run on — is already background, and a stage is the same kind of
        # thing, so surfacing it as its own new panel category would split one
        # concept across two rows.
        "workflow",
        "background",
        "consolidation",
        "secretary",
    }
)


#: The one category that can be opened from the dashboard. Kept separate from
#: the category list because "is a session" and "has a route" are different
#: questions — a Telegram thread is a first-class session with nowhere for a
#: dashboard link to go, which is exactly what a "titled -> link it" rule gets
#: wrong.
NAVIGABLE_CATEGORY = "dashboard"


_LEGACY_TELEMETRY_SURFACES = {"task_runner": "taskrunner"}


def _canonical_telemetry_surface(surface: str) -> str:
    """Return the operational telemetry spelling used for new and stored rows.

    The alias keeps historical token shards comparable with current writes;
    artifact use-case labels are a separate schema and are not normalized here.
    """
    return _LEGACY_TELEMETRY_SURFACES.get(surface, surface)


def session_category(slot: str, app: str = "") -> str:
    """Classify *slot* into the session taxonomy the panel groups by.

    Returns ``app:<name>`` when the row was stamped with the app that owns the
    session (*app*, the token row's ``app`` field), because an app's slot key
    (``<app>-<id>``) matches no transport and would otherwise land in ``other``.
    Without a stamp it returns ``bg`` for a session that runs unattended,
    otherwise the transport it came from (``dashboard``, ``telegram``, ``slack``,
    …). Built on
    :func:`telemetry_channel_of` rather than matching key shapes here: that is
    the one place that knows every session-key form, so a surface it learns
    about is classified consistently for metrics and for this panel.

    A DENYLIST decides what is background, deliberately. If a new transport is
    added and ``_BACKGROUND_CHANNELS`` is not updated, the session shows up under
    its own new category — visible, reportable, fixable — whereas an allowlist of
    "real" transports would silently file it as background and bury it.
    """
    if app:
        return f"app:{app}"
    channel = telemetry_channel_of(slot) if slot else "unknown"
    return "bg" if channel in _BACKGROUND_CHANNELS else channel


def _coerce_int(value: Any) -> int:
    """Coerce ``value`` to ``int``, defaulting to 0 for non-numeric input.

    Keeps the emitted record JSON-serializable even if a caller passes a
    non-numeric context value, and keeps a row's infinite value (``json.loads``
    reads ``Infinity`` and ``1e999`` as ``inf``, which ``int`` refuses with
    ``OverflowError``) from failing the reader that holds it.
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
