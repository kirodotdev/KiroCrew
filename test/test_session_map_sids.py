"""A Kiro Agent session map entry keeps the native session ids it held before, so they still find the key."""

from __future__ import annotations

import json

import pytest

from kiro_crew import session_map_sids
from kiro_crew.acp.provider_labels import PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS
from kiro_crew.session_map import SESSION_MAP_FILENAME, SessionMap

KAS = PROVIDER_LABEL_KAS


@pytest.fixture()
def session_map(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    return SessionMap()


def test_a_replaced_sid_is_kept_newest_first(session_map):
    for sid in ("s1", "s2", "s3"):
        session_map.set("dashboard:chat-1", sid, provider=KAS)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s3", "s2", "s1")}


def test_the_sid_a_clear_dropped_is_kept_when_the_next_one_lands(session_map):
    session_map.set("dashboard:chat-1", "before-rewind", provider=KAS)
    session_map.clear_sid("dashboard:chat-1")
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("before-rewind",)}
    session_map.set("dashboard:chat-1", "after-rewind", provider=KAS)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("after-rewind", "before-rewind")}


def test_mapping_the_same_sid_again_keeps_no_copy(session_map):
    session_map.set("dashboard:chat-1", "s1", provider=KAS)
    session_map.set("dashboard:chat-1", "s1", provider=KAS)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s1",)}


def test_a_sid_mapped_again_leaves_the_earlier_list(session_map):
    for sid in ("s1", "s2", "s1"):
        session_map.set("dashboard:chat-1", sid, provider=KAS)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s1", "s2")}


def test_only_the_newest_earlier_sids_are_kept(session_map):
    sids = [f"s{n}" for n in range(session_map_sids.MAX_PREVIOUS_SIDS + 3)]
    for sid in sids:
        session_map.set("dashboard:chat-1", sid, provider=KAS)
    kept = session_map.sids_by_key()["dashboard:chat-1"]
    assert kept == tuple(reversed(sids))[: session_map_sids.MAX_PREVIOUS_SIDS + 1]


def test_earlier_sids_survive_a_restart(tmp_path, monkeypatch, session_map):
    session_map.set("dashboard:chat-1", "s1", provider=KAS)
    session_map.set("dashboard:chat-1", "s2", provider=KAS)
    session_map.flush()
    assert SessionMap().sids_by_key() == {"dashboard:chat-1": ("s2", "s1")}


def test_a_key_with_no_sid_is_left_out(session_map):
    session_map.set_flag("dashboard:chat-1", "mirror_opt_out", True)
    session_map.set("dashboard:chat-2", "s1", provider=KAS)
    assert session_map.sids_by_key() == {"dashboard:chat-2": ("s1",)}


def test_an_entry_of_another_harness_keeps_no_earlier_sids(session_map):
    # Given: a chat whose kiro-cli session is mapped
    session_map.set("dashboard:chat-1", "s1", provider=PROVIDER_LABEL_DEFAULT)
    # When: its conversation moves to another session
    session_map.set("dashboard:chat-1", "s2", provider=PROVIDER_LABEL_DEFAULT)
    # Then: only the mapped id is kept, since no workflow run names a kiro-cli session
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s2",)}
    assert session_map_sids.PREVIOUS_SIDS_FIELD not in session_map._data["dashboard:chat-1"]


def test_a_kiro_agent_sid_is_kept_when_the_chat_moves_to_another_harness(session_map):
    # Given: a chat whose Kiro Agent session is mapped
    session_map.set("dashboard:chat-1", "kas-1", provider=KAS)
    # When: the chat moves to a kiro-cli session
    session_map.set("dashboard:chat-1", "cli-1", provider=PROVIDER_LABEL_DEFAULT)
    # Then: the Kiro Agent id stays, so a run it parented still finds the chat
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("cli-1", "kas-1")}


def test_a_saved_entry_whose_provider_is_not_a_string_is_replaced(tmp_path, monkeypatch):
    # Given: a map file whose entry has a valid id and a provider that is a list,
    # as a hand edit or a damaged file can leave it
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    (tmp_path / SESSION_MAP_FILENAME).write_text(
        json.dumps({"dashboard:chat-1": {"sid": "old-1", "provider": []}}), encoding="utf-8"
    )
    session_map = SessionMap()

    # When: the chat's next session is mapped
    session_map.set("dashboard:chat-1", "new-1", provider=KAS)
    session_map.flush()

    # Then: the new mapping is saved, and the old id is not kept as a Kiro Agent one
    assert SessionMap().sids_by_key() == {"dashboard:chat-1": ("new-1",)}
