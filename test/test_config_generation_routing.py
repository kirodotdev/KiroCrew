"""Config.json moves with the memory stores; its overlay and the data home do not."""

import json
import os
import stat
from pathlib import Path

import pytest

from kiro_crew.config import loader, loader_writeback
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config import write_provenance
from kiro_crew.config.paths import run_with_data_home


@pytest.fixture
def homes(tmp_path, monkeypatch):
    home = tmp_path / "crew"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text('{"layout":"old"}', encoding="utf-8")
    (home / "config.local.json").write_text('{"overlay":"local"}', encoding="utf-8")
    # Endorse before the switch: a stale endorsement is just as dangerous as a stale base.
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.adopt_unendorsed()
    parent = home / "memory-generation"
    parent.mkdir(mode=0o700, exist_ok=True)
    generation = parent / "active"
    generation.mkdir(mode=0o700)
    (generation / "config.json").write_text('{"layout":"active"}', encoding="utf-8")
    (generation / "config.local.json").write_text('{"overlay":"wrong"}', encoding="utf-8")
    return home, generation


@pytest.mark.parametrize("pending", [False, True])
def test_unpublished_parent_keeps_base_and_tls_probe_on_legacy(tmp_path, monkeypatch, pending):
    from kiro_crew import mcp_no_openssl

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_no_openssl, "_homes", lambda: [str(tmp_path)])
    parent = tmp_path / "memory-generation"
    parent.mkdir(mode=0o700)
    if pending:
        staged = parent / "pending"
        staged.mkdir(mode=0o700)
        (staged / "config.json").write_text('{"memory":{"embedding_provider":"ollama_http"}}')
    loader.update_config_locked(mutate=lambda _: {"layout": "legacy"}, stamp_meta=False)
    assert loader.config_path() == tmp_path / "config.json"
    assert loader.read_config_for_update() == {"layout": "legacy"}
    assert not mcp_no_openssl.ollama_selected()
    assert not (parent / "active").exists()


@pytest.mark.skipif(os.name != "posix", reason="descriptor-relative endorsement")
def test_publisher_stages_exact_config_endorsement(tmp_path):
    from kiro_crew.atomic_write import atomic_write_at
    from kiro_crew.platform_compat import pinned_directory

    parent = tmp_path / "memory-generation"
    parent.mkdir(mode=0o700)
    pending = parent / "pending"
    pending.mkdir(mode=0o700)
    text = '{"layout": "synthetic ☃"}\n'
    with pinned_directory(pending) as stage:
        with lp.endorsing_at(stage.fileno(), lp.LEAF_CONFIG, text):
            atomic_write_at(stage.fileno(), lp.LEAF_CONFIG, text, fsync=True, mode=0o600)
        assert lp.endorsed_copy_at(stage.fileno(), lp.LEAF_CONFIG) == text.encode("utf-8")
    base = pending / "config.json"
    endorsed = pending / "config-provenance/endorsed/config.json"
    assert endorsed.read_bytes() == base.read_bytes() == text.encode("utf-8")
    assert stat.S_IMODE(endorsed.stat().st_mode) == 0o600
    assert not endorsed.samefile(base)
    assert not (tmp_path / "config-provenance").exists()


def test_read_write_and_lock_follow_base_only(homes):
    home, generation = homes
    assert loader.config_dir() == home
    assert loader.config_local_path() == home / "config.local.json"
    assert loader.config_path() == generation / "config.json"
    assert loader.read_merged_config_files(loader.config_path(), loader.config_local_path()) == {
        "layout": "active",
        "overlay": "local",
    }

    def mutate(doc):
        assert doc == {"layout": "active"}
        assert (generation / "config.json.lock").is_file()
        return {**doc, "saved": True}

    loader.update_config_locked(mutate=mutate, stamp_meta=False)
    assert loader.read_config_for_update() == {"layout": "active", "saved": True}
    assert json.loads((home / "config.json").read_bytes()) == {"layout": "old"}
    assert not (home / "config.json.lock").exists()
    assert (home / "config.local.json").read_text() == '{"overlay":"local"}'
    assert loader_writeback._inside_data_home(loader.config_path())
    assert not loader_writeback._inside_data_home(home / "config.json")
    loader_writeback._write_migration_backup(loader.config_path())
    assert (generation / "config.json.bak").read_bytes() == loader.config_path().read_bytes()
    assert not (home / "config.json.bak").exists()


def test_pending_resolution_cannot_cross_generations(homes):
    from kiro_crew.dashboard.handlers.config_pending import _config_writer

    home, generation = homes
    base = generation / "config.json"
    retired_copy = home / lp.RECORD_DIR_LEAF / lp.ENDORSED_SUBDIR / lp.LEAF_CONFIG
    assert lp.leaf_for(home / "config.json") is None
    assert lp.leaf_for(base) == lp.LEAF_CONFIG
    assert lp.leaf_for(home / "config.local.json") == lp.LEAF_CONFIG_LOCAL
    assert lp.leaf_for(generation / "config.local.json") is None
    assert write_provenance.staging_hook(home / "config.json") is None
    assert str(base) in write_provenance.launcher_record()[2]
    assert str(home / "config.json") not in write_provenance.launcher_record()[2]
    lp.adopt_unendorsed()
    assert lp.endorsed_bytes(lp.LEAF_CONFIG) == base.read_bytes()
    assert retired_copy.read_text() == '{"layout":"old"}'
    base.write_text('{"layout":"edited"}', encoding="utf-8")
    (pending,) = lp.pending_changes()
    assert pending["leaf"] == lp.LEAF_CONFIG
    assert loader.read_config_for_update() == {"layout": "active"}
    _config_writer(lp.LEAF_CONFIG, True, pending["signature"])()
    assert loader.read_config_for_update()["layout"] == "edited"
    assert not lp.pending_changes()
    assert retired_copy.read_text() == '{"layout":"old"}'
    assert (home / "config.json").read_text() == '{"layout":"old"}'


def test_pinned_home_and_secondary_readers(homes, tmp_path, monkeypatch):
    from kiro_crew.knowledge import llm_pool

    home, generation = homes
    assert llm_pool._read_config() == {"layout": "active", "overlay": "local"}
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other"))
    observed: list[tuple[Path, Path]] = []
    run_with_data_home(home, lambda: observed.append((loader.config_path(), loader.env_path())))
    assert observed == [(generation / "config.json", home / ".env")]
    assert loader.config_path() == tmp_path / "other" / "config.json"


def test_inactive_reference_cannot_write_a_shadow(homes):
    home, generation = homes
    with pytest.raises(loader.ConfigWriteRefused, match="reload"):
        loader.update_config_locked(home / "config.json", mutate=lambda _: {})
    assert (generation / "config.json").read_text() == '{"layout":"active"}'
    assert (home / "config.json").read_text() == '{"layout":"old"}'
    assert not (home / "config.json.lock").exists()


def test_whole_snapshot_loaded_before_activation_cannot_replace_new_base(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    snapshot = loader.KiroCrewConfig.load()
    parent = tmp_path / "memory-generation"
    parent.mkdir(mode=0o700, exist_ok=True)
    generation = parent / "active"
    generation.mkdir(mode=0o700)
    base = generation / "config.json"
    base.write_text('{"layout":"active"}', encoding="utf-8")
    with pytest.raises(loader.ConfigWriteRefused, match="reload"):
        snapshot.save()
    assert base.read_text() == '{"layout":"active"}'


def test_pod_seed_pins_selected_config_not_workspace(homes):
    import os

    from kiro_crew import pinned_fs
    from kiro_crew.pod.runtime_home import _prepare_seeded_home_fd

    if os.name != "posix":
        pytest.skip("POSIX fd-relative pod seeding")
    home, generation = homes
    fd = os.open(home, pinned_fs.dir_flags())
    try:
        _prepare_seeded_home_fd(fd)
    finally:
        os.close(fd)
    assert json.loads((generation / "config.json").read_bytes())["layout"] == "active"
    assert json.loads((generation / "config.json").read_bytes())["tunnel"]["enabled"] is False
    assert (home / "workspace").is_dir()
    assert not (generation / "workspace").exists()
    assert json.loads((home / "config.json").read_bytes()) == {"layout": "old"}


def test_tls_preflight_never_relies_on_retired_embedder(homes):
    from kiro_crew import mcp_no_openssl

    assert mcp_no_openssl.ollama_selected()


def test_raw_reader_and_writer_refuse_alias_to_retired_config(homes, tmp_path):
    home, generation = homes
    alias = tmp_path / "retired-alias"
    alias.symlink_to(home / "config.json")
    for path in (home / "config.json", alias):
        with pytest.raises(RuntimeError, match="base configuration moved"):
            loader.read_merged_config_files(path)
        with pytest.raises(loader.ConfigWriteRefused):
            loader.write_config_atomically(path, {"overwrite": True})
    assert json.loads((generation / "config.json").read_bytes()) == {"layout": "active"}


def test_masked_or_incomplete_active_base_is_not_default_config(homes):
    _, generation = homes
    (generation / "config.json").unlink()
    with pytest.raises(RuntimeError, match="restored base configuration is unavailable"):
        loader.KiroCrewConfig.load()
