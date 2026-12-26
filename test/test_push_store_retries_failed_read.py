"""A push subscription read that failed is tried again, not kept as an empty store.

``PushSubscriptionStore.all`` feeds the Web Push fan-out and ``remove`` prunes
dead endpoints. A read that fails with an ``OSError`` (a file held by a scanner,
a brief permission error) is not an answer about the saved devices, so the next
call reads again instead of reporting no devices for the rest of the process.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from kiro_crew.notifications.push_store import PushSubscriptionStore

_SAVED = {
    "https://push.example.com/phone": {
        "endpoint": "https://push.example.com/phone",
        "keys": {"p256dh": "phone-p256dh", "auth": "phone-auth"},
    },
    "https://push.example.com/laptop": {
        "endpoint": "https://push.example.com/laptop",
        "keys": {"p256dh": "laptop-p256dh", "auth": "laptop-auth"},
    },
}


@pytest.fixture
def store_file(monkeypatch, tmp_path) -> pathlib.Path:
    monkeypatch.setattr("kiro_crew.notifications.push_store.config_dir", lambda: tmp_path)
    directory = tmp_path / "web-push"
    directory.mkdir()
    path = directory / "subscriptions.json"
    path.write_text(json.dumps({"subscriptions": _SAVED}), encoding="utf-8")
    return path


def _fail_first_read(monkeypatch, failures: int) -> None:
    real = pathlib.Path.read_text
    left = [failures]

    def read_text(self, *args, **kwargs):
        if self.name == "subscriptions.json" and left[0] > 0:
            left[0] -= 1
            raise PermissionError("EACCES: held by a scanner")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)


def test_all_reads_again_after_a_read_that_failed(store_file, monkeypatch) -> None:
    _fail_first_read(monkeypatch, 1)
    store = PushSubscriptionStore()

    assert store.all() == []
    assert {entry["endpoint"] for entry in store.all()} == set(_SAVED)


def test_remove_prunes_a_gone_endpoint_after_a_read_that_failed(store_file, monkeypatch) -> None:
    _fail_first_read(monkeypatch, 1)
    store = PushSubscriptionStore()
    assert store.all() == []

    assert store.remove("https://push.example.com/phone") is True

    on_disk = json.loads(store_file.read_text(encoding="utf-8"))
    assert set(on_disk["subscriptions"]) == {"https://push.example.com/laptop"}


def test_a_file_that_is_not_json_is_read_once(store_file, monkeypatch) -> None:
    store_file.write_text("{not json", encoding="utf-8")
    reads: list[str] = []
    real = pathlib.Path.read_text

    def counting(self, *args, **kwargs):
        if self.name == "subscriptions.json":
            reads.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", counting)
    store = PushSubscriptionStore()

    assert store.all() == []
    assert store.all() == []
    assert len(reads) == 1


def test_a_save_that_recovers_the_store_settles_the_load(store_file, monkeypatch) -> None:
    # Read 1 (the first load) fails and read 2 (the save's own read) succeeds. Every
    # read after that would fail, so the snapshot the save recovered has to stand.
    real = pathlib.Path.read_text
    reads: list[int] = []

    def read_text(self, *args, **kwargs):
        if self.name == "subscriptions.json":
            reads.append(len(reads) + 1)
            if reads[-1] != 2:
                raise PermissionError("EACCES: held by a scanner")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)
    monkeypatch.setattr(
        "kiro_crew.link_unfurl._default_resolve", lambda _host, _port: ["93.184.216.34"]
    )
    tablet = {
        "endpoint": "https://push.example.com/tablet",
        "keys": {"p256dh": "tablet-p256dh", "auth": "tablet-auth"},
    }
    store = PushSubscriptionStore()
    store.add(tablet)

    assert {entry["endpoint"] for entry in store.all()} == set(_SAVED) | {tablet["endpoint"]}
    assert reads == [1, 2]
