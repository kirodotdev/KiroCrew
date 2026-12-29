"""Gateway start screens ``skills.extra_paths`` without holding the loop or the bind.

The screening resolves every configured root, and one on a slow or network mount
blocks until the mount answers. ``_init_services`` runs on the gateway's event loop
before the dashboard binds, so the loader is built in a worker thread without those
roots, and a tracked background task screens and adopts them.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from slack_gateway_helpers import _fake_async_proc, _make_orchestrator

from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import async_wait_until, wait_until

_STUBBED = (
    "HookManager",
    "LessonStore",
    "ContextBuilder",
    "SessionManager",
    "HistoryConsolidator",
    "ChannelHistory",
    "MemoryStore",
    "ConversationLog",
)

_WAIT = 30.0


@contextlib.contextmanager
def _services_stubbed(tmp_path: Path) -> Iterator[MagicMock]:
    with contextlib.ExitStack() as stack:
        loader_cls = stack.enter_context(patch("kiro_crew.slack.gateway.SkillsLoader"))
        for name in _STUBBED:
            stack.enter_context(patch(f"kiro_crew.slack.gateway.{name}"))
        stack.enter_context(patch("kiro_crew.vector_memory.VectorMemoryStore"))
        stack.enter_context(
            patch("kiro_crew.agent.rebuild_agent_config", return_value=tmp_path / "agent.json")
        )
        proc = _fake_async_proc(stdout=b"kiro-cli 1.30.0")
        stack.enter_context(patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)))
        yield loader_cls


def _adoption_task(orch: Any) -> asyncio.Task[None]:
    (task,) = [
        t for t in orch._background_tasks if t.get_coro().__name__ == "_adopt_extra_skill_roots"
    ]
    return task


def test_init_services_builds_the_skills_loader_off_the_loop(tmp_path: Path) -> None:
    orch = _make_orchestrator()
    built_on: list[int] = []

    def _build(**kwargs: object) -> MagicMock:
        built_on.append(threading.get_ident())
        return MagicMock()

    with _services_stubbed(tmp_path) as loader_cls:
        loader_cls.side_effect = _build
        try:
            asyncio.run(orch._init_services())
        finally:
            orch._stop_memory_startup()

    assert built_on and threading.get_ident() not in built_on
    loader_cls.assert_called_once()
    kwargs = loader_cls.call_args.kwargs
    assert kwargs.keys() == {"install_builtins", "config"}
    assert kwargs["install_builtins"] is False
    built_from = kwargs["config"]
    assert built_from.skills == dataclasses.replace(orch._cfg.skills, extra_paths=[])
    for f in dataclasses.fields(built_from):
        if f.name != "skills":
            assert getattr(built_from, f.name) is getattr(orch._cfg, f.name), f.name


def _held_screening(tmp_path: Path) -> tuple[MagicMock, threading.Event, threading.Event]:
    loader = MagicMock()
    loader._configured_extra_paths = []
    started = threading.Event()
    release = threading.Event()

    def _screen(cfg: object) -> list[Path]:
        started.set()
        assert release.wait(_WAIT), "the screening was never released"
        return [tmp_path / "share"]

    loader._screen_extra_paths.side_effect = _screen
    return loader, started, release


def test_init_services_returns_before_the_extra_roots_are_screened(tmp_path: Path) -> None:
    """The dashboard binds after ``_init_services``, so it must not wait on a held mount."""
    orch = _make_orchestrator()
    orch._cfg.skills.extra_paths = [str(tmp_path / "share")]
    loader, started, release = _held_screening(tmp_path)

    async def _start() -> None:
        await orch._init_services()
        adoption = _adoption_task(orch)
        await async_wait_until(started.is_set, describe=lambda: "the screening never started")
        loader._adopt_extra_paths.assert_not_called()
        release.set()
        await asyncio.wait_for(adoption, _WAIT)

    with _services_stubbed(tmp_path) as loader_cls:
        loader_cls.return_value = loader
        try:
            asyncio.run(_start())
        finally:
            release.set()
            orch._stop_memory_startup()

    loader._screen_extra_paths.assert_called_once_with(orch._cfg)
    loader._adopt_extra_paths.assert_called_once_with([tmp_path / "share"])


def test_a_reload_during_the_boot_screening_keeps_its_roots(tmp_path: Path) -> None:
    orch = _make_orchestrator()
    loader, started, release = _held_screening(tmp_path)

    async def _start() -> None:
        await orch._init_services()
        adoption = _adoption_task(orch)
        await async_wait_until(started.is_set, describe=lambda: "the screening never started")
        # What a config reload's adoption leaves behind: a new list of its own.
        loader._configured_extra_paths = []
        release.set()
        await asyncio.wait_for(adoption, _WAIT)

    with _services_stubbed(tmp_path) as loader_cls:
        loader_cls.return_value = loader
        try:
            asyncio.run(_start())
        finally:
            release.set()
            orch._stop_memory_startup()

    loader._adopt_extra_paths.assert_not_called()


_RELOAD = "reload-adoption"


class _SeenLock:
    """An RLock that signals once the reload thread asks for it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reload_waiting = threading.Event()

    def __enter__(self) -> None:
        if threading.current_thread().name == _RELOAD:
            self.reload_waiting.set()
        self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


def test_a_reload_adopting_with_the_boot_adoption_lands_last(tmp_path: Path) -> None:
    """A reload adopting between the boot's check and its adoption is not overwritten."""
    orch = _make_orchestrator()
    boot, reloaded = [tmp_path / "boot"], [tmp_path / "reloaded"]
    loader = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    lock = loader._roots_lock = _SeenLock()
    loader._screen_extra_paths = lambda cfg: boot
    loader.sync_builtins = lambda: []
    reload = threading.Thread(
        target=SkillsLoader._adopt_extra_paths, args=(loader, reloaded), name=_RELOAD
    )
    adopted: list[list[Path]] = []

    def _adopt(roots: list[Path]) -> None:
        reload.start()
        wait_until(lambda: lock.reload_waiting.is_set() or not reload.is_alive())
        SkillsLoader._adopt_extra_paths(loader, roots)
        adopted.append(roots)

    loader._adopt_extra_paths = _adopt

    async def _start() -> None:
        await orch._init_services()
        await async_wait_until(lambda: adopted, describe=lambda: "the boot never adopted")

    with _services_stubbed(tmp_path) as loader_cls:
        loader_cls.return_value = loader
        try:
            asyncio.run(_start())
            wait_until(lambda: not reload.is_alive(), describe=lambda: "the reload never adopted")
        finally:
            orch._stop_memory_startup()
            loader.close()

    assert adopted == [boot]
    assert loader._configured_extra_paths == reloaded
