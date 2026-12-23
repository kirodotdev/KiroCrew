"""gatewayd's per-chat record: the launcher's format, held in gatewayd's memory only."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import per_chat_record
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
_TOOLS = {"tools": [{"name": "navigate", "inputSchema": {"type": "object"}}]}


def test_gatewayd_reads_no_file_only_what_its_own_copies_answered(tmp_path: Path) -> None:
    """The record directory is writable from inside the agent sandbox."""
    key = per_chat_record.record_key("browser", "cmd\0env\0v1")
    data, _ = kas_mcp_lazy.with_handshake(
        {}, kas_mcp_lazy.list_key("initialize", _INIT), _INIT_RESULT
    )
    kas_mcp_lazy.with_list(data, kas_mcp_lazy.list_key("tools/list", {}), _TOOLS)
    kas_mcp_lazy._DiskCache(str(tmp_path), key).save(data)
    with patch.object(per_chat_record, "record_dir", lambda: str(tmp_path)):
        assert per_chat_record.recorded_handshake(key, "initialize", _INIT) is None
        assert per_chat_record.recorded_list(key, "tools/list", {}) is None
        per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
        per_chat_record.note_list(key, "tools/list", {}, _TOOLS)
        assert per_chat_record.recorded_handshake(key, "initialize", _INIT) == _INIT_RESULT
        assert per_chat_record.recorded_list(key, "tools/list", {"_meta": {"x": 1}}) == _TOOLS
        other = dict(_INIT, protocolVersion="2024-11-05")
        assert per_chat_record.recorded_handshake(key, "initialize", other) is None


def test_a_new_handshake_answer_drops_the_old_lists(tmp_path: Path) -> None:
    key = per_chat_record.record_key("browser", "id")
    with patch.object(per_chat_record, "record_dir", lambda: str(tmp_path)):
        per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
        per_chat_record.note_list(key, "tools/list", {}, _TOOLS)
        per_chat_record.note_handshake(key, "initialize", _INIT, {"changed": True})
        assert per_chat_record.recorded_list(key, "tools/list", {}) is None


def test_the_key_is_a_launcher_cache_key() -> None:
    key = per_chat_record.record_key("browser", "a\0b\0c")
    assert kas_mcp_lazy._DiskCache("/d", key).path == os.path.join("/d", f"{key}.json")
    assert key != per_chat_record.record_key("browser", "a\0b\0d")


def test_two_threads_writing_one_record_lose_no_update(tmp_path, monkeypatch) -> None:
    """Gatewayd's threads read, merge and write one record one at a time."""
    import threading

    from kiro_crew.mcp_gateway import per_chat_record

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    real_write = per_chat_record._write
    first_in, second_here = threading.Event(), threading.Event()
    real_lock = per_chat_record._WRITE_LOCK
    writers = []

    class _Lock:
        """The module's lock; it says when the second writer comes to it."""

        def __enter__(self):
            if threading.current_thread().name == "two":
                second_here.set()
            return real_lock.__enter__()

        def __exit__(self, *exc):
            return real_lock.__exit__(*exc)

    def _write(directory, key, data):
        writers.append(threading.current_thread().name)
        if len(writers) == 1:
            first_in.set()
            # Held here, its merge done, until the second writer is at the lock, or, with
            # no lock to come to, past it with the record as it was.
            assert second_here.wait(FALLBACK_TIMEOUT_SECS), "the second writer never came"
        else:
            second_here.set()
        real_write(directory, key, data)

    monkeypatch.setattr(per_chat_record, "_WRITE_LOCK", _Lock())
    monkeypatch.setattr(per_chat_record, "_write", _write)
    one = threading.Thread(
        target=per_chat_record.note_list, args=("rk", "tools/list", {}, {"tools": [1]}), name="one"
    )
    two = threading.Thread(
        target=per_chat_record.note_list,
        args=("rk", "prompts/list", {}, {"prompts": [2]}),
        name="two",
    )
    one.start()
    assert first_in.wait(FALLBACK_TIMEOUT_SECS)
    two.start()
    one.join(FALLBACK_TIMEOUT_SECS)
    two.join(FALLBACK_TIMEOUT_SECS)
    assert writers == ["one", "two"]
    assert per_chat_record.recorded_list("rk", "tools/list", {}) == {"tools": [1]}
    assert per_chat_record.recorded_list("rk", "prompts/list", {}) == {"prompts": [2]}


def test_many_distinct_list_params_keep_the_record_within_its_cap(tmp_path, monkeypatch) -> None:
    """A chat's client chooses list params, so each distinct cursor is a new entry."""
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    key = per_chat_record.record_key("browser", "id")
    per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
    cap = per_chat_record.MAX_LISTS
    for n in range(cap * 3):
        per_chat_record.note_list(key, "tools/list", {"cursor": str(n)}, _TOOLS)
        per_chat_record.note_unsupported(key, "resources/templates/list", {"cursor": str(n)})
    held = per_chat_record._HELD[(str(tmp_path), key)]
    assert len(held["lists"]) == cap
    assert len(held[per_chat_record.UNSUPPORTED]) == cap
    newest = str(cap * 3 - 1)
    assert per_chat_record.recorded_list(key, "tools/list", {"cursor": newest}) == _TOOLS
    assert per_chat_record.recorded_list(key, "tools/list", {"cursor": "0"}) is None


def test_many_launch_identities_keep_the_held_records_within_their_cap(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    cap = per_chat_record.MAX_RECORDS
    keys = [per_chat_record.record_key("browser", f"launch-{n}") for n in range(cap + 5)]
    for key in keys:
        per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
    mine = [k for (d, k) in per_chat_record._HELD if d == str(tmp_path)]
    assert len(per_chat_record._HELD) <= cap
    assert mine == keys[-len(mine) :]
    assert per_chat_record.recorded_handshake(keys[-1], "initialize", _INIT) == _INIT_RESULT
    assert per_chat_record.recorded_handshake(keys[0], "initialize", _INIT) is None


def test_a_caller_changing_an_answer_does_not_change_the_record(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    per_chat_record.note_list("rk", "tools/list", {}, {"tools": [{"name": "navigate"}]})
    answer = per_chat_record.recorded_list("rk", "tools/list", {})
    answer["tools"].append({"name": "planted"})
    assert per_chat_record.recorded_list("rk", "tools/list", {}) == {
        "tools": [{"name": "navigate"}]
    }


def test_gatewayd_writes_nothing_under_the_record_directory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    per_chat_record.note_handshake("rk", "initialize", _INIT, _INIT_RESULT)
    per_chat_record.note_list("rk", "tools/list", {}, _TOOLS)
    per_chat_record.note_unsupported("rk", "prompts/list", {})
    assert list(tmp_path.iterdir()) == []


def test_a_rewritten_record_is_the_newest(tmp_path, monkeypatch) -> None:
    """The record cap pushes out the oldest written record, never one just used."""
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    monkeypatch.setattr(per_chat_record, "MAX_RECORDS", 3)
    first, second, third, fourth = (per_chat_record.record_key("b", str(n)) for n in range(4))
    for key in (first, second, third):
        per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
    per_chat_record.note_list(first, "tools/list", {}, _TOOLS)
    per_chat_record.note_handshake(fourth, "initialize", _INIT, _INIT_RESULT)
    assert per_chat_record.recorded_list(first, "tools/list", {}) == _TOOLS
    assert per_chat_record.recorded_handshake(second, "initialize", _INIT) is None


def test_large_chat_chosen_params_keep_the_record_small(tmp_path, monkeypatch) -> None:
    """A chat's own params are the record's keys: a long one is answered, not kept."""
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    key = "rk"
    limit = getattr(per_chat_record, "MAX_LIST_KEY_BYTES", 4 << 10)
    big = {"cursor": "x" * (16 * limit)}
    per_chat_record.note_handshake(key, "initialize", {"pad": "y" * (64 << 10)}, _INIT_RESULT)
    per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
    for n in range(per_chat_record.MAX_LISTS + 8):
        per_chat_record.note_list(key, "tools/list", {**big, "n": n}, _TOOLS)
        per_chat_record.note_unsupported(key, "prompts/list", {**big, "n": n})
    per_chat_record.note_list(key, "tools/list", {}, _TOOLS)
    assert per_chat_record.recorded_list(key, "tools/list", big) is None
    held = per_chat_record._HELD[(str(tmp_path), key)]
    kept = [held["init"]["key"], *held["lists"], *held[per_chat_record.UNSUPPORTED]]
    bound = (1 + 2 * per_chat_record.MAX_LISTS) * limit
    assert sum(len(k) for k in kept) <= bound
    assert per_chat_record.recorded_list(key, "tools/list", {}) == _TOOLS


def test_answers_over_the_cap_are_not_recorded(tmp_path, monkeypatch) -> None:
    """A chat picks up to 32 params; an answer past the cap is relayed, never kept."""
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    cap = getattr(per_chat_record, "MAX_ANSWER_BYTES", 1 << 20)
    big = {"tools": [{"name": "t", "description": "x" * cap}]}
    per_chat_record.note_handshake("rk", "initialize", _INIT, _INIT_RESULT)
    per_chat_record.note_list("rk", "tools/list", {"n": 0}, _TOOLS)
    for n in range(32):
        per_chat_record.note_list("rk", "tools/list", {"n": n}, big)
    lists = per_chat_record._HELD[(str(tmp_path), "rk")]["lists"]
    assert lists == {}
    assert per_chat_record.recorded_list("rk", "tools/list", {"n": 0}) is None


def test_all_records_stay_within_the_byte_budget_oldest_first(tmp_path, monkeypatch) -> None:
    import json

    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    answer = {"tools": [{"name": "t", "description": "x" * (400 << 10)}]}
    budget = getattr(per_chat_record, "MAX_HELD_BYTES", 64 << 20)
    keys = [per_chat_record.record_key("b", str(n)) for n in range(budget // (400 << 10) + 8)]
    for key in keys:
        per_chat_record.note_handshake(key, "initialize", _INIT, _INIT_RESULT)
        per_chat_record.note_list(key, "tools/list", {}, answer)
    held = [r for (d, _), r in per_chat_record._HELD.items() if d == str(tmp_path)]
    # The budget counts answers and keys; a record's own braces and names add a few bytes.
    compact = sum(len(json.dumps(r, separators=(",", ":"))) for r in held)
    assert compact <= budget + 64 * len(held)
    assert per_chat_record.recorded_list(keys[-1], "tools/list", {}) == answer
    assert per_chat_record.recorded_list(keys[0], "tools/list", {}) is None


def test_a_handshake_key_over_its_cap_is_not_held(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    per_chat_record.note_handshake("rk", "initialize", {"pad": "y" * (64 << 10)}, _INIT_RESULT)
    assert (str(tmp_path), "rk") not in per_chat_record._HELD
