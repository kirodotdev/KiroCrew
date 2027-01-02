"""Per-test resets of process-global ``kiro_crew.dashboard`` state.

The suite conftest imports and re-binds these names so pytest registers each fixture as
its own. Plain module, never collected.
"""

from __future__ import annotations

import itertools
import sys
from collections import OrderedDict
from importlib import import_module
from typing import Any

from conftest_guards import per_test_guard


def _if_loaded(name: str) -> Any:
    """The module *name* once it is in ``sys.modules``, else None: never the first to load it.

    A pool thread the test started may be loading it just then, and ``sys.modules`` holds
    it from the first line on. ``import_module`` waits on its import lock for the rest.
    Bound here, so a test that still patches ``importlib`` at teardown does not reach it.
    """
    return import_module(name) if sys.modules.get(name) is not None else None


@per_test_guard
def _no_full_chat_lapse_timers():
    """No lapse timer left: ``full_chat_waits._place`` keeps the earlier of two timers,
    so one an earlier test left on a state would decide this test's timer."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.full_chat_waits")
        if module is not None:
            for _loop, timer in list(module._LAPSE_TIMERS.values()):
                timer.cancel()
            module._LAPSE_TIMERS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_live_voice_memory():
    """No conversation of an earlier test: ``desktop_agent_voice`` keeps what was said and who
    talks, by gateway, for some minutes after a socket closed."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.handlers.desktop_agent_voice")
        for name in ("_memories", "_conversing"):
            getattr(module, name, {}).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_open_mcp_questions():
    """Clear ``full_chat_waits._OPEN_QUESTIONS`` before and after each test.

    It holds each slot's open MCP-question futures, so one test's unresolved ask
    would set a later test's ``needs_full_chat`` on a slot it reached again.
    """

    def clear():
        waits = sys.modules.get("kiro_crew.dashboard.full_chat_waits")
        held = getattr(waits, "_OPEN_QUESTIONS", None)
        if held is not None:
            held.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_chat_turn_event_writes():
    """Start and end each test with no chat-turn completion write or held end (``crew_api_chat_turn_events``).

    A turn that reaches ``_end_turn_tail`` leaves its write task in these module sets
    until it finishes. A task an earlier test left belongs to that test's closed loop, so
    a later test's ``drain_chat_turn_writes`` would wait on it. Only dropped, never
    cancelled: cancelling a task of a closed loop raises.
    """

    def clear():
        module = _if_loaded("kiro_crew.dashboard.crew_api_chat_turn_events")
        if module is not None:
            module._PENDING_WRITES.clear()
            module._OPEN_TASKS.clear()
            module._NEWEST.clear()
            module._DETACHED_ENDS.clear()
            module._GRANTS_MISSED.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_chat_list_event_books():
    """Start and end each test with no chat list book, served state,
    pending compare or started turn (``crew_api_chat_list_events``), and no live
    turn stream record (``crew_api_chat_stream``).

    Each is keyed weakly by a state or slot object, but a state a module-scoped
    fixture keeps across tests would carry an earlier test's book (read from that
    test's data home) into a later one. Read from ``sys.modules``, so the floor does
    not import the module.
    """

    def clear():
        module = _if_loaded("kiro_crew.dashboard.crew_api_chat_list_events")
        if module is not None:
            module._BOOKS.clear()
            module._WAITING.clear()
            module._SERVED.clear()
            module._SOON.clear()
            module._STARTED.clear()
        # The lines the Runtime Fabric queues for a long list's edits, by state.
        edits = _if_loaded("kiro_crew.dashboard.chat_list_edits_fabric")
        if edits is not None:
            edits._EDITS.clear()
            edits._LINES.clear()
        # The usable agents' ids it keeps for the chat list, and the values the config
        # memo keeps, one of which those ids are made of.
        listed = _if_loaded("kiro_crew.dashboard.crew_api_chat_list_fabric")
        if listed is not None:
            listed._IDS = None
        memo = _if_loaded("kiro_crew.config.load_memo")
        if memo is not None:
            memo._memo.clear()
        # The live turn stream's records (crew_api_chat_stream), keyed by state too.
        stream = _if_loaded("kiro_crew.dashboard.crew_api_chat_stream")
        if stream is not None:
            stream._BOOKS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_pr_watch_turns():
    """Start and end each test with no watch turn, kept turn fact, landed mark or their file,
    ended turn waiting for its facts, stalled or held slot or bound source
    (``dashboard.mcp_watch_turns``), and no awake-time anchor or hold start
    (``events.pr_watch``). Read from ``sys.modules``, so the floor does not import them.
    """

    def clear():
        for name, attribute in (
            ("kiro_crew.dashboard.mcp_watch_turns", "_RUNNING"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_KEPT"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_ENDED"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_STALLED"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_SOURCE"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_HELD"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_HELD_READ"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_WANTED"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_HOLDING"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_HELD_NOTICE"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_ENDS"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_ENDS_READ"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_ENDS_WRITER"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_FACTS"),
            ("kiro_crew.dashboard.mcp_watch_turns", "_EVENTS_ON"),
            ("kiro_crew.events.pr_watch", "_ANCHORS"),
            ("kiro_crew.events.pr_watch_gated", "_ANCHORS"),
            ("kiro_crew.events.pr_watch_gated", "_REREADS"),
            ("kiro_crew.events.pr_watch_gated", "_HOLD_STARTS"),
            ("kiro_crew.events.pr_watch_gated", "_COMPOSING"),
        ):
            module = _if_loaded(name)
            if module is not None:
                getattr(module, attribute).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_chat_event_streams():
    """Start and end each test with no gateway chat-stream log and no chat-stream
    state (``crew_api_chat_event_records``, ``crew_api_chat_events``).

    The log holds one data home's file ends, open markers, closed flag and the loop
    its waits belong to; the publisher's tables hold each state's opened chats and id
    key and each slot's running turn. Read from ``sys.modules``, so the floor does not
    import the modules.
    """

    def clear():
        records = _if_loaded("kiro_crew.dashboard.crew_api_chat_event_records")
        if records is not None:
            with records._gateway_lock:
                records._gateway = None
        events = _if_loaded("kiro_crew.dashboard.crew_api_chat_events")
        if events is not None:
            for table in (events._CHATS, events._TURNS, events._SEEN, events._TURN_CHATS):
                table.clear()
            events._ENDED_AWAY.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_creator_titles():
    """Give every test an EMPTY last-known-title registry (``dashboard.creator_titles``).

    Every lineage join remembers the titles of the live rows it sees, process-wide, and
    a remembered title rides any later ``parent`` that cites that slot as closed. Left
    over, one test's titles would add a ``title`` key to another test's exact-payload
    assertion -- and the module that writes them is not the one that misreads them.
    Read from ``sys.modules`` rather than imported, so a test that pins what a code
    path imports never sees this fixture load the module for it.
    """
    import sys as _sys

    def _reset() -> None:
        mod = _sys.modules.get("kiro_crew.dashboard.creator_titles")
        if mod is not None:
            mod._reset_for_tests()

    _reset()
    try:
        yield
    finally:
        _reset()


@per_test_guard
def _isolate_builtin_template_scan(_floor_monkeypatch):
    """Give each test no kept shipped-template scan (``dashboard_templates.catalog``).

    A kept scan is keyed on its folder's names and stats, so a test that counts or
    patches the loader would otherwise see an earlier test's scan answer for it. Only
    an imported module can hold one, so a run that never imports it pays nothing.
    """
    catalog = sys.modules.get("kiro_crew.dashboard_templates.catalog")
    if catalog is None:
        return
    _floor_monkeypatch.setattr(catalog, "_builtin_memo", None)


@per_test_guard
def _forget_seen_notifications_file(_floor_monkeypatch):
    """Give each test no remembered notifications-file line count (``_seen_file``).

    A count kept from an earlier test's file would let an append skip the read that
    decides the trim. Only an imported module can hold one.
    """
    module = sys.modules.get("kiro_crew.dashboard.state_parts.notification_log")
    if module is not None:
        # ``raising=False``: a tree with the production change reverted (prove.py)
        # has no such global, and the guard must not turn every test there into a
        # setup error.
        _floor_monkeypatch.setattr(module, "_seen_file", None, raising=False)


@per_test_guard
def _fresh_kas_workflow_dashboard_state(_floor_monkeypatch):
    """Start every test with no Kiro Workflows boot recovery, trigger install or death listener.

    ``handlers.kas_workflows._BOOT_RECOVERY`` holds the one boot-recovery task a process
    starts, so a task one test started, bound to that test's loop, would make every later
    ``start_kas_boot_recovery`` on the worker return without starting one.
    ``kas_workflow_triggers._UNSUBSCRIBE`` holds what an install undoes, so a later
    install would call into an earlier test's dashboard state. ``runtime_death._listeners``
    holds the crash listener that install subscribes, so a death a later test announces
    would schedule a reconnect for an earlier test's chats. The background-task hooks
    are reset the same way: ``dashboard.background_tasks._UNINSTALL`` (what their install
    undoes) and ``agent_sdk.background_tasks.STORE`` (the gateway's one record, which the
    KAS and Claude adapters write), so no test inherits another's tasks or listeners, and
    so are ``agent_sdk.held_job_notices._HELD`` (the notices KAS holds for a running turn),
    its drop counts, the order it holds them in and the turns told of a running job.
    Each module is only reset when it is loaded, so the floor imports nothing.
    """
    for name, attr in (
        ("kiro_crew.dashboard.handlers.kas_workflows", "_BOOT_RECOVERY"),
        ("kiro_crew.dashboard.kas_workflow_triggers", "_UNSUBSCRIBE"),
        ("kiro_crew.runtime_death", "_listeners"),
        ("kiro_crew.dashboard.background_tasks", "_UNINSTALL"),
    ):
        module = sys.modules.get(name)
        if module is not None:
            _floor_monkeypatch.setattr(module, attr, [])
    store = sys.modules.get("kiro_crew.agent_sdk.background_tasks")
    if store is not None:
        _floor_monkeypatch.setattr(store, "STORE", store.BackgroundTaskStore())
        # What each session start stated, which the operating contract reads.
        _floor_monkeypatch.setattr(store, "_STARTED_WITH_JOBS", {})
    # The runs that read their own jobs.
    settle = sys.modules.get("kiro_crew.agent_sdk.background_settle")
    if settle is not None:
        for attr in ("_ADMITTED", "_PROVIDERS", "_STARTED", "_EVENTS", "_SEEN", "_EARLIER"):
            _floor_monkeypatch.setattr(settle, attr, {})
        _floor_monkeypatch.setattr(settle, "_STOPPING", set())
        _floor_monkeypatch.setattr(settle, "_LAST_STAMP", [0.0])
    # The job-end notices KAS holds for a running turn.
    held = sys.modules.get("kiro_crew.agent_sdk.held_job_notices")
    if held is not None:
        _floor_monkeypatch.setattr(held, "_HELD", OrderedDict())
        _floor_monkeypatch.setattr(held, "_TOLD", OrderedDict())
        _floor_monkeypatch.setattr(held, "_DROPPED", dict.fromkeys(held._DROPPED, 0))
        _floor_monkeypatch.setattr(held, "_ORDER", itertools.count())
    dash = sys.modules.get("kiro_crew.dashboard.background_tasks")
    if dash is not None:
        _floor_monkeypatch.setattr(dash, "_GRANT_ENDED_AT", [0.0])
    # The macOS swap watch's claims: which stop took each job, and how many watches run.
    swap = sys.modules.get("kiro_crew.dashboard.background_job_swap_watch")
    if swap is not None:
        _floor_monkeypatch.setattr(swap, "_CLAIMS", swap._Claims())


_DASH = "kiro_crew.dashboard."

#: Module -> the dicts and ordered maps production code only fills in place. Each is a memo
#: or a bounded note keyed by a url, path, key or session: dropping it costs a re-read.
_CLEARED_IN_PLACE = {
    _DASH + "handlers.link_meta": ("_CACHE",),
    _DASH + "handlers.usage_outcome": ("_memo",),
    _DASH + "handlers.artifacts_parts.remote_artifacts": ("_remote_comment_cache",),
    _DASH + "handlers.knowledge_sync": ("_LIVE_SYNC_CLAIMS",),
    # Each loop's latest Sources estimate task, which holds that test's loop.
    _DASH + "handlers.knowledge_sources": ("_running_estimates",),
    _DASH + "state_parts.status_payload": ("_BUNDLE_ID_CACHE",),
    _DASH + "terminal_commands": ("_cache",),
    _DASH + "warm_task_brief_inputs": ("_live_cache",),
    # The tool calls YOLO alone approved, which a timed grant's end stops, the calls put
    # to a card, which a YOLO switched on may answer, and whose YOLO holds each noted job.
    _DASH + "background_tasks": ("_GRANT_CALLS", "_CARD_CALLS"),
    # The calls Trust would approve with no card.
    _DASH + "background_grant_end": ("TRUSTED_CALLS",),
    # The chats an earlier test's crash left waiting for a reconnect.
    _DASH + "kas_workflow_triggers": ("_RECONNECTS",),
    # Each test sees its own first scoped-hook miss logged, and its own first search the
    # sandbox refused ``rg`` for.
    "kiro_crew.hook_scope": ("_LOGGED_MISSES",),
    _DASH + "handlers.files": ("_GREP_REFUSALS_LOGGED",),
    # The over-cap ``dashboard.session_favorites`` WARNING is said once per count, so one
    # test's over-long list would otherwise silence it for a later test.
    "kiro_crew.config.sections_dashboard_favorites": ("_OVERFLOW_WARNED",),
    # Keyed by chat and shard path, and holding that data home's rows.
    "kiro_crew.usage_row_tail": ("_KEPT",),
}

#: Module -> name -> what it holds when emptied: a fresh dict (a callable), ``None`` or ``()``.
#: Production code rebinds each of these to the value it just computed (a reply it may also
#: hand to a caller), so the guard rebinds back instead of emptying the object a test may hold.
#: A key or signature stored beside a value goes back with it, or the old key would match.
_SYSTEM_MEMOS: dict[str, Any] = {
    "_STATIC_SYSTEM_INFO": None,
    "_metrics_cache": dict,
    "_proc_scan_cache": dict,
}
_REBOUND_EMPTY: dict[str, dict[str, Any]] = {
    _DASH + "handlers.usage": {"_CACHE": dict},
    _DASH + "handlers.member_usage": {"_SHARD_ROWS": dict},
    _DASH + "handlers.usage_context": {"_CONTEXT_CACHE": None, "_CONTEXT_CACHE_KEY": None},
    _DASH + "handlers.usage_cost": {"_COST_CACHE": None, "_COST_CACHE_KEY": None},
    _DASH + "handlers.usage_history": {"_TOKEN_CACHE": dict, "_TOKEN_CACHE_KEY": None},
    "kiro_crew.usage_rows": {"_SCAN_CACHE": None, "_SCAN_CACHE_KEY": None},
    _DASH + "handlers.usage_sessions": {"_SESSIONS_CACHE": None},
    _DASH + "handlers.usage_spend": {"_SLOT_SPEND_CACHE": dict, "_SLOT_SPEND_CACHE_SIG": ()},
    _DASH + "handlers.telemetry": {"_CACHE": None, "_CACHE_KEY": None, "_CLOSED": None},
    _DASH + "handlers_system": _SYSTEM_MEMOS,
    _DASH + "handlers.updates_channel": {"_changelog_cache": None},
    _DASH + "handlers_channel": {"_presets_cache": None},
    _DASH + "handlers.codex_usage": {"_last_reading": None},
    # Keyed on the file's modification time alone, so another test's build of the same time
    # would be answered.
    _DASH + "page_files": {"_INDEX_HTML_CACHE": None},
    # The last crews answer logged: left set, a test's first answer would log at DEBUG.
    _DASH + "handlers.relay_viewer": {"_last_crews_outcome": None},
    # ``install_hook_scope_projects`` closes over one test's ``DashboardState``.
    "kiro_crew.hook_scope": {"_project_resolver": None, "_root_resolver": None},
    # The store readers bound at first use, so a test's patched ``card_store_for``
    # is not the reader every later test on the worker gets.
    _DASH + "full_chat_waits": {"_READERS": None},
    # Singletons built at first use on ``config_dir()``, or a skills loader rooted in the
    # data home, so they keep the data home of the test that built them, and every later
    # test on the worker reads and writes there.
    "kiro_crew.artifacts": {"_default_store": None, "_default_folder_store": None},
    "kiro_crew.slack.events_home_tab": {"_skills_loader": None},
    # Loads one data home's code-channel bindings once and answers them from memory.
    "kiro_crew.slack.code_channels.store": {"_STORE": None},
    # Keyed on the marker files' names, mtimes and sizes, not on the data home they sit in.
    "kiro_crew.crewmate_prune_migration": {"_removed_cache": None},
}


@per_test_guard
def _forget_dashboard_plain_caches():
    """Start and end each test with these memos empty and these lazy singletons unbuilt.

    Each one is keyed by a url, path, session or data home, is a single reading of the
    machine or a data folder, or is a store or loader built on one test's data home, and
    tests reuse those keys under a fresh home, so a value one test filled would be answered
    to the next test on the same xdist worker: a usage total, a link preview, a system
    metric, an artifact store. Left out on purpose: threads, tasks, futures, locks and
    pools, the caches that hold a token, a grant, a sign-in or a redaction, and the ones
    another reset in this file already owns. Cleared without each module's lock, since a
    test may hold a replacement lock that refuses entry when this guard tears down. Read
    from ``sys.modules`` so a test that never imports a module pays nothing.
    """

    def clear():
        for name, attrs in _CLEARED_IN_PLACE.items():
            module = sys.modules.get(name)
            for attr in attrs if module is not None else ():
                getattr(module, attr).clear()
        for name, empties in _REBOUND_EMPTY.items():
            module = sys.modules.get(name)
            for attr, empty in empties.items() if module is not None else ():
                setattr(module, attr, empty() if callable(empty) else empty)
        # A zone name's lookup, which a test that swaps the zone data would leave behind.
        usage_rows = sys.modules.get("kiro_crew.usage_rows")
        zone_clear = getattr(getattr(usage_rows, "_loaded_zone", None), "cache_clear", None)
        if zone_clear is not None:
            zone_clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_inventory_gauges():
    """Start and end each test with ``inventory_gauges`` read afresh.

    Its ``_cache`` of counts, ``_probe_failures``, warned probes and the
    ``_skills_loader`` / ``_lesson_store`` it builds on first use all come from one
    test's data home. ``reset_for_testing`` drops them under the module's ``_lock``,
    which its metric-reader threads also take.
    """

    def clear():
        module = sys.modules.get("kiro_crew.metrics.inventory_gauges")
        if module is not None:
            module.reset_for_testing()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_crew_workers_cache():
    """Give every test an EMPTY Crew worker list cache (``handlers.crew_workers``).

    The list read keeps closed workers, titles and ledger facts per root, process-wide,
    and tests reuse root keys with other data. Read from ``sys.modules``, so it never
    loads the module for a test.
    """
    mod = sys.modules.get("kiro_crew.dashboard.handlers.crew_workers")
    if mod is not None:
        mod._reset_for_tests()
    yield


@per_test_guard
def _forget_followed_crew_boards():
    """Drop what ``dashboard.crew_work`` keeps of followed boards, their questions included.

    Read from ``sys.modules``, so it never loads the module for a test.
    """
    mod = sys.modules.get("kiro_crew.dashboard.crew_work")
    # ``getattr``: prove.py runs these tests against the base's module too.
    for name in ("_asks", "_asks_only"):
        if held := getattr(mod, name, None):
            held.clear()


@per_test_guard
def _forget_workers_a_person_ended():
    """Drop the workers ``worker_ended`` notes as stopped or closed by a person.

    Tests reuse worker keys, so one test's Stop would make a later test's item stale.
    """
    if mod := sys.modules.get("kiro_crew.worker_ended"):
        mod._ended.clear()
        # ``getattr``: prove.py runs these tests against the base's module too.
        getattr(mod, "_ran", set()).clear()
        mod._loaded_from = None
        mod._unsaved = False


@per_test_guard
def _forget_app_event_declarations():
    """Start and end each test with no app in ``ws_event_scope._declared_cache``.

    It keeps each app's enablement, declared events and token cutoff for 30 s, keyed by
    the app's name, and tests reuse names under a fresh home, so an entry one test read
    would decide a later test's socket. Read from ``sys.modules``, so it never loads the
    module for a test.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.ws_event_scope")
        if module is not None:
            module._declared_cache.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_background_compaction():
    """Start and end each test with no background compaction summary, seed, cooldown or fallback.

    ``chat_turn/background_compaction`` keeps them per session key, process-wide, and
    tests reuse keys, so a summary one test left would switch a later test's chat. Read
    from ``sys.modules``, so it never loads the module for a test.
    """
    names = (
        "_BG_COMPACT_SUMMARIES",
        "_BG_COMPACT_SEEDS",
        "_BG_COMPACT_LANDINGS",
        "_BG_COMPACT_SWITCHED",
        "_BG_COMPACT_NO_REPLAY",
        "_BG_COMPACT_LAUNCHES",
    )

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.chat_turn.background_compaction")
        if module is not None:
            for name in names:
                getattr(module, name).clear()
        scope = sys.modules.get("kiro_crew.background_compaction_scope")
        if scope is not None:
            scope._FALLBACK.clear()
            scope._COVERED.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_context_cap_idle_checks():
    """Start and end each test with no context-cap idle check armed.

    ``chat_turn/context_cap`` keeps one sleeping task per slot key, process-wide, and
    tests reuse keys, so a check one test armed would act on a later test's chat. Each
    is cancelled, then the table cleared. Read from ``sys.modules``, so it never loads
    the module for a test.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.chat_turn.context_cap")
        checks = getattr(module, "_CONTEXT_CAP_IDLE_CHECKS", None)
        if checks is not None:
            for task in list(checks.values()):
                task.cancel()
            checks.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_page_summary_runs():
    """No summary run, queued tick or once-only book note one test left for the next.

    ``page_summaries`` holds its runs in flight (``_TASKS``, ``_RUNNING``, ``_AGAIN``, ``_MOVED``)
    and logs an unreadable book once a path (``_UNREADABLE_LOGGED``), and the turn-offs
    the send permits the gate reads (``_PERMITS``); a later test on
    the worker would otherwise find a Bot already running or a note already given.
    """

    def clear():
        upgrade = sys.modules.get("kiro_crew.dashboard.page_upgrade")
        if upgrade is not None:
            # Its once-only unreadable-book note, and what it told with no book write.
            upgrade._UNREADABLE_LOGGED.clear()
            upgrade._TOLD.clear()
        module = sys.modules.get("kiro_crew.dashboard.page_summaries")
        if module is None:
            return
        # `_TASKS` holds the runs strongly; each is cancelled, which may meet a loop its
        # test already closed.
        for task in list(module._TASKS):
            try:
                task.cancel()
            except RuntimeError:
                pass
        module._TASKS.clear()
        module._RUNNING.clear()
        module._AGAIN.clear()
        module._MOVED.clear()
        # The send permits the gate reads: one test's waiting prompt is no later test's.
        module._PERMITS.clear()
        module._UNREADABLE_LOGGED.clear()

    clear()
    try:
        yield
    finally:
        clear()
