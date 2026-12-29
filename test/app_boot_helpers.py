"""Doubles shared by the ``test_app_boot_*.py`` modules: an app start driven by hand.

The two steps of a start are the callables handed to ``boot_start.begin``. Neither starts
a process or loads app code.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from kiro_crew.apps import boot_start
from kiro_crew.apps.backend_runtime import tracking
from kiro_crew.testing.wait import finished

APP = "notes"


async def nothing(*_a: Any, **_k: Any) -> None:
    return None


def row(name: str = APP, **manifest: Any) -> dict[str, Any]:
    """*name*'s ``list_apps`` row, enabled; by default with a backend on a port of its own."""
    return {
        "name": name,
        "enabled": True,
        "manifest": manifest or {"backend": {"entryPoint": "server.py"}},
    }


def current() -> boot_start.AppStart:
    assert boot_start._current is not None
    return boot_start._current


def start_over(name: str = APP) -> asyncio.Event:
    """What a request, an event or a job parks on until *name*'s start is over."""
    return current()._over[name]


class Start:
    """An armed start whose spawns and hook loads the test lets through by hand.

    ``spawn_may_end`` and ``hooks_may_end`` hold every app; ``held`` names the apps that
    are held on their own instead, each by the event it maps to.
    """

    def __init__(self) -> None:
        self.spawn_may_end = asyncio.Event()
        self.hooks_may_end = asyncio.Event()
        self.held: dict[str, asyncio.Event] = {}
        self.spawns: list[str] = []
        self.loads: list[str] = []
        self.running: dict[str, int] = defaultdict(int)

    async def spawn(self, name: str) -> None:
        self.spawns.append(name)
        await self.held.get(name, self.spawn_may_end).wait()

    async def load(self, name: str) -> None:
        self.loads.append(name)
        await self.held.get(name, self.hooks_may_end).wait()

    def begin(self, *names: str) -> "Start":
        boot_start.arm([row(name) for name in names])
        boot_start.begin(self.spawn, self.load)
        return self

    def let_go(self) -> None:
        """Every app that is asked for starts without a stop from here on."""
        self.spawn_may_end.set()
        self.hooks_may_end.set()

    async def finish(self) -> None:
        """Every app starts, also those nobody asked for."""
        self.let_go()
        await finished(boot_start.start_the_rest(lambda: False), "the start of every app")


def silent_backend(monkeypatch: Any, name: str = APP) -> tracking.AppProcess:
    """*name*'s spawned backend, on record and without a health verdict yet."""
    record = tracking.AppProcess(app_name=name, port=9123)
    monkeypatch.setitem(tracking._processes, name, record)
    return record
