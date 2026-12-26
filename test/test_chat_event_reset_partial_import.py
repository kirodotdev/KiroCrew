"""Regression tests for chat event reset fixtures waiting on in-flight imports (#59898)."""

from __future__ import annotations

import importlib._bootstrap as _import_bootstrap
import sys
import threading
import time
import types

import conftest_resets_dashboard as crd
import pytest


def _run_reset(fixture_fn):
    gen = fixture_fn()
    next(gen)
    try:
        next(gen)
    except StopIteration:
        pass


@pytest.mark.parametrize(
    ("fixture_fn", "mod_name", "attrs"),
    [
        (
            crd._forget_chat_event_streams,
            "kiro_crew.dashboard.crew_api_chat_events",
            {
                "_CHATS": lambda: {"k": "v"},
                "_TURNS": lambda: {"t": 1},
                "_SEEN": lambda: {"s"},
                "_TURN_CHATS": lambda: {"t": "k"},
            },
        ),
        (
            crd._forget_chat_event_streams,
            "kiro_crew.dashboard.crew_api_chat_event_records",
            {
                "_gateway_lock": threading.Lock,
                "_gateway": lambda: object(),
            },
        ),
        (
            crd._forget_chat_turn_event_writes,
            "kiro_crew.dashboard.crew_api_chat_turn_events",
            {
                "_PENDING_WRITES": set,
                "_OPEN_TASKS": set,
                "_NEWEST": dict,
                "_DETACHED_ENDS": set,
                "_GRANTS_MISSED": set,
            },
        ),
        (
            crd._forget_chat_list_event_books,
            "kiro_crew.dashboard.crew_api_chat_list_events",
            {
                "_BOOKS": dict,
                "_WAITING": dict,
                "_SERVED": dict,
                "_SOON": dict,
                "_STARTED": dict,
            },
        ),
        (
            crd._forget_chat_list_event_books,
            "kiro_crew.dashboard.crew_api_chat_stream",
            {
                "_BOOKS": dict,
            },
        ),
    ],
)
def test_chat_event_reset_waits_for_in_flight_import(monkeypatch, fixture_fn, mod_name, attrs):
    """A reset seeing a module still being loaded on another thread waits instead of failing."""
    monkeypatch.delitem(sys.modules, mod_name, raising=False)
    lock = _import_bootstrap._get_module_lock(mod_name)
    started = threading.Event()
    finished = threading.Event()
    module = types.ModuleType(mod_name)

    def loader():
        lock.acquire()
        try:
            sys.modules[mod_name] = module
            started.set()
            time.sleep(0.15)
            for attr, factory in attrs.items():
                setattr(module, attr, factory())
            finished.set()
        finally:
            lock.release()

    worker = threading.Thread(target=loader)
    worker.start()
    try:
        assert started.wait(timeout=5)
        _run_reset(fixture_fn)
        assert finished.is_set()
        for attr in attrs:
            value = getattr(module, attr)
            if isinstance(value, (dict, set)):
                assert not value
            elif attr == "_gateway":
                assert value is None
    finally:
        worker.join(timeout=5)


def test_chat_event_reset_does_not_import_unloaded_modules(monkeypatch):
    """Resets leave unloaded chat event modules out of ``sys.modules``."""
    names = (
        "kiro_crew.dashboard.crew_api_chat_events",
        "kiro_crew.dashboard.crew_api_chat_event_records",
        "kiro_crew.dashboard.crew_api_chat_turn_events",
        "kiro_crew.dashboard.crew_api_chat_list_events",
        "kiro_crew.dashboard.crew_api_chat_stream",
    )
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)

    _run_reset(crd._forget_chat_event_streams)
    _run_reset(crd._forget_chat_turn_event_writes)
    _run_reset(crd._forget_chat_list_event_books)

    for name in names:
        assert name not in sys.modules
