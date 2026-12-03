"""The memory index is on by default, and an upgraded install gets it once.

Builds before the change wrote every default into ``config.json``, so an upgraded
install stores ``memory.index.mode: "off"`` that nobody chose. The first load of a
build with the new default removes that one key, writes a marker, and from then on
an ``off`` is the person's own choice and stays. Nothing else in the file changes,
``config.local.json`` is never rewritten, and a write that cannot land leaves the
file and the marker for the next load without failing this one.
"""

from __future__ import annotations

import json
import logging

import pytest

from kiro_crew.config import loader as L
from kiro_crew.config import migration as M
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import MemoryIndexConfig


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Aim config.json, its overlay and the markers at *tmp_path*."""
    monkeypatch.setattr(L, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return tmp_path


def _older_config(mode: object = "off") -> dict:
    return {
        "meta": {"lastTouchedVersion": "0.15.0", "lastTouchedAt": "2026-12-01T00:00:00+00:00"},
        "memory": {"index": {"mode": mode, "backend": "local", "exact_rows": 20000}},
        "auto_update": True,
    }


def _write(home, data: dict, name: str = "config.json") -> None:
    (home / name).write_text(json.dumps(data), encoding="utf-8")
    L._invalidate_config_cache()


def _on_disk(home) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def _marker(home):
    return home / M.MEMORY_INDEX_DEFAULT_MARKER


def test_the_default_is_on_and_off_still_turns_it_off():
    assert MemoryIndexConfig().mode == "on"
    assert MemoryIndexConfig.from_raw(None).mode == "on"
    assert MemoryIndexConfig.from_raw({}).mode == "on"
    assert MemoryIndexConfig.from_raw({"mode": "sideways"}).mode == "on"
    assert MemoryIndexConfig.from_raw({"mode": "off"}).mode == "off"
    assert MemoryIndexConfig.from_raw({"mode": "shadow"}).mode == "shadow"


def test_an_older_stored_off_is_removed_once_and_the_index_runs(home, caplog):
    _write(home, _older_config())

    with caplog.at_level(logging.INFO, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()

    assert cfg.memory.index.mode == "on", "this very load must already run the new default"
    stored = _on_disk(home)
    assert "mode" not in stored["memory"]["index"]
    assert stored["memory"]["index"]["exact_rows"] == 20000, "only the one key is touched"
    assert stored["auto_update"] is True
    assert json.loads(_marker(home).read_text(encoding="utf-8"))["turned_on"] is True
    notices = [r for r in caplog.records if "memory index is now on" in r.getMessage()]
    assert len(notices) == 1 and notices[0].levelno == logging.INFO


def test_an_off_set_after_the_migration_stays_off(home):
    _write(home, _older_config())
    KiroCrewConfig.load()
    assert _marker(home).exists()

    stored = _on_disk(home)
    stored.setdefault("memory", {}).setdefault("index", {})["mode"] = "off"
    _write(home, stored)

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_a_fresh_home_writes_the_marker_so_a_later_off_is_kept(home):
    _write(home, {"auto_update": True})
    assert KiroCrewConfig.load().memory.index.mode == "on"
    assert json.loads(_marker(home).read_text(encoding="utf-8"))["turned_on"] is False

    _write(home, {"auto_update": True, "memory": {"index": {"mode": "off"}}})
    assert KiroCrewConfig.load().memory.index.mode == "off"


def test_shadow_and_on_are_left_as_stored(home):
    _write(home, _older_config("shadow"))
    assert KiroCrewConfig.load().memory.index.mode == "shadow"
    assert _on_disk(home)["memory"]["index"]["mode"] == "shadow"


def test_an_off_in_config_local_json_is_the_owners_and_is_never_touched(home):
    _write(home, _older_config())
    _write(home, {"memory": {"index": {"mode": "off"}}}, name="config.local.json")

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_cached_load_keeps_overlay_off_after_failed_write(home, monkeypatch):
    _write(home, _older_config())
    _write(home, {"memory": {"index": {"mode": "off"}}}, name="config.local.json")

    with monkeypatch.context() as patch:
        patch.setattr(L, "_persist_config_migration", lambda *a, **k: False)
        assert KiroCrewConfig.load().memory.index.mode == "off"
    assert not _marker(home).exists()

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert not _marker(home).exists()


def _deferred(*_args, **_kwargs):
    """A contended lock: ``_persist_config_migration`` declines and writes nothing."""
    return False


def _failed(*_args, **_kwargs):
    raise OSError("disk full")


@pytest.mark.parametrize("persist", [_deferred, _failed], ids=["deferred", "failed"])
def test_a_write_that_cannot_land_keeps_the_stored_off_and_retries_next_load(home, persist):
    _write(home, _older_config())

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(L, "_persist_config_migration", persist)
        cfg = KiroCrewConfig.load()

    assert cfg.memory.index.mode == "off", "memory never runs ahead of the stored document"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"
    assert not _marker(home).exists(), "without the strip on disk the marker must wait"

    # The file is unchanged, so only a dropped cache lets this load decide again.
    assert KiroCrewConfig.load().memory.index.mode == "on"
    assert "mode" not in _on_disk(home)["memory"]["index"]
    assert json.loads(_marker(home).read_text(encoding="utf-8"))["turned_on"] is True


def _set_off_locked(home) -> None:
    def _mutate(current: dict) -> dict:
        current.setdefault("memory", {}).setdefault("index", {})["mode"] = "off"
        return current

    L.update_config_locked(home / "config.json", mutate=_mutate)


def _set_off_saved(home) -> None:
    cfg = KiroCrewConfig()
    cfg.memory.index.mode = "off"
    cfg.save()


@pytest.mark.parametrize("save_off", [_set_off_locked, _set_off_saved], ids=["locked", "save"])
def test_an_off_saved_on_a_fresh_home_before_any_load_is_kept(home, save_off):
    assert not (home / "config.json").exists() and not _marker(home).exists()

    save_off(home)

    assert M.written_by_a_build(_on_disk(home)), "the first write carries this build's stamp"
    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"
    assert json.loads(_marker(home).read_text(encoding="utf-8"))["turned_on"] is False


def test_a_write_over_an_existing_config_writes_no_marker(home):
    _write(home, _older_config())

    _set_off_locked(home)

    assert not _marker(home).exists(), "an existing file may still hold an older build's off"


def test_a_hand_written_off_with_no_build_stamp_is_a_choice(home):
    _write(home, {"memory": {"index": {"mode": "off"}}})

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"
