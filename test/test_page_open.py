"""A page may open before the start ends once it can sign in and has chats to list."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import boot_tabs, page_open
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import await_until, finished


def _tabs(*kept: str) -> boot_tabs.BootTabs:
    return boot_tabs.BootTabs([*kept], kept, {}, True, frozenset(), {}, kept)


class _Tabs:
    """The boot read, answering only once the test lands it."""

    def __init__(self, monkeypatch: Any) -> None:
        self.asked = asyncio.Event()
        self._landed: asyncio.Future[boot_tabs.BootTabs | None] = (
            asyncio.get_running_loop().create_future()
        )

        async def _of(_state: Any, _timeout: float) -> boot_tabs.BootTabs | None:
            self.asked.set()
            return await self._landed

        monkeypatch.setattr(boot_tabs, "boot_tabs_of", _of)

    def land(self, tabs: boot_tabs.BootTabs | None) -> None:
        self._landed.set_result(tabs)


async def _settled(state: Any) -> None:
    await finished(
        asyncio.gather(*(t for t in state._background_tasks if t.get_name() == "page-open")),
        "the wait for the saved tabs",
    )


@pytest.mark.asyncio
async def test_a_page_opens_once_the_saved_tabs_are_known(tmp_path, monkeypatch) -> None:
    state, tabs, opened = _make_state(tmp_path), _Tabs(monkeypatch), []
    page_open.kick(state, 5476, opened.append)
    await await_until(tabs.asked, what="the wait for the saved tabs")
    assert (page_open.page_can_open(state), opened) == (False, [])

    tabs.land(_tabs("chat-1"))
    await _settled(state)
    assert (page_open.page_can_open(state), opened) == (True, [5476])


@pytest.mark.asyncio
@pytest.mark.parametrize("landed", [_tabs(), None], ids=["no saved tabs", "not known in time"])
async def test_a_page_with_no_chats_waits_for_the_whole_start(
    tmp_path, monkeypatch, landed
) -> None:
    state, tabs, opened = _make_state(tmp_path), _Tabs(monkeypatch), []
    page_open.kick(state, 5476, opened.append)
    tabs.land(landed)
    await _settled(state)
    assert (page_open.page_can_open(state), opened) == (False, [])


@pytest.mark.asyncio
async def test_a_start_nobody_listens_to_still_says_its_page_can_open(
    tmp_path, monkeypatch
) -> None:
    """The desktop app reads it from ``/api/ready``; a gateway it started opens no browser."""
    state, tabs = _make_state(tmp_path), _Tabs(monkeypatch)
    page_open.kick(state, 5476, None)
    tabs.land(_tabs("chat-1"))
    await _settled(state)
    assert page_open.page_can_open(state)


# ── the whole start ──


@contextlib.asynccontextmanager
async def _started(tmp_path: Path, monkeypatch: Any, **kwargs: Any) -> Any:
    import test_dashboard_server_startup_coverage as harness

    runner, state, _spies = await finished(
        harness._start_dashboard(tmp_path, monkeypatch, **kwargs), "the dashboard start"
    )
    try:
        yield runner, state
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


@pytest.mark.asyncio
async def test_the_page_opens_after_the_credential_and_before_the_restore(
    tmp_path, monkeypatch
) -> None:
    """The restore here ends only once the page was opened: a start that opened it after the
    restore never ends. A page opened before the credential is published signs in as nobody."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "open_slots.json").write_text(json.dumps({"keys": ["chat-1"]}), encoding="utf-8")
    opened, order, ports = asyncio.Event(), [], []
    write, restore = srv._write_instance_credentials, srv._restore_dashboard_sessions

    def _write(*args: Any) -> None:
        write(*args)
        order.append("credential")

    async def _restore(state: Any, cfg: Any, **steps: Any) -> None:
        await opened.wait()
        order.append("restore")
        assert not state.ready
        await restore(state, cfg, **steps)

    def _opened(port: int) -> None:
        ports.append(port)
        order.append("page")
        opened.set()

    monkeypatch.setattr(srv, "_write_instance_credentials", _write)
    monkeypatch.setattr(srv, "_restore_dashboard_sessions", _restore)
    async with _started(
        tmp_path,
        monkeypatch,
        on_page_ready=_opened,
        conversation_log=_make_state(tmp_path / "sessions").conversation_log,
    ) as (runner, _state):
        assert ports == [runner.app["served_port"]]
    assert order == ["credential", "page", "restore"]


@pytest.mark.asyncio
async def test_a_new_home_opens_no_page_early(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    opened: list[int] = []
    async with _started(
        tmp_path,
        monkeypatch,
        on_page_ready=opened.append,
        conversation_log=_make_state(tmp_path / "sessions").conversation_log,
    ) as (_runner, state):
        await _settled(state)
        assert (state.ready, opened, page_open.page_can_open(state)) == (True, [], False)
