"""`scripts/ci_gh_runs.py`: an attempt's jobs, a job's log, and the limit on what is held."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_gh_runs as gh_runs

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("size", [0, 1, 7, 8, 9, 64])
def test_a_stream_is_held_to_its_limit_and_no_further(size: int) -> None:
    most = 8

    class Counting(io.BytesIO):
        asked = 0

        def read(self, wanted: int | None = -1) -> bytes:
            assert wanted is not None and wanted >= 0
            Counting.asked += wanted
            return super().read(wanted)

    held = gh_runs.capped(Counting(b"x" * size), most)
    assert held == (b"x" * size if size <= most else None)
    # One byte past the limit says it is over; nothing beyond that is ever asked for.
    assert Counting.asked == most + 1


def test_a_job_log_is_read_whole_or_not_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    printed: list[bytes | None] = [b"FAILED \xff test/test_a.py::test_one\n", None]
    asked: list[tuple[str, int]] = []

    def fake(argv: list[str], root: Path, most: int) -> bytes | None:
        asked.append((argv[-1], most))
        return printed.pop(0)

    monkeypatch.setattr(gh_runs, "_gh_bytes", fake)

    assert gh_runs.job_log({"id": 5}, ROOT) == "FAILED \ufffd test/test_a.py::test_one\n"
    # A log over the limit was cut off there: no log, never the part that was read.
    assert gh_runs.job_log({"id": 5}, ROOT) is None
    assert asked == [(f"repos/{gh_runs.REPO}/actions/jobs/5/logs", gh_runs.MAX_LOG_BYTES)] * 2


# -- an attempt's job listing, and one that GitHub refuses with HTTP 502 ---------------

_BAD_GATEWAY = "gh: Server Error (HTTP 502)"


def _attempt_listing(
    monkeypatch: pytest.MonkeyPatch, jobs: list[dict[str, Any]], refused: dict[int, str]
) -> list[str]:
    """Serve `jobs` page by page; a page size in `refused` fails with what gh says."""
    calls: list[str] = []

    def fake(args: list[str], root: Path) -> dict[str, Any]:
        url = args[1]
        calls.append(url)
        per_page = int(url.split("per_page=")[1].split("&")[0])
        page = int(url.split("page=")[-1])
        if per_page in refused:
            raise subprocess.CalledProcessError(1, ["gh", *args], stderr=refused[per_page])
        start = (page - 1) * per_page
        return {"total_count": len(jobs), "jobs": jobs[start : start + per_page]}

    monkeypatch.setattr(gh_runs, "_gh_json", fake)
    return calls


def _jobs(count: int) -> list[dict[str, Any]]:
    return [{"id": n, "name": f"job {n}", "conclusion": "success"} for n in range(1, count + 1)]


def test_every_page_of_an_attempt_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _attempt_listing(monkeypatch, _jobs(201), {})

    found = gh_runs.attempt_jobs(7, 2, ROOT)

    assert [job["id"] for job in found] == list(range(1, 202))
    # The jobs of THIS attempt: a re-run keeps the run id.
    base = f"repos/{gh_runs.REPO}/actions/runs/7/attempts/2/jobs"
    assert calls == [f"{base}?per_page=100&page={page}" for page in (1, 2, 3)]


def test_a_listing_refused_with_502_is_read_again_in_smaller_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _attempt_listing(monkeypatch, _jobs(61), {gh_runs.ATTEMPT_PAGE: _BAD_GATEWAY})

    found = gh_runs.attempt_jobs(7, 2, ROOT)

    assert [job["id"] for job in found] == list(range(1, 62))
    base = f"repos/{gh_runs.REPO}/actions/runs/7/attempts/2/jobs"
    assert calls == [
        f"{base}?per_page=100&page=1",
        f"{base}?per_page=50&page=1",
        f"{base}?per_page=50&page=2",
    ]


def test_a_listing_that_reads_pays_for_no_smaller_page(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _attempt_listing(monkeypatch, _jobs(61), {})

    assert len(gh_runs.attempt_jobs(7, 1, ROOT)) == 61
    assert calls == [f"repos/{gh_runs.REPO}/actions/runs/7/attempts/1/jobs?per_page=100&page=1"]


@pytest.mark.parametrize(
    ("refused", "said"),
    [
        pytest.param({100: "gh: Not Found (HTTP 404)"}, "HTTP 404", id="another-status"),
        pytest.param({100: ""}, "", id="nothing-said"),
        pytest.param({100: _BAD_GATEWAY, 50: _BAD_GATEWAY}, "HTTP 502", id="502-twice"),
    ],
)
def test_any_other_failure_or_a_second_502_raises_with_what_gh_said(
    monkeypatch: pytest.MonkeyPatch, refused: dict[int, str], said: str
) -> None:
    calls = _attempt_listing(monkeypatch, _jobs(61), refused)

    with pytest.raises(subprocess.CalledProcessError) as raised:
        gh_runs.attempt_jobs(7, 2, ROOT)

    assert said in (raised.value.stderr or "")
    # One re-read at most, and only after a 502.
    assert len(calls) == (2 if refused.get(100) == _BAD_GATEWAY else 1)
