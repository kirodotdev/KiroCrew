"""A settings file that cannot be read at boot is never overwritten by the next update.

Pins the boot path of ``ChannelSettings``: a UTF-8 BOM file reads, a file that a
transient error kept from loading is read again before the first write, and one
that still cannot be read is renamed to ``.corrupt-<stamp>`` before the write
replaces it, so the stored mutes survive on disk.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.notifications import settings as settings_mod
from kiro_crew.notifications.bus import MONITOR_CHANNEL
from kiro_crew.notifications.settings import ChannelSettings

_STORED = {"channel_settings": {"a.one": {"muted": True}, "b.two": {"priority": "critical"}}}


@pytest.fixture()
def path(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    return tmp_path / "notification_settings.json"


def _hold(monkeypatch, path: Path) -> list[str]:
    """Make ``path`` refuse reads as a Windows share-mode-0 handle does.

    Returns the list of thread names that tried to read ``path``, one per attempt.
    """
    real = Path.read_text
    seen: list[str] = []

    def held(self, *args, **kwargs):
        if self == path:
            seen.append(threading.current_thread().name)
            raise PermissionError(13, "being used by another process", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", held)
    return seen


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture()
def clock(monkeypatch) -> _Clock:
    """A clock the settings module reads instead of the real one."""
    fake = _Clock()
    stand_in = SimpleNamespace(monotonic=fake.monotonic, strftime=time.strftime, gmtime=time.gmtime)
    monkeypatch.setattr(settings_mod, "time", stand_in)
    return fake


def _interval() -> float:
    return getattr(settings_mod, "_RELOAD_INTERVAL_S", 1.0)


def _settle(settings: ChannelSettings) -> None:
    """Wait for the re-read thread *settings* started, if any."""
    thread = getattr(settings, "_reload_thread", None)
    if thread is not None:
        thread.join(timeout=10)
        assert not thread.is_alive()


def _channels(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["channel_settings"]


def _asides(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.corrupt-*"))


def test_a_utf8_bom_file_loads_and_survives_the_next_update(path):
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(_STORED).encode("utf-8"))
    settings = ChannelSettings()
    assert settings.get("a.one") == {"muted": True}
    settings.update("c.three", muted=True)
    assert set(_channels(path)) == {"a.one", "b.two", "c.three", MONITOR_CHANNEL, "system.update"}
    assert _asides(path) == []


def test_a_read_error_only_at_boot_keeps_every_stored_mute(path, monkeypatch):
    path.write_text(json.dumps(_STORED), encoding="utf-8")
    real = Path.read_text

    def locked(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "being used by another process", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    settings = ChannelSettings()
    assert settings.all_settings() == {}
    monkeypatch.setattr(Path, "read_text", real)

    settings.update("c.three", muted=True)

    assert set(_channels(path)) == {"a.one", "b.two", "c.three", MONITOR_CHANNEL, "system.update"}
    assert settings.get("a.one") == {"muted": True}
    assert _asides(path) == []


def test_an_unparseable_file_is_kept_aside_and_the_update_still_lands(path, caplog):
    raw = b"\xff\xfe" + json.dumps(_STORED).encode("utf-16-le")
    path.write_bytes(raw)
    settings = ChannelSettings()
    assert settings.all_settings() == {}

    with caplog.at_level(logging.WARNING, logger="kiro_crew.notifications.settings"):
        entry = settings.update("c.three", muted=True)

    assert entry == {"muted": True}
    assert set(_channels(path)) == {"c.three", MONITOR_CHANNEL, "system.update"}
    asides = _asides(path)
    assert len(asides) == 1
    assert asides[0].read_bytes() == raw
    assert any(asides[0].name in record.getMessage() for record in caplog.records)

    settings.update("d.four", muted=True)
    assert len(_asides(path)) == 1


def test_a_missing_file_boots_with_defaults_and_the_first_update_creates_it(path):
    settings = ChannelSettings()
    assert not path.exists()
    settings.update("c.three", muted=True)
    assert set(_channels(path)) == {"c.three", MONITOR_CHANNEL, "system.update"}
    assert _asides(path) == []


def test_a_file_held_past_boot_keeps_its_mutes_once_released_with_no_update(
    path, monkeypatch, clock
):
    # The gateway's one long-lived instance must not deliver a muted channel as
    # unmuted after the holder lets go of the file.
    path.write_text(json.dumps(_STORED), encoding="utf-8")
    real = Path.read_text
    reads = _hold(monkeypatch, path)
    settings = ChannelSettings()
    boot_reads = len(reads)
    assert settings.get("a.one") == {}
    _settle(settings)
    monkeypatch.setattr(Path, "read_text", real)

    clock.now += _interval()
    settings.get("a.one")
    _settle(settings)

    assert settings.get("a.one") == {"muted": True}
    note = settings.apply({"channel": "a.one", "priority": "normal"})
    assert note["silenced"] is True and note["priority"] == "passive"
    assert settings.all_settings()["b.two"] == {"priority": "critical"}
    assert _asides(path) == []
    # Readers run on the event loop: every re-read after boot ran on the worker.
    assert set(reads[boot_reads:]) == {"notification-settings-reload"}


def test_a_held_file_is_read_again_at_most_once_per_interval(path, monkeypatch, clock):
    path.write_text(json.dumps(_STORED), encoding="utf-8")
    reads = _hold(monkeypatch, path)
    settings = ChannelSettings()
    boot_reads = len(reads)
    for _ in range(50):
        assert settings.get("a.one") == {}
        _settle(settings)
    assert len(reads) == boot_reads + 1

    clock.now += _interval()
    settings.get("a.one")
    _settle(settings)
    assert len(reads) == boot_reads + 2
