"""The shared signed-file read: bounded by the cap it checks, for both card stores."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import change_cards, change_cards_records, decision_cards
from kiro_crew.dashboard.signed_json_store import read_capped


class _Endless:
    """A source whose size reads as 0 and that yields bytes for as long as it is read."""

    def __init__(self) -> None:
        self.read_total = 0

    def stat(self):  # what a size check before the read would see
        raise AssertionError("the read must not rely on the reported size")

    def open(self, mode: str = "r"):
        assert mode == "rb"
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        return None

    def read(self, n: int = -1) -> bytes:
        assert n >= 0, "an unbounded read"
        self.read_total += n
        return b"0" * n


@pytest.mark.parametrize(
    ("reader", "cap"),
    [
        (decision_cards._read_store, decision_cards.STORE_FILE_MAX),
        (change_cards._read_store, change_cards_records.STORE_FILE_MAX),
    ],
)
def test_a_source_longer_than_the_cap_is_refused_without_reading_past_it(reader, cap):
    source = _Endless()
    with pytest.raises(OSError):
        reader(source)
    assert source.read_total == cap + 1


def test_a_file_exactly_at_the_cap_loads(tmp_path):
    path = tmp_path / "store.json"
    path.write_bytes(b'{"cards": []}')
    assert read_capped(path, len(b'{"cards": []}'), "test") == '{"cards": []}'
    with pytest.raises(OSError):
        read_capped(path, len(b'{"cards": []}') - 1, "test")


def test_a_store_write_syncs_the_file_and_then_its_directory(tmp_path, monkeypatch):
    from kiro_crew import atomic_write as aw
    from kiro_crew.dashboard.signed_json_store import write_locked

    calls = []
    real_write, real_dir = aw.atomic_write, aw.fsync_dir

    def write(path, payload, **kw):
        calls.append(("file", kw.get("fsync")))
        return real_write(path, payload, **kw)

    def sync_dir(path, **kw):
        calls.append(("dir", path, kw.get("best_effort")))
        return real_dir(path, **kw)

    monkeypatch.setattr(aw, "atomic_write", write)
    monkeypatch.setattr(aw, "fsync_dir", sync_dir)
    path = tmp_path / "store" / "cards.json"
    write_locked(path, '{"cards": []}')
    assert calls == [("file", True), ("dir", path.parent, True)]
    assert path.read_text(encoding="utf-8") == '{"cards": []}'
