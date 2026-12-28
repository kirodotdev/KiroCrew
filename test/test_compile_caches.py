"""The background builds of compiled code end with the gateway, off its event loop.

Ending a build waits: for a spawn in progress, and on Windows for ``taskkill`` and for the
child's process tree to be gone, seconds in which the loop would run none of the other
stops of an exit or a restart, nor the limit each of them has.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from kiro_crew import agent, boot_image_refresh, compile_caches, opt2_pycache, pre_exec_stops
from kiro_crew.testing.wait import default_timeout, finished


@pytest.mark.asyncio
async def test_a_stop_ends_both_builds_in_a_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: dict[str, int] = {}
    for name, owner in (("opt2", opt2_pycache), ("image", boot_image_refresh)):
        monkeypatch.setattr(
            owner._compile,
            "stop",
            lambda name=name: stopped.setdefault(name, threading.get_ident()),
        )
    # Both builds still run: one that is over takes its stop back.
    over, image_over = threading.Event(), asyncio.Event()
    monkeypatch.setattr(agent, "refresh_opt2_pycache", lambda: over.wait(default_timeout()))
    monkeypatch.setattr(boot_image_refresh, "refresh_after_start", image_over.wait)
    monkeypatch.setattr(pre_exec_stops, "_stops", {})

    background: set[asyncio.Task[Any]] = set()
    compile_caches.start(background)
    await pre_exec_stops.run_pre_exec_stops()
    over.set()
    image_over.set()
    await finished(asyncio.gather(*background), "both builds")

    assert sorted(stopped) == ["image", "opt2"]
    assert threading.get_ident() not in stopped.values()
