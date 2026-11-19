"""Tracer lifecycle: off by default, built once the switch reads on, kept across config changes.

``telemetry.traces_enabled`` (default off) is read on a worker thread that
:func:`watch_config` starts at gateway boot; the turn paths only :func:`peek`
at what that read resolved. Off means no OpenTelemetry SDK import, no
``TracerProvider`` and no export thread: every hook point costs one call that
returns ``None``. On means one ``TracerProvider`` with a ``BatchSpanProcessor``
writing to the local JSONL sink under ``<data home>/traces``, and a second one,
added the first time a collector resolves, that sends spans over OTLP/HTTP
(``tracing/otlp.py``). Both processors run on :data:`BATCH_LIMITS`.

Kept apart from ``metrics/provider.py``: the two signals share the shard store
and the attribute guard, not a lifecycle. :func:`watch_config` re-reads the
switch after a ``telemetry.*`` write that moves one of its inputs, keeping the
one tracer it built; a process that registers no watcher never reads the switch
and is not traced.

**Deterministic ids.** The SDK mints ids through its ``IdGenerator``. Every span
here is started by :func:`start_span`, which pins the ids the ``tracing/ids.py``
formula gives for the next ``start_span`` call on this thread; the generator
hands those out and falls back to random ids for any span it did not pin.
"""

from __future__ import annotations

import logging
import random
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

logger = logging.getLogger(__name__)

#: Instrumentation scope name (RFC decision f's safe default).
SCOPE_NAME = "kiro_crew"


@dataclass(frozen=True)
class TraceState:
    """A live tracer and what every span derivation needs from this install."""

    tracer: Any
    provider: Any
    namespace: str
    #: Key for hashed correlation ids; ``None`` when the vault could not give one.
    hash_key: bytes | None
    #: The local JSONL sink, whose caps a config write updates in place.
    sink: Any = None
    #: The OTLP side (``otlp.RemoteSpans``), whose target a config write swaps.
    remote: Any = None


_lock = threading.Lock()
_resolved = False
#: What the hooks are served: the tracer while the switch is on, else ``None``.
_state: TraceState | None = None
#: The one tracer this process ever builds. Kept across an off/on toggle and
#: shut down only by :func:`shutdown` (process exit, tests): a shutdown under a
#: streaming turn would drop the spans it still has to end, and a second tracer
#: would be a second writer on this process's shard.
_built: TraceState | None = None
_pins = threading.local()
#: Bumped by each install of ``None`` (see :func:`off_epoch`).
_off_epoch = 0


def current() -> TraceState | None:
    """The live trace state, resolving it on THIS thread when it is not yet known.

    Resolution reads config and, when tracing is on, the vault and the namespace
    file, so the turn paths never call this: they call :func:`peek`.
    """
    if _resolved:
        return _state
    with _lock:
        if not _resolved:
            _install_locked(_build())
        return _state


def resolved() -> bool:
    """Whether the switch is resolved: read since the process started or since it
    was last cleared (a ``telemetry.*`` write that moved an input, or :func:`shutdown`).
    """
    return _resolved


def peek() -> TraceState | None:
    """The trace state if already resolved, else ``None``; never reads or blocks.

    The hook points run on the event loop and on the ACP reader task, where a
    config read, a vault key's fsync or a stalled data-home disk must not stall
    every turn. Resolution happens off the loop: on the thread
    :func:`watch_config` starts at boot, and on the worker thread that applies a
    ``telemetry.*`` write. A turn that starts before it finishes is not traced.
    """
    return _state if _resolved else None


def off_epoch() -> int:
    """How many times the switch has resolved off. State a hook keeps between calls
    (``tracing.sessions``) is stale once this moves: events it missed while off."""
    return _off_epoch


def _install_locked(state: TraceState | None) -> None:
    global _resolved, _state, _off_epoch
    if state is None:
        _off_epoch += 1
    _state = state
    _resolved = True


def traces_dir() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / "traces"


def _pairs(value: object) -> object:
    return (
        tuple(sorted((str(k), str(v)) for k, v in value.items())) if isinstance(value, dict) else ()
    )


def _inputs(cfg: Any) -> tuple[object, ...]:
    """The settings a tracer is built from; a write that moves none keeps it."""
    return (
        cfg.traces_enabled is True,
        cfg.retention_days,
        cfg.max_total_mb,
        getattr(cfg, "traces_otlp_endpoint", ""),
        _pairs(getattr(cfg, "traces_otlp_headers_secret", None)),
        _pairs(getattr(cfg, "traces_otlp_headers_env", None)),
        getattr(cfg, "traces_conductor_mode", CONDUCTOR_MODE_RUN),
        getattr(cfg, "accept_traceparent", False) is True,
    )


#: ``telemetry.traces_conductor_mode``: a conductor mode round is one trace (``run``), or every turn its own (``turn``).
#: Read with the switch, served by :func:`conductor_mode_shape`.
CONDUCTOR_MODE_RUN = "run"
CONDUCTOR_MODE_TURN = "turn"
_conductor_mode_shape = CONDUCTOR_MODE_RUN


#: ``telemetry.accept_traceparent``: whether an authenticated HTTP caller's W3C
#: ``traceparent`` parents the turn it starts (``tracing/inbound.py``). Read with the switch.
_accept_traceparent = False


def accepts_traceparent() -> bool:
    """Whether the last read of the switch resolved ``accept_traceparent`` on; never reads."""
    return _accept_traceparent


def conductor_mode_shape() -> str:
    """The conductor mode trace shape the last read of the switch resolved; never reads."""
    return _conductor_mode_shape


#: ``_inputs`` of the last resolution, or ``None`` when it could not read config.
_built_inputs: tuple[object, ...] | None = None

#: Both span processors' limits, pinned so an ``OTEL_BSP_*`` variable set for
#: another tool cannot change them. 512 spans stay far under X-Ray's 10,000-span,
#: 5 MB request cap; a full queue drops its oldest span rather than growing.
BATCH_LIMITS: Mapping[str, int] = {
    "max_queue_size": 2048,
    "schedule_delay_millis": 5000,
    "max_export_batch_size": 512,
    "export_timeout_millis": 10_000,
}


def _batch_processor(exporter: Any) -> Any:
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    return BatchSpanProcessor(
        exporter,
        max_queue_size=BATCH_LIMITS["max_queue_size"],
        schedule_delay_millis=BATCH_LIMITS["schedule_delay_millis"],
        max_export_batch_size=BATCH_LIMITS["max_export_batch_size"],
        export_timeout_millis=BATCH_LIMITS["export_timeout_millis"],
    )


def _build() -> TraceState | None:
    """Read the switch and, only when it is on, import the SDK and build."""
    global _built_inputs
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load().telemetry
    except Exception as exc:
        logger.warning("tracing config load failed; tracing off: %s", exc)
        _built_inputs = None
        return None
    _built_inputs = _inputs(cfg)
    global _built, _conductor_mode_shape, _accept_traceparent
    _accept_traceparent = getattr(cfg, "accept_traceparent", False) is True
    _conductor_mode_shape = (
        CONDUCTOR_MODE_TURN
        if getattr(cfg, "traces_conductor_mode", "") == CONDUCTOR_MODE_TURN
        else CONDUCTOR_MODE_RUN
    )
    # Today's caps reach the kept tracer whatever the switch says: a turn still
    # open on it keeps exporting (and pruning), so with tracing just switched off
    # a cap the operator set to 0 must stop deletions too.
    if _built is not None and _built.sink is not None:
        try:
            _built.sink.set_caps(retention_days=cfg.retention_days, max_total_mb=cfg.max_total_mb)
        except (TypeError, ValueError):  # a malformed section: keep the caps it has
            logger.warning("tracing caps unreadable; keeping the current ones")
    # Only a real True turns it on: a section that is not a TelemetryConfig (a
    # test double, a malformed load) must never start an export thread.
    if cfg.traces_enabled is not True:
        if _built is not None:  # spans a turn still ends stay on this host
            _sync_remote(_built, cfg)
        return None
    if _built is not None:  # switched back on: the same tracer, today's caps
        _sync_remote(_built, cfg)
        return _built
    try:
        _built = _build_live(cfg)
    except Exception as exc:  # tracing must never cost a turn
        logger.warning("tracing init failed; tracing off: %s", exc)
    return _built


def _hash_key() -> bytes | None:
    try:
        from kiro_crew.config.paths import config_dir
        from kiro_crew.secrets.vault import SecretVault

        return SecretVault(config_dir()).derive_subkey("trace-correlation")
    except Exception:
        logger.warning("trace correlation key unavailable; hashed ids omitted")
        return None


def _build_live(cfg: Any) -> TraceState:
    from kiro_crew.tracing import ids
    from kiro_crew.tracing.exporter import JsonlSpanExporter

    directory = traces_dir()
    # Everything that can fail runs BEFORE the processor exists: its constructor
    # starts the export thread, and a thread nothing owns is never shut down.
    namespace, hash_key = ids.load_namespace(directory), _hash_key()
    from kiro_crew.tracing.otlp import RemoteSpans

    exporter = JsonlSpanExporter(
        directory, retention_days=cfg.retention_days, max_total_mb=cfg.max_total_mb
    )
    processor = _batch_processor(exporter)
    try:
        state = new_state(processor, namespace, hash_key, sink=exporter, remote=RemoteSpans())
    except BaseException:
        processor.shutdown()
        raise
    _sync_remote(state, cfg)
    return state


def _sync_remote(state: TraceState, cfg: Any) -> None:
    """Point *state*'s OTLP side at the collector *cfg* names now; never raises.

    The first collector adds the OTLP batch processor (its thread starts then,
    and only then). Later writes swap its exporter, or clear it so batches are
    dropped; a write that names the same destination keeps the exporter.
    Headers are read when an exporter is built, so a rotated vault entry takes
    effect when the destination changes, when tracing is switched off and on
    (off clears the exporter, on builds a new one), or on restart. A write to
    any other input finds the same destination and keeps the exporter.
    """
    remote = state.remote
    if remote is None:
        return
    try:
        from kiro_crew.tracing import otlp

        dest = otlp.resolve(cfg)
        if dest is not None and dest == remote.destination:
            return
        target = otlp.build_exporter(dest) if dest is not None else None
        if target is not None and not remote.attached:
            state.provider.add_span_processor(_batch_processor(remote))
            remote.attached = True
        # A refused destination is not remembered, so the next write retries it.
        remote.swap(dest if target is not None else None, target)
    except Exception as exc:  # export must never cost a turn or the local sink
        logger.warning("trace OTLP export setup failed; spans stay local: %s", type(exc).__name__)


def new_state(
    processor: Any,
    namespace: str,
    hash_key: bytes | None,
    *,
    sink: Any = None,
    remote: Any = None,
) -> TraceState:
    """A tracer that hands every finished span to *processor*.

    The production processor is a ``BatchSpanProcessor`` over the JSONL sink;
    a test passes a ``SimpleSpanProcessor`` over an in-memory exporter. The
    resource's ``service.name`` is ``OTEL_SERVICE_NAME`` when set (traces only;
    metrics keep ``kirocrew``).
    """
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.id_generator import IdGenerator

    from kiro_crew import __version__
    from kiro_crew.tracing.otlp import service_name

    class _PinnedIds(IdGenerator):
        def generate_span_id(self) -> int:
            pinned = getattr(_pins, "span_id", None)
            _pins.span_id = None
            return pinned if pinned is not None else random.getrandbits(64) or 1

        def generate_trace_id(self) -> int:
            pinned = getattr(_pins, "trace_id", None)
            _pins.trace_id = None
            return pinned if pinned is not None else random.getrandbits(128) or 1

    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": service_name(),
                "service.version": __version__,
                "kirocrew.trace_ns": namespace,
            }
        ),
        id_generator=_PinnedIds(),
    )
    provider.add_span_processor(processor)
    return TraceState(provider.get_tracer(SCOPE_NAME), provider, namespace, hash_key, sink, remote)


#: Spans started per trace id in this process, newest traces last: what the run
#: roots' span budget (``tracing/runs.py``) reads. Bounded like the turn registries.
_span_counts: "OrderedDict[str, int]" = OrderedDict()
_counts_lock = threading.Lock()
_MAX_COUNTED_TRACES = 4096


def span_count(trace_id: str) -> int:
    """How many spans this process has started in *trace_id*."""
    with _counts_lock:
        return _span_counts.get(trace_id, 0)


def _count_span(trace_id: str) -> None:
    with _counts_lock:
        _span_counts[trace_id] = _span_counts.pop(trace_id, 0) + 1
        while len(_span_counts) > _MAX_COUNTED_TRACES:
            _span_counts.popitem(last=False)


def start_span(
    state: TraceState,
    name: str,
    *,
    trace_id: str,
    span_id: str,
    parent: Any = None,
    attributes: Mapping[str, Any] | None = None,
    links: Sequence[Any] = (),
    start_time: int | None = None,
) -> Any:
    """Start a span with the given hex ids under *parent* (``None`` = a root).

    A root is started under an EMPTY context, never whatever span happens to be
    current, so its trace id is always the pinned one. Under a parent the span
    takes the parent's trace id, which the caller passes as *trace_id* too.
    *start_time* (epoch ns) backdates the start, for a step that began earlier.
    """
    from opentelemetry import trace
    from opentelemetry.context import Context

    context = trace.set_span_in_context(parent) if parent is not None else Context()
    _pins.trace_id = int(trace_id, 16)
    _pins.span_id = int(span_id, 16)
    try:
        span = state.tracer.start_span(
            name,
            context=context,
            attributes=dict(attributes or {}),
            links=list(links),
            start_time=start_time,
        )
    finally:
        _pins.trace_id = None
        _pins.span_id = None
    _count_span(trace_id)
    return span


#: How many :func:`shutdown` calls are flushing a tracer now, and an event set
#: while none is, which the exit flushes wait on.
_flushing = 0
_none_flushing = threading.Event()
_none_flushing.set()


def shutdown() -> None:
    """Flush and shut down the tracer, and forget the switch (process exit, tests)."""
    global _resolved, _state, _built, _flushing
    with _lock:
        doomed = _built
        if doomed is not None:
            _flushing += 1
            _none_flushing.clear()  # before ``_built`` reads None, as the exit flushes check
        _state, _built, _resolved = None, None, False
    if doomed is None:
        return
    try:
        doomed.provider.shutdown()
    except Exception as exc:  # a best-effort flush must never raise
        logger.warning("tracer provider shutdown failed: %s", exc)
    finally:
        with _lock:
            _flushing -= 1
            if not _flushing:
                _none_flushing.set()


#: How long the gateway's exit path waits for queued spans to reach the sink.
EXIT_FLUSH_SECS = 5.0


def _flush_and_wait() -> None:
    """:func:`shutdown`, then wait up to :data:`EXIT_FLUSH_SECS` for any other call
    still flushing: the graceful exit's, when a force exit's flush comes second."""
    shutdown()
    _none_flushing.wait(EXIT_FLUSH_SECS)


async def flush_for_exit() -> None:
    """Flush queued spans before a hard exit, off the loop and bounded; never raises.

    The gateway leaves through ``os._exit``, which skips the SDK's own atexit
    flush, so without this the spans of the turns that ended during shutdown
    are lost. A :func:`shutdown` already flushing is waited for in the same
    bound. A no-op when tracing was never on.
    """
    import asyncio

    if _built is None and _none_flushing.is_set():
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(_flush_and_wait), timeout=EXIT_FLUSH_SECS)
    except Exception:  # noqa: BLE001 - shutdown must not raise
        logger.warning("trace spans did not fully flush before exit")


def flush_for_exit_blocking() -> None:
    """:func:`flush_for_exit` for a thread that cannot await; bounded, never raises.

    The flush, and the wait for a :func:`shutdown` already flushing, run on a
    daemon thread of its own, waited for up to :data:`EXIT_FLUSH_SECS`, so an
    exporter that hangs is left behind.
    """
    if _built is None and _none_flushing.is_set():
        return
    flusher = threading.Thread(target=_flush_and_wait, name="kc-trace-exit-flush", daemon=True)
    try:
        flusher.start()
    except RuntimeError:
        return  # no thread can start: the spans go with the exit
    flusher.join(EXIT_FLUSH_SECS)
    if flusher.is_alive():
        logger.warning("trace spans did not fully flush before exit")


def reset_for_testing() -> None:
    """Shut down and forget the tracer, so a test starts from the switch."""
    global _conductor_mode_shape, _accept_traceparent, _off_epoch
    shutdown()
    _conductor_mode_shape = CONDUCTOR_MODE_RUN
    _accept_traceparent = False
    _off_epoch = 0
    with _counts_lock:
        _span_counts.clear()


def install_for_testing(state: TraceState | None) -> None:
    """Serve *state* (a tracer over an in-memory exporter, say) to every caller."""
    global _built, _built_inputs
    with _lock:
        _built, _built_inputs = state, None  # read from no config: any write re-reads
        _install_locked(state)


#: The registered applier, kept so :func:`watch_config` stays idempotent.
_config_sub: object = None


def _apply_config_change() -> None:
    """Re-read the switch after a ``telemetry.*`` write that moved one of its inputs.

    Nothing is shut down: it resolves again at once, on this worker thread,
    serving the one tracer this process builds (the kept one, or a first one
    when none was built yet) with the new caps, or ``None`` when the switch is
    off or the build fails. A turn still streaming keeps ending its spans on the
    tracer it started with.
    """
    global _resolved, _state
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        now: tuple[object, ...] | None = _inputs(KiroCrewConfig.load().telemetry)
    except Exception:
        now = None
    # Under the lock, which a build holds from its config read to its install:
    # a build that read the old value is compared here, one not yet started will
    # read the new value itself.
    with _lock:
        if not (_resolved and now != _built_inputs):
            return
        _state, _resolved = None, False
    # Re-read it now, on this worker thread, so no turn has to wait for it.
    current()


async def _on_config_change(change: object) -> None:
    import asyncio

    del change  # the inputs are compared instead, off the loop
    await asyncio.to_thread(_apply_config_change)


def watch_config() -> None:
    """Read the switch now, off the loop, and again on every ``telemetry.*`` write.

    Called once at gateway boot. Idempotent per process.
    """
    global _config_sub
    if _config_sub is not None:
        return
    from kiro_crew.config import live

    _config_sub = live.subscribe("telemetry", callback=_on_config_change, name="tracing")
    # Named like the metrics consent worker: it is the same kind of read (a
    # telemetry consent switch, off the loop), and the test floor joins threads
    # of that name before a test's data-home pin lifts.
    threading.Thread(target=current, name="kirocrew-telemetry-consent", daemon=True).start()
