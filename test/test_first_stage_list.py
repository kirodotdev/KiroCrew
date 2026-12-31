"""The session list of a staged start: the whole gateway's own answer, or none."""

from __future__ import annotations

import json
import os
import string

import pytest
from test_short_list import NAMES, RULES, _file, _get, _home, _save_rows, _starting, _write_registry

from kiro_crew.dashboard import chat_folders, first_stage_list
from kiro_crew.dashboard import pinned_session_order as pso
from kiro_crew.dashboard import short_list, short_list_boot
from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard import slot_read_state
from kiro_crew.dashboard.folder_repository import FOLDERS_FILE
from kiro_crew.dashboard.owed_tabs import RESTORE_SLOT_BUDGET
from kiro_crew.dashboard.short_list_store import Saved
from kiro_crew.dashboard.slot_persistence import restore_inputs
from kiro_crew.dashboard.state import _normalize_slot_key

EPOCH = "2026-01-01T00:00:00+00:00"
UNREAD = "2026-01-02T08:00:09+00:00"
READ = "2026-01-02T09:00:00+00:00"


@pytest.fixture(autouse=True)
def _same_rules(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    _floor_monkeypatch.setattr(short_list, "_rules", lambda: RULES)
    _floor_monkeypatch.setattr(first_stage_list, "loaded_rules_marker", lambda: RULES)


def _left(tmp_path, monkeypatch, names=NAMES):
    """A home whose last gateway saved *names*, one of them pinned, and stopped in order."""
    state = _home(tmp_path, monkeypatch, names)
    rows = {name: {"title": f"saved {name}", "unread_ts": UNREAD} for name in names}
    rows[names[-1]]["pinned"] = True
    _save_rows(state, rows, vouched=True)
    # Saved long ago, so whatever a test does to the folder now shows in its time.
    os.utime(tmp_path / "sessions", (2_000_000, 2_000_000))
    _save_rows(state, rows, vouched=True)
    return state


async def _whole_answer(state) -> dict:
    """What the whole application says before its restore built anything."""
    await chat_folders.load_pinned_order_after_listen(state)
    await _starting(state)
    return (await _get(state))[1]


@pytest.mark.asyncio
async def test_it_is_the_answer_the_whole_gateway_gives_at_the_same_moment(tmp_path, monkeypatch):
    state = _left(tmp_path, monkeypatch)
    pso.save(pso.store_path(tmp_path), ["chat-9-gone", "chat-3-c"])
    pso.save(pso.manual_store_path(tmp_path), ["chat-2-b", "chat-1-a"])
    slot_read_state.save(slot_read_state.store_path(tmp_path), EPOCH, {"chat-2-b": READ})
    folders = [{"id": "f1", "name": "Work", "order": 0}]
    (tmp_path / FOLDERS_FILE).write_text(json.dumps(folders), encoding="utf-8")
    state._folders = folders

    found = first_stage_list.read()
    whole = await _whole_answer(state)

    assert found is not None and found.has_rows
    said = json.loads(found.body)
    assert {**said, "foldersGeneration": whole["foldersGeneration"]} == whole
    rows = {row["key"]: row for row in said["rows"]}
    # Every part of a row that is not in the saved file is there to compare.
    assert rows["chat-3-c"]["pin_rank"] == 1 and rows["chat-2-b"]["manual_rank"] == 0
    assert rows["chat-2-b"]["last_read_ts"] == READ
    assert said["folders"] == folders


@pytest.mark.asyncio
async def test_a_home_that_never_had_a_tab_has_an_empty_list(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, [])
    (tmp_path / "open_slots.json").unlink()
    found = first_stage_list.read()
    assert found is not None and not found.has_rows
    whole = await _whole_answer(state)
    assert {**json.loads(found.body), "foldersGeneration": whole["foldersGeneration"]} == whole


@pytest.mark.asyncio
async def test_a_tab_the_file_does_not_name_leaves_the_answer_partial(tmp_path, monkeypatch):
    state = _left(tmp_path, monkeypatch)
    _write_registry(tmp_path, [*NAMES, "chat-4-new"])
    found = first_stage_list.read()
    assert found is not None
    said = json.loads(found.body)
    assert said["partial"] is True and len(said["rows"]) == len(NAMES)
    whole = await _whole_answer(state)
    assert {row["key"] for row in said["rows"]} == {row["key"] for row in whole["rows"]}


@pytest.mark.parametrize(
    "registry",
    [
        "not json",
        "[]",
        '{"keys": "chat-1-a"}',
        '{"keys": ["chat-1-a", 7]}',
        '{"keys": ["dashboard:chat-1-a"]}',
        '{"keys": ["dashboard_chat-1-a"]}',
        '{"keys": ["Artifact: My Doc"]}',
        '{"keys": [""]}',
        json.dumps({"keys": ["a" * 5000]}),
    ],
)
def test_a_registry_this_build_did_not_write_is_the_whole_gateways(tmp_path, monkeypatch, registry):
    _left(tmp_path, monkeypatch)
    (tmp_path / "open_slots.json").write_text(registry, encoding="utf-8")
    assert first_stage_list.read() is None


def test_without_the_registry_the_generation_before_it_is_the_whole_gateways(tmp_path, monkeypatch):
    _left(tmp_path, monkeypatch)
    said = (tmp_path / "open_slots.json").read_text(encoding="utf-8")
    (tmp_path / "open_slots.json").unlink()
    (tmp_path / "open_slots.json.prev").write_text(said, encoding="utf-8")
    assert first_stage_list.read() is None


@pytest.mark.parametrize("change", ["moved", "other rules", "no file", "forged"])
def test_rows_that_may_not_stand_are_the_whole_gateways(tmp_path, monkeypatch, change):
    state = _left(tmp_path, monkeypatch)
    if change == "moved":
        (tmp_path / "sessions" / "one-more.jsonl").write_text("{}\n", encoding="utf-8")
    elif change == "other rules":
        monkeypatch.setattr(first_stage_list, "loaded_rules_marker", lambda: "the next build's")
    elif change == "no file":
        _file(state).unlink()
    else:
        _file(state).write_text('{"rows": 7}', encoding="utf-8")
    assert first_stage_list.read() is None


def test_an_unexpected_failure_is_no_answer(tmp_path, monkeypatch):
    _left(tmp_path, monkeypatch)

    def _broken(*_a, **_k):
        raise RuntimeError("anything")

    monkeypatch.setattr(store, "read", _broken)
    assert first_stage_list.read() is None


def test_it_shows_no_more_than_the_restore_budget_could(tmp_path, monkeypatch):
    _left(tmp_path, monkeypatch)
    monkeypatch.setattr(first_stage_list, "RESTORE_SLOT_BUDGET", 2)
    seen = []
    real = short_list_boot.unmoved

    def _spy(*args, **kwargs):
        seen.append(kwargs["budget"])
        return real(*args, **kwargs)

    monkeypatch.setattr(short_list_boot, "unmoved", _spy)
    found = first_stage_list.read()
    assert seen == [2] and found is not None
    assert json.loads(found.body)["partial"] is True


def test_the_names_spelled_here_are_the_restores_own():
    assert first_stage_list._OPEN_SLOTS_FILE == restore_inputs.OPEN_SLOTS_FILE
    assert first_stage_list._OPEN_SLOTS_PREV_FILE == restore_inputs.OPEN_SLOTS_PREV_FILE
    from kiro_crew.dashboard import slot_retention

    assert slot_retention.RESTORE_SLOT_BUDGET is RESTORE_SLOT_BUDGET


def test_a_key_read_as_written_is_one_the_gateway_leaves_as_it_is():
    longest = "a" * first_stage_list._KEY_MAX_CHARS
    names = ["chat-1-a", "Bot.x_1", "_", "-", ".", longest]
    names += [f"a{c}b" for c in string.printable]
    kept = [name for name in names if first_stage_list._as_written(name)]
    assert {"chat-1-a", "Bot.x_1", longest} <= set(kept)
    assert [_normalize_slot_key(name) for name in kept] == kept


def test_the_file_it_reads_holds_what_a_list_draws_and_nothing_else(tmp_path, monkeypatch):
    """A row somebody wrote into the file shows no field a list does not have."""
    state = _left(tmp_path, monkeypatch)
    path = _file(state)
    saved = store.read(path, RULES)
    entry = saved.rows["chat-1-a"]
    forged = entry._replace(row={**entry.row, "approval_mode": "yolo", "running": True})
    store.write(path, RULES, Saved({**saved.rows, "chat-1-a": forged}, saved.directory))
    found = first_stage_list.read()
    assert found is not None
    row = next(r for r in json.loads(found.body)["rows"] if r["key"] == "chat-1-a")
    assert "approval_mode" not in row and "running" not in row
