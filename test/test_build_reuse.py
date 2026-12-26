"""``build_reuse``: an answer is kept only inside one block, only once computed, and
only within the block's budget.

Each test imports the module itself, so a tree without it fails these tests
alone rather than the whole run at collection.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent as agent_mod


def _counter():
    calls: list[int] = []

    def compute():
        calls.append(1)
        return len(calls)

    return calls, compute


def _one(_value) -> int:
    return 1


def test_outside_a_block_every_ask_computes():
    from kiro_crew import build_reuse

    calls, compute = _counter()
    assert [build_reuse.reuse("k", compute, weight=_one) for _ in range(3)] == [1, 2, 3]


def test_inside_a_block_the_first_answer_is_kept_and_dropped_at_the_end():
    from kiro_crew import build_reuse

    calls, compute = _counter()
    with build_reuse.one_build():
        assert [build_reuse.reuse("k", compute, weight=_one) for _ in range(3)] == [1, 1, 1]
        with build_reuse.one_build():
            assert build_reuse.reuse("k", compute, weight=_one) == 1, "nested keeps the outer's"
    with build_reuse.one_build():
        assert build_reuse.reuse("k", compute, weight=_one) == 2, "the next block computes again"


def test_a_computation_that_raises_keeps_nothing():
    from kiro_crew import build_reuse

    calls: list[int] = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("transient")
        return "read"

    with build_reuse.one_build():
        with pytest.raises(OSError):
            build_reuse.reuse("k", flaky, weight=_one)
        assert build_reuse.reuse("k", flaky, weight=_one) == "read"


def test_an_answer_past_the_budget_is_handed_back_and_not_kept(monkeypatch):
    from kiro_crew import build_reuse

    monkeypatch.setattr(build_reuse, "MAX_KEPT", 2)
    monkeypatch.setattr(build_reuse, "MAX_KEPT_WEIGHT", 10)
    heavy_calls, heavy = _counter()
    calls, compute = _counter()
    with build_reuse.one_build():
        assert build_reuse.reuse("heavy", heavy, weight=lambda _: 11) == 1
        assert build_reuse.reuse("heavy", heavy, weight=lambda _: 11) == 2, "over the weight"
        build_reuse.reuse("a", compute, weight=_one)
        build_reuse.reuse("b", compute, weight=_one)
        assert build_reuse.reuse("c", compute, weight=_one) == 3
        assert build_reuse.reuse("c", compute, weight=_one) == 4, "over the count"
        assert build_reuse.reuse("a", compute, weight=_one) == 1, "what fit is still kept"


def test_the_spec_scan_keeps_only_the_name_and_rereads_a_rewritten_spec(tmp_path):
    from kiro_crew import build_reuse

    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "a", "prompt": "x" * 4096}), encoding="utf-8")
    with build_reuse.one_build():
        assert agent_mod._scanned_name(path) == ("a",)
        path.write_text(json.dumps({"name": "renamed"}), encoding="utf-8")
        assert agent_mod._scanned_name(path) == ("renamed",)
        path.write_text(json.dumps({"name": 7}), encoding="utf-8")
        assert agent_mod._scanned_name(path) == (None,)


def _block(*questions: str):
    from kiro_crew import build_reuse

    return build_reuse.one_rebuild(lambda: 0, frozenset(questions))


def test_a_file_is_read_again_only_when_it_is_another_version(tmp_path):
    from kiro_crew import build_reuse

    path = tmp_path / "record.json"
    path.write_text("one", encoding="utf-8")
    reads: list[str] = []

    def ask() -> str:
        def read() -> str:
            reads.append(path.read_text(encoding="utf-8"))
            return reads[-1]

        return build_reuse.reuse_file("record", path, read, weight=len)

    assert (ask(), ask(), reads) == ("one", "one", ["one", "one"])  # no block, no memory
    with _block("record"):
        reads.clear()
        assert (ask(), ask(), reads) == ("one", "one", ["one"])
        path.write_text("second", encoding="utf-8")
        assert (ask(), ask(), reads) == ("second", "second", ["one", "second"])
        path.unlink()
        with pytest.raises(FileNotFoundError):
            ask()
    with _block("another question"):
        path.write_text("three", encoding="utf-8")
        reads.clear()
        assert (ask(), ask(), len(reads)) == ("three", "three", 2)


def test_a_file_reached_through_a_link_is_never_kept(tmp_path):
    from kiro_crew import build_reuse

    target, link = tmp_path / "target", tmp_path / "link"
    target.write_text("one", encoding="utf-8")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot make links")
    with _block("record"):
        reads = []
        for _ in range(2):
            build_reuse.reuse_file("record", link, lambda: reads.append(1), weight=_one)
    assert len(reads) == 2


def test_an_answer_about_every_app_is_kept_while_no_app_changed(monkeypatch):
    from kiro_crew import build_reuse
    from kiro_crew.apps import app_file_reads

    state: dict = {"apps": 1}
    monkeypatch.setattr(app_file_reads, "installed_apps_state", lambda: dict(state))
    reads: list[int] = []

    @build_reuse.once_while_apps_stand
    def owners() -> dict[str, bool]:
        reads.append(state["apps"])
        return {"app:server": True}

    assert owners() == owners() == {"app:server": True}
    assert len(reads) == 2
    with _block(build_reuse.APP_MCP_OWNERS):
        reads.clear()
        owners()["mine"] = True
        assert owners() == {"app:server": True}, "a caller changed what the next one gets"
        assert len(reads) == 1
        state["apps"] = 2
        owners()
        assert reads == [1, 2]
