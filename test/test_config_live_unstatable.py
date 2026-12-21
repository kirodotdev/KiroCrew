"""The config watcher names a config file that is listed but cannot be stat'ed.

On a WSL data home under ``/mnt/c`` ``config.json`` can stay in the folder listing
while ``stat`` fails with ENOENT. The fingerprint then reads as "absent" every
cycle, so the watcher must at least log why later edits are not picked up.
"""

from __future__ import annotations

import errno
import logging
from pathlib import Path

import pytest
from config_live_helpers import (  # noqa: F401 -- fixtures are used by name
    cfg_file_fixture,
)

from kiro_crew.config import loader_credentials, unstatable
from kiro_crew.config.live import ConfigWatch


@pytest.fixture(autouse=True)
def _fresh_warned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unstatable, "_warned", set())


def _fail_stat_on(monkeypatch: pytest.MonkeyPatch, targets: set[Path], code: int) -> None:
    real_stat = Path.stat

    def fake_stat(self: Path, *args, **kwargs):
        if self in targets:
            raise OSError(code, "injected", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fake_stat)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == unstatable.logger.name and r.levelno == logging.WARNING
    ]


def test_listed_but_unstatable_config_warns_once(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _fail_stat_on(monkeypatch, {cfg_file}, errno.ENOENT)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    first = ConfigWatch._current_fingerprint()
    second = ConfigWatch._current_fingerprint()

    assert first == second
    assert first[0] == (str(cfg_file), None)
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert str(cfg_file) in messages[0] and "ENOENT" in messages[0]


def test_only_the_listed_file_is_named_for_another_errno(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A folder without search permission fails stat with EACCES on every name,
    # present or not; only the name in the listing is reported.
    overlay = cfg_file.parent / "local.json"
    _fail_stat_on(monkeypatch, {cfg_file, overlay}, errno.EACCES)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    ConfigWatch._current_fingerprint()

    messages = _warnings(caplog)
    assert len(messages) == 1
    assert str(cfg_file) in messages[0] and "EACCES" in messages[0]


def test_listed_but_unstatable_env_file_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("A=1\n", encoding="utf-8")
    monkeypatch.setattr(loader_credentials, "env_path", lambda: env_file)
    _fail_stat_on(monkeypatch, {env_file}, errno.ENOENT)
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    assert ConfigWatch._current_env_fingerprint() == (str(env_file), None)

    messages = _warnings(caplog)
    assert len(messages) == 1 and str(env_file) in messages[0]


def test_absent_overlay_is_silent(cfg_file: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=unstatable.logger.name)

    fingerprint = ConfigWatch._current_fingerprint()

    assert fingerprint[1][1] is None
    assert _warnings(caplog) == []
