"""Per-test reset of the process-global crewmate worker and Bot seat registries,
and of the harness bell the Bot cold-start notes ring on.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_crewmate_worker_slots():
    """A test that registers a session key as a crewmate worker must not leak it.

    ``_CREWMATE_WORKER_SLOTS``, ``_CREWMATE_WORKER_MEMBERS``,
    ``_CREWMATE_WORKER_PROMPT_IN_CONTEXT`` and ``_SESSION_BACKEND_PICKS`` are
    process-wide in ``kiro_crew.members_parts.member_sessions``, as are the mark a
    kiro-cli session spawn sets in ``kiro_crew.crewmate_harness`` and the Bot
    worker-spec answers it holds (``_VERDICTS``), and so is the
    thread-born mark in ``kiro_crew.members_parts.worker_conducts`` and the Bot seat
    map in ``kiro_crew.dashboard.state_parts.bot_worker_cap``.
    ``note_crewmate_worker_session`` mutates them directly (not through a
    monkeypatch), so a test that calls ``resolve_session_agent_bindings`` or
    ``note_worker_session`` with a worker execution silently contaminates every
    later test on the same xdist worker that calls ``get_or_create`` on the same
    key: the allocation's crewmate-worker gate fires and raises
    ``CapabilityStartupError("capability_harness_unsupported")`` against a plain
    mock provider that never set ``mate_worker_kit_supported = True``.
    """

    def clear():
        module = sys.modules.get("kiro_crew.members_parts.member_sessions")
        if module is not None:
            module._CREWMATE_WORKER_SLOTS.clear()
            module._CREWMATE_WORKER_MEMBERS.clear()
            module._CREWMATE_WORKER_PROMPT_IN_CONTEXT.clear()
            module._SESSION_BACKEND_PICKS.clear()
        harness = sys.modules.get("kiro_crew.crewmate_harness")
        if harness is not None:
            harness._KIRO_CLI_SESSION_STARTED.clear()
            harness._VERDICTS.clear()
        marks = sys.modules.get("kiro_crew.members_parts.worker_conducts")
        if marks is not None:
            marks._THREAD_BORN_WORKER_SLOTS.clear()
            marks._LOGGED_PLAIN.clear()
        seats = sys.modules.get("kiro_crew.dashboard.state_parts.bot_worker_cap")
        for table in ("_BOT_SESSIONS", "_RECORDS_READ"):
            getattr(seats, table, set()).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_roster_goal_facts():
    """Each test starts with no goal facts announced by the roster refresh.

    ``dashboard.members_roster_goals`` remembers, per slug and member, the facts its
    last ``agents`` push announced, and skips a write that leaves them as they were.
    Tests reuse slugs, so a fact one test announced would hide the next test's push.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.members_roster_goals")
        if module is not None:
            module._announced.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_writing_style_unemptied():
    """Each test starts with no writing-style process state.

    ``member_writing_style_turn._unemptied`` holds, per session key, the conversation a
    rewrite could not empty, and the next rewrite on that key empties it first or
    refuses. ``member_writing_style._WRITING_STYLE_REVISIONS``,
    ``_WRITING_STYLE_CHANGES`` and ``_WRITING_STYLE_OBSERVERS`` hold the per-Bot record
    revisions prompt gates compare, the changes in flight and the rewrites that hold a
    revision. Any of that state leaking across tests changes a later rewrite's answer.
    """

    def clear():
        module = sys.modules.get("kiro_crew.member_writing_style_turn")
        if module is not None:
            module._unemptied.clear()
        style = sys.modules.get("kiro_crew.member_writing_style")
        if style is not None:
            with style._REVISION_LOCK:
                style._WRITING_STYLE_REVISIONS.clear()
                style._WRITING_STYLE_CHANGES.clear()
                style._WRITING_STYLE_OBSERVERS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_bound_harness_bell():
    """Each test starts and ends with no bell bound in ``crewmate_harness_notice``.

    ``schedule`` keeps the dashboard state the gateway hands it at start, and the
    Bot cold start rings on it (``bound_state``). A test that drives the dashboard
    start with a mock state binds that mock for the whole worker, so a later test's
    cold start would ring a bell it never bound.
    """

    def clear():
        module = sys.modules.get("kiro_crew.crewmate_harness_notice")
        if module is not None:
            module._STATE = None

    clear()
    try:
        yield
    finally:
        clear()
