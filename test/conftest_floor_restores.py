"""What a test leaves running or rebound, retired or put back: background
workers and loop leftovers joined before the pins lift, telemetry exporters, the
logging globals, the hooks dispatcher, the adoption pin table's caches, a truststore
injection into ``ssl``, and Windows proactor finalizers.

Part of the rootdir ``conftest.py``'s host-mutation floor. That file loads this module by
path and binds the names it needs, so pytest registers every fixture and hook here as
the rootdir conftest's own; see "the floor's own modules" there. Module-level imports
are stdlib, pytest and the floor parts loaded before this one, and nothing here imports
``conftest``: the name is ambiguous, and an in-package app suite runs with ``test/`` off
``sys.path``.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import gc
import logging
import operator
import sys
import threading
import time
import warnings
from collections import deque

import pytest
from conftest_floor_guards import floor_guard


def _join_install_receipt_workers() -> None:
    """Join any ``install_receipt.dispatch()`` worker before this test's pins lift.

    ``dispatch()`` hands the receipt write to a daemon thread. The worker receives
    every environment-derived input (the data home, the config fields) from the
    dispatching thread and reads nothing itself -- but a thread still alive when
    ``monkeypatch`` undoes ``KIROCREW_HOME`` is a thread whose WRITE lands after the
    test that owned it is gone. The per-test probe in the 5x hygiene run saw exactly
    that: the ``kirocrew-install-receipt`` thread alive after teardown in 3 of 5
    runs, and once a receipt secret written into the operator's real ``~/.kiro/crew``.

    Structural rather than opt-in, for the same reason as the CWD restore: the
    test that leaks is never the test that fails, so relying on each
    dispatch-triggering test to remember ``wait_for_pending_receipt_writes()`` is the
    shape that let this through. It lives in the ``tryfirst`` teardown hook for the
    ordering reason documented on ``pytest_runtest_teardown``: an autouse fixture
    from this conftest is an OUTER fixture and would tear down AFTER ``monkeypatch``
    had already restored the environment. With no worker registered this is one
    lock acquire; the module is looked up rather than imported so a test run that
    never touches the receipt path pays nothing.
    """
    mod = sys.modules.get("kiro_crew.apps.install_receipt")
    waiter = getattr(mod, "wait_for_pending_receipt_writes", None)
    if waiter is not None:
        waiter()


#: Thread name ``tracing.provider.watch_config`` gives its read of the tracing switch.
#: The metrics worker's thread has no name: its in-flight flag says whether it runs.
_TELEMETRY_CONSENT_THREAD = "kirocrew-telemetry-consent"


def _live_telemetry_consent_workers() -> list[str]:
    provider = sys.modules.get("kiro_crew.metrics.provider")
    looks = ["metrics"] if getattr(provider, "_check_in_flight", False) else []
    return looks + [t.name for t in threading.enumerate() if t.name == _TELEMETRY_CONSENT_THREAD]


def _join_node_compile_prewarm(join_secs: float) -> "BaseException | None":
    """Join the engine's compile-cache prewarm before this test's pins lift.

    ``acp.node_compile_cache.ensure_engine_bundle_cache`` runs on every spawn of
    Crew's own engine and hands the prewarm to a daemon thread, which creates the
    cache directory under the data home and runs the engine once. A test that
    reaches that spawn path with a stubbed bundle starts the thread and returns; left
    alone, its ``mkdir`` lands after the test, under the next test's home. Joined here
    for the reason on :func:`_join_telemetry_consent_worker`, and the per-build
    "already started" set is emptied so one test's build does not silence the next
    test's prewarm. The tag prune's thread carries the same name and is joined too;
    its "one prune at a time" flag and the "linked cache logged once" flag go back
    to False, so a prune or a log line one test reached does not silence the next
    test's. What an engine said of its compiled code (``kas_engine_start_fabric``) is
    forgotten too. The module is looked up, never imported, so a run that does not
    spawn the engine pays nothing. Each thread gets *join_secs* (the conftest passes
    its own ``_EXECUTOR_JOIN_SECS``, which tests patch there); one still alive after
    that is RETURNED as the failure to raise after the yield.
    """
    mod = sys.modules.get("kiro_crew.acp.node_compile_cache")
    if mod is None:
        return None
    workers = [
        t for t in threading.enumerate() if t.name == mod.PREWARM_THREAD_NAME and t.is_alive()
    ]
    for worker in workers:
        worker.join(join_secs)
    with mod._prewarm_lock:
        mod._prewarm_started.clear()
        mod._prune_running = False
        mod._linked_cache_logged = False
    fabric = sys.modules.get("kiro_crew.acp.kas_engine_start_fabric")
    if fabric is not None:
        fabric._missed_at = 0.0
        fabric._made_again.clear()
    still_alive = [t.name for t in workers if t.is_alive()]
    if not still_alive:
        return None
    return AssertionError(
        f"a node compile cache prewarm {still_alive} is still running "
        f"{join_secs:.0f}s after this test ended; its cache directory would "
        "land under the next test's KIROCREW_HOME. See _join_node_compile_prewarm."
    )


def _resume_crew_log_eager_fold() -> None:
    """Lift the eager-fold fence for the test about to run.

    The mirror of :func:`_retire_crew_log_eager_fold`: that one fences the gap between
    tests, this one hands the worker back to the test itself. Looked up rather than
    imported, so a run that never touches the crew log pays nothing.
    """
    mod = sys.modules.get("kiro_crew.crew_log.eager")
    resume = getattr(mod, "resume_for_tests", None)
    if resume is not None:
        resume()


def _retire_crew_log_eager_fold() -> "BaseException | None":
    """Retire the crew log's append path and its fold worker before this test's pins lift.

    The worker is a process-wide daemon that the PRODUCTION append path starts: an
    ``emit`` call with the crew log on reaches ``note_commit``, which starts the thread.
    So any test that appends a work or panel entry has one running, whether or not it
    knows the module exists -- and the worker resolves ``KIROCREW_HOME`` when it folds,
    which is the pin that lifts a moment later. Stopping it here rather than in each
    file's own fixture is the point: the next test file to call ``on_work_recorded``
    should be safe by default, not by remembering.

    Same place and same reason as :func:`_join_install_receipt_workers` -- the
    ``tryfirst`` teardown hook runs before any fixture finalization, so the pins still
    hold. The module is looked up rather than imported, so a run that never touches the
    crew log pays nothing.

    ``retire_for_tests`` owns the ORDER (drain the writer, then stop the worker, and stop
    nothing if the writer will not drain) because both halves are its own; this floor owns
    only WHEN and WHERE TO REPORT. The failure is RETURNED, never raised from here: raising
    on this side of the hookwrapper's ``yield`` would skip every fixture finalization behind
    it, which is worse than the leak it reports. The caller raises it after the ``yield``
    instead, beside :func:`_refuse_a_resolved_real_default_home`, which is the established
    place for "this test left damage".

    The background primes are waited out FIRST, on their own module: a prime imports the
    eager module as its first step, on its own thread (``slot_prime._run``), so while a
    worker's first prime runs, that module is absent or half imported here and the drain
    inside ``retire_for_tests`` is unreachable.
    """
    primes = sys.modules.get("kiro_crew.crew_log.slot_prime")
    reset_primes = getattr(primes, "reset_for_tests", None)
    if reset_primes is not None:
        reset_primes()
    mod = sys.modules.get("kiro_crew.crew_log.eager")
    retire = getattr(mod, "retire_for_tests", None)
    if retire is None:
        return None
    failure = retire()
    # The stall bookkeeping is module-level state of the worker's last batch: a test that
    # stopped it inside a batch must not hand the next test a stale timestamp.
    mod._batch_since = None
    mod._stall_reported = None
    return failure


def _cancel_session_tree_checkpoints() -> None:
    """Abandon every debounced session-tree checkpoint write this test armed.

    The emitter's append path arms one on the gateway's ``mc-maint`` pool
    (``SessionTreeProjection._schedule_checkpoint``), and the worker sleeps a debounce
    before it writes -- so with ordinary tests shorter than the debounce, the write fires
    during a LATER test. Its paths are pinned when it is armed (the caller-resolves rule),
    so what it wrote landed in the arming test's home; but a projection that is never
    cancelled keeps re-arming, and the test that armed it is the one that owes the
    cancel. ``reset_for_tests`` bumps the cancellation epoch of every live projection, so
    a sleeping worker wakes, sees it, and returns without touching a path, and drops the
    process-wide projection, which is bound to a store this test's home is about to take
    with it. Looked up, never imported: a run that never reaches the crew log pays nothing.
    """
    mod = sys.modules.get("kiro_crew.crew_log.session_tree_projection")
    reset = getattr(mod, "reset_for_tests", None)
    if reset is not None:
        with contextlib.suppress(Exception):
            reset()


def _forget_crew_log_slot_index() -> None:
    """Drop the crew-log slot index once this test's ``tmp_path`` is gone.

    The index reuses a header it proved for a unit name under a root it knows by
    (path, device, inode) (``store_units._PROVED_ROWS``). A passing test's ``tmp_path``
    is removed at its teardown, and pytest cuts the directory name to 30 characters, so
    the next case of a parametrized test gets the same numbered path, and ext4 hands the
    freed inodes back. A unit of the same id in the next test's home would then be filed
    under the slot the earlier test's header named. Clearing ``_slot_index`` alone would
    do, since the other caches are checked against it by identity; all of them are
    cleared so none depends on that.
    """
    store_units = sys.modules.get("kiro_crew.crew_log.store_units")
    if store_units is None:
        return
    store_units._slot_index = None
    store_units._SLOT_INDEX_TRUST[0] = None
    store_units._PROVED_ROWS[0] = None
    store_units._SLOT_INDEX_LISTED[0] = None
    # A test that left a listing marked running would make every later miss wait for
    # ever; the counters stay, so a later caller's generation is still ahead of them.
    with store_units._SLOT_SCAN_DONE:
        store_units._SLOT_SCAN_STATE["running"] = False
        store_units._SLOT_SCAN_DONE.notify_all()


#: How long the executor join waits before giving up on a wedged job. Long enough for
#: a config read on a loaded host; short enough that a job blocked forever surfaces as
#: a slow teardown rather than a hung worker (pytest-timeout is not armed here).
_EXECUTOR_JOIN_SECS = 10.0


def _join_test_loop_executor(item) -> None:
    """Retire the test loop's leftovers before this test's pins lift.

    Two things outlive a test on its own event loop, and pytest-asyncio 0.21 ends the
    loop with a bare ``loop.close()`` that waits for neither:

    * **Pending tasks.** A task the code under test detached and the test never awaited
      is destroyed with the loop, and a coroutine destroyed mid-await gets
      ``GeneratorExit`` thrown into it -- so its ``finally`` blocks run at garbage
      collection, whenever that is. ``_run_chat``'s queue-cycle ``finally`` reaches a
      synchronous ``KiroCrewConfig.load()``; run after the ``KIROCREW_HOME`` pin is gone,
      that resolves the OPERATOR's data home. A fresh fake ``HOME`` grew ``~/.kiro/crew``
      and the breadcrumb after four subagent ``on_done`` tests exactly this way, and not
      one of them failed.
    * **Default-executor jobs.** ``asyncio.to_thread`` and ``run_in_executor(None, ...)``
      hand work to the loop's default ``ThreadPoolExecutor``; ``close()`` shuts it down
      without waiting, so a running or queued ``KiroCrewConfig.load()`` finishes after
      the pins are gone. A started thread cannot be cancelled by anything the loop does.

    This does what :func:`asyncio.run` does at shutdown -- cancel every pending task,
    run the loop until they have finished, then join the executor -- and does it in the
    same place and for the same reason as :func:`_join_install_receipt_workers`: the
    ``tryfirst`` teardown hook runs before ANY fixture teardown, so the pins still hold.
    Both steps are bounded by ``_EXECUTOR_JOIN_SECS``; a task that will not finish or a
    job that will not return costs one slow teardown, never a hung worker.

    The executor is then made usable again. ``shutdown_default_executor`` latches the
    loop into refusing every later ``run_in_executor(None, ...)``, and an inner
    fixture's async teardown may still need one; clearing the latch and the pool
    reference lets such a call build a fresh executor, exactly as a never-used loop
    would. Both names are CPython's ``BaseEventLoop`` attributes, guarded so a loop
    implementation without them is simply left alone.
    """
    loop = getattr(item, "funcargs", {}).get("event_loop")
    if loop is None or not isinstance(loop, asyncio.AbstractEventLoop):
        return
    if loop.is_closed() or loop.is_running():
        return
    try:
        # Repeat until nothing is pending: a cancelled task's ``finally`` can start a
        # NEW task (a dashboard turn's queue cycle dispatches the next queued turn), and
        # a single pass over a snapshot never sees it. Left pending, ``loop.close()``
        # orphans it and the collector logs ``Task was destroyed but it is pending!``
        # into whichever later test is capturing logs then. One deadline
        # bounds every pass together, so a task that respawns on each cancel still
        # costs one slow teardown, never a hung worker.
        deadline = time.monotonic() + _EXECUTOR_JOIN_SECS
        while True:
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                break
            for task in pending:
                task.cancel()
            loop.run_until_complete(asyncio.wait(pending, timeout=remaining))
        if getattr(loop, "_default_executor", None) is not None:
            loop.run_until_complete(loop.shutdown_default_executor(timeout=_EXECUTOR_JOIN_SECS))
            for name, reset in (("_executor_shutdown_called", False), ("_default_executor", None)):
                if hasattr(loop, name):
                    setattr(loop, name, reset)
    except Exception:  # pragma: no cover - a wedged loop must not turn teardown red
        return


# ── no test may leave a telemetry exporter running ────────────────────

#: Thread-name marker for OpenTelemetry's periodic metric exporter. Matched on the
#: name because the SDK is an optional import: naming the class would make this
#: guard depend on it being installed.
_OTEL_THREAD_MARKER = "Otel"


def _live_exporter_threads() -> set:
    """The exporter threads alive right now, as OBJECTS.

    Objects, not names: the SDK gives every ``PeriodicExportingMetricReader`` ticker
    the same name, so a name-keyed set makes a second leak indistinguishable from the
    first one still running.
    """
    return {t for t in threading.enumerate() if _OTEL_THREAD_MARKER in t.name and t.is_alive()}


def _stop_leaked_exporter(thread) -> None:
    """Best-effort: stop *thread* through the reader that owns it.

    The reader is unreachable from ``metrics.provider`` by this point -- a stubbed
    ``shutdown`` is exactly what orphans it -- but the thread's target is the
    reader's own bound method, so the thread still knows its owner. Reaching through
    ``__self__`` is the only handle left, and stopping the thread is what keeps one
    leak from reddening everything that follows it on this worker.

    A thread we cannot reach is WARNED about rather than passed over: it means the
    guard reported the leak and then left it running, which is the state that
    corrupts every later fork child on the worker, so it must not be silent.
    """
    owner = getattr(getattr(thread, "_target", None), "__self__", None)
    if owner is None:
        warnings.warn(
            f"telemetry exporter thread {thread.name!r} cannot be stopped: its target "
            "exposes no owning reader, so it will keep running for the rest of this "
            "worker and every later fork child will be multithreaded",
            stacklevel=2,
        )
        return
    try:
        owner.shutdown(timeout_millis=1)
    except Exception as exc:  # pragma: no cover - SDK-shape dependent
        warnings.warn(
            f"could not stop telemetry exporter thread {thread.name!r}: {exc!r}",
            stacklevel=2,
        )


@floor_guard
def _no_leaked_telemetry_exporter():
    """Fail the test that leaves an OTel exporter thread alive, then clean up.

    A leaked ``PeriodicExportingMetricReader`` is not just an idle thread. The SDK
    registers an ``os.register_at_fork(after_in_child=...)`` hook that RESTARTS that
    thread in every fork child, so from then on the sandbox's userns probe forks a
    child that is multithreaded -- and ``unshare(CLONE_NEWUSER)`` implies
    ``CLONE_THREAD``, which the kernel refuses with EINVAL unless the caller is
    single-threaded. EINVAL is classified permanent, so the worker caches "this host
    has no sandbox backend" and every later sandboxed spawn fails closed. Measured:
    one leak reddened 19 tests across two app suites, all of which pass alone, and
    none of which is a metrics test.

    The thread also keeps its own reader alive (its target is a bound method), so no
    amount of dropping references clears it; only a real ``shutdown()`` does. That is
    why a test that observes the shutdown call must SPY on it and delegate, never
    replace it.

    Attributed by DIFFERENCE, not by observation: a thread alive at setup was left by
    an earlier test, so only threads that appeared during this one are reported. That
    is what makes the message name the culprit. The first version reported whatever
    test was running when a leak was first seen, which on a Windows shard blamed three
    tests in ``test_perf_boot_path.py`` that run every line of their subject in a
    SUBPROCESS and cannot leak a thread into the worker at all.

    Cleaning up after failing is deliberate: the leak damages every LATER test, so
    letting it stand would turn one defect into a red suite -- and with cleanup, the
    difference cannot double-report either.
    """
    before = _live_exporter_threads()
    yield
    leaked = _live_exporter_threads() - before
    if not leaked:
        return
    # The span processor's thread ("OtelBatchSpanRecordProcessor") matches the
    # same marker; its provider is reset the same way.
    for name in ("kiro_crew.metrics.provider", "kiro_crew.tracing.provider"):
        provider = sys.modules.get(name)
        if provider is not None:
            with contextlib.suppress(Exception):
                provider.reset_for_testing()
    for thread in leaked:
        _stop_leaked_exporter(thread)
    raise AssertionError(
        "this test STARTED a telemetry exporter thread and left it running: "
        f"{sorted(t.name for t in leaked)}. A metrics provider must be shut down for "
        "real (reset_for_testing()), and a test that stubs `shutdown` must delegate "
        "to it -- see "
        "conftest._no_leaked_telemetry_exporter."
    )


#: Thread name of the embedding backend's idle evictor (``embeddings_llama._start_evictor``).
_EMBED_EVICTOR_THREAD = "kc-embed-evict"


def _live_embed_evictors() -> set:
    """The idle-evictor threads alive right now, as OBJECTS (see ``_live_exporter_threads``)."""
    return {t for t in threading.enumerate() if t.name == _EMBED_EVICTOR_THREAD and t.is_alive()}


@floor_guard
def _no_leaked_embed_evictor():
    """Fail the test that leaves an embedding model's idle evictor running, then stop it.

    ``LlamaCppEmbedder`` starts a daemon ``kc-embed-evict`` thread the moment a model
    is published, and that thread re-reads the memory config on EVERY tick --
    ``embedding_idle_evict_secs`` -> ``config_path`` -> ``config_dir()`` -- for as long
    as the model stays loaded. A test that loads a (fake) model and never closes the
    backend therefore leaves a resolver polling the data home from under every later
    test on the worker. When a tick lands inside a test that has no ``KIROCREW_HOME``
    (one that cleared ``os.environ``), the resolution falls through to the operator's
    real ``~/.kiro/crew`` and the home guard blames THAT test, not the one that loaded
    the model. The class-4 entry in ``testing-conventions.md`` carries the measurement.

    Attributed by difference, like ``_no_leaked_telemetry_exporter``: only a thread that
    appeared during this test is this test's. Stopped through its owner (the thread's
    target is the backend's bound ``_evict_loop``, so ``close()`` sets the wake event
    and joins it), so one leak cannot redden the tests that follow.
    """
    before = _live_embed_evictors()
    yield
    leaked = _live_embed_evictors() - before
    if not leaked:
        return
    for thread in leaked:
        owner = getattr(getattr(thread, "_target", None), "__self__", None)
        if owner is not None:
            with contextlib.suppress(Exception):
                owner.close()
    raise AssertionError(
        "this test loaded an embedding model and left its idle evictor running: "
        f"{sorted(t.name for t in leaked)}. The evictor re-reads the data home on every "
        "tick, from under every later test on this worker. close() the LlamaCppEmbedder "
        "the test built (a try/finally, or a fixture that owns it); see "
        "conftest._no_leaked_embed_evictor."
    )


# ── a truststore injection into ssl is lifted before every test ───────


def _lift_truststore_injection() -> None:
    """Put the standard library's ``ssl.SSLContext`` back when ``truststore`` replaced it.

    Importing ``kiro_crew.cli``, ``kiro_crew.__main__`` or ``kiro_crew.mcp_gateway.gatewayd``
    runs the TLS prelude (``_ssl_compat._ensure_ssl_certs``), and on macOS and Windows that calls
    ``truststore.inject_into_ssl()``: ``ssl.SSLContext`` and ``urllib3.util.ssl_.SSLContext``
    name truststore's subclass from then on. Production runs the prelude at each entry point
    before it imports anything that binds the class. A pytest worker runs it whenever
    collection or a test first imports one of those modules, and a module imported before
    that keeps the class it bound: ``botocore.httpsession`` binds ``SSLContext`` at import.
    Every context that module then builds is a standard-library instance whose ``options``
    setter calls ``super(SSLContext, SSLContext).options.__set__`` with ``SSLContext``
    looked up in ``ssl``'s globals. That name is truststore's subclass, whose parent is the
    very class that setter belongs to, so the setter calls itself until ``RecursionError``.
    macOS shard 3 hit exactly that: ``test_bedrock_kb_credential_stall.py`` imports
    ``boto3`` (through ``bedrock_kb``) before ``test_cli_agent_validate.py`` imports the
    CLI, so every botocore client ``test_decisions_impl_sagemaker.py`` built failed, on
    both workers. A TLS server built in process after the injection fails another way:
    truststore verifies the peer inside ``wrap_socket``, which a listening socket has not
    got.

    The target is the standard library's class, not what the test inherited, because the
    injection usually happens during collection and every test then inherits it. It runs
    from ``pytest_runtest_setup``, before any of the item's fixtures, so a module- or
    session-scoped fixture is built on the same class as the test. Where nothing imported
    ``truststore`` (Linux) it is one dictionary lookup.

    Restored rather than blamed, for the reason the CWD restore gives: the injection is
    the intended side effect of importing an entry point, and production makes it once and
    never undoes it. truststore's own ``extract_from_ssl()`` undoes exactly what
    ``inject_into_ssl()`` set. ``_ssl_compat``'s record that it injected is left as it
    is, so a later import or ``_ensure_ssl_certs()`` call does not inject again; a test of
    the injection itself pins that record and a fake ``truststore``.
    """
    truststore = sys.modules.get("truststore")
    injected = getattr(truststore, "SSLContext", None)
    if injected is None:
        return
    bindings = (sys.modules.get("ssl"), sys.modules.get("urllib3.util.ssl_"))
    if any(getattr(module, "SSLContext", None) is injected for module in bindings):
        truststore.extract_from_ssl()


# ── the logging record factory goes back after every test ─────────────


@floor_guard
def _restore_log_record_factory():
    """Put ``logging``'s record factory back, so one test cannot rewrite every later record.

    ``logging.setLogRecordFactory`` is ONE process-global slot. The wrapper the suite
    reaches -- ``log_redaction``'s, installed by ``cli._setup_cli_logging`` for a
    long-lived command -- is deliberately destructive to every record it then creates: it
    materializes ``msg`` and clears ``args`` so a handler cannot re-format, and it renders
    ``exc_info`` into ``exc_text`` and clears ``exc_info`` so a handler cannot re-render an
    unredacted traceback. Correct for redaction, and invisible to the test that leaves it
    installed, because the damage lands on whatever unrelated test later asserts on
    ``record.exc_info``, ``record.args``, or a deferred ``%s``.

    Measured: two tests failed this way in a release run and neither is a logging test --
    ``test_pid_lifecycle.py::TestFindOrphanMcpCandidates::
    test_unexpected_probe_error_keeps_traceback`` asserting a probe failure kept its
    traceback, and ``test_log_redaction`` itself hitting ``RecursionError`` because
    installing over the already-installed wrapper captured it as its own base factory.

    **Sharding hides this class, so the floor cannot rely on a full-suite run to find it.**
    CI assigns whole files to a shard before import on every platform, and a leak only
    damages tests in the SAME process, so PR CI
    usually cannot observe it at all; the
    release job runs the suite whole and is otherwise the first place it appears -- as
    failures in files unrelated to the cause, long after the diff merged. Restoring here
    removes the class outright rather than improving the odds of noticing it.

    Restoring rather than failing is deliberate, for the same reason the CWD restore in
    ``pytest_runtest_teardown`` (rootdir conftest) does not blame either: installing this factory is a
    legitimate, unavoidable side effect of every test that drives the real ``cli.main()``
    or ``_setup_cli_logging`` in-process, which production does once per process and never
    undoes. Blaming them would demand pure bookkeeping with no test value, and the damage
    is to OTHER tests, so stopping it propagating is the whole job.
    ``log_redaction.uninstall_log_redaction()`` is there for a test that wants to assert on
    the uninstalled state itself; the install/uninstall contract is pinned by
    ``test_log_redaction.py``, not by this floor.

    The restore target is what this test INHERITED, not a pristine ``LogRecord``. That is
    what lets a higher-scoped fixture install one for the whole class or module without
    this floor tearing it out from under the second test, and it is also why this is a
    fixture rather than the cheaper ``pytest_runtest_teardown`` hookimpl the CWD restore
    uses: a conftest ``pytest_runtest_setup`` runs BEFORE the item's own fixtures, so its
    snapshot would miss such an installer and the teardown would then rip it out after the
    class's FIRST test. Measured cost of the fixture protocol over the hookimpl: ~50us per
    test, ~3s of CPU across the suite, spread over the xdist workers.

    The BOUNDARY that follows from the same choice: a class-, module- or session-scoped
    fixture that installs a factory and never removes it leaks PAST its own scope, because
    every later test inherits it and so restores to it. No fixture in this repo does that
    -- every installer sits in a test body, which is inside this fixture's window -- but a
    new higher-scoped one has to uninstall itself; the floor cannot tell that case from a
    deliberate one.
    """
    before = logging.getLogRecordFactory()
    yield
    if logging.getLogRecordFactory() is not before:
        logging.setLogRecordFactory(before)


# ── the CLI log queue listener goes back after every test ────────────


@floor_guard
def _restore_log_queue_listener():
    """Stop the ``QueueListener`` a test leaves running, so no later test inherits it.

    ``cli._LOG_QUEUE_LISTENER`` is ONE process-global slot, per worker, and the sibling of
    the record factory above: ``_setup_cli_logging`` installs BOTH in the same
    ``command in _LONG_LIVED_COMMANDS`` branch, so every test that drives the real
    ``cli.main()`` for ``serve`` / ``gateway`` / ``chat`` leaks both. The factory half has
    been floored since it was found; this half was not, and it is the one the SHORT-LIVED
    branch then trips over. ``_setup_cli_logging("status", ...)`` takes the ``else`` path,
    which correctly never touches the global -- the listener a long-lived command started
    genuinely still exists -- so a test asserting "a short-lived verb starts no listener"
    reads the PREVIOUS test's listener and fails at its own first line.

    Measured: two tests in ``test_cli_logging.py`` assert that global is ``None`` after a
    short-lived setup -- ``TestDrainBeforeHardExit::test_no_listener_is_a_silent_no_op``
    and ``TestQueueOffLoop::test_short_lived_command_keeps_sync_handler`` -- and both go
    red whenever ``test_cli_main_entry.py`` or ``test_cpp_seam_failclosed.py`` precede them on the
    worker, reading ``assert <QueueListener object ...> is None``. That file's own
    ``_pristine_logging`` cannot absorb it: it clears the global in TEARDOWN only, which
    makes the file self-clean but leaves it defenceless against a leak that is already
    present at its SETUP. Under ``-n auto --dist loadgroup`` which worker an ordinary test
    lands on varies run to run, so it surfaces as an intermittent failure rather than a
    reproducible ordering bug -- it once cost an upstream PR a red ``Backend Tests (3.10, 1)``
    shard while ``(3.12, 1)`` passed at the identical commit.

    STOPPING rather than only reassigning, which is where this differs from the factory:
    the leak is a live daemon thread holding the file handler's open descriptor on a
    ``gateway.log`` under a ``tmp_path`` the next test deletes, so dropping the reference
    alone would clear the assertion and keep the thread and the fd. ``cli`` is reached
    through ``sys.modules`` rather than imported, as ``_no_leaked_telemetry_exporter``
    does: a worker that never imported it cannot hold a listener, and importing it here
    would charge every testpath ~0.5s and ~54MB for the ratchet in
    ``test_cli_lazy_imports.py`` to then measure in a subprocess anyway.

    Restoring rather than blaming, for the same reason as ``_restore_log_record_factory``
    above: starting the listener is what the entry point under test is FOR, and production
    starts it once per process and never undoes it. The damage is to OTHER tests, so
    stopping it propagating is the whole job.

    HANDLERS stay untouched here, the boundary ``_restore_logger_levels`` below draws and
    for its reasons. The ``_CliLogQueueHandler`` left on the ``kiro_crew`` logger therefore
    outlives the listener it fed, holding an unattended queue but no file, and
    ``test_cli_logging.py``'s ``_pristine_logging`` is what absorbs it by clearing both
    handler lists at setup. The file handler a SHORT-LIVED command attaches directly is
    what ``_restore_cli_log_file_handlers`` below takes off.

    The restore target is what the test INHERITED, so a higher-scoped fixture that starts
    a listener for a whole class or module is not torn out from under its second test --
    and, as there, such a fixture has to stop its own listener, because every later test
    then inherits it and so restores to it.
    """
    cli = sys.modules.get("kiro_crew.cli")
    before = getattr(cli, "_LOG_QUEUE_LISTENER", None)
    yield
    cli = sys.modules.get("kiro_crew.cli")
    if cli is None:
        return
    after = getattr(cli, "_LOG_QUEUE_LISTENER", None)
    if after is before:
        return
    if after is not None:
        # Drains and joins the listener thread, then closes the file handler. Suppressed
        # because a floor must not fail a test for state it is only cleaning up, and the
        # restore below has to happen either way.
        with contextlib.suppress(Exception):
            cli._stop_log_queue_listener()
    cli._LOG_QUEUE_LISTENER = before


# ── the CLI's gateway.log append handlers come off after every test ────


@floor_guard
def _restore_cli_log_file_handlers():
    """Close and detach every ``_AppendOnlyLogFileHandler`` a test attached.

    ``_setup_cli_logging`` (a short-lived command) and ``mcp_entry._setup_logging`` attach
    one, once per process in production. A test driving the real ``cli.main()`` leaves one
    writing a ``gateway.log`` under its deleted ``tmp_path``, so every later ``kiro_crew``
    record on the worker prints ``--- Logging error ---`` to stderr. Only that class and
    only what the test added: no list is written back (pytest's per-phase root handler)
    and no module global records it, so neither reason ``_restore_logger_levels`` gives
    for leaving handlers alone applies. ``cli_log_files`` is read through ``sys.modules``
    after the test, which may be the first on the worker to import it.
    """
    loggers = (logging.getLogger(), logging.getLogger("kiro_crew"))
    inherited = [logger.handlers[:] for logger in loggers]
    yield
    cli_log_files = sys.modules.get("kiro_crew.cli_log_files")
    if cli_log_files is None:
        return
    append_only = cli_log_files._AppendOnlyLogFileHandler
    for logger, before in zip(loggers, inherited):
        for handler in logger.handlers[:]:
            if isinstance(handler, append_only) and handler not in before:
                logger.removeHandler(handler)
                with contextlib.suppress(Exception):
                    handler.close()


# ── the hooks system's process-wide dispatcher goes back after every test ──


@floor_guard
def _restore_hooks_integration_globals():
    """Put ``hooks_integration._lifecycle_dispatcher`` / ``_route_registry`` back.

    ``init_hooks_system`` -- which every test that builds the real dashboard app
    reaches through ``server.py`` -- assigns BOTH module globals and nothing in
    production ever clears them: a gateway sets them once at boot. In a worker they
    therefore carry the LAST such test's ``LifecycleDispatcher`` into every later
    test, together with whatever that test passed as ``cron_service`` -- routinely
    a ``MagicMock``. The trust-revoke teardown (``teardown_app_runtime`` ->
    ``on_app_disable`` -> ``_cleanup_app_crons``) reads that global and awaits the
    stale mock's cron store, gets ``object MagicMock can't be used in 'await'
    expression``, and reports ``hooks disable failed`` -- so the route answers 409
    ``teardown_incomplete`` for an app whose teardown had nothing to do.

    Measured on a five-run hygiene sweep: seven to nine of
    ``test_trusted_apps_api.py``'s revoke tests were red in EVERY round with that
    body, a different subset each round, and all of them pass alone -- the file
    is a victim, not the leak. Reproduced by replaying one worker's 1,874 files
    in order at ``-n0`` with a debug hook on the handler, which named the stale
    dispatcher and its ``MagicMock`` cron service. Restored rather than blamed,
    like the log-record factory above: the assignment is production's, the
    tests that trigger it are exercising real boot code, and any of ~170 files
    that build the app can be the one that lands before the victim. Reached
    through ``sys.modules`` so a worker that never imported the module pays
    nothing and no import is charged to the lazy-import ratchets.
    """
    hi = sys.modules.get("kiro_crew.apps.hooks_integration")
    before = None
    if hi is not None:
        before = (
            getattr(hi, "_lifecycle_dispatcher", None),
            getattr(hi, "_route_registry", None),
        )
    yield
    hi = sys.modules.get("kiro_crew.apps.hooks_integration")
    if hi is None:
        return
    if before is None:
        # Imported DURING the test: whatever it set is the test's, and the module
        # started life with both slots empty.
        before = (None, None)
    hi._lifecycle_dispatcher, hi._route_registry = before


# ── the relay client's published dashboard ingress goes back after every test ──


#: Module globals production assigns once at boot and never clears: ``(module, attribute)``.
#: Every entry starts life as ``None``.
_BOOT_WIRED_GLOBALS: tuple[tuple[str, str], ...] = (
    # ``install_relay_ingress`` (app build) and ``_start_aea_tunnel`` (through
    # ``relay_client.provider.publish_gateway_ingress``) publish the app's relay ingress.
    ("kiro_crew.dashboard.kiro_relay.ingress", "_published_ingress"),
    # ``DashboardState.__init__`` installs these three. Each callable closes over the
    # state (or its ``sessions``), so the last state a worker built -- usually a
    # ``MagicMock``-backed one, with every call it recorded -- lived until the next
    # test built another: up to ~300 MiB for the 2,000-slot scale tests.
    ("kiro_crew.acp.chat_runtime_sharing", "_tree_placement_reader"),
    # The FACADE, not ``subagent_parts.agent_policy``: ``_facade_compose`` rebinds the
    # composed setter and reader onto ``kiro_crew.subagent``'s globals, so that is the
    # dict ``set_parent_project_resolver`` writes. The part module's copy stays ``None``.
    ("kiro_crew.subagent", "_parent_project_resolver"),
    ("kiro_crew.decisions.impl_llm", "_runner_factory"),
    # ``register_coordinator``: a ``SubagentManager`` publishes its dependency
    # coordinator, whose stall monitor holds the manager and every mock it was built on.
    ("kiro_crew.taskq.dependency", "_current"),
)


@floor_guard
def _restore_boot_wired_globals():
    """Put back the module globals production wires once at boot (``_BOOT_WIRED_GLOBALS``).

    A gateway sets each one once, so every test that builds the real dashboard app or a
    ``DashboardState`` would otherwise hand the next test its ingress or its state. The
    next test sees the wrong object, and the worker keeps the whole state alive. Reached
    through ``sys.modules`` for the same reason as the hooks floor above. A module first
    imported during the test is put back to ``None``, the value it started with.
    """
    before = {
        entry: getattr(sys.modules[entry[0]], entry[1], None)
        for entry in _BOOT_WIRED_GLOBALS
        if entry[0] in sys.modules
    }
    yield
    for entry in _BOOT_WIRED_GLOBALS:
        module = sys.modules.get(entry[0])
        if module is not None:
            setattr(module, entry[1], before.get(entry))


#: What the agent budget is told the host has free unless a test says otherwise, in GB.
_BUDGET_FREE_GB = 64.0


@floor_guard
def _reset_agent_budget():
    """Give each test the gateway's one agent budget empty, on a host with memory to spare.

    A test that claims a session and never releases it would otherwise hand the next
    test a budget with a slot already held, or a line someone is still waiting in.

    The budget admits by the free memory of the machine the suite runs on, and a claim
    waits while it is short. A loaded CI runner had under 1 GB free, so every test that
    started a session with the fabric on waited there until its timeout. A test about
    memory patches the reading (``subagent._available_memory_gb`` or
    ``check_memory_available``) or the budget's own reader, and that answer is used;
    ``healthy_host_memory``, which only says the host has room, keeps the fixed one.
    Imported here, once per worker: the first test to claim is pinned too. So is
    ``claims_fabric``, which binds the budget by name: first imported while a test stands
    a fake budget in, it would keep that fake for the worker's life.
    """
    from kiro_crew import agent_budget, claims_fabric, fabric_engine_capacity  # noqa: F401

    budget = agent_budget.AGENT_BUDGET
    capacity = budget.capacity

    def patched() -> bool:
        from kiro_crew import subagent
        from kiro_crew.subagent_parts import host_memory

        check = subagent.check_memory_available
        return subagent._available_memory_gb is not host_memory._available_memory_gb or (
            check is not host_memory.check_memory_available
            and not getattr(check, "host_is_healthy", False)
        )

    def read_free() -> int:
        return (
            agent_budget._read_free() if patched() else agent_budget.free_slots_for(_BUDGET_FREE_GB)
        )

    def read_available_mb() -> float | None:
        return fabric_engine_capacity._read_available_mb() if patched() else _BUDGET_FREE_GB * 1024

    readers = budget._read_free, capacity._read_available_mb
    budget._read_free, capacity._read_available_mb = read_free, read_available_mb
    try:
        yield
    finally:
        budget._read_free, capacity._read_available_mb = readers
        budget._reset_for_tests()
        # The paging start pause too: a test that drives the loop watchdog's paging path
        # pauses new starts for 30 s, and the next test to claim a session would wait it out.
        pause = sys.modules.get("kiro_crew.start_pause")
        if pause is not None:
            pause.reset_for_tests()


# ── the adoption pin table's caches are re-filled after a test changes them ──


#: The zero-argument ``lru_cache``s that hold what the former built-in adoption pin table
#: says, as ``(module, function)``, in re-fill order: the second reads the first.
_ADOPTION_PIN_CACHES: tuple[tuple[str, str], ...] = (
    # The validated table, read from ``_PINS_PATH`` or the ``HARNESS_PINS_ENV`` file.
    ("kiro_crew.apps.builtin_adoption_pins", "load_adoption_pins"),
    # The agent-tool deny universe, which holds the tools a pin row froze.
    ("kiro_crew.apps.app_agent_tools", "shipped_tools"),
    # The host grants a pin row froze, the relay refusal among them; after the table.
    ("kiro_crew.apps.builtin_host_grants", "_read_frozen_host_grants"),
)


def _adoption_pin_cache(entry: tuple[str, str]):
    """The ``lru_cache`` *entry* names, or None when there is none to read.

    None when its module is not imported, or when a stand-in that a wider-scoped patch
    still holds is in its place.
    """
    cached = getattr(sys.modules.get(entry[0]), entry[1], None)
    return cached if hasattr(cached, "cache_info") else None


def _held_by(cached):
    """What *cached* holds, read as a cache hit, or None when it holds nothing."""
    return cached() if cached is not None and cached.cache_info().currsize else None


@floor_guard
def _clear_adoption_pin_caches():
    """Re-fill each cache in ``_ADOPTION_PIN_CACHES`` that the test changed.

    ``load_adoption_pins`` reads the table once per process, since the wheel file is
    immutable. A test that repoints it (``install_pins``, a ``HARNESS_PINS_ENV`` table)
    clears the cache on its way in, but its ``monkeypatch`` undo puts only the path back,
    so the fixture table stays cached. A later test on the worker then reads that table
    in place of the shipped one: a pinned app whose wheel copy is deleted loses the
    declarations its row froze, and the sandbox drops the names they protect. Which test
    reads it depends on the xdist schedule.

    So a cache that holds another object after the test than before it is cleared and
    filled again at once, from the shipped table the undo put back, and a failed re-fill
    leaves it empty. Left empty, the next test would read the table itself, and a test
    that patches ``Path.read_text`` for the whole process reads its own patch there. A
    test that never touched a cache costs it two cache hits and no read. The change is
    told by the object the cache holds, read as a hit: ``cache_clear()`` zeroes
    ``cache_info()``, so after a clear and one fill its counters read as untouched.

    A rootdir floor, so it tears down after the test's own ``monkeypatch`` is undone; a
    ``test/conftest_resets*.py`` guard tears down while the fixture path still holds.
    Its name puts it in the first segment, which tears down after
    ``_reset_platform_context``, so ``shipped_tools`` re-fills under the standalone
    context. ``builtin_adoption_pins._frozen_document`` parses only the text it is
    handed, and the raw read ``_pin_table_names`` is keyed on the table's path, the
    shipped one or a test's own ``tmp_path``, so neither is here. Modules are reached
    through ``sys.modules``, so a worker that never imported one imports nothing here.
    """
    held = [_held_by(_adoption_pin_cache(entry)) for entry in _ADOPTION_PIN_CACHES]
    yield
    for entry, before in zip(_ADOPTION_PIN_CACHES, held):
        cached = _adoption_pin_cache(entry)
        if cached is None or _held_by(cached) is before:
            continue
        cached.cache_clear()
        with contextlib.suppress(Exception):
            cached()


# ── logger levels go back after every test ──────────────────────────


#: What a logger nobody has configured looks like. ``logging.getLogger(name)`` builds
#: exactly this, so a name MISSING from the "before" snapshot restores to it rather than
#: being passed over -- otherwise a test that creates a logger and configures it leaks
#: through the one gap a snapshot cannot see.
_PRISTINE_LOGGER: tuple[int, bool] = (logging.NOTSET, False)


def _logger_levels() -> dict[str, tuple[int, bool]]:
    """``(level, disabled)`` for the root logger and every logger by name.

    ``loggerDict`` also holds ``PlaceHolder`` entries for the un-instantiated middle of a
    dotted name; those carry no level and are skipped. The root logger is not in it at
    all, so it is added under ``""`` -- the name ``logging.getLogger`` maps back to it.
    """
    snapshot: dict[str, tuple[int, bool]] = {
        name: (obj.level, obj.disabled)
        for name, obj in list(logging.Logger.manager.loggerDict.items())
        if isinstance(obj, logging.Logger)
    }
    root = logging.getLogger()
    snapshot[""] = (root.level, root.disabled)
    return snapshot


class _LoggerCensus:
    """The ``Logger`` objects of one ``loggerDict``, as of one reading of it."""

    __slots__ = ("logger_dict", "keys", "values", "names", "loggers")

    def __init__(self, logger_dict: dict) -> None:
        # One C-level copy, as ``_logger_levels`` takes: a thread a test left running
        # can create a logger while a Python-level loop walks the live dict.
        items = list(logger_dict.items())
        self.logger_dict = logger_dict
        self.keys = [name for name, _ in items]
        self.values = [obj for _, obj in items]
        loggers = [(name, obj) for name, obj in items if isinstance(obj, logging.Logger)]
        self.names = [name for name, _ in loggers]
        self.loggers = [obj for _, obj in loggers]

    def current(self) -> bool:
        """Whether ``loggerDict`` is this dict and holds these entries, in this order."""
        logger_dict = logging.Logger.manager.loggerDict
        # By identity, never ``==``: an entry replaced by an object that compares equal
        # to the one it replaced is still a different logger to read.
        return (
            logger_dict is self.logger_dict
            and len(logger_dict) == len(self.values)
            and all(map(operator.is_, logger_dict.values(), self.values))
            and list(logger_dict) == self.keys
        )


#: The last census taken, reused for as long as it is current.
_LOGGER_CENSUS: _LoggerCensus | None = None


def _logger_census() -> _LoggerCensus:
    """The census of the live ``loggerDict``: the last one if still current, else a new one."""
    global _LOGGER_CENSUS
    census = _LOGGER_CENSUS
    if census is None or not census.current():
        census = _LOGGER_CENSUS = _LoggerCensus(logging.Logger.manager.loggerDict)
    return census


def _put_logger_levels_back(before: dict[str, tuple[int, bool]]) -> None:
    """Restore every live logger to *before*; a name missing from it goes to pristine."""
    for name, after in _logger_levels().items():
        level, disabled = before.get(name, _PRISTINE_LOGGER)
        if after == (level, disabled):
            continue
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.disabled = disabled


@floor_guard
def _restore_logger_levels():
    """Put every logger's level and ``disabled`` flag back after each test.

    A level is PROCESS-GLOBAL and HIERARCHICAL, which together are what make a leak here
    so hard to attribute: ``Logger.debug`` checks the EFFECTIVE level, so an explicit
    level left on ``kiro_crew`` decides what every ``kiro_crew.*`` logger in the worker
    may emit, and it outranks the root level ``caplog.at_level()`` sets. The victim then
    sees ``caplog.text == ""`` -- not the wrong text, NOTHING -- from a test that passes
    alone, in a file that has nothing to do with the cause.

    Measured: ``test_slack_gateway_more_coverage.py::TestDeliverCronResponse::
    test_options_post_failure_still_delivers_text`` asserts on a ``logger.debug`` line and
    reds whenever ``test_cli_cron.py::TestCronCli::test_cli_argparse_cron_add_agent_flag``
    shares its worker -- an ARGPARSE test, in a file with no connection to Slack. It
    drives the real ``cli.main()``, whose ``_setup_cli_logging`` pins ``kiro_crew`` at
    WARNING, exactly as production does once per process and never undoes. Test modules
    across the suite drive ``main()`` that way.

    Restoring rather than blaming, for the same reason as ``_restore_log_record_factory``
    above: configuring logging is what the entry point under test is FOR, so demanding
    per-module bookkeeping from every test that reaches it buys no coverage and is one
    forgotten fixture away from reappearing. The damage is to OTHER tests, so stopping it
    propagating is the whole job.

    **HANDLERS are deliberately not restored, and the boundary is not squeamishness.** A
    handler is routinely paired with a module-global that records it as installed --
    ``dashboard.handlers.updates._log_ring_handler_installed`` is the live example -- and
    a floor can detach the handler but cannot know to clear the flag. That leaves the
    module in a state neither a test nor production can otherwise reach: the singleton
    reports installed while nothing is attached, so the next caller is handed a handler
    that receives nothing. Restoring the ROOT logger's handler list is unsafe for a
    second, independent reason: pytest's ``catching_logs`` adds one per test PHASE and
    removes it at the phase boundary, so a list snapshotted during setup would be written
    back during teardown, re-attaching the setup phase's handler and dropping the one the
    teardown phase is capturing through.

    The file handlers ``_setup_cli_logging`` leaves on ``kiro_crew`` -- each writing a
    ``gateway.log`` under a ``tmp_path`` the next test deletes -- are a separate defect
    from this one, and not what empties ``caplog``. ``_restore_cli_log_file_handlers``
    above takes them off: by class, and only the ones the test added, which neither
    reason here reaches.

    The levels are read through ``_logger_census``: the list of live ``Logger`` objects,
    kept while ``loggerDict`` holds the same entries, so a test that leaves every level
    as it found it costs two list reads on each side and no per-name work. Anything
    else -- a changed level, a logger created or replaced during the test -- goes
    through ``_put_logger_levels_back`` with the same "before" mapping a full
    snapshot would have produced.
    """
    before_disable = logging.Logger.manager.disable
    census = _logger_census()
    levels = [logger.level for logger in census.loggers]
    disabled = [logger.disabled for logger in census.loggers]
    root = logging.getLogger()
    root_before = (root.level, root.disabled)
    yield
    root = logging.getLogger()
    unchanged = (
        _logger_census() is census
        and [logger.level for logger in census.loggers] == levels
        and [logger.disabled for logger in census.loggers] == disabled
        and (root.level, root.disabled) == root_before
    )
    if not unchanged:
        before = dict(zip(census.names, zip(levels, disabled)))
        before[""] = root_before
        _put_logger_levels_back(before)
    if logging.Logger.manager.disable != before_disable:
        logging.disable(before_disable)


#: Ceiling for joining a closed loader's ``skill-catalog-refresh`` worker; it exits on
#: its next wake, which ``close()`` triggers.
_SKILL_CATALOG_JOIN_SECS = 5.0


def _live_skills_loaders() -> list:
    """Every ``SkillsLoader`` alive in this process, read from production's weak registry.

    Empty until something has imported ``kiro_crew.skill_live_loaders``, which is also
    the only way a loader can exist, so a test that never touches skills pays one dict
    lookup.
    """
    live = sys.modules.get("kiro_crew.skill_live_loaders")
    if live is None:
        return []
    with live._LIVE_LOCK:
        return list(live._LIVE)


def close_skills_loaders_opened_since(before: "set[int]") -> int:
    """Close every open loader whose ``id`` is not in *before*; return how many it closed.

    ``close()`` releases the skill search index (``skill_search_index.sqlite3`` with its
    ``-wal`` and ``-shm``: three descriptors) and wakes the catalog worker. The workers
    share one ``_SKILL_CATALOG_JOIN_SECS`` budget, best-effort: a build still walking when
    its share runs out keeps its index handle, which the index pass then closes. An
    ``id`` reused by a loader built after an older one was collected is missed, never
    over-closed.
    """
    opened = [
        loader
        for loader in _live_skills_loaders()
        if id(loader) not in before and not loader._closed
    ]
    for loader in opened:
        loader.close()
    workers = [loader._catalog_worker for loader in opened]
    workers = [worker for worker in workers if worker is not None]
    for worker in workers:
        worker.join(timeout=_SKILL_CATALOG_JOIN_SECS / len(workers))
    return len(opened)


#: Every ``SkillSearchIndex`` built since the current test's floor fixture set up, held
#: strongly so an index whose loader was already collected can still be closed.
_SKILL_INDEXES_BUILT: list = []


@pytest.fixture(autouse=True, scope="session")
def _record_skill_search_indexes():
    """Record every ``SkillSearchIndex`` built in this session, for the per-test close.

    The live-loader registry is weak, so a loader the test dropped is gone from it by
    teardown, while its index's connection, a reference cycle, still holds its
    descriptors. Recording the index itself is what lets the floor close that
    connection. Patched once per session, through ``MonkeyPatch.context`` so it is put
    back at the end.
    """
    from kiro_crew.skill_search_index import SkillSearchIndex

    original = SkillSearchIndex.__init__

    @functools.wraps(original)
    def _recording_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        _SKILL_INDEXES_BUILT.append(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SkillSearchIndex, "__init__", _recording_init)
        yield
    _SKILL_INDEXES_BUILT.clear()


def close_skill_indexes_built_this_test() -> int:
    """Close every recorded index that still has a connection, and forget them all.

    ``close()`` is idempotent and takes the index's own lock, and a closed index answers
    later calls as unusable, so closing one whose loader is still building is safe.
    """
    built = list(_SKILL_INDEXES_BUILT)
    _SKILL_INDEXES_BUILT.clear()
    open_indexes = [index for index in built if index._conn is not None]
    for index in open_indexes:
        index.close()
    return len(open_indexes)


@floor_guard
def _close_skills_loaders_the_test_opened(_isolate_kirocrew_home, _record_skill_search_indexes):
    """Close every ``SkillsLoader`` this test built, wherever it was built.

    A loader holds an open SQLite connection, and an unclosed ``sqlite3.Connection`` is
    a reference cycle on CPython 3.11+, so a dropped loader keeps its three descriptors
    until the cyclic collector happens to run. Loaders come from test bodies, helpers,
    function fixtures and production defaults the test only drives
    (``ContextBuilder``'s ``SkillsLoader()``, the dashboard's standalone loader), so a
    per-module opt-in cannot reach them all. Measured on macOS, where the default soft
    ``ulimit -n`` is 256: one xdist worker ended a backend shard with up to 335 such
    descriptors open, and from the 256th on every test on that worker failed with
    ``EMFILE``. GitHub's macOS runners allow 10240, which is why CI never showed it.

    Two passes: the loaders still alive are closed and their catalog workers joined,
    then every search index built during the test is closed, which also reaches the
    index of a loader the test dropped before teardown.

    The snapshot is taken after every broader-scoped fixture is set up, so a loader a
    module or session fixture shares across tests stays open. Depending on
    ``_isolate_kirocrew_home`` orders the teardown before that pin lifts, so the joined
    worker finishes under this test's data home.
    """
    before = {id(loader) for loader in _live_skills_loaders()}
    _SKILL_INDEXES_BUILT.clear()
    yield
    close_skills_loaders_opened_since(before)
    close_skill_indexes_built_this_test()


def _drain_windows_proactor_finalizers() -> None:
    """Suppress 'Event loop is closed' from ProactorEventLoop transport finalizers.

    On Windows with Python 3.12+, ``asyncio.run()`` creates a ProactorEventLoop,
    runs the coroutine, then CLOSES the loop. The IocpProactor's transport objects
    store a reference to their own loop (``self._loop``). When those transports are
    garbage-collected later, their ``__del__`` methods call
    ``self._loop.call_soon()`` on the *original* closed loop — not whatever loop is
    currently set. This raises ``RuntimeError: Event loop is closed`` as an
    unraisable exception.

    On an xdist worker process, unraisable exceptions write to stderr and cause
    exit code 1 — failing the CI shard with no named test failure.

    The fix: install a ``sys.unraisablehook`` that silences ``RuntimeError: Event
    loop is closed`` from asyncio transport ``__del__`` methods, and an ``atexit``
    handler that forces GC while the hook is still active to drain pending
    finalizers before interpreter shutdown (where unraisablehook itself may be
    torn down).
    """
    _original_unraisablehook = sys.unraisablehook

    def _suppress_closed_loop(unraisable: sys.UnraisableHookArgs) -> None:
        """Suppress 'Event loop is closed' from transport __del__."""
        exc = unraisable.exc_value
        if isinstance(exc, RuntimeError) and str(exc) == "Event loop is closed":
            # Silently swallow — the transport is being finalized after its loop
            # closed, which is harmless (the I/O is already done).
            return
        # Everything else goes to the original hook.
        if _original_unraisablehook is not None:
            _original_unraisablehook(unraisable)
        else:
            sys.__unraisablehook__(unraisable)

    sys.unraisablehook = _suppress_closed_loop

    # Force GC while the hook is active to drain finalizers before interpreter
    # shutdown tears down sys.unraisablehook itself.
    gc.collect()
    gc.collect()

    def _final_gc_pass() -> None:
        """Last-resort GC at interpreter exit while the hook is still installed."""
        try:
            gc.collect()
        except (TypeError, AttributeError):
            pass

    atexit.register(_final_gc_pass)


#: The containers the walk in :func:`release_module_tracebacks` looks inside.
_TABLE_CONTAINERS = (dict, list, tuple, set, frozenset)

#: The most references one walk queues, duplicates included, so a module holding a large
#: table costs a bounded scan.
_MODULE_TRACEBACK_WALK_CAP = 50_000


def _drop_tracebacks(values, own_module: str) -> int:
    """Set ``__traceback__`` to None on the exceptions the walk reaches from *values*.

    It enters plain containers (dict keys and values included), an exception's ``args``,
    cause, context and attributes, and instances of classes *own_module* defines (a
    scenario row). It does not enter mocks, closures, partials, or instances of classes
    from other modules. Children come from ``gc.get_referents``, so no ``__iter__``,
    ``values()`` or ``__getattr__`` of the walked objects runs. Every reference it
    queues counts against :data:`_MODULE_TRACEBACK_WALK_CAP`.
    """

    def walked(value: object) -> bool:
        # type(), never isinstance(): a proxy whose ``__class__`` raises must not stop it.
        kind = type(value)
        return issubclass(kind, (BaseException, *_TABLE_CONTAINERS)) or (
            kind.__module__ == own_module and not issubclass(kind, type)
        )

    pending = deque(value for value in values if walked(value))
    seen: set[int] = set()
    dropped = 0
    budget = _MODULE_TRACEBACK_WALK_CAP
    while pending and budget > 0:
        value = pending.popleft()
        budget -= 1
        if id(value) in seen:
            continue
        seen.add(id(value))
        if issubclass(type(value), BaseException) and value.__traceback__ is not None:
            value.__traceback__ = None
            dropped += 1
        pending.extend(inner for inner in gc.get_referents(value) if walked(inner))
    return dropped


def release_module_tracebacks(item, nextitem) -> int:
    """Drop the tracebacks a test module's tables keep alive, once the worker leaves it.

    An exception instance kept at module level (a scenario table, a ``parametrize``
    value) gets ``__traceback__`` set each time a test raises it, and that traceback
    holds every frame it passed through, with the test's gateway, mocks and state.
    pytest keeps every test module and every item's parameters for the session, so the
    last raise of each such exception would stay alive for the rest of the worker.

    Each item's own parameters are walked after its teardown. The module's globals are
    walked once the next item is in another module, or there is none. Returns how many
    tracebacks it dropped.
    """
    callspec = getattr(item, "callspec", None)
    module = getattr(item, "module", None)
    own = getattr(module, "__name__", "")
    params = getattr(callspec, "params", None)
    dropped = _drop_tracebacks(dict.values(params), own) if type(params) is dict else 0
    if module is None or (nextitem is not None and getattr(nextitem, "module", None) is module):
        return dropped
    return dropped + _drop_tracebacks(dict.values(vars(module)), own)
