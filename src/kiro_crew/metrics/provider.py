"""Telemetry provider wiring — builds the process-global ``MetricsRecorder``.

Consent + local-first:
  * ``telemetry.enabled`` defaults **True**: local recording is on unless the
    user turned it off. Settings > Privacy shows it, and a start prints a
    one-line notice once per notice version (see :mod:`metrics.notice`).
    When off, ``get_recorder()`` returns a no-op recorder.
  * Off switches: ``telemetry.enabled: false`` in ``~/.kiro/crew/config.json``
    (what Settings > Privacy and ``kirocrew telemetry disable`` write), the ``KIROCREW_TELEMETRY`` env var (``0``/``false``/``off``
    force-disables, ``1``/``true``/``on`` force-enables), or a truthy
    ``DO_NOT_TRACK``, which wins over everything. The env vars gate LOCAL
    collection only; network egress needs a destination AND
    :func:`outbound_consented`.
  * Opting in does NOT require a restart. The recorder is process-global and
    memoized, but ``get_recorder()`` re-resolves consent on a rate-limited window
    (``_CONSENT_RECHECK_SECS``) and rebuilds when it moved — so a config edit from
    the CLI, an editor, or another process starts (or stops) collection on its own.
    A caller that changed the setting itself can call ``shutdown()`` to apply it on
    the very next metric instead of waiting out the window.
  * When on, a ``PeriodicExportingMetricReader`` drains aggregated metrics to the
    local JSONL exporter under ``~/.kiro/crew/metrics``; OTLP readers need opt-in.

OSS-CLEAN: depends only on ``opentelemetry`` (Apache-2.0 / CNCF) + the stdlib +
the first-party config loader and metrics helpers. No Amazon-internal imports.

This module is imported lazily (on the first ``get_recorder()`` call), never
during ``config.loader``'s import chain, so its top-level ``config.loader``
import cannot form a cycle. Callers that reach it from inside that chain (e.g.
``acp.client``) MUST import ``get_recorder`` lazily — see the ``# circular
import`` note there.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import importlib.util
import json
import logging
import os
import platform
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import urlsplit

from kiro_crew import __version__, beacon, edition
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir, data_home, run_with_data_home
from kiro_crew.metrics import app_consent, consent_pins, destination_filter
from kiro_crew.metrics import harness as _harness
from kiro_crew.metrics import kiro_export, otlp_endpoints, otlp_governance, otlp_session
from kiro_crew.metrics import provider_flush as _provider_flush
from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_SCOPE

# The env-var pins and the export opt-in live in ``consent_pins`` (this module's
# line budget); they are re-exported here, the import path every caller uses.
from kiro_crew.metrics.consent_pins import (  # noqa: F401
    TELEMETRY_ENV_VAR,
    _config_unreadable,
    _consent_enabled,
    _held_consent,
    env_pin,
    env_pin_is_soft,
    outbound_consented,
    pin_env_var,
)
from kiro_crew.metrics.consent_worker_stacks import CONSENT_THREAD_NAME, describe_consent_workers
from kiro_crew.metrics.otlp_session import _destination_headers, _OwnHeadersOnly  # noqa: F401
from kiro_crew.metrics.recorder import MetricsRecorder
from kiro_crew.metrics.recorder_build import _agent_key, _Build, export_key  # noqa: F401
from kiro_crew.platform.context import (
    PlatformCompositionError,
    current_context,
    safe_context_call,
)

if TYPE_CHECKING:  # real types for annotations; never imported at runtime
    from collections.abc import Callable, Iterable

    from opentelemetry.sdk.metrics import MeterProvider as _MeterProviderT
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader as _ReaderT

    from kiro_crew.config.loader import TelemetryConfig
    from kiro_crew.platform.interfaces import OtlpDestination

# opentelemetry-sdk is a required dependency; the probe below covers a broken
# install (partial, --no-deps) where it is missing. This module is on the eager
# boot chain (cli.py -> dashboard -> ... -> skills.py -> get_recorder), so a hard
# import would break the whole gateway (and `kirocrew --version`) though
# telemetry defaults off. Instead it degrades to the no-op MetricsRecorder(None).
#
# The SDK is NOT imported at module scope: its metrics, export, view and
# resources modules cost ~57ms and ~120 modules on EVERY entry point (CLI, MCP
# stdio subprocesses). ``importlib.util.find_spec`` checks availability in
# ~0.9ms without running the package; the real imports happen in ``_load_otel``,
# called from ``_build_recorder`` after the consent gate, so only opted-in hosts
# pay.
#
# local_exporter loads in the same lazy step: its JsonlMetricExporter subclasses
# the SDK's MetricExporter. recorder.py uses OTel names only under TYPE_CHECKING,
# so it loads either way.


def _otel_importable() -> bool:
    """Whether the OTel metrics SDK can be imported, without importing it.

    ``find_spec`` on a dotted name imports the PARENT packages
    (``opentelemetry``, ``opentelemetry.sdk``) but not the metrics SDK itself,
    which is where the cost and the module-count blow-up live. It raises
    (rather than returning ``None``) when a parent is unimportable, so both
    outcomes are folded into ``False`` here.
    """
    try:
        return importlib.util.find_spec("opentelemetry.sdk.metrics") is not None
    except (ImportError, AttributeError, ValueError):
        return False


_OTEL_AVAILABLE = _otel_importable()

# Resolved on first use by ``_load_otel``. Kept as module globals (rather than
# locals in ``_build_recorder``) because tests substitute them by name —
# ``_load_otel`` only fills the ones that are still None, so a monkeypatched
# stand-in is never overwritten by the real class. Typed ``Any`` because they
# are lazily bound; the TYPE_CHECKING aliases above carry the real types for
# the annotations that need them.
MeterProvider: Any = None
PeriodicExportingMetricReader: Any = None
ExplicitBucketHistogramAggregation: Any = None
View: Any = None
Resource: Any = None
JsonlMetricExporter: Any = None


def _load_otel() -> bool:
    """Import the OTel metrics SDK into the module globals. True on success."""
    global MeterProvider, PeriodicExportingMetricReader
    global ExplicitBucketHistogramAggregation, View, Resource, JsonlMetricExporter
    try:
        from opentelemetry.sdk.metrics import MeterProvider as _MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader as _Reader
        from opentelemetry.sdk.metrics.view import (
            ExplicitBucketHistogramAggregation as _BucketAggregation,
        )
        from opentelemetry.sdk.metrics.view import View as _View
        from opentelemetry.sdk.resources import Resource as _Resource

        from kiro_crew.metrics.local_exporter import JsonlMetricExporter as _JsonlMetricExporter
    except ImportError:
        return False
    # Fill only what is still unset, so a test's substitute survives.
    if MeterProvider is None:
        MeterProvider = _MeterProvider
    if PeriodicExportingMetricReader is None:
        PeriodicExportingMetricReader = _Reader
    if ExplicitBucketHistogramAggregation is None:
        ExplicitBucketHistogramAggregation = _BucketAggregation
    if View is None:
        View = _View
    if Resource is None:
        Resource = _Resource
    if JsonlMetricExporter is None:
        JsonlMetricExporter = _JsonlMetricExporter
    return True


logger = logging.getLogger(__name__)

_SERVICE_NAME = "kirocrew"
_SCOPE = "kiro_crew"

# ``platform.machine()`` spellings -> OTel semantic-convention ``host.arch``
# values. Every environment attribute below is a CLOSED set: a spelling this
# map does not know folds to :data:`_ATTR_OTHER` rather than passing through,
# so an exotic platform cannot mint a label of its own.
_ARCH_BY_MACHINE = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "i386": "x86",
    "i686": "x86",
}
_KNOWN_OS_TYPES = frozenset({"linux", "darwin", "windows"})
#: ``platform.python_implementation()`` spellings, lowercased -- the four the
#: stdlib documents it can return. An interpreter outside this set folds to
#: :data:`_ATTR_OTHER` like every other environment reading, so a patched or
#: exotic runtime cannot mint a label of its own.
_KNOWN_RUNTIME_NAMES = frozenset({"cpython", "pypy", "jython", "ironpython"})
#: Fold target for any environment reading outside its known set. One shared
#: bucket, so "unknown" stays a single bounded label per attribute.
_ATTR_OTHER = "other"

# Explicit histogram bucket boundaries (milliseconds), applied PER INSTRUMENT via
# MeterProvider Views. OTEL's default boundaries top out at 10s, so anything
# slower lands entirely in the +Inf overflow bucket — and because
# `_pct_from_buckets` can only report an overflow bucket's LOWER bound, the
# derived p50/p90 then silently pin to the top boundary instead of reporting the
# real value. A single shared array cannot serve every instrument: sub-ms MCP
# acquires and multi-minute agent turns differ by six orders of magnitude, and
# sizing one array for both costs either resolution at the fast end or truth at
# the slow end.
#
# Each family below is sized to its instrument's MEASURED range:

# Sub-ms through a minute — pooled acquires, skill loads, HTTP requests.
# These are dominated by ~1ms values, so the fine end matters. The 60s ceiling
# exists because request duration excludes WebSocket upgrades and SSE streams,
# but ordinary slow endpoints (installers, long provisioning calls) do run past
# 30s, and any sample above the top bound has its percentile floored at that
# bound.
_FAST_BUCKETS_MS: list[float] = [
    0.5,
    1,
    2,
    5,
    10,
    25,
    50,
    100,
    250,
    500,
    1000,
    2500,
    5000,
    10000,
    30000,
    60000,
]

# Milliseconds through ~1 minute — session startup and other cold-start work.
# Sized for startup, which spans a 0.5ms set_model phase through 15-25s cold
# spawns.
_STARTUP_BUCKETS_MS: list[float] = [
    1,
    5,
    10,
    25,
    50,
    100,
    250,
    500,
    1000,
    2000,
    3000,
    5000,
    7500,
    10000,
    15000,
    20000,
    30000,
    45000,
    60000,
]

# One second through one hour — agent turns. A turn is an entire agent loop
# (model calls plus every tool round-trip, and any wait on an interactive
# approval prompt), so minutes are ordinary and buckets extend to an hour so a
# multi-minute turn is not floored into an overflow bucket. Resolution is
# deliberately densest between 1 and 10 minutes, where turns actually land.
_TURN_BUCKETS_MS: list[float] = [
    1000,
    2500,
    5000,
    10000,
    20000,
    30000,
    45000,
    60000,
    90000,
    120000,
    180000,
    300000,
    450000,
    600000,
    900000,
    1200000,
    1800000,
    2700000,
    3600000,
]

# Watchdog idle-at-decision. The watchdog consults the oracle from
# check_after_secs (60s) and the default hard cap is 1h (3600s,
# tool_stall_hard_cap_secs), so the range is 1s .. 4h — headroom above the cap
# because per-agent overrides can raise it; densest around the window
# boundaries (300s stale / 900s model-silent / 3600s cap) that the
# distribution is meant to tune. Sub-minute bounds exist because tests and
# per-agent overrides can legitimately act earlier than the default 60s gate.
_WATCHDOG_IDLE_BUCKETS_MS: list[float] = [
    1000,
    5000,
    15000,
    30000,
    60000,
    120000,
    180000,
    300000,
    450000,
    600000,
    900000,
    1800000,
    3600000,
    5400000,
    7200000,
    10800000,
    14400000,
]

# Sub-ms through one hour — a single tool round-trip. The widest span of any
# family here, and both ends are real: a cached file read returns in well under
# a millisecond while a build or test run invoked through the execute tool runs
# for minutes. The fine end is copied from _FAST_BUCKETS_MS because reads
# dominate the population by count, and the ceiling matches _TURN_BUCKETS_MS
# because a tool call cannot outlive the turn that contains it.
_TOOL_CALL_BUCKETS_MS: list[float] = [
    0.5,
    1,
    2,
    5,
    10,
    25,
    50,
    100,
    250,
    500,
    1000,
    2500,
    5000,
    10000,
    30000,
    60000,
    120000,
    300000,
    600000,
    1800000,
    3600000,
]

# One second through one week — session lifetime. Sessions are the only
# instrument here measured in hours and days: a speculative session removed
# before its first turn lives seconds, while a dashboard tab left open across a
# working week is ordinary. Resolution is densest from a minute to a few hours,
# where interactive sessions land, and the 7-day ceiling exists so a long-lived
# tab is not floored into an overflow bucket. Sub-minute bounds are kept because
# the short-lived teardown paths (unclaimed, destroyed) are a real population
# whose distribution would otherwise collapse onto one boundary.
_SESSION_BUCKETS_MS: list[float] = [
    1000,
    5000,
    15000,
    30000,
    60000,
    300000,
    900000,
    1800000,
    3600000,
    7200000,
    14400000,
    28800000,
    43200000,
    86400000,
    172800000,
    259200000,
    604800000,
]

# Instrument name -> boundaries. This map is the COMPLETE set of kirocrew
# duration histograms: the Views below are built from it and there is no
# catch-all, because the OTEL SDK applies EVERY matching View rather than the
# first, so a per-instrument View plus a catch-all would emit two conflicting
# streams under one metric name.
#
# Consequence: a new histogram missing from this map falls back to OTEL's
# default 10s-ceiling boundaries. `test/metrics/test_provider_bucket_views.py`
# fails when a histogram metric name in the source has no entry here — add the
# instrument to this map when you add the metric. All values are ms — the
# dashboard's generic aggregation reports a histogram under *_ms keys unless its
# emitting module declares a non-millisecond unit for it, so a non-ms instrument
# registered here would surface 1000x off there. A histogram that is NOT a
# duration therefore belongs in `_HISTOGRAM_BUCKETS_BY_UNIT` below, whose
# instruments the dashboard reads under unit-neutral keys instead.
_HISTOGRAM_BUCKETS_MS: dict[str, list[float]] = {
    "kirocrew.gateway.request.duration": _FAST_BUCKETS_MS,
    "kirocrew.db.query.duration": _FAST_BUCKETS_MS,
    "kirocrew.mcp.backend.acquire.duration": _FAST_BUCKETS_MS,
    "kirocrew.skill.lazy_load.duration": _FAST_BUCKETS_MS,
    # Per-section first-turn context assembly. The spread within ONE build is
    # the widest of any instrument here: trivial string appends land under a
    # millisecond while a section that performs a query embedding reaches
    # several seconds. _FAST_BUCKETS_MS spans 0.5ms..60s, so the sub-ms sections
    # keep resolution and a slow embed stays below the top bound instead of
    # collapsing into +Inf.
    "kirocrew.context.section.duration": _FAST_BUCKETS_MS,
    # Telegram Bot API round-trips: typically 50-500ms, but a 429 retry_after
    # wait or a transport timeout reaches seconds -- _FAST_BUCKETS_MS spans
    # 0.5ms..60s, which covers both without flooring the tail percentiles.
    "kirocrew.telegram.api.duration": _FAST_BUCKETS_MS,
    "kirocrew.session.startup.duration": _STARTUP_BUCKETS_MS,
    # User message → first visible token. Warm turns land at 1-5s (model
    # latency), a cold first message adds the 5-25s spawn/handshake — the same
    # shape and range as startup, whose family is densest exactly there.
    "kirocrew.chat.first_token.duration": _STARTUP_BUCKETS_MS,
    "kirocrew.mcp.lazy_load.duration": _STARTUP_BUCKETS_MS,
    "kirocrew.gateway.boot.duration": _STARTUP_BUCKETS_MS,
    "kirocrew.turn.duration": _TURN_BUCKETS_MS,
    # The exportable twin of kirocrew.turn.duration (metrics/turns.py): the same
    # turns, so the same buckets.
    "kirocrew.turn.completed.duration": _TURN_BUCKETS_MS,
    "kirocrew.tool.call.duration": _TOOL_CALL_BUCKETS_MS,
    # Answered decision calls: a hosted provider answers in ~100-200ms, a local
    # model in a few hundred, and the session-LLM lane in seconds up to its 60s
    # ceiling. _FAST_BUCKETS_MS (0.5ms..60s) covers all three.
    "kirocrew.decisions.latency": _FAST_BUCKETS_MS,
    "kirocrew.session.duration": _SESSION_BUCKETS_MS,
    "kirocrew.watchdog.idle.duration": _WATCHDOG_IDLE_BUCKETS_MS,
    # Embedding queue wait + inference time, both ms. Neither name ends in
    # `.duration`; the guard test finds histograms by their emit calls, not by
    # name. _FAST_BUCKETS_MS because a warm local embed is single-digit ms and
    # a cold model load or a long batch reaches seconds.
    "kirocrew.embed.queue_wait": _FAST_BUCKETS_MS,
    "kirocrew.embed.inference": _FAST_BUCKETS_MS,
    # Event-loop lag per adaptive-controller sample. Healthy is sub-millisecond
    # to a few ms; a stall that trips the controller is 250ms to seconds, and
    # _FAST_BUCKETS_MS (0.5ms..60s) resolves both ends.
    "kirocrew.loop.lag_ms": _FAST_BUCKETS_MS,
    # Observed round-trip of an escalated liveness probe the daemon ANSWERED.
    # Its range is 0-20s: the fast 2s ping missed first, but that miss can be an
    # instant connect refusal rather than a 2s timeout, so a local escalated
    # round-trip can answer well under 2s, while a saturated one runs up to the
    # _LIVENESS_ESCALATED_TIMEOUT_SECS (20s) cap. _FAST_BUCKETS_MS (0.5ms..60s)
    # keeps resolution across that whole span and leaves headroom above the cap
    # rather than flooring the tail into +Inf.
    "kirocrew.mcp_gateway.liveness.escalated_latency_ms": _FAST_BUCKETS_MS,
}

# Per-turn billed amount. Calibrated against 17,240 real per-turn credit rows
# from a kiro-backend install: min 0.03, p10 0.076, p50 6.8, p90 53, p99 155,
# max 658 — four and a half decades, so the array is one-bound-per-half-decade
# rather than dense anywhere. The bottom bound sits BELOW the observed minimum
# and the top two decades above the observed maximum, because a sample outside
# the explicit range has its percentile floored at the nearest bound (the
# overflow artifact `_HISTOGRAM_BUCKETS_MS` documents), and credit pricing is not
# ours to hold still.
_CREDIT_BUCKETS: list[float] = [
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2.5,
    5,
    10,
    25,
    50,
    100,
    250,
    500,
    1000,
    2500,
]

# The same shape in dollars, one decade lower: a claude_code turn bills
# fractions of a cent at the low end and tens of dollars for a long tool-heavy
# turn. This is the one array here with NO local calibration — the host these
# bounds were sized on runs the kiro backend, so every `cost_usd` row it has is
# zero (the two are mutually exclusive by the "whichever is non-zero" contract).
# Sized from published per-token pricing against the observed token range
# instead, and worth re-checking against real rows once a claude_code host
# reports.
_USD_BUCKETS: list[float] = [
    0.001,
    0.0025,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1,
    2.5,
    5,
    10,
    25,
    50,
    100,
]

# Resident set of one kirocrew process, in BYTES because that is the unit the
# reader returns and converting at the emitter would make the boundary array and
# the instrument disagree. Base-2 bounds so each one is a recognisable memory
# size rather than a rounded decade.
#
# Density sits between 256 MiB and 4 GiB: that is where a gateway and a
# tool-heavy agent process actually live, and it is the region where the answer
# to "is the fleet near its memory ceiling" changes. The bottom bound is below
# any Python process that has finished importing, and the top is well above the
# largest process seen, because a sample outside the explicit range has its
# percentile floored or capped at the nearest bound (the overflow artifact
# `_HISTOGRAM_BUCKETS_MS` documents) and host memory is not ours to hold still.
_RSS_BUCKETS_BYTES: list[float] = [
    32 * 1024**2,
    64 * 1024**2,
    128 * 1024**2,
    192 * 1024**2,
    256 * 1024**2,
    384 * 1024**2,
    512 * 1024**2,
    768 * 1024**2,
    1024**3,
    1536 * 1024**2,
    2 * 1024**3,
    3 * 1024**3,
    4 * 1024**3,
    6 * 1024**3,
    8 * 1024**3,
    16 * 1024**3,
]

# Share of the whole machine burned by one process: a dimensionless ratio where
# 1.0 is every logical core saturated.
#
# Dense at the BOTTOM, which is the opposite of the amount arrays above and is
# the whole point. A CPython process is mostly one runnable thread, so on a
# 32-core host a fully busy process measures about 0.03 — put another way, the
# entire interesting range on a large host sits inside what a linear array would
# call its first bucket. Bounds above 1.0 are kept because
# :func:`process_gauges.cpu_utilization` deliberately does not clamp: nothing
# samples the clock and the kernel's accounting at the same instant, so a
# saturated process can measure marginally over 1.0, and a bound above it keeps
# that readable as "pegged" instead of silently capping the top percentile.
_CPU_RATIO_BUCKETS: list[float] = [
    0.001,
    0.0025,
    0.005,
    0.01,
    0.02,
    0.04,
    0.06,
    0.08,
    0.1,
    0.15,
    0.25,
    0.4,
    0.6,
    0.8,
    1.0,
    1.25,
]

# Non-duration histograms: instrument name -> boundaries, in the instrument's
# OWN unit. A SEPARATE map from _HISTOGRAM_BUCKETS_MS on purpose — that map's
# contract is "all values are ms", which the dashboard's generic aggregation
# relies on when it reports a histogram under `*_ms` keys by default, and adding
# a credit or a dollar amount to it would make both the contract and the reported
# key a lie. `test_provider_bucket_views.py` guards the split in both
# directions off the emitted `unit=`, NOT off the name suffix: nothing here is a
# millisecond instrument, nothing there is anything else, and every histogram
# instrument in the source must appear in exactly one of them. The suffix would
# be the wrong test — `kirocrew.embed.queue_wait` and `.inference` above are ms
# and do not carry it, which is the whole reason the guard reads units.
#
# The dashboard reads every entry here under unit-neutral keys rather than
# `*_ms` ones. It resolves which names those are from the emitting module's own
# unit declaration (`events.NON_MS_HISTOGRAM_UNITS`, merged in
# `handlers/telemetry.py` the same way lifetime-total gauge names are), so a new
# entry below is not silently reported as a duration.
_HISTOGRAM_BUCKETS_BY_UNIT: dict[str, list[float]] = {
    "kirocrew.turn.credits": _CREDIT_BUCKETS,
    "kirocrew.turn.cost_usd": _USD_BUCKETS,
    # Sampled at the adaptive controller's existing tick. A gauge of the same
    # quantity ships beside each of these; the histogram exists because a gauge
    # merged across instances keeps only min, max and mean, so a fleet-wide
    # percentile is not recoverable from it at any storage layer.
    "kirocrew.process.memory.rss_sampled": _RSS_BUCKETS_BYTES,
    "kirocrew.process.cpu.utilization": _CPU_RATIO_BUCKETS,
}


def histogram_bounds() -> dict[str, list[float]]:
    """Every kirocrew histogram's explicit boundaries, ms and non-ms alike.

    One mapping so the View list below has a single source, and so the guard test
    can assert completeness over the whole instrument set rather than over the
    duration family alone. The two maps are disjoint (asserted), so merge order
    cannot hide an entry.
    """
    return {**_HISTOGRAM_BUCKETS_MS, **_HISTOGRAM_BUCKETS_BY_UNIT}


_lock = threading.Lock()
_recorder: Optional[MetricsRecorder] = None
_initialized = False
_provider: Optional["_MeterProviderT"] = None

# Consent is not fixed for the life of the process. `kirocrew config set
# telemetry.enabled true` writes config.json from a SEPARATE process, so a
# recorder built at first use stays a no-op afterwards and the documented CLI
# path silently records nothing until the next restart — while the dashboard,
# which reads config live, reports collection as on.
#
# Re-resolving consent on every metric call would put a config stat behind every
# counter and histogram, so the recheck is rate-limited: at most one re-resolve
# per _CONSENT_RECHECK_SECS. That bounds how long an out-of-band change goes
# unnoticed without charging the hot path, which sees only a monotonic compare.
# A config write inside the gateway does not wait: the config-watcher applier
# (``watch_config``) calls shutdown() and the next metric rebuilds.
_CONSENT_RECHECK_SECS = 30.0
# Consent the live recorder was built with, and when it was last verified.
# ``None`` means "no live recorder", so the next call builds rather than compares.
_built_consent: Optional[bool] = None
# ``outbound_consented`` at build time (``None``: no destination). Apart from
# ``_built_consent``: deleting a written ``true`` keeps recording but not export.
_built_outbound: Optional[bool] = None
_consent_checked_at = 0.0
# The ``agent.acp_backend`` / ``agent.provider`` pair the live recorder's
# ``kirocrew.harness`` resource attribute was read from (see ``_agent_key``).
# The consent worker compares it too, so a process that registers no config
# watcher (the MCP gateway daemon) still relabels after a harness switch.
_built_agent_key: object = None
# Fingerprint of the endpoint settings the live recorder's OTLP readers were built
# from (see ``_endpoints_key``). Compared by the consent worker next to
# ``_built_agent_key``, so a process with no config watcher drops the reader of
# an entry that was disabled or removed.
_built_endpoints_key: object = None
# Bumped whenever the live recorder is dropped. An off-thread rebuild captures it
# and refuses to install if it moved, so a disable that lands mid-build cannot be
# undone by the build finishing afterwards.
_build_generation = 0
# True once this process has built a recorder. A later build is therefore a
# REbuild, which must go off-thread even when `shutdown()` cleared the state —
# otherwise the config route's own write would put the SDK import back on the loop.
_ever_built = False
# True while a consent-check worker is running, so a busy window does not spawn one
# thread per request. Set after the worker started and cleared in its finally, so
# neither a crash nor a failed start strands the check.
_check_in_flight = False


def _default_metrics_dir() -> Path:
    return config_dir() / "metrics"


#: Resource attribute naming which Kiro Crew process published a series, for the
#: processes that need telling apart. Only the MCP gateway daemon sets it today;
#: every other process leaves it ABSENT, so their resources (and series) are
#: unchanged. Without it the daemon's ``kirocrew.process.*`` gauges carry the same
#: resource keys as the main process's and differ only in ``process.pid``.
RESOURCE_ATTR_PROCESS_ROLE = "kirocrew.process.role"
#: Its only value: the MCP gateway daemon. A second role gets its own flag (and
#: a closed set) when a second process has a caller for it.
PROCESS_ROLE_GATEWAYD = "gatewayd"

_is_gatewayd = False


def mark_gatewayd_process() -> None:
    """Stamp every resource this process builds from now on as the gateway daemon.

    Called once, by gatewayd, before its first ``get_recorder()``: a resource is
    built once per recorder, and a role that appears mid-life reads downstream
    as a new series set.
    """
    global _is_gatewayd
    _is_gatewayd = True


def _resource_attributes(harness: str) -> "dict[str, str | int]":
    """Resource attributes for the MeterProvider.

    *harness* is the install's configured default harness, already mapped to
    its closed value by :func:`kiro_crew.metrics.harness.set_configured`.
    Required: :func:`_build_recorder`, the only caller, has just loaded the
    config, so every exported series carries ``kirocrew.harness``. It sits beside ``kirocrew.process.role``
    because it is the same kind of label: one value per process, read once per
    recorder. A config change to ``agent.acp_backend`` or ``agent.provider``
    rebuilds the recorder (:func:`watch_config`), so the label follows it.

    A resource attribute becomes a LABEL on every series this process exports,
    which cuts both ways: it is the only place fleet-level GROUP BYs can come
    from, and any unbounded value here multiplies every instrument's series
    count. So every attribute is a closed set or explicitly clamped, and every
    probe fails soft -- a failed read omits the attribute rather than losing
    telemetry or inventing a value.

    ``service.instance.id`` is set EXPLICITLY to the persisted install id
    rather than left to the SDK, whose default identifies a PROCESS: a fresh
    UUID per restart starts a brand-new series set every time -- fast,
    pure-cost growth on desktops, which restart constantly -- and it severs
    "this install over time" across restarts. Machines must still be separable
    (a fleet percentile is computed ACROSS series; identical labels would
    collide every host into one series), which is why the id exists at all.
    It is a random UUID persisted on disk, deliberately NOT derived from
    hostname or username, which on a corporate desktop routinely embed the
    employee's alias.

    ``process.pid`` (OTel semconv) carries the PROCESS identity SEPARATELY:
    one install runs several telemetry-enabled processes at once (the gateway
    plus spawned agents/apps each build their own recorder -- the reason the
    local exporter shards per PID), and with an install-scoped resource alone
    their per-process gauges and cumulative counters would interleave into one
    corrupted series at any OTLP backend. The pid makes each process its own
    resource; the install id groups them back together for fleet questions
    (distinct devices, per-install rollups). PID reuse across restarts reads
    as an ordinary counter reset downstream.

    This function only ever READS the install id (``create=False``: one stat
    + a 32-byte read, the same class as the config fingerprint check). The
    single WRITE that can create it lives in :func:`_build_recorder`'s live
    branch, immediately before this call, so a resource is labelled from the
    very first export rather than acquiring its identity mid-life -- a
    mid-life resource swap reads downstream as a brand-new series set, which
    is a worse outcome than the ~1ms it would save. Keeping the mint in the
    build path rather than in a rebuild worker is also what lets this module
    hold no backfill state at all. Residual, accepted: omitting the key does
    NOT yield an unlabelled resource -- the SDK substitutes its own
    per-process UUID (measured: a dashed 36-char uuid4, versus our 32-char
    hex) -- so a host whose mint FAILS (unwritable data dir) falls back to
    exactly the per-restart series churn this attribute exists to prevent.
    That is the cost of a broken data dir, not of a fresh install: minting
    before the first build means there is no startup window in which the
    substitute can reach an export at all. Local shards stay unambiguous
    either way, because the exporter stamps per-process identity on every
    line.

    ``service.version`` is the release-clamped build version
    (:func:`beacon.release`, the same clamp the beacon ships). Without it
    nothing in a payload identifies the build that produced it, so
    release-over-release comparison degenerates to comparing time ranges --
    which a gradual rollout muddies, since both versions report into the same
    buckets. With the label it is a GROUP BY. The clamp matters as much as the
    field: a raw dev/nightly ``__version__`` carries a per-build stamp, so an
    unclamped value would mint a new series set per build.

    The environment attributes (``os.type``, ``host.arch``,
    ``process.runtime.name``/``version``) follow the OTel semantic conventions
    and are CLOSED sets: readings outside the known values fold to
    :data:`_ATTR_OTHER`, and the runtime version is clamped to ``major.minor``
    (the patch level adds cardinality without answering anything the minor
    does not -- the beacon's rule). ``host.cpu.logical_count`` is what lets
    ``kirocrew.process.cpu.seconds`` be normalized into a machine percentage
    downstream: the core count exists only client-side, so it must travel
    with the data.

    Deliberately absent:

      * the distribution channel. The beacon's data-minimization pass REMOVED
        its channel field because channel sharply narrows the crowd a stable id
        hides in (a nightly population is small by definition). Stamping it on
        every metric payload would quietly undo that decision; re-adding it is
        a consent-inventory question, not a code convenience.
      * an install type (desktop / cli / remote-gateway). There is no reliable
        detection today; a guessed label would be confidently wrong.
    """
    attrs: "dict[str, str | int]" = {"service.name": _SERVICE_NAME}
    try:
        # Process identity, SEPARATE from install identity: several
        # telemetry-enabled processes run per install, and without a
        # per-process resource their gauges/counters interleave into one
        # corrupted series at any OTLP backend.
        attrs["process.pid"] = int(os.getpid())
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("process.pid resource attr unavailable: %s", exc)
    if _is_gatewayd:
        attrs[RESOURCE_ATTR_PROCESS_ROLE] = PROCESS_ROLE_GATEWAYD
    attrs[_harness.RESOURCE_ATTR_HARNESS] = harness
    try:
        attrs["service.version"] = beacon.release(__version__)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("service.version resource attr unavailable: %s", exc)
    try:
        os_type = platform.system().lower()
        attrs["os.type"] = os_type if os_type in _KNOWN_OS_TYPES else _ATTR_OTHER
        machine = platform.machine().lower()
        attrs["host.arch"] = _ARCH_BY_MACHINE.get(machine, _ATTR_OTHER)
        runtime = platform.python_implementation().lower()
        attrs["process.runtime.name"] = runtime if runtime in _KNOWN_RUNTIME_NAMES else _ATTR_OTHER
        # beacon.python_minor() owns the major.minor clamp and records why the
        # patch level is dropped; a second spelling here would be a rule with
        # two owners.
        attrs["process.runtime.version"] = beacon.python_minor()
        cores = os.cpu_count()
        if cores:
            attrs["host.cpu.logical_count"] = int(cores)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("environment resource attrs unavailable: %s", exc)
    try:
        install_id = beacon.install_id(create=False)
        if install_id:
            attrs["service.instance.id"] = install_id
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("stable install id unavailable: %s", exc)
    return attrs


#: "Read the policy ceiling now", as opposed to a snapshot a build passes in.
_READ_NOW = object()


def _endpoints_key(tel: object, ceiling: object = _READ_NOW) -> object:
    """A fingerprint of the endpoint settings the OTLP readers are built from.

    A sha256 over ``telemetry.otlp_endpoint`` and ``telemetry.otlp_endpoints``,
    so module state keeps no second copy of a header value. Compared as-is by the
    consent worker: a changed fingerprint means a reader may point at an entry
    that is gone or turned off. ``None`` when the values cannot be read.

    An LTS build adds the policy's ``capabilities.telemetry.otlp_endpoint``
    under *ceiling* (a build passes the snapshot its destinations came from), so a
    policy refresh that moves, adds, drops or newly permits it rebuilds the readers.
    """
    try:
        raw = [getattr(tel, "otlp_endpoint", None), getattr(tel, "otlp_endpoints", None)]
        if edition.is_lts():
            if ceiling is _READ_NOW:
                # A process with no context reads an already-composed provider
                # only: asking the factory here would compose before consent.
                try:
                    ceiling = getattr(current_context(), "governance", None)
                except PlatformCompositionError:
                    ceiling = getattr(_provider_memo, "governance_ceiling", None)
            raw.append(list(otlp_governance.policy_collector(ceiling)))
        blob = json.dumps(raw, sort_keys=True, default=repr)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()
    except Exception:
        return None


def _build_recorder() -> _Build:
    """Read config once and build a live or no-op recorder accordingly.

    Writes no module state. It resolves consent, and the caller records that
    alongside the recorder so a later recheck can tell whether the setting moved
    underneath a live recorder without re-reading config on every metric call.
    """
    # Consent is resolved BEFORE the availability checks so the recorded consent
    # always reflects the setting, even on a host that can never record. Leaving
    # it unset there would make every recheck window see a difference and rebuild
    # a no-op recorder in a loop.
    try:
        full_cfg = KiroCrewConfig.load()
        cfg = full_cfg.telemetry
    except Exception as exc:
        logger.warning("telemetry config load failed; metrics disabled: %s", exc)
        # Unknown rather than False: the next successful read re-resolves once.
        return _Build(MetricsRecorder(None), None, None)

    consent = _held_consent(full_cfg, _consent_enabled(cfg))
    agent_key = _agent_key(full_cfg)
    endpoints_key = _endpoints_key(cfg)
    if not consent:
        return _Build(MetricsRecorder(None), None, consent, agent_key, endpoints_key)

    if not _OTEL_AVAILABLE:
        # opentelemetry missing from the env closure. Degrade to the
        # no-op recorder instead of ever reaching this point via a crash.
        logger.warning("opentelemetry not installed; telemetry disabled")
        return _Build(MetricsRecorder(None), None, consent, agent_key, endpoints_key)

    # Consent granted — now pay for the SDK import (deferred from module scope
    # so the default-off path never does).
    if not _load_otel():
        logger.warning("opentelemetry not importable; telemetry disabled")
        return _Build(MetricsRecorder(None), None, consent, agent_key, endpoints_key)

    # Mint the persisted install id HERE, so the resource is labelled from the
    # first export, and so the built-in Kiro destination resolved below already
    # carries its hash as the ``machineId`` point attribute (``kiro_export``).
    # The one write on this path (mkdir + mkstemp + link, race-safe per
    # ``beacon.install_id``), once per install, and only with consent: a
    # disabled build returns earlier and creates nothing. Its cost is noise
    # beside this path's config load and ~57ms SDK import
    # (docs/system-specs/modules/metrics.md); a failed mint loses only the
    # attribute, never the recorder.
    try:
        beacon.install_id(create=True)
    except Exception:
        logger.debug("install id mint failed", exc_info=True)

    # Resolve egress destinations BEFORE any reader is started. Two reasons:
    # the seam belongs to the edition and a PlatformCompositionError from it must
    # not be folded into "telemetry init failed" below, and resolving first means
    # there is nothing started to reap if it goes wrong.
    # One policy snapshot for the destinations and the recorded key, so a refresh
    # landing mid-build moves the key the next recheck compares.
    ceiling = _policy_ceiling() if edition.is_lts() else _READ_NOW
    destinations = _otlp_destinations(cfg, ceiling)
    endpoints_key = _endpoints_key(cfg, ceiling)
    # Recording on alone exports only to the built-in Kiro destination (kiro_export).
    outbound: Optional[bool] = None
    if destinations:
        outbound = outbound_consented(full_cfg)
    if destinations and not outbound and not all(map(kiro_export.is_builtin, destinations)):
        logger.info(
            "telemetry export to configured destinations waits for an explicit opt-in "
            "to recording (telemetry.enabled: true in config.json, or KIROCREW_TELEMETRY=1)"
        )
    destinations = kiro_export.exported(destinations, outbound)
    exports = export_key(destinations)  # where a good build's points go (the epoch)
    from kiro_crew.metrics import feature_usage, personal_app_ids

    personal_ids = personal_app_ids.wanted_by(cfg, destinations)

    # PeriodicExportingMetricReader starts its ticker thread in __init__, so a
    # later raise (e.g. in MeterProvider) leaves it running and logging export
    # WARNINGs forever while metrics read as "disabled". Each reader joins this
    # list once built, and the except reaps them all. Bound BEFORE the try so
    # the except can still read it when the first constructor raises.
    started_readers: list = []
    try:
        directory = Path(cfg.local_dir).expanduser() if cfg.local_dir else _default_metrics_dir()
        started_readers.append(
            PeriodicExportingMetricReader(
                JsonlMetricExporter(
                    directory,
                    retention_days=cfg.retention_days,
                    max_total_mb=cfg.max_total_mb,
                ),
                export_interval_millis=float(cfg.export_interval_seconds) * 1000.0,
            )
        )
        # Opt-in OTLP egress: one reader per supplied destination, AFTER the local sink so
        # that one is always present. No destinations => local-only (the default). Each
        # reader joins started_readers as built, so a later failure reaps every earlier
        # one; only a destination that got a reader is in the export key.
        attached: list = []
        for dest in destinations:
            reader = _build_otlp_reader(
                dest, cfg, personal_ids=personal_ids or feature_usage.personal_ids_ever_wanted()
            )
            if reader is not None:
                started_readers.append(reader)
                attached.append(dest)
        otlp_names, exports = [d.name for d in attached], export_key(attached)
        otlp_active = bool(otlp_names)
        # Read from the SAME load as the telemetry section, so a rebuild after a
        # config change labels the new resource with the new harness. Also
        # records the Claude Code seam for the per-session ``harness`` point
        # attribute, so the two never disagree about it.
        harness = _harness.set_configured(getattr(full_cfg, "agent", None))
        resource_attrs = _resource_attributes(harness)
        provider = MeterProvider(
            metric_readers=started_readers,
            resource=Resource.create(resource_attrs),
            # One View per instrument, from histogram_bounds() (the ms families
            # plus the non-ms ones). Deliberately NOT a catch-all
            # `instrument_type=Histogram` View: the OTEL SDK applies every
            # matching View, so a catch-all alongside these would publish each
            # named instrument twice under one metric name with different
            # bounds, and the telemetry aggregator merges same-length bucket
            # arrays without comparing bounds — it would silently double the
            # counts. See the completeness guard test.
            views=[
                View(
                    instrument_name=name,
                    aggregation=ExplicitBucketHistogramAggregation(bounds),
                )
                for name, bounds in histogram_bounds().items()
            ],
        )
        logger.info(
            "telemetry enabled; local JSONL sink at %s (otlp=%s)",
            directory,
            "on" if otlp_active else "off",
        )
        if otlp_active:
            # Name the egress start on its own line: a file/CLI enable is trusted
            # and ungated, so this log is the only record that metrics began
            # leaving the machine. Destination NAMES only — the endpoint value is
            # never logged, and with more than one collector the name is the only
            # way to tell which one is live.
            logger.info(
                "telemetry OTLP export active; metrics leave this machine (%s)",
                ", ".join(otlp_names),
            )
        meter = provider.get_meter(_SCOPE)
        # Process-resource gauges (threads/fds/gc/rss/cpu) ride the same consent
        # gate: registered only on this live path, and their observable
        # callbacks run solely when a reader collects. Best-effort — a failure
        # (including an import failure in a broken install) loses these gauges,
        # never telemetry as a whole, so it must not reach the outer except.
        try:
            from kiro_crew.metrics.process_gauges import register_process_gauges

            register_process_gauges(meter)
        except Exception:
            logger.warning("process gauges unavailable", exc_info=True)
        # Install-inventory gauges (crons/skills/knowledge/MCP/toggles) ride the
        # same consent gate and the same observable-callback contract. Registered
        # in its OWN try so a failure in either set cannot cost the other one —
        # they read entirely different subsystems, and the process gauges must
        # not go dark because, say, the skills tree is unreadable.
        try:
            from kiro_crew.metrics.inventory_gauges import register_inventory_gauges

            register_inventory_gauges(meter)
        except Exception:
            logger.warning("inventory gauges unavailable", exc_info=True)
        # Crew log health: the write-behind's backlog and the eager fold queue depth.
        # Same consent gate, same observable-callback contract, and its OWN try for the
        # same reason: these read the crew log write-behind and the fold queue, and a
        # fault there must not take the other two sets dark. Their callbacks never BUILD
        # either one -- they read it only if it is already loaded -- so a collection on a
        # process that has committed no entry observes nothing rather than starting a
        # subsystem.
        #
        # This import is also what makes ``crew_log.bus``'s subscriber-error counter
        # live: that one resolves this module from ``sys.modules`` instead of importing
        # it, because it can run on a crew log write thread. See
        # ``crew_log_health.bus_subscriber_error``.
        try:
            from kiro_crew.metrics.crew_log_health import (
                register_crew_log_health_instruments,
            )

            register_crew_log_health_instruments(meter)
        except Exception:
            logger.warning("crew log health instruments unavailable", exc_info=True)
        # The session-tree roots gauge rides the same consent gate and the same
        # observable-callback contract. Its source is crew_log's session-tree
        # projection (read on the SDK's collect thread), so it lives in its own
        # crew-log module rather than in inventory_gauges; its OWN try keeps a failure
        # reading the tree from costing the inventory or process gauges.
        try:
            from kiro_crew.crew_log.otel_session_tree_roots import register_session_tree_gauge

            register_session_tree_gauge(meter)
        except Exception:
            logger.warning("session-tree gauge unavailable", exc_info=True)
        # Gauges over processes several sessions share (the MCP gateway pool, chat
        # runtime sharing): same consent gate and callback contract, each set in
        # its own try inside ``metrics/shared_process_gauges.py``.
        try:
            from kiro_crew.metrics.shared_process_gauges import register_shared_process_gauges

            register_shared_process_gauges(meter)
        except Exception:
            logger.warning("shared process gauges unavailable", exc_info=True)
        # Behavioral metrics get their own scope, so a downstream analytics
        # collector can admit them without taking the inventory gauges above.
        behavioral_meter = provider.get_meter(BEHAVIORAL_SCOPE)
        return _Build(
            MetricsRecorder(meter, behavioral_meter),
            provider,
            consent,
            agent_key,
            endpoints_key,
            outbound,
            personal_ids,
            exports,
        )
    except Exception as exc:
        logger.warning("telemetry init failed; metrics disabled: %s", exc)
        # Reap EVERY reader already started, not just the first: an egress
        # destination adds one each, so there can be several, and leaving any of
        # them ticking is the same orphan this branch exists to prevent.
        #
        # Off this thread, because a reader shutdown performs a final export and
        # joins its ticker with the SDK's 30s default.
        _reap_readers_detached(started_readers)
        failed = (MetricsRecorder(None), None, consent, agent_key, endpoints_key, outbound)
        return _Build(*failed, personal_ids, exports)  # what a good build would say


def _egress_degraded() -> tuple:
    """Report a provider that could not answer, then contribute no destinations.

    Separate from the call site because ``safe_context_call`` invokes a
    ``fallback_factory`` ONLY on the degrade path, which is what turns "the
    provider raised" into one WARNING a default install actually collects.
    """
    logger.warning(
        "telemetry provider raised while resolving OTLP destinations; "
        "OTLP egress disabled (local-only)"
    )
    return ()


def live_recorder_state() -> "tuple[bool, bool]":
    """(recording, exporting) of this process's live recorder right now."""
    live = _built_consent is True
    return live, live and (_built_outbound is True or kiro_export.last_build_kept())


def otlp_egress_active(cfg: "TelemetryConfig") -> bool:
    """Whether enabling collection under *cfg* would send metrics off this machine.

    The disclosure surfaces (the Privacy panel's ``otlp_configured``, and the
    config route that refuses to ENABLE collection from a switch offered as
    local-only) MUST answer this question from the same resolved destination set
    ``_build_recorder`` will attach — not from ``telemetry.otlp_endpoint``, which
    is only how the DEFAULT provider happens to name a destination. An edition
    that supplies its own collector would otherwise leave the panel reporting
    "nothing is exported" while metrics leave the machine: two answers to one
    consent question, which is the defect this seam must not introduce.

    RAISES when posture cannot be established, and that is deliberate: the two
    directions of "fail closed" are OPPOSITE here. At BUILD time an unresolvable
    provider must not export, so ``_otlp_destinations`` degrades to ``()`` and
    collection continues local-only. At GATE time it must not read as "no
    egress" — a caller that saw ``False`` would permit an enable that the
    provider, once recovered, turns into egress. So callers handle the raise: the
    config route answers 409, and the panel reports egress rather than promising
    local-only.

    A provider that does not IMPLEMENT the method is a different case and answers
    ``False``, not a raise. Providers are matched structurally with no inherited
    default and the contract assertion compares only a version integer, so an
    edition built before this seam composes fine and simply has no method. That
    is a KNOWN answer — it contributes no destination through this seam, exactly
    as ``_build_recorder`` concludes on the same host — so treating it as
    "unknown" would make the two surfaces disagree, report egress that provably
    cannot happen, and brick the dashboard's enable switch. An ``AttributeError``
    raised INSIDE an implementation still propagates: only an absent attribute is
    read as no-destinations.
    """
    return bool(otlp_egress_listing(cfg))


def otlp_egress_listing(cfg: "TelemetryConfig") -> "tuple[otlp_endpoints.Resolved, ...]":
    """Every destination enabling collection under *cfg* would send to, in order.

    The disclosure read behind :func:`otlp_egress_active`, and what the Privacy
    panel lists, each labelled with where it came from
    (:func:`otlp_endpoints.label_sources`). Same resolution as
    ``_otlp_destinations`` minus the policy host check, for the reason
    ``_otlp_destinations`` gives. A configured entry is listed even while
    something would refuse it at build time (an unset ``headers_env`` variable, a
    host the policy refuses today): that is a temporary "no" that can lift with no
    change by the person, so it must not read as "nothing leaves". Raises, like
    :func:`otlp_egress_active`, when posture cannot be established.
    """
    provider = _telemetry_provider()
    resolve = getattr(provider, "otlp_destinations", None)
    locked_cfg = _edition_locked_view(cfg)
    if locked_cfg is None:
        return ()
    # A provider without the method contributes nothing; the policy's collector
    # is still listed, as ``_otlp_destinations`` still builds it.
    supplied = resolve(locked_cfg) if resolve is not None else ()
    return otlp_endpoints.label_sources(
        _filter_metric_destinations((*(supplied or ()), *_policy_destinations())),
        locked_cfg,
    )


def _policy_destinations(ceiling: object = _READ_NOW) -> "tuple[OtlpDestination, ...]":
    """The collector ``capabilities.telemetry.otlp_endpoint`` names, in an LTS
    build. Empty when the policy names none, turns telemetry off, or cannot be read.
    """
    if not edition.is_lts():
        return ()
    endpoint = otlp_governance.policy_endpoint(
        _policy_ceiling() if ceiling is _READ_NOW else ceiling
    )
    return (otlp_governance.policy_destination(endpoint),) if endpoint else ()


#: The local values an LTS build ignores, with the value each reads as.
_LOCAL_EGRESS_BLANK: "tuple[tuple[str, Any], ...]" = (("otlp_endpoint", ""), ("otlp_endpoints", []))


def _edition_locked_view(cfg: "TelemetryConfig") -> "Optional[TelemetryConfig]":
    """*cfg* as a provider may read it in this build, or ``None`` for no egress at all.

    An LTS build blanks ``otlp_endpoint`` and ``otlp_endpoints``
    (:mod:`kiro_crew.edition_locks`, RFC D3): no governance key names an OTLP host
    yet, so no remote rule allowed the local values. Done here, before any provider
    sees it, so an edition's own provider cannot read the local values either;
    destinations it declares itself stay.
    A config this cannot copy answers ``None`` rather than pass the values on.
    """
    from kiro_crew.edition_locks import local_enable_locked

    local_egress = {key: blank for key, blank in _LOCAL_EGRESS_BLANK if getattr(cfg, key, None)}
    if not local_egress or not local_enable_locked("telemetry.otlp_hosts"):
        return cfg
    if not dataclasses.is_dataclass(cfg) or isinstance(cfg, type):
        return None
    return dataclasses.replace(cfg, **local_egress)


#: A process that does not install a platform context names where its telemetry
#: provider comes from here (see :func:`use_telemetry_provider`). ``None`` -- every
#: process that boots the platform -- reads ``current_context().telemetry``.
_provider_factory: "Optional[Callable[[], object]]" = None
_provider_memo: Optional[object] = None
_provider_lock = threading.Lock()


def use_telemetry_provider(factory: "Optional[Callable[[], object]]") -> None:
    """Resolve OTLP destinations through *factory* instead of the platform context.

    For a process that never runs ``boot_platform`` (the MCP gateway daemon). On a
    non-standalone profile ``current_context()`` raises there, so without this its
    metrics never leave the local sink. The factory is called lazily, at most once
    successfully, and only from a recorder build that already passed the consent
    gate -- so an off-consent process never composes anything. A factory that
    raises is retried on the next build and costs only egress, never collection.
    ``None`` restores the platform-context path.
    """
    global _provider_factory, _provider_memo
    with _provider_lock:
        _provider_factory = factory
        _provider_memo = None


def _telemetry_provider() -> object:
    """The telemetry provider whose ``otlp_destinations`` this process honours."""
    global _provider_memo
    factory = _provider_factory
    if factory is None:
        return current_context().telemetry
    with _provider_lock:
        if _provider_memo is None:
            _provider_memo = factory()
        return _provider_memo


def _filter_metric_destinations(
    supplied: "Iterable[OtlpDestination] | None",
) -> "tuple[OtlpDestination, ...]":
    """Keep only the destinations this core would build a METRIC reader for.

    Deny-by-default: a destination is kept only when it positively names an
    ``endpoint`` AND the ``"metrics"`` signal. A descriptor that is
    half-populated, or one aimed at a signal this core does not emit, contributes
    nothing rather than being coerced into an egress nobody asked for.
    """
    kept = []
    for dest in supplied or ():
        endpoint = str(getattr(dest, "endpoint", "") or "").strip()
        signals = frozenset(getattr(dest, "signals", ()) or ())
        if not endpoint or "metrics" not in signals:
            continue
        kept.append(dest)
    return tuple(kept)


def _policy_redactor() -> "Callable[[str], str] | None":
    """The redaction OTLP SEL rows go through when this process has no context.

    ``None`` -- the SEL's own ``redact_via_context`` -- whenever a context exists.
    Without one, the composed companion provider's ``governance_redact``.
    """
    try:
        current_context()
        return None
    except PlatformCompositionError:
        pass
    try:
        redact = getattr(_telemetry_provider(), "governance_redact", None)
    except Exception:
        return None
    return redact if callable(redact) else None


def _policy_ceiling() -> object | None:
    """The policy ceiling OTLP export is held to in this process, or ``None``.

    The platform context's, when the process has one. A process that never boots
    the platform on a non-standalone profile (the MCP gateway daemon) has none; its
    composed companion provider carries the companion's ceiling instead
    (``bootstrap.compose_telemetry_provider``), and before composition it has no
    destinations at all.

    ``otlp_governance.UNEVALUABLE`` when neither answers: the context failed to
    compose and the provider carries no ceiling of its own (for instance a
    standalone daemon whose policy could not be read). Every host is refused then;
    a failure to load the policy is not the absence of one.
    """
    try:
        return getattr(current_context(), "governance", None)
    except PlatformCompositionError:
        pass
    try:
        provider = _telemetry_provider()
    except Exception:
        return otlp_governance.UNEVALUABLE
    if not hasattr(provider, "governance_ceiling"):
        return otlp_governance.UNEVALUABLE
    return getattr(provider, "governance_ceiling", None)


def _otlp_destinations(
    cfg: "TelemetryConfig", ceiling: object = _READ_NOW
) -> "tuple[OtlpDestination, ...]":
    """Resolve the metric egress destinations the active edition supplies.

    The core owns WHAT may leave this machine (consent, attribute sanitisation,
    the views, batching); an edition owns only WHERE it goes, which it declares
    through ``TelemetryProvider.otlp_destinations``. The public default turns
    ``telemetry.otlp_endpoint`` into exactly one destination, so a standalone
    build behaves as it did when this module constructed that exporter itself
    (then each list entry, then ``metrics/kiro_export.py``'s destination).

    Lenient by design, unlike :func:`otlp_egress_active`: on this path an
    unresolvable provider must not export, so it contributes nothing and
    collection continues local-only.

    An LTS build hands every provider a blank ``otlp_endpoint``
    (:mod:`kiro_crew.edition_locks`, RFC D3): the local value names no host a
    remote rule allowed. Destinations the edition's own provider declares stay.
    """
    locked_cfg = _edition_locked_view(cfg)
    if locked_cfg is None:
        return ()
    cfg = locked_cfg
    try:
        supplied = safe_context_call(
            lambda: _telemetry_provider().otlp_destinations(cfg),  # type: ignore[attr-defined]
            # A raising provider contributes NOTHING, but it must not do so
            # quietly: safe_context_call's own log_message is debug-level, and a
            # default install collects WARNING and above, so relying on it alone
            # is how a broken provider becomes an undiagnosable permanent no-op.
            # fallback_factory is invoked only on the degrade path (and inside the
            # except), which makes it the hook for one loud line; log_message
            # still carries the traceback at debug for whoever wants it.
            fallback_factory=_egress_degraded,
            log_message="telemetry provider raised in otlp_destinations",
        )
    except PlatformCompositionError:
        # Deliberate departure from the usual re-raise. For an EGRESS seam the
        # closed state is "no destinations", so a host that cannot compose its
        # companion must land there rather than turn a metric call into a raise:
        # boot_platform already fail-closes on composition for the paths where
        # that is the security-relevant answer, and processes exist that never
        # boot the platform at all (the MCP sidecar). Degrading here removes
        # egress; it can never add any.
        logger.warning("platform context unavailable; OTLP egress disabled (local-only)")
        return ()

    # The policy's ``otlp_hosts`` list narrows what is BUILT, audited here, and
    # ``gate_exporter`` re-checks each export. Deliberately not applied in
    # ``otlp_egress_active``: that answers whether enabling collection could ever
    # send metrics off the machine, and a host refused today may be permitted later.
    kept = _filter_metric_destinations((*(supplied or ()), *_policy_destinations(ceiling)))
    if not kept:
        # Nothing to hold to a policy; and resolving the ceiling could compose a
        # companion the provider read above just failed to compose.
        return ()
    ceiling = _policy_ceiling() if ceiling is _READ_NOW else ceiling
    return otlp_governance.governed_destinations(
        kept, ceiling, audit=True, redact=_policy_redactor()
    )


def trace_destination_permitted(dest: Any) -> bool:
    """Whether the policy permits *dest*'s host for spans, audited like a metric build.

    The traces signal (``tracing/otlp.py``) answers to the same ``otlp_hosts``
    policy, ceiling and SEL row as metrics, through this module's resolution.
    """
    return bool(
        otlp_governance.governed_destinations(
            (dest,), _policy_ceiling(), audit=True, redact=_policy_redactor()
        )
    )


def gate_trace_exporter(exporter: Any, endpoint: str) -> None:
    """Hold every span export of *exporter* to the policy in force at that export."""
    from opentelemetry.sdk.trace.export import SpanExportResult

    otlp_governance.gate_exporter(
        exporter,
        endpoint,
        _policy_ceiling,
        redact=_policy_redactor(),
        refused=SpanExportResult.FAILURE,
    )


_FOREIGN_SIGNAL_ROUTES = (("/v1/traces", "traces"), ("/v1/logs", "logs"))


def _foreign_signal_route(endpoint: str) -> Optional[str]:
    """Name the non-metrics OTLP signal *endpoint*'s path addresses, else None.

    Matches the standard OTLP/HTTP signal suffixes on the URL PATH only, so a
    host name or query string containing ``traces`` is never mistaken for one.
    """
    try:
        path = urlsplit(str(endpoint).strip()).path.rstrip("/").lower()
    except ValueError:
        return None
    for suffix, signal in _FOREIGN_SIGNAL_ROUTES:
        if path.endswith(suffix):
            return signal
    return None


def _build_otlp_reader(
    dest: "OtlpDestination", cfg: object, *, personal_ids: bool = False
) -> Optional["_ReaderT"]:
    """Build one OTLP/HTTP metric reader for *dest*, or None when unavailable.

    Egress is OFF by default: reaching here at all means an edition named a
    destination AND recording was explicitly opted in (``outbound_consented``).
    The OTLP exporter lives in the separate
    ``otlp`` package extra (install its exporter directly -- see
    :mod:`kiro_crew.extras`), not the hard dependency set. If a host opts in without
    installing it, we log a warning and degrade to local-only rather than
    crashing telemetry init. The exporter sees only what the MetricsRecorder
    facade lets through: attributes are sanitised before they reach any reader,
    and call sites are required to pass low-cardinality constants rather than
    prompts, content, tokens, paths or user ids. That sanitisation is defence in
    depth over that requirement, not a substitute for it, so egress is only as
    safe as the call sites feeding it.

    The export CADENCE stays a core decision, read from
    ``telemetry.export_interval_seconds`` — a destination says where to send, not
    how often to send. TEMPORALITY is a core decision for the same reason: both
    of this provider's readers describe the same instruments, so they must encode
    them the same way unless the operator says otherwise
    (:func:`kiro_crew.metrics.temporality.otlp_preference`). The exception is a
    destination whose ``temporality`` names ``"delta"`` or ``"cumulative"``: its
    receiving side asked for that encoding, so that reader alone is built on it
    (:func:`kiro_crew.metrics.temporality.preference_for`).
    """
    endpoint = dest.endpoint
    # This core emits the metrics signal only. An endpoint whose path is another
    # signal's OTLP route (a tracing backend's /v1/traces, e.g. Langfuse) would
    # otherwise fail silently: the collector rejects every metric batch and no
    # trace ever arrives, which reads as broken rather than unsupported. Warn
    # once, by destination NAME (the URL can carry credentials), and keep the
    # reader -- the operator's configuration is not overridden.
    foreign = _foreign_signal_route(endpoint)
    if foreign is not None:
        logger.warning(
            "OTLP destination %r points at an OTLP %s route, but this setting "
            "exports metrics only (no %s); use the collector's /v1/metrics URL "
            "(traces are sent to telemetry.traces_otlp_endpoint)",
            dest.name,
            foreign,
            foreign,
        )
    # A destination asking for an unreviewed point-attribute key is REFUSED here,
    # before an exporter exists: it gets no reader, and local collection plus
    # every other destination continue untouched. Checked separately from the
    # build below so the log names the real cause instead of reading as a
    # constructor failure. Keys are a reviewed non-secret set and safe to name;
    # the VALUES are constants and are never logged, least of all beside an
    # endpoint that may carry a credential.
    try:
        destination_filter.validate_point_attributes(getattr(dest, "point_attributes", None))
    except ValueError as exc:
        logger.warning(
            "OTLP destination %r declares an unsupported point attribute; "
            "egress disabled for it (local-only): %s",
            dest.name,
            exc,
        )
        return None
    # Header values named by environment variable are read NOW, once per build,
    # so a secret never sits on the descriptor. An unset or blank variable
    # refuses this destination only: sending without the header it names would
    # be a request the collector was never meant to accept. The log names the
    # variable, never a value.
    headers, missing = _destination_headers(dest)
    if missing:
        logger.warning(
            "OTLP destination %r reads header value(s) from unset environment "
            "variable(s) %s; egress disabled for it (local-only)",
            dest.name,
            missing,
        )
        return None
    # Callable directly (not only via _build_recorder), so make sure the lazily
    # imported SDK symbols this needs are bound.
    if not _load_otel():
        logger.warning("opentelemetry not importable; OTLP egress disabled")
        return None
    # After the gate: this module imports the OTel metrics SDK at module scope,
    # and the whole point of _load_otel is that a default-off host never pays
    # for it.
    from kiro_crew.metrics import app_present, temporality

    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter,
        )
    except ImportError:
        # Never log the configured endpoint: URLs may contain credentials in
        # userinfo or query parameters. The destination NAME is safe by contract
        # and is enough for diagnosis without exposing the value.
        logger.warning(
            "OTLP destination %r is configured but opentelemetry-exporter-otlp-"
            "proto-http is not installed; OTLP egress disabled (local-only)",
            dest.name,
        )
        return None
    try:
        kwargs: dict = {"endpoint": endpoint}
        # The same DELTA map the local sink uses, so one MeterProvider's two
        # destinations cannot report the same instrument differently. Omitted
        # entirely when the operator has set the OTel temporality variable: the
        # exporter applies an explicit dict ON TOP of whichever base that
        # variable chose, so passing it unconditionally would override an
        # operator who asked for CUMULATIVE. See metrics.temporality.
        # A destination that names a temporality gets it with every kind pinned,
        # whatever the variable says: the variable is the operator's lever for
        # the destinations that did not choose.
        preference = temporality.preference_for(getattr(dest, "temporality", "") or "")
        if preference is not None:
            kwargs["preferred_temporality"] = preference
        own_only = not getattr(dest, "process_env_credentials", True)
        if own_only:
            # A telemetry.otlp_endpoints entry: the process-wide OTel header
            # variables were set for the legacy collector, not for this host, so
            # the exporter must not fall back to them (see _OwnHeadersOnly).
            kwargs["headers"] = _OwnHeadersOnly(headers)
        elif headers:
            kwargs["headers"] = headers
        # A session that follows no redirect, for every destination: the policy
        # gate and the https rule checked this endpoint only. A destination built
        # in code gets a copy of its authenticated session (Session.auth is
        # re-evaluated per request, so a rotating credential keeps working).
        kwargs["session"] = otlp_session.export_session(dest.session, own_only)
        kwargs["certificate_file"] = otlp_session.certificate_file("METRICS")
        exporter = OTLPMetricExporter(**kwargs)
        # Every later export is held to the policy in force THEN, so a runtime
        # policy install stops a running reader without waiting for a rebuild.
        # The policy's own collector is also held to the policy still naming it.
        named_by = (
            otlp_governance.policy_endpoint
            if edition.is_lts() and dest == otlp_governance.policy_destination(endpoint)
            else None
        )
        otlp_governance.gate_exporter(
            exporter, endpoint, _policy_ceiling, redact=_policy_redactor(), named_by=named_by
        )
        # Stamps the day's app.present rows once this destination has received them.
        # Inside the narrowing below, so it sees the batch actually sent.
        app_present.watch_exporter(exporter)
        # Narrowing, when this destination declared any (or hides app names, which
        # the operator's own entries never do), as a WRAPPER around this
        # destination's own exporter: the local sink and every other destination
        # are untouched, and one that narrows nothing gets the exporter itself.
        exporter = destination_filter.wrap_if_narrowed(
            dest,
            exporter,
            operator_owned=dest in otlp_endpoints.config_destinations(cfg),
            personal_ids=personal_ids,
        )
        # Outermost, for every destination whatever it declared: a held name
        # (product_metrics.HELD_FROM_EXPORT) leaves through no network reader.
        exporter = destination_filter.hold_back(exporter, dest.name)
        return PeriodicExportingMetricReader(
            exporter,
            export_interval_millis=float(getattr(cfg, "export_interval_seconds", 60)) * 1000.0,
        )
    except Exception:
        # Constructor errors may echo the credential-bearing endpoint in their
        # message. Keep this warning fixed-text just like the missing-extra path.
        logger.warning(
            "OTLP exporter init failed for destination %r; egress disabled (local-only)",
            dest.name,
        )
        return None


def _install_locked(built: _Build) -> None:
    """Publish a finished build. Call under ``_lock``."""
    global _recorder, _provider, _initialized, _built_consent, _consent_checked_at
    global _ever_built, _built_agent_key, _built_endpoints_key, _built_outbound
    _recorder = built.recorder
    _provider = built.provider
    _built_consent = built.consent
    _built_outbound = built.outbound
    _built_agent_key = built.agent_key
    _built_endpoints_key = built.endpoints_key
    app_consent.note_built(built.consent, built.outbound, built.personal_ids, exports=built.exports)
    from kiro_crew.metrics.feature_usage import set_personal_ids_wanted

    set_personal_ids_wanted(built.personal_ids)
    _initialized = True
    _consent_checked_at = time.monotonic()
    _ever_built = True


def _consent_worker(generation: int) -> None:
    """Re-resolve consent off the event loop and rebuild if it moved.

    Everything expensive lives here. Reading config is a fingerprint-cache hit in
    the steady state (~0.3ms) but a full read plus schema validation when the file
    actually changed (~14ms) — and "the file changed" is precisely when this runs,
    so the read cannot happen on the caller's thread. ``get_recorder()`` is called
    on the event loop by the route-latency middleware for every request.

    The same read also catches a moved ``agent.acp_backend`` / ``agent.provider``
    under a live recorder: its ``kirocrew.harness`` resource attribute is fixed
    for the provider's life, so a change rebuilds it. The gateway also gets that
    rebuild from ``watch_config``; a process that registers no watcher (the MCP
    gateway daemon, through ``recheck_consent``) gets it only from here.
    The OTLP endpoint settings are compared the same way, so a list entry that
    was disabled or removed loses its reader there too.
    """
    global _consent_checked_at, _check_in_flight, _recorder, _initialized
    global _built_consent, _built_outbound
    try:
        agent_key: object = None
        endpoints_key: object = None
        outbound: Optional[bool] = None
        try:
            full_cfg = KiroCrewConfig.load()
            consent: Optional[bool] = _held_consent(full_cfg, _consent_enabled(full_cfg.telemetry))
            agent_key = _agent_key(full_cfg)
            endpoints_key = _endpoints_key(full_cfg.telemetry)
            # Re-ask about export only when the live build had a destination to gate.
            if consent and _built_outbound is not None:
                outbound = outbound_consented(full_cfg)
        except Exception as exc:
            # Losing the ability to READ the setting is not withdrawal. Keep the
            # live recorder and try again after the next window.
            logger.debug("telemetry consent recheck failed; keeping recorder: %s", exc)
            consent = None

        doomed = None
        rebuild_generation = None
        with _lock:
            if generation != _build_generation:
                # Superseded: another flip or a shutdown happened while we read.
                # Do NOT stamp the clock — this check answered a question about a
                # state that is already gone, and stamping it would defer the
                # replacement check by a full window while the setting sat
                # unapplied.
                return
            # Stamp even when the read failed, so an unreadable config cannot turn
            # every metric call into a fresh read.
            _consent_checked_at = time.monotonic()
            if consent is None:
                return
            # The harness only labels a live recorder; a disabled one has no
            # resource to relabel.
            harness_moved = bool(consent) and agent_key != _built_agent_key
            # Same for the endpoint settings: a disabled one has no reader, and a detach's
            # cleared key is no move (the rebuild's own export key says where points go).
            endpoints_moved = bool(consent) and _built_endpoints_key not in (None, endpoints_key)
            # Export permission moves on its own (see ``_built_outbound``).
            outbound_moved = (
                outbound is not None and _built_outbound is not None and outbound != _built_outbound
            )
            if (
                consent == _built_consent
                and not harness_moved
                and not endpoints_moved
                and not outbound_moved
            ):
                return
            if harness_moved and consent == _built_consent:
                logger.info("configured harness changed on disk; rebuilding recorder")
            elif endpoints_moved and consent == _built_consent:
                logger.info("OTLP endpoint settings changed on disk; rebuilding recorder")
            elif outbound_moved and consent == _built_consent:
                logger.info("telemetry export permission changed on disk; rebuilding recorder")
            else:
                logger.info("telemetry consent changed on disk; rebuilding recorder")
            doomed = _take_provider_locked()
            # A no-op from here: withdrawal is done, and an opt-in has nothing to serve yet.
            _recorder = MetricsRecorder(None)
            _initialized = True
            _built_consent = consent
            app_consent.note_built(consent, export_moved=outbound_moved or endpoints_moved)
            rebuild_generation = _build_generation

        app_consent.persist()  # outside the lock, before a restart can lose the change
        # Outside the lock: a provider shutdown joins its reader threads.
        if doomed is not None:
            _flush_detached_provider(doomed)
        if not consent:
            return  # withdrawal builds nothing

        built = _build_recorder()
        with _lock:
            superseded = rebuild_generation != _build_generation
            if not superseded:
                _install_locked(built)
        if superseded:
            # Another flip overtook this build; drop it, and flush AFTER releasing
            # the lock so no get_recorder() waits on a reader join.
            stale = built.provider
            if stale is not None:
                _flush_detached_provider(stale)
    finally:
        with _lock:
            _check_in_flight = False


def _schedule_consent_check_locked() -> None:
    """Hand the recheck to a worker. Call under ``_lock``.

    Stamps nothing itself: the worker owns the clock, so a failed or superseded
    check cannot leave the window permanently expired. The in-flight flag is set
    only once ``start()`` returned, so a thread that cannot start leaves no flag
    behind; the worker's ``finally`` (which needs ``_lock``, held here) clears it.
    """
    global _check_in_flight
    if _check_in_flight:
        return
    threading.Thread(  # the worker reads the home and the pins seen here, never the env
        target=run_with_data_home,
        args=(data_home(), consent_pins.bind_env_pins(_consent_worker), _build_generation),
        name=CONSENT_THREAD_NAME,
        daemon=True,
    ).start()
    _check_in_flight = True


def get_recorder() -> MetricsRecorder:
    """Return the process-global recorder, rebuilding it when consent changes.

    The fast path is a monotonic comparison: once a recorder exists it is returned
    directly until the recheck window elapses. See ``_CONSENT_RECHECK_SECS`` for
    why the window exists at all.

    **This function never reads config and never builds anything** — apart from the
    very first build of the process, which has nothing to serve in the meantime.
    A due recheck only spawns a worker, because both the config read (~14ms when
    the file changed) and the rebuild (~57ms of SDK import) would otherwise land on
    the event loop, which the route-latency middleware drives on every request.

    The recheck is eventual by design — up to ``_CONSENT_RECHECK_SECS`` — so the
    extra thread hop changes nothing an observer can distinguish. A caller that
    changed the setting in-process reaches ``_detach()`` through the config
    watcher (``watch_config``) and skips the wait.
    """
    global _recorder, _initialized, _built_consent
    # Snapshot into a local: the guard below spans a Python call, so re-reading the
    # global to return it would race a concurrent shutdown() — which the config
    # watcher runs on an asyncio.to_thread worker — and hand back None from a
    # non-Optional signature.
    rec = _recorder
    if _initialized and rec is not None and not _consent_recheck_due():
        return rec
    with _lock:
        if _initialized and _recorder is not None:
            if _consent_recheck_due():
                _schedule_consent_check_locked()
        elif _ever_built:
            # A shutdown dropped the recorder (the config route applying its own
            # write, or teardown). Serve a no-op and let the worker re-resolve.
            _recorder = MetricsRecorder(None)
            _initialized = True
            _built_consent = None
            _schedule_consent_check_locked()
        else:
            # First build of the process: synchronous, because there is no
            # recorder to serve in the meantime and this is not a steady-state
            # request path.
            _install_locked(_build_recorder())
    assert _recorder is not None  # set above under the lock
    return _recorder


def recheck_consent() -> None:
    """Re-read ``telemetry.enabled`` now, whatever the recheck window says.

    For a process whose only periodic caller is a timer (the MCP gateway
    daemon's consent sweeper). ``get_recorder()`` rechecks only once the window
    has elapsed since the worker's last stamp, and the worker stamps AFTER its
    config read; a timer that ticks once per window therefore lands just short
    of it and sees a recheck only every other tick. Calling this from the timer
    makes every tick a real recheck, so a withdrawal is applied within one tick
    interval plus the read.

    Never reads config or builds on the calling thread: a live recorder hands
    the read to the same worker ``get_recorder()`` uses (one at a time; a check
    already in flight is not doubled). Without a live recorder this is
    ``get_recorder()``.
    """
    with _lock:
        if _initialized and _recorder is not None:
            _schedule_consent_check_locked()
            return
    get_recorder()


def _consent_recheck_due() -> bool:
    """Whether the recheck window has elapsed. Cheap enough for the hot path."""
    return (time.monotonic() - _consent_checked_at) >= _CONSENT_RECHECK_SECS


def _reap_readers_detached(readers: list) -> None:
    """Shut down partially-constructed metric readers off the calling thread.

    A reader shutdown flushes and joins its ticker thread, so it must not run on
    the event loop — and the degrade path must never raise, since its whole job is
    to hand back a no-op recorder.
    """
    if not readers:
        return

    def _reap() -> None:
        for r in readers:
            try:
                r.shutdown()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                logger.debug("metric reader shutdown after init failure failed", exc_info=True)

    threading.Thread(target=_reap, name="kirocrew-telemetry-reap", daemon=True).start()


def _take_provider_locked() -> Optional["_MeterProviderT"]:
    """Clear the live recorder and RETURN its provider for the caller to flush.

    Call under ``_lock``. Deliberately does not flush: a provider shutdown joins
    each reader's export thread (30s deadline) and, with ``telemetry.otlp_endpoint``
    set, ends in a synchronous network POST — and doing that while holding ``_lock``
    would block every other caller on lock ACQUISITION, including ``get_recorder()``
    on the event loop. Clearing the state is cheap; whoever takes the provider
    flushes it after the lock is released.
    """
    global _recorder, _initialized, _provider, _built_consent, _build_generation
    global _built_agent_key, _built_endpoints_key, _built_outbound
    app_consent.note_detached()  # waits for an app-event drain still recording into it
    doomed = _provider
    _provider = None
    _recorder = None
    _initialized = False
    _built_consent = None
    _built_agent_key = None
    _built_endpoints_key = None
    _built_outbound = None
    # Any rebuild started before this point is now stale.
    _build_generation += 1
    return doomed


def _flush_detached_provider(doomed: "_MeterProviderT") -> None:
    """Flush a detached provider that nothing references. Never holds ``_lock``.

    Best-effort by construction. The SDK registers its own ``atexit`` flush when a
    provider is built (``MeterProvider(shutdown_on_exit=True)``, its default), which
    covers an interpreter exit before this runs; once it has run, that hook is
    already satisfied and adds nothing, so a flush cut short by exit is simply lost.
    That is the accepted cost of not blocking the loop.

    One consequence to know about: for as long as this flush is inside its reader
    join, a re-enable can put a second exporter on the same per-PID shard, which the
    local exporter's single-writer assumption does not cover. Both sides swallow
    their IO errors, so the worst case is one dropped export cycle rather than a
    corrupt shard.
    """
    try:
        doomed.shutdown()
    except Exception as exc:  # a best-effort flush must never raise
        logger.warning("telemetry provider shutdown failed: %s", exc)


def shutdown() -> None:
    """Flush pending metrics and stop the reader thread for graceful teardown.

    Also the "apply now" seam for a caller that just changed the setting itself:
    dropping the recorder makes the next metric call rebuild from the new value
    without waiting out the recheck window.

    The flush runs on the CALLER's thread (so process teardown gets a completed
    flush; the config watcher detaches instead and flushes in the background)
    but NOT under ``_lock``: holding it across the flush would stall any
    concurrent ``get_recorder()`` on the event loop for the whole 30s deadline.
    """
    doomed = _detach()
    if doomed is not None:
        _flush_detached_provider(doomed)


def _detach() -> Optional["_MeterProviderT"]:
    """Drop the live recorder and return its provider, unflushed. Cheap; takes ``_lock``."""
    global _consent_checked_at
    with _lock:
        doomed = _take_provider_locked()
        # Drop the stamp rather than carry a reading that describes a recorder that
        # is gone; whichever rebuild comes next stamps its own. This does
        # not defer the next recheck — a zero stamp reads as immediately due — but
        # nothing consults it while `_recorder` is None.
        _consent_checked_at = 0.0
    return doomed


# reset_for_testing() waits at most this long for an in-flight consent-check
# worker to finish before returning. The worker is a daemon thread whose
# ``finally`` unconditionally clears ``_check_in_flight`` (see
# ``_consent_worker``), so under normal load this bound is never approached;
# it exists so a genuinely stuck worker fails the test loudly instead of
# reset_for_testing() handing back a "clean" state while a stale thread can
# still mutate module globals underneath the next test.
_RESET_WAIT_BOUND_SECS = 10.0
_RESET_WAIT_POLL_SECS = 0.01


def _wait_for_in_flight_consent_worker() -> None:
    """Block until ``_check_in_flight`` is False, or raise past the bound.

    Test-only: called from ``reset_for_testing`` so every test starts from a
    state with no consent-check worker still running. Polling a plain bool
    under ``_lock`` matches how ``_check_in_flight`` is read and written
    everywhere else in this module, and keeps this seam simple since it only
    ever runs between tests, never on a request path.
    """
    deadline = time.monotonic() + _RESET_WAIT_BOUND_SECS
    while True:
        with _lock:
            if not _check_in_flight:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "reset_for_testing: a consent-check worker is still in flight "
                    f"after {_RESET_WAIT_BOUND_SECS}s; a test must never proceed "
                    "with a live stale worker able to mutate module state; "
                    + describe_consent_workers()
                )
        time.sleep(_RESET_WAIT_POLL_SECS)


def reset_for_testing() -> None:
    """Drop the cached recorder + provider so the next get_recorder() rebuilds.

    Also clears ``_ever_built``, so the next build is synchronous and a test can
    assert on the result without polling. Production keeps that flag set, which is
    what pushes a post-shutdown rebuild off the calling thread.

    Waits (bounded) for any in-flight consent-check worker to finish before
    returning. ``shutdown()`` alone does not stop that worker — it only bumps
    the generation the worker checks before installing its result — so a
    worker started by an earlier test can still be mid-run here. Owning that
    wait in this one seam, rather than in each test's own helpers, is what
    guarantees every test starts from a state with no worker able to mutate
    module globals underneath it.
    """
    global _ever_built, _is_gatewayd
    if not _provider_flush.join_all(_RESET_WAIT_BOUND_SECS):  # first: it may be building
        raise RuntimeError("reset_for_testing: a background provider flush is still running")
    shutdown()
    _wait_for_in_flight_consent_worker()
    with _lock:
        _ever_built = False
    # A process-level provider override and role (a gatewayd entry point run
    # in-process) are state too; the next test starts from neither.
    use_telemetry_provider(None)
    _is_gatewayd = False
    _harness.reset_for_testing()


#: The registered telemetry applier, kept so ``watch_config`` stays idempotent.
_config_sub: object = None


#: The config paths outside ``telemetry`` that a recorder reads at build time:
#: the ``kirocrew.harness`` resource attribute. A resource is fixed for the life
#: of a MeterProvider, so the only way to relabel is the same rebuild a
#: ``telemetry.*`` change takes. Both are live (not restart-marked) settings.
_RESOURCE_CONFIG_PATHS: tuple[str, ...] = ("agent.acp_backend", "agent.provider")


async def _on_config_change(change: object) -> None:
    """Rebuild the recorder whenever anything under ``telemetry`` moves.

    Also on a change to :data:`_RESOURCE_CONFIG_PATHS`: the default harness is a resource
    attribute, which cannot change under a live provider (downstream: a new series set).

    The consent worker re-resolves only ``enabled`` (and whether export is still
    permitted) every 30 seconds, so every other field (``local_dir``, ``retention_days``,
    ``max_total_mb``, ``export_interval_seconds``, ``otlp_endpoint``) would stay frozen.
    :func:`_detach` drops the recorder and its provider, so the next metric call
    rebuilds from the new values, ``enabled`` included, at once.

    Blunt on purpose (a rebuild is bounded, a write rare); the old provider is flushed after.
    """
    app_consent.note_config_write(change)  # the app-event epoch is stale from here on
    doomed = None
    try:
        doomed = _detach()
        await asyncio.to_thread(app_consent.persist)  # writes a file: never on the loop
    finally:
        if doomed is not None and not _provider_flush.flush_in_background(
            doomed, _flush_detached_provider
        ):
            await asyncio.to_thread(_flush_detached_provider, doomed)


def watch_config() -> None:
    """Register the telemetry applier on the process config watcher.

    Idempotent per process: a second call is a no-op, so a re-entered boot path
    cannot stack appliers that each rebuild the recorder.
    """
    global _config_sub
    if _config_sub is not None:
        return
    from kiro_crew.config import live

    _config_sub = live.subscribe(
        "telemetry", *_RESOURCE_CONFIG_PATHS, callback=_on_config_change, name="telemetry"
    )
