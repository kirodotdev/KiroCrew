"""Event watches on disk: owner-only, never read as empty when damaged."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat, sandbox_leaves, webhooks
from kiro_crew.event_watch.engine import WatchState
from kiro_crew.event_watch.store import MAX_WATCHES, WatchStore


def _create(store: WatchStore, label: str = "w") -> dict:
    return store.create(
        label=label,
        source="file",
        params={"path": "/x"},
        target={"kind": "chat", "id": "chat-1"},
        instruction="",
        interval=60,
    )


def test_a_watch_and_its_memory_survive_a_new_store_object(tmp_path: Path) -> None:
    row = _create(WatchStore(tmp_path))
    WatchStore(tmp_path).save_state(row, WatchState(baseline=True, cursor="c", seen=["k"]))
    again = WatchStore(tmp_path)
    assert again.get(row["id"]) == row
    assert again.load_state(row["id"]) == WatchState(baseline=True, cursor="c", seen=["k"])


def test_deleting_a_watch_takes_its_memory_and_a_late_save_does_not_bring_it_back(
    tmp_path: Path,
) -> None:
    store = WatchStore(tmp_path)
    row = _create(store)
    store.save_state(row, WatchState(baseline=True))
    assert store.delete(row["id"])
    store.save_state(row, WatchState(baseline=True))
    assert not list(tmp_path.rglob("wat_*"))
    assert not store.delete(row["id"])


@pytest.mark.parametrize("ended", ["", "deleted", "off and on"])
def test_a_change_to_the_memory_starts_from_what_is_stored(tmp_path: Path, ended: str) -> None:
    store = WatchStore(tmp_path)
    row = _create(store)
    store.save_state(row, WatchState(baseline=True, seen=["k"]))
    if ended == "deleted":
        store.delete(row["id"])
    elif ended:
        store.update(row["id"], enabled=False)
        store.update(row["id"], enabled=True)
    store.change_state(row, lambda saved: replace(saved, failures=2))
    assert store.load_state(row["id"]).failures == (0 if ended else 2)
    assert store.load_state(row["id"]).baseline is (ended != "deleted")


def test_two_cuts_never_have_one_stamp(tmp_path: Path, monkeypatch) -> None:
    store = WatchStore(tmp_path)
    row = _create(store)
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: 1000.0))
    stamps = [store.update(row["id"], enabled=False)["cut_at"] for _ in range(3)]
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: 10.0))
    stamps.append(store.update(row["id"], enabled=False)["cut_at"])
    assert stamps == sorted(set(stamps)) and len(stamps) == 4


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX file modes")
def test_the_files_are_the_owners_alone(tmp_path: Path) -> None:
    store = WatchStore(tmp_path)
    row = _create(store)
    store.save_state(row, WatchState(baseline=True))
    for path in (tmp_path / webhooks.SECRETS_DIRNAME).rglob("*.json"):
        assert os.stat(path).st_mode & 0o077 == 0, path


def test_the_store_is_inside_the_directory_the_sandbox_hides() -> None:
    assert webhooks.SECRETS_DIRNAME in sandbox_leaves._CREW_HIDDEN_LEAVES


def test_a_damaged_store_is_an_error_not_an_empty_list(tmp_path: Path) -> None:
    store = WatchStore(tmp_path)
    _create(store)
    store.path.write_text('{"watches": "gone"}', encoding="utf-8")
    with pytest.raises(webhooks.WebhookStoreUnreadable):
        store.watches()
    with pytest.raises(webhooks.WebhookStoreUnreadable):
        _create(store)
    assert store.path.read_text(encoding="utf-8") == '{"watches": "gone"}'


def test_the_number_of_watches_is_bounded(tmp_path: Path) -> None:
    store = WatchStore(tmp_path)
    for n in range(MAX_WATCHES):
        _create(store, f"w{n}")
    with pytest.raises(webhooks.WebhookError, match="limit"):
        _create(store)


def test_an_id_that_is_a_path_reaches_no_file(tmp_path: Path) -> None:
    with pytest.raises(webhooks.WebhookError):
        WatchStore(tmp_path).load_state("../../x")


@pytest.mark.parametrize("name", ["queued", "pending"])
def test_a_state_file_of_the_first_version_keeps_its_news(tmp_path, monkeypatch, name) -> None:
    monkeypatch.setattr(webhooks, "config_dir", lambda: tmp_path)
    tokens = webhooks.token_store()
    tokens.set_switch(False)
    tokens.set_switch(True)
    off_at = tokens.switched_off_at()
    assert off_at
    watches = WatchStore(tmp_path)
    path = watches._state_path("wat_01234567")
    path.parent.mkdir(parents=True)
    news = [{"key": "k", "id": "b", "title": "t", "status": "", "url": ""}]
    found = {name: news, f"{name}_more": 2, "baseline": True}
    path.write_text(json.dumps({**found, f"{name}_at": off_at + 1}), encoding="utf-8")
    kept = watches.load_state("wat_01234567")
    assert (kept.pending, kept.pending_more, kept.off_at) == (news, 2, off_at)
    # Found before webhooks were turned off.
    path.write_text(json.dumps({**found, f"{name}_at": off_at - 1}), encoding="utf-8")
    assert watches.load_state("wat_01234567").pending == []
    # Damaged: this watch cannot be read, and the caller can tell.
    path.write_text(json.dumps({**found, f"{name}_at": "soon"}), encoding="utf-8")
    with pytest.raises(webhooks.WebhookStoreUnreadable):
        watches.load_state("wat_01234567")
