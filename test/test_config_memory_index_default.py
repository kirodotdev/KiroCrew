"""The memory index is on by default, and an upgraded install gets it once.

Builds before 0.16 wrote every default into ``config.json``, so an upgraded
install stores ``memory.index.mode: "off"`` that nobody chose. That ``off`` is an
auto-adopting ``SUPERSEDED_DEFAULTS`` row: the first load removes it once, records
it in the adoption ledger, and from then on an ``off`` is the person's own choice
and stays. A file a 0.16+ build wrote, a hand-written one, an acknowledged value
and ``config.local.json`` are never changed, and a write that cannot land leaves
the file for the next load without failing this one.
"""

from __future__ import annotations

import json
import logging
import sys
from unittest import mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_config_patch import _make_app, _patch, _windows_exec_close_ack

from kiro_crew.config import loader as L
from kiro_crew.config import loader_document, loader_pipeline
from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import MemoryIndexConfig

KEY = "memory.index.mode"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Aim config.json, its overlay and the adoption ledger at *tmp_path*."""
    monkeypatch.setattr(L, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return tmp_path


def _older_config(mode: object = "off", stamp: str = "0.15.0") -> dict:
    return {
        "meta": {"lastTouchedVersion": stamp, "lastTouchedAt": "2026-12-01T00:00:00+00:00"},
        "memory": {"index": {"mode": mode, "backend": "local", "exact_rows": 20000}},
        "auto_update": True,
    }


def _write(home, data: dict, name: str = "config.json") -> None:
    (home / name).write_text(json.dumps(data), encoding="utf-8")
    L._invalidate_config_cache()


def _on_disk(home) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def test_the_default_is_on_and_off_still_turns_it_off():
    assert MemoryIndexConfig().mode == "on"
    assert MemoryIndexConfig.from_raw(None).mode == "on"
    assert MemoryIndexConfig.from_raw({}).mode == "on"
    assert MemoryIndexConfig.from_raw({"mode": "sideways"}).mode == "on"
    assert MemoryIndexConfig.from_raw({"mode": "off"}).mode == "off"
    assert MemoryIndexConfig.from_raw({"mode": "shadow"}).mode == "shadow"


def test_the_row_is_drift_that_doctor_and_config_defaults_report(home):
    drifted = SD.superseded_default_drift(_older_config(), acked={})
    assert [entry.dotted_key for entry in drifted] == [KEY]
    assert SD.auto_adoptable(_older_config(), acked={}, adopted={})[0].dotted_key == KEY
    assert SD.superseded_default_drift(_older_config("off", "0.16.0"), acked={}) == []


def test_an_older_stored_off_is_removed_once_and_the_index_runs(home, caplog):
    _write(home, _older_config())

    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()

    assert cfg.memory.index.mode == "on", "this very load must already run the new default"
    stored = _on_disk(home)
    assert "mode" not in stored["memory"]["index"]
    assert stored["memory"]["index"]["exact_rows"] == 20000, "only the one key is touched"
    assert stored["auto_update"] is True
    assert SD.adopted_superseded() == {KEY: "off"}
    notices = [r for r in caplog.records if f"adopted current default for {KEY}" in r.getMessage()]
    assert len(notices) == 1
    assert f"kirocrew config set {KEY} off" in notices[0].getMessage()


def test_an_off_set_after_the_adoption_stays_off(home):
    _write(home, _older_config())
    KiroCrewConfig.load()

    stored = _on_disk(home)
    stored["meta"]["lastTouchedVersion"] = "0.15.0"  # even under an older stamp
    stored.setdefault("memory", {}).setdefault("index", {})["mode"] = "off"
    _write(home, stored)

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_an_off_a_current_build_wrote_is_a_choice(home):
    _write(home, _older_config("off", "0.16.0"))
    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_a_hand_written_off_with_no_build_stamp_is_a_choice(home):
    _write(home, {"memory": {"index": {"mode": "off"}}})

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_an_acknowledged_off_is_kept(home):
    """``--keep``, a Settings save or ``config set`` acks the value before any load."""
    _write(home, _older_config())
    assert SD.ack_explicit_write(KEY, "off")

    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_shadow_and_on_are_left_as_stored(home):
    _write(home, _older_config("shadow"))
    assert KiroCrewConfig.load().memory.index.mode == "shadow"
    assert _on_disk(home)["memory"]["index"]["mode"] == "shadow"


def test_an_off_in_config_local_json_is_the_owners_and_still_runs(home):
    _write(home, _older_config())
    overlay = {"memory": {"index": {"mode": "off"}}}
    _write(home, overlay, name="config.local.json")

    assert KiroCrewConfig.load().memory.index.mode == "off"
    local = json.loads((home / "config.local.json").read_text(encoding="utf-8"))
    assert local == overlay, "the overlay is never rewritten"


def test_cached_load_keeps_overlay_off_after_failed_write(home, monkeypatch):
    _write(home, _older_config())
    _write(home, {"memory": {"index": {"mode": "off"}}}, name="config.local.json")

    with monkeypatch.context() as patch:
        patch.setattr(L, "_persist_config_migration", lambda *a, **k: False)
        assert KiroCrewConfig.load().memory.index.mode == "off"

    reads: list[bool] = []
    real_read = loader_pipeline.read_config_document

    def _recording_read():
        doc = real_read()
        reads.append(doc.disk_read)
        return doc

    monkeypatch.setattr(loader_pipeline, "read_config_document", _recording_read)
    for _ in range(3):
        assert KiroCrewConfig.load().memory.index.mode == "off"
    assert "mode" not in _on_disk(home)["memory"]["index"], "the retry adopted on disk"
    assert reads[0] is True and reads[-1] is False, reads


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

    # The file is unchanged, so only a dropped cache lets this load decide again.
    assert KiroCrewConfig.load().memory.index.mode == "on"
    assert "mode" not in _on_disk(home)["memory"]["index"]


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
def test_an_off_a_release_saves_on_a_fresh_home_before_any_load_is_kept(
    home, monkeypatch, save_off
):
    """A 0.16.0 release stamps what it writes as after the change: its stamp keeps it."""
    monkeypatch.setattr(loader_document, "__version__", "0.16.0")
    assert not (home / "config.json").exists()

    save_off(home)

    stamp = _on_disk(home)["meta"]["lastTouchedVersion"]
    assert not SD._written_before_memory_index_on(_on_disk(home)), stamp
    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def _cli(home, *argv: str) -> None:
    """Run ``kirocrew <argv>`` through the real entry point against *home*."""
    from kiro_crew.cli import main

    with (
        mock.patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        mock.patch(
            "kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"
        ),
        mock.patch("kiro_crew.cli_config.sel"),
        mock.patch.object(sys, "argv", ["kirocrew", *argv]),
    ):
        main()
    L._invalidate_config_cache()


def test_config_set_off_on_a_fresh_pre_release_home_is_kept(home, monkeypatch):
    """A nightly stamps as before the change, so only the ack keeps this ``off``."""
    monkeypatch.setattr(loader_document, "__version__", "0.16.0.dev20261203120000")

    _cli(home, "config", "set", KEY, "off")

    assert SD._written_before_memory_index_on(_on_disk(home)), "the stamp alone would not keep it"
    assert SD.acked_superseded().get(KEY) == "off"  # Windows also acks its exec row
    assert KiroCrewConfig.load().memory.index.mode == "off"
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"


def test_config_defaults_keep_keeps_the_stored_off_before_any_load(home):
    """The command's own boot load must not adopt the value ``--keep`` names."""
    _write(home, _older_config())

    _cli(home, "config", "defaults", "--keep", KEY)

    assert _on_disk(home)["memory"]["index"]["mode"] == "off"
    assert SD.acked_superseded().get(KEY) == "off"  # Windows also acks its exec row
    assert SD.adopted_superseded() == {}
    assert KiroCrewConfig.load().memory.index.mode == "off"


def test_the_meta_refresh_keeps_the_old_stamp_while_the_adoption_is_due(home):
    _write(home, _older_config())
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(L, "_persist_config_migration", _deferred)
        assert KiroCrewConfig.load().memory.index.mode == "off"

    assert L.refresh_config_meta_stamp() is False, "the old stamp is the adoption's proof"
    assert _on_disk(home)["meta"]["lastTouchedVersion"] == "0.15.0"

    assert KiroCrewConfig.load().memory.index.mode == "on"
    assert "mode" not in _on_disk(home)["memory"]["index"]


_BEFORE = [
    "0.9.1",
    "0.15.3",
    "0.16.0.dev20261203120000",
    "0.16.0-nightly.20261203t120000",
    "0.16.0rc4",
    "0.16.0-insider.4",
    "0.16.0-rc.2",
]
_AFTER = ["0.16.0", "0.16.0.7", "0.16.1", "0.17.0-insider.1", "1.0.0", "", "0.16", "garbage"]


@pytest.mark.parametrize("stamp", _BEFORE + _AFTER)
def test_every_0_16_0_pre_release_counts_as_before_the_change(stamp):
    data = {"meta": {"lastTouchedVersion": stamp}}
    assert SD._written_before_memory_index_on(data) is (stamp in _BEFORE)


@pytest.mark.parametrize(
    ("stamp", "before"),
    [("0.14.9", True), ("0.15.0rc1", False), ("0.15.0-insider.1", False), ("0.15.0", False)],
)
def test_the_0_15_row_still_compares_major_and_minor_only(stamp, before):
    assert SD._written_before_default_sharing({"meta": {"lastTouchedVersion": stamp}}) is before


@pytest.mark.asyncio
async def test_a_settings_save_of_a_whole_section_acks_the_keys_inside_it(home, monkeypatch):
    """``memory.index.mode`` arrives as a child of the section the save names.

    No curated section holds an auto-adopting row today, so the test lists one.
    """
    from kiro_crew.dashboard.handlers import core_config_schema

    _write(home, _older_config())
    monkeypatch.setitem(
        core_config_schema._EDITABLE_CONFIG,
        "memory.index",
        {"type": "dict", "keys": {"mode": {"type": "str", "max_len": 16}}},
    )
    async with TestClient(TestServer(_make_app())) as client:
        resp = await _patch(client, "memory.index", {"mode": "off"})
        assert resp.status == 200, await resp.text()

    assert SD.acked_superseded() == {KEY: "off", **_windows_exec_close_ack(L)}
    assert KiroCrewConfig.load().memory.index.mode == "off"


def test_adopting_another_key_by_name_still_turns_the_index_on(home):
    """``--adopt`` writes and restamps the file, so its boot load adopts first."""
    older = _older_config()
    older["instances"] = {"warm_set_cap": 5}  # a report-only row, adopted only by name
    _write(home, older)

    _cli(home, "config", "defaults", "--adopt", "instances.warm_set_cap")

    assert "warm_set_cap" not in _on_disk(home).get("instances", {})
    assert KiroCrewConfig.load().memory.index.mode == "on"
    assert "mode" not in _on_disk(home)["memory"]["index"]


def test_adopting_the_row_by_name_reports_it_adopted(home, capsys):
    """The boot load adopts it first; the command then says so instead of failing."""
    _write(home, _older_config())

    _cli(home, "config", "defaults", "--adopt", KEY)

    assert "mode" not in _on_disk(home)["memory"]["index"]
    assert SD.adopted_superseded() == {KEY: "off"}
    out = capsys.readouterr()
    assert KEY in out.out and "Not holding" not in out.err


def test_adopt_by_name_acts_on_an_off_restored_after_an_earlier_adoption(home):
    """The ledger remembers the first adoption; a stored off again is still drift."""
    _write(home, _older_config())
    KiroCrewConfig.load()  # adopts once
    stored = _on_disk(home)
    stored["meta"]["lastTouchedVersion"] = "0.15.0"
    stored["memory"]["index"]["mode"] = "off"
    _write(home, stored)

    _cli(home, "config", "defaults", "--adopt", KEY)

    assert "mode" not in _on_disk(home)["memory"]["index"]


def test_adopt_by_name_refuses_a_chosen_off_the_ledger_remembers(home, capsys):
    """Adopted once, then set off again by a 0.16 build: that off is not drift, so
    --adopt refuses it instead of reporting a removal that did not happen."""
    _write(home, _older_config())
    KiroCrewConfig.load()  # adopts once
    stored = _on_disk(home)
    stored["meta"]["lastTouchedVersion"] = "0.16.0"
    stored["memory"]["index"]["mode"] = "off"
    _write(home, stored)

    with pytest.raises(SystemExit) as exit_info:
        _cli(home, "config", "defaults", "--adopt", KEY)

    assert exit_info.value.code == 1
    assert "Not holding" in capsys.readouterr().err
    assert _on_disk(home)["memory"]["index"]["mode"] == "off"
