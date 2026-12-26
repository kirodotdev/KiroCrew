"""Tests that chat event reset fixtures wait on in-flight imports."""

from __future__ import annotations

import importlib._bootstrap as _import_bootstrap
import sys
import threading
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
    release_loader = threading.Event()
    reset_waiting = threading.Event()
    finished = threading.Event()
    reset_error: list[Exception] = []
    module = types.ModuleType(mod_name)

    def loader():
        lock.acquire()
        try:
            sys.modules[mod_name] = module
            started.set()
            assert release_loader.wait(timeout=30)
            for attr, factory in attrs.items():
                setattr(module, attr, factory())
            finished.set()
        finally:
            lock.release()

    def run_reset():
        try:
            _run_reset(fixture_fn)
        except Exception as exc:
            reset_error.append(exc)

    real_acquire = lock.acquire
    reset_thread = threading.Thread(target=run_reset)

    def signaling_acquire(*args, **kwargs):
        if threading.get_ident() == reset_thread.ident:
            reset_waiting.set()
        return real_acquire(*args, **kwargs)

    monkeypatch.setattr(lock, "acquire", signaling_acquire)
    worker = threading.Thread(target=loader)
    worker.start()
    try:
        assert started.wait(timeout=30)
        reset_thread.start()
        assert reset_waiting.wait(timeout=30)
        assert not finished.is_set()
        assert reset_thread.is_alive()
        release_loader.set()
        reset_thread.join(timeout=30)
        assert not reset_thread.is_alive()
        assert not reset_error
        assert finished.is_set()
        for attr in attrs:
            value = getattr(module, attr)
            if isinstance(value, (dict, set)):
                assert not value
            elif attr == "_gateway":
                assert value is None
    finally:
        release_loader.set()
        if reset_thread.ident is not None:
            reset_thread.join(timeout=30)
        worker.join(timeout=30)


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
