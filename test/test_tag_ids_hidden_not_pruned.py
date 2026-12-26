"""A tag id the vocabulary does not list is hidden, never pruned for good.

A restored or stale ``tags.json`` must not strip an unlisted id from a chat's
metadata line for good: the id stays on disk and shows again once the vocabulary
lists it.
"""

from __future__ import annotations

import json

import pytest
from chat_test_helpers import _make_state
from test_slot_metadata_codec import _read_back, _slot_folds, _state

from kiro_crew.dashboard.slot_persistence import metadata_codec as codec


def _line(slot, *, merge: bool = False) -> dict:
    return json.loads(json.dumps(codec.encode(slot, merge=merge, folds=_slot_folds(slot))))


def test_an_unlisted_id_is_hidden_on_load_and_written_back_on_save(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    source = state.get_or_create_slot("src")
    source.tags = ["t1", "t-restored"]
    saved = _line(source)

    # This host's vocabulary lists t1 but not the restored tag.
    state._tags = [{"id": "t1"}]
    fresh, _, _ = _read_back(state, saved, codec.RESTORE, name="fresh")

    assert fresh.tags == ["t1"]
    for merge in (False, True):
        assert _line(fresh, merge=merge)["tags"] == ["t1", "t-restored"]

    # Once the vocabulary lists it again, the next load shows it.
    state._tags = [{"id": "t1"}, {"id": "t-restored"}]
    back, _, _ = _read_back(state, _line(fresh), codec.RESTORE, name="back")
    assert back.tags == ["t1", "t-restored"]


def test_a_chat_whose_every_tag_is_unlisted_still_saves_them(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    source = state.get_or_create_slot("src")
    source.tags = ["t-restored"]
    saved = _line(source)

    state._tags = []
    fresh, _, _ = _read_back(state, saved, codec.RESTORE, name="fresh")

    assert fresh.tags == []
    assert _line(fresh)["tags"] == ["t-restored"]


@pytest.mark.parametrize("snapshot", [False, True])
@pytest.mark.parametrize("first_ids", [["t1", "hidden-a"], ["t1"], "malformed"])
def test_duplicate_column_ids_keep_their_own_hidden_tags(
    tmp_path, monkeypatch, snapshot, first_ids
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    (tmp_path / "tags.json").write_text(
        json.dumps([{"id": "t1", "name": "Known", "status": False}]), encoding="utf-8"
    )
    columns = [
        {"id": "same", "name": "First", "tag_ids": first_ids, "order": 0},
        {"id": "same", "name": "Second", "tag_ids": ["t1", "hidden-b"], "order": 1},
    ]
    path = tmp_path / "tag_boards.json"
    path.write_text(json.dumps(columns), encoding="utf-8")
    state = _make_state(tmp_path)
    state.load_tags()

    expected_shown = [
        {**columns[0], "tag_ids": ["t1"] if isinstance(first_ids, list) else first_ids},
        {**columns[1], "tag_ids": ["t1"]},
    ]
    assert state._tag_boards == expected_shown
    if snapshot:
        state.save_tag_boards_snapshot([dict(col) for col in state._tag_boards])
    else:
        state.save_tag_boards()

    assert json.loads(path.read_text(encoding="utf-8")) == columns
    assert state._tag_boards == expected_shown


def test_split_keeps_order_drops_junk_and_hides_nothing_when_unknown():
    from kiro_crew.dashboard.tag_vocabulary_read import split_tag_ids

    raw = ["a", "x", 3, "", "a", "y"]
    assert split_tag_ids(raw, frozenset({"a"})) == (["a"], ["x", "y"])
    assert split_tag_ids(raw, None) == (["a", "x", "y"], [])
    assert split_tag_ids("not a list", frozenset()) == ([], [])
