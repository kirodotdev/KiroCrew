"""Only bound memory paths follow the restored generation."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import memory, memory_stores, security
from kiro_crew.config import loader
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory_paths import RetiredMemoryPath
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.vector_memory import VectorMemoryStore


def _publish(home: Path) -> Path:
    parent = home / "memory-generation"
    parent.mkdir(mode=0o700, exist_ok=True)
    root = parent / "active"
    root.mkdir(mode=0o700)
    (root / "config.json").write_text(json.dumps({"memory_stores": {"team": {}}}))
    return root


@pytest.mark.parametrize("pending", [False, True])
def test_unpublished_generation_keeps_legacy_store_paths(tmp_path, monkeypatch, pending):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    parent = tmp_path / "memory-generation"
    parent.mkdir(mode=0o700)
    if pending:
        (parent / "pending").mkdir(mode=0o700)
    assert memory_stores.resolve_store_path("default") == tmp_path / "memory.db"
    assert LessonStore().path == tmp_path / "lessons.jsonl"
    store = memory.MemoryStore()
    store.init()
    assert store.write_preferences("Legacy preferences\n")
    assert (tmp_path / "workspace/memory/preferences.md").read_text() == "Legacy preferences\n"
    assert not (parent / "active").exists()
    assert not (parent / "pending/workspace").exists()


def test_global_reads_writes_and_heartbeat_use_distinct_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    shadow = tmp_path / "workspace/memory/preferences.md"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("- before restore\n")
    (tmp_path / "lessons.jsonl").write_text("retired lessons\n")
    active = _publish(tmp_path)
    assert not memory.legacy_memory_present()
    store = memory.MemoryStore(workspace=loader.workspace_dir_for("default"))
    store.init()
    assert store.write_preferences("- after restore\n")
    assert memory.legacy_memory_present()
    # Both readers see the file the write went to. Compared by lines: on Windows the
    # snapshot reads the bytes as written and the other reader translates newlines.
    snapshot = store.markdown_snapshot()["preferences"]["content"]
    assert store.read_preferences().splitlines() == snapshot.splitlines() == ["- after restore"]
    assert store.read_preferences() == "- after restore\n"
    assert (active / "workspace/memory/preferences.md").read_text() == store.read_preferences()
    assert shadow.read_text() == "- before restore\n"
    assert (
        store._index_db
        == active / "memory_index.db"
        == memory_stores.memory_index_path_for("default")
    )
    assert store._index_db.is_file()
    assert memory.workspace_dir() == tmp_path / "workspace"
    for base in (None, tmp_path, tmp_path / "workspace", active, active / "workspace"):
        assert LessonStore(base_dir=base).path == active / "lessons.jsonl"
    LessonStore().save(Lesson("now", "Prefer covered tests", "preference"))
    assert [row.rule for row in LessonStore().load_all()] == ["Prefer covered tests"]
    assert (tmp_path / "lessons.jsonl").read_text() == "retired lessons\n"
    assert memory_stores.resolve_store_path("default") == active / "memory.db"
    db = VectorMemoryStore(db_path=tmp_path / "memory.db")
    db.init()
    try:
        assert db._db_path == active / "memory.db"
        assert not (tmp_path / "memory.db").exists()
    finally:
        db.close()


def test_named_and_custom_workspaces_keep_separate_targets(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    active = _publish(tmp_path)
    team = memory_stores.ensure_memory_store_dir("team")
    assert team == active / "memory_stores/team"
    assert memory_stores.resolve_store_path("team") == team / "memory.db"
    assert memory_stores.named_store_of_db(team / "memory.db") == "team"
    assert LessonStore(team).path == team / "lessons.jsonl"
    assert security.is_sensitive_path(str(team / "lessons.jsonl"))
    other = tmp_path / "custom-workspace"
    store = memory.MemoryStore(workspace=other)
    store.init()
    assert store._index_db == other / "memory_index.db"
    assert (other / "memory/preferences.md").is_file()
    assert LessonStore(other).path == other / "lessons.jsonl"


def test_stale_handles_cannot_use_old_data(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    docs, db, lessons = memory.MemoryStore(), VectorMemoryStore(), LessonStore()
    docs.init()
    db.init()
    try:
        root = _publish(tmp_path)
        with pytest.raises(RetiredMemoryPath):
            docs.read_preferences()
        with pytest.raises(RetiredMemoryPath):
            docs.write_preferences("ignored")
        with pytest.raises(RetiredMemoryPath):
            lessons.load_all()
        with pytest.raises(RetiredMemoryPath):
            lessons.save(Lesson("now", "ignored", "tool"))
        with pytest.raises(RetiredMemoryPath):
            db.db.execute("SELECT 1")
        retired = tmp_path / "memory_stores/team"
        for constructor in (LessonStore, memory.MemoryStore):
            with pytest.raises(RetiredMemoryPath):
                constructor(retired)
        with pytest.raises(RetiredMemoryPath):
            VectorMemoryStore(db_path=retired / "memory.db")
        with (
            pytest.raises(RetiredMemoryPath),
            memory_stores.memory_store_namespace_lock(retired.parent),
        ):
            pytest.fail("acquired retired lock")
        assert list(root.iterdir()) == [root / "config.json"]
    finally:
        db.close()


@pytest.mark.skipif(os.name != "posix", reason="requires symlinks and hardlinks")
def test_generation_ownership_does_not_authorize_document_aliases(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    root = _publish(tmp_path)
    store = memory.MemoryStore()
    store.init()
    file = root / "workspace/memory/preferences.md"
    file.unlink()
    os.link(root / "config.json", file)
    assert store.markdown_snapshot()["preferences"]["content"] == ""
    file.unlink()
    file.symlink_to(root / "config.json")
    assert store.markdown_snapshot()["preferences"]["content"] == ""
    with pytest.raises(OSError):
        store.read_preferences()
    (root / "memory_stores").symlink_to(tmp_path)
    with pytest.raises(memory_stores.UnknownMemoryStore, match="redirected"):
        memory_stores.memory_stores_root()


_GENERATION_CODE = ("kiro_crew.config.document_paths", "kiro_crew.memory_generation")

_READ_THE_CONFIG = """
import json, sys
from kiro_crew.config import loader, paths

config = loader.config_path()
loader.read_config_text(config)
loader.read_config_for_update(config)
paths.config_leaf_path(paths.peek_data_home(), "config.json")
print(json.dumps({"config": str(config), "loaded": [m for m in sys.argv[1:] if m in sys.modules]}))
"""


def _read_the_config_in_a_new_process(home: Path) -> dict:
    env = {**os.environ, "KIROCREW_HOME": str(home)}
    done = subprocess.run(
        [sys.executable, "-c", _READ_THE_CONFIG, *_GENERATION_CODE],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return json.loads(done.stdout.splitlines()[-1])


def test_a_home_that_never_loaded_memory_reads_its_config_without_the_generation_code(tmp_path):
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")

    seen = _read_the_config_in_a_new_process(tmp_path)

    assert Path(seen["config"]) == tmp_path / "config.json"
    assert seen["loaded"] == []


@pytest.mark.skipif(os.name != "posix", reason="a published generation is POSIX-only")
def test_a_home_with_a_generation_reads_its_config_through_the_generation_code(tmp_path):
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    root = _publish(tmp_path)

    seen = _read_the_config_in_a_new_process(tmp_path)

    assert Path(seen["config"]) == root / "config.json"
    assert sorted(seen["loaded"]) == sorted(_GENERATION_CODE)


def test_the_config_paths_and_the_generation_name_the_same_directory():
    from kiro_crew import memory_generation
    from kiro_crew.config import paths

    assert paths._MEMORY_GENERATION_DIR_NAME == memory_generation.PARENT


@pytest.mark.skipif(os.name != "posix", reason="a published generation is POSIX-only")
@pytest.mark.parametrize("shape", ["a file", "a link", "an empty directory"])
def test_a_generation_directory_that_is_not_a_published_one_is_never_read_as_absent(
    tmp_path, shape
):
    from kiro_crew.config import paths

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    parent = tmp_path / "memory-generation"
    if shape == "a file":
        parent.write_text("", encoding="utf-8")
    elif shape == "a link":
        parent.symlink_to(tmp_path / "elsewhere")
    else:
        parent.mkdir(mode=0o700)

    assert not paths._memory_generation_absent(tmp_path)
    if shape == "an empty directory":
        # No ``active`` below it: nothing was published, the home's own config answers.
        assert paths.base_config_path(tmp_path) == tmp_path / "config.json"
        assert not paths.is_retired_base(tmp_path / "config.json")
    else:
        with pytest.raises(ValueError, match="Unsafe memory generation directory"):
            paths.base_config_path(tmp_path)
