"""The memory store matches a key against the string entries of ``memory.semantic_keys`` only.

A config load keeps an entry of ``memory.semantic_keys`` that is not a string and leaves it
to the setting's reader, and the key check hands a pattern to ``fnmatch``, which takes
strings. Without the store's filter, a number, ``null``, boolean, list or object in the list
makes the check raise ``TypeError`` for a key no earlier pattern admits: a pattern listed
after it does not apply, and a key outside the patterns is not refused. These tests build the
store the way production does (``config=``), put such an entry before and after a pattern,
and read the pre-flight answer, a real write and a live config change. The control tests pass
without the filter: string entries admit and refuse by pattern, a blank or spaced entry
admits nothing, and the loaded config holds the entries as stored.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.vector_memory import SemanticRejectCode, VectorMemoryStore

NOT_STRINGS = [7, 1.5, None, True, ["zzz.*"], {"zzz.*": 1}]
IDS = ["integer", "float", "null", "boolean", "list", "object"]
REFUSAL = "Key must match an allowed prefix (pref.*, project.*, user.*, lesson.*, custom.*)"


def _config(entries: list) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.memory.semantic_keys = entries
    return cfg


def _check(store: VectorMemoryStore, key: str) -> tuple[SemanticRejectCode, str] | None:
    try:
        return store.validate_semantic(key, "v", 1.0, "user_explicit")
    except TypeError as exc:
        pytest.fail(f"the pre-flight check raised for {key!r}: {exc}")


@pytest.mark.parametrize("entry", NOT_STRINGS, ids=IDS)
def test_a_pattern_listed_after_an_entry_that_is_not_a_string_admits_its_keys(
    tmp_path: Path, opened, entry
) -> None:
    store = opened(
        VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config([entry, "custom.*"]))
    )
    assert _check(store, "custom.made_up") is None


@pytest.mark.parametrize("entry", NOT_STRINGS, ids=IDS)
def test_a_key_no_pattern_admits_is_refused_with_the_string_patterns_listed(
    tmp_path: Path, opened, entry
) -> None:
    store = opened(
        VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config(["custom.*", entry]))
    )
    assert _check(store, "zzz.made_up") == (SemanticRejectCode.ALLOWLIST, REFUSAL)


def test_a_write_under_a_pattern_listed_after_such_an_entry_is_stored(
    tmp_path: Path, opened
) -> None:
    store = opened(
        VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config([None, "custom.*"]))
    )
    store.init()
    assert store.set_semantic("custom.made_up", "kept", 1.0, "user_explicit") is None
    entry = store.get_semantic("custom.made_up")
    assert entry is not None and entry["value_json"] == '"kept"'


def test_a_live_config_change_that_brings_such_an_entry_matches_strings_only(
    tmp_path: Path, opened
) -> None:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config([])))
    store.reconfigure(_config([7, "custom.*"]))
    assert _check(store, "custom.made_up") is None
    assert _check(store, "zzz.made_up") == (SemanticRejectCode.ALLOWLIST, REFUSAL)


def test_control_string_entries_admit_and_refuse_by_pattern(tmp_path: Path, opened) -> None:
    store = opened(VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config(["custom.*"])))
    assert _check(store, "custom.made_up") is None
    assert _check(store, "zzz.made_up") == (SemanticRejectCode.ALLOWLIST, REFUSAL)


def test_control_a_blank_or_spaced_entry_admits_nothing(tmp_path: Path, opened) -> None:
    store = opened(
        VectorMemoryStore(db_path=tmp_path / "mem.db", config=_config(["", " custom.* "]))
    )
    refused = _check(store, "custom.made_up")
    assert refused is not None and refused[0] is SemanticRejectCode.ALLOWLIST


def test_control_the_loaded_config_keeps_the_entries_as_stored(tmp_path: Path) -> None:
    stored = [7, "custom.*", None]
    (tmp_path / "config.json").write_text(
        json.dumps({"memory": {"semantic_keys": stored}}), encoding="utf-8"
    )
    with (
        patch("kiro_crew.config.loader.config_path", return_value=tmp_path / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=tmp_path),
    ):
        cfg = KiroCrewConfig.load()
    assert cfg.memory.semantic_keys == stored
    assert cfg.to_dict()["memory"]["semantic_keys"] == stored
