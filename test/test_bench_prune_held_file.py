"""``provider_run.prune`` keeps a run listed while one of its side files is held.

On Windows a file another reader holds open cannot be deleted. ``list_runs`` reads
only ``r_*.json``, so the ``.json`` goes last: a held side file keeps its run listed
and the next prune retries it. The hold is simulated by refusing ``unlink`` for one
path, the way Windows refuses it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.eval.bench import provider_run

SIDE = (".ledger.jsonl", ".results.jsonl", ".report.json")


def _finished_runs(count: int) -> list[provider_run.BenchRun]:
    options = provider_run.RunOptions.from_request(
        {"suite": "tiny", "providers": ["builtin"], "k": [1, 5], "limit_instances": None}
    )
    runs = []
    for n in range(count):
        run = provider_run.BenchRun(
            id=provider_run.new_run_id(), options=options, caller="owner", state="done"
        )
        run.created_at = 1_700_000_000.0 + n
        provider_run.save(run)
        for suffix in SIDE:
            (provider_run._dir() / f"{run.id}{suffix}").write_text("{}\n", encoding="utf-8")
        runs.append(run)
    return runs


def _files(run_id: str) -> list[str]:
    return sorted(p.name for p in provider_run._dir().glob(f"{run_id}.*"))


@pytest.fixture
def bench_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(provider_run, "_dir", lambda: tmp_path)
    return tmp_path


@pytest.mark.parametrize("held", [*SIDE, ".json"])
def test_a_held_file_is_retried_by_the_next_prune(
    bench_dir: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    runs = _finished_runs(provider_run.RUNS_KEPT + 1)
    oldest = runs[0]
    held_path = bench_dir / f"{oldest.id}{held}"
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == held_path:
            raise PermissionError(13, "The process cannot access the file", str(self))
        real_unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        provider_run.prune()
    assert held_path.exists()
    if held != ".json":
        # The run stays listed, so a later prune can finish it.
        assert oldest.id in {r.id for r in provider_run.list_runs()}

    provider_run.prune()
    assert _files(oldest.id) == []
    for run in runs[1:]:
        assert len(_files(run.id)) == 4


def test_an_unheld_old_run_goes_in_one_prune(bench_dir: Path) -> None:
    runs = _finished_runs(provider_run.RUNS_KEPT + 1)
    provider_run.prune()
    assert _files(runs[0].id) == []
    assert len(provider_run.list_runs()) == provider_run.RUNS_KEPT
