"""An upgrade of ``config.json`` is written off the event loop only.

* a load on the loop reads no history and writes nothing: six kinds of upgrade hold in
  memory at once, the two that follow a confirmed write keep the stored value;
* a load in a thread then writes once and keeps the old document;
* a load that could not write, on the loop or beside another writer, has the watcher load
  again on its next tick although no file changed;
* such a load leaves nothing in the read cache, as a load that writes does;
* the gateway's own load runs in a thread, and its failure still stops the start.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from contextlib import contextmanager

import pytest

from kiro_crew import cli_server
from kiro_crew.config import config_history, live, loader, loader_document
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_CREW = {"agents": {"default": {"kiro_agent": "kirocrew"}}, "default_agent": "default"}
_TOUCHED = {"meta": {"lastTouchedVersion": "0.6.3"}}
_LAZY_LOAD_OFF = {**_CREW, "skills": {"lazy_load": False}, **_TOUCHED}

# The stored document, what the setting reads as, and the upgraded value.
_AT_ONCE: dict[str, tuple[dict, Callable[[KiroCrewConfig], object], object]] = {
    "workspaces": (
        {**_CREW, "workspaces": {"default": "workspace"}},
        lambda c: c.workspaces["default"].dir,
        "workspace",
    ),
    "agents": (
        {"workspaces": {"default": {"dir": "workspace"}}},
        lambda c: sorted(c.agents),
        ["default"],
    ),
    "default_agent": (
        {**_CREW, "default_agent": "gone"},
        lambda c: c.default_agent,
        "default",
    ),
    "plain_session_template": (
        {**_CREW, "agents": {"default": {"kiro_agent": "custom-x"}}, **_TOUCHED},
        lambda c: c.agent.default_agent,
        "custom-x",
    ),
    "shared_access": (
        {**_CREW, "slack": {"shared_access": {"enabled": True}}},
        lambda c: c.slack.shared_access.verify_with_slack,
        True,
    ),
    "connections_ui": (
        {**_CREW, "connections_ui": False, **_TOUCHED},
        lambda c: c.connections_ui,
        True,
    ),
}
# The same, with the stored value the loop goes on with.
_AFTER_THE_WRITE: dict[str, tuple[dict, Callable[[KiroCrewConfig], object], object, object]] = {
    "lazy_load": (_LAZY_LOAD_OFF, lambda c: c.skills.lazy_load, False, True),
    "adopted_default": (
        {**_CREW, "agent": {"chat_turn_timeout_secs": 7200}, **_TOUCHED},
        lambda c: c.agent.chat_turn_timeout_secs,
        7200,
        14400,
    ),
}


def _store(document: dict) -> bytes:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(document), encoding="utf-8")
    return config_path().read_bytes()


def _kept() -> list[dict]:
    return [json.loads(c.path.read_text(encoding="utf-8")) for c in config_history.copies()]


@pytest.fixture
def listings(monkeypatch) -> list[threading.Thread]:
    """The thread of each listing of the history folder."""
    seen: list[threading.Thread] = []
    real = config_history.copies

    def copies():
        seen.append(threading.current_thread())
        return real()

    monkeypatch.setattr(config_history, "copies", copies)
    return seen


@pytest.fixture
def writes(monkeypatch) -> list[threading.Thread]:
    """The thread of each upgrade that reached the locked write."""
    from kiro_crew.config import loader

    seen: list[threading.Thread] = []
    real = loader.update_config_locked

    def update(*args, **kwargs):
        seen.append(threading.current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "update_config_locked", update)
    return seen


@contextmanager
def _another_writer():
    """Hold the config lock in a thread of its own, as a save elsewhere does."""
    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with loader_document._config_write_lock(config_path()):
            held.set()
            done.wait(FALLBACK_TIMEOUT_SECS)

    writer = threading.Thread(target=hold)
    writer.start()
    try:
        assert held.wait(FALLBACK_TIMEOUT_SECS)
        yield
    finally:
        done.set()
        writer.join(FALLBACK_TIMEOUT_SECS)


@pytest.fixture
def watch(monkeypatch) -> ConfigWatch:
    """The process watcher, past its first tick: from here it loads only on a change."""
    w = ConfigWatch()
    monkeypatch.setattr(live, "_WATCH", w)
    return w


def _settle(w: ConfigWatch, cfg: KiroCrewConfig) -> None:
    w.prime(cfg, fingerprint=w._current_fingerprint())
    w._env_fingerprint = w._current_env_fingerprint()


@pytest.mark.parametrize("kind", [*_AT_ONCE, *_AFTER_THE_WRITE])
def test_an_upgrade_is_written_by_a_load_in_a_thread_and_not_on_the_loop(
    kind: str, listings: list, writes: list
) -> None:
    if kind in _AT_ONCE:
        document, setting, upgraded = _AT_ONCE[kind]
        on_the_loop = upgraded
    else:
        document, setting, on_the_loop, upgraded = _AFTER_THE_WRITE[kind]
    stored = _store(document)

    async def on_loop() -> tuple[object, object]:
        return setting(KiroCrewConfig.load()), setting(KiroCrewConfig.load())

    assert asyncio.run(on_loop()) == (on_the_loop, on_the_loop)
    assert (listings, writes) == ([], [])
    assert config_path().read_bytes() == stored
    assert not config_history.history_dir().exists()

    async def in_a_thread() -> object:
        return setting(await asyncio.to_thread(KiroCrewConfig.load))

    assert asyncio.run(in_a_thread()) == upgraded
    assert len(writes) == 1
    written = config_path().read_bytes()
    assert written != stored
    assert document in _kept()

    assert asyncio.run(on_loop()) == (upgraded, upgraded)
    assert len(writes) == 1
    assert config_path().read_bytes() == written


def test_a_file_with_no_upgrade_due_reads_the_same_on_and_off_the_loop(
    listings: list, writes: list
) -> None:
    _store(_LAZY_LOAD_OFF)
    KiroCrewConfig.load()
    settled = config_path().read_bytes()
    listings.clear()
    writes.clear()

    async def both() -> tuple[KiroCrewConfig, KiroCrewConfig]:
        return KiroCrewConfig.load(), await asyncio.to_thread(KiroCrewConfig.load)

    loop, thread = asyncio.run(both())
    assert loop.to_dict() == thread.to_dict()
    assert (listings, writes) == ([], [])
    assert config_path().read_bytes() == settled


@pytest.mark.asyncio
async def test_the_watcher_writes_an_upgrade_that_the_start_could_not(watch: ConfigWatch) -> None:
    """The file does not move after the start, so nothing but the request makes it load."""
    stored = _store(_LAZY_LOAD_OFF)
    with _another_writer():
        booted = await asyncio.to_thread(KiroCrewConfig.load)
        assert booted.skills.lazy_load is False
        _settle(watch, booted)
        assert KiroCrewConfig.load().skills.lazy_load is False
        # The watcher meets the same lock: it asks again for the tick after.
        await watch._cycle()
        assert watch.snapshot().skills.lazy_load is False
        assert config_path().read_bytes() == stored

    await watch._cycle()
    assert watch.snapshot().skills.lazy_load is True
    assert config_path().read_bytes() != stored
    assert _LAZY_LOAD_OFF in _kept()


@pytest.mark.asyncio
async def test_a_load_on_the_loop_asks_the_watcher_once_without_waking_it(
    watch: ConfigWatch, monkeypatch
) -> None:
    _store(_LAZY_LOAD_OFF)
    _settle(watch, KiroCrewConfig())
    watch._loop, watch._wake = asyncio.get_running_loop(), asyncio.Event()
    KiroCrewConfig.load()
    await asyncio.sleep(0)  # a wake is a call scheduled on the loop
    assert watch._force is True
    assert not watch._wake.is_set()

    await watch._cycle()
    assert watch.snapshot().skills.lazy_load is True
    await watch._cycle()  # its own write moved the file
    loads: list[None] = []
    real = watch._load_with_doc
    monkeypatch.setattr(watch, "_load_with_doc", lambda: (loads.append(None), real())[1])
    await watch._cycle()
    assert (watch._force, loads) == (False, [])


@pytest.mark.asyncio
async def test_a_second_edit_of_one_length_in_one_clock_tick_is_read(monkeypatch) -> None:
    """An old-format file edited in place twice, with nothing in its file times to tell."""
    monkeypatch.setattr(loader, "_config_fingerprint", lambda: ("one tick",))
    _store({"dashboard": {"warm_task_brief_away_minutes": 60}})
    assert KiroCrewConfig.load().dashboard.warm_task_brief_away_minutes == 60
    _store({"dashboard": {"warm_task_brief_away_minutes": 45}})
    assert KiroCrewConfig.load().dashboard.warm_task_brief_away_minutes == 45


@pytest.fixture
def start(monkeypatch, tmp_path):
    """``_gateway`` up to ``run_gateway``, with the settings that one was given."""
    given: list[KiroCrewConfig] = []

    async def run_gateway(cfg, **_kwargs) -> None:
        given.append(cfg)

    monkeypatch.setattr(cli_server, "run_gateway", run_gateway)
    monkeypatch.setattr(cli_server, "activate_mise", lambda: [])
    monkeypatch.setattr(cli_server, "ensure_dev_dist_symlink", lambda: tmp_path / "dist")
    monkeypatch.setattr(cli_server, "_should_reconcile_launchd_launcher", lambda: False)
    monkeypatch.setattr("kiro_crew.cli._node_ok", lambda **_: True)
    monkeypatch.setattr(
        "kiro_crew.metrics.notice.print_notice_in_background", lambda *_a, **_k: None
    )
    return given


def test_the_gateway_start_writes_an_upgrade_before_it_goes_on(start: list, writes: list) -> None:
    _store(_LAZY_LOAD_OFF)
    asyncio.run(cli_server._gateway())
    assert [cfg.skills.lazy_load for cfg in start] == [True]
    assert len(writes) == 1 and writes[0] is not threading.main_thread()


def test_a_failed_load_stops_the_gateway_start(start: list, monkeypatch) -> None:
    _store(_LAZY_LOAD_OFF)

    def fail() -> KiroCrewConfig:
        raise RecursionError("config too deep")

    monkeypatch.setattr(KiroCrewConfig, "load", fail)
    with pytest.raises(RecursionError, match="config too deep"):
        asyncio.run(cli_server._gateway())
    assert start == []
