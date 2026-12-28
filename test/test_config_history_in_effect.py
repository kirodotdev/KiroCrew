"""``config.json`` versions: only what was in effect is one, and for how long.

* the version the gateway starts with is kept, even when an outside edit lands at once;
* it goes before the versions that took its place while the gateway was starting;
* an edit held for review that never took effect is set aside, not listed;
* how long a version was in effect is kept to the microsecond;
* a file nested too deep to read is a damaged file, for the restore and every other reader.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest
from test_config_history import sealed  # noqa: F401 - a fixture
from test_config_history import _aside, _doc, _kept, _on_disk, _restore, _save, _write_outside

from kiro_crew.config import config_history, config_history_writes
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.wait import async_wait_until

TOO_DEEP = b'{"a":' + b"[" * 200_000 + b"]" * 200_000 + b"}"


def _notes() -> list[object]:
    return [document["note"] for document in _kept()]


def _decide(apply: bool) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    _config_writer(lp.LEAF_CONFIG, apply, lp.disk_signature(config_path().read_bytes()))()


# ── the version the gateway starts with ──


@pytest.mark.parametrize("given", [True, False], ids=["given", "read by the watcher"])
@pytest.mark.asyncio
async def test_the_version_at_start_is_kept_before_an_outside_edit(monkeypatch, given) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _write_outside(_doc(note="at start"))
    initial = KiroCrewConfig.load() if given else None
    if given:
        _write_outside(_doc(note="edit"))
    kept = asyncio.Event()
    loop = asyncio.get_running_loop()
    real = config_history_writes.keep_loaded_config

    def keep(content, since=None, **kwargs) -> None:
        real(content, since, **kwargs)
        if b"at start" in content:
            loop.call_soon_threadsafe(kept.set)

    monkeypatch.setattr(config_history_writes, "keep_loaded_config", keep)
    watch = ConfigWatch(poll_interval_secs=3600)
    await watch.start(initial)
    try:
        await asyncio.wait_for(kept.wait(), 30)
        assert _notes() == ["at start"]
        if not given:
            _write_outside(_doc(note="edit"))
        await watch.refresh_now()
        assert _notes() == ["edit", "at start"]
    finally:
        await watch.stop()


@pytest.mark.asyncio
async def test_keeping_the_version_at_start_holds_up_nothing(monkeypatch) -> None:
    release, loop_thread, threads = threading.Event(), threading.get_ident(), []

    def slow(_content, _since=None, **_kwargs) -> None:
        threads.append(threading.get_ident())
        assert release.wait(30)

    monkeypatch.setattr(config_history_writes, "keep_loaded_config", slow)
    _save(_doc())
    watch = ConfigWatch(poll_interval_secs=3600)
    try:
        await asyncio.wait_for(watch.start(KiroCrewConfig.load()), 30)
        assert watch.started and not release.is_set()
    finally:
        release.set()
        await watch.stop()
    assert loop_thread not in threads


def _write_at(note: str, moment: float, **more: object) -> None:
    _write_outside(_doc(note=note, **more))
    os.utime(config_path(), (moment, moment))


def _save_settled(note: str) -> None:
    """A save that leaves a later load nothing to fill in, so it writes no version of its own."""
    _save(_doc(note=note, default_agent="kirocrew"))


async def _start_late(monkeypatch, loaded: KiroCrewConfig, *, cycle_first: bool = False) -> None:
    """Start a watcher on *loaded* and wait until its boot copy, then one cycle, are done."""
    kept, cycled = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    real = config_history_writes.keep_loaded_config
    boot = [True]

    def keep(content, since=None, **kwargs) -> None:
        if not boot or content != loaded._base_bytes:
            return real(content, since, **kwargs)
        boot.clear()
        if cycle_first:
            assert cycled.wait(30)
        real(content, since, **kwargs)
        loop.call_soon_threadsafe(kept.set)

    monkeypatch.setattr(config_history_writes, "keep_loaded_config", keep)
    watch = ConfigWatch(poll_interval_secs=3600)
    await watch.start(loaded)
    try:
        if cycle_first:
            await async_wait_until(lambda: not boot)
            await watch.refresh_now()
            cycled.set()
        await asyncio.wait_for(kept.wait(), 30)
        await watch.refresh_now()
    finally:
        cycled.set()
        await watch.stop()


@pytest.mark.asyncio
async def test_a_late_boot_copy_goes_before_what_took_its_place(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    now = datetime.now(timezone.utc).timestamp()
    _write_at("A", now - 7200)
    loaded = KiroCrewConfig.load()
    _write_at("B", now - 60)
    _save_settled("C")
    before = config_history.copies()
    await _start_late(monkeypatch, loaded)
    assert _notes() == ["C", "B", "A"]
    after = config_history.copies()
    assert after[:2] == before
    assert after[0].lasted is None
    assert abs(after[2].lasted - timedelta(seconds=7140)) < timedelta(milliseconds=1)
    _save_settled("D")
    assert _notes() == ["D", "C", "B", "A"]


@pytest.mark.asyncio
async def test_a_cycle_that_overtakes_the_boot_copy_keeps_the_order(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    now = datetime.now(timezone.utc).timestamp()
    _write_at("A", now - 7200)
    loaded = KiroCrewConfig.load()
    _write_at("B", now - 60)
    await _start_late(monkeypatch, loaded, cycle_first=True)
    assert _notes() == ["B", "A"]


@pytest.mark.parametrize("later_by", [0, -3600], ids=["same time", "clock set back"])
@pytest.mark.asyncio
async def test_a_late_boot_copy_is_kept_whatever_the_times_say(monkeypatch, later_by) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    moment = datetime.now(timezone.utc).timestamp() - 7200
    _write_at("A", moment)
    loaded = KiroCrewConfig.load()
    # Another length: at the same time, only that says the file has changed.
    _write_at("B", moment + later_by, longer="yes")
    config_history_writes.keep_loaded_config(config_path().read_bytes())
    await _start_late(monkeypatch, loaded)
    # With the clock set back "B" is listed once more, as the newest: one too many, none lost.
    assert _notes() == (["B", "A"] if later_by == 0 else ["B", "A", "B"])


@pytest.mark.asyncio
async def test_a_late_boot_copy_before_two_writes_of_the_same_content(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    now = datetime.now(timezone.utc).timestamp()
    _write_at("A", now - 7200)
    loaded = KiroCrewConfig.load()
    _write_at("B", now - 60)
    _save_settled("B")
    await _start_late(monkeypatch, loaded)
    assert _notes() == ["B", "A"]


def test_a_late_copy_with_a_time_before_every_other_is_kept() -> None:
    start = datetime.now(timezone.utc) - timedelta(days=2)
    for n in range(40):
        moment = (start + timedelta(minutes=n)).timestamp()
        config_history.keep(json.dumps(_doc(note=n)).encode(), moment)
    config_history.keep(json.dumps(_doc(note="A")).encode(), 1.0, unless_held=True)
    assert _notes()[-1] == "A"


# ── an edit that never took effect ──


@pytest.mark.parametrize("decision", ["discard", "restore"])
def test_an_edit_that_never_took_effect_is_no_version(monkeypatch, caplog, decision) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="A"))
    _save(_doc(note="B"))
    before = config_history.copies()
    _write_outside(_doc(note="held"))
    edit = config_path().read_bytes()
    if decision == "discard":
        _decide(False)
        assert config_history.copies() == before
    else:
        _restore(config_history.digest(_doc(note="A")))
        assert _notes() == ["A", "B", "A"]
    [aside] = _aside()
    assert aside.read_bytes() == edit
    assert f"set aside in {aside}. To use it, run `kirocrew config edit`" in caplog.text


def test_an_applied_edit_is_a_version_and_is_not_set_aside(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="A"))
    _write_outside(_doc(note="edit"))
    _decide(True)
    assert _notes() == ["edit", "A"]
    assert _aside() == []


def test_an_edit_that_lands_during_a_save_is_set_aside(monkeypatch) -> None:
    """The save has already found nothing pending: only this keeps what the editor wrote."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="A"))
    real = lp.refuse_save_if_pending

    def then_edited(leaf) -> None:
        real(leaf)
        _write_outside(_doc(note="edit"))

    monkeypatch.setattr(lp, "refuse_save_if_pending", then_edited)
    _save(_doc(note="B"))
    assert _on_disk()["note"] == "B"
    assert _notes() == ["B", "A"]
    [aside] = _aside()
    assert json.loads(aside.read_bytes())["note"] == "edit"


def test_only_the_newest_set_aside_files_stay_and_nothing_else_goes(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="A"))
    folder = config_history.history_dir()
    # Later than any clock here: the file set aside now must stay all the same.
    own = [folder / f"set-aside-20990101T0000{n:02}000000Z-abcd-config.json" for n in range(25)]
    for path in own:
        path.write_text("{}", encoding="utf-8")
    others = [
        folder / "set-aside-notes-config.json",
        folder / "set-aside-20000101T000000000000Z-abcd-mine.json",
        folder / "set-aside-20000101T000000000000Z-abcd-config.json",
    ]
    others[0].write_text("mine", encoding="utf-8")
    others[1].write_text("mine", encoding="utf-8")
    others[2].mkdir()
    if IS_POSIX:
        (tmp_path / "target").write_text("mine", encoding="utf-8")
        others.append(folder / "set-aside-20000101T000000000001Z-abcd-config.json")
        others[-1].symlink_to(tmp_path / "target")
    versions = [copy.path for copy in config_history.copies()]
    _write_outside(_doc(note="held"))
    edit = config_path().read_bytes()
    _decide(False)
    assert [path for path in own if path.exists()] == own[-19:]
    assert edit in [path.read_bytes() for path in _aside() if path.is_file()]
    assert all(os.path.lexists(path) for path in [*others, *versions])


# ── how long ──


def test_a_version_in_effect_for_less_than_a_second_outlasts_a_faster_burst() -> None:
    start = datetime.now(timezone.utc) - timedelta(days=3)

    def keep_at(moment: datetime, note: object) -> None:
        config_history.keep(json.dumps(_doc(note=note)).encode(), moment.timestamp())
        newest = config_history.copies()[0].path
        os.utime(newest, (moment.timestamp(), moment.timestamp()))

    keep_at(start, "good")
    for n in range(40):
        keep_at(start + timedelta(milliseconds=900 + 40 * n), n)
    config_history.prune()
    assert len(_notes()) < 40
    assert "good" in _notes()
    good = next(
        copy for copy in config_history.copies() if config_history.read(copy)["note"] == "good"
    )
    assert abs(good.lasted - timedelta(milliseconds=900)) < timedelta(milliseconds=1)


@pytest.mark.parametrize("ahead", [timedelta(hours=1), timedelta(days=1)], ids=str)
@pytest.mark.parametrize("good_at", ["before", "after"])
def test_a_burst_after_the_clock_was_set_back_loses_no_good_version(
    monkeypatch, ahead, good_at
) -> None:
    """*good_at*: whether the good version was saved before the clock was put right, or after."""
    true_time = datetime.now(timezone.utc) - timedelta(days=3)
    clock = [true_time + ahead]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(config_history, "datetime", Clock)

    def keep(note: object) -> None:
        config_history.keep(json.dumps(_doc(note=note)).encode())
        newest = config_history.copies()[0].path
        os.utime(newest, (clock[0].timestamp(), clock[0].timestamp()))

    keep("good" if good_at == "before" else "first")
    clock[0] = true_time + timedelta(minutes=1)
    if good_at == "after":
        keep("good")
    clock[0] += timedelta(minutes=49)
    for n in range(40):
        keep(n)
        clock[0] += timedelta(seconds=2)
    clock[0] += timedelta(days=3)
    config_history.prune()
    assert len(_notes()) < 40
    assert "good" in _notes()
    assert _notes()[:3] == [39, 38, 37]


# ── a file nested too deep to read ──


def test_a_restore_works_over_a_file_nested_too_deep(sealed) -> None:  # noqa: F811
    _save(_doc(note="good"))
    [good] = config_history.copies()
    config_path().write_bytes(TOO_DEEP)
    _restore(good.digest)
    assert _on_disk()["note"] == "good"
    assert [path.read_bytes() for path in _aside()] == [TOO_DEEP]


def test_the_restart_hint_reads_a_file_nested_deeper_than_python_recurses() -> None:
    from kiro_crew import cli_config

    nested: dict = {"b": 1, "c": {}}
    for _ in range(5000):
        nested = {"a": nested}
    paths = cli_config._written_leaf_paths("x.y", nested)
    assert [path[-1] for path in paths] == ["b", "c"]
    assert paths[0][:3] == ("x", "y", "a") and len(paths[0]) == 5003


def test_every_reader_takes_a_file_nested_too_deep_as_damaged(monkeypatch, capsys) -> None:
    from kiro_crew import cli_config
    from kiro_crew.config import (
        loader_document,
        loader_locations,
        loader_writeback,
        migration,
        plaintext_credentials,
        superseded_defaults,
    )
    from kiro_crew.config.loader import ConfigReadError, config_local_path

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc())
    for path in (config_path(), config_local_path()):
        path.write_bytes(TOO_DEEP)
    with pytest.raises(ConfigReadError):
        loader_document.read_config_for_update()
    assert loader_document._raw_config() == {}
    assert loader_document._raw_agent_section(config_path()) is None
    assert loader_document._raw_stt_provider(config_path()) is None
    assert loader_document._prior_document(config_path()) is None
    assert loader_locations.overlay_entry("agent", "x") == (False, None)
    assert loader_writeback._overlay_kiro_agent() is None
    assert migration.base_shared_access_verify_due(config_path()) is False
    assert superseded_defaults._overlay_stt_provider() is superseded_defaults._ABSENT
    plaintext_credentials.warn_plaintext_credentials()
    issues: list[str] = []
    superseded_defaults.render_doctor_section(issues)
    assert issues == ["stored defaults unreadable"]
    assert cli_config._read_base() == {} and cli_config._read_overlay() == {}
    capsys.readouterr()
