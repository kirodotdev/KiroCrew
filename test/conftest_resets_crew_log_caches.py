"""Per-test resets of the plain-data caches in ``kiro_crew.crew_log`` and ``kiro_crew.tracing``.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

#: Module -> the dicts and ordered maps it fills from a test's own data home, session ids and
#: slots. Each is a memo or a bounded note: dropping it costs a re-read, never an answer.
_MAPS = {
    "kiro_crew.crew_log.eager": ("_published", "_session_published"),
    "kiro_crew.crew_log.emit_crew": ("_dispatch_indexes",),
    "kiro_crew.crew_log.emit_session": (
        "_PRIME_DECLINED",
        "_TREE_GEN",
        "_TREE_STATE",
    ),
    "kiro_crew.crew_log.projection_readers": ("_NEWEST_UNITS", "_WORKERS_REVISIONS"),
    "kiro_crew.crew_log.projection_session_memo": ("_session_memos",),
    "kiro_crew.crew_log.projection_slot_memo": ("_oversize_slot_cells", "_slot_memos"),
    "kiro_crew.crew_log.projection_unit_mark_cache": ("_mark_cache",),
    "kiro_crew.crew_log.projection_workstreams": ("_WORKSTREAMS_UNITS_DROPPED",),
    "kiro_crew.crew_log.read": ("_class_bundles",),
    "kiro_crew.crew_log.slot_prime": ("_primes_run",),
    "kiro_crew.crew_log.store_segment_writes": ("_RESIDUE",),
    "kiro_crew.crew_log.work_relay": ("_BINDINGS", "_RECENT", "_UNIT_SLOTS"),
    "kiro_crew.crew_log.writer_groups": ("_UNIT_SLOTS",),
    "kiro_crew.tracing.provider": ("_span_counts",),
    "kiro_crew.tracing.runs": ("_segments",),
    "kiro_crew.tracing.steps": ("_queued_at",),
    "kiro_crew.tracing.turn_anomalies": ("_rate",),
    "kiro_crew.tracing.turns": ("_ended_tools", "_rollups"),
    "kiro_crew.tracing.work": ("_answerable", "_cont_items"),
    "kiro_crew.tracing.workers": ("_first",),
}

#: Module -> the scalar memos, ``None`` until a function stores a computed value.
_MEMOS = {"kiro_crew.crew_log.read": ("_PROJECTED",)}


@per_test_guard
def _forget_crew_log_tracing_caches():
    """Start and end each test with these crew log and tracing caches empty.

    Each one is keyed by a unit, slot, session or data home, or by a trace id, and tests
    reuse those names under a fresh home, so a value one test filled would be read by the
    next test on the same xdist worker: a warm fold cell or a recorded relay binding that
    belongs to a home already gone, a continuation, span count or rate window of a trace
    that ended with its test. Left out on purpose: threads, queues, locks, subscribers,
    and the writer, tracker and tracer handles, which their own owners retire. Cleared
    without each module's lock, since a test may hold a replacement lock that refuses
    entry when this guard tears down. Read from ``sys.modules`` so a test that never
    imports a module pays nothing.
    """

    def clear():
        for name, attrs in _MAPS.items():
            module = sys.modules.get(name)
            for attr in attrs if module is not None else ():
                # A name a test run without this change's production code lacks is skipped.
                getattr(getattr(module, attr, None), "clear", lambda: None)()
        for name, attrs in _MEMOS.items():
            module = sys.modules.get(name)
            for attr in attrs if module is not None else ():
                setattr(module, attr, None)

    clear()
    try:
        yield
    finally:
        clear()
