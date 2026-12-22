"""Per-test resets of process-global ``kiro_crew.kas_workflows`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_kas_workflow_state(_floor_monkeypatch):
    """Start every test with no workflow router and no chat known to have workflows on.

    ``router._ROUTER`` is the gateway's one router: ``get_router()`` makes it on first
    use, and it keeps the runs, asks and runtimes a test drove through it.
    ``_TURN_STARTER`` and ``_HOOKS`` are the observe-turn starter and the bell hooks
    (``install_turn_starter``, ``install_dashboard_hooks``), which hold the dashboard
    state they were made for. Any of them left by one test would answer a later test on
    the same worker with another test's runs, or send its bell notes to another test's
    dashboard. ``chat._ENABLED_CHATS`` names the chats started with workflows on,
    and tests reuse chat keys, so one left behind would redirect a later test's chat;
    ``chat._SWITCHABLE_CHATS`` and ``chat._UNSETTLED_CHATS`` name the chats the switch
    is sent to, so one left behind would send a later test's chat a set it did not
    expect, and ``chat._FLOOR_WARNED`` holds the engines already warned about.
    ``chat._DASHBOARD_WIRING`` is a gateway start's hooks install, a task of one test's
    loop that a later test's session start would wait for.
    ``router_answers._RUNTIME_SERIALS`` holds each live runtime's claim serial; the two
    counters beside it are left alone, because they only grow and so never hand a later
    test a value an earlier one used. ``workflow_sink._WAITING`` holds the Kiro Agent
    runtimes that wait for a router, which a later test's router would take in. Each
    module is only reset when it is loaded, so the floor imports nothing.
    """
    router = sys.modules.get("kiro_crew.kas_workflows.router")
    if router is not None:
        for name in ("_ROUTER", "_TURN_STARTER", "_HOOKS"):
            _floor_monkeypatch.setattr(router, name, None)
    chat = sys.modules.get("kiro_crew.kas_workflows.chat")
    if chat is not None:
        _floor_monkeypatch.setattr(chat, "_ENABLED_CHATS", {})
        # ``raising=False``: a tree without the wiring (prove.py) has no such global.
        _floor_monkeypatch.setattr(chat, "_DASHBOARD_WIRING", None, raising=False)
        # ``raising=False``: a tree without the workflows switch has none of these.
        _floor_monkeypatch.setattr(chat, "_SWITCHABLE_CHATS", {}, raising=False)
        _floor_monkeypatch.setattr(chat, "_UNSETTLED_CHATS", {}, raising=False)
        if hasattr(chat, "_FLOOR_WARNED"):
            _floor_monkeypatch.setattr(chat, "_FLOOR_WARNED", type(chat._FLOOR_WARNED)())
    answers = sys.modules.get("kiro_crew.kas_workflows.router_answers")
    if answers is not None:
        _floor_monkeypatch.setattr(answers, "_RUNTIME_SERIALS", type(answers._RUNTIME_SERIALS)())
    sink = sys.modules.get("kiro_crew.acp.workflow_sink")
    if sink is not None:
        _floor_monkeypatch.setattr(sink, "_WAITING", type(sink._WAITING)())
