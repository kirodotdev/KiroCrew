"""``dashboard.view_facts``: the notes the prepared views share."""

from __future__ import annotations

import dataclasses
import json
import os
import types

import pytest

from kiro_crew import redaction_seams
from kiro_crew.config.loader import (
    KiroCrewConfig,
    _invalidate_config_cache,
    config_local_path,
    config_path,
)
from kiro_crew.dashboard import read_facts, view_facts
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.dashboard.view_facts import (
    note_config_writes,
    note_file,
    note_redaction,
    noted_config,
)
from kiro_crew.platform import build_default_context, set_context
from kiro_crew.testing.links import make_dir_link

#: A modification time no write in a test can give a file again.
OLD_NS = 1_700_000_000_000_000_000


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    """A home of its own with one config file."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = config_path()
    path.write_text(json.dumps({"timezone": "UTC"}), encoding="utf-8")
    os.utime(path, ns=(OLD_NS, OLD_NS))
    KiroCrewConfig.load()  # the first load of a home may write its one-time changes back
    _invalidate_config_cache()
    return path


def _noted() -> tuple[ReadFacts, KiroCrewConfig]:
    facts = ReadFacts()
    config = noted_config(facts, KiroCrewConfig.load)
    facts.seal()
    return facts, config


def test_the_config_holds_while_nobody_writes_it(config_file):
    facts, config = _noted()
    assert config.timezone == "UTC"
    assert facts.provable and facts.hold() and facts.hold_live()
    KiroCrewConfig.load()
    assert facts.hold() and facts.hold_live(), "a load is no write"
    assert _noted()[1] is config, "every kept answer holds the one object"


def test_an_edit_by_hand_is_found_by_the_check(config_file):
    facts, _config = _noted()
    edited = json.loads(config_file.read_text(encoding="utf-8")) | {"timezone": "CET"}
    config_file.write_text(json.dumps(edited), encoding="utf-8")
    assert facts.hold_live(), "nothing in this process wrote it"
    assert not facts.hold()
    assert _noted()[1].timezone == "CET"


def test_an_overlay_that_appears_is_found(config_file):
    facts, _config = _noted()
    config_local_path().write_text(json.dumps({"timezone": "CET"}), encoding="utf-8")
    assert not facts.hold()


def test_a_save_in_this_process_is_seen_from_memory(config_file):
    facts, _config = _noted()
    only_writes = ReadFacts()
    note_config_writes(only_writes)
    config = KiroCrewConfig.load()
    config.timezone = "CET"
    config.save()
    assert not facts.hold_live()
    assert not only_writes.hold_live()


def test_a_stand_in_for_the_loader_proves_nothing(config_file):
    """A test double may hand back one object and change it in memory."""
    double = types.SimpleNamespace(timezone="UTC")
    facts = ReadFacts()
    assert noted_config(facts, lambda: double) is double
    facts.seal()
    assert not facts.provable


def test_a_load_that_fell_back_to_defaults_proves_nothing(config_file):
    """What made the file unreadable is not in its stamp, so the answer is used once."""
    config_file.unlink()
    config_file.mkdir()
    facts, _config = _noted()
    assert not facts.provable


def _sealed(note) -> ReadFacts:
    facts = ReadFacts()
    note(facts)
    facts.seal()
    return facts


def test_a_changed_redaction_rule_ends_what_was_masked_with_it(monkeypatch):
    facts = _sealed(note_redaction)
    assert facts.hold_live()
    monkeypatch.setattr(redaction_seams, "generation", lambda: -1)
    assert not facts.hold_live()


def test_another_edition_ends_what_was_masked_with_its_rules(config_file):
    context = build_default_context(KiroCrewConfig.load())
    set_context(context)
    facts = _sealed(note_redaction)
    assert facts.hold_live()
    policy = type(context.credentials)()
    try:
        set_context(dataclasses.replace(context, credentials=policy))
        assert not facts.hold_live()
    finally:
        set_context(context)


def test_an_edition_that_cannot_be_composed_is_noted_as_missing(monkeypatch):
    """The masks run the built-in rules then, and the edition's appearance is a change."""

    def fails():
        raise RuntimeError("no edition")

    with monkeypatch.context() as patch:
        patch.setattr(view_facts, "current_context", fails)
        facts = _sealed(note_redaction)
        assert facts.hold_live()
    assert not facts.hold_live()


@pytest.fixture
def note(tmp_path, monkeypatch):
    """One file two folders below *tmp_path*, and the facts that note it."""
    monkeypatch.setattr(read_facts, "SETTLE_NS", 0)
    path = tmp_path / "records" / "kind" / "one.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")

    def noted() -> ReadFacts:
        facts = ReadFacts()
        assert note_file(facts, tmp_path, "records", "kind", "one.json") == str(path)
        facts.seal()
        return facts

    return types.SimpleNamespace(path=path, root=tmp_path, noted=noted)


def test_a_missing_file_is_noted_until_it_appears(note):
    note.path.unlink()
    note.path.parent.rmdir()
    facts = note.noted()
    assert facts.provable and facts.hold()
    note.path.parent.mkdir()
    assert not facts.hold(), "the folder is a step that was missing"


@pytest.mark.parametrize("link", ["records", "records/kind"])
def test_a_folder_that_becomes_a_link_to_the_same_files_is_a_change(note, link):
    """Its reader refuses a link there, whatever the link leads to."""
    facts = note.noted()
    folder = note.root / link
    folder.rename(note.root / "moved")  # rename-ok: the test swap
    make_dir_link(folder, note.root / "moved")
    assert note.path.read_text(encoding="utf-8") == "{}"
    assert not facts.hold()
