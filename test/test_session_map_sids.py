"""A session map entry keeps the native session ids it held before, so they still find the key."""

from __future__ import annotations

import pytest

from kiro_crew import session_map_sids
from kiro_crew.session_map import SessionMap


@pytest.fixture()
def session_map(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    return SessionMap()


def test_a_replaced_sid_is_kept_newest_first(session_map):
    for sid in ("s1", "s2", "s3"):
        session_map.set("dashboard:chat-1", sid)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s3", "s2", "s1")}


def test_the_sid_a_clear_dropped_is_kept_when_the_next_one_lands(session_map):
    session_map.set("dashboard:chat-1", "before-rewind")
    session_map.clear_sid("dashboard:chat-1")
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("before-rewind",)}
    session_map.set("dashboard:chat-1", "after-rewind")
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("after-rewind", "before-rewind")}


def test_mapping_the_same_sid_again_keeps_no_copy(session_map):
    session_map.set("dashboard:chat-1", "s1")
    session_map.set("dashboard:chat-1", "s1")
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s1",)}


def test_a_sid_mapped_again_leaves_the_earlier_list(session_map):
    for sid in ("s1", "s2", "s1"):
        session_map.set("dashboard:chat-1", sid)
    assert session_map.sids_by_key() == {"dashboard:chat-1": ("s1", "s2")}


def test_only_the_newest_earlier_sids_are_kept(session_map):
    sids = [f"s{n}" for n in range(session_map_sids.MAX_PREVIOUS_SIDS + 3)]
    for sid in sids:
        session_map.set("dashboard:chat-1", sid)
    kept = session_map.sids_by_key()["dashboard:chat-1"]
    assert kept == tuple(reversed(sids))[: session_map_sids.MAX_PREVIOUS_SIDS + 1]


def test_earlier_sids_survive_a_restart(tmp_path, monkeypatch, session_map):
    session_map.set("dashboard:chat-1", "s1")
    session_map.set("dashboard:chat-1", "s2")
    session_map.flush()
    assert SessionMap().sids_by_key() == {"dashboard:chat-1": ("s2", "s1")}


def test_a_key_with_no_sid_is_left_out(session_map):
    session_map.set_flag("dashboard:chat-1", "mirror_opt_out", True)
    session_map.set("dashboard:chat-2", "s1")
    assert session_map.sids_by_key() == {"dashboard:chat-2": ("s1",)}
