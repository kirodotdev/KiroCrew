"""Event watches on disk: owner-only, never read as empty when damaged."""

from __future__ import annotations

import os
from pathlib import Path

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
