"""Earlier versions of ``config.json``: what is kept, what a failure costs, the restore.

* every save keeps the version it replaces and the one it wrote; the gateway keeps what
  another program wrote when it loads it;
* how many stay is in ``test_config_history_retention.py``;
* a copy that cannot be kept lets an ordinary save land and says so once; a write that needs
  it sets the file aside instead, and a restore always has a way;
* copies are owner-only, hidden from sandboxes and file tools, and never printed;
* ``kirocrew config restore`` puts a version back, past the Bot-loss refusal, and can
  itself be undone.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import itertools
import json
import math
import os
import shutil
import stat
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import sandbox_leaves, sandbox_precreate, security
from kiro_crew.cli_config import _config_cmd
from kiro_crew.config import config_history, config_history_writes
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import ConfigWriteRefused, config_path, update_config_locked
from kiro_crew.notifications import config_history_note
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.platform_compat import IS_POSIX
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until

SECRET = "sk-not-a-real-key-0123456789"


@pytest.fixture(params=[False, True], ids=["unsealed", "sealed"])
def sealed(request, monkeypatch) -> bool:
    """Both ways a file can take effect: at once, or only as its endorsed copy."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: request.param)
    return request.param


def _doc(bots: int = 3, **extra: object) -> dict:
    rows = {f"bot-{n}": {"member_id": f"id-{n}", "backend": "kiro"} for n in range(bots)}
    return {"agents": {"kirocrew": {}, **rows}, **extra}


def _save(document: dict, **kwargs) -> None:
    update_config_locked(config_path(), mutate=lambda _current: document, **kwargs)


_WRITES = itertools.count(1)


def _write_outside(document: dict, *, windows: bool = False) -> None:
    """Another program's write, of a file this release has touched: no upgrade is due."""
    from kiro_crew.config.loader import stamp_config_meta

    config_path().parent.mkdir(parents=True, exist_ok=True)
    settled = stamp_config_meta({**document, "default_agent": "kirocrew"})
    text = json.dumps(settled, indent=2)
    # Never the size of the write before: on a coarse clock the loader's cache would take
    # two writes of one size for the same file.
    padding = " " * next(_WRITES)
    encoding, newline = ("utf-8-sig", "\r\n") if windows else ("utf-8", "\n")
    config_path().write_bytes((text + padding).replace("\n", newline).encode(encoding))


def _gateway_load() -> None:
    """What the config watcher does with each change of the files."""
    from kiro_crew.config.live import ConfigWatch

    ConfigWatch._load_with_doc()


def _on_disk() -> dict:
    document = json.loads(config_path().read_bytes())
    document.pop("meta", None)
    return document


def _written_after_the_newest() -> None:
    """Say so in the file's time, which the kernel takes from a coarser clock than Python's.

    Returns once the clock the history reads is past that time: on Windows it can stand still
    for 16 ms, and a version from the future counts as one from now.
    """
    moment = config_history.copies()[0].since.timestamp() + 0.001
    os.utime(config_path(), (moment, moment))
    wait_until(lambda: config_history.datetime.now(timezone.utc).timestamp() > moment)


class _CoarseClock(datetime):
    """A clock that stands still for 16 ms at a time, as on Windows."""

    @classmethod
    def now(cls, tz=None):
        tick = 0.016
        return cls.fromtimestamp(time.time() // tick * tick, tz)


def _kept() -> list[dict]:
    documents = [json.loads(copy.path.read_bytes()) for copy in config_history.copies()]
    for document in documents:
        document.pop("meta", None)
    return documents


def _restore(wanted: str | None = None, **flags) -> None:
    _config_cmd(argparse.Namespace(config_action="restore", id=wanted, **flags))


def _break_history(monkeypatch) -> None:
    def no_space(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config_history, "atomic_write", no_space)


# ── what is kept ──


def test_a_save_keeps_the_version_it_replaces_and_its_own(sealed) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    _save(_doc(note=3))
    assert [document["note"] for document in _kept()] == [3, 2, 1]


def test_a_file_older_than_the_history_is_kept_when_first_replaced(sealed) -> None:
    content = json.dumps(_doc(note="old")).encode()
    config_path().parent.mkdir(parents=True, exist_ok=True)
    if sealed:
        lp.record(lp.LEAF_CONFIG, content, strict=True)
    config_path().write_bytes(content)
    os.utime(config_path(), (1_700_000_000, 1_700_000_000))
    if sealed:
        os.utime(lp._endorsed_path(lp.LEAF_CONFIG), (1_700_000_000, 1_700_000_000))
    _save(_doc(note="new"))
    newest, oldest = config_history.copies()
    assert json.loads(oldest.path.read_bytes())["note"] == "old"
    assert oldest.since == datetime.fromtimestamp(1_700_000_000, timezone.utc)
    assert newest.since > oldest.since


def test_a_save_that_changes_nothing_adds_no_copy() -> None:
    _save(_doc())
    _save(_doc())
    assert len(config_history.copies()) == 1


def test_the_gateway_keeps_what_another_program_wrote(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="saved"))
    _write_outside(_doc(note="outside 1"))
    _gateway_load()
    _gateway_load()
    _write_outside(_doc(bots=0, note="outside 2"))
    _gateway_load()
    assert [d["note"] for d in _kept()] == ["outside 2", "outside 1", "saved"]


def test_the_config_watcher_keeps_the_version_it_loads(monkeypatch) -> None:
    from kiro_crew.config.live import ConfigWatch

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(_doc(note="outside")), encoding="utf-8")
    ConfigWatch._load_with_doc()
    assert "outside" in [d.get("note") for d in _kept()]


def test_a_pending_edit_is_not_kept_as_a_version_in_effect(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="in effect"))
    config_path().write_text(json.dumps(_doc(note="pending")), encoding="utf-8")
    _gateway_load()
    assert [d["note"] for d in _kept()] == ["in effect"]


def test_a_file_that_does_not_parse_is_no_version() -> None:
    config_history.keep(b"{broken")
    config_history.keep(b"[1]")
    assert config_history.copies() == []


def _keep_at(moment: datetime, note: object) -> None:
    """Keep a version as if it were *moment* now: its copy is that old too."""
    content = json.dumps({"note": note}).encode()
    config_history.keep(content, moment.timestamp())
    config_history.prune()
    version = config_history.digest({"note": note})
    [path] = [copy.path for copy in config_history.copies()[:1] if copy.digest == version]
    os.utime(path, (moment.timestamp(), moment.timestamp()))


# ── a copy that cannot be kept ──


def test_an_ordinary_save_lands_and_the_failure_is_said(sealed, monkeypatch, caplog) -> None:
    _save(_doc(note=1, token=SECRET))
    _break_history(monkeypatch)
    _save(_doc(note=2, token=SECRET))
    assert _on_disk()["note"] == 2
    assert config_history.failure() == "No space left on device"
    assert caplog.text.count("could not keep a copy of config.json") == 1
    assert SECRET not in caplog.text


def _aside() -> list[Path]:
    """Every file set aside, in the history folder or beside ``config.json``."""
    home = config_path().parent
    return [*home.glob("config-history/set-aside-*"), *home.glob("config.json.set-aside-*")]


def _nobody_reads(monkeypatch, path: Path) -> None:
    """*path* gets mode 000, refused by hand as well: a test run as root reads any mode."""
    real = lp._read_regular
    path.chmod(0)
    inode = path.stat().st_ino

    def refused(name):
        if name.exists() and (name.stat().st_ino, name.stat().st_mode & 0o777) == (inode, 0):
            raise PermissionError(13, "Permission denied", str(name))
        return real(name)

    monkeypatch.setattr(lp, "_read_regular", refused)


def _no_place(monkeypatch) -> None:
    def refused(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(config_history, "set_aside", refused)


def test_a_write_that_may_drop_every_bot_sets_the_file_aside(sealed, monkeypatch, caplog) -> None:
    _save(_doc())
    before = config_path().read_bytes()
    config_history.copies()[0].path.unlink()
    _break_history(monkeypatch)
    _save(_doc(bots=0), allow_bot_loss=True)
    assert _on_disk() == _doc(bots=0)
    [aside] = _aside()
    assert aside.read_bytes() == before
    assert str(aside) in caplog.text
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_with_no_place_for_the_old_file_nothing_is_written(sealed, monkeypatch) -> None:
    _save(_doc())
    before = config_path().read_bytes()
    config_history.copies()[0].path.unlink()
    _break_history(monkeypatch)
    _no_place(monkeypatch)
    with pytest.raises(ConfigWriteRefused, match="nothing was changed"):
        _save(_doc(bots=0), allow_bot_loss=True)
    assert config_path().read_bytes() == before
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


@pytest.mark.parametrize("apply", [True, False])
def test_deciding_a_held_edit_works_while_no_copy_can_be_kept(monkeypatch, apply) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="in effect"))
    config_path().write_text(json.dumps(_doc(bots=0)), encoding="utf-8")
    edit = config_path().read_bytes()
    config_history.copies()[0].path.unlink()
    _break_history(monkeypatch)
    _config_writer(lp.LEAF_CONFIG, apply, lp.disk_signature(edit))()
    assert _on_disk() == (_doc(bots=0) if apply else _doc(note="in effect"))
    # Applied, the edit is the live file; discarded, it is only in the folder.
    assert (edit in [path.read_bytes() for path in _aside()]) is not apply
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_discarding_an_edit_that_does_not_parse_keeps_its_bytes(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc())
    config_path().write_bytes(b"{broken")
    _config_writer(lp.LEAF_CONFIG, False, lp.disk_signature(b"{broken"))()
    assert _on_disk() == _doc()
    assert [path.read_bytes() for path in _aside()] == [b"{broken"]


def test_a_current_version_that_cannot_be_read_is_not_taken_as_kept(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc())

    def busy(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(lp, "read_regular_with_retry", busy)
    _no_place(monkeypatch)
    with pytest.raises(ConfigWriteRefused, match="Permission denied"):
        config_history_writes.keep_replaced(b"{}", aside_too=True, required=True)


def _never_get_the_lock(monkeypatch) -> None:
    @contextmanager
    def taken(_path):
        yield False

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    monkeypatch.setattr(
        config_history_writes, "_KEEP_LOCK_WAIT_SECS", 0
    )  # flake-ok: no wait at all, not a margin
    monkeypatch.setattr("kiro_crew.config.loader_document.try_config_write_lock", taken)


def test_an_outside_write_is_kept_while_something_else_holds_the_lock(monkeypatch) -> None:
    _never_get_the_lock(monkeypatch)
    _write_outside(_doc(note="outside"))
    _gateway_load()
    assert [d["note"] for d in _kept()] == ["outside"]


@pytest.mark.asyncio
async def test_waiting_for_the_lock_leaves_the_event_loop_free(monkeypatch) -> None:
    """The watcher's reload waits in its worker thread; the loop answers meanwhile."""
    from kiro_crew.config.live import ConfigWatch

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="saved"))
    watch = ConfigWatch(poll_interval_secs=math.inf)
    booted, tried, released = threading.Event(), threading.Event(), threading.Event()
    waiters = set()
    real = config_history_writes.keep_loaded_config

    def keep(content, since=None, *, at_start=False) -> None:
        real(content, since, at_start=at_start)
        if at_start:
            booted.set()

    @contextmanager
    def held_elsewhere(_path):
        waiters.add(threading.current_thread())
        tried.set()
        yield released.is_set()

    monkeypatch.setattr(config_history_writes, "keep_loaded_config", keep)
    await watch.start()
    try:
        # The copy at start takes the lock too: only the reload may be the one that waits.
        await async_wait_until(booted.is_set)
        monkeypatch.setattr(
            "kiro_crew.config.loader_document.try_config_write_lock", held_elsewhere
        )
        never = math.inf
        monkeypatch.setattr(
            config_history_writes, "_KEEP_LOCK_WAIT_SECS", never
        )  # flake-ok: the test ends the wait
        config_path().write_text(json.dumps(_doc(note="outside")), encoding="utf-8")
        reload = asyncio.create_task(watch.refresh_now())
        await async_wait_until(tried.is_set)
        # The loop runs this line while the reload is still waiting for the lock.
        assert not reload.done()
        released.set()
        await async_wait_until(reload.done)
        await reload
    finally:
        released.set()
        await watch.stop()
    assert threading.main_thread() not in waiters
    assert _kept()[0]["note"] == "outside"


def test_a_half_written_file_is_no_version_and_pushes_none_out(monkeypatch) -> None:
    """Read without the lock, while another program is part way through writing it."""
    start = datetime.now(timezone.utc) - timedelta(days=2)
    for n in range(12):
        _keep_at(start + timedelta(hours=n), n)
    before = config_history.copies()
    _never_get_the_lock(monkeypatch)
    whole = json.dumps(_doc(note="finished")).encode()
    config_path().parent.mkdir(parents=True, exist_ok=True)
    for size in range(len(whole)):
        config_path().write_bytes(whole[:size])
        _gateway_load()
    assert config_history.copies() == before
    config_path().write_bytes(whole)
    _gateway_load()
    assert _kept()[0]["note"] == "finished"


def test_the_watcher_survives_a_lock_it_cannot_even_try(monkeypatch) -> None:
    def broken(_path):
        raise OSError(5, "Input/output error")

    _save(_doc())
    monkeypatch.setattr("kiro_crew.config.loader_document.try_config_write_lock", broken)
    _gateway_load()
    assert config_history.failure() == "Input/output error"


def test_an_interrupt_after_the_save_landed_leaves_it_in_effect(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note=1))
    real = config_history.keep

    def interrupted(content, since=None, **kwargs):
        if json.loads(content).get("note") == 2:
            raise KeyboardInterrupt
        real(content, since, **kwargs)

    monkeypatch.setattr(config_history, "keep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _save(_doc(note=2))
    assert _on_disk()["note"] == 2
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_going_back_to_a_held_version_does_not_end_the_failure(monkeypatch) -> None:
    _save(_doc(note=1))
    _break_history(monkeypatch)
    _save(_doc(note=2))
    _save(_doc(note=1))
    assert config_history.failure() == "No space left on device"


class _State:
    def __init__(self) -> None:
        self.notes: list[dict] = []
        self._notification_log = self.notes
        self.acked: list[str] = []
        self.notification_bus = NotificationBus(sink=self.notes.append)

    async def _rewrite_notifications_async(self) -> None:
        pass

    async def ack_notification(self, ts: str, *, fields: dict | None = None) -> bool:
        # As the coordinator once the write lands: the note is read, with *fields* set.
        for note in self.notes:
            if note["ts"] == ts:
                note.update({**(fields or {}), "acked": True})
        self.acked.append(ts)
        return True


@pytest.mark.asyncio
async def test_the_bell_rings_once_per_run_of_failures() -> None:
    state = _State()
    await config_history_note.publish(state)
    assert state.notes == []
    config_history.note_failure(OSError(28, "No space left on device"))
    await config_history_note.publish(state)
    await config_history_note.publish(state)
    [note] = state.notes
    assert "No space left on device" in note["body"]
    assert "kirocrew config restore" in note["body"]
    config_history.keep(b'{"note": 1}')
    await config_history_note.publish(state)
    assert state.acked == [note["ts"]]
    config_history.note_failure(OSError(28, "No space left on device"))
    await config_history_note.publish(state)
    assert len(state.notes) == 2


@pytest.mark.asyncio
async def test_the_bell_does_not_ring_per_save_nor_after_the_owner_deletes_it(monkeypatch) -> None:
    _save(_doc(note=0))
    _break_history(monkeypatch)
    state = _State()
    for n in range(1, 6):
        _save(_doc(note=n))
        await config_history_note.publish(state)
    assert len(state.notes) == 1
    state.notes.clear()
    _save(_doc(note=6))
    await config_history_note.publish(state)
    assert state.notes == []


def test_a_copy_another_process_wrote_ends_the_failure(monkeypatch) -> None:
    _save(_doc(note=1))
    config_history.note_failure(OSError(28, "No space left on device"))
    [copy] = config_history.copies()
    # Set, not left to the clocks: a coarse one gives the copy and the failure one time.
    before, later = time.time() - 5, time.time() + 5
    os.utime(copy.path, (before, before))
    config_history.keep(copy.path.read_bytes())
    assert config_history.failure() is not None
    os.utime(copy.path, (later, later))
    config_history.keep(copy.path.read_bytes())
    assert config_history.failure() is None and config_history.writes_land(math.inf)


def test_a_copy_on_a_remote_windows_volume_is_kept_from_the_event_loop(monkeypatch) -> None:
    """No ACL call there: the copy inherits the folder's owner-only one."""
    monkeypatch.setattr(config_history, "IS_POSIX", False)
    monkeypatch.setattr(config_history, "on_event_loop", lambda: True)
    monkeypatch.setattr(config_history, "_is_local", lambda _directory: False)
    config_history.keep(json.dumps(_doc()).encode())
    assert len(config_history.copies()) == 1


@pytest.mark.asyncio
async def test_a_note_left_open_by_a_restart_is_not_raised_twice_and_still_clears(
    monkeypatch,
) -> None:
    error = OSError(28, "No space left on device")
    state = _State()
    config_history.note_failure(error)
    await config_history_note.publish(state)
    restarted = _State()
    restarted.notes.extend(json.loads(json.dumps(state.notes)))
    monkeypatch.setattr(config_history, "_failure", None)
    monkeypatch.setattr(config_history_note, "_raised", False)
    # Nothing written yet: the restart alone does not say the folder works again.
    await config_history_note.publish(restarted)
    config_history.note_failure(error)
    await config_history_note.publish(restarted)
    assert len(restarted.notes) == 1 and restarted.acked == []
    config_history.keep(b'{"note": 1}')
    await config_history_note.publish(restarted)
    assert restarted.acked == [state.notes[0]["ts"]]


# ── who can read them ──


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
def test_copies_are_owner_only() -> None:
    _save(_doc())
    [copy] = config_history.copies()
    assert stat.S_IMODE(copy.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(copy.path.parent.stat().st_mode) == 0o700


def test_the_folder_is_hidden_from_every_sandbox_and_the_file_tools() -> None:
    leaf = config_history.HISTORY_DIR_LEAF
    assert leaf in sandbox_leaves._CREW_HIDDEN_LEAVES
    assert leaf not in sandbox_leaves._CREW_SANDBOX_VISIBLE_LEAVES
    assert leaf in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES
    targets = security._home_dir_targets(
        tuple(d for d in security.sensitive_home_dirs() if d.endswith(leaf))
    )
    assert targets
    for target in targets:
        assert security.is_sensitive_path(os.path.join(target, "copy.json"))


def test_a_gateway_started_from_an_agents_shell_still_keeps_copies(monkeypatch) -> None:
    """The launch mark is inherited, but such a gateway writes a data home of its own."""
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: True)
    _save(_doc(note=1))
    _save(_doc(note=2))
    assert [document["note"] for document in _kept()] == [2, 1]


def test_no_restore_inside_a_sandbox(monkeypatch, capsys) -> None:
    _save(_doc())
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: True)
    with pytest.raises(SystemExit):
        _restore()
    assert "your own terminal" in capsys.readouterr().err


# ── the restore ──


def _answer(monkeypatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda _prompt="": text)


def test_the_list_shows_times_and_bots_and_no_setting(capsys) -> None:
    _save(_doc(bots=3, token=SECRET))
    _save(_doc(bots=1, token=SECRET))
    before = config_path().read_bytes()
    _restore()
    out = capsys.readouterr().out
    first, second = (line for line in out.splitlines() if line.strip()[:1] in ("1", "2"))
    newest, oldest = config_history.copies()
    assert newest.digest in first and "in effect now" in first
    assert oldest.digest in second and "in effect now" not in second
    assert [first.split()[3], second.split()[3]] == ["1", "3"]
    assert SECRET not in out
    assert config_path().read_bytes() == before


def test_a_long_list_shows_the_newest_20_and_says_how_to_see_all(monkeypatch, capsys) -> None:
    for note in range(23):
        _save(_doc(note=note))
    ids = [copy.digest for copy in config_history.copies()]
    _restore()
    short = capsys.readouterr().out
    assert [one for one in ids if one in short] == ids[:20]
    assert "3 older versions are not shown" in short
    assert "kirocrew config restore --all" in short
    _restore(all=True)
    full = capsys.readouterr().out
    assert [one for one in ids if one in full] == ids
    assert "not shown" not in full
    # A number that is not on the short list is no answer to it; the id of that version is.
    _answer(monkeypatch, "21")
    with pytest.raises(SystemExit):
        _restore()
    assert _on_disk() == _doc(note=22)
    _restore(ids[20])
    assert _on_disk() == _doc(note=2)


def test_a_number_from_the_list_puts_that_version_back(sealed, monkeypatch, capsys) -> None:
    _save(_doc(bots=3))
    _save(_doc(bots=1))
    _answer(monkeypatch, "2")
    _restore()
    assert _on_disk() == _doc(bots=3)
    assert not lp.leaf_pending(lp.LEAF_CONFIG)
    assert "3 Bots" in capsys.readouterr().out


@pytest.mark.parametrize("text, code", [("", None), ("9", 1), ("0", 1), ("x", 1), ("²", 1)])
def test_any_other_answer_changes_nothing(monkeypatch, text, code) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    before = config_path().read_bytes()
    _answer(monkeypatch, text)
    if code is None:
        _restore()
    else:
        with pytest.raises(SystemExit):
            _restore()
    assert config_path().read_bytes() == before


def test_a_restore_passes_the_bot_loss_refusal_and_can_be_undone(sealed, capsys) -> None:
    """Back to a version from before the first Bot, then forward again."""
    _save(_doc(bots=0, note="before any Bot"))
    _save(_doc(bots=3))
    newest, oldest = config_history.copies()
    _restore(oldest.digest)
    assert _on_disk() == _doc(bots=0, note="before any Bot")
    undo = f"kirocrew config restore {newest.digest}"
    assert undo in capsys.readouterr().out
    _restore(newest.digest)
    assert _on_disk() == _doc(bots=3)


def test_a_restore_counts_one_bot_and_several_in_words(capsys) -> None:
    _save(_doc(bots=1))
    _save(_doc(bots=2))
    two, one = config_history.copies()
    _restore(one.digest)
    assert ": 1 Bot, " in capsys.readouterr().out
    _restore(two.digest)
    assert ": 2 Bots, " in capsys.readouterr().out


def test_a_restore_works_when_the_file_no_longer_parses(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(bots=3))
    config_path().write_bytes(b"{broken")
    [copy] = config_history.copies()
    _restore(copy.digest)
    assert _on_disk() == _doc(bots=3)


def test_an_older_version_keeps_its_own_release_stamp() -> None:
    old = {**_doc(note="old"), "meta": {"lastTouchedVersion": "0.0.1"}}
    config_history.keep(json.dumps(old).encode())
    _save(_doc(note="new"))
    _restore(config_history.digest(old))
    assert json.loads(config_path().read_bytes())["meta"] == {"lastTouchedVersion": "0.0.1"}


@pytest.mark.parametrize("nested", ["the good version", "the wrong save"])
def test_deep_nesting_blocks_no_save_and_no_restore(sealed, nested) -> None:
    """600 levels: what the JSON reader and writer take on every supported Python."""
    deep: dict = {}
    for _ in range(600):
        deep = {"in": deep}
    good, wrong = _doc(bots=3), _doc(bots=1)
    (good if nested == "the good version" else wrong)["added"] = deep
    _save(good)
    _save(wrong)
    assert config_history.failure() is None
    _restore(config_history.digest(good))
    assert json.dumps(_on_disk()) == json.dumps(good)


def test_a_damaged_copy_is_counted_and_the_others_still_go_back(sealed, capsys) -> None:
    for note in (1, 2, 3):
        _save(_doc(note=note))
    _newest, damaged, oldest = config_history.copies()
    damaged.path.write_bytes(damaged.path.read_bytes()[:40])
    _restore()
    said = capsys.readouterr()
    assert "1 kept version(s)" in said.err and damaged.digest not in said.out
    with pytest.raises(SystemExit):
        _restore(damaged.digest)
    assert _on_disk() == _doc(note=3)
    _restore(oldest.digest)
    assert _on_disk() == _doc(note=1)


@pytest.mark.parametrize("left", [b"", b'{"agents": {"bo'], ids=["empty", "cut"])
def test_a_damaged_newest_copy_is_written_again(sealed, left) -> None:
    """Its name still says it holds the version in effect, whose only good bytes go next."""
    _save(_doc(note=1))
    _save(_doc(note=2))
    config_history.copies()[0].path.write_bytes(left)
    _save(_doc(note=3))
    assert [document["note"] for document in _kept()] == [3, 2, 1]


def test_a_damaged_copy_written_again_still_outlasts_a_burst() -> None:
    now = datetime.now(timezone.utc)
    _keep_at(now - timedelta(days=3), "good")
    [good] = config_history.copies()
    good.path.write_bytes(b"")
    _keep_at(now - timedelta(days=3), "good")
    for n in range(40):
        _keep_at(now - timedelta(seconds=2 * (40 - n)), f"wrong {n}")
    assert _kept()[-1] == {"note": "good"}
    assert config_history.copies()[-1].since == good.since


def test_an_interrupt_before_the_write_puts_the_file_back(sealed, monkeypatch) -> None:
    _save(_doc(note=1))
    config_history.copies()[0].path.unlink()
    _break_history(monkeypatch)

    def interrupted(*_args) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(lp, "_mark_inflight", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _save(_doc(bots=0), allow_bot_loss=True)
    assert _on_disk() == _doc(note=1)
    root = config_path().parent
    assert [path for path in root.rglob("*set-aside-*")] == []


def test_the_version_in_effect_is_not_written_again(capsys) -> None:
    _save(_doc())
    before = config_path().stat()
    [copy] = config_history.copies()
    _restore(copy.digest)
    assert "already in effect" in capsys.readouterr().out
    assert config_path().stat().st_ino == before.st_ino


def test_an_unknown_id_is_refused(capsys) -> None:
    _save(_doc())
    with pytest.raises(SystemExit):
        _restore("nope")
    assert "No kept version" in capsys.readouterr().err


def test_a_restore_over_a_held_outside_edit_keeps_the_edit(
    monkeypatch, capsys, caplog, tmp_path
) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note=1))
    _save(_doc(note=2))
    config_path().write_text(json.dumps(_doc(note="held")), encoding="utf-8")
    _restore(config_history.copies()[-1].digest)
    assert _on_disk()["note"] == 1
    assert not lp.leaf_pending(lp.LEAF_CONFIG)
    out = capsys.readouterr().out
    assert f"To undo this: kirocrew config restore {config_history.digest(_doc(note=2))}" in out
    assert "It was not applied" in out
    [aside] = _aside()
    assert f"set aside in {aside}. To use it, run `kirocrew config edit`" in caplog.text
    copied = shutil.copy(aside, tmp_path / "copy.json")
    _config_cmd(
        argparse.Namespace(config_action="set", file=str(copied), local=False, key=None, value=None)
    )
    assert _on_disk()["note"] == "held"


def test_a_restore_works_while_no_copy_can_be_kept(sealed, monkeypatch, capsys, caplog) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    newest, wanted = config_history.copies()
    newest.path.unlink()
    before = config_path().read_bytes()
    _break_history(monkeypatch)
    _restore(wanted.digest)
    assert _on_disk()["note"] == 1
    [aside] = _aside()
    assert aside.read_bytes() == before
    assert str(aside) in caplog.text
    # No copy, so no command that would put it back is promised.
    assert "To undo this" not in capsys.readouterr().out


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
@pytest.mark.parametrize("which", ["file", "endorsed copy"])
def test_a_restore_works_over_a_file_that_cannot_be_read(
    sealed, monkeypatch, caplog, which
) -> None:
    if which == "endorsed copy" and not sealed:
        pytest.skip("only a sealed file has one that counts")
    _save(_doc(bots=3))
    [copy] = config_history.copies()
    broken = lp._endorsed_path(lp.LEAF_CONFIG) if which == "endorsed copy" else config_path()
    before = broken.read_bytes()
    _nobody_reads(monkeypatch, broken)
    _restore(copy.digest)
    assert _on_disk() == _doc(bots=3)
    assert stat.S_IMODE(config_path().stat().st_mode) == 0o600
    assert not lp.leaf_pending(lp.LEAF_CONFIG)
    if which == "endorsed copy":
        # Read where it was, so the version it holds has a copy like any other.
        assert _aside() == []
        return
    [aside] = _aside()
    assert str(aside) in caplog.text
    assert aside.read_bytes() == before
    assert stat.S_IMODE(aside.stat().st_mode) == 0o600


def test_a_failed_restore_never_drops_the_only_copy(monkeypatch, capsys) -> None:
    """The disk takes the new endorsed copy, then nothing more, not even the old one back."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="wanted"))
    _save(_doc(note="only copy", filler="x" * 4000))
    newest, wanted = config_history.copies()
    newest.path.unlink()
    config_path().write_text(json.dumps(_doc(note="held")), encoding="utf-8")
    _break_history(monkeypatch)
    endorsed = lp._endorsed_path(lp.LEAF_CONFIG)
    before = (endorsed.read_bytes(), config_path().read_bytes())
    real, writes = lp.atomic_write, []

    def filling_up(path, *args, **kwargs):
        if Path(path) == endorsed:
            writes.append(path)
            if len(writes) > 1:
                raise OSError(28, "No space left on device")
        return real(path, *args, **kwargs)

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(lp, "atomic_write", filling_up)
    monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    with pytest.raises(SystemExit):
        _restore(wanted.digest)
    assert "nothing was changed" in capsys.readouterr().err
    assert (endorsed.read_bytes(), config_path().read_bytes()) == before
    assert lp.endorsed_bytes(lp.LEAF_CONFIG) == before[0]


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
@pytest.mark.parametrize("mode", [0o500, 0o000, 0o755])
def test_a_history_folder_with_the_wrong_mode_is_made_right(sealed, mode) -> None:
    """The owner's own folder: put right, then used, by a save and by a restore."""
    folder = config_history.history_dir()
    _save(_doc(note=1))
    try:
        folder.chmod(mode)
        _save(_doc(note=2))
        assert config_history.failure() is None
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
        assert [document["note"] for document in _kept()] == [2, 1]
        wanted = config_history.copies()[-1].digest
        folder.chmod(mode)
        _restore(wanted)
        assert _on_disk()["note"] == 1
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    finally:
        folder.chmod(0o700)  # else pytest cannot clear its folder


def _folder_replaced_by_a_file() -> None:
    folder = config_history.history_dir()
    folder.rename(folder.with_name("moved-away"))  # rename-ok: the test swap
    folder.write_text("not a folder", encoding="utf-8")


def _names() -> set[str]:
    """Every name beside ``config.json``: a copy there is open to a sandbox."""
    return {path.name for path in config_path().parent.iterdir()}


@pytest.mark.parametrize("bots", [3, 1])
def test_a_folder_that_takes_nothing_refuses_the_write(sealed, bots) -> None:
    _save(_doc(bots=bots))
    _folder_replaced_by_a_file()
    before, names = config_path().read_bytes(), _names()
    with pytest.raises(ConfigWriteRefused, match="nothing was changed") as refused:
        _save(_doc(bots=0), allow_bot_loss=True)
    assert str(config_history.history_dir()) in str(refused.value)
    assert "chmod 700" in str(refused.value)
    assert (config_path().read_bytes(), _names()) == (before, names)
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_a_folder_that_takes_nothing_costs_no_edit_that_keeps_a_bot(sealed, caplog) -> None:
    """Also one that removes the last named memory store."""
    _save({**_doc(), "memory_stores": {"notes": {"owner": "bot-0"}}})
    _folder_replaced_by_a_file()
    _save(_doc(), allow_bot_loss=True)
    assert _on_disk() == _doc()
    assert "could not keep a copy of config.json" in caplog.text


def test_an_edit_that_keeps_the_bots_sets_the_file_aside_too(sealed, monkeypatch) -> None:
    _save(_doc(note="old"))
    before = config_path().read_bytes()
    config_history.copies()[0].path.unlink()
    _break_history(monkeypatch)
    _save(_doc(note="new"), allow_bot_loss=True)
    assert [path.read_bytes() for path in _aside()] == [before]
    _save(_doc(note="an ordinary save"))
    assert len(_aside()) == 1


@pytest.mark.parametrize("apply", [True, False])
@pytest.mark.parametrize("bots", [3, 0])
def test_a_folder_that_takes_nothing_refuses_only_the_edit_that_drops_every_bot(
    monkeypatch, caplog, apply, bots
) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc())
    config_path().write_text(json.dumps(_doc(bots=bots, note="held")), encoding="utf-8")
    edit = config_path().read_bytes()
    _folder_replaced_by_a_file()
    names = _names()
    decide = _config_writer(lp.LEAF_CONFIG, apply, lp.disk_signature(edit))
    if apply and not bots:
        with pytest.raises(ConfigWriteRefused, match="nothing was changed"):
            decide()
        assert (config_path().read_bytes(), _names()) == (edit, names)
        assert lp.leaf_pending(lp.LEAF_CONFIG)
        return
    decide()
    assert _on_disk() == (_doc(bots=bots, note="held") if apply else _doc())
    assert "could not keep a copy of config.json" in caplog.text
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


@pytest.mark.parametrize("broken", [b"{broken", None], ids=["does not parse", "good"])
def test_a_folder_that_breaks_after_the_list_refuses_the_restore(
    sealed, monkeypatch, capsys, broken
) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    if broken:
        config_path().write_bytes(broken)
    before = config_path().read_bytes()
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)

    def answer(_prompt: str = "") -> str:
        _folder_replaced_by_a_file()
        return "2"

    monkeypatch.setattr("builtins.input", answer)
    names = _names()
    with pytest.raises(SystemExit):
        _restore()
    err = capsys.readouterr().err
    assert "nothing was changed" in err and str(config_history.history_dir()) in err
    assert config_path().read_bytes() == before
    assert _names() - names == {"moved-away"}


def test_a_restore_over_a_file_that_does_not_parse_puts_nothing_beside_it(sealed, caplog) -> None:
    _save(_doc(bots=3, token=SECRET))
    broken = json.dumps(_doc(token=SECRET)).encode()[:-4]
    config_path().write_bytes(broken)
    names = _names()
    _restore(config_history.copies()[0].digest)
    assert _on_disk() == _doc(bots=3, token=SECRET)
    assert _names() == names
    [aside] = config_history.history_dir().glob("set-aside-*")
    assert aside.read_bytes() == broken
    assert str(aside) in caplog.text


def test_a_file_that_does_not_parse_stays_in_place_until_it_is_replaced(monkeypatch) -> None:
    """A gateway that looks in between finds the broken file, never no file."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(bots=3))
    config_path().write_bytes(b"{broken")
    if not hasattr(os, "link"):
        pytest.skip("no hard links here")
    seen: list[bytes] = []
    real = config_history_writes.keep_replaced

    def before_the_write(new, **kwargs):
        seen.append(config_path().read_bytes())
        return real(new, **kwargs)

    monkeypatch.setattr(config_history_writes, "keep_replaced", before_the_write)
    _restore(config_history.copies()[0].digest)
    assert seen == [b"{broken"]
    assert _on_disk() == _doc(bots=3)


def test_a_copy_whose_content_changed_is_damaged(sealed, capsys) -> None:
    """Whole JSON, but not what its name says: neither listed nor put back."""
    for note in (1, 2):
        _save(_doc(note=note))
    changed = config_history.copies()[-1]
    changed.path.write_text(json.dumps(_doc(bots=0, note="changed")), encoding="utf-8")
    _restore()
    said = capsys.readouterr()
    assert "1 kept version(s)" in said.err and changed.digest not in said.out
    with pytest.raises(SystemExit):
        _restore(changed.digest)
    assert _on_disk() == _doc(note=2)


def test_a_copy_changed_after_the_list_does_not_change_what_goes_back(sealed, monkeypatch) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    wanted = config_history.copies()[-1]
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)

    def answer(_prompt: str = "") -> str:
        wanted.path.write_text(json.dumps(_doc(note="changed")), encoding="utf-8")
        return "2"

    monkeypatch.setattr("builtins.input", answer)
    _restore()
    assert _on_disk() == _doc(note=1)


def test_a_damaged_copy_is_never_offered_as_the_undo(sealed, monkeypatch, capsys) -> None:
    _save(_doc(note=1))
    _save(_doc(note=2))
    newest, wanted = config_history.copies()
    newest.path.write_text(json.dumps(_doc(note="changed")), encoding="utf-8")
    _break_history(monkeypatch)
    _restore(wanted.digest)
    assert "To undo this" not in capsys.readouterr().out


@pytest.mark.parametrize("fails", [False, True])
def test_no_writer_gets_in_during_a_restore(monkeypatch, fails) -> None:
    """From before the broken file is set aside to the end, also when the write fails."""
    from kiro_crew.config import loader_document

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="wanted"))
    [copy] = config_history.copies()
    config_path().write_bytes(b"{broken")
    open_moments: list[str] = []

    def probe(moment: str) -> None:
        def other_writer() -> None:
            with loader_document.try_config_write_lock(config_path()) as free:
                if free:
                    open_moments.append(moment)

        thread = threading.Thread(target=other_writer)
        thread.start()
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()

    real_aside = config_history.set_aside
    real_undo = config_history.SetAside.undo
    real_locked = loader_document.update_config_locked

    def set_aside(path, content):
        result = real_aside(path, content)
        probe("set aside")
        return result

    def undo(self, *, replace):
        probe("before it is taken back")
        real_undo(self, replace=replace)
        probe("after it is taken back")

    def update(*args, **kwargs):
        probe("before the write")
        return real_locked(*args, **kwargs)

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(config_history, "set_aside", set_aside)
    monkeypatch.setattr(config_history.SetAside, "undo", undo)
    monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", update)
    if fails:
        monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
        with pytest.raises(SystemExit):
            _restore(copy.digest)
        assert config_path().read_bytes() == b"{broken"
    else:
        _restore(copy.digest)
        assert _on_disk() == _doc(note="wanted")
    assert open_moments == []


@pytest.mark.parametrize("clock", [datetime, _CoarseClock], ids=["fine clock", "coarse clock"])
@pytest.mark.parametrize("landed", ["an outside write", "a save"])
def test_the_version_a_load_read_is_kept_even_if_the_file_changes_at_once(
    sealed, monkeypatch, landed, clock
) -> None:
    from kiro_crew.config.live import ConfigWatch

    # The name this module reads, not the standard library's own clock.
    monkeypatch.setattr(config_history, "datetime", clock)
    _save(_doc(note="first"))
    _write_outside(_doc(note="loaded"))
    _written_after_the_newest()
    if sealed:
        lp.record(lp.LEAF_CONFIG, config_path().read_bytes())
    real = ConfigWatch._load

    def load():
        cfg = real()
        if landed == "a save":
            _save(_doc(note="next"))
        else:
            _write_outside(_doc(note="next"))
        return cfg

    monkeypatch.setattr(ConfigWatch, "_load", staticmethod(load))
    _gateway_load()
    notes = [document["note"] for document in _kept()]
    assert notes == (["next"] if landed == "a save" else []) + ["loaded", "first"]


def test_a_load_from_the_cache_keeps_the_bytes_it_was_parsed_from(monkeypatch) -> None:
    from kiro_crew.config.live import ConfigWatch
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="first"))
    _write_outside(_doc(note="loaded"))
    _written_after_the_newest()
    KiroCrewConfig.load()  # another reader fills the cache; the watcher's load is a hit
    real = ConfigWatch._load

    def load():
        cfg = real()
        _write_outside(_doc(note="next"))
        return cfg

    monkeypatch.setattr(ConfigWatch, "_load", staticmethod(load))
    _gateway_load()
    assert [document["note"] for document in _kept()] == ["loaded", "first"]


@pytest.mark.parametrize("was", ["empty", "missing", "zero bytes", "half-written"])
def test_a_restore_over_an_empty_file_can_be_undone_and_over_none_cannot(
    monkeypatch, capsys, was
) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="wanted"))
    wanted = config_history.copies()[0].digest
    empty = config_history.digest({})
    config_history.keep(b"{}")
    config_path().unlink()
    if was != "missing":
        content = {"empty": b"{}", "zero bytes": b"", "half-written": b'{"agents": {"bo'}[was]
        config_path().write_bytes(content)
    _restore()
    listed = next(line for line in capsys.readouterr().out.splitlines() if empty in line)
    assert ("in effect now" in listed) == (was == "empty")
    _restore(wanted)
    undo = f"To undo this: kirocrew config restore {empty}"
    assert (undo in capsys.readouterr().out) == (was == "empty")


def test_a_set_aside_file_whose_name_is_taken_stays_and_is_named(tmp_path, caplog) -> None:
    source = tmp_path / "config.json"
    source.write_bytes(b"old")
    aside = config_history.set_aside(source, b"old")
    source.unlink()
    source.write_bytes(b"written by another program")
    aside.undo(replace=False)
    assert source.read_bytes() == b"written by another program"
    assert aside.kept_at.read_bytes() == b"old"
    assert str(aside.kept_at) in caplog.text


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
def test_a_discard_over_an_unreadable_file_leaves_a_readable_one(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc())
    config_path().chmod(0)
    if os.access(config_path(), os.R_OK):
        pytest.skip("this user reads any mode")
    _config_writer(lp.LEAF_CONFIG, False, lp.REMOVED_SIGNATURE)()
    assert _on_disk() == _doc()
    assert stat.S_IMODE(config_path().stat().st_mode) == 0o600
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_a_held_edit_counts_from_when_it_is_applied(monkeypatch) -> None:
    """Not from when it was written: the version before it was in effect until now."""
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    now = time.time()
    _save(_doc(note="good"))
    [good] = config_history.copies()
    three_days = good.since - timedelta(days=3)
    old_name = f"{three_days.strftime(config_history._STAMP)}-{good.digest}.json"
    good.path.rename(good.path.with_name(old_name))  # rename-ok: the test setup
    config_path().write_text(json.dumps(_doc(note="held")), encoding="utf-8")
    os.utime(config_path(), (now - 3 * 86400 + 180,) * 2)
    edit = lp.disk_signature(config_path().read_bytes())
    _config_writer(lp.LEAF_CONFIG, True, edit)()
    newest, oldest = config_history.copies()
    assert newest.since.timestamp() >= now
    assert oldest.lasted is not None and oldest.lasted >= timedelta(days=2, hours=23)


@pytest.mark.parametrize("windows", [False, True], ids=["LF", "CRLF and BOM"])
def test_a_version_put_back_from_outside_is_the_newest_again(monkeypatch, windows) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    for note in ("a", "b", "a", "a"):
        _write_outside(_doc(note=note), windows=windows)
        _gateway_load()
    assert [d["note"] for d in _kept()] == ["a", "b", "a"]


@pytest.mark.parametrize("windows", [False, True], ids=["LF", "CRLF and BOM"])
def test_a_first_load_takes_the_time_of_the_file(monkeypatch, windows) -> None:
    """A version in effect for days before the gateway first saw it is not a brief one."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _write_outside(_doc(note="old"), windows=windows)
    written = time.time() - 2 * 86400
    os.utime(config_path(), (written, written))
    _gateway_load()
    [copy] = config_history.copies()
    assert abs(copy.since.timestamp() - written) < 1


def _another_disk(monkeypatch) -> None:
    """No name in the history folder can be given to ``config.json`` itself."""
    real_link, real_rename = os.link, os.rename

    def refuse(real):
        def call(source, target, **kwargs):
            if Path(source).name == "config.json" and "set-aside-" in str(target):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(source, target, **kwargs)

        return call

    monkeypatch.setattr(os, "link", refuse(real_link))
    monkeypatch.setattr(os, "rename", refuse(real_rename))


@pytest.mark.parametrize("fails", [False, True])
def test_a_broken_file_on_another_disk_is_copied_to_the_folder(monkeypatch, capsys, fails) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="wanted"))
    config_path().write_bytes(b"{broken")
    [copy] = config_history.copies()
    _another_disk(monkeypatch)
    folder = config_history.history_dir()
    if not fails:
        _restore(copy.digest)
        assert _on_disk() == _doc(note="wanted")
        [aside] = folder.glob("set-aside-*")
        assert aside.read_bytes() == b"{broken"
        if IS_POSIX:
            assert stat.S_IMODE(aside.stat().st_mode) == 0o600
        return

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    assert config_path().read_bytes() == b"{broken"
    assert list(folder.glob("set-aside-*")) == []


def test_an_interrupt_after_a_restore_landed_leaves_it_in_effect(monkeypatch) -> None:
    """Also when the endorsed copy could not be read and was made readable first."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(bots=3))
    _save(_doc(bots=1))
    wanted = config_history.copies()[-1].digest
    if IS_POSIX:
        _nobody_reads(monkeypatch, lp._endorsed_path(lp.LEAF_CONFIG))

    def interrupted(_content, _since=None, **_kwargs):
        if _on_disk() == _doc(bots=3):
            raise KeyboardInterrupt
        return True

    monkeypatch.setattr(config_history_writes, "keep_version", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _restore(wanted)
    assert _on_disk() == _doc(bots=3)
    assert not lp.leaf_pending(lp.LEAF_CONFIG)


def test_a_file_only_the_loader_can_decode_is_kept_too(monkeypatch) -> None:
    """The loader finds UTF-16 by itself, so such a file is in effect and is a version."""
    from kiro_crew.config.loader import read_config_for_update

    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_bytes(json.dumps(_doc(note="utf-16")).encode("utf-16-le"))
    assert read_config_for_update(config_path())["note"] == "utf-16"
    _save(_doc(note="next"))
    kept = [config_history.read(copy) for copy in config_history.copies()]
    assert [document and document["note"] for document in kept] == ["next", "utf-16"]


@pytest.mark.skipif(not IS_POSIX, reason="needs a symlink")
@pytest.mark.parametrize("what", ["folder", "link to a folder", "link to itself", "fifo"])
def test_a_restore_leaves_what_is_no_regular_file_alone(
    sealed, monkeypatch, capsys, tmp_path, what
) -> None:
    """A folder there holds files that are not Kiro Crew's."""
    _save(_doc())
    [copy] = config_history.copies()
    config_path().unlink()
    folder = config_path() if what == "folder" else tmp_path / "the owner's"
    if "folder" in what:
        folder.mkdir()
        (folder / "photo").write_bytes(b"precious")
    if what == "fifo":
        os.mkfifo(config_path())
    elif what != "folder":
        config_path().symlink_to(folder if what == "link to a folder" else config_path())
    before = config_path().lstat()
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    err = capsys.readouterr().err
    assert "is not a regular file, so nothing was changed. Move it away" in err
    assert config_path().lstat().st_ino == before.st_ino
    if "folder" in what:
        assert (folder / "photo").read_bytes() == b"precious"
    assert _aside() == []


def test_a_file_that_breaks_during_a_restore_is_kept(monkeypatch) -> None:
    """An editor takes no lock: what it leaves between the check and the write is set aside."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note="wanted"))
    _save(_doc(note="now"))
    real = config_history_writes.replacing_config

    @contextmanager
    def then_broken():
        with real() as aside:
            config_path().write_bytes(b"{half")
            yield aside

    monkeypatch.setattr(config_history_writes, "replacing_config", then_broken)
    _restore(config_history.copies()[-1].digest)
    assert _on_disk()["note"] == "wanted"
    assert [path.read_bytes() for path in _aside()] == [b"{half"]


def test_an_edit_over_a_file_that_does_not_parse_keeps_it_in_the_folder(sealed) -> None:
    _save(_doc())
    config_path().write_bytes(b"{broken")
    if sealed:
        lp.record(lp.LEAF_CONFIG, b"{broken")
    names = _names()
    _save(_doc(note="edited"), allow_bot_loss=True, on_corrupt="reset")
    assert _on_disk()["note"] == "edited"
    assert _names() == names
    [aside] = config_history.history_dir().glob("set-aside-*")
    assert aside.read_bytes() == b"{broken"


def test_restoring_the_held_edit_itself_does_not_say_it_was_left_out(monkeypatch, capsys) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="wanted"))
    _save(_doc(note="now"))
    config_path().write_text(json.dumps(_doc(note="wanted")), encoding="utf-8")
    _restore(config_history.digest(_doc(note="wanted")))
    assert _on_disk()["note"] == "wanted"
    assert "not applied" not in capsys.readouterr().out


def test_no_room_to_copy_a_broken_file_is_said_as_that(monkeypatch, capsys) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc())
    config_path().write_bytes(b"{broken")
    [copy] = config_history.copies()

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    assert "Free at least" in capsys.readouterr().err
    assert config_path().read_bytes() == b"{broken"


def test_a_change_of_a_key_alone_is_a_version_and_the_old_key_is_announced(
    monkeypatch, capsys, caplog
) -> None:
    _save(_doc(slack={"bot_token": SECRET}))
    _save(_doc(slack={"bot_token": SECRET + "-new"}))
    _restore()
    assert "brings back the keys and tokens" in capsys.readouterr().out
    newest, oldest = config_history.copies()
    _restore(oldest.digest)
    out, err = capsys.readouterr()
    assert _on_disk()["slack"]["bot_token"] == SECRET
    assert "is the old one again" in out
    assert SECRET not in out + err + caplog.text


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file types")
def test_a_restore_with_no_room_changes_nothing_and_says_how_much(
    sealed, monkeypatch, capsys
) -> None:
    _save(_doc(bots=3))
    [copy] = config_history.copies()
    config_path().write_bytes(b"{broken")

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    endorsed = lp._endorsed_path(lp.LEAF_CONFIG)
    before = endorsed.read_bytes()
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    err = capsys.readouterr().err
    assert "nothing was changed" in err and "Free at least" in err
    assert config_path().read_bytes() == b"{broken"
    assert _aside() == []
    if sealed:
        assert endorsed.read_bytes() == before


def test_an_empty_version_can_be_put_back(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    config_history.keep(b"{}")
    _save(_doc())
    _restore(config_history.digest({}))
    assert _on_disk() == {}


def test_the_parser_takes_an_optional_id() -> None:
    from kiro_crew import cli_parser_gateway

    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_config_parser(parser.add_subparsers(dest="command"))
    assert parser.parse_args(["config", "restore"]).id is None
    assert parser.parse_args(["config", "restore", "abc"]).id == "abc"


def test_a_history_folder_that_cannot_be_read_is_said(capsys) -> None:
    config_history.history_dir().parent.mkdir(parents=True, exist_ok=True)
    config_history.history_dir().write_text("a file", encoding="utf-8")
    with pytest.raises(SystemExit):
        _restore()
    assert "Could not read" in capsys.readouterr().err


def test_an_empty_history_says_so(capsys) -> None:
    _restore()
    assert "No earlier version" in capsys.readouterr().out
    assert not Path(config_history.history_dir()).exists()


def test_a_restore_works_over_a_number_no_reader_takes(sealed) -> None:
    _save(_doc())
    [copy] = config_history.copies()
    config_path().write_text('{"a": ' + "1" * 5000 + "}", encoding="utf-8")
    _restore(copy.digest)
    assert _on_disk() == _doc()


def test_a_restore_does_not_write_through_a_link_to_nothing(sealed, capsys, tmp_path) -> None:
    _save(_doc())
    [copy] = config_history.copies()
    config_path().unlink()
    config_path().symlink_to(tmp_path / "not mounted" / "config.json")
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    assert (
        "is a link to a file that is not there, so nothing was changed." in capsys.readouterr().err
    )
    assert config_path().is_symlink() and not (tmp_path / "not mounted").exists()


# ── neither name is ever empty ──


@pytest.fixture
def names_hold(monkeypatch):
    """Every rename, unlink and link this process makes, checked to leave both names in use."""
    empty: list[str] = []

    def watch(name: str) -> None:
        real = getattr(os, name)

        def call(*args, **kwargs):
            live = [config_path()]
            if lp.enforcement_active():
                live.append(lp._endorsed_path(lp.LEAF_CONFIG))
            there = [path for path in live if os.path.lexists(path)]
            result = real(*args, **kwargs)
            empty.extend(f"{name}: {path}" for path in there if not os.path.lexists(path))
            return result

        monkeypatch.setattr(os, name, call)

    for name in ("rename", "replace", "unlink", "link"):
        watch(name)
    return empty


@pytest.mark.parametrize("fails", [False, True], ids=["lands", "fails"])
@pytest.mark.parametrize("history", ["works", "full", "full, no links"])
@pytest.mark.parametrize("was", ["empty settings", "broken", "unreadable", "copy unreadable"])
def test_no_restore_leaves_a_name_empty(
    sealed, monkeypatch, capsys, names_hold, was, history, fails
) -> None:
    """Whatever became of the file and the folder, and whether or not the restore lands."""
    if "unreadable" in was and not IS_POSIX:
        pytest.skip("POSIX file modes")
    if was == "copy unreadable" and not sealed:
        pytest.skip("only a sealed file has one that counts")
    _save(_doc(note="good"))
    _save(_doc(note="now"))
    newest, good = config_history.copies()
    names_hold.clear()
    if was == "empty settings":
        config_path().write_bytes(b"{}")
    elif was == "broken":
        config_path().write_bytes(b"{broken")
    elif was == "unreadable":
        _nobody_reads(monkeypatch, config_path())
    else:
        _nobody_reads(monkeypatch, lp._endorsed_path(lp.LEAF_CONFIG))
    if history != "works":
        newest.path.unlink()
        _break_history(monkeypatch)
    if history == "full, no links":
        _another_disk(monkeypatch)

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    if fails:
        monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    before = config_path().lstat()
    if fails or history == "full, no links":
        with pytest.raises(SystemExit):
            _restore(good.digest)
        assert "so nothing was changed. " in capsys.readouterr().err
        now = config_path().lstat()
        assert (now.st_ino, now.st_mode) == (before.st_ino, before.st_mode)
        assert _aside() == []
    else:
        _restore(good.digest)
        assert _on_disk()["note"] == "good"
        assert not lp.leaf_pending(lp.LEAF_CONFIG)
    assert names_hold == []


@pytest.mark.parametrize("fails", [False, True], ids=["lands", "fails"])
@pytest.mark.parametrize("history", ["works", "full", "full, no links", "no folder"])
@pytest.mark.parametrize("write", ["save", "drops every Bot", "apply", "discard"])
def test_no_other_write_leaves_a_name_empty(
    sealed, monkeypatch, names_hold, write, history, fails
) -> None:
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    if write in ("apply", "discard") and not sealed:
        pytest.skip("an outside edit is held only where the file is sealed")
    _save(_doc(note="good"))

    run = {
        "save": lambda: _save(_doc(note="next")),
        "drops every Bot": lambda: _save(_doc(bots=0), allow_bot_loss=True),
    }.get(write)
    if run is None:
        _write_outside(_doc(bots=0, note="outside"))
        edit = lp.disk_signature(config_path().read_bytes())
        run = _config_writer(lp.LEAF_CONFIG, write == "apply", edit)
    if history == "no folder":
        _folder_replaced_by_a_file()
    elif history != "works":
        for copy in config_history.copies():
            copy.path.unlink()
        _break_history(monkeypatch)
    if history == "full, no links":
        _another_disk(monkeypatch)

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    if fails:
        monkeypatch.setattr("kiro_crew.config.loader.atomic_write", full)
    names_hold.clear()
    before = config_path().read_bytes()
    takes_nothing = history in ("full, no links", "no folder")
    if fails or (takes_nothing and write in ("drops every Bot", "apply")):
        with pytest.raises((OSError, ConfigWriteRefused)):
            run()
        assert config_path().read_bytes() == before
    else:
        run()
        assert config_path().read_bytes() != before
    assert names_hold == []


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
def test_a_load_during_a_restore_never_takes_an_edit_nobody_approved(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc(note="good"))
    [good] = config_history.copies()
    _write_outside(_doc(note="not approved"))
    _nobody_reads(monkeypatch, lp._endorsed_path(lp.LEAF_CONFIG))
    seen: list[str] = []
    real = lp.record

    def loading(leaf, content, **kwargs):
        seen.append(json.loads(lp.reconcile(leaf, config_path().read_bytes()))["note"])
        return real(leaf, content, **kwargs)

    monkeypatch.setattr(lp, "record", loading)
    _restore(good.digest)
    assert seen == ["good"]


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
@pytest.mark.parametrize("linked", [True, False], ids=["a link", "another account's"])
def test_only_the_own_endorsed_file_is_made_readable(monkeypatch, capsys, tmp_path, linked) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    _save(_doc())
    [copy] = config_history.copies()
    endorsed = lp._endorsed_path(lp.LEAF_CONFIG)
    target = endorsed
    if linked:
        target = tmp_path / "elsewhere"
        endorsed.rename(target)  # rename-ok: the test swap
        endorsed.symlink_to(target)
    else:
        monkeypatch.setattr(config_history_writes, "effective_uid", lambda: os.geteuid() + 1)
    before = config_path().read_bytes()
    _nobody_reads(monkeypatch, target)
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    err = capsys.readouterr().err
    assert str(endorsed) in err and "so nothing was changed. " in err and "chmod 600" in err
    assert stat.S_IMODE(target.stat().st_mode) == 0
    assert config_path().read_bytes() == before


@pytest.mark.skipif(not IS_POSIX, reason="POSIX file modes")
def test_a_failed_write_leaves_the_mode_of_the_file(monkeypatch) -> None:
    """The file set aside is the live one under a second name until the write lands."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc())
    config_path().chmod(0o640)
    aside = config_history.set_aside(config_path(), config_path().read_bytes())
    aside.report()  # as when taking the name back has failed
    assert stat.S_IMODE(config_path().stat().st_mode) == 0o640
    aside.undo(replace=False)
    assert stat.S_IMODE(config_path().stat().st_mode) == 0o640
    assert _aside() == []


# ── a folder of someone else ──


def _anothers(monkeypatch, how: str, tmp_path: Path) -> None:
    folder = config_history.history_dir()
    if how == "another account's":
        folder.chmod(0o777)
        monkeypatch.setattr(config_history, "effective_uid", lambda: os.geteuid() + 1)
    elif how == "a link":
        folder.rename(tmp_path / "elsewhere")  # rename-ok: the test swap
        folder.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    else:
        # What ``lstat`` answers for a junction, on a system where a folder has no owner id.
        real = Path.lstat

        class Junction:
            st_mode = stat.S_IFDIR | 0o777
            st_uid = 0
            st_reparse_tag = 0xA0000003

        monkeypatch.setattr(config_history, "IS_POSIX", False)
        monkeypatch.setattr(
            Path, "lstat", lambda self: Junction() if self == folder else real(self)
        )


@pytest.mark.skipif(not IS_POSIX, reason="needs a symlink and an owner id")
@pytest.mark.parametrize("how", ["another account's", "a link", "a junction"])
def test_a_folder_of_someone_else_takes_nothing(
    sealed, monkeypatch, capsys, caplog, tmp_path, how
) -> None:
    """An ordinary save says so and lands; a restore, and a loss of every Bot, are refused."""
    _save(_doc(note=1))
    [copy] = config_history.copies()
    held = sorted(path.name for path in config_history.history_dir().iterdir())
    _anothers(monkeypatch, how, tmp_path)
    _save(_doc(note=2))
    assert _on_disk()["note"] == 2
    assert "not a folder that this account owns" in caplog.text
    _save(_doc(note=3), allow_bot_loss=True)  # `config edit` of anything else
    assert _on_disk()["note"] == 3
    with pytest.raises(ConfigWriteRefused, match="so nothing was changed. Make"):
        _save(_doc(bots=0), allow_bot_loss=True)
    with pytest.raises(SystemExit):
        _restore(copy.digest)
    assert "chmod 700" in capsys.readouterr().err
    assert _on_disk()["note"] == 3
    assert sorted(path.name for path in config_history.history_dir().iterdir()) == held


@pytest.mark.skipif(not IS_POSIX, reason="stands in for a system with no owner id")
def test_without_owner_ids_a_real_folder_is_the_own_one(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    monkeypatch.setattr(config_history, "IS_POSIX", False)
    monkeypatch.setattr(config_history, "effective_uid", lambda: None)
    assert not config_history._own_folder()
    config_history.history_dir().mkdir(parents=True)
    assert config_history._own_folder()


def test_a_parent_folder_of_someone_else_does_not_matter(monkeypatch) -> None:
    """Only the history folder is judged: a shared folder above it is an ordinary machine."""
    monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    _save(_doc(note=1))
    if IS_POSIX:
        config_path().parent.chmod(0o775)
    _save(_doc(note=2))
    assert [document["note"] for document in _kept()] == [2, 1]
    assert config_history.failure() is None
