"""GitHub as the miss ledger reads it, in memory, for its contract tests.

One fake of the three `gh` entry points `scripts/ci_test_selection_ledger.py`
uses (JSON, text and bytes), `install` that puts it in their place, and the
small builders the test files share. Nothing here starts a process or touches the network.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_test_selection_ledger as ledger

# The script's own binding of the module: the one its calls go through.
gh_runs = ledger.gh_runs

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-11-18T00:00:00Z"
# `gh api` on a log the token may not read, as the Actions token may not here.
REFUSED = "gh: Resource not accessible by integration (HTTP 403)"
LATER = "2026-11-18T01:00:00Z"
# Added to a run's id, the id of its parts artifact; its verdict's has the run's own.
PARTS = 5000
VERDICT: dict[str, Any] = {
    "schema": 1,
    "base": "b" * 40,
    "head": "a" * 40,
    "bundle_commit": None,
    "verdict": "select",
    "reason": None,
    "tiers": {
        "A": ["test/test_gate.py"],
        "B": ["test/test_b.py"],
        "G": ["test/test_a.py", "test/test_c.py"],
    },
    "would_skip": ["test/test_a.py", "test/test_c.py"],
    "partly": [],
    "would_run_share": 0.5,
}
SKIP: dict[str, Any] = {
    "kind": "skip",
    "run": 1,
    "attempt": 1,
    "source": "1:pr-7",
    "fork": False,
    "pr": 7,
    "head": "a" * 40,
    "date": DAY,
    "reason": "x",
}
OLD_RUN = {**{k: v for k, v in SKIP.items() if k not in ("source", "reason")}, "kind": "run"}
FULL: dict[str, Any] = {
    **VERDICT,
    "verdict": "full",
    "reason": "no bundle",
    "tiers": {tier: [] for tier in "ABG"},
    "would_skip": [],
}


def _job(job_id: int, name: str, conclusion: str, step: str, ran: bool) -> dict[str, Any]:
    steps = [
        {"name": "Select test scope", "conclusion": "success"},
        {"name": step, "conclusion": "success" if ran else "skipped"},
        {"name": f"{ledger.TEST_STEP}shard 1/2)", "conclusion": conclusion},
    ]
    return {"id": job_id, "name": name, "conclusion": conclusion, "steps": steps}


def job(job_id: int, shard: int, conclusion: str = "success", full: bool = True) -> dict[str, Any]:
    """A Linux shard, which shows the full suite by a step before its tests."""
    name = f"Backend Tests (3.12, {shard})"
    return _job(job_id, name, conclusion, ledger.FULL_SUITE_STEP["Linux"], full)


class FakeGh:
    """GitHub as the script reads it: runs, each attempt's jobs, job logs, artifacts, issues."""

    def __init__(self, verdicts: Path) -> None:
        self.verdicts = verdicts
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self.logs: dict[int, list[str]] = {}
        # A job's failure annotations, like its log as test files, each for its `test_one`,
        # or as node ids; a job not listed has none.
        self.annotations: dict[int, list[str]] = {}
        self.messages: dict[str, str] = {}
        self.artifacts: dict[int, list[str]] = {}
        # The `parts.json` of each run that uploaded one.
        self.parts: dict[int, str] = {}
        self.issues: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.page_size = 100
        self.overlap = 0
        # Jobs whose annotation list `gh` cannot read (a transient failure).
        self.unreadable: set[int] = set()
        self.expired: set[int] = set()
        # Runs that uploaded their artifact twice (two ids for one run).
        self.twice: set[int] = set()
        # What `gh` says when it ends a log read with an error; "" for a read that
        # only fails when the job has no log here.
        self.log_error = ""
        # Artifacts whose download arrives cut short.
        self.torn: set[int] = set()
        # Artifacts whose download `gh` fails every time, and what it says.
        self.undownloadable: dict[int, str] = {}
        # Artifacts whose download is these bytes, whatever the run uploaded.
        self.damaged: dict[int, bytes] = {}
        # Further members of an artifact's archive, as `(name, bytes)`.
        self.padding: dict[int, list[tuple[str, bytes]]] = {}
        # The size GitHub lists for an artifact, where it is not the archive's own.
        self.listed_size: dict[int, int] = {}
        # Attempts whose job listing `gh` fails every time, and what it says: `(run, attempt)`.
        self.unlisted: dict[tuple[int, int], str] = {}
        # URL fragments whose next read fails once, then answers.
        self.fail_once: set[str] = set()
        # Called before a page of the repository's artifact listing is answered,
        # with the page number: artifacts uploaded or deleted while a pass reads.
        self.before_artifact_page: Any = None
        self.pool = 15000

    def add(
        self,
        run_id: int,
        pr: int | None,
        attempts: list[list[dict[str, Any]]],
        verdict: dict[str, Any] | None = VERDICT,
        date: str = DAY,
        branch: str | None = None,
        fork: bool = False,
        parts: object = None,
    ) -> dict[str, Any]:
        run = {
            "id": run_id,
            "run_attempt": len(attempts),
            "head_sha": "a" * 40,
            "created_at": date,
            "pull_requests": [{"number": pr}] if pr else [],
            "repository": {"id": 1},
            "head_repository": {"id": 2 if fork else 1},
            "head_branch": branch or f"pr-{pr}",
        }
        self.runs.insert(0, run)
        self.set_attempts(run_id, attempts)
        if verdict is not None:
            (self.verdicts / f"{run_id}.json").write_text(json.dumps(verdict), encoding="utf-8")
        if parts is not None:
            held = self.verdicts / f"{run_id}.parts.json"
            held.write_text(json.dumps(parts), encoding="utf-8")
        return run

    def set_attempts(self, run_id: int, attempts: list[list[dict[str, Any]]]) -> None:
        for number, jobs in enumerate(attempts, 1):
            self.jobs[(run_id, number)] = jobs
        for run in self.runs:
            if run["id"] == run_id:
                run["run_attempt"] = len(attempts)

    def _artifacts(self, url: str) -> list[dict[str, Any]]:
        """The artifacts of the name `url` asks for, one a run, as old as it, newest first."""
        name = url.split("?name=", 1)[1].split("&", 1)[0]
        held, first = {
            "test-selection-verdict": (list(self.artifacts), 0),
            "test-selection-parts": (list(self.parts), PARTS),
        }[name]
        dated = {run["id"]: run["created_at"] for run in self.runs}
        listed = [
            {
                "id": first + run_id,
                "name": name,
                "expired": first + run_id in self.expired,
                "size_in_bytes": self.listed_size.get(
                    first + run_id, len(self.archive(first + run_id))
                ),
                "created_at": dated[run_id],
                "workflow_run": {"id": run_id},
            }
            for run_id in sorted(held, key=lambda r: (dated[r], r), reverse=True)
        ]
        again = [{**item, "id": item["id"] + 1000} for item in listed if item["id"] in self.twice]
        return listed + again

    def _listed(self, url: str) -> list[dict[str, Any]]:
        """The runs a listing URL names: its event, branch, status and `created` window."""
        event = re.search(r"[?&]event=(\w+)", url)
        branch = re.search(r"[?&]branch=([\w/.-]+)", url)
        window = re.search(r"[?&]created=([\dTZ:-]+)\.\.([\dTZ:-]+)", url)
        failed = "status=failure" in url
        return [
            run
            for run in self.runs
            if event
            and run.get("event", "pull_request") == event[1]
            and (not branch or run.get("head_branch") == branch[1])
            and (not failed or run.get("conclusion") == "failure")
            and (not window or window[1] <= run["created_at"] <= window[2])
        ]

    def _page(self, url: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        found = re.search(r"[?&]page=(\d+)", url)
        start = (int(found.group(1)) - 1) * (self.page_size - self.overlap) if found else 0
        return items[start : start + self.page_size]

    def _failing(self, name: str) -> tuple[str, str]:
        """A failing test's node id, and that with what it said."""
        nodeid = name if "::" in name else f"{name}::test_one"
        return nodeid, f"{nodeid} - {self.messages.get(name, 'assert 1 == 2')}"

    def gh_json(self, args: list[str], root: Path) -> Any:
        url = args[1]
        self.calls.append(url)
        for fragment in sorted(self.fail_once):
            if fragment in url:
                self.fail_once.discard(fragment)
                raise subprocess.CalledProcessError(1, args, stderr="gh: Bad Gateway (HTTP 502)")
        if "/workflows/ci.yml/runs?" in url:
            listed = self._listed(url)
            return {"total_count": len(listed), "workflow_runs": self._page(url, listed)}
        annotated = re.search(r"/check-runs/(\d+)/annotations\?", url)
        if annotated:
            if int(annotated.group(1)) in self.unreadable:
                raise subprocess.CalledProcessError(1, args)
            return [
                {"annotation_level": "failure", "title": nodeid, "message": message}
                for nodeid, message in map(
                    self._failing, self.annotations.get(int(annotated.group(1)), [])
                )
            ]
        attempt = re.search(r"/runs/(\d+)/attempts/(\d+)/jobs\?", url)
        if attempt:
            key = (int(attempt.group(1)), int(attempt.group(2)))
            if key in self.unlisted:
                raise subprocess.CalledProcessError(1, args, stderr=self.unlisted[key])
            if key not in self.jobs:
                raise subprocess.CalledProcessError(1, args)
            other = [{"id": 900 + n, "name": f"Lint {n}", "conclusion": "success"} for n in (1, 2)]
            jobs = other + self.jobs[key]
            return {"total_count": len(jobs), "jobs": self._page(url, jobs)}
        own = re.search(r"/actions/runs/(\d+)/artifacts\?name=", url)
        if own:
            mine = [a for a in self._artifacts(url) if a["workflow_run"]["id"] == int(own[1])]
            return {"total_count": len(mine), "artifacts": mine}
        if "/actions/artifacts?name=" in url:
            page = re.search(r"[?&]page=(\d+)", url)
            if self.before_artifact_page is not None and page:
                self.before_artifact_page(int(page[1]))
            listed = self._artifacts(url)
            return {"total_count": len(listed), "artifacts": self._page(url, listed)}
        if url == "rate_limit":
            return {"resources": {"core": {"remaining": self.pool}}}
        if "/issues?" in url:
            return self.issues
        raise AssertionError(f"unexpected gh call: {url}")

    def archive(self, artifact: int) -> bytes:
        """An artifact's archive: a JSON file for each text a verdict's holds, or the parts."""
        if artifact in self.torn:
            return b"PK not an archive"
        if artifact in self.damaged:
            return self.damaged[artifact]
        held = io.BytesIO()
        with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
            if artifact > PARTS:
                archive.writestr("parts.json", self.parts[artifact - PARTS])
            for number, text in enumerate(self.artifacts.get(artifact, [])):
                archive.writestr(f"verdict-{number}.json", text)
            for name, padding in self.padding.get(artifact, []):
                archive.writestr(name, padding)
        return held.getvalue()

    def raw(self, argv: list[str], root: Path, most: int) -> bytes | None:
        """What `gh` prints for an archive or a job log, None when it is more than `most` bytes."""
        self.calls.append(" ".join(argv[1:4]))
        subject = int(argv[-1].rsplit("/", 2)[1])
        if argv[-1].endswith("/zip"):
            if subject in self.undownloadable:
                raise subprocess.CalledProcessError(1, argv, stderr=self.undownloadable[subject])
            printed = self.archive(subject)
        else:
            if self.log_error:
                raise subprocess.CalledProcessError(1, argv, stderr=self.log_error)
            if subject not in self.logs:
                raise subprocess.CalledProcessError(1, argv)
            printed = "".join(
                f"2026-11-18T00:00:00.0Z FAILED {self._failing(name)[1]}\n"
                for name in self.logs[subject]
            ).encode("utf-8")
        # As the real reader does: never more than the limit is handed over.
        return gh_runs.capped(io.BytesIO(printed), most)

    def run(self, argv: list[str], root: Path) -> str:
        raise AssertionError(f"unexpected gh call: {argv}")


def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGh:
    """Put a fresh fake in place of the script's `gh` readers; each test file's `gh` fixture."""
    verdicts = tmp_path / "verdicts"
    verdicts.mkdir()
    fake = FakeGh(verdicts)
    monkeypatch.setattr(gh_runs, "_gh_json", fake.gh_json)
    monkeypatch.setattr(gh_runs, "_run", fake.run)
    monkeypatch.setattr(gh_runs, "_gh_bytes", fake.raw)
    return fake


def run_main(tmp_path: Path, *extra: str, offline: bool = True) -> int:
    argv = ["--ledger", str(tmp_path / "ledger.jsonl")]
    argv += ["--summary-out", str(tmp_path / "summary.md")]
    if offline:
        argv += ["--verdict-dir", str(tmp_path / "verdicts")]
    return ledger.main([*argv, *extra])


def rows(tmp_path: Path, kind: str | None = None) -> list[dict[str, Any]]:
    path = tmp_path / "ledger.jsonl"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    parsed = [json.loads(line) for line in text.splitlines()]
    return [row for row in parsed if kind is None or row["kind"] == kind]


def summary(tmp_path: Path) -> str:
    return (tmp_path / "summary.md").read_text(encoding="utf-8")


def failed_run(gh: FakeGh, run_id: int, pr: int, files: list[str], **kwargs: Any) -> None:
    """One full-suite run whose shard 2 failed `files` and whose shard 1 passed."""
    gh.add(run_id, pr, [[job(run_id * 10 + 1, 1), job(run_id * 10 + 2, 2, "failure")]], **kwargs)
    gh.logs[run_id * 10 + 2] = files


WIN_SELECT = {
    **VERDICT,
    "windows": {"verdict": "select", "run": ["test/test_in.py"], "partly": []},
}
WIN_FULL = {"verdict": "full", "reason": "linux_full: no record", "run": [], "partly": []}


def win_job(
    job_id: int, shard: int, conclusion: str = "success", full: bool = True
) -> dict[str, Any]:
    """A Windows shard, which shows the full suite by a step before its tests."""
    step = f"{ledger.FULL_SUITE_STEP['Windows']} (Windows shard {shard}/8)"
    return _job(job_id, f"Backend Tests (Windows) ({shard})", conclusion, step, full)


def win_run(
    gh: FakeGh,
    run_id: int,
    pr: int | None,
    windows: list[str],
    linux: tuple[str, ...] = (),
    full: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """A full Linux run failing `linux` in the first of its two shards, beside two Windows
    shards, the second failing `windows`."""
    base = run_id * 10
    jobs = [job(base + 1, 1, "failure" if linux else "success"), job(base + 4, 2)]
    red = "failure" if windows else "success"
    jobs += [win_job(base + 2, 1, full=full), win_job(base + 3, 2, red, full=full)]
    gh.logs.update({base + 1: list(linux), base + 3: windows})
    return gh.add(run_id, pr, [jobs], **{"verdict": WIN_SELECT, **kwargs})
