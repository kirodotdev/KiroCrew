"""An app's startup hook is imported off the event loop, and still runs once.

The import can read many files, so ``LifecycleDispatcher._invoke`` does it on a worker
thread. The loop goes on meanwhile, so a second start of the same app can arrive in the
middle of the import.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

import kiro_crew.apps.lifecycle as lifecycle_mod
from kiro_crew.apps.lifecycle import LifecycleDispatcher
from kiro_crew.testing.wait import default_timeout, finished

_APP = "twice-app"
_HOOK = "backend.hooks:on_startup"


@pytest.fixture(autouse=True)
def _own_home_and_no_detached_hook(
    tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    # The registry is module-global and outlives each test's loop.
    lifecycle_mod._DETACHED_HOOK_TASKS.clear()
    yield
    lifecycle_mod._DETACHED_HOOK_TASKS.clear()


@pytest.mark.asyncio
async def test_a_startup_hook_imported_twice_at_once_runs_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[Any] = []
    release = asyncio.Event()

    async def waits(ctx: Any) -> None:
        started.append(ctx)
        await release.wait()

    both = threading.Barrier(2)

    def _import(*_args: Any) -> Any:
        both.wait(60)
        return waits

    dispatcher = LifecycleDispatcher()
    monkeypatch.setattr(dispatcher, "_resolve_hook", _import)
    manifest = {"backend": {"hooks": {"on_startup": _HOOK, "on_shutdown": ""}}, "permissions": {}}
    info = {"name": _APP, "enabled": True, "manifest": manifest}
    ctx = dispatcher._build_context(info, phase="startup")
    starts = [
        asyncio.create_task(dispatcher._invoke(_APP, _HOOK, ctx, phase="startup")) for _ in range(2)
    ]
    done, _running = await asyncio.wait(
        starts, timeout=default_timeout(), return_when=asyncio.FIRST_COMPLETED
    )
    assert [one.result() for one in done] == [False]
    release.set()
    assert sorted(await finished(asyncio.gather(*starts), "both starts")) == [False, True]
    assert len(started) == 1
