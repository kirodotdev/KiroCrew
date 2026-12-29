"""A record nested deeper than the interpreter's limit reads as damaged.

``json.loads`` raises ``RecursionError`` (not ``ValueError``) on a document nested
past the recursion limit. Both Connections sidecar readers promise an empty answer
for an unparseable file, so a deeply nested file must give the same answer as any
other malformed text.
"""

import pytest

from kiro_crew.connections import alias_record, status

_DEPTH = 100_000
_NESTED = "[" * _DEPTH + "]" * _DEPTH
_FINGERPRINT = alias_record.spec_fingerprint(None)


@pytest.fixture(autouse=True)
def _scratch_homes(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(status, "_CONNECTION_STATE_PATH", tmp_path / "connected-since.json")


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_load_claimed_reads_a_malformed_record_as_empty():
    _write(alias_record.record_path(), "{")
    assert alias_record.load_claimed(_FINGERPRINT) == frozenset()


def test_load_claimed_reads_an_over_nested_record_as_empty():
    _write(alias_record.record_path(), _NESTED)
    try:
        claimed = alias_record.load_claimed(_FINGERPRINT)
    except RecursionError:
        pytest.fail("load_claimed raised on an over-nested record")
    assert claimed == frozenset()


def test_load_connected_since_reads_a_malformed_file_as_empty():
    _write(status._connection_state_path(), "{")
    assert status._load_connected_since() == {}


def test_load_connected_since_reads_an_over_nested_file_as_empty():
    _write(status._connection_state_path(), _NESTED)
    try:
        recorded = status._load_connected_since()
    except RecursionError:
        pytest.fail("_load_connected_since raised on an over-nested file")
    assert recorded == {}
