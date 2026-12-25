"""The chart's PR join hashes each filed target once, not once per archive row."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import progress, store
from kiro_crew.apps.builtins.auto_improvement.spine.proposer import _disambig


@pytest.fixture()
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(store, "workspace_dir", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    store.ensure_layout()
    return tmp_path / "data"


def _target(i: int) -> str:
    return f"src/pkg/m{i}.py::f{i}"


def _write_ledger(root: Path, filed: int) -> None:
    rows = [
        {
            "fp": f"fp{i}",
            "status": "filed",
            "target": _target(i),
            "pr": f"https://example.test/pull/{i}",
        }
        for i in range(filed)
    ]
    (root / "ledger.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


def _write_archive(root: Path, rows: list[dict]) -> None:
    (root / "results").mkdir(parents=True, exist_ok=True)
    (root / "results" / "candidates.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


def _archive_rows(count: int, filed: int) -> tuple[list[dict], list[str]]:
    """Every fifth row is a filed target's candidate (by digest), every seventh of the
    rest an older id with no digest (by slug), every eleventh of the rest an older id
    carrying two targets' slugs (the newest filed one wins); the others belong to no
    filed target."""
    rows: list[dict] = []
    expected: list[str] = []
    for c in range(count):
        if c % 5 == 0:
            i = (c // 5) % filed
            cand = f"c{c}_m{i}_py_f{i}_{_disambig(_target(i))}"
            expected.append(f"https://example.test/pull/{i}")
        elif c % 7 == 0:
            i = c % filed
            cand = f"c{c}_old_m{i}_py_f{i}"
            expected.append(f"https://example.test/pull/{i}")
        elif c % 11 == 0:
            i, j = c % filed, (c + 1) % filed
            cand = f"c{c}_old_m{i}_py_f{i}_m{j}_py_f{j}"
            expected.append(f"https://example.test/pull/{max(i, j)}")
        else:
            other = f"src/pkg/other{c}.py::g{c}"
            cand = f"c{c}_other{c}_py_g{c}_{_disambig(other)}"
            expected.append("")
        rows.append({"cycle": c, "cand_id": cand, "status": "discarded", "primary_delta": "-1"})
    return rows, expected


class _Counter:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        real = progress._disambig

        def counting(target: str) -> str:
            self.calls += 1
            return real(target)

        monkeypatch.setattr(progress, "_disambig", counting)


@pytest.mark.parametrize(("rows", "filed"), [(100, 10), (1000, 100)])
def test_join_hashes_each_filed_target_once(
    data_home: Path, monkeypatch: pytest.MonkeyPatch, rows: int, filed: int
) -> None:
    _write_ledger(data_home, filed)
    archive, expected = _archive_rows(rows, filed)
    _write_archive(data_home, archive)
    # The per-pair rule over the filed targets, newest first, as read_progress walks them.
    newest_first = [(_target(i), f"https://example.test/pull/{i}") for i in reversed(range(filed))]
    by_rule = [
        next((ref for t, ref in newest_first if progress.cand_matches_target(r["cand_id"], t)), "")
        for r in archive
    ]
    counter = _Counter(monkeypatch)

    points = progress.read_progress()["points"]

    assert by_rule == expected
    assert [p["pr"] for p in points] == expected
    assert [p["candId"] for p in points] == [r["cand_id"] for r in archive]
    assert counter.calls == filed


def test_a_newly_filed_finding_is_seen_on_the_next_call(data_home: Path) -> None:
    _write_ledger(data_home, 2)
    archive, _ = _archive_rows(30, 3)
    _write_archive(data_home, archive)
    first = [p["pr"] for p in progress.read_progress()["points"]]
    assert "https://example.test/pull/2" not in first

    _write_ledger(data_home, 3)
    second = [p["pr"] for p in progress.read_progress()["points"]]
    assert "https://example.test/pull/2" in second


def test_no_filed_finding_leaves_every_link_empty(data_home: Path) -> None:
    archive, _ = _archive_rows(20, 3)
    _write_archive(data_home, archive)
    assert {p["pr"] for p in progress.read_progress()["points"]} == {""}
