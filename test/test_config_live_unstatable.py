"""The config watcher names a config file that is listed but cannot be stat'ed.

On a WSL data home under ``/mnt/c`` ``config.json`` can stay in the folder listing
while ``stat`` fails with ENOENT. The fingerprint then reads as "absent" every
cycle, so the watcher's poll must at least log why later edits are not picked up.
"""

from __future__ import annotations

import errno
import logging
from pathlib import Path

import pytest
from config_live_helpers import (  # noqa: F401 -- fixtures are used by name
    cfg_file_fixture,
)

from kiro_crew.config import loader, unstatable
from kiro_crew.config.live import ConfigWatch
from kiro_crew.config.loader import KiroCrewConfig


def _fail_stat_on(monkeypatch: pytest.MonkeyPatch, targets: set[Path], code: int) -> None:
    """Make ``stat`` and ``lstat`` fail on *targets*, as they do on such a WSL file."""
    real_stat, real_lstat = Path.stat, Path.lstat

    def fake_stat(self: Path, *args, **kwargs):
        if self in targets:
            raise OSError(code, "injected", str(self))
        return real_stat(self, *args, **kwargs)

    def fake_lstat(self: Path):
        if self in targets:
            raise OSError(code, "injected", str(self))
        return real_lstat(self)

    monkeypatch.setattr(Path, "stat", fake_stat)
    # Patched on its own: on Python 3.14 ``Path.lstat`` does not go through ``Path.stat``.
    monkeypatch.setattr(Path, "lstat", fake_lstat)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == unstatable.logger.name
        and r.levelno == logging.WARNING
        and "is listed in its folder" in r.getMessage()
    ]


def _primed_watch() -> ConfigWatch:
    w = ConfigWatch()
    w.prime(KiroCrewConfig.load(), ConfigWatch._current_fingerprint())
    return w


@pytest.mark.asyncio
async def test_poll_warns_once_for_a_listed_but_unstatable_config(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    w = _primed_watch()
    _fail_stat_on(monkeypatch, {cfg_file}, errno.ENOENT)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    await w._cycle()
    await w._cycle()

    assert w._fingerprint is not None and w._fingerprint[0] == (str(cfg_file), None)
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert str(cfg_file) in messages[0] and "ENOENT" in messages[0]


@pytest.mark.asyncio
async def test_only_the_listed_file_is_named_for_another_errno(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A folder without search permission fails stat with EACCES on every name,
    # present or not; only the name in the listing is reported.
    w = _primed_watch()
    overlay = cfg_file.parent / "local.json"
    _fail_stat_on(monkeypatch, {cfg_file, overlay}, errno.EACCES)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    await w._cycle()

    messages = _warnings(caplog)
    assert len(messages) == 1
    assert str(cfg_file) in messages[0] and "EACCES" in messages[0]


@pytest.mark.asyncio
async def test_poll_warns_for_a_dangling_symlinked_config(
    cfg_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    w = _primed_watch()
    cfg_file.unlink()
    try:
        cfg_file.symlink_to(cfg_file.parent / "unmounted" / "config.json")
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    await w._cycle()

    assert w._fingerprint is not None and w._fingerprint[0][1] == "link"
    messages = _warnings(caplog)
    assert len(messages) == 1 and str(cfg_file) in messages[0]


@pytest.mark.asyncio
async def test_poll_warns_for_a_listed_but_unstatable_env_file(
    cfg_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("A=1\n", encoding="utf-8")
    monkeypatch.setattr(loader, "env_path", lambda: env_file)
    w = _primed_watch()
    _fail_stat_on(monkeypatch, {env_file}, errno.ENOENT)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    await w._cycle()

    assert w._env_fingerprint == (str(env_file), None)
    messages = _warnings(caplog)
    assert len(messages) == 1 and str(env_file) in messages[0]


def test_an_entry_lstat_finds_warns_without_a_listing_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # On a case-insensitive volume the listing can spell the name differently;
    # a successful lstat on the lookup path is enough to know the entry exists.
    link = tmp_path / "config.json"
    try:
        link.symlink_to(tmp_path / "unmounted" / "config.json")
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")
    monkeypatch.setattr(unstatable, "_listed", lambda p: False)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    unstatable.warn_unstatable(((str(link), "link"),))

    assert len(_warnings(caplog)) == 1


def test_a_file_that_appears_during_the_check_is_not_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The first stat misses the file, then it is published before the presence check.
    overlay = tmp_path / "config.local.json"
    real_stat = Path.stat
    misses = [overlay]

    def stat_once_missing(self: Path, *args, **kwargs):
        if misses and self == misses[0]:
            misses.pop()
            overlay.write_text("{}\n", encoding="utf-8")
            raise OSError(errno.ENOENT, "injected", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_once_missing)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    unstatable.warn_unstatable(((str(overlay), None),))
    assert _warnings(caplog) == []

    # Its warn-once key was not used up: a real failure later is still reported.
    _fail_stat_on(monkeypatch, {overlay}, errno.ENOENT)
    unstatable.warn_unstatable(((str(overlay), None),))

    messages = _warnings(caplog)
    assert len(messages) == 1 and str(overlay) in messages[0]


def test_the_on_loop_fingerprint_read_does_no_listing(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # replay() reads the fingerprint on the event loop; only the poll checks.
    _fail_stat_on(monkeypatch, {cfg_file}, errno.ENOENT)
    listed: list[Path] = []
    monkeypatch.setattr(unstatable, "_listed", lambda p: listed.append(p) or True)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    assert ConfigWatch._current_fingerprint()[0] == (str(cfg_file), None)

    assert listed == []
    assert _warnings(caplog) == []


@pytest.mark.asyncio
async def test_an_absent_overlay_is_silent(
    cfg_file: Path, caplog: pytest.LogCaptureFixture
) -> None:
    w = _primed_watch()
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    await w._cycle()

    assert w._fingerprint is not None and w._fingerprint[1][1] is None
    assert _warnings(caplog) == []
